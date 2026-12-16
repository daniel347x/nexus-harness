"""Named boom ladders reuse the helper selector; no live readings."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_seat_posture as posture
import oc_view_research as research
import pytest


@pytest.fixture
def reading(monkeypatch):
    ladders = {
        "boom_gatherers": {"preferred": ["grok47sub-xhigh"], "acceptable": ["glm54sub-max"],
                           "company_facing": {"preferred": ["grok47sub-xhigh"], "acceptable": ["haiku55-xhigh"]}},
        "boom_answerers": {"preferred": ["opus55-xhigh"]},
        "helpers": {"preferred": ["ds41go-flash", "ds41ollama-flash", "ds41cmdcode-flash", "ds41opendesign-flash"],
                    "acceptable": ["haiku55-max"], "company_facing": {"preferred": ["haiku55-max"]}},
    }
    monkeypatch.setattr(posture, "disabled", lambda: False)
    monkeypatch.setattr(posture, "read_ladders", lambda: (ladders, posture.LADDERS_PAGE))
    monkeypatch.setattr(posture, "read_bands", lambda: ({"grok": "wall", "glm": "cold", "claude": "cold"}, "now", None))
    for _, _, env, _ in research.BOOM_ROLES.values():
        monkeypatch.delenv(env, raising=False)
    return ladders


def test_named_ladder_and_company_order(reading):
    assert posture.helper_rungs(reading, ladder_name="boom_gatherers") == ["grok47sub-xhigh", "glm54sub-max"]
    assert posture.helper_rungs(reading, ladder_name="boom_gatherers", company_facing=True) == [
        "grok47sub-xhigh", "haiku55-xhigh"]
    picked = posture.step_down("", (), reading, posture.call_families(), ladder_name="boom_gatherers",
                               bands={"grok": "wall"})
    assert picked.agent == "quick-glm54sub-max"


def test_walls_are_skipped_up_front_for_both_gatherer_modes(reading):
    assert research.research_agent_choice() == "quick-glm54sub-max"
    assert research.research_agent_choice(tools=True) == "quick-glm54sub-max"
    assert research.seat_choices("gatherer", no_chinese=True) == ["quick-haiku55-xhigh"]


def test_explicit_agent_is_rung_zero_even_at_a_wall(reading, capsys):
    assert research.seat_choices("gatherer", "quick-grok47sub-xhigh") == [
        "quick-grok47sub-xhigh", "quick-glm54sub-max"]
    assert "reads wall; starting as asked" in capsys.readouterr().err


def test_finder_uses_coldest_subscription_pool_and_then_next_pool(reading, monkeypatch):
    monkeypatch.setattr(posture, "read_bands", lambda: (
        {"go": "wall", "ollama": "hot", "cmdcode": "cold", "opendesign": "on line"}, "now", None))
    assert research.seat_choices("finder") == ["quick-ds41cmdcode-flash", "quick-ds41opendesign-flash"]
    assert research.seat_choices("finder", no_chinese=True) == ["quick-haiku55-max"]


def test_unreadable_readings_warn_and_keep_ladder_order_or_one_default(reading, monkeypatch, capsys):
    monkeypatch.setattr(posture, "read_bands", lambda: (None, None, "No meter reading."))
    assert research.seat_choices("gatherer") == ["quick-grok47sub-xhigh", "quick-glm54sub-max"]
    monkeypatch.setattr(posture, "read_ladders", lambda: (None, posture.LADDERS_PAGE))
    assert research.seat_choices("gatherer") == [research.DEFAULT_RESEARCH_AGENT]
    assert "No meter reading." in capsys.readouterr().err


def test_no_open_answerer_does_not_spend_a_gatherer(reading, monkeypatch):
    monkeypatch.setattr(posture, "read_bands", lambda: ({"claude": "wall"}, "now", None))
    with pytest.raises(research.ResearchError, match="No open rung"):
        import asyncio
        asyncio.run(research.prepare_seats({}, ["answerer", "gatherer"]))


def test_a_legacy_claim_stays_rung_zero_even_if_the_family_is_now_at_a_wall(reading):
    import asyncio
    run = {"seats": {"gatherer": [{"agent": "quick-grok47sub-xhigh", "session": "ses_existing"}]}}
    asyncio.run(research.prepare_seats(run, ["gatherer"]))
    assert run["seatChoices"]["gatherer"] == ["quick-grok47sub-xhigh", "quick-glm54sub-max"]


def test_deepseek_by_room_triggers_on_boom_gatherers_after_walled_rungs():
    ladders = {
        "boom_gatherers": {
            "preferred": ["grok47sub-xhigh"],
            "acceptable": ["glm54sub-max", "ds41opendesign-flash", "ds41ollama-flash",
                           "ds41cmdcode-flash", "ds41go-flash"],
        }
    }
    # Both Grok and GLM walled: open DeepSeek pools choose coldest band (cold < on line < hot), skipping walled go.
    bands = {"grok": "wall", "glm": "wall", "opendesign": "hot", "ollama": "on line", "cmdcode": "cold", "go": "wall"}
    assert research.seat_choices("gatherer", reading=(bands, ladders)) == [
        "quick-ds41cmdcode-flash", "quick-ds41ollama-flash"]
    # Equal coldest bands break ties by ladder order (ollama precedes cmdcode).
    tie_bands = {"grok": "wall", "glm": "wall", "opendesign": "hot", "ollama": "cold", "cmdcode": "cold", "go": "wall"}
    assert research.seat_choices("gatherer", reading=(tie_bands, ladders)) == [
        "quick-ds41ollama-flash", "quick-ds41cmdcode-flash"]
    # Grok open, GLM walled: rung 0 is Grok, rung 1 triggers by-room among open DeepSeek pools.
    mixed = {"grok": "cold", "glm": "wall", "opendesign": "hot", "ollama": "on line", "cmdcode": "cold", "go": "wall"}
    assert research.seat_choices("gatherer", reading=(mixed, ladders)) == [
        "quick-grok47sub-xhigh", "quick-ds41cmdcode-flash"]


def test_neon_is_non_chinese_but_still_forbidden_for_background_finders(monkeypatch):
    import oc_view_find
    assert "antigravity" in research.NON_CHINESE_PROVIDERS
    assert research.non_chinese_model("antigravity/gemini-4-neon#xhigh")
    assert research.non_chinese_model({"providerID": "antigravity", "id": "gemini-4-neon"})
    assert research.non_chinese_agent("quick-neon-xhigh")
    started = []
    monkeypatch.setattr(research, "_start_one", lambda launch, **kw: started.append(launch) or "agy-00000000-1111-2222-3333-444444444444")
    with pytest.raises(research.ResearchError, match="Neon is forbidden"):
        oc_view_find.launch_finder("quick-neon-xhigh", socket="[ap:FIND01]", title="Find",
                                  log_path="/tmp/find.log", no_chinese=True)
    assert started == []


# ------------------------------------------------------- the crunch overlay (config/claude-crunch.json + engine.sqlite3)

CRUNCH = {
    "boom_answerers": {"preferred": ["sol61-xhigh"]},
    "boom_gatherers": {"preferred": ["glm54sub-max"],
                       "acceptable": ["ds41opendesign-flash", "ds41ollama-flash", "ds41cmdcode-flash", "ds41go-flash"]},
}


@pytest.fixture
def crunch():
    """Dan's Claude-less days as the typed engine holds them: one enabled crunch_overlay:boom ladder per role."""
    from engine.alloc import Allocator
    from engine.store import Store

    store = Store.open()
    try:
        writer = Allocator(store)
        for name, tiers in CRUNCH.items():
            ladder_id = f"crunch_overlay:boom:{name}"
            rungs = [{"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": seat}
                     for tier, seats in tiers.items() for ordinal, seat in enumerate(seats)]
            writer.create_ladder(row={"ladder_id": ladder_id, "scope_kind": "crunch_overlay", "scope_key": "boom",
                                      "ladder_name": name, "roles_json": [], "enabled": 1, "no_chinese": 0,
                                      "source": "dan", "updated_by": "fixture"}, rungs=rungs)
    finally:
        store.close()
    return CRUNCH


def test_the_crunch_ladder_replaces_the_page_ladder_for_both_boom_roles(reading, crunch):
    """Dan's Claude-less days, as committed: the answering agent is ordinary Sol with no Opus rung behind it; the
    gatherer is GLM 5.4 with the DeepSeek pools behind it, and the boom has no Grok rung to take the Desk's room."""
    assert research.seat_choices("answerer") == ["quick-sol61-xhigh"]
    assert research.seat_choices("gatherer") == ["quick-glm54sub-max", "quick-ds41opendesign-flash"]
    assert research.research_agent_choice() == "quick-glm54sub-max"


def test_walls_still_skip_the_crunch_rungs_and_the_pools_go_by_room(reading, crunch, monkeypatch):
    monkeypatch.setattr(posture, "read_bands", lambda: (
        {"chatgpt": "wall", "glm": "wall", "opendesign": "hot", "ollama": "on line", "cmdcode": "cold", "go": "wall"},
        "now", None))
    assert research.seat_choices("gatherer") == ["quick-ds41cmdcode-flash", "quick-ds41ollama-flash"]
    # With ChatGPT walled a question fails here and starts nothing: Claude is not the crunch's fallback.
    with pytest.raises(research.ResearchError, match="No open rung on the boom boom_answerers ladder"):
        research.seat_choices("answerer")


def test_an_explicit_or_environment_agent_is_still_rung_zero_over_the_crunch(reading, crunch, monkeypatch):
    assert research.seat_choices("answerer", "quick-sol61-high") == ["quick-sol61-high", "quick-sol61-xhigh"]
    monkeypatch.setenv("OC_VIEW_RESEARCH_AGENT", "quick-grok47sub-xhigh")
    assert research.seat_choices("gatherer") == ["quick-grok47sub-xhigh", "quick-glm54sub-max"]
    monkeypatch.setenv("OC_VIEW_RESEARCH_AGENT", "quick-neon-xhigh")
    assert research.seat_choices("gatherer") == ["quick-neon-xhigh", "quick-glm54sub-max"]
    monkeypatch.delenv("OC_VIEW_RESEARCH_AGENT")
    monkeypatch.setenv("OC_VIEW_ANSWER_AGENT", "quick-neon-xhigh")
    assert research.seat_choices("answerer") == ["quick-neon-xhigh", "quick-sol61-xhigh"]


def test_the_no_chinese_rule_keeps_the_pages_company_order_under_the_crunch(reading, crunch, monkeypatch):
    """Sample Swarm and --no-chinese keep the page's own order: Grok first, Haiku (Claude) next. The answering agent's
    crunch seat is allow-listed, so Sol holds there too; a Chinese-provider crunch seat is never offered."""
    monkeypatch.setattr(posture, "read_bands", lambda: ({"grok": "cold", "claude": "cold"}, "now", None))
    assert research.seat_choices("gatherer", no_chinese=True) == ["quick-grok47sub-xhigh", "quick-haiku55-xhigh"]
    assert research.seat_choices("answerer", no_chinese=True) == ["quick-sol61-xhigh"]
    assert research.crunch_first("gatherer") == "quick-glm54sub-max"
    assert research.crunch_first("gatherer", no_chinese=True) is None
    assert research.crunch_first("answerer", no_chinese=True) == "quick-sol61-xhigh"
    assert research.crunch_first("finder") is None


def test_without_a_crunch_overlay_the_page_ladder_decides_as_before(reading):
    assert research.seat_choices("answerer") == ["quick-opus55-xhigh"]       # grok walled in the reading
    assert research.seat_choices("gatherer") == ["quick-glm54sub-max"]
    assert research.crunch_first("answerer") is None


def test_an_unreadable_page_still_gets_the_crunch_ladder_and_the_run_records_both_sources(reading, crunch, monkeypatch):
    import asyncio
    monkeypatch.setattr(posture, "read_ladders", lambda: (None, posture.LADDERS_PAGE))
    run, seen = {}, {}
    asyncio.run(research.prepare_seats(run, ["answerer"], progress=lambda **changes: seen.update(changes)))
    assert run["seatChoices"]["answerer"] == ["quick-sol61-xhigh"]         # not the role's built-in default
    assert seen["seatPosture"]["ladders"] == f"{posture.LADDERS_PAGE} · crunch_overlay:boom"


# ------------------------------------------------------------ Neon back on boom ladders + H2 quiesce/gate skip

def test_committed_crunch_picks_neon_when_sol_is_walled_for_question_and_standing_account():
    """Dan's committed crunch as engine.sqlite3 holds it: `crunch_overlay:boom` ladders put ordinary Sol first on
    boom_answerers with Neon behind him, and GLM 5.4 then the DeepSeek pools on boom_gatherers with Neon as last
    resort (the file's retired `seat_ladders` block is never read)."""
    from engine.alloc import Allocator
    from engine.store import Store

    committed = {
        "boom_answerers": {"preferred": ["sol61-xhigh"], "acceptable": ["neon-xhigh"], "last_resort": []},
        "boom_gatherers": {
            "preferred": ["glm54sub-max"],
            "acceptable": ["ds41opendesign-flash", "ds41ollama-flash", "ds41cmdcode-flash", "ds41go-flash"],
            "last_resort": ["neon-xhigh"],
        },
    }
    store = Store.open(create=True)
    try:
        writer = Allocator(store)
        for name, tiers in committed.items():
            ladder_id = f"crunch_overlay:boom:{name}"
            rungs = [{"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": seat}
                     for tier, seats in tiers.items() for ordinal, seat in enumerate(seats)]
            writer.create_ladder(row={"ladder_id": ladder_id, "scope_kind": "crunch_overlay", "scope_key": "boom",
                                      "ladder_name": name, "roles_json": [], "enabled": 1, "no_chinese": 0,
                                      "source": "dan", "updated_by": "fixture"}, rungs=rungs)
    finally:
        store.close()
    page = {
        "boom_answerers": {"preferred": ["opus55-xhigh"], "acceptable": ["neon-xhigh"], "last_resort": ["sol61-xhigh"]},
        "boom_gatherers": {
            "preferred": ["grok47sub-xhigh"],
            "acceptable": ["glm54sub-max", "ds41opendesign-flash", "ds41ollama-flash",
                           "ds41cmdcode-flash", "ds41go-flash"],
            "last_resort": ["neon-xhigh"],
            "company_facing": {
                "preferred": ["grok47sub-xhigh"],
                "acceptable": ["haiku55-xhigh", "neon-xhigh"],
                "last_resort": ["sol61-xhigh"],
            },
        },
    }
    # Sol open: Sol stays first in boom_answerers, Neon is backup rung 1.
    assert research.seat_choices("answerer", reading=({"chatgpt": "cold", "neon": "cold"}, page)) == [
        "quick-sol61-xhigh", "quick-neon-xhigh"]
    # Sol walled: question boom answerer picks Neon.
    assert research.seat_choices("answerer", reading=({"chatgpt": "wall", "neon": "cold"}, page)) == [
        "quick-neon-xhigh"]
    # Standing account / question gatherer picks Neon when earlier gatherer rungs are walled (and Sol is walled).
    all_earlier_walled = {"chatgpt": "wall", "glm": "wall", "opendesign": "wall", "ollama": "wall",
                          "cmdcode": "wall", "go": "wall", "grok": "wall", "claude": "wall", "neon": "cold"}
    assert research.seat_choices("gatherer", reading=(all_earlier_walled, page)) == ["quick-neon-xhigh"]
    assert research.seat_choices("gatherer", no_chinese=True, reading=(all_earlier_walled, page)) == [
        "quick-neon-xhigh"]


def test_closed_h2_neon_gate_skips_neon_to_next_rung_in_seat_choices_and_lifecycle(tmp_path, monkeypatch, capsys):
    """While the H2 Neon start gate is closed, both planning (seat_choices) and a mid-boom race (seat_lifecycle
    receiving neon_gate_closed) skip Neon immediately to the next open rung without waiting or failing the boom."""
    import asyncio
    import oc_backend
    from seat_turn import TurnEnd

    ladders = {
        "boom_answerers": {"preferred": ["opus55-xhigh"], "acceptable": ["neon-xhigh"], "last_resort": ["sol61-xhigh"]},
        "boom_gatherers": {
            "preferred": ["grok47sub-xhigh"],
            "acceptable": ["glm54sub-max"],
            "last_resort": ["neon-xhigh"],
            "company_facing": {
                "preferred": ["grok47sub-xhigh"],
                "acceptable": ["haiku55-xhigh", "neon-xhigh"],
                "last_resort": ["sol61-xhigh"],
            },
        },
    }
    monkeypatch.setattr(posture, "neon_gate_closed", lambda: "Neon start gate closed (drain)")
    # Planning time: Claude walled -> skip Neon -> Sol directly.
    assert research.seat_choices("answerer", reading=({"claude": "wall", "chatgpt": "cold", "neon": "cold"}, ladders)) == [
        "quick-sol61-xhigh"]
    # Planning time: Claude open -> skip Neon so backup rung 1 is Sol rather than a closed-gate Neon.
    assert research.seat_choices("answerer", reading=({"claude": "cold", "chatgpt": "cold", "neon": "cold"}, ladders)) == [
        "quick-opus55-xhigh", "quick-sol61-xhigh"]
    # Explicit Neon override while gate is closed warns and skips to the next open rung.
    assert research.seat_choices("answerer", "quick-neon-xhigh",
                                 reading=({"claude": "wall", "chatgpt": "cold", "neon": "cold"}, ladders)) == [
        "quick-sol61-xhigh"]
    assert "Neon start gate closed (drain)" in capsys.readouterr().err
    # Company-facing gatherer with Grok & Claude walled -> skip Neon -> Sol directly.
    assert research.seat_choices("gatherer", no_chinese=True,
                                 reading=({"grok": "wall", "claude": "wall", "chatgpt": "cold", "neon": "cold"},
                                          ladders)) == ["quick-sol61-xhigh"]

    # Mid-boom race: gate closed AFTER prepare_seats froze ["quick-neon-xhigh", "quick-sol61-xhigh"].
    # seat_lifecycle must skip Neon immediately without calling _session_on_socket or waiting.
    started = []
    monkeypatch.setattr(research, "_session_on_socket",
                        lambda row: pytest.fail("neon_gate_closed must skip immediately without socket reconciliation"))
    monkeypatch.setattr(research.seat, "wait_any", lambda sid, seconds: 0)
    monkeypatch.setattr(research, "turn_end", lambda sid: TurnEnd("done"))

    async def prepare(row, parent):
        row["socket"] = f"[ap:SOCK{row['rung']}]"
        row["deliverable"] = str(tmp_path / f"answer-{row['rung']}.md")

    def start(row, allocated):
        started.append(row["agent"])
        if row["agent"] == "quick-neon-xhigh":
            raise oc_backend.SeatError("❌ Claude host antigravity: Neon start gate is closed (drain)",
                                       code="neon_gate_closed")
        Path(row["deliverable"]).write_text("Answered on Sol.\n", encoding="utf-8")
        allocated(session="ses_sol_fallback", socket=row["socket"], agent=row["agent"])
        return "ses_sol_fallback"

    async def check(row):
        return Path(row["deliverable"]).read_text(encoding="utf-8")

    run = {"seatChoices": {"answerer": ["quick-neon-xhigh", "quick-sol61-xhigh"]}, "seats": {}}
    row, value = asyncio.run(research.seat_lifecycle(
        run, "answerer", prepare=prepare, start=start, check=check, wf=None, log=str(tmp_path / "boom.log")))
    assert started == ["quick-neon-xhigh", "quick-sol61-xhigh"]
    assert row["agent"] == "quick-sol61-xhigh" and value == "Answered on Sol.\n"
    first = run["seats"]["answerer"][0]
    assert first["failed"] is True and first["end"] == {"phase": "attention", "category": "neon_gate_closed"}


def test_boom_neon_session_counted_by_neon_switch_quiet_and_drain_and_closed_gate_skips_rung(tmp_path, monkeypatch, capsys):
    """Real scratch host proof: a boom Neon session is counted by `neon_switch quiet`, closed by `neon_switch drain`,
    and once the real H2 start gate is closed, both seat_choices and a live launch attempt skip Neon to the next rung."""
    import asyncio
    import json
    import os
    import uuid
    import oc_agy
    import oc_neon_switch
    import session_card as sc
    from claude_headless import card_writer
    from seat_turn import TurnEnd
    from test_neon_account import AccountHarness, EMAIL_A, sha_id, until
    from test_neon_quiet import _write_proc_entry

    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            await rig.open_gate("neon:personal")
            # Launch a real programless boom Neon session (same labels/row/launcher as _start_one for boom answerer).
            _, boom_session = await rig.launch(
                program=None,
                socket="[ap:BOOM01]",
                agent="quick-neon-xhigh",
                labels={
                    "kind": "boom",
                    "lifetime_class": "job",
                    "accounting_owner": "boom",
                    "quick": True,
                    "stamp_v": 1,
                    "row": "MGR_TOOL.boom",
                    "row_by": "default",
                    "launcher": "oc_view.answer",
                },
            )
            rec = boom_session.record
            eid = rec["execution_id"]
            pw = rec["process_witness"]
            # Complete one turn so the boom session is settled for drain.
            rig.turn_gate.write_text("go")
            mid = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=eid,
                                   generation=1, message_uuid=mid, original="answer boom", submitted="answer boom")
            await until(lambda: rig.host.store.agy_get("receipt", boom_session.sid, mid).get("completed"))
            await until(lambda: sc.settled(card_writer.neon_card(rec, source=boom_session.transcript.source())))

            # Mirror the boom's live process into fake /proc and prove `oc.sh neon_switch quiet` counts it.
            proc_entry = _write_proc_entry(
                rig.proc_dir, pw["pid"], comm="agy", ppid=os.getpid(), start_ticks=str(pw["start_ticks"]),
                environ={
                    "AGY_CONTEXT_EXECUTION_ID": eid,
                    "AGY_CONTEXT_GENERATION": str(rec["generation"]),
                    "AGY_CONTEXT_BINDING": boom_session.binding,
                },
            )
            capsys.readouterr()
            quiet_rc = await asyncio.to_thread(
                oc_neon_switch.main, ["quiet", "--json", "--socket", str(rig.host.socket_path)])
            quiet_before = json.loads(capsys.readouterr().out)
            assert quiet_rc == 1 and quiet_before["verdict"] == "no" and quiet_before["quiet"] is False
            assert any(row["session"] == eid and row["owner"] == "host" and row["known"] is True
                       for row in quiet_before["processes"])

            # Run `oc.sh neon_switch drain`: durably closes the H2 gate AND closes the settled boom Neon session.
            drain_rc = await asyncio.to_thread(
                oc_neon_switch.main,
                ["drain", "--json", "--socket", str(rig.host.socket_path),
                 "--decider-kind", "dan", "--decider-ref", "boom-quiesce-test"])
            drain_out = json.loads(capsys.readouterr().out)
            assert drain_rc == 0
            assert drain_out["gate"]["state"] == "closed" and drain_out["gate"]["reason"] == "drain"
            assert [row["execution_id"] for row in drain_out["closed"]] == [eid]
            assert drain_out["closed"][0]["closed"] is True
            assert boom_session.sid not in rig.host.antigravity.sessions
            assert rig.saved_quotas == [{"identity": sha_id(EMAIL_A), "label": "neon:personal"}]

            # Once the closed process leaves /proc, `neon_switch quiet` answers yes.
            import shutil
            shutil.rmtree(proc_entry)
            quiet_after_rc = await asyncio.to_thread(
                oc_neon_switch.main, ["quiet", "--json", "--socket", str(rig.host.socket_path)])
            quiet_after = json.loads(capsys.readouterr().out)
            assert quiet_after_rc == 0 and quiet_after["verdict"] == "yes" and quiet_after["quiet"] is True

            # Point OC_CLAUDE_HOST_SOCKET at this real scratch host (H2 gate is now durably closed).
            monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(rig.host.socket_path))
            ladders = {
                "boom_answerers": {"preferred": ["opus55-xhigh"], "acceptable": ["neon-xhigh"],
                                   "last_resort": ["sol61-xhigh"]},
                "boom_gatherers": {"company_facing": {"preferred": ["grok47sub-xhigh"],
                                                      "acceptable": ["haiku55-xhigh", "neon-xhigh"],
                                                      "last_resort": ["sol61-xhigh"]}},
            }
            ans_plan = await asyncio.to_thread(
                research.seat_choices, "answerer",
                reading=({"claude": "wall", "chatgpt": "cold", "neon": "cold"}, ladders))
            assert ans_plan == ["quick-sol61-xhigh"]
            gath_plan = await asyncio.to_thread(
                research.seat_choices, "gatherer", no_chinese=True,
                reading=({"grok": "wall", "claude": "wall", "chatgpt": "cold", "neon": "cold"}, ladders))
            assert gath_plan == ["quick-sol61-xhigh"]

            # Also prove a live launch attempt through seat_lifecycle against the real closed gate skips to rung 1.
            monkeypatch.setattr(research, "_session_on_socket",
                                lambda row: pytest.fail("closed gate must not reconcile socket"))
            monkeypatch.setattr(research.seat, "wait_any", lambda sid, seconds: 0)
            monkeypatch.setattr(research, "turn_end", lambda sid: TurnEnd("done"))

            async def prepare(row, parent):
                row["socket"] = f"[ap:LIVE{row['rung']}]"
                row["deliverable"] = str(tmp_path / f"live-{row['rung']}.md")

            def live_or_fallback(row, allocated):
                if row["agent"] == "quick-neon-xhigh":
                    # Real host launch against the closed H2 gate -> real SeatError(code="neon_gate_closed").
                    host = oc_agy.connect(str(rig.host.socket_path), wait=False)
                    oc_agy.call(host, "launch", host_uuid=str(uuid.uuid4()), model="gemini-4-neon", effort="xhigh",
                                system_prompt="boom", doctrine_source=str(rig.peer), agent="quick-neon-xhigh",
                                program=None, socket=row["socket"], parent=None,
                                labels={"kind": "boom", "quick": True})
                    pytest.fail("closed H2 gate must refuse launch")
                Path(row["deliverable"]).write_text("Fallback succeeded.\n", encoding="utf-8")
                allocated(session="ses_live_fallback", socket=row["socket"], agent=row["agent"])
                return "ses_live_fallback"

            async def check(row):
                return Path(row["deliverable"]).read_text(encoding="utf-8")

            run = {"seatChoices": {"answerer": ["quick-neon-xhigh", "quick-sol61-xhigh"]}, "seats": {}}
            winner, answer = await research.seat_lifecycle(
                run, "answerer", prepare=prepare, start=live_or_fallback, check=check,
                wf=None, log=str(tmp_path / "live-boom.log"))
            assert winner["agent"] == "quick-sol61-xhigh" and answer == "Fallback succeeded.\n"
            assert run["seats"]["answerer"][0]["end"] == {"phase": "attention", "category": "neon_gate_closed"}
        finally:
            await rig.finish()

    asyncio.run(scenario())
