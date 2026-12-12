"""Locked Phase 1 P2 boundary: ordinary parser and starter against a recording host.

The composer module and host are explicit integration fakes, not production
substitutes. No native binary, account, service or Workflowy effect is exercised.
"""
import copy
import json
import sys
import time
import types
import uuid

import pytest

import oc_agy
import oc_landing
import oc_backend
import oc_common
import oc_doorbell
import oc_seat
import oc_socket_wait
import seat_turn
from engine.meta import vocab
from claude_headless import antigravity as _antigravity_mod
from claude_headless.antigravity import work_status as native_status

ALIAS, SOCKET, PROGRAM = "quick-neon-xhigh", "[ap:JOB001]", "[ap:ROOT01]"


class RecordingHost:
    """Exact ABI fake with distinct registration, admission and native consumption."""
    health = {"protocol_version": 1, "antigravity_interface": 1, "antigravity_operations": ["changes", "resolve"]}

    def __init__(self):
        self.calls, self.rows, self.receipts, self.writes = [], {}, {}, []
        self.fail = {}
        self.lose_send = self.lose_launch = False
        self.setup = True
        self.socket_note = "Task\n\n## Result\nThe fake job landed.\n"
        self.version = 1

    def _card_row(self, eid):
        from test_turn_end_on_card import phase_card
        row = self.rows[eid]
        phase = row.get("phase") or "unknown"
        card = phase_card(phase, "neon", eid)
        if phase == "unknown":
            card["process"]["state"] = "unknown"
        elif row.get("owner") == "gone" and phase != "gone":
            card["process"]["state"] = "absent"
        elif row.get("owner") == "unknown":
            card["process"]["state"] = "unknown"
        card["generation"] = row.get("generation")
        card["native_id"] = row.get("native_session_id")
        card["episode"]["input"] = row.get("last_input_uuid")
        if row.get("delivery_attention"):
            card["faults"] = [*card.get("faults", []), {"code": "delivery_incomplete", "detail": None}]
        return {**row, "id": eid, "card1": card, "version": self.version, "card_version": self.version}

    def call(self, method, **params):
        assert method == "antigravity"
        op = params.pop("operation")
        self.calls.append((op, copy.deepcopy(params)))
        if op in self.fail:
            raise self.fail[op]
        if op == "launch":
            assert set(params) <= {"host_uuid", "model", "effort", "system_prompt", "doctrine_source", "agent",
                                   "program", "socket", "parent", "labels", "context_target"}
            assert set(params) >= {"host_uuid", "model", "effort", "system_prompt", "doctrine_source", "agent",
                                   "program", "socket", "parent", "labels"}
            eid = "agy-" + params["host_uuid"]
            first = json.loads(oc_seat.first_input_path(eid).read_text())
            uuid.UUID(first["message_id"])
            assert first["backend"] == "antigravity" and first["session"] == eid
            assert first["result_boundary"] == json.loads(params["labels"]["result_boundary"])
            assert first["result_boundary"]["message_uuid"] == first["message_id"]
            if getattr(self, "require_result_marker", True):
                assert first["result_boundary"]["marker"] in first["text"]
            self.rows.setdefault(eid, {
                **params, "execution_id": eid, "host_uuid": params["host_uuid"], "generation": 1,
                "backend": "antigravity", "role": "worker", "phase": "running" if self.setup else "starting",
                "ready": self.setup, "native_session_id": "native-not-the-host-uuid",
                "cwd": "/private/native/workspace", "created_at": 1800000000,
                "owner": "owned", "durability": "verified", "own_turn": "running",
                "tasks": {"coverage": "unknown", "items": []}, "wake_pending": None,
                "fully_idle": None, "active_response": None, "pending_inputs": [],
                "last_input_uuid": None, "pending_message_uuids": [], "delivery": {
                    "hook_coverage": "observed", "required_incomplete": False, "results": []}})
            if self.lose_launch:
                self.lose_launch = False
                raise oc_backend.SeatError("Registration reply lost", 5, lost=True)
            return self.rows[eid]
        if op == "resolve":
            assert set(params) == {"prefix"}
            matches = [eid for eid in self.rows if eid[4:].replace("-", "").startswith(params["prefix"])][:2]
            if len(matches) != 1:
                raise oc_backend.SeatError("The prefix is ambiguous" if matches else "No prefix matches",
                                          code="prefix_ambiguous" if matches else "prefix_not_found")
            return {"execution_id": matches[0]}
        if op == "changes":  # the stored feed, one page per call (both plain and card/1 held calls)
            assert set(params) <= {"since", "limit", "ids", "hold_ms"}
            wanted = params.get("ids")
            if wanted is not None:
                rows = [self._card_row(i) for i in wanted if i in self.rows]
                return {"rows": rows, "has_more": False, "store": "fixture",
                        "version": self.version, "writer": {"tick_age_ms": 1}}
            ids = sorted(self.rows)
            page = ids[params["since"]:params["since"] + params["limit"]]
            more = params["since"] + len(page) < len(ids)
            return {"rows": [self._card_row(i) for i in page], "has_more": more, "store": "fixture",
                    "version": params["since"] + len(page) if more else len(ids), "writer": {"tick_age_ms": 1}}
        if op == "select":
            assert params.get("by") == "execution_id"
            row = self.rows.get(params["value"])
            return {"rows": [row] if row is not None else [], "has_more": False, "next_after": None,
                    "version": self.version}
        if op == "list":
            if not params:
                raise oc_backend.SeatError("An unfiltered list needs a filter", code="unfiltered_list")
            assert set(params) <= {"socket", "execution_ids"} and params, "never an unfiltered list"
            rows = [r for r in self.rows.values() if
                    (not params.get("socket") or oc_backend.same_socket(r.get("socket"), params["socket"])) and
                    (not params.get("execution_ids") or r["execution_id"] in params["execution_ids"])]
            return {"rows": rows, "has_more": False, "next_after": None, "version": 1}
        eid = params["execution_id"]
        if op == "card":
            assert set(params) == {"execution_id"}
            if eid not in self.rows:
                return None
            return {"card": self._card_row(eid), "store": "fixture", "version": self.version,
                    "card_version": self.version, "writer": {"tick_age_ms": 1}}
        if op == "delivery":
            assert set(params) <= {"execution_id", "after", "limit"}
            row = self.rows.get(eid)
            if row is None:
                return None
            return {"results": list((row.get("delivery") or {}).get("results") or []),
                    "has_more": False, "next_after": None, "version": 1}
        if op == "state":
            assert set(params) == {"execution_id"}
            return self.rows.get(eid)
        if op == "receipt":
            assert set(params) == {"execution_id", "message_uuid"}
            return self.receipts.get((eid, params["message_uuid"]))
        if op == "context":
            assert set(params) == {"execution_id", "generation"}
            return {"ok": False, "reason": "No completed native invocation yet.",
                    "delivery": self.rows[eid]["delivery"]}
        if op == "send":
            assert set(params) <= {"execution_id", "generation", "message_uuid", "original", "submitted", "stamp"}
            assert params["original"] == params["submitted"]
            key = eid, params["message_uuid"]
            if key in self.receipts:
                old = self.receipts[key]
                if any(old[k] != params[k] for k in ("original", "submitted")):
                    raise oc_backend.SeatError("Changed duplicate input conflicts")
                return old
            receipt = {**params, "status": "accepted", "consumed": False, "completed": False}
            self.receipts[key] = receipt
            self.writes.append(copy.deepcopy(params))
            self.rows[eid]["last_input_uuid"] = params["message_uuid"]
            self.rows[eid]["pending_message_uuids"] = [params["message_uuid"]]
            self.rows[eid]["pending_inputs"] = [params["message_uuid"]]
            self.rows[eid]["active_response"] = "A native response is active"
            if self.lose_send:
                self.lose_send = False
                raise oc_backend.SeatError("Send reply lost", 5, lost=True)
            return receipt
        raise AssertionError(op)


def forbidden(*a, **k):
    raise AssertionError("The native id entered another backend")


@pytest.fixture
def host(monkeypatch):
    fake = RecordingHost()
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: fake)
    monkeypatch.setattr(seat_turn, "_host_client", lambda: fake)
    # Stub only prompt composition on the real module so card_writer's lazy antigravity imports keep working.
    def compose(agent, **kw):
        assert "source" not in kw, "Native composition must not read OpenCode's marker-free runtime copy"
        return {
            "text": "Complete doctrine fixture\nNative overlay fixture\n",
            "kind": "antigravity-quick-worker", "prompt_sha256": "1" * 64,
            "doctrine_source": str(_antigravity_mod.QUICK_SOURCE),
            "sources": [{"path": str(_antigravity_mod.QUICK_SOURCE), "sha256": "2" * 64}],
            "warnings": [], "drift": []}
    monkeypatch.setattr(_antigravity_mod, "compose_quick_worker_prompt", compose)
    for name, value in {
        "SocketRunNumber": lambda socket: None, "armed_commitment": lambda socket: None,
        "oc_status": lambda: (True, {}), "oc_sessions": lambda: [],
        "claude_busy_on_socket": lambda socket: [], "claude_sessions_on_socket": lambda socket: [],
        "manager_session": lambda: "361", "conductor_of": lambda program: ("ses_conductor", 5),
        "program_title_source": lambda socket: ("RESULT · P2 CLI · Leg 1", "session_role: IMPLEMENTER\n", ""),
        "quiet_socket_read": lambda socket: ("P2 ordinary CLI", "session_role: IMPLEMENTER\n", ""),
        "seal_warning": lambda program: None, "resolve_maps": lambda maps: maps,
        "oc_create_session": forbidden, "resolve_sid": forbidden, "wait_quick_mcp": forbidden,
        "send": forbidden,
    }.items():
        monkeypatch.setattr(oc_seat, name, value)
    monkeypatch.setattr(oc_socket_wait, "read_socket", lambda socket: fake.socket_note)
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda *a, **k: (None, None))
    return fake


def launch():
    return oc_seat.start_quick(agent=ALIAS, socket=SOCKET, program=PROGRAM,
                               map_handles=["[ap:MAP001]", "[ap:MAP002]"],
                               title="CLI task", row="IMPL.primary", line="P2 ordinary CLI")


def room_of(monkeypatch, host):
    """seat_turn's fresh Room read (Wave 1 D; test_oc_view_now.meta_of's shape): the fixture host's stored cards as
    the genuine in-memory Meta's Antigravity feed, its index stepped and every feed's cursor read, with an owned
    reader for each open_room() the production code opens."""
    import oc_meta
    from engine.meta import Meta, feeds as meta_feeds, index as meta_index
    from engine.store import Store
    memory = meta_feeds.MemoryAntigravity()
    for eid, record in host.rows.items():
        memory.put(eid, **{k: v for k, v in record.items() if k not in ("id", "execution_id")})
    feeds = {"claude": meta_feeds.MemoryClaude([]), "opencode": meta_feeds.MemoryOpenCode([]),
             "antigravity": meta_feeds.HostAntigravity(memory), "journal": meta_feeds.MemoryJournal(),
             "records": meta_feeds.MemoryRecords()}
    meta = Meta(Store.memory(), None, feeds=feeds, clock=time.time)
    assert meta.step(time.time())["errors"] == []
    with meta.store.write("meta") as tx:
        for backend in ("claude", "opencode", "workflowy", "antigravity", "opencode.history"):
            meta_index.set_cursor(tx, backend, "0", now=time.time())

    def open_meta(**kwargs):
        store = Store.memory()
        meta.store.db.backup(store.db)
        return Meta(store, meta.seats, feeds=meta.feeds, clock=meta.clock)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    return meta


def eid_of(host):
    return next(iter(host.rows))


@pytest.mark.parametrize("failures", [1, 2])
def test_logged_preload_failure_retries_only_one_never_written_start(host, monkeypatch, capsys, failures):
    original = host.call
    launches = []
    allocations = []

    def allocated(**identity):
        allocations.append(identity)
        assert identity["session"] == launches[-1]
        assert host.rows[identity["session"]]["ready"] is True
        assert not host.writes

    def start():
        return oc_seat.start_quick(agent=ALIAS, socket=SOCKET, program=PROGRAM, allocated=allocated)

    def call(method, **params):
        answer = original(method, **params)
        if params.get("operation") == "launch":
            launches.append(answer["execution_id"])
            if len(launches) <= failures:
                witness = {"pid": 100 + len(launches), "start_ticks": "fixture"}
                run = "/fixture/" + answer["host_uuid"]
                answer.update(
                    ready=False, phase="attention", owner="gone", state="setup failed",
                    run_dir=run, process_witness=witness,
                    owner_evidence={"process_witness": witness, "generation": 1, "run_dir": run,
                                    "process_checked": True, "process_absent": True, "lock_held": False},
                    start_failure={"code": "mcp_preload_failed", "never_written": True, "closed": True})
        return answer

    monkeypatch.setattr(host, "call", call)
    if failures == 2:
        with pytest.raises(oc_agy.McpPreloadFailed) as caught:
            start()
        assert caught.value.reason_code == "mcp_preload_failed"
        assert caught.value.execution_id == launches[-1]
    else:
        assert start() == launches[-1]
    assert len(launches) == 2 and launches[0] != launches[1]
    assert len(host.writes) == 2 - failures
    assert allocations == ([] if failures == 2 else [
        {"session": launches[-1], "socket": SOCKET, "agent": ALIAS}])
    assert capsys.readouterr().out.count("retrying once") == 1
    for eid in launches[:failures]:
        first = json.loads(oc_seat.first_input_path(eid).read_text())
        assert first["state"] == "never written" and first["start_failure"]["closed"] is True
        assert first["result_boundary"]["execution_id"] == eid
        assert not any(key[0] == eid for key in host.receipts)
    if failures == 1:
        first = json.loads(oc_seat.first_input_path(launches[-1]).read_text())
        assert host.writes[0]["message_uuid"] == first["message_id"]
        assert first["result_boundary"]["marker"] in host.writes[0]["submitted"]


def test_unclosed_preload_failure_never_replaces_a_possible_owner(host, monkeypatch):
    original = host.call

    def call(method, **params):
        answer = original(method, **params)
        if params.get("operation") == "launch":
            answer.update(ready=False, phase="attention", state="setup failed",
                          start_failure={"code": "mcp_preload_failed", "never_written": True, "closed": False})
        return answer

    monkeypatch.setattr(host, "call", call)
    with pytest.raises(oc_backend.SeatError) as caught:
        launch()
    assert not isinstance(caught.value, oc_agy.McpPreloadFailed)
    assert len(host.rows) == 1 and not host.writes


@pytest.mark.parametrize("interrupted", [
    {"owner": "gone", "phase": "attention"},
    {"owner": "unknown", "phase": "unknown"},
    {"owner": "owned", "phase": "attention",
     "protocol_unknown_reason": "observer attached during incomplete native setup; setup is not replayed"},
], ids=["owner gone", "owner unknown", "protocol unknown reason"])
def test_wait_ready_stops_polling_interrupted_closing_failed_start(host, interrupted):
    eid = launch()
    host.rows[eid].update(
        ready=False, state="closing failed start",
        start_failure={"code": "mcp_preload_failed", "never_written": True, "closed": False},
        reasons=["Native MCP preload failed before first input: context deadline exceeded"],
        **interrupted)
    sleeps = []

    def no_spin(_):
        sleeps.append(1)
        if len(sleeps) >= 3:
            raise AssertionError("wait_ready spun on an interrupted closing failed start")

    with pytest.raises(oc_backend.SeatError) as caught:
        oc_agy.wait_ready(host, eid, sleep=no_spin)
    assert not isinstance(caught.value, oc_agy.McpPreloadFailed)
    assert sleeps == []


def test_wait_ready_polls_owned_closing_failed_start_until_closed(host):
    eid = launch()
    host.rows[eid].update(
        ready=False, owner="owned", phase="attention", state="closing failed start",
        start_failure={"code": "mcp_preload_failed", "never_written": True, "closed": False})
    laps = []

    def progress(_):
        laps.append(1)
        if len(laps) == 2:
            host.rows[eid]["start_failure"]["closed"] = True
            host.rows[eid]["owner"] = "gone"
            host.rows[eid]["state"] = "setup failed"

    with pytest.raises(oc_agy.McpPreloadFailed) as caught:
        oc_agy.wait_ready(host, eid, sleep=progress)
    assert caught.value.execution_id == eid
    assert len(laps) == 2


def test_allocation_callback_records_native_identity_before_delivery(host):
    events = []

    def allocated(**identity):
        events.append(identity)
        assert identity["session"] in host.rows
        assert host.writes == []

    eid = oc_seat.start_quick(agent=ALIAS, socket=SOCKET, program=PROGRAM, allocated=allocated)
    assert events == [{"session": eid, "socket": SOCKET, "agent": ALIAS}]
    assert len(host.writes) == 1


def test_start_quick_agy_socket_result_false_omits_result_instructions(host):
    host.require_result_marker = False
    brief = "**Never** write in Workflowy (no `## Result`: write answer.md only)."
    eid = oc_seat.start_quick(agent=ALIAS, socket=SOCKET, program=PROGRAM,
                              attachment=brief, socket_result=False)
    first = json.loads(oc_seat.first_input_path(eid).read_text())
    row = host.rows[eid]
    assert brief in first["text"]
    assert "When you land this assignment's ## Result or PARTIAL" not in first["text"]
    assert "Result execution:" not in first["text"]
    assert first["result_boundary"]["execution_id"] == eid
    assert json.loads(row["labels"]["result_boundary"]) == first["result_boundary"]


def test_fresh_quick_map_levels_reach_the_native_first_message(host):
    assert oc_seat.main(["quick", "--agent", ALIAS, "--socket", SOCKET, "--program", PROGRAM,
                         "--map", "[ap:MAP001]", "--map-levels", "1", "--row", "IMPL.primary", "--no-wait"]) == 0
    first = json.loads(oc_seat.first_input_path(eid_of(host)).read_text())
    assert ("Your Project Map is [ap:MAP001], at reading level 1 only: render it in full once before you act; its "
            "standing rules bind you. Go no deeper unless your prompt asks.") in first["text"]


def test_backend_resume_capability_fact():
    assert oc_seat.backend_supports_resume("ses_abc123") is True
    assert oc_seat.backend_supports_resume("cc-00000000-1111-2222-3333-444444444444") is True
    assert oc_seat.backend_supports_resume("agy-00000000-1111-2222-3333-444444444444") is True


@pytest.mark.parametrize("alias,override,named", [
    ("quick-neon-xhigh", {"variant": "high"}, "xhigh"),            # a `high` request against the `xhigh` alias
    ("quick-neon-high", {"variant": "xhigh"}, "high"),             # an `xhigh` request against the `high` alias
    ("quick-neon-high", {"variant": "max"}, "high"),
    ("quick-neon-high", {"model": "antigravity/gemini-4-neon"}, "high"),   # no provider override through the alias
])
def test_alias_mismatch_names_the_alias_own_effort_never_a_hardcoded_level(monkeypatch, alias, override, named):
    """Unit 2 Neon `high`: the refusal reports the alias's registered effort (`choice['effort']`), so a `high` alias
    never claims to name `xhigh`. It comes before any host contact or first-input write."""
    monkeypatch.setattr(oc_seat.oc_agy, "connect", lambda **kw: pytest.fail("host contact"))
    monkeypatch.setattr(oc_backend, "connect", lambda *a, **kw: pytest.fail("host contact"))
    monkeypatch.setattr(oc_seat, "record_first_input", lambda *a, **kw: pytest.fail("first-input write"))
    with pytest.raises(oc_backend.SeatError,
                       match=f"this host-only alias names gemini-4-neon with {named} effort") as refused:
        oc_seat.start_quick_agy(agent=alias, socket=SOCKET, **override)
    message = str(refused.value)
    assert "provider overrides remain on their existing routes" in message
    for other in {"xhigh", "high"} - {named}:
        assert f"with {other} effort" not in message


def test_cli_quick_reports_the_alias_own_effort_on_a_mismatch(host, capsys):
    host_contact = host.calls
    code = oc_seat.main(["quick", "--agent", "quick-neon-high", "--socket", SOCKET, "--program", PROGRAM,
                         "--variant", "xhigh", "--no-wait"])
    out = capsys.readouterr()
    assert code == oc_backend.EXIT_ERROR and "names gemini-4-neon with high effort" in out.out + out.err
    assert "with xhigh effort" not in out.out + out.err
    assert not host_contact and not host.writes


@pytest.mark.parametrize("effort", ["xhigh", "high"])
def test_fresh_quick_and_collection(host, capsys, monkeypatch, effort):
    alias = f"quick-neon-{effort}"
    assert oc_seat.main(["quick", "--agent", alias, "--socket", SOCKET, "--program", PROGRAM,
                         "--map", "[ap:MAP001]", "[ap:MAP002]", "--title", "CLI task",
                         "--row", "IMPL.primary", "--line", "P2 ordinary CLI", "--no-wait"]) == 0
    eid = eid_of(host)
    row = host.rows[eid]
    first = json.loads(oc_seat.first_input_path(eid).read_text())
    assert first["text"] == oc_seat.quick_prompt(sid=eid, socket=SOCKET, program=PROGRAM, helper=False,
                                                 as_said="as your instructions say",
                                                 map_handles=["[ap:MAP001]", "[ap:MAP002]"],
                                                 attachment=oc_agy.result_instructions(first["result_boundary"]))
    assert row["agent"] == alias and row["model"] == "gemini-4-neon" and row["effort"] == effort
    assert row["system_prompt"] == "Complete doctrine fixture\nNative overlay fixture\n"
    assert row["doctrine_source"] == str(_antigravity_mod.QUICK_SOURCE)
    assert json.loads(row["labels"]["prompt_manifest"])["sources"][0]["sha256"] == "2" * 64
    assert json.loads(row["labels"]["native_context_reference"])["planning_reference"] == 498303
    assert row["labels"]["line"] == first["stamp"]["line"] == "P2 ordinary CLI"
    assert row["labels"]["conductor_id"] == "ses_conductor" and row["labels"]["conductor_n"] == 5
    assert row["labels"]["row"] == "IMPL.primary" and row["labels"]["launcher"] == "oc_seat.quick"
    assert "IMPLEMENTER" in row["labels"]["title"] and "CLI task" in row["labels"]["title"]
    assert host.writes[0]["message_uuid"] == first["message_id"]
    assert host.writes[0]["stamp"] == first["stamp"]
    assert len(host.writes) == 1
    start_out = capsys.readouterr().out
    assert f"⚡ QUICK WORKER {eid}" in start_out and "durable admission" not in start_out

    assert oc_seat.main(["info", eid]) == 0
    info = capsys.readouterr().out
    # Fresh stored state truthfully reports delivery coverage as unknown; the detail stays behind --diagnostics.
    assert "delivery: status unknown" in info and "--- diagnostics ---" not in info
    assert oc_seat.main(["info", eid, "--diagnostics"]) == 0
    diag = capsys.readouterr().out
    assert "native-not-the-host-uuid" in diag and "--- diagnostics ---" in diag
    assert oc_seat.main(["wait", eid, "--max", "0"]) == 2
    assert f"{oc_doorbell.SEAT} wait {eid} --max 3000" in capsys.readouterr().out
    assert oc_seat.main(["socket", SOCKET]) == 0
    assert eid in capsys.readouterr().out
    # Normal socket wait delegates to the same id, never to a stable Result alone.
    monkeypatch.setattr(oc_socket_wait, "boom_wait", lambda *a, **k: None)
    assert oc_seat.main(["wait", "--socket", SOCKET, "--max", "1"]) == 2
    assert eid in capsys.readouterr().out
    settle(row)
    host.socket_note += "\n## Result\n" + first["result_boundary"]["marker"] + "\nThe current fake job landed.\n"
    assert oc_seat.main(["wait", eid, "--max", "0"]) == 0
    final = capsys.readouterr().out
    assert "The current fake job landed" in final and "The fake job landed" not in final


@pytest.mark.parametrize("status", ["accepted", "uncertain", "withheld", "failed", "unknown"])
def test_first_input_reconciliation(host, monkeypatch, status):
    original = oc_agy.deliver
    monkeypatch.setattr(oc_agy, "deliver", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Starter died")))
    with pytest.raises(RuntimeError, match="Starter died"):
        launch()
    eid = eid_of(host)
    first = json.loads(oc_seat.first_input_path(eid).read_text())
    assert host.writes == []
    monkeypatch.setattr(oc_agy, "deliver", original)
    got = oc_seat.finish_first_input(eid, host=host)
    assert got["sent"] and got["message_id"] == first["message_id"]
    host.receipts[eid, first["message_id"]]["status"] = status
    again = oc_seat.finish_first_input(eid, host=host)
    assert not again["sent"] and again["state"] == status
    assert len(host.writes) == 1 and [op for op, _ in host.calls].count("launch") == 1
    assert json.loads(oc_seat.first_input_path(eid).read_text())["result_boundary"] == first["result_boundary"]


def test_lost_send_and_registration_reply_never_relaunch_or_repeat(host):
    host.lose_launch = host.lose_send = True
    eid = launch()
    got = oc_seat.finish_first_input(eid, host=host)
    assert not got["sent"]
    assert len(host.writes) == 1 and [op for op, _ in host.calls].count("launch") == 1
    assert [op for op, _ in host.calls].count("send") == 1
    first = json.loads(oc_seat.first_input_path(eid).read_text())
    with pytest.raises(oc_backend.SeatError, match="conflicts"):
        oc_agy.deliver(host, eid, 1, "Changed first input", first["message_id"])
    assert len(host.writes) == 1


def test_possible_send_with_unreadable_receipt_is_unknown_and_not_repeated(host):
    host.lose_send = True
    host.fail["receipt"] = oc_backend.SeatError("Receipt unavailable", 5)
    with pytest.raises(oc_backend.SeatError, match="NOT repeated") as error:
        launch()
    assert error.value.exit_code == 5 and len(host.writes) == 1
    host.fail.clear()
    got = oc_seat.finish_first_input(eid_of(host), host=host)
    assert not got["sent"] and len(host.writes) == 1


def test_input_not_admitted_can_finish_under_same_uuid_but_another_input_cannot(host, monkeypatch):
    original = oc_agy.deliver
    monkeypatch.setattr(oc_agy, "deliver", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Starter died")))
    with pytest.raises(RuntimeError):
        launch()
    eid = eid_of(host)
    host.rows[eid]["last_input_uuid"] = "A different admitted input"
    monkeypatch.setattr(oc_agy, "deliver", original)
    with pytest.raises(SystemExit, match="has had another input"):
        oc_seat.finish_first_input(eid, host=host)
    assert not host.writes


def test_no_false_consumption_from_sdk_data(host):
    eid = launch()
    row = host.rows[eid]
    row["sdk_input"] = {"source": "SYSTEM_SDK", "content": "Tool data"}
    got = oc_seat.finish_first_input(eid, host=host)
    assert got["state"] == "accepted" and not got["sent"]


def test_wrong_receipt_bytes_and_foreign_execution_never_become_success(host):
    eid = launch()
    first = json.loads(oc_seat.first_input_path(eid).read_text())
    host.receipts[eid, first["message_id"]]["submitted"] = "Different input"
    with pytest.raises(oc_backend.SeatError, match="exact input receipt"):
        oc_seat.finish_first_input(eid, host=host)
    assert len(host.writes) == 1
    assert seat_turn.turn_end(eid, record={**host.rows[eid], "execution_id": "agy-foreign",
                                          "phase": "done"}).phase == "unknown"


@pytest.mark.parametrize("phase, code", [("running", 2), ("waiting", 2), ("starting", 2),
                                         ("attention", 4), ("unknown", 5), ("gone", 1)])
def test_host_phase_is_the_one_lifecycle_oracle(host, phase, code):
    eid = launch()
    host.rows[eid]["phase"] = phase
    assert seat_turn.turn_end(eid, host=host).phase == phase
    assert oc_agy.wait(eid, host=host, max_s=0) == code


@pytest.mark.parametrize("delivery_state", ["retained", "prepared", "emitted", "accepted", "incomplete",
                                           "unknown", "compacted", "failed"])
def test_required_incomplete_delivery_is_never_success(host, delivery_state, capsys):
    eid = launch()
    host.rows[eid].update(phase="done", delivery={"required_incomplete": True, "results": [
        {"result_id": "result-1", "tool_call_id": "call-1", "source_bytes": 323239,
         "state": delivery_state, "reason": "No consuming invocation proof"}]})
    assert oc_seat.main(["wait", eid, "--max", "0"]) == 4
    assert oc_seat.main(["info", eid, "--diagnostics"]) == 0
    output = capsys.readouterr().out
    assert delivery_state in output and "call-1" in output and "323239" in output


def test_missing_result_unknown_delivery_and_unreadable_host_stay_honest(host, monkeypatch):
    eid = launch()
    host.rows[eid]["phase"] = "done"
    monkeypatch.setattr(oc_socket_wait, "read_socket", lambda socket: "No Result yet")
    assert oc_agy.wait(eid, host=host, max_s=0) == 4
    host.rows[eid]["delivery"] = None
    assert oc_agy.wait(eid, host=host, max_s=0) == 5
    host.fail["card"] = oc_backend.SeatError("Host unavailable", 5)
    assert oc_agy.wait(eid, host=host, max_s=0) == 5
    host.fail.clear()
    assert oc_agy.wait("agy-" + str(uuid.uuid4()), host=host, max_s=0) == 1


def test_exact_explicit_prefix_routing_and_no_fuzzy_native_uuid(host):
    eid = launch()
    assert oc_agy.resolve_id(eid[:12], host) == eid
    assert oc_seat.main(["info", eid[:12]]) == 0
    assert not oc_backend.is_agy_handle(eid[4:])
    with pytest.raises(oc_backend.SeatError):
        oc_agy.resolve_id(eid[4:], host)
    with pytest.raises(SystemExit, match="not an OpenCode session"):
        oc_common.resolve_sid(eid, sessions=[])
    other = eid[:12] + str(uuid.uuid4())[8:]
    host.rows[other] = {**host.rows[eid], "execution_id": other}
    with pytest.raises(oc_backend.SeatError, match="ambiguous"):
        oc_agy.resolve_id(eid[:12], host)


def test_prefix_wait_transport_gap_is_unknown_not_missing_or_no_host(host, monkeypatch, capsys):
    eid = launch()
    def unavailable(**kw):
        raise oc_backend.SeatError("The native host cannot be read", 8)
    monkeypatch.setattr(oc_agy, "connect", unavailable)
    assert oc_seat.main(["wait", eid[:12], "--max", "0"]) == 5
    assert f"{oc_doorbell.SEAT} wait {eid[:12]} --max 3000" in capsys.readouterr().out
    assert len(host.writes) == 1


def test_older_host_without_lifecycle_capabilities_refuses_fork_and_resume_honestly(host, capsys):
    eid = launch()
    host.rows[eid]["owner"] = "gone"
    host.health = {"antigravity_interface": 1, "antigravity_operations": ["launch", "send", "state", "list", "receipt", "context"]}
    calls = list(host.calls)
    assert oc_seat.main(["resume", eid, "--socket", SOCKET, "--no-wait"]) == oc_backend.EXIT_NO_HOST
    assert oc_seat.main(["fork", "--base", eid, "--socket", "[ap:CHILD01]", "--no-wait"]) == oc_backend.EXIT_NO_HOST
    with pytest.raises(SystemExit, match="cannot be forked into OpenCode"):
        oc_seat.refuse_claude_fork(eid)
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "antigravity_native_resume" in output and "antigravity_native_fork" in output
    assert len(host.writes) == 1
    assert [op for op, _ in host.calls[len(calls):] if op in ("fork", "resume", "load", "send")] == []


def test_capability_and_readiness_are_explicit_without_new_deadline(host, monkeypatch):
    host.health = {"protocol_version": 1}
    with pytest.raises(oc_backend.SeatError, match="does not expose") as error:
        oc_agy.connect()
    assert error.value.exit_code == 8
    assert not host.rows
    host.health = {"antigravity_interface": 1}
    eid = launch()
    host.rows[eid].update(ready=False, phase="starting")
    laps = []
    def progress(_):
        laps.append(1)
        if len(laps) == 4:
            host.rows[eid].update(ready=True, phase="running")
    assert oc_agy.wait_ready(host, eid, sleep=progress)["ready"]
    assert len(laps) == 4


def test_wait_ready_keeps_polling_while_the_card_is_unpublished(host):
    """Part 1 R2 ([ap:NQ6Z23] §5.7): a stored card behind the latest write answers phase unknown with card_pending or
    card_stale. That is not a setup verdict: wait_ready keeps polling as for starting. Any other unknown still stops."""
    eid = launch()
    host.rows[eid].update(ready=False, phase="unknown", reasons=["card_pending"])
    laps = []

    def progress(_):
        laps.append(1)
        if len(laps) == 1:
            host.rows[eid].update(phase="starting", reasons=[])
        elif len(laps) == 2:
            host.rows[eid].update(phase="unknown", reasons=["card_stale"])
        elif len(laps) == 3:
            host.rows[eid].update(ready=True, phase="unknown", reasons=["card_stale"])  # ready ends it, as before

    assert oc_agy.wait_ready(host, eid, sleep=progress)["ready"]
    assert len(laps) == 3
    for reasons in (["card_stale", "native ownership is unknown"], [], None):
        host.rows[eid].update(ready=False, phase="unknown", reasons=reasons)
        with pytest.raises(oc_backend.SeatError) as stopped:
            oc_agy.wait_ready(host, eid, sleep=lambda _: pytest.fail("an unknown with another reason was polled"))
        assert stopped.value.exit_code == oc_backend.EXIT_UNKNOWN


def test_parent_stamps_and_relationship_vocabulary_need_no_registry_binding(host):
    eid = launch()
    pid, program = oc_seat.quick_parent(eid)
    assert (pid, program) == (eid, PROGRAM)
    assert oc_seat._HELPER_ROWS[eid] == "HELPER.Implementer"
    labels, fields = vocab.antigravity(vocab.Start("helper", program=PROGRAM, socket=SOCKET, parent=eid,
                                                   conductor=("ses_owner", 5)), title="Helper task")
    assert fields == {"program": PROGRAM, "socket": SOCKET, "parent": eid}
    assert labels["parent_seat"] == eid and labels["conductor_id"] == "ses_owner"
    assert "opencode_session_id" not in labels and "opencode_session_id" not in fields


def test_socket_guard_sees_the_native_worker_and_doorbells_keep_normal_outcomes(host, monkeypatch, capsys):
    eid = launch()
    with pytest.raises(SystemExit, match="already has a session"):
        oc_seat.guard_socket(SOCKET, False)
    assert oc_agy.wait(eid, host=host, superseded=lambda: "HANDED OVER", max_s=0) == 9
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda *a, **k: (object(), None))
    class Bell:
        refused, lines = False, []
        def handed_over(self):
            return None
        def disarm(self):
            pass
    monkeypatch.setattr(oc_doorbell, "arm", lambda *a, **k: Bell())
    assert oc_seat.main(["wait", eid, "--max", "0"]) == 0  # proven Manager boundary only
    assert "still running" in capsys.readouterr().out
    host.rows[eid]["phase"] = "attention"
    assert oc_seat.main(["wait", eid, "--max", "0"]) == 4


def test_host_gap_cannot_collect_a_known_native_socket_from_its_result_alone(host, monkeypatch):
    eid = launch()
    host.fail["list"] = oc_backend.SeatError("Host inventory unavailable", 5)
    rows = oc_seat.agy_session_rows(SOCKET)
    assert len(rows) == 1 and rows[0]["id"] == eid and rows[0]["state"] == "?"
    observed = []
    monkeypatch.setattr(oc_seat, "_socket_delegate", lambda label, sid, *a: observed.append(sid) or 5)
    assert oc_seat._socket_pick(SOCKET, SOCKET, ([], True, {}, None), 0, None) == 5
    assert observed == [eid]


def test_real_doorbell_registry_accepts_the_native_host_id(host):
    eid = launch()
    caller = oc_doorbell.Caller("ses_manager", "opencode", 1800000000, "Manager-Session-361")
    bell = oc_doorbell.arm(eid, caller)
    assert not bell.refused and bell.target == eid and bell.handed_over() is None
    bell.disarm()


def test_alias_target_is_numeric_advice_and_no_context_based_refusal(host):
    eid = oc_seat.start_quick(agent=ALIAS, socket=SOCKET, program=PROGRAM, target=0.99)
    assert host.rows[eid]["context_target"] == 0.99
    assert json.loads(host.rows[eid]["labels"]["native_context_reference"]) == {
        "planning_reference": 498303, "first_checkpoint": 544628, "source": "[ap:DDJT7J] section 4",
        "preparation_fraction": 0.9, "strong_landing_fraction": 0.95}
    assert "window" not in host.rows[eid]["labels"]


def test_failed_first_input_record_prevents_any_native_contact(host, monkeypatch, tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("File")
    monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(blocker / "records"))
    with pytest.raises(oc_backend.SeatError, match="could not be persisted"):
        launch()
    assert not host.calls


def settle(record):
    """The actual host's independent positive work settlement, not a phase-only test shortcut."""
    record.update(owner="owned", durability="verified", state="ready", setup_complete=True,
                  choices={"verified": True}, own_turn="idle", active_response=None,
                  tasks={"coverage": "complete", "items": []}, wake_pending=False, fully_idle=True,
                  pending_inputs=[], pending_message_uuids=[], final_response={"stopReason": "end_turn"})
    record["delivery"].setdefault("complete", not record["delivery"]["required_incomplete"])
    record["phase"] = native_status(record, record["delivery"])["phase"]


def attention_record(**changes):
    record = {"execution_id": "agy-11111111-1111-4111-8111-111111111111", "socket": SOCKET,
              "first_launched_at": 2000, "labels": {"kind": "seat", "title": "An attention-state worker"},
              "delivery": {"complete": False, "required_incomplete": True, "results": [
                  {"result_id": "r1", "required": True, "state": "incomplete", "reason": "Required source missing"}]}}
    settle(record)
    record.update(changes)
    record["phase"] = native_status(record, record["delivery"])["phase"]
    return record


@pytest.mark.parametrize("work, expected_phase", [
    ({"own_turn": "running", "active_response": "A native response is active"}, "running"),
    ({"active_response": "A native response is active"}, "waiting"),  # P2 rev 2.6 row 10 / RECON class 5
    ({"tasks": {"coverage": "complete", "items": [{"id": "task-1", "state": "running"}]}}, "waiting"),
    ({"wake_pending": True}, "waiting"),
    ({"fully_idle": False}, "waiting"),
    ({"pending_inputs": ["input-1"]}, "waiting"),  # P2 §3.3 rule 8 precedes rule 10 faults
    ({"pending_message_uuids": ["input-1"]}, "waiting"),
    ({"owner": "unknown"}, "unknown"),
    ({"tasks": {"coverage": "unknown", "items": []}}, "unknown"),  # P2 §3.3 rule 9 precedes rule 10 faults
], ids=["own turn", "response", "task", "wake", "not fully idle", "input", "input alias",
        "unknown owner", "unknown task coverage"])
def test_attention_keeps_independent_live_or_uncertain_socket_occupancy(host, monkeypatch, work, expected_phase):
    record = attention_record(**work)
    assert record["phase"] == expected_phase
    monkeypatch.setattr(oc_agy, "sessions_on_socket", lambda socket: [record])
    row, = oc_seat.agy_session_rows(SOCKET)
    assert row["busy"] and row["phase"] == record["phase"]
    assert row["state"] in ("BUSY", "?")
    with pytest.raises(SystemExit, match="already has a session"):
        oc_seat.guard_socket(SOCKET, False, claude=True)
    oc_seat.guard_socket(SOCKET, True, claude=True)  # The existing explicit override is unchanged.


@pytest.mark.parametrize("owner", ["owned", "gone"])
def test_positively_settled_attention_releases_its_socket(host, monkeypatch, owner):
    record = attention_record(owner=owner)
    if owner == "gone":
        record.update(generation=1, run_dir="/fixture/native run",
                      process_witness={"pid": 123456, "start_ticks": "123", "boot_id": "fixture boot"})
        record["owner_evidence"] = {
            "process_witness": dict(record["process_witness"]), "generation": 1,
            "run_dir": record["run_dir"], "process_checked": True, "process_absent": True, "lock_held": False}
    assert record["phase"] == "attention"
    monkeypatch.setattr(oc_agy, "sessions_on_socket", lambda socket: [record])
    row, = oc_seat.agy_session_rows(SOCKET)
    assert not row["busy"] and row["state"] == "attention"
    oc_seat.guard_socket(SOCKET, False, claude=True)


def test_positively_settled_done_releases_its_socket(host):
    eid = launch()
    settle(host.rows[eid])
    assert host.rows[eid]["phase"] == "done"
    assert not oc_seat.agy_session_rows(SOCKET)[0]["busy"]
    oc_seat.guard_socket(SOCKET, False, claude=True)


@pytest.mark.parametrize("edit", ["", "\nAn unrelated note edit.\n", "\n## Notes\nAn unrelated heading.\n"])
def test_reused_socket_old_result_is_not_current_collection_by_id_or_socket(host, monkeypatch, capsys, edit):
    old = "Assigned task.\n\n## Result\nThe previous worker's report must stay historical.\n"
    host.socket_note = old
    eid = launch()
    settle(host.rows[eid])
    host.socket_note += edit
    monkeypatch.setattr(oc_socket_wait, "boom_wait", lambda *a, **k: None)
    capsys.readouterr()
    assert oc_seat.main(["wait", eid, "--max", "0"]) == 4
    assert oc_seat.main(["wait", "--socket", SOCKET, "--max", "1"]) == 4
    output = capsys.readouterr().out
    assert "The previous worker's report" not in output
    assert host.socket_note == old + edit
    assert len(host.writes) == 1


@pytest.mark.parametrize("heading", ["## Result", "## PARTIAL", "**PARTIAL**"])
def test_current_attributed_result_collects_by_id_and_socket_without_removing_history(
        host, monkeypatch, capsys, heading):
    old = "Assigned task.\n\n## Result\nPrevious report retained as history.\n"
    host.socket_note = old
    eid = launch()
    record = host.rows[eid]
    settle(record)
    boundary = json.loads(record["labels"]["result_boundary"])
    host.socket_note += f"\n{heading}\n\n{boundary['marker']}\nCurrent assignment report.\n"
    monkeypatch.setattr(oc_socket_wait, "boom_wait", lambda *a, **k: None)
    capsys.readouterr()
    # Main's shared landing contract accepts literal level-two headings, not bold text.
    expected = 4 if heading == "**PARTIAL**" else 0
    assert oc_seat.main(["wait", eid, "--max", "0"]) == expected
    assert oc_seat.main(["wait", "--socket", SOCKET, "--max", "1"]) == expected
    output = capsys.readouterr().out
    if expected == 0:
        assert "Current assignment report." in output
    else:
        assert "NEEDS ATTENTION" in output and "Current assignment report." not in output
    assert "Previous report retained" not in output
    assert host.socket_note.startswith(old) and len(host.writes) == 1


@pytest.mark.parametrize("placement", ["footer", "quoted", "code"])
def test_result_attribution_in_old_body_or_quoted_data_does_not_land_current_output(host, placement):
    eid = launch()
    record = host.rows[eid]
    settle(record)
    marker = json.loads(record["labels"]["result_boundary"])["marker"]
    body = {"footer": "Old report.\n" + marker, "quoted": "> " + marker,
            "code": "```text\n" + marker + "\n```"}[placement]
    host.socket_note = "Task\n\n## Result\n" + body
    assert oc_agy.collection(record)[0] == 4


def test_foreign_execution_or_input_result_cannot_complete_current_assignment(host):
    eid = launch()
    record = host.rows[eid]
    settle(record)
    boundary = json.loads(record["labels"]["result_boundary"])
    for wrong in (
        oc_landing.result_boundary("agy-" + str(uuid.uuid4()), SOCKET, boundary["message_uuid"]),
        oc_landing.result_boundary(eid, SOCKET, str(uuid.uuid4())),
    ):
        host.socket_note = "Task\n\n## Result\n" + wrong["marker"] + "\nNot this assignment.\n"
        assert oc_agy.collection(record)[0] == 4
    record["last_input_uuid"] = str(uuid.uuid4())
    assert oc_agy.collection(record)[0] == 5
    assert len(host.writes) == 1


@pytest.mark.parametrize("raw", [None, "not JSON", "{}"])
def test_missing_or_unmatched_result_boundary_is_unknown_not_old_success(host, raw):
    eid = launch()
    record = host.rows[eid]
    settle(record)
    record["labels"]["result_boundary"] = raw
    assert oc_agy.collection(record)[0] == 5


def test_result_transport_unknown_and_no_map_attachment_input_remain_exact(host):
    attachment = "The supplied task attachment remains byte-exact.\n"
    eid = oc_seat.start_quick(agent=ALIAS, socket=SOCKET, program=PROGRAM, map_handles=[], attachment=attachment)
    record = host.rows[eid]
    settle(record)
    first = json.loads(oc_seat.first_input_path(eid).read_text())
    assert first["text"].endswith(attachment)
    assert first["text"] == host.writes[0]["original"] == host.writes[0]["submitted"]
    assert "Your Project Map" not in first["text"]
    def unavailable(_):
        raise OSError("Socket transport unavailable")
    assert oc_agy.collection(record, read=unavailable)[0] == 5


def test_collection_reads_structured_result_header_fields_and_rejects_fakes(host):
    eid = launch()
    record = host.rows[eid]
    settle(record)
    boundary = json.loads(record["labels"]["result_boundary"])
    mid = boundary["message_uuid"]

    # Structured Result header fields immediately after ## Result / ## PARTIAL collect cleanly.
    for header in (
        f"execution_id: {eid}\nmessage_uuid: {mid}\n",
        f"message_uuid: {mid}\nexecution_id: {eid}\n",
        f"execution_id: {eid}\nfirst_input: {mid}\n",
        f"Result execution: {eid} | input: {mid}\n",
        f"Result execution: {eid} - first_input {mid}\n",
    ):
        host.socket_note = f"Task\n\n## Result\n{header}\nTyped attribution landed.\n"
        code, text = oc_agy.collection(record)
        assert code == 0 and "Typed attribution landed." in text

    # Structured header in body/quote/fence or with conflicting/wrong fields is rejected.
    for bad in (
        f"Old prose.\nexecution_id: {eid}\nmessage_uuid: {mid}\n",
        f"> execution_id: {eid}\n> message_uuid: {mid}\n",
        f"```yaml\nexecution_id: {eid}\nmessage_uuid: {mid}\n```\n",
        f"execution_id: agy-{uuid.uuid4()}\n{boundary['marker']}\n",
        f"execution_id: {eid}\nmessage_uuid: {uuid.uuid4()}\n",
    ):
        host.socket_note = f"Task\n\n## Result\n{bad}\nShould not collect.\n"
        assert oc_agy.collection(record)[0] == 4


def test_oc_agy_wait_has_no_terminal_side_channel():
    import inspect
    assert "terminal" not in inspect.signature(oc_agy.wait).parameters
    assert not hasattr(oc_agy, "_live_work")
    with pytest.raises(TypeError):
        oc_agy.wait("agy-" + str(uuid.uuid4()), max_s=0, terminal={})


def test_p22_agy_seat_state_and_single_read_info(host, capsys, monkeypatch):
    eid = launch()
    host.rows[eid].update(phase="waiting", owner="owned", delivery_attention=True,
                          reasons=["1 background task(s) running"])
    room_of(monkeypatch, host)
    capsys.readouterr()
    assert oc_seat.main(["state", eid[:12], "--json"]) == 0
    lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
    assert len(lines) == 1
    doc = json.loads(lines[0])
    assert (doc["schema"], doc["session"], doc["backend"], doc["phase"], doc["live"], doc["owner"],
            doc["delivery_attention"]) == ("seat-state/1", eid, "antigravity", "waiting", True, "owned", True)

    # oc.sh seat info on agy- reads stored card exactly ONCE and never calls Runtime.state
    card_before = sum(1 for op, _ in host.calls if op == "card")
    state_before = sum(1 for op, _ in host.calls if op == "state")
    assert oc_seat.main(["info", eid]) == 0
    info_out = capsys.readouterr().out
    card_after = sum(1 for op, _ in host.calls if op == "card")
    state_after = sum(1 for op, _ in host.calls if op == "state")
    assert card_after - card_before == 1 and state_after - state_before == 0
    assert info_out.splitlines()[0].startswith(f"⏳ {eid} · waiting · live · antigravity (owner=owned) · delivery_attention")

    # Missing exact agy- -> gone (exit 0); unreachable host -> unknown (exit 5)
    missing = "agy-" + str(uuid.uuid4())
    assert oc_seat.main(["state", missing, "--json"]) == 0
    assert json.loads(capsys.readouterr().out.strip())["phase"] == "gone"
    host.fail["card"] = oc_backend.SeatError("Host down", 5)
    import oc_meta

    def unreachable(**kwargs):
        raise ConnectionError("the fixture host is unreachable")

    monkeypatch.setattr(oc_meta, "open_meta", unreachable)   # Room's own Antigravity source goes unreadable too
    assert oc_seat.main(["state", eid, "--json"]) == 5
    assert json.loads(capsys.readouterr().out.strip())["phase"] == "unknown"


def test_prefix_and_program_reads_do_not_walk_the_inventory(host):
    """H1: prefix resolution is one keyed request, program reads use select, and the host refuses an unfiltered list."""
    eid = launch()
    for _ in range(4):
        other = "agy-" + str(uuid.uuid4())
        host.rows[other] = {**host.rows[eid], "execution_id": other}
    before = len(host.calls)
    assert oc_agy.resolve_id(eid[:12], host) == eid
    assert host.calls[before:] == [("resolve", {"prefix": eid[4:12]})]
    with pytest.raises(oc_backend.SeatError, match="unfiltered"):
        oc_agy.records(host)
    with pytest.raises(oc_backend.SeatError, match="select") as refused:
        oc_agy.select(host, "program", PROGRAM)
    assert refused.value.exit_code == oc_backend.EXIT_NO_HOST
    assert [op for op, _ in host.calls[before:]] == ["resolve", "list"]
