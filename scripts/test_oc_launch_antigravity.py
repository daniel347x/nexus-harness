"""Piece B offline tests: Antigravity (Neon) Conductor prompt composition, oc_launch end-to-end
(launch/verify/ignite/adopt/self-resume/busy-checks/binding), conductor_bookkeeping handover for
agy- Conductors, and oc_freeze.live_sessions Antigravity liveness.

All host, OpenCode and Workflowy calls are mocked offline: nothing touches a live host or service.
"""
from __future__ import annotations

import asyncio
import copy
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import conductor_bookkeeping as cb
import oc_agy
import oc_backend
import oc_binding
import oc_card
import oc_claude
import oc_common
import oc_doorbell
import oc_freeze
import oc_launch
import oc_meta
import oc_registry
import prompt_composer
from claude_headless import antigravity as agy_mod
from claude_headless import host as claude_host_mod
from claude_headless import seat_prompt as sp
from oc_pins import SessionPins
from test_oc_launch_claude import FakeWorkflowy, PROG, AUTH, root_note, OLD_ROW, RESERVED_ROW


MODEL = "antigravity/gemini-4-neon"
VARIANT = "xhigh"
AGY_1 = "agy-11111111-1111-4111-8111-111111111111"
AGY_2 = "agy-22222222-2222-4222-8222-222222222222"
CC_1 = "cc-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def agy_row(n: int = 1, eid: str = AGY_1, *, state: str = "running",
            model: str = MODEL, variant: str = VARIANT) -> str:
    return (
        f"    - number: {n}\n"
        f"      execution: {{backend: antigravity, id: {json.dumps(eid)}, "
        f"model: {json.dumps(model)}, variant: {json.dumps(variant)}}}   "
        f"# bound by oc_launch.py 2026-12-05 · Antigravity · model {model} variant {variant}\n"
        "      entry_action: seeded\n"
        "      human_present: false\n"
        f"      authority: {json.dumps(AUTH)}\n"
        f"      state: {state}\n"
        "      report: null\n"
        "      briefs: []\n"
    )


def quick_root_note(job: str = "[ap:JOB001]") -> str:
    return (
        "QUICK PROGRAM [ap:XUWU84].\n\n"
        "```yaml\nprogram_interface:\n  schema_version: 1\n  seeded_by: human\n  seed: {kind: quick}\n"
        "  seal: null\n  sessions:\n"
        "    - number: 1\n"
        "      opencode_session_id: null   # reserved by oc_quick.py\n"
        "      entry_action: seeded\n"
        "      human_present: false\n"
        f"      authority: {json.dumps(AUTH)}\n"
        "      state: registered\n"
        "      report: null\n"
        "      briefs: []\n```\n\n"
        "```yaml\npolicy:\n  profile: quick\n"
        f"  job: {json.dumps(job)}\n  map: null\n  maps: []\n```\n\n"
        "```yaml\nquick_state:\n  state: seeded\n  worker_sessions: []\n```\n"
    )


class FakeAgyHost:
    """In-memory Antigravity host implementing the locked antigravity ABI (launch/state/select/list/send/receipt)."""

    def __init__(self, tmp_path: Path, *, supports_select: bool = True):
        self.socket_path = tmp_path / "host.sock"
        ops = ["launch", "state", "list", "send", "receipt", "context", "changes", "inputs", "turn_reply", "close"]
        if supports_select:
            ops.append("select")
        self.health = {
            "antigravity_interface": 1,
            "antigravity_send_only_if_idle": 1,
            "antigravity_operations": ops,
            "host_pid": 4242,
        }
        self.records: dict[str, dict] = {}
        self.receipts: dict[tuple[str, str], dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.launch_override = None

    def add_record(self, eid: str, **fields) -> dict:
        rec = {
            "execution_id": eid,
            "host_uuid": eid[4:],
            "backend": "antigravity",
            "role": "worker",
            "agent": "conductor",
            "model": "gemini-4-neon",
            "effort": "xhigh",
            "program": PROG,
            "socket": None,
            "parent": None,
            "generation": 1,
            "ready": True,
            "owner": "owned",
            "durability": "verified",
            "state": "ready",
            "phase": "done",
            "own_turn": "idle",
            "fully_idle": True,
            "wake_pending": False,
            "active_response": None,
            "pending_inputs": [],
            "pending_message_uuids": [],
            "tasks": {"coverage": "complete", "items": []},
            "labels": {
                "program": PROG,
                "program_core": "PROG01",
                "registry_n": 1,
                "standing_role": "conductor",
                "result_required": "false",
                "title": f"{PROG}-001 · Neon test",
            },
            "last_input_uuid": "11111111-1111-4111-8111-111111111111",
            "last_input_at": 1_796_500_000.0,
            "first_launched_at": 1_796_500_000.0,
            "context_target": None,
        }
        rec.update(fields)
        self.records[eid] = rec
        return rec

    def call(self, method: str, **params):
        assert method == "antigravity", f"unexpected host method {method!r}"
        op = params.pop("operation")
        self.calls.append((op, copy.deepcopy(params)))
        if op == "launch":
            if self.launch_override is not None:
                return self.launch_override(self, **params)
            labels = claude_host_mod.validate_labels(params.get("labels"))
            eid = "agy-" + params["host_uuid"]
            rec = {
                "execution_id": eid,
                "host_uuid": params["host_uuid"],
                "backend": "antigravity",
                "role": "worker",  # MOU3W0 contract: Runtime.launch always writes role='worker'
                "agent": params["agent"],
                "model": params["model"],
                "effort": params["effort"],
                "system_prompt": params["system_prompt"],
                "doctrine_source": params["doctrine_source"],
                "program": params.get("program"),
                "socket": params.get("socket"),
                "parent": params.get("parent"),
                "context_target": params.get("context_target"),
                "labels": labels or {},
                "generation": 1,
                "ready": True,
                "owner": "owned",
                "durability": "verified",
                "state": "ready",
                "phase": "running",
                "own_turn": "idle",
                "fully_idle": True,
                "wake_pending": False,
                "active_response": None,
                "pending_inputs": [],
                "pending_message_uuids": [],
                "tasks": {"coverage": "complete", "items": []},
                "last_input_uuid": None,
                "last_input_at": None,
                "first_launched_at": 1_796_500_100.0,
            }
            self.records[eid] = rec
            return copy.deepcopy(rec)
        if op == "state":
            rec = self.records.get(params["execution_id"])
            return copy.deepcopy(rec) if rec is not None else None
        if op == "select":
            by, value = params["by"], params["value"]
            rows = []
            for rec in self.records.values():
                if by == "program" and rec.get("program") == value:
                    rows.append(copy.deepcopy(rec))
                elif by == "execution_id" and rec.get("execution_id") == value:
                    rows.append(copy.deepcopy(rec))
            return {"store": "fake-store", "rows": rows}
        if op == "list":
            return [copy.deepcopy(r) for r in self.records.values()]
        if op == "send":
            eid = params["execution_id"]
            rec = self.records[eid]
            mid = params["message_uuid"]
            receipt = {
                "execution_id": eid,
                "generation": params["generation"],
                "message_uuid": mid,
                "original": params["original"],
                "submitted": params["submitted"],
                "stamp": params.get("stamp"),
                "status": "accepted",
                "consumed": True,
                "completed": False,
            }
            rec["last_input_uuid"] = mid
            rec["last_input_at"] = 1_796_500_200.0
            rec["phase"] = "running"
            rec["own_turn"] = "running"
            rec["fully_idle"] = False
            self.receipts[(eid, mid)] = receipt
            return copy.deepcopy(receipt)
        if op == "receipt":
            r = self.receipts.get((params["execution_id"], params["message_uuid"]))
            return copy.deepcopy(r) if r is not None else None
        raise AssertionError(f"unhandled antigravity op {op!r}")


@pytest.fixture(autouse=True)
def _clear_registry_cache():
    """W4-A retired the archive reader and its process cache; there is nothing to clear between tests."""
    yield


def _wire_agy_room(monkeypatch, host, wf=None, *, program=PROG, silent=()):
    """Supply isolated real Store/Meta/Room evidence over FakeAgyHost and FakeWorkflowy (zero oc_agy.state fallback)."""
    from engine.meta import Meta
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryOpenCode, MemoryRecords
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store

    def _card_of(rec):
        eid = rec["execution_id"]
        labels = rec.get("labels") or {}
        lclass = "conductor" if labels.get("standing_role") == "conductor" else "job"
        ph = rec.get("phase") or "done"
        owner_gone = rec.get("owner") == "gone"
        return make_card1(
            eid, phase="done" if (owner_gone and ph == "attention" and rec.get("state") == "closed") else ph,
            owner_gone=owner_gone, program=rec.get("program") or labels.get("program"),
            socket=rec.get("socket") or labels.get("socket"),
            parent=rec.get("parent"), role="conductor" if lclass == "conductor" else rec.get("role"),
            lifetime_class=lclass, labels=labels, updated_at=T0,
        )

    def _open_agy_meta(**_kw):
        rows = []
        reg = []
        if wf is not None:
            _, reg = registry_from_note(wf.note, history=False)
        agy_mem = MemoryAntigravity()
        agy_feed = HostAntigravity(agy_mem)
        for eid, rec in host.records.items():
            c = _card_of(rec)
            rows.append({
                "id": eid, "backend": "antigravity",
                "program": rec.get("program") or (rec.get("labels") or {}).get("program"),
                "socket": rec.get("socket") or (rec.get("labels") or {}).get("socket"),
                "parent": rec.get("parent"),
                "kind": "conductor" if (rec.get("labels") or {}).get("standing_role") == "conductor" else "seat",
                "role": "conductor" if (rec.get("labels") or {}).get("standing_role") == "conductor" else rec.get("role"),
                "created": rec.get("first_launched_at") or T0,
                "recency": rec.get("last_input_at") or rec.get("first_launched_at") or T0,
                "facts": {**rec, "card1": c},
            })
            fields = {k: v for k, v in rec.items() if k not in ("id", "execution_id")}
            agy_mem.put(eid, **{**fields, "card1": c})
        if "antigravity" in silent:
            def _down(*_a, **_k):
                raise ConnectionError("Antigravity host down")
            for verb in ("session", "select", "changes", "card"):
                if hasattr(agy_feed, verb):
                    setattr(agy_feed, verb, _down)
        records_feed = MemoryRecords()
        records_feed.roots[program] = {
            "id": "11111111-aaaa-4111-8111-111111111111",
            "name": f"{program} Neon test #prog-root", "note": wf.note if wf is not None else "",
            "registry": reg, "children": [],
        }
        tenures = [
            {"program": program, "number": int(r.get("number") or 0), "session": oc_binding.row_session_id(r),
             "state": r.get("state") or "running", "since": T0}
            for r in reg if oc_binding.row_session_id(r)
        ]
        kind = "quick" if (wf is not None and oc_common.quick_policy(wf.note or "") is not None) else "full"
        s = make_meta_store(
            sessions=rows,
            programs=[{"handle": program, "name": "Neon test", "kind": kind, "registry": reg,
                       "note": wf.note if wf is not None else "", "status": "running"}],
            tenures=tenures,
            silent_feeds=silent,
            now=T0,
        )
        feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(),
                 "antigravity": agy_feed, "records": records_feed}
        return Meta(s, Seats(s), feeds=feeds, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", _open_agy_meta)
    from engine.room import Room

    def opened(cls, path=None):
        meta = _open_agy_meta()
        return Room.over(meta.store, meta=meta, seats=meta.seats, clock=meta.clock)
    monkeypatch.setattr(Room, "open", classmethod(opened))


@pytest.fixture
def agy_env(tmp_path, monkeypatch):
    host = FakeAgyHost(tmp_path)
    wf = FakeWorkflowy(root_note())
    # W4-A: the root's pre-cutover registry lands in the one tenure authority, so the launch reads history from it.
    seed_authority(wf.note)
    _wire_agy_room(monkeypatch, host, wf)
    star_path = tmp_path / "library" / "app-marks" / "session-pins.json"
    config = tmp_path / "history-settings.json"
    config.write_text(json.dumps({"library_dir": str(tmp_path / "library"), "lock_dir": str(tmp_path / "locks")}))
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(config))
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_agy, "wait_ready", lambda h, eid, **k: h.call("antigravity", operation="state", execution_id=eid))
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: (_ for _ in ()).throw(
        oc_backend.SeatError("no Claude host in offline agy test", oc_backend.EXIT_NO_HOST)))
    monkeypatch.setattr(oc_launch, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_common, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: wf)
    monkeypatch.setattr(oc_launch, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_launch, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_launch, "inbox_watch", lambda *a, **k: None)
    monkeypatch.setattr(oc_card, "resume_card", lambda *a, **k: None)

    def refuse(*a, **k):
        raise AssertionError("OpenCode session API must never be called for an Antigravity Conductor")

    for name in ("oc_create_session", "oc_prompt", "confirm_prompt", "oc_update_session", "oc_request"):
        monkeypatch.setattr(oc_launch, name, refuse)

    return SimpleNamespace(host=host, wf=wf, pins=SessionPins(star_path), tmp_path=tmp_path)


def registry_from_note(note, history=None):
    """Parse a root note's raw ``program_interface`` block (W4-A retired the compat reader; same return shape)."""
    from oc_view import extract_yaml_block
    block = extract_yaml_block(note, "program_interface") or {}
    interface = block.get("program_interface") if isinstance(block, dict) else {}
    interface = interface if isinstance(interface, dict) else {}
    return interface, list(interface.get("sessions") or [])


def seed_authority(note, *, program=PROG, live=(), gone=()):
    """Rewrite the test store's ``seats_tenures`` from ``note`` and index one stored card per ``live``/``gone`` id.

    W4-A makes the engine store's ``seats_tenures`` the one registry, and a tenure's holder reads live only while the
    store's own index carries its stored card on a readable backend. A test that shapes the registry by rewriting
    ``wf.note`` must reseed the authority from the new note in the same test, and a self-resume's predecessor needs its
    card there to be found live (``live``) or provably dead (``gone``)."""
    from engine.meta import _lifecycle, index
    from fixtures.w1_fixtures import T0, make_card1, prepare_file_store, seed_tenures_from_note
    store = prepare_file_store()
    with store.write("seats") as tx:
        tx.execute("DELETE FROM seats_tenures")
        seed_tenures_from_note(tx, note, program)
    cards = []
    for sid in (*live, *gone):
        alive = sid in live
        card = make_card1(sid, phase="running" if alive else "gone", owner_gone=not alive, program=program,
                          lifetime_class="conductor", role="conductor")
        cards.append(_lifecycle({"id": sid, "backend": "antigravity", "program": program, "kind": "conductor",
                                 "role": "conductor", "created": T0, "recency": T0, "updated_at": T0,
                                 "facts": {"card1": card}, "busy": 0, "tracked": 1, "archived": 0,
                                 "place": "UNPLACED"}, now=T0))
    with store.write("meta") as tx:
        index.put_sessions(tx, cards)
        for feed in ("claude", "opencode", "antigravity", "workflowy", "opencode.history"):
            index.set_cursor(tx, feed, "0", now=T0)
    store.close()


def make_args(**kw) -> SimpleNamespace:
    base = dict(
        program=PROG, seeded=False, resume=True, brief=[], authority=AUTH, model=MODEL,
        self_resume=False, variant=VARIANT, target=None, quick=False, human_present=False,
        name=None, force=False, dry_run=False, purpose=None, owed=None, handoff_facts_file=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def run_launch(**kw) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = asyncio.run(oc_launch.run(make_args(**kw)))
    return code, buf.getvalue()


# ----------------------------------------------------------------------------- B1 · Prompt composer


def test_b1_agy_conductor_prompt_composes_strictly_with_doctrine_and_persona_override():
    composed = sp.compose_agy_conductor_prompt(strict=True)
    via_agy = agy_mod.compose_conductor_prompt(strict=True)
    assert composed == via_agy
    assert composed["kind"] == "agy-conductor"
    assert composed["agent"] == "conductor"
    assert composed["doctrine_source"].endswith("agents/prompts/conductor.md")
    assert Path(composed["doctrine_source"]).is_file()
    assert not composed["warnings"]
    assert not composed["drifted"]
    assert not composed["drift"]

    text = composed["text"]
    # Conductor doctrine (INIT & QUICK PROGRAM), not quick-worker doctrine
    assert "[ap:QE4RXD]" in text
    assert "[ap:XUWU84]" in text
    assert "quick-worker" not in str(composed["sources"])
    # Explicit coding-persona override for systemPrompt.append
    assert "systemPrompt.append" in text
    assert "Never edit repository code" in text
    assert "availability is not implementation authority" in text
    assert "invoke_subagent" in text
    # Native Antigravity mechanics & handover
    assert "mcp_workflowy_node" in text
    assert "mcp_context_context_status" in text
    assert "run_command" in text
    assert "WaitMsBeforeAsync: 500" in text and "IsDaemon: false" in text
    assert 'Never\n  poll `manage_task` `Action: "status"`' in text
    assert "oc_self_resume.sh" in text
    assert "BEGIN TOOL RESULT DATA" in text
    # No unadapted Claude or OpenCode tool assumptions
    assert "mcp__workflowy__node" not in text
    assert "mcp__context__context_status" not in text
    assert "OpenCode's own" not in text


def test_b1_agy_conductor_prompt_carries_no_worker_only_doctrine_and_stays_under_26000_bytes():
    """Unit 2 C2: the composed worker_doctrine with its worker-only container slots omitted keeps a Neon Conductor
    lean under 26,000 bytes; the guardrails, pagination and the persona override stay."""
    composed = sp.compose_agy_conductor_prompt(strict=True)
    text = composed["text"]
    assert composed["bytes"] == len(text.encode("utf-8")) <= 26_000, f"{composed['bytes']} B"
    for gone in ("First, a heads-up", "## Loading an Anchor Point", "### The calls you actually make",
                 "file search = Slice Catalog", "### How a worker finishes", "When context runs low",
                 "## Oversized tool output", "@beacon["):
        assert gone not in text, gone
    assert "PAGINATION IS ACTIVE" in text and "scripts/headless_chrome.sh" in text
    assert "`record_kind` go through parameters" in text and "config/record_kinds.toml" in text
    assert "RUNTIME OVERRIDE — YOU ARE AN ANTIGRAVITY PROGRAM CONDUCTOR" in text


def test_b1_agy_conductor_prompt_drift_warns_without_refusing_unless_strict(tmp_path):
    drifted_agent = tmp_path / "conductor.md"
    drifted_agent.write_text("---\ndescription: test\n---\nReworded body with no matching anchors.\n", encoding="utf-8")
    res = sp.compose_agy_conductor_prompt(strict=False, agent_source=drifted_agent)
    assert res["drifted"] == ["slot_missing:native_context", "slot_missing:native_conductor_wait"]
    assert len(res["drift"]) == 2
    assert all("PROMPT SLOT DRIFT" in w for w in res["drift"])
    assert "Reworded body with no matching anchors." in res["text"]      # non-blocking, text-preserving recovery
    with pytest.raises(prompt_composer.PromptSlotError, match="PROMPT SLOT DRIFT"):
        sp.compose_agy_conductor_prompt(strict=True, agent_source=drifted_agent)


def test_b1_claude_conductor_prompt_remains_unchanged():
    claude = sp.compose_conductor_prompt(strict=True)
    assert claude["kind"] == "conductor"
    assert "mcp__workflowy__node" in claude["text"]
    assert "mcp__context__context_status" in claude["text"]
    assert "RUNTIME OVERRIDE — YOU ARE AN ANTIGRAVITY" not in claude["text"]


# ----------------------------------------------------------------------------- B2 · oc_launch


def test_b2_ignition_harness_and_stamp_for_antigravity():
    assert oc_launch._IGNITION_HARNESS["antigravity"] == "Antigravity"
    ign = oc_launch.compose_ignition(PROG, False, 1, False, [], MODEL, VARIANT)
    assert ign.endswith(" Your model: Gemini (antigravity/gemini-4-neon, xhigh); harness: Antigravity.")
    qign = oc_launch.compose_quick_ignition(PROG, "[ap:JOB001]", False, 1, False, MODEL, VARIANT)
    assert qign.endswith(" Your model: Gemini (antigravity/gemini-4-neon, xhigh); harness: Antigravity.")


def test_b2_launched_by_supports_agy_env_and_nearest_runtime(monkeypatch):
    assert oc_launch.launched_by({"AGY_CONTEXT_EXECUTION_ID": AGY_1}) == AGY_1
    assert oc_launch.launched_by({"AGY_CONTEXT_EXECUTION_ID": "agy-not-a-uuid"}) is None
    # When both Claude and Antigravity env vars are inherited, nearest_runtime decides
    both = {"CC_CONTEXT_EXECUTION_ID": CC_1, "AGY_CONTEXT_EXECUTION_ID": AGY_1}
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: "antigravity")
    assert oc_launch.launched_by(both) == AGY_1
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: "claude")
    assert oc_launch.launched_by(both) == CC_1
    # Unknown ancestry keeps existing Claude-first fallback
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: None)
    assert oc_launch.launched_by(both) == CC_1
    assert oc_launch.launched_by({"AGY_CONTEXT_EXECUTION_ID": AGY_1, "OPENCODE_SESSION_ID": "ses_abc"}) == AGY_1


def test_b2_agy_binding_replaces_null_sid_and_parses_through_row_binding():
    line = oc_launch.agy_binding(2, "    ", AGY_2, "acknowledged", MODEL, VARIANT)
    assert "opencode_session_id" not in line
    assert f'execution: {{backend: antigravity, id: "{AGY_2}", model: "{MODEL}", variant: "{VARIANT}"}}' in line
    note = root_note(OLD_ROW + RESERVED_ROW).replace(
        "- number: 2\n      opencode_session_id: null   # reserved by hand at seeding",
        line,
        1,
    )
    _, rows = registry_from_note(note, history=False)
    row2 = next(r for r in rows if r["number"] == 2)
    assert oc_binding.row_binding(row2) == ("antigravity", AGY_2)
    assert oc_launch.model_from_binding(oc_launch.binding_line(note, 2)) == (MODEL, VARIANT)


@pytest.mark.parametrize("variant", ["xhigh", "high"])
def test_b2_full_launch_flow_enforces_mou3w0_label_contract_and_binds_execution(agy_env, monkeypatch, variant):
    monkeypatch.setattr(oc_agy, "new_execution_id", lambda: AGY_2)
    # OpenCode being completely unavailable must not block an Antigravity Conductor launch
    monkeypatch.setattr(oc_launch, "oc_sessions", lambda: (_ for _ in ()).throw(RuntimeError("opencode down")))
    agy_env.wf.note = quick_root_note()
    seed_authority(agy_env.wf.note)

    code, out = run_launch(seeded=True, resume=False, quick=True, target=0.80, json=True, variant=variant)
    assert code == 0, out
    assert f"sid: {AGY_2}" in out
    assert "Antigravity" in out and "row -001 (" in out and "bound" in out
    import oc_receipt
    receipt = oc_receipt.read_receipt(out)
    assert receipt is not None
    assert receipt["outcome"] == "ok"
    assert receipt["session"] == AGY_2
    assert receipt["allocation"] == "created"
    assert receipt["ignited"] is True
    assert receipt["bound"] is True
    assert receipt["row"] == 1

    # Inspect the exact launch payload sent to the Antigravity host
    launch_calls = [p for op, p in agy_env.host.calls if op == "launch"]
    assert len(launch_calls) == 1
    lp = launch_calls[0]
    assert lp["host_uuid"] == AGY_2[4:]
    assert lp["model"] == "gemini-4-neon"
    assert lp["effort"] == variant
    assert lp["agent"] == "conductor"
    assert lp["program"] == PROG
    assert lp["socket"] is None
    assert lp["context_target"] == 0.80
    assert "RUNTIME OVERRIDE — YOU ARE AN ANTIGRAVITY PROGRAM CONDUCTOR" in lp["system_prompt"]
    # MOU3W0 launch-label contract: standing_role='conductor', result_required='false', NEVER labels.kind
    labels = lp["labels"]
    assert labels["standing_role"] == "conductor"
    assert labels["result_required"] == "false"
    assert "kind" not in labels
    assert labels["program_core"] == "PROG01"
    assert labels["registry_n"] == 1
    assert labels["row"] == "CONDUCTOR"
    assert labels["stamp_v"] == 1
    assert agy_env.host.records[AGY_2]["role"] == "worker"

    # Verify ignition was delivered via oc_agy.deliver
    send_calls = [p for op, p in agy_env.host.calls if op == "send"]
    assert len(send_calls) == 1
    assert send_calls[0]["execution_id"] == AGY_2
    assert "Read [ap:XUWU84] and follow it." in send_calls[0]["original"]
    assert "harness: Antigravity." in send_calls[0]["original"]

    # Verify the mirror row is bound as execution: {backend: antigravity, id: AGY_2} with NO opencode_session_id,
    # and the successor's model facts are on its tenure row (W4-A: seats_tenures is the registry of record).
    _, rows = registry_from_note(agy_env.wf.note, history=False)
    assert len(rows) == 1
    assert oc_binding.row_binding(rows[0]) == ("antigravity", AGY_2)
    assert "opencode_session_id" not in rows[0]
    from engine.room import Room
    room = Room.open()
    try:
        authority = oc_common.all_tenures(room, PROG)
    finally:
        room.store.close()
    assert len(authority) == 1
    assert (authority[0]["model"], authority[0]["variant"]) == (MODEL, variant)


@pytest.mark.parametrize("variant", ["xhigh", "high"])
def test_b2_dry_run_writes_nothing_and_does_not_call_launch_or_opencode(agy_env, variant):
    agy_env.wf.note = quick_root_note()
    seed_authority(agy_env.wf.note)
    code, out = run_launch(seeded=True, resume=False, quick=True, dry_run=True, variant=variant)
    assert code == 0
    assert "DRY RUN" in out
    assert "backend: ANTIGRAVITY" in out
    assert "POST /api/session" not in out
    assert '"standing_role": "conductor"' in out
    assert '"result_required": "false"' in out
    assert '"kind":' not in out
    assert not agy_env.wf.writes
    assert not any(op == "launch" for op, _ in agy_env.host.calls)


def test_b2_launch_refuses_to_ignite_if_host_record_violates_label_contract(agy_env, monkeypatch):
    monkeypatch.setattr(oc_agy, "new_execution_id", lambda: AGY_2)
    agy_env.wf.note = quick_root_note()
    seed_authority(agy_env.wf.note)

    def bad_launch(host, **params):
        rec = {
            "execution_id": AGY_2, "role": "worker", "model": "gemini-4-neon", "effort": "xhigh",
            "program": PROG, "generation": 1, "ready": True,
            "labels": {**params["labels"], "kind": "conductor"},  # disallowed!
        }
        host.records[AGY_2] = rec
        return rec

    agy_env.host.launch_override = bad_launch
    code, out = run_launch(seeded=True, resume=False, quick=True)
    assert code == 2
    assert "NOT VERIFIED" in out and "kind" in out
    assert not any(op == "send" for op, _ in agy_env.host.calls)


def test_b2_adopts_earlier_unbound_agy_conductor_and_refuses_bad_one(agy_env):
    agy_env.wf.note = root_note(OLD_ROW + RESERVED_ROW)
    agy_env.host.add_record(
        AGY_2,
        labels={
            "program": PROG, "program_core": "PROG01", "registry_n": 2,
            "standing_role": "conductor", "result_required": "false",
            "title": f"{PROG}-002 · Claude Conductor test",
        },
        last_input_uuid="99999999-9999-4999-8999-999999999999",
    )
    code, out = run_launch()
    assert code == 0, out
    assert "adopted session" in out and f"sid: {AGY_2}" in out
    assert not any(op in ("launch", "send") for op, _ in agy_env.host.calls)
    _, rows = registry_from_note(agy_env.wf.note, history=False)
    row2 = next(r for r in rows if r["number"] == 2)
    assert oc_binding.row_binding(row2) == ("antigravity", AGY_2)


def test_b2_busy_agy_conductor_refuses_second_launch_until_idle(agy_env):
    agy_env.wf.note = root_note(agy_row(1, AGY_1, state="running"))
    seed_authority(agy_env.wf.note, live=[AGY_1])
    agy_env.host.add_record(AGY_1, phase="running", own_turn="running", fully_idle=False)
    buf = io.StringIO()
    with redirect_stdout(buf), pytest.raises(SystemExit, match="no second active conductor"):
        asyncio.run(oc_launch.run(make_args()))
    assert "holder_turn_live" in buf.getvalue()
    assert not agy_env.wf.writes


@pytest.mark.parametrize("base_effort, requested, expected", [
    ("xhigh", None, "xhigh"),
    ("high", None, "high"),
    ("xhigh", "high", "high"),
])
def test_b2_self_resume_from_agy_predecessor_inherits_model_target_and_hands_over(
        agy_env, monkeypatch, base_effort, requested, expected):
    """Fresh-successor handover works even before KAGHVA Piece D adds Meta's Antigravity feed."""
    agy_env.wf.note = root_note(agy_row(1, AGY_1, state="running", variant=base_effort))
    seed_authority(agy_env.wf.note, live=[AGY_1])
    agy_env.host.add_record(
        AGY_1, phase="running", own_turn="running", fully_idle=False, context_target=0.82, effort=base_effort,
    )
    monkeypatch.setattr(oc_agy, "new_execution_id", lambda: AGY_2)

    code, out = run_launch(self_resume=True, resume=True, authority=None, model=None, variant=requested, target=None)
    assert code == 0, out
    assert "predecessor tenure -001 ended" in out
    assert f"sid: {AGY_2}" in out
    # Successor inherits the predecessor's model and target; an explicit variant overrides inheritance.
    launch_call = next(p for op, p in agy_env.host.calls if op == "launch")
    assert launch_call["model"] == "gemini-4-neon"
    assert launch_call["effort"] == expected
    assert launch_call["context_target"] == 0.82
    assert "kind" not in launch_call["labels"]
    assert launch_call["labels"]["standing_role"] == "conductor"
    # W4-A: the root carries the bounded two-row human mirror [predecessor, open]; the authority keeps the history.
    _, mirror_rows = registry_from_note(agy_env.wf.note, history=False)
    assert [int(r["number"]) for r in mirror_rows] == [1, 2]
    assert [r["state"] for r in mirror_rows] == ["stopped", "running"]
    assert oc_binding.row_binding(mirror_rows[1]) == ("antigravity", AGY_2)
    from engine.room import Room
    room = Room.open()
    try:
        authority = oc_common.all_tenures(room, PROG)
    finally:
        room.store.close()
    successor = next(r for r in authority if int(r.get("number") or 0) == 2)
    assert successor["tenure_state"] == "open"
    assert (successor["model"], successor["variant"]) == (MODEL, expected)


def test_b2_self_resume_refuses_when_newest_agy_predecessor_is_gone(agy_env, monkeypatch):
    agy_env.wf.note = root_note(agy_row(1, AGY_1, state="running"))
    # The authority's open tenure names AGY_1, whose stored card proves it gone -> no live predecessor.
    seed_authority(agy_env.wf.note, gone=[AGY_1])
    with pytest.raises(SystemExit, match="no live predecessor to resume from"):
        asyncio.run(oc_launch.run(make_args(self_resume=True, resume=True, authority=None, model=None, variant=None)))
    assert not agy_env.wf.writes


# ----------------------------------------------------------------------------- B4 · conductor_bookkeeping


def test_b4_handoff_report_body_emits_antigravity_execution_and_keeps_claude_opencode():
    def _body_for(session_row):
        plan = {
            "program": PROG,
            "session": session_row,
            "state": {"handle": "[ap:STATE1]"},
            "input": {
                "id": "h1", "session_number": 1, "occasion": "context_threshold",
                "report": {"observed_state": "in_progress", "summary": "Handing off cleanly.",
                           "deliverables": [], "evidence": []},
            },
        }
        return cb._handoff_report_body(plan, sizes={"state": {"bytes_before_tidy": 10}}, recorded_at="2026-12-05T22:00:00Z",
                                       author="Conductor -001", human="[ap:HUM001]")

    agy_body = _body_for({"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}})
    assert f"id: {AGY_1}" in agy_body and "backend: antigravity" in agy_body
    assert "opencode_session_id: null" in agy_body

    cc_body = _body_for({"number": 1, "execution": {"backend": "claude", "id": CC_1}})
    assert f"id: {CC_1}" in cc_body and "backend: claude" in cc_body

    oc_body = _body_for({"number": 1, "opencode_session_id": "ses_abc123"})
    assert "opencode_session_id: ses_abc123" in oc_body and "execution:" not in oc_body


def test_b4_handoff_native_evidence_and_reconcile_handoff_for_antigravity(tmp_path, monkeypatch):
    host = FakeAgyHost(tmp_path)
    host.add_record(
        AGY_2,
        phase="running",
        labels={
            "program": PROG, "program_core": "PROG01", "registry_n": 2,
            "standing_role": "conductor", "result_required": "false",
            "title": f"{PROG}-002 · Neon test",
        },
        last_input_uuid="22222222-2222-4222-8222-222222222222",
    )
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)

    wf = FakeWorkflowy(root_note(agy_row(1, AGY_1, state="stopped") + agy_row(2, AGY_2, state="registered")))
    # W4-A: the tenures the handover reconciles against are read from the engine store's seats_tenures.
    seed_authority(wf.note)
    rt = cb.BookkeepingRuntime(wf=wf)

    # _handoff_native_evidence verifies MOU3W0 labels on read-only oc_agy.state
    ev = asyncio.run(rt._handoff_native_evidence(AGY_2, number=2, program=PROG))
    assert ev["identity_verified"] is True
    assert ev["first_send"] == "22222222-2222-4222-8222-222222222222"
    assert ev["phase"] == "running"

    # A record that violates MOU3W0's contract by setting labels.kind is NOT verified
    host.records[AGY_2]["labels"]["kind"] = "conductor"
    bad_ev = asyncio.run(rt._handoff_native_evidence(AGY_2, number=2, program=PROG))
    assert bad_ev["identity_verified"] is False
    host.records[AGY_2]["labels"].pop("kind")

    # reconcile_handoff reads AGY_2 from the self-resume Contract C receipt and verifies bound successor
    import oc_receipt
    owner_rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "ok", session=AGY_2, agent="conductor", root=PROG, row=2,
        allocation="created", ignited=True, bound=True))
    journal = SimpleNamespace(
        program=PROG,
        plan={"session": {"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}},
              "input": {"session_number": 1}},
    )
    receipt = {
        "number": 2,
        "argv": ["launch", PROG, "--self-resume", "--json"],
        "output": f"CREATED {AGY_2}  title label: '{PROG}-002 · Neon test' · Antigravity\n"
                  f"ignition acknowledged: message 2222\n"
                  f"✅ bound: row -002.execution {{backend: antigravity}} = {AGY_2}\n"
                  f"LAUNCHED · {PROG}-002 · Neon test\n  sid: {AGY_2}\n{owner_rec}\n",
        "child_finished": True,
    }
    res = asyncio.run(rt.reconcile_handoff(journal=journal, receipt=receipt))
    assert res["status"] == "bound" and res["target"] == AGY_2
    assert res["native_evidence"]["owner_receipt"] is True

    # Inventory reconciliation when output contains no id and row -002 is not yet bound
    wf.note = root_note(agy_row(1, AGY_1, state="running") + RESERVED_ROW)
    seed_authority(wf.note)
    receipt_no_out = {"number": 2, "argv": ["launch", PROG, "--self-resume"], "output": "", "child_finished": True}
    res2 = asyncio.run(rt.reconcile_handoff(journal=journal, receipt=receipt_no_out))
    assert res2["target"] == AGY_2
    assert res2["phase"] == "ignited"
    assert res2["native_evidence"]["identity_verified"] is True

    # Absence proven when host inventory has no row-2 candidate
    host.records.clear()
    res3 = asyncio.run(rt.reconcile_handoff(journal=journal, receipt=receipt_no_out))
    assert res3["status"] == "absent" and res3["absence_proven"] is True


def test_b4_record_handoff_successor_writes_antigravity_backend_and_execution(monkeypatch):
    state_note = (
        "```yaml\nconductor_state:\n  version: 1\n"
        "  handoff:\n    in_progress: true\n```\n"
    )
    wf = FakeWorkflowy(state_note)
    wf.notes["[ap:STATE1]"] = {"name": "ConductorState", "note": state_note}
    rt = SimpleNamespace(wf=wf)
    captured = {}

    async def fake_state_phase(journal, phase, desired, *, runtime, baseline):
        captured["phase"] = phase
        captured["desired"] = desired

    monkeypatch.setattr(cb, "_state_phase", fake_state_phase)
    receipt = {
        "status": "bound", "number": 2, "target": AGY_2,
        "seated_at": "2026-12-05T22:05:00Z", "predecessor_archived": True,
    }
    journal = SimpleNamespace(
        program=PROG,
        operation="handoff",
        plan={"state": {"handle": "[ap:STATE1]", "key": "conductor_state"},
              "input": {"session_number": 1}},
        data={"produce": {"report": "[ap:REP001]"}, "phases": {}, "effects": {}, "successor": receipt},
        save=lambda: None,
    )
    asyncio.run(cb._handoff_successor_record(journal, runtime=rt))
    succ = captured["desired"]["handoff"]["successor"]
    assert succ["backend"] == "antigravity"
    assert succ["execution"] == {"backend": "antigravity", "id": AGY_2}
    assert "opencode_session_id" not in succ


# ----------------------------------------------------------------------------- B5 · oc_freeze.live_sessions


def test_b5_freeze_live_sessions_recognises_live_and_idle_agy_conductors(tmp_path, monkeypatch):
    host = FakeAgyHost(tmp_path)
    host.add_record(AGY_1, phase="running", own_turn="running", fully_idle=False)
    host.add_record(AGY_2, phase="done", own_turn="idle", fully_idle=True,
                    labels={"program": PROG, "program_core": "PROG01", "registry_n": 2,
                            "standing_role": "conductor", "result_required": "false"})

    # Mock Claude and OpenCode halves cleanly; wire isolated real Store/Meta/Room evidence over FakeAgyHost
    _wire_agy_room(monkeypatch, host)
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    import oc_claude_view
    monkeypatch.setattr(oc_claude_view, "asked_rows", lambda *a, **k: [])
    monkeypatch.setattr(oc_claude_view, "program_members", lambda *a, **k: {})
    import oc_view_now
    monkeypatch.setattr(oc_view_now, "window_inventory",
                        lambda *a, **k: SimpleNamespace(sessions=[], notes=[]))

    registry = [
        {"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}, "state": "running"},
        {"number": 2, "execution": {"backend": "antigravity", "id": AGY_2}, "state": "stopped"},
    ]
    res = oc_freeze.live_sessions(PROG, registry)
    assert res["readable"] is True
    by_id = {s["id"]: s for s in res["sessions"]}
    assert by_id[AGY_1]["backend"] == "antigravity"
    assert by_id[AGY_1]["role"] == "conductor"
    assert by_id[AGY_1]["live"] is True
    assert by_id[AGY_1]["why"] == "turn running"
    assert by_id[AGY_2]["backend"] == "antigravity"
    assert by_id[AGY_2]["live"] is False

    # Unreachable Antigravity host with an agy- registry row marks readable=False (A-3 safe)
    _wire_agy_room(monkeypatch, host, silent=("antigravity",))
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: (_ for _ in ()).throw(
        oc_backend.SeatError("host down", oc_backend.EXIT_NO_HOST)))
    monkeypatch.setattr(oc_agy, "supported", lambda h: False)
    res_down = oc_freeze.live_sessions(PROG, [{"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}}])
    assert res_down["readable"] is False
    assert any("Antigravity host does not answer" in n for n in res_down["notes"])


def test_earlier_conductor_ignores_a_dead_preinput_failed_start():
    """A transient mcp_preload_failed must not wedge the row.

    The native owner closed and proved the prompt was never written, so there is no Conductor to bind and no state to
    reconcile: `earlier_conductor` must report "nothing here" so a re-run is allowed. Before this, one timeout made
    every relaunch refuse as registry/host OUT OF SYNC until a human edited the note (found by the Piece G proof).
    """
    dead = {
        "execution_id": "agy-3da3df4a-9d6c-45e7-9eb3-48e312437f37", "role": "worker",
        "owner": "gone", "program": PROG, "model": "gemini-4-neon", "effort": "xhigh",
        "last_input_uuid": None, "last_input_at": None,
        "terminal_error": {"category": "runtime", "message": "Native MCP preload failed before first input"},
        "start_failure": {"code": "mcp_preload_failed", "never_written": True, "closed": True},
        "labels": {"standing_role": "conductor", "result_required": "false", "registry_n": 1, "title": "T",
                   "program": PROG, "socket": "[ap:TEST01]"},
    }
    rec, problems = oc_launch.earlier_conductor(
        {dead["execution_id"]: dead}, program=PROG, n=1,
        model_id="gemini-4-neon", variant="xhigh", backend="antigravity")
    assert rec is None and problems == [], (rec, problems)


def test_earlier_conductor_still_flags_a_live_unignited_antigravity_row():
    """The exclusion is narrow: an owned session that never ignited is still a row a human must settle."""
    live = {
        "execution_id": "agy-11111111-2222-4333-8444-555555555555", "role": "worker",
        "owner": "owned", "program": PROG, "model": "gemini-4-neon", "effort": "xhigh",
        "last_input_uuid": None, "last_input_at": None, "terminal_error": None, "start_failure": None,
        "labels": {"standing_role": "conductor", "result_required": "false", "registry_n": 1, "title": "T",
                   "program": PROG, "socket": "[ap:TEST02]"},
    }
    rec, problems = oc_launch.earlier_conductor(
        {live["execution_id"]: live}, program=PROG, n=1,
        model_id="gemini-4-neon", variant="xhigh", backend="antigravity")
    assert rec is not None
    assert any("no ignition was ever accepted" in p for p in problems), problems


AGY_DEAD = "agy-33333333-3333-4333-8333-333333333333"
AGY_FRESH = "agy-44444444-4444-4444-8444-444444444444"


def _dead_preinput_labels(n: int = 2) -> dict:
    return {
        "program": PROG, "program_core": "PROG01", "registry_n": n,
        "standing_role": "conductor", "result_required": "false",
        "title": f"{PROG}-{n:03d} · Neon test", "launched_by": AGY_1,
    }


def _add_dead_preinput(host, eid: str = AGY_DEAD, n: int = 2) -> dict:
    """The live TE5SN4 -010 shape: state closed, owner gone, preload failure, no input."""
    return host.add_record(
        eid, owner="gone", state="closed", phase="attention",
        last_input_uuid=None, last_input_at=None,
        terminal_error={"category": "runtime", "message": "Native MCP preload failed before first input"},
        start_failure={"code": "mcp_preload_failed", "never_written": True, "closed": True},
        labels=_dead_preinput_labels(n),
    )


def test_agy_dead_before_input_excuses_a_closed_neon_start_the_claude_rule_does_not():
    """Claude's dead_before_input requires state exited. A Neon no-input death is state closed."""
    dead = {
        "state": "closed", "owner": "gone", "last_input_uuid": None,
        "terminal_error": {"category": "runtime", "message": "preload"},
        "start_failure": {"code": "mcp_preload_failed", "never_written": True},
    }
    assert oc_launch.agy_dead_before_input(dead)
    assert not oc_launch.dead_before_input(dead)


def _self_resume_with_labelled_successor(agy_env, monkeypatch, *, fresh=AGY_FRESH):
    agy_env.wf.note = root_note(agy_row(1, AGY_1, state="running"))
    seed_authority(agy_env.wf.note, live=[AGY_1])
    agy_env.host.add_record(
        AGY_1, phase="running", own_turn="running", fully_idle=False, context_target=0.82,
    )
    monkeypatch.setattr(oc_agy, "new_execution_id", lambda: fresh)
    return make_args(self_resume=True, resume=True, authority=None, model=None, variant=None, target=None)


def test_self_resume_does_not_clash_on_a_dead_preinput_agy_start(agy_env, monkeypatch):
    """The clash check must share earlier_conductor's excuse, or a dead Neon start wedges every re-run,
    including a backend switch (TE5SN4 -010, 2026-12-08). The dead record is left untouched."""
    args = _self_resume_with_labelled_successor(agy_env, monkeypatch)
    _add_dead_preinput(agy_env.host)
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = asyncio.run(oc_launch.run(args))
    out = buf.getvalue()
    assert code == 0, out
    assert "OUT OF SYNC" not in out
    assert f"sid: {AGY_FRESH}" in out
    assert agy_env.host.records[AGY_DEAD]["owner"] == "gone"
    assert not agy_env.host.records[AGY_DEAD].get("last_input_uuid")


def test_self_resume_still_refuses_a_live_unignited_agy_label(agy_env, monkeypatch):
    """The exclusion is narrow: an owned never-ignited label is still a clash a human must settle."""
    args = _self_resume_with_labelled_successor(agy_env, monkeypatch)
    agy_env.host.add_record(
        AGY_DEAD, owner="owned", state="ready", phase="done",
        last_input_uuid=None, last_input_at=None, terminal_error=None, start_failure=None,
        labels=_dead_preinput_labels(2),
    )
    buf = io.StringIO()
    with redirect_stdout(buf), pytest.raises(SystemExit, match="OUT OF SYNC"):
        asyncio.run(oc_launch.run(args))
    assert "already carries" in buf.getvalue()
    assert not any(op == "launch" for op, _ in agy_env.host.calls)


def test_reconcile_handoff_replaces_an_agy_start_dead_before_input(tmp_path, monkeypatch):
    """Inventory and stored-target paths both excuse a row-stamped Neon no-input death. It is replaceable,
    not a doubtful successor and not an unverified candidate, even though launched_by names the predecessor."""
    host = FakeAgyHost(tmp_path)
    _add_dead_preinput(host)
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: host)
    wf = FakeWorkflowy(root_note(agy_row(1, AGY_1, state="running") + RESERVED_ROW))
    seed_authority(wf.note)
    rt = cb.BookkeepingRuntime(wf=wf)
    journal = SimpleNamespace(
        program=PROG,
        plan={"session": {"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}},
              "input": {"session_number": 1}},
    )
    inventory = {"number": 2, "argv": ["launch", PROG, "--self-resume"], "output": "", "child_finished": True}
    res = asyncio.run(rt.reconcile_handoff(journal=journal, receipt=inventory))
    assert res["status"] == "dead" and res["lifecycle"] == "replaceable"
    assert res["dead_before_input"] == [AGY_DEAD] and not res.get("absence_proven")

    stored = {**inventory, "target": AGY_DEAD}
    res2 = asyncio.run(rt.reconcile_handoff(journal=journal, receipt=stored))
    assert res2["status"] == "dead" and res2["dead_before_input"] == [AGY_DEAD]
    assert "Antigravity record" in res2["evidence"]["basis"]
