"""Recorded cockpit fixtures: no live statements writes or program actions."""
import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import sys
import types
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
FIXTURES = Path(__file__).parent / "fixtures" / "allocator" / "cockpit"


def module():
    return importlib.import_module("oc_allocator_cockpit")


@pytest.fixture
def look():
    return json.loads((FIXTURES / "look.json").read_text())


def register_artifact(path, look_id="look:fixture", *, kind="look_snapshot", look_at=None,
                      sha256=None, size_bytes=None):
    """Register one file as a committed look artifact, exactly as perform_look does."""
    import hashlib

    from engine.alloc import Allocator
    from engine.store import Store

    path = Path(path)
    if sha256 is None:
        sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    if size_bytes is None:
        size_bytes = path.stat().st_size
    with Store.open() as store:
        writer = Allocator(store)
        with store.write("alloc") as tx:
            tx.execute("DELETE FROM alloc_artifacts WHERE look_id=? AND artifact_kind=?", (look_id, kind))
        writer.register_artifact(artifact_id=f"{kind}:{look_id}:{path.name}", look_id=look_id,
                                 artifact_kind=kind, path=str(path),
                                 sha256=sha256, size_bytes=size_bytes)
        if kind == "look_snapshot":
            with store.write("alloc") as tx:
                tx.execute("UPDATE alloc_look_state SET last_look_id=?, look_at=? WHERE scope='*'",
                           (look_id, look_at if look_at is not None else 0))


def write_record(home, record, *, look_id="look:fixture"):
    """Write one look record and register it as this store's committed look."""
    from oc_allocator_loop import _jsonable
    path = home / "looks" / "fixture.json"
    path.write_text(json.dumps(_jsonable(record)))
    register_artifact(path, look_id, look_at=record.get("look"))
    return path


@pytest.fixture
def home(tmp_path, monkeypatch, look):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    (tmp_path / "looks").mkdir()
    (tmp_path / "looks" / "fixture.json").write_text(json.dumps(look))
    register_artifact(tmp_path / "looks" / "fixture.json", look_at=look.get("look"))
    return tmp_path


def compile_fixture(look):
    known = json.loads((FIXTURES / "programs.json").read_text())
    keys = {p["key"] for p in known["programs"]}
    known["programs"].extend([
        {"key": row["key"], "cast": [{"role": "implementer", "agent": "sol61-xhigh"}],
         "ladders": {"implementers": {"roles": ["implementer"]}}} for row in look["programs"]
        if row["key"] not in keys])
    return known


def test_all_cockpit_parts_and_language(look):
    text = module().render(look, {"mode": "dry_run"}, compile_fixture(look))
    for part in ("ALLOCATOR", "Next change expected", "POOLS", "PROGRAMS", "WAITING",
                 "DUE NEXT", "NEEDS YOU", "LAST CHANGES", "MODE · dry run"):
        assert part in text
    assert "Astra and Fable are two passes" in text
    assert "prompt author:" not in text  # the role-local selection still matches its cast
    assert "implementers: sol61-xhigh" not in text  # unchanged cast seat omitted
    assert "implementers: glm53sub-max ×1" in text
    assert "sent, not yet confirmed" in text and "next launch" in text
    assert "undo: oc.sh allocator undo [ap:VIEW]" in text
    assert "waits until" in text and "five-hour window, not its monthly budget" in text
    assert "window watch" in text and "window_watch" not in text
    assert "finishes ~" in text and "finishes ?" in text
    assert text.splitlines()[-1] == look["dry_run_paragraph"]
    assert text.count("  why:") == len(look["programs"])


def test_render_is_pure_and_unbounded_at_twelve_programs(look):
    for i in range(7):
        row = copy.deepcopy(look["programs"][0])
        row.update(key=f"fixture-{i}", words=f"Fixture program {i}")
        look["programs"].append(row)
    before = copy.deepcopy(look)
    state = {"mode": "acting", "acting_on": ["[ap:VIEW]"]}
    programs = compile_fixture(look)
    old_state, old_programs = copy.deepcopy(state), copy.deepcopy(programs)
    text = module().render(look, state, programs)
    assert text.count("  why:") == 12
    assert "Fixture program 6" in text
    assert "MODE · acting on Conversation view" in text
    assert look == before and state == old_state and programs == old_programs


@pytest.fixture
def demand_a4():
    return json.loads((FIXTURES / "demand-a4.json").read_text())


@pytest.mark.parametrize("kind", ["measured", "tripped", "compiled"])
def test_a4_demand_line_is_one_honest_pure_line(look, demand_a4, kind):
    programs = compile_fixture(look)
    block = copy.deepcopy(demand_a4["compiled" if kind == "compiled" else "resolved"])
    if kind == "tripped":
        block.update(duty_label="stated", effective_burst=1)
        block["evidence"]["evidence_days"] = 0
        block["guard"].update(tripped=True, last_6h_line_hours=3.5, threshold_line_hours=0)
    programs["programs"][0]["demand"] = block
    before = copy.deepcopy((look, programs))
    text = module().render(look, {"mode": "dry_run"}, programs)
    lines = [line for line in text.splitlines() if line.startswith("  demand:")]
    assert len(lines) == 1
    if kind in ("measured", "compiled"):
        assert lines == [demand_a4[f"{kind}_line"]]
    else:
        assert "duty 0.25 (stated; evidence 0 days)" in lines[0]
        assert "burst 0.5 · effective burst 1" in lines[0]
        assert lines[0].endswith(
            "The guard tripped: 3.5 primary line-hours in 6 h exceeded 0; this look plans it flat out.")
    assert "raw_inputs" not in text and "Internal recorded figures" not in text
    assert "An existing allocation note" not in lines[0]
    assert (look, programs) == before


def test_a4_unadapted_cockpit_bytes_match_base(look, demand_a4, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        text = module().render(look, {"mode": "dry_run"}, compile_fixture(look))
        assert hashlib.sha256(text.encode()).hexdigest() == demand_a4["unadapted_render_sha256"]
        assert "  demand:" not in text
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("sidecar", [False, True])
def test_a4_status_overlays_recorded_demand_without_record_writes(
        home, monkeypatch, look, capsys, demand_a4, sidecar):
    record = saved_record(home, look)
    compiled = record["compiled_programs"]["programs"][0]
    # saved_record shares this object with its problem; persisted records do not.
    record["problem"] = copy.deepcopy(record["problem"])
    compiled["demand"] = copy.deepcopy(demand_a4["compiled"])
    record["problem"]["programs"][0]["demand"] = copy.deepcopy(demand_a4["resolved"])
    record_path = home / "looks" / "fixture.json"
    if sidecar:
        problem_path = home / "looks" / "fixture-problem.json"
        problem_path.write_text(json.dumps(record["problem"]))
        register_artifact(problem_path, "look:fixture", kind="problem_input")
        record["problem"]["programs"][0]["demand"] = copy.deepcopy(demand_a4["compiled"])
    write_record(home, record)
    before = snapshot(home)
    stub_pools(monkeypatch, look["look"])
    forbid_commands(monkeypatch)
    assert module().main(["status"]) == 0
    text = capsys.readouterr().out
    assert [line for line in text.splitlines() if line.startswith("  demand:")] == [
        demand_a4["measured_line"]]
    assert (home / "cockpit.txt").read_text() == text
    assert {key: value for key, value in snapshot(home).items() if key != "cockpit.txt"} == before
    assert record["compiled_programs"]["programs"][0]["demand"] == demand_a4["compiled"]


@pytest.mark.parametrize("value", [None, {}, {"duty": "odd", "evidence": None, "guard": []}])
def test_a4_incomplete_demand_still_renders(look, value):
    programs = compile_fixture(look)
    programs["programs"][0]["demand"] = value
    text = module().render(look, {"mode": "dry_run"}, programs)
    assert text.count("  demand:") == 1
    assert "not recorded" in text and "work left not recorded (not fed)" in text


@pytest.mark.parametrize("sidecar", ["absent", "unreadable", "directory"])
def test_a4_status_compiled_only_record_keeps_missing_figures_visible(
        home, monkeypatch, look, capsys, demand_a4, sidecar):
    record = saved_record(home, look)
    record["compiled_programs"]["programs"][0]["demand"] = copy.deepcopy(demand_a4["compiled"])
    record.pop("problem")
    record_path = write_record(home, record)
    if sidecar in ("unreadable", "directory"):
        problem_path = home / "looks" / "fixture-problem.json"
        if sidecar == "unreadable":
            problem_path.write_text("{")
            register_artifact(problem_path, "look:fixture", kind="problem_input")
        else:
            problem_path.mkdir()
            register_artifact(problem_path, "look:fixture", kind="problem_input",
                              sha256="0" * 64, size_bytes=0)
    before = copy.deepcopy(record)
    monkeypatch.setattr(module(), "_latest", lambda _: (
        {"mode": "dry_run"}, record, record["allocation"], record_path, []))
    stub_pools(monkeypatch, look["look"])
    forbid_commands(monkeypatch)
    if sidecar == "directory":
        # A registered artifact whose file cannot be read fails closed: Room verifies the
        # registered SHA-256 and raises CoverageError, so the cockpit reports exit 5.
        assert module().main(["status"]) == 5
        assert "artifact integrity failed" in capsys.readouterr().err
        assert record == before
        return
    assert module().main(["status"]) == 0
    text = capsys.readouterr().out
    assert [line for line in text.splitlines() if line.startswith("  demand:")] == [
        demand_a4["compiled_line"]]
    assert record == before


@pytest.fixture
def walkthrough23():
    return json.loads((FIXTURES / "walkthrough23.json").read_text())


@pytest.mark.parametrize("mode", ["dry_run", "acting", "frozen"])
def test_walkthrough23_unused_room_is_one_would_help_line_not_attention(walkthrough23, mode):
    f = walkthrough23
    allocation = {
        "look": f["now"], "headline": "0 running, 0 waiting · 1 needs you",
        "needs_you": [f["cap_notice"]],
        "notices": [
            {"scope": "room_help", "state": "active", "headline": f["room_notice"]},
            {"scope": "cockpit_attention", "state": "active", "headline": f["cap_notice"]},
        ],
        "pools": [{"account": f["account"], "next_reset": f["now"] + 3600}],
    }
    before = copy.deepcopy(allocation)
    state = {"mode": mode, "frozen": mode == "frozen", "acting_on": ["*"]}
    text = module().render(allocation, state, {})
    headline = text.splitlines()[0]
    assert "1 needs you" in headline and "3 needs you" not in headline
    needs = text.split("NEEDS YOU", 1)[1].split("LAST CHANGES", 1)[0]
    assert f["cap_notice"] in needs and f["room_notice"] not in needs
    help_lines = [line for line in text.splitlines() if line.startswith("Would help: ")]
    assert len(help_lines) == 1
    assert f["room_notice"] in help_lines[0]
    assert allocation == before


def test_walkthrough23_only_unused_room_leaves_nothing_needing_dan(walkthrough23):
    f = walkthrough23
    text = module().render({
        "look": f["now"], "headline": "0 running, 0 waiting · nothing needs you",
        "needs_you": [],
        "notices": [{"scope": "room_help", "state": "active", "headline": f["room_notice"]}],
        "pools": [{"account": f["account"], "next_reset": f["now"] + 3600}],
    }, {"mode": "dry_run"}, {})
    assert "nothing needs you" in text.splitlines()[0]
    assert "NEEDS YOU · nothing" in text


@pytest.mark.parametrize("recorded_notice", [False, True])
def test_walkthrough23_fresh_pool_help_is_single_and_keeps_existing_forecast(
        walkthrough23, usage, ledger, db_path, recorded_notice):
    import allocator_status
    f = walkthrough23
    report = allocator_status.build_status(usage, {"sessions": []}, now=f["now"],
                                           ledger_settings=ledger, ledger_path=db_path)
    for w in report["windows"]:
        w["reset"] = f["now"] + 48 * 3600
    w = next(w for w in report["windows"] if w["enabled"] and w["kind"] == "weekly")
    w.update(reset=f["now"] + 3600, lands=[20, 30])
    notice = f["room_notice"].replace(f["account"], w["account"])
    allocation = {
        "look": f["now"], "headline": "0 running, 0 waiting · 1 needs you",
        "needs_you": [notice] if recorded_notice else [],
        "notices": ([{"scope": "room_help", "state": "active", "headline": notice}]
                    if recorded_notice else []),
        "pools": [{"account": w["account"], "next_reset": w["reset"]}],
    }
    before = copy.deepcopy(report)
    text = module().render(allocation, {"mode": "dry_run"}, {}, pools=report)
    help_lines = [line for line in text.splitlines() if line.startswith("Would help: ")]
    assert len(help_lines) == (1 if recorded_notice else 0)
    if recorded_notice:
        assert help_lines[0].count(w["account"]) == 1
        assert notice in help_lines[0]
    assert report == before


@pytest.mark.parametrize("program_count", [9, 10, 12, 20])
@pytest.mark.parametrize("mode", ["dry_run", "acting", "frozen"])
def test_walkthrough23_why_lines_never_fold_at_ten_programs(walkthrough23, program_count, mode):
    f = walkthrough23
    rows = [{"key": f"fixture-{i}", "words": f"Fixture program {i}", "lines": 1,
             "state": "running", "why": f"{f['why']} for program {i}",
             "break_even": f["break_even"], "to_change_it": [f["to_change_it"]]}
            for i in range(program_count)]
    allocation = {"look": f["now"], "programs": rows, "notes": [f"Pricing note {i}" for i in range(40)]}
    before = copy.deepcopy(allocation)
    text = module().render(allocation, {"mode": mode, "frozen": mode == "frozen"}, {})
    why_lines = [line for line in text.splitlines() if line.startswith("  why: ")]
    assert len(why_lines) == program_count
    for row, why in zip(rows, why_lines):
        assert why == f"  why: {row['why']}; {f['break_even']} · to change it: {f['to_change_it']}"
    assert "<details" not in text and "why lines folded" not in text
    assert allocation == before


@pytest.mark.parametrize(("state", "phrase"), [
    ({"frozen": True}, "frozen"), ({"mode": "acting", "acting_on": ["*"]}, "acting on all"),
    ({"mode": "dry_run"}, "dry run")])
def test_modes(look, state, phrase):
    assert f"MODE · {phrase}" in module().render(look, state, {})


def test_frozen_render_keeps_recorded_no_action_paragraph(look):
    look["dry_run_paragraph"] = "This is a dry run: nothing was sent or launched."
    text = module().render(look, {"mode": "acting", "frozen": True}, {})
    assert "MODE · frozen" in text
    assert text.splitlines()[-1] == look["dry_run_paragraph"]
    assert text.count(look["dry_run_paragraph"]) == 1


def without_landing_labels(text):
    """Only the added landing and since-reset labels may differ from line A."""
    return "\n".join(re.split(r" · (?:landing uses |since reset: |pace since reset not recorded)",
                             line, maxsplit=1)[0] for line in text.splitlines()).replace(
        "lands if recent burn continues", "lands if nothing changes") + "\n"


def test_pool_slice_keeps_line_a_readings_and_adds_burn_labels(look, usage, ledger, db_path):
    import allocator_status
    from test_allocator_status import running
    report = allocator_status.build_status(usage, running(), now=look["look"],
                                            ledger_settings=ledger, ledger_path=db_path)
    raw = allocator_status.render_status(report)
    expected = raw[raw.index("POOLS"):raw.index("PROGRAM BURN")]
    rendered = module().render(look, {}, {}, pools=report)
    actual = rendered[rendered.index("POOLS"):rendered.index("PROGRAMS")]
    assert expected == without_landing_labels(actual)
    assert "lands if recent burn continues" in actual
    assert "PROGRAM BURN" not in rendered


def stub_pools(monkeypatch, now):
    import allocator_status
    monkeypatch.setattr(allocator_status, "_read_status_inputs", lambda args: ({"usage": {}, "running": {}}, []))
    report = {"schema": "allocator-status/1", "as_of": now, "notes": ["a stale meter still renders"],
              "programs": [], "accounts": [], "windows": [], "landing_aim": .95,
              "claude_reserve_points_a_day": 10, "openrouter_dollars_a_day": 20}
    monkeypatch.setattr(allocator_status, "build_status", lambda *args, **kwargs: report)


def test_status_uses_latest_look_and_atomic_one_file(home, monkeypatch, look, capsys):
    stub_pools(monkeypatch, look["look"] + 3600)
    before = snapshot(home)
    assert module().main(["status"]) == 0
    text = capsys.readouterr().out
    assert "last look 60 min ago" in text and "Conversation view" in text
    assert "a stale meter still renders" in text
    assert (home / "cockpit.txt").read_text() == text
    assert {key: value for key, value in snapshot(home).items() if key != "cockpit.txt"} == before
    assert {p.name for p in home.iterdir()} == {"looks", "cockpit.txt", "engine"}


def test_no_look_is_success_and_out_keeps_its_meaning(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "state"))
    from engine.alloc import Allocator
    from engine.store import Store
    with Store.open() as store:   # a schema-carrying store with no look registered yet
        Allocator(store)
    stub_pools(monkeypatch, 1794816000)
    out = tmp_path / "out"
    assert module().main(["status", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "POOLS" in text and "MODE · dry run" in text
    assert (out / "cockpit.txt").read_text() == text
    assert not (tmp_path / "state").exists()


def test_status_json_has_only_existing_schemas(home, monkeypatch, look, capsys):
    stub_pools(monkeypatch, look["look"])
    assert module().main(["status", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert {v["schema"] for v in result.values()} == {
        "allocator-status/1", "allocator-state/1", "seat-allocation/2"}


def test_old_workflowy_flag_is_not_reachable():
    with pytest.raises(SystemExit) as error:
        module().main(["status", "--workflowy", "[ap:NEVER]"])
    assert error.value.code == 2


@pytest.mark.parametrize("diagnostic", ["invalid choice: 'publish'",
                                      "oc.sh: no script oc_allocator_statements.py"])
def test_publish_missing_gate_writes_local_then_reports(home, monkeypatch, look, capsys, diagnostic):
    stub_pools(monkeypatch, look["look"])
    calls = []
    def missing(arguments):
        calls.append(arguments)
        return {"exit_code": 2, "stderr": diagnostic, "stdout": ""}
    monkeypatch.setattr(module(), "_invoke", missing)
    assert module().main(["status", "--publish"]) == 2
    assert (home / "cockpit.txt").exists()
    assert calls == [["allocator_statements", "publish", "--file", str(home / "cockpit.txt")]]
    assert "publish: not built yet (G2)" in capsys.readouterr().err


def test_publish_delegates_the_complete_local_file(home, monkeypatch, look, capsys):
    stub_pools(monkeypatch, look["look"])
    def publish(arguments):
        assert arguments == ["allocator_statements", "publish", "--file", str(home / "cockpit.txt")]
        assert "Conversation view" in Path(arguments[-1]).read_text()
        return {"exit_code": 0, "stdout": "published the cockpit\n", "stderr": ""}
    monkeypatch.setattr(module(), "_invoke", publish)
    assert module().main(["status", "--publish"]) == 0
    assert capsys.readouterr().out.endswith("published the cockpit\n")


def test_json_publication_keeps_stdout_json(home, monkeypatch, look, capsys):
    stub_pools(monkeypatch, look["look"])
    monkeypatch.setattr(module(), "_invoke", lambda args: {
        "exit_code": 0, "stdout": "published the cockpit\n", "stderr": ""})
    assert module().main(["status", "--publish", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["allocation"]["schema"] == "seat-allocation/2"
    assert captured.err == "published the cockpit\n"


def snapshot(home):
    """Every look file and its bytes; the engine store's own WAL side files are not look output."""
    return {str(p.relative_to(home)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in home.rglob("*") if p.is_file() and p.relative_to(home).parts[0] != "engine"}


def saved_record(home, look):
    program = {"key": "[ap:VIEW]", "program": "[ap:VIEW]", "words": "Conversation view",
               "class": "ordinary", "care": "flexible", "prices": {"recorded": {"value": 1}},
               "options": [], "rule": {"lines": 2}, "current": {"lines": 2}, "ladders": {},
               "credit_hours": {"chatgpt:personal/weekly": 3}}
    record = {"look": look.get("look"), "look_id": "look:fixture",
              "allocation": look, "paragraph": look["dry_run_paragraph"],
              "compiled_programs": {"schema": "allocator-programs/1", "programs": [program]},
              "problem": {"schema": "seat-allocation-problem/2", "now": look["look"], "programs": [program],
                          "windows": [{"id": "chatgpt:personal/weekly", "limit": 100, "used": 6,
                                       "unit": "points", "basis": "stale", "resets_at": 1795300000}]},
              "context": {"now": look["look"], "windows": [], "rates": [{"label": "prior"}],
                          "multipliers": {"[ap:VIEW]|chatgpt:personal": {"value": 1, "label": "measured"}},
                          "seed": 1, "runs": 200, "horizon_hours": 168},
              "statements": {"schema": "allocator-statements/1",
                             "programs": {"[ap:VIEW]": {"policy": {"class": "ordinary", "care": "flexible"}}}}}
    write_record(home, record)
    return record


def forbid_commands(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("a read-only explanation called a launcher command")
    monkeypatch.setattr(module(), "_invoke", forbidden)


def test_why_reads_only_record_and_state(home, monkeypatch, look, capsys):
    saved_record(home, look)
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["why", "[ap:VIEW]", "--all"]) == 0
    assert snapshot(home) == before
    text = capsys.readouterr().out
    assert "care flexible" in text and "6 more points" in text
    assert "Reading at" in text and "stale" in text
    assert "chatgpt:personal/weekly" in text
    assert "measured" not in "\n".join(line for line in text.splitlines() if line.startswith("Reading at"))


def test_display18_why_shows_binding_readings_and_all_is_complete(home, monkeypatch, look, capsys):
    record = saved_record(home, look)
    windows = [
        {"id": f"pool:main/{name}", "used": i, "limit": 100, "unit": "points",
         "basis": "measured", "observed_at": look["look"], "resets_at": look["look"] + 3600}
        for i, name in enumerate(("weekly", "monthly", "five_hour"))]
    row = record["allocation"]["programs"][0]
    row["binding_windows"] = [w["id"] for w in windows[:2]]
    record["context"]["windows"] = windows
    write_record(home, record)
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["why", row["key"]]) == 0
    text = capsys.readouterr().out
    readings = [line for line in text.splitlines() if line.startswith("Reading at")]
    assert len(readings) == 2
    assert all(any(w["id"] in line for line in readings) for w in windows[:2])
    assert "1 other reading" in text and "--all" in text
    assert module().main(["why", row["key"], "--all"]) == 0
    assert len([line for line in capsys.readouterr().out.splitlines() if line.startswith("Reading at")]) == 3
    assert snapshot(home) == before


def test_display18_why_labels_missing_binding_in_legacy_look(home, monkeypatch, look, capsys):
    record = saved_record(home, look)
    for row in record["allocation"]["programs"]:
        row.pop("binding", None)
        row.pop("binding_windows", None)
        if row.get("wait"):
            row["wait"].pop("window", None)
    record["allocation"]["waiting"] = []
    write_record(home, record)
    forbid_commands(monkeypatch)
    assert module().main(["why", "[ap:VIEW]"]) == 0
    text = capsys.readouterr().out
    assert "binding reading was not recorded" in text
    assert "--all" in text
    assert not any(line.startswith("Reading at") for line in text.splitlines())


def gates(monkeypatch, look, seen):
    def compile_programs(statements, cast, agents_dir):
        seen["statements"] = copy.deepcopy(statements)
        return {"programs": [{"program": "[ap:VIEW]", "key": "[ap:VIEW]", "words": "Conversation view",
                              **statements["programs"]["[ap:VIEW]"]["policy"],
                              "ladders": {"implementers": {"seats": [{"agent": "glm53sub-max"}]}}}]}
    compiler = types.SimpleNamespace(LANGUAGE={"classes": {"important": {}}, "care": {"open": {}},
                                              "defaults": {"solve_seconds": 300}},
                                     compile_programs=compile_programs, care_value=lambda v: (v, 2))
    def option_ratios(program, context):
        return {"prices": {"recorded": {"value": 999}, "new seat": {"value": 2, "label": "unmeasured"}},
                "options": [], "speed": {}}
    def price(plan, context):
        seen.setdefault("plans", []).append(copy.deepcopy(plan))
        assert {k: v for k, v in context.items() if k != "program"} == seen["original"]["context"]
        assert context["program"]["key"] == "[ap:VIEW]"
        seen.setdefault("price_programs", []).append(copy.deepcopy(context["program"]))
        return {"schema": "allocator-price-tag/1", "figures": {"finish": {"median": 1795100000,
                "p90": 1795300000, "label": "prior"}, "work": {"deferred_line_hours":
                {"value": 2, "label": "prior"}, "lost_line_hours": {"value": 0, "label": "measured"}}},
                "fits_now": {"fits": True}}
    def decide(problem, **kwargs):
        seen["problem"] = copy.deepcopy(problem)
        seen["solve_arguments"] = kwargs
        result = copy.deepcopy(look)
        result["programs"][0]["lines"] = problem["programs"][0]["rule"]["lines"]
        return result
    evaluator = types.SimpleNamespace(option_ratios=option_ratios, price=price)
    solver = types.SimpleNamespace(greedy_fill=decide, solve=decide)
    for name, value in (("oc_allocator_compile", compiler), ("oc_allocator_price", evaluator),
                        ("oc_allocator_loop", solver), ("oc_allocator_plan", solver)):
        monkeypatch.setitem(sys.modules, name, value)


@pytest.mark.parametrize("change", ["lines=3", "care=open", "class=important"])
@pytest.mark.parametrize("decider", ["greedy", "solver"])
def test_what_if_uses_recorded_inputs_without_writes(home, monkeypatch, look, capsys, change, decider):
    look["decider"] = decider
    record = saved_record(home, look)
    seen = {"original": record}
    gates(monkeypatch, look, seen)
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["what-if", "[ap:VIEW]", change]) == 0
    assert snapshot(home) == before
    problem = seen["problem"]
    assert problem["windows"] == record["problem"]["windows"]
    assert problem["now"] == record["problem"]["now"]
    assert problem["programs"][0]["prices"]["recorded"] == {"value": 1}
    assert problem["programs"][0]["credit_hours"] == record["problem"]["programs"][0]["credit_hours"]
    if change == "lines=3":
        assert problem["programs"][0]["hold_lines"] == 3
        assert problem["programs"][0]["rule"]["lines"] == 3
        assert "statements" not in seen
    else:
        field, value = change.split("=")
        expected = copy.deepcopy(record["statements"])
        expected["programs"]["[ap:VIEW]"]["policy"][field] = value
        assert seen["statements"] == expected
        assert problem["programs"][0]["prices"]["new seat"]["label"] == "unmeasured"
        assert problem["programs"][0]["ladders"]["implementers"]["seats"][0]["agent"] == "glm53sub-max"
    assert len(seen["plans"]) == 2
    assert seen["plans"][0]["seats"]["findings"]["agent"] == "astra-max"
    assert seen["plans"][0]["seats"]["deciding"]["agent"] == "fable52-max"
    assert seen["price_programs"][0] == record["problem"]["programs"][0]
    if change == "care=open":
        assert seen["price_programs"][1]["care"] == "open"
    text = capsys.readouterr().out
    assert "nothing changed" in text and "As recorded:" in text and "What if:" in text
    assert "line-hours deferred" in text and "line-hours lost" in text
    assert "finishes ~" in text


def test_a4_unadapted_what_if_bytes_match_base(home, monkeypatch, look, capsys, demand_a4):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        record = saved_record(home, look)
        gates(monkeypatch, look, {"original": record})
        forbid_commands(monkeypatch)
        before = snapshot(home)
        assert module().main(["what-if", "[ap:VIEW]", "care=open"]) == 0
        text = capsys.readouterr().out
        assert hashlib.sha256(text.encode()).hexdigest() == demand_a4["unadapted_what_if_sha256"]
        assert snapshot(home) == before
    finally:
        monkeypatch.undo()
        time.tzset()


def test_a4_unadapted_status_bytes_match_base(home, monkeypatch, look, capsys, demand_a4):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        saved_record(home, look)
        stub_pools(monkeypatch, look["look"])
        forbid_commands(monkeypatch)
        assert module().main(["status"]) == 0
        text = capsys.readouterr().out
        assert hashlib.sha256(text.encode()).hexdigest() == demand_a4["unadapted_status_sha256"]
        assert (home / "cockpit.txt").read_text() == text
    finally:
        monkeypatch.undo()
        time.tzset()


def a4_recorded_problem(tripped=False):
    from test_oc_allocator_demand import build, real_example_inputs, report
    f, state = real_example_inputs()
    key = f["programs"]["programs"][0]["key"]
    figures = report(tripped=tripped)
    f["prices"]["demand"] = {key: figures}
    return f, build(f, state), figures


def a4_fresh_variant(problem, statements, field, value, figures, context):
    """Independent fresh-input construction of the A0 §6.3 postcondition."""
    import oc_allocator
    import oc_allocator_compile as compiler
    import oc_allocator_demand as demand
    import oc_allocator_price as evaluator
    original = problem["programs"][0]
    statements = copy.deepcopy(statements)
    statements["programs"][original["program"]]["policy"][field] = value
    compiled = compiler.compile_programs(statements, {}, str(oc_allocator.AGENTS_DIR))["programs"][0]
    raw = copy.deepcopy(original)
    raw.update(copy.deepcopy(original["demand"]["raw_inputs"]))
    for name, setting in compiled.items():
        if name not in ("key", "program"):
            raw[name] = copy.deepcopy(setting)
    ratios = evaluator.option_ratios(raw, context)
    for name, cells in ratios["prices"].items():
        raw["prices"].setdefault(name, copy.deepcopy(cells))
    levels = {option["audit_level"] for option in raw["options"]}
    raw["options"].extend(copy.deepcopy(option) for option in ratios["options"]
                          if option["audit_level"] not in levels)
    for seat, speed in ratios["speed"].items():
        raw["speed"].setdefault(seat, speed)
    demand.adapt(raw, figures, now=problem["now"],
                 first_period_hours=(problem["periods"][0]["end"] - problem["now"]) / 3600,
                 windows=problem["windows"])
    return raw


@pytest.mark.parametrize("tripped", [False, True])
@pytest.mark.parametrize(("field", "value"), [("care", "open"), ("class", "important")])
def test_a4_compiled_variant_equals_one_fresh_adapt(monkeypatch, tripped, field, value):
    import oc_allocator_compile as compiler
    import oc_allocator_demand as demand
    import oc_allocator_price as evaluator
    f, problem, figures = a4_recorded_problem(tripped)
    original = problem["programs"][0]
    key = original["key"]
    context = {**copy.deepcopy(f["prices"]["context"]), "windows": problem["windows"]}
    expected = a4_fresh_variant(problem, f["statements"], field, value, figures, context)
    before = copy.deepcopy((problem, f["statements"], context))
    calls = []
    actual_adapt = demand.adapt
    def track(program, *args, **kwargs):
        calls.append(program["key"])
        return actual_adapt(program, *args, **kwargs)
    monkeypatch.setattr(demand, "adapt", track)
    actual = module()._compiled_variant(
        problem, f["statements"], key, field, value, compiler, evaluator, context)["programs"][0]
    assert calls == [key]
    assert actual == expected
    if field == "care":
        assert len(actual["audit_levels"]) > len(original["audit_levels"])
        assert any({seat["seat"] for seat in ladder["seats"]} -
                   {seat["seat"] for seat in original["ladders"][name]["seats"]}
                   for name, ladder in actual["ladders"].items())
    assert (problem, f["statements"], context) == before


@pytest.mark.parametrize("tripped", [False, True])
def test_a4_every_word_neighbor_equals_one_fresh_adapt(monkeypatch, tripped):
    import oc_allocator_compile as compiler
    import oc_allocator_demand as demand
    import oc_allocator_price as evaluator
    f, problem, figures = a4_recorded_problem(tripped)
    key = problem["programs"][0]["key"]
    context = {**copy.deepcopy(f["prices"]["context"]), "windows": problem["windows"]}
    calls = []
    actual_adapt = demand.adapt
    def track(program, *args, **kwargs):
        calls.append(program["key"])
        return actual_adapt(program, *args, **kwargs)
    monkeypatch.setattr(demand, "adapt", track)
    variants = module()._word_variants(
        problem, {"statements": f["statements"]}, key, compiler, evaluator, context)
    assert "care=open" in variants
    assert calls == [key] * len(variants)
    monkeypatch.setattr(demand, "adapt", actual_adapt)
    for setting, candidate in variants.items():
        field, value = setting.split("=")
        assert candidate["programs"][0] == a4_fresh_variant(
            problem, f["statements"], field, value, figures, context)


def test_a4_lines_what_if_keeps_recorded_block(home, monkeypatch, look, capsys):
    from allocator_stability.frozen import canonical, loads
    f, problem, _ = a4_recorded_problem()
    key = problem["programs"][0]["key"]
    record = saved_record(home, look)
    record.update(problem=problem, statements=f["statements"])
    row = copy.deepcopy(look["programs"][0])
    row.update(key=key, program=key, words="Dan's example", lines=1)
    look["programs"] = [row]
    record["allocation"] = look
    write_record(home, record)
    seen = {}
    def decide(candidate, **kwargs):
        seen["problem"] = copy.deepcopy(candidate)
        return look
    solver = types.SimpleNamespace(greedy_fill=decide)
    evaluator = types.SimpleNamespace(price=lambda *args: {"fits_now": {"fits": True}})
    monkeypatch.setattr(module(), "_gate", lambda name, *args: (
        evaluator if name == "oc_allocator_price" else solver))
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["what-if", key, "lines=1"]) == 0
    expected = loads(canonical(problem))
    expected["programs"][0]["hold_lines"] = 1
    expected["programs"][0].setdefault("rule", {})["lines"] = 1
    assert seen["problem"] == expected
    assert seen["problem"]["programs"][0]["demand"] == loads(canonical(problem["programs"][0]["demand"]))
    assert snapshot(home) == before


def test_registered_problem_and_look_restore_typed_keys(home):
    from allocator_stability.frozen import dump
    problem = {"programs": [{"key": "[ap:VIEW]", "prices": {
        ("gpt-6.1-sol@xhigh", "implementers"): {"chatgpt:personal/week": {"mean": 2}}}}]}
    record = {"look_id": "look:typed", "problem": problem,
              "evaluator_context": {"multipliers": {("[ap:VIEW]", "chatgpt:personal"): 1.25}}}
    path = home / "looks" / "typed.json"
    dump(path, record)
    notes = []
    assert module()._read_json(path, notes) == record and notes == []
    artifact = home / "typed-problem.json"
    dump(artifact, problem)
    register_artifact(artifact, "look:typed", kind="problem_input")
    assert module()._problem(record, path) == problem


@pytest.mark.parametrize("have_statements", [True, False])
def test_fix20_what_if_calls_efficient_set_with_authoritative_variants(
        home, monkeypatch, look, capsys, have_statements):
    language = copy.deepcopy(importlib.import_module("oc_allocator_compile").LANGUAGE)
    look["decider"] = "solver"
    record = saved_record(home, look)
    record["problem"]["language"] = language
    if not have_statements:
        record["statements"] = {}
    write_record(home, record)
    seen = {"original": record}
    gates(monkeypatch, look, seen)
    compiler = sys.modules["oc_allocator_compile"]
    compiler.LANGUAGE = language
    compiled = []
    def compile_variant(statements, cast, agents_dir):
        policy = statements["programs"]["[ap:VIEW]"]["policy"]
        compiled.append(copy.deepcopy(policy))
        return {"programs": [{"key": "[ap:VIEW]", "program": "[ap:VIEW]", "words": "Conversation view",
                **copy.deepcopy(policy),
                "ladders": {"implementers": {"roles": ["implementer"], "seats": [
                    {"agent": "allowed-seat", "seat": "allowed-model@max"}]}},
                "role_overrides": {"prompt author": {"ladder": "prompt_authors",
                    "roles": ["prompt author"], "seats": [{"seat": "only-allowed@max"}]}}}]}
    compiler.compile_programs = compile_variant
    def efficient(problem, program, *, variants=None):
        seen["efficient"] = copy.deepcopy((problem, program, variants))
        if have_statements:
            assert len(variants) == 4
            for candidate in variants.values():
                p = candidate["programs"][0]
                assert p["ladders"]["implementers"]["seats"][0]["seat"] == "allowed-model@max"
                assert p["role_overrides"]["prompt author"]["seats"] == [{"seat": "only-allowed@max"}]
                assert p["prices"]["recorded"] == {"value": 1}
            return [{"setting": "care=open", "status": "solved", "consequence": "One recorded alternative.",
                     "command": 'oc.sh allocator set "[ap:VIEW]" care open'}]
        assert variants == {}
        return [{"setting": "care=open", "status": "unavailable", "reason": "needs a recompile through G2",
                 "command": 'oc.sh allocator set "[ap:VIEW]" care open'}]
    sys.modules["oc_allocator_plan"].efficient_set = efficient
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["what-if", "[ap:VIEW]", "lines=3"]) == 0
    text = capsys.readouterr().out
    assert "efficient" in seen
    assert len(compiled) == (4 if have_statements else 0)
    assert "Other one-word choices" in text
    assert ("One recorded alternative." if have_statements else "unavailable") in text
    assert snapshot(home) == before


def test_what_if_reads_registered_problem_not_rebuilt_inputs(home, monkeypatch, look):
    record = saved_record(home, look)
    sibling = copy.deepcopy(record["problem"])
    sibling["windows"][0]["used"] = 17
    problem_path = home / "looks" / "fixture-problem.json"
    problem_path.write_text(json.dumps(sibling))
    register_artifact(problem_path, record["look_id"], kind="problem_input")
    seen = {"original": record}
    gates(monkeypatch, look, seen)
    forbid_commands(monkeypatch)
    assert module().main(["what-if", "[ap:VIEW]", "lines=3"]) == 0
    assert seen["problem"]["windows"][0]["used"] == 17


def test_integration4_what_if_uses_current_five_minute_budget(home, monkeypatch, look):
    look["decider"] = "solver"
    record = saved_record(home, look)
    record["problem"]["language"] = {"defaults": {"solve_seconds": 10}}
    write_record(home, record)
    seen = {"original": record}
    gates(monkeypatch, look, seen)
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["what-if", "[ap:VIEW]", "lines=3"]) == 0
    assert seen["solve_arguments"] == {"time_limit": 300}
    assert seen["problem"]["language"]["defaults"]["solve_seconds"] == 10
    assert snapshot(home) == before


def test_integration4_greedy_preview_is_labelled_beside_solver_rows(home, look, capsys):
    look["decider"] = "solver"
    preview = look["programs"][0]
    preview.update(preview_only=True, preview_decider="greedy")
    saved_record(home, look)
    before = copy.deepcopy(look)
    text = module().render(look, {"mode": "dry_run"}, {})
    program_line = next(line for line in text.splitlines() if line.startswith(preview["words"] + " ·"))
    assert "preview (rule fill)" in program_line
    assert module().main(["why", preview["key"]]) == 0
    explanation = capsys.readouterr().out
    assert "decided by preview (rule fill)" in explanation
    assert "decided by solver" not in explanation
    assert look == before


@pytest.mark.parametrize("field", ["care", "class"])
def test_old_look_without_statements_does_not_claim_new_care(home, monkeypatch, look, capsys, field):
    record = saved_record(home, look)
    del record["statements"]
    write_record(home, record)
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["what-if", "[ap:VIEW]", f"{field}=open"]) == 2
    assert snapshot(home) == before
    assert f"did not keep the statements needed for {field}" in capsys.readouterr().out


@pytest.mark.parametrize(("arguments", "expected"), [
    (["pin", "[ap:VIEW]", "implementers"], ["pin", "[ap:VIEW]", "implementers"]),
    (["pin", "[ap:VIEW]", "prompt author", "off"], ["pin", "[ap:VIEW]", "prompt author", "off"]),
    (["never", "glm53sub-max", "audits"], ["never", "glm53sub-max", "audits"]),
    (["hold", "[ap:VIEW]", "2"], ["hold", "[ap:VIEW]", "2"]),
    (["hold", "[ap:VIEW]", "off"], ["hold", "[ap:VIEW]", "off"]),
    (["set", "[ap:VIEW]", "class", "important"], ["set", "[ap:VIEW]", "class", "important"]),
    (["set", "[ap:VIEW]", "care", "open"], ["set", "[ap:VIEW]", "care", "open"]),
])
def test_corrections_only_delegate_their_exact_key(home, monkeypatch, capsys, arguments, expected):
    calls = []
    def invoke(argv):
        calls.append(argv)
        return {"exit_code": 0, "stdout": "changed only the requested key\n", "stderr": ""}
    monkeypatch.setattr(module(), "_invoke", invoke)
    before = snapshot(home)
    assert module().main(arguments) == 0
    assert calls == [["allocator_statements", *expected]]
    assert snapshot(home) == before
    assert capsys.readouterr().out == "changed only the requested key\n"


def test_missing_gate_is_lazy_and_changes_nothing(home, monkeypatch, look, capsys):
    saved_record(home, look)
    forbid_commands(monkeypatch)
    original = module().importlib.import_module
    def missing(name):
        if name == "oc_allocator_price":
            raise ModuleNotFoundError(name, name=name)
        return original(name)
    monkeypatch.setattr(module().importlib, "import_module", missing)
    before = snapshot(home)
    assert module().main(["what-if", "[ap:VIEW]", "lines=3"]) == 2
    assert snapshot(home) == before
    assert "what-if: not built yet (G2)" in capsys.readouterr().out


def test_zero_line_wait_is_not_priced_as_an_invented_active_plan(home, monkeypatch, look, capsys):
    record = saved_record(home, look)
    seen = {"original": record}
    gates(monkeypatch, look, seen)
    forbid_commands(monkeypatch)
    assert module().main(["what-if", "[ap:VIEW]", "lines=0"]) == 0
    assert len(seen["plans"]) == 1
    assert "What if: 0 lines; no active plan to price" in capsys.readouterr().out


def test_changed_role_is_named_without_widening_to_its_ladder(look):
    look["programs"][0]["role_seats"]["prompt author"]["agent"] = "sol61-xhigh"
    text = module().render(look, {}, compile_fixture(look))
    assert "prompt author: sol61-xhigh" in text
    assert "prompt authors: sol61-xhigh" not in text


def test_fixture_status_identifies_the_short_window(home, monkeypatch, look, capsys):
    monkeypatch.setenv("OC_USAGE_DB", str(home / "no-ledger"))
    write_record(home, {"allocation": look, "look": look["look"],
                        "compiled_programs": compile_fixture(look)})
    assert module().main(["status", "--usage", str(FIXTURES / "usage.json"),
                          "--running", str(FIXTURES / "running.json"), "--now", str(look["look"])]) == 0
    text = capsys.readouterr().out
    assert text.startswith("ALLOCATOR · " + module()._when(look["look"]))
    assert "100/100 points" in text
    assert "five-hour window, not its monthly budget" in text
    assert "as written" in text and "cast comparison unavailable" not in text


def test_missing_statements_script_reports_the_gate(monkeypatch, capsys):
    monkeypatch.setattr(module(), "_invoke", lambda args: {
        "exit_code": 2, "stdout": "", "stderr": "oc.sh: no script oc_allocator_statements.py"})
    assert module().main(["hold", "[ap:VIEW]", "2"]) == 2
    assert capsys.readouterr().out == "hold: not built yet (G2)\n"


def test_line_a_pool_readings_stay_pinned_with_landing_labels(tmp_path, ledger):
    import allocator_status
    previous = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "UTC"
        time.tzset()
        report = allocator_status.build_status(
            json.loads((FIXTURES / "usage.json").read_text()), {"sessions": []}, now=1794816000,
            ledger_settings=ledger, ledger_path=tmp_path / "no-ledger")
        text = "\n".join(module()._pool_lines(report)) + "\n"
        assert without_landing_labels(text).splitlines() == (FIXTURES / "pools-utc.txt").read_text().splitlines()
        assert "lands if recent burn continues" in text
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()


def test_unmapped_role_facts_appear_once_per_program_in_note_block_only(look):
    compiled = compile_fixture(look)
    note = "Unmapped role spec_auditor: keeps its cast as written (strict)."
    for p in compiled["programs"]:
        p["notes"] = [note]
        look.setdefault("notes", []).append(f"{p.get('words') or p['key']}: {note}")
    text = module().render(look, {}, compiled)
    assert "Unmapped role" not in "\n".join(line for line in text.splitlines() if line.startswith("  why:"))
    assert text.count(note) == len(compiled["programs"])
    assert all(line.startswith("Note: ") for line in text.splitlines() if note in line)


@pytest.mark.parametrize("projections,lands,basis", [
    ({"h1": 271.3, "h24": 112.2, "h6": 289.8}, [112.2, 289.8], "1 day – 6 h burn"),
    ({"h6": 60, "h1": 20, "h24": 40}, [20, 60], "1 h – 6 h burn"),
    ({"h6": 16, "h24": 15.8, "h1": 16}, [15.8, 16], "1 day – 1 h / 6 h burn"),
    ({"h24": 50, "h6": 50, "h1": 50}, [50, 50], "1 h / 6 h / 1 day burn"),
    ({}, [20, 60], "burn lookbacks not recorded"),
    ({"h6": 60, "h1": None, "h24": 40}, [40, 60], "1 day – 6 h burn")])
def test_landing_labels_name_actual_endpoint_burns(projections, lands, basis):
    window = {"lands": lands, "pace": {"projected_percent_at_reset": projections}}
    before = copy.deepcopy(window)
    assert module()._landing_basis(window) == basis
    assert basis in module()._landing_text(window)
    assert window == before


def test_cash_landing_label_reuses_line_a_daily_burn():
    from allocator_status import _lands
    window = {"kind": "cash_day", "size": 20, "used": 2, "reset": 43200,
              "pace": {"burn_per_day": {"d1": {"rate": 4}, "d7": {"rate": 8}}}}
    window["lands"] = _lands({**window, "kind": "cash", "period": "daily"}, 0)
    assert window["lands"] == [20, 30]
    assert module()._landing_basis(window, 0) == "1 day – 7 days burn"


@pytest.fixture
def pace_reset23():
    return json.loads((FIXTURES / "pace-reset23.json").read_text())


@pytest.mark.parametrize("case_index", [0, 1, 2])
def test_walkthrough23_since_reset_average_uses_usage_units_and_words(pace_reset23, case_index):
    from oc_usage_api import pace_line
    f, case = pace_reset23, pace_reset23["cases"][case_index]
    w = {"kind": "daily" if case["unit"] == "usd" else "weekly", "unit": case["unit"],
         "used": case["used"], "seconds": case["seconds"],
         "resets_at": f["now"] + case["seconds"] - case["elapsed_hours"] * 3600}
    expected_usage = pace_line({
        "unit": "percent" if case["unit"] == "points" else case["unit"],
        "pace": {"burn_per_hour": {"h24": {"rate": case["used"] / case["elapsed_hours"],
                                         "measured_over_hours": case["elapsed_hours"]}}}})
    assert module()._since_reset_pace(w, f["now"]) == case["text"]
    assert case["text"] == "since reset: " + expected_usage


@pytest.mark.parametrize("change", [
    {"seconds": None}, {"used": None},
    {"resets_at": 1794902400}, {"resets_at": 1794902400 + 604800},
])
def test_walkthrough23_since_reset_unknowns_are_not_an_invented_rate(pace_reset23, change):
    w = {"kind": "weekly", "used": 24, "unit": "points", "seconds": 604800,
         "resets_at": pace_reset23["now"] + 156 * 3600, **change}
    assert module()._since_reset_pace(w, pace_reset23["now"]) == "pace since reset not recorded"


def test_walkthrough23_unknown_reset_has_no_since_reset_rate(pace_reset23):
    assert module()._since_reset_pace(
        {"kind": "weekly", "used": 24, "unit": "points", "seconds": 604800, "resets_at": None},
        pace_reset23["now"]) is None


@pytest.mark.parametrize("kind", ["five_hour", "rolling_5h", "wallet"])
def test_walkthrough23_limit_only_windows_have_no_since_reset_pace(pace_reset23, kind):
    w = {"kind": kind, "used": 24, "unit": "points", "seconds": 18000,
         "resets_at": pace_reset23["now"] + 3600}
    assert module()._since_reset_pace(w, pace_reset23["now"]) is None


def test_walkthrough23_saved_and_fresh_pool_rows_show_same_reset_pace(pace_reset23, usage, ledger, db_path):
    import allocator_status
    f = pace_reset23
    report = allocator_status.build_status(usage, {"sessions": []}, now=f["now"],
                                           ledger_settings=ledger, ledger_path=db_path)
    w = next(w for w in report["windows"] if w["enabled"] and w["kind"] == "weekly")
    w.update(used=24, width=604800, reset=f["now"] + 156 * 3600, lands=[80, 120],
             pace={"projected_percent_at_reset": {"h24": 80, "h6": 120}})
    saved_window = {**w, "seconds": w["width"], "resets_at": w["reset"]}
    allocation = {"look": f["now"], "headline": "0 running, 0 waiting · nothing needs you",
                  "pools": [{"account": w["account"], "binding": w["id"], "used": 24,
                             "lands": [80, 120], "next_reset": w["reset"]}]}
    record = {"problem": {"windows": [saved_window]}, "allocation": allocation}
    before = copy.deepcopy(record), copy.deepcopy(report)
    view = module()._record_view(record, allocation)
    saved = module().render(view, {}, {})
    fresh = module().render(view, {}, {}, pools=report)
    for text in (saved, fresh):
        pool_line = next(line for line in text.splitlines()
                         if line.startswith(w["account"]) and "80" in line and "120" in line)
        assert f["cases"][0]["text"] in pool_line
    assert record == before[0] and report == before[1]


def test_fresh_pool_rows_label_each_actual_range_without_reforecast(look, usage, ledger, db_path):
    import allocator_status
    from test_allocator_status import running
    report = allocator_status.build_status(usage, running(), now=look["look"],
                                           ledger_settings=ledger, ledger_path=db_path)
    for window in report["windows"]:
        if window["enabled"] and window.get("lands"):
            window["lands"] = [112.2, 289.8]
            window["pace"] = {"projected_percent_at_reset": {"h1": 271.3, "h6": 289.8, "h24": 112.2}}
    before = copy.deepcopy(report)
    text = "\n".join(module()._pool_lines(report))
    assert "landing uses 1 day – 6 h burn" in text
    assert report == before
    assert without_landing_labels(text) == "\n".join(
        allocator_status.render_status(report).splitlines()[1:
            allocator_status.render_status(report).splitlines().index(
                 "PROGRAM BURN · totals over 1 / 6 / 24 h · role × model@level")]) + "\n"


@pytest.fixture
def notes_0230():
    fixture = json.loads((FIXTURES / "notes-0230.json").read_text())
    fixture["allocation"]["notes"] = (
        fixture["shared_notes"] * fixture["program_count"] + fixture["single_notes"])
    return fixture


def note_rows(text):
    return [line.removeprefix("Note: ") for line in text.splitlines() if line.startswith("Note: ")]


def note_facts(notes):
    """Independent expansion of old individual notes and new grouped notes."""
    facts = []
    for text in notes:
        if match := re.fullmatch(r"(.+?) in (.+): (.+)", text):
            seat, role, kind = match.groups()
            if "@" in seat:
                facts.append((kind, seat, role, ""))
                continue
        if match := re.fullmatch(
                r"(Priced from the same model in another role|List price times block tokens per hour; unmeasured): "
                r"(\S+@\S+) \((.+)\)", text):
            kind, seat, roles = match.groups()
            facts.extend((kind[0].lower() + kind[1:], seat, role, "") for role in roles.split(", "))
        elif match := re.fullmatch(r"(.+): Unmapped roles? (.+): keeps its cast as written \(strict\)\.", text):
            program, roles = match.groups()
            facts.extend(("keeps its cast as written (strict)", "", role, program) for role in roles.split(", "))
        else:
            facts.append((text, "", "", ""))
    return facts


def test_0230_note_block_groups_each_kind_model_and_program_once(notes_0230):
    f = notes_0230
    text = module().render(f["allocation"], {}, f["programs"])
    notes = note_rows(text)
    expected = ("Priced from the same model in another role: claude-opus-5-5@max "
                "(Conductor, consolidator, findings auditor, planner, prompt author, prose worker)")
    assert notes.count(expected) == 1
    assert notes.count("List price times block tokens per hour; unmeasured: "
                       "glm-5.3-flash@high (helper, navigator)") == 1
    unmapped = [note for note in notes if ": Unmapped " in note]
    assert len(unmapped) == f["program_count"]
    assert ("daemon fixes: Unmapped roles spec_auditor, whole_unit_auditor, spine_planner, "
            "support_planner, verdict_reviewer, audit_challenge_reviewer: keeps its cast as written (strict)."
            in unmapped)
    assert "Unmapped role" not in "\n".join(line for line in text.splitlines() if line.startswith("  why:"))


def test_0230_grouping_preserves_every_distinct_kind_model_role_and_program(notes_0230):
    f = notes_0230
    old = note_facts([module()._local_times(note) for note in f["allocation"]["notes"]])
    before = copy.deepcopy(f)
    new = note_facts(note_rows(module().render(f["allocation"], {}, f["programs"])))
    assert set(new) == set(old)
    assert len(new) == len(set(old)), "every distinct fact must appear once, not once per program"
    assert f == before


def test_0230_shape_is_well_under_half_the_old_line_count(notes_0230):
    f = notes_0230
    assert len(f["allocation"]["programs"]) == f["program_count"] == 5
    assert len(f["shared_notes"]) == 44 and len(f["single_notes"]) == 63
    assert len(f["allocation"]["notes"]) == f["original_note_count"] == 283
    text = module().render(f["allocation"], {}, f["programs"])
    assert len(text.splitlines()) == 79  # recorded attention lines stay facts; the block is still under half
    assert len(text.splitlines()) < f["original_line_count"] / 2
    assert len(note_rows(text)) == 42
    assert text.splitlines()[-1] == module()._local_times(f["allocation"]["dry_run_paragraph"])


def test_note_sources_dedupe_exact_text_without_swallowing_unknown_kinds(look):
    pricing = "glm-5.3@max in implementer: list price times block tokens per hour; unmeasured"
    unknown = "A distinct note keeps all of its words and its label: prior."
    look["notes"] = [pricing, unknown, pricing, "Unmeasured stays different from measured."]
    compiled = compile_fixture(look)
    compiled["unresolved"] = [unknown]
    pools = {"notes": [pricing, unknown, "A distinct note keeps all of its words and its label: measured."]}
    # Use the real render's merge without changing the separately pinned pool renderer.
    original = module()._pool_lines
    try:
        module()._pool_lines = lambda report: []
        notes = note_rows(module().render(look, {}, compiled, pools={"as_of": look["look"], **pools}))
    finally:
        module()._pool_lines = original
    assert len(notes) == len(set(notes)) == 4
    assert notes.count(unknown) == 1
    assert "A distinct note keeps all of its words and its label: measured." in notes
    assert "Unmeasured stays different from measured." in notes


@pytest.mark.parametrize("surface", ["status", "publish", "why"])
def test_0230_status_publish_and_why_share_the_grouped_note_block(
        home, monkeypatch, notes_0230, capsys, surface):
    f = notes_0230
    record = {"allocation": f["allocation"], "look": f["allocation"].get("look"),
              "compiled_programs": f["programs"]}
    write_record(home, record)
    stub_pools(monkeypatch, f["allocation"]["look"])
    import allocator_status
    pools = allocator_status.build_status({}, {})
    pools["notes"] = [f["shared_notes"][0]] * 2
    published = []
    def publish(arguments):
        assert arguments == ["allocator_statements", "publish", "--file", str(home / "cockpit.txt")]
        published.append(Path(arguments[-1]).read_text())
        return {"exit_code": 0, "stdout": "Published the complete cockpit.\n"}
    monkeypatch.setattr(module(), "_invoke", publish if surface == "publish" else
                        lambda args: pytest.fail("a read-only surface called a command"))
    before = snapshot(home)
    args = ["why", "[ap:MDQ6N8]"] if surface == "why" else [
        "status", *(["--publish"] if surface == "publish" else [])]
    assert module().main(args) == 0
    text = capsys.readouterr().out
    expected = note_rows(module().render(f["allocation"], {}, f["programs"]))
    assert note_rows(text) == expected
    assert len(note_rows(text)) == 42
    assert "conductor: conductor" not in text
    assert "some cast identities are unreadable" in text and "--all" in text
    if surface == "publish":
        assert note_rows(published[0]) == expected
        assert (home / "cockpit.txt").read_text() == published[0]
    elif surface == "why":
        assert snapshot(home) == before


def test_no_look_status_also_deduplicates_notes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    from engine.alloc import Allocator
    from engine.store import Store
    with Store.open() as store:
        Allocator(store)
    stub_pools(monkeypatch, 1794816000)
    import allocator_status
    allocator_status.build_status({}, {})["notes"] *= 3
    assert module().main(["status"]) == 0
    assert note_rows(capsys.readouterr().out) == ["a stale meter still renders"]


@pytest.mark.parametrize("cast_seat,cast_agent,expected", [
    ("claude-opus-5-5@xhigh", "opus55-xhigh", "as written"),
    ("claude-opus-5-5@max", "opus55-max", "conductor: claude-opus-5-5@xhigh"),
    ("claude-opus-5-5@max", "conductor", "conductor: claude-opus-5-5@xhigh"),
    ("None@default", None, "no proven seat changes (cast comparison unavailable; some cast identities are unreadable; selected seats: why PROGRAM --all)")])
def test_conductor_alias_shows_actual_seat_only_when_cast_does_not_match(cast_seat, cast_agent, expected):
    row = {"seats": {"conductor": {"agent": "conductor", "seat": "claude-opus-5-5@xhigh"}}}
    compiled = {"cast": [{"role": "Conductor", "agent": cast_agent, "seat": cast_seat}],
                "ladders": {"conductor": {"roles": ["Conductor"]}}}
    assert module()._seats(row, compiled) == expected


@pytest.fixture
def display_0245():
    """Display cases use explicit synthetic observations; legacy cases remove them."""
    data = json.loads((FIXTURES / "display-0245.json").read_text())
    for program in data["programs"]["programs"]:
        program["current"]["observed_lines"] = program["current"]["lines"]
    return data


@pytest.mark.parametrize("level,expected", [(None, "standard"), ("light", "light"), ("thorough", "thorough")])
def test_null_audit_uses_compiled_level_then_standard_without_changing_inputs(display_0245, level, expected):
    import oc_allocator_price
    f = display_0245
    row = f["allocation"]["programs"][1]
    program = f["programs"]["programs"][1]
    program["audit_level_fixed"] = level
    before = copy.deepcopy(f)
    plan = module()._plan(row, program)
    assert plan["audit_level"] == expected
    # Exercise the actual evaluator's validation, not just a permissive mock.
    tag = oc_allocator_price.price(plan, {"program": program, "windows": [], "runs": 2, "seed": 1,
                                        "now": f["allocation"]["look"]})
    assert tag["schema"] == "allocator-price-tag/1"
    assert f == before


def test_partial_recorded_plan_prices_cast_per_ladder_not_first_permitted_seat(display_0245):
    f = display_0245
    before = copy.deepcopy(f)
    row = f["allocation"]["programs"][0]
    program = f["programs"]["programs"][0]
    plan = module()._plan(row, program)
    assert plan["seats"]["implementers"][0]["seat"] == "gpt-6.1-sol-fast@xhigh"
    assert plan["seats"]["findings"]["seat"] == "gpt-6.1-sol-fast@max"
    assert plan["seats"]["consolidators"]["seat"] == "claude-opus-5-5@xhigh"
    assert plan["seats"]["conductor"] == row["seats"]["conductor"]
    assert f == before


def test_what_if_prices_missing_recorded_ladders_from_cast(home, monkeypatch, look, capsys, display_0245):
    f = display_0245
    look["programs"][0]["seats"] = copy.deepcopy(f["allocation"]["programs"][0]["seats"])
    record = saved_record(home, look)
    program = record["problem"]["programs"][0]
    for name in ("cast", "ladders", "current"):
        program[name] = copy.deepcopy(f["programs"]["programs"][0][name])
    write_record(home, record)
    seen = {"original": record}
    gates(monkeypatch, look, seen)
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["what-if", "[ap:VIEW]", "lines=2"]) == 0
    expected = f["programs"]["programs"][0]["cast"][0]
    assert seen["plans"][0]["seats"].get("implementers") == [expected]
    assert seen["plans"][0]["seats"].get("findings", {}).get("seat") == "gpt-6.1-sol-fast@max"
    assert snapshot(home) == before


def test_plan_selected_and_observed_seats_override_cast_without_losing_role_choices(display_0245):
    row = display_0245["allocation"]["programs"][0]
    program = display_0245["programs"]["programs"][0]
    program["current"]["seats"]["implementers"] = [{"seat": "glm-5.3@max", "lines": 2}]
    row["seats"]["findings"] = {"seat": "gpt-6-astra@max"}
    row["role_seats"] = {"prompt author": {"seat": "claude-opus-5-5@max"}}
    program["current"]["role_seats"] = {"helper": {"seat": "deepseek-v4.1-flash@max"}}
    plan = module()._plan(row, program)
    assert plan["seats"]["implementers"] == program["current"]["seats"]["implementers"]
    assert plan["seats"]["findings"] == row["seats"]["findings"]
    assert set(plan["role_seats"]) == {"prompt author", "helper"}


@pytest.mark.parametrize("change", ["lines=2", "class=important"])
@pytest.mark.parametrize("level,source", [(None, "language default"), ("light", "compiled program")])
def test_what_if_null_audit_is_completed_and_labelled(home, monkeypatch, look, capsys, change, level, source):
    look["programs"][0]["audit_level"] = None
    record = saved_record(home, look)
    record["problem"]["programs"][0]["audit_level_fixed"] = level
    write_record(home, record)
    seen = {"original": record}
    gates(monkeypatch, look, seen)
    forbid_commands(monkeypatch)
    before = snapshot(home)
    assert module().main(["what-if", "[ap:VIEW]", change]) == 0
    assert all(plan["audit_level"] == (level or "standard") for plan in seen["plans"])
    assert source in capsys.readouterr().out
    assert snapshot(home) == before


def test_dry_run_displays_observed_lines_and_states_beside_proposals(display_0245):
    f = display_0245
    before = copy.deepcopy(f)
    text = module().render(f["allocation"], {"mode": "dry_run"}, f["programs"])
    assert "4 running, 1 waiting · dry run would leave 2 running, 3 waiting · 4 needs you" in text
    lines = text.splitlines()
    conversation = next(line for line in lines if line.startswith("conversation view · "))
    assert "3 lines · would pause" in conversation
    assert conversation.endswith(" · running")
    assert "0 lines · paused" not in conversation
    seat_allocator = next(line for line in lines if line.startswith("seat allocator · "))
    assert "3 lines · would run 2 lines" in seat_allocator
    assert seat_allocator.endswith(" · running")
    archive = next(line for line in lines if line.startswith("unified archiving · "))
    assert "3 lines · would wait" in archive and archive.endswith(" · running")
    assert "0 lines · would hold" not in text  # already held, not a new proposal
    assert f == before


def test_acting_rows_and_headline_keep_the_allocation_as_facts(display_0245):
    f = display_0245
    text = module().render(f["allocation"], {"mode": "acting", "acting_on": ["*"]}, f["programs"])
    assert " · 2 running, 3 waiting · 4 needs you" in text.splitlines()[0]
    row = next(line for line in text.splitlines() if line.startswith("conversation view · "))
    assert "0 lines · " in row and row.endswith(" · paused")
    assert "would" not in row


def test_missing_observations_do_not_turn_proposals_into_facts(display_0245):
    f = display_0245
    text = module().render(f["allocation"], {"mode": "dry_run"}, {})
    assert "5 observed states not recorded" in text.splitlines()[0]
    row = next(line for line in text.splitlines() if line.startswith("conversation view · "))
    assert "? lines · would pause" in row
    assert row.endswith(" · observed state not recorded")


def test_record_view_uses_the_looks_problem_observations_not_current_state(display_0245):
    f = display_0245
    record = {"allocation": f["allocation"], "problem": f["programs"]}
    before = copy.deepcopy(record)
    view = module()._record_view(record, f["allocation"])
    assert view["programs"][2]["observed"] == {
        "lines": 3, "observed_lines": 3, "seats": {}, "state": "running"}
    text = module().render(view, {"mode": "dry_run", "programs": {"[ap:6MU3WV]": {"lines": 0}}}, {})
    assert "3 lines · would pause" in text
    assert record == before


def test_fix21_legacy_caps_are_not_observations(display_0245):
    f = display_0245
    for program in f["programs"]["programs"]:
        program["current"].pop("observed_lines", None)
    record = {"allocation": f["allocation"], "problem": f["programs"]}
    before = copy.deepcopy(record)
    view = module()._record_view(record, f["allocation"])
    observed = view["programs"][0]["observed"]
    assert observed.get("lines") is None and observed["line_cap"] == 3
    state = {"mode": "dry_run", "programs": {
        p["key"]: {"state": "running", "lines": 9, "observed_lines": 9}
        for p in f["programs"]["programs"]}}
    text = module().render(view, state, f["programs"])
    row = next(line for line in text.splitlines() if line.startswith("seat allocator · "))
    assert "cap 3 lines; observed count not recorded" in row
    held = next(line for line in text.splitlines() if line.startswith("OpenCode stall · "))
    assert "would hold" not in held
    assert "instead of 3 lines" not in text.splitlines()[-1]
    assert "instead of 9 lines" not in text.splitlines()[-1]
    assert record == before


@pytest.mark.parametrize("mode", ["dry_run", "frozen", "acting"])
def test_fix21_unqueued_rows_are_their_own_observations(display_0245, mode):
    from oc_allocator_loop import row_template
    f = display_0245
    examples = json.loads((FIXTURES / "row49-observations.json").read_text())["not_on_queue"]
    for example in examples:
        row = row_template({"key": example["key"], "words": example["key"],
                            "class": "ordinary", "care": "strict", "current": {"lines": 0},
                            "rule": {"lines": 0}})
        row.update(state="not_on_queue", lines=example["lines"],
                   why="Not on Dan's queue; counted in the meters and left alone.")
        f["allocation"]["programs"].append(row)
    record = {"problem": f["programs"], "allocation": f["allocation"]}
    state = {"mode": "acting" if mode == "acting" else "dry_run",
             "acting_on": ["*"], "frozen": mode == "frozen"}
    before = copy.deepcopy(record)
    text = module().render(module()._record_view(record, f["allocation"]), state, f["programs"])
    headline = text.splitlines()[0]
    assert "3 not on the queue" in headline
    assert "observed states not recorded" not in headline
    if mode != "acting":
        assert "4 running, 1 waiting, 3 not on the queue" in headline
    for example in examples:
        row = next(line for line in text.splitlines() if line.startswith(example["key"] + " · "))
        assert f" · {module()._lines(example['lines'])} · " in row
        assert row.endswith(" · not on queue")
        assert "would" not in row and "observed state not recorded" not in row
        assert "cast not read" in row and "pace not recorded" in row
        assert "as written" not in row and "on pace" not in row
        assert example["key"] not in text.splitlines()[-1]
    assert record == before


@pytest.mark.parametrize("source", ["new", "legacy"])
def test_fix21_pace_names_its_window_not_the_turn_wait(display_0245, source):
    from oc_allocator_loop import row_template
    f = display_0245
    example = json.loads((FIXTURES / "row49-observations.json").read_text())["archive_balance"]
    program = f["programs"]["programs"][3]
    program.update(words="unified archiving", **{"class": "ordinary", "care": "flexible"},
                   credit_hours=example["credit_hours"], rule={"lines": 0})
    row = row_template(program)
    if source == "legacy":
        row.pop("pace_window", None)
    row.update(state="paused", lines=0, wait=copy.deepcopy(example["wait"]),
               why="Grok is ahead of its measured line.")
    f["allocation"]["programs"][3] = row
    f["allocation"]["waiting"] = [{"key": program["key"], **example["wait"]}]
    record = {"problem": f["programs"], "allocation": f["allocation"]}
    before = copy.deepcopy(record)
    view = module()._record_view(record, f["allocation"])
    assert view["programs"][3].get("pace_window") == example["pace_window"]
    text = module().render(view, {"mode": "dry_run"}, f["programs"])
    line = next(line for line in text.splitlines() if line.startswith("unified archiving · "))
    assert "332.11 h over its share on claude:third (weekly)" in line
    assert "waits until" in text and "grok:main to return to its line" in text
    assert view["programs"][3]["wait"] == example["wait"]
    assert record == before


def test_direct_loop_render_uses_observed_state_when_compiled_programs_have_no_current(display_0245):
    f = display_0245
    state = {"mode": "dry_run", "programs": {}}
    for program in f["programs"]["programs"]:
        state["programs"][program["key"]] = {
            **program.pop("current"), "state": program["state"]}
    state["programs"]["[ap:6MU3WV]"].update(lines=0, observed_lines=3)
    text = module().render(f["allocation"], state, f["programs"])
    assert "4 running, 1 waiting · dry run would leave 2 running, 3 waiting" in text
    assert "3 lines · would pause" in text
    assert "I would pause conversation view." in text


@pytest.mark.parametrize("source", ["current", "row"])
def test_fix20_paragraph_and_row_use_observed_two_not_saved_zero(display_0245, source):
    f = display_0245
    row = f["allocation"]["programs"][1]
    program = f["programs"]["programs"][1]
    saved = {"state": "running", "lines": 0, "observed_lines": 2}
    program["current"] = copy.deepcopy(saved)
    row.update(state="running", lines=1)
    if source == "row":
        row["observed"] = copy.deepcopy(saved)
    before = copy.deepcopy(f)
    paragraph = module()._dry_paragraph(f["allocation"], {program["key"]: program})
    assert "I would run daemon fixes at 1 line instead of 2 lines." in paragraph
    assert "instead of 0 lines" not in paragraph
    text = module().render(f["allocation"], {"mode": "dry_run"}, f["programs"])
    line = next(line for line in text.splitlines() if line.startswith("daemon fixes · "))
    assert "2 lines · would run 1 line" in line
    assert "I would run daemon fixes at 1 line instead of 2 lines." in text
    assert f == before


def test_fix20_solver_seat_summary_shows_only_proven_differences(display_0245):
    f = display_0245
    f["allocation"]["decider"] = "solver"
    row = f["allocation"]["programs"][0]
    program = f["programs"]["programs"][0]
    program["cast"] = [
        {"role": "Conductor", "seat": "claude-opus-5-5@xhigh"},
        {"role": "prompt_author", "seat": "claude-opus-5-5@max"},
        {"role": "findings_auditor", "seat": "gpt-6.1-sol-fast@max"},
        {"role": "implementer", "seat": "gpt-6.1-sol-fast@xhigh"}]
    program["ladders"] = {
        name: {"roles": roles} for name, roles in (
            ("conductor", ["Conductor"]), ("prompt_authors", ["prompt author"]),
            ("findings", ["findings auditor"]), ("implementers", ["implementer"]),
            ("planners", ["planner"]), ("helpers", ["helper"]))}
    row["seats"] = {
        "conductor": {"agent": "opus55-xhigh", "seat": "claude-opus-5-5@xhigh"},
        "prompt_authors": {"agent": "opus55-max", "seat": "claude-opus-5-5@max"},
        "findings": {"agent": "sol61-fast-max", "seat": "gpt-6.1-sol-fast@max"},
        "implementers": [{"agent": "sol61-max", "seat": "gpt-6.1-sol@max", "lines": 2}],
        "planners": {"agent": "opus55-max", "seat": "claude-opus-5-5@max"},
        "helpers": {"agent": "ds41go-flash", "seat": "deepseek-v4.1-flash@max"}}
    before = copy.deepcopy(f)
    text = module().render(f["allocation"], {"mode": "dry_run"}, f["programs"])
    line = next(line for line in text.splitlines() if line.startswith("seat allocator · "))
    assert "implementers: sol61-max ×2" in line
    for name in ("conductor:", "prompt authors:", "findings:", "planners:", "helpers:"):
        assert name not in line
    assert line.count("cast comparison unavailable") == 1
    assert "--all" in line
    assert f == before


def test_fix20_why_all_keeps_unknown_selected_seats_reachable(home, look, monkeypatch, capsys):
    record = saved_record(home, look)
    row = record["allocation"]["programs"][0]
    row["seats"] = {"helpers": {"agent": "ds41go-flash", "seat": "deepseek-v4.1-flash@max"}}
    write_record(home, record)
    forbid_commands(monkeypatch)
    assert module().main(["why", "[ap:VIEW]"]) == 0
    text = capsys.readouterr().out
    assert "helpers: ds41go-flash" not in text
    assert text.count("cast comparison unavailable") == 1
    assert module().main(["why", "[ap:VIEW]", "--all"]) == 0
    assert "helpers: ds41go-flash" in capsys.readouterr().out


@pytest.fixture
def local_clock(monkeypatch):
    with monkeypatch.context() as clock:
        clock.setenv("TZ", "America/New_York")
        time.tzset()
        try:
            yield
        finally:
            clock.undo()
            time.tzset()


def test_one_line_in_program_rows_decisions_and_settings(display_0245, home, monkeypatch, look, capsys):
    f = display_0245
    text = module().render(f["allocation"], {"mode": "acting"}, f["programs"])
    daemon = next(line for line in text.splitlines() if line.startswith("daemon fixes · "))
    assert " · 1 line · " in daemon and "1 lines" not in text
    look["programs"][0]["lines"] = 1
    record = saved_record(home, look)
    assert module().main(["why", "[ap:VIEW]"]) == 0
    assert " · 1 line\n" in capsys.readouterr().out
    seen = {"original": record}
    gates(monkeypatch, look, seen)
    assert module().main(["what-if", "[ap:VIEW]", "lines=1"]) == 0
    assert "Decision: 1 line · " in capsys.readouterr().out


def test_waiting_sentences_have_no_internal_window_ids_or_for_clauses(display_0245, local_clock):
    f = display_0245
    text = module().render(f["allocation"], {"mode": "dry_run"}, f["programs"])
    waiting = text[text.index("WAITING"):text.index("DUE NEXT")]
    assert ("unified archiving waits until Sun 22 Nov 02:00 EST "
            "for claude:third's weekly room (patience).") in waiting
    assert "because zai:main ran 9.22 h ahead of its line" in waiting
    assert "for zai:main ran" not in waiting
    assert "/weekly" not in waiting
    assert text.count("  why:") == 5
    assert f["allocation"]["programs"][2]["why"] in text  # loop why text is untouched


def test_cockpit_formats_its_timestamps_locally_and_keeps_boundaries(display_0245, local_clock):
    f = display_0245
    f["allocation"]["due_next"] = [
        {"key": "[ap:MDQ6N8]", "at": "2026-11-22T07:00:00Z", "change": "lines 3 → 2"},
        {"key": "[ap:GRC9YD]", "at": "next launch", "change": "seats"}]
    before = copy.deepcopy(f)
    text = module().render(f["allocation"], {"mode": "dry_run"}, f["programs"])
    notes = "\n".join(note_rows(text))
    assert "2026-11-22 07:00:00 UTC" not in notes
    assert "resets at Sun 22 Nov 02:00 EST" in notes
    assert "personal resets at Sun 22 Nov 16:00 EST" in notes
    assert "resets at Sun 22 Nov 01:32 EST" in notes
    assert " · Sun 22 Nov 02:00 EST · not sent" in text
    assert " · next launch · not sent" in text
    assert "UTC" not in text
    assert f == before


def test_dry_paragraph_is_a_short_summary_not_a_second_why_block(display_0245):
    f = display_0245
    text = module().render(f["allocation"], {"mode": "dry_run"}, f["programs"])
    paragraph = text.splitlines()[-1]
    assert paragraph.startswith("This is a dry run: nothing was sent or launched.")
    assert "I would run seat allocator at 2 lines instead of 3 lines." in paragraph
    assert "I would run daemon fixes at 1 line instead of 2 lines." in paragraph
    assert "I would pause conversation view." in paragraph
    assert "I would wait to resume unified archiving until " in paragraph
    for row in f["allocation"]["programs"]:
        assert row["why"] in text
        assert row["why"] not in paragraph
    assert len(note_rows(text)) == len(f["allocation"]["notes"])


def test_audit_comparison_pointer_is_real_once_and_beside_corrections(
        display_0245, home, look, capsys):
    f = display_0245
    text = module().render(f["allocation"], {"mode": "dry_run"}, f["programs"])
    assert text.count("oc.sh allocator price") == 1
    assert text.index("Compare audits:") < text.index("WAITING")
    assert "--vary audit_level=light,standard,thorough" in text
    record = saved_record(home, look)
    record["allocation"]["notes"] = []
    write_record(home, record)
    assert module().main(["why", "[ap:VIEW]"]) == 0
    why = capsys.readouterr().out
    assert why.count('oc.sh allocator price --program "[ap:VIEW]"') == 1
    assert why.index("To change it:") < why.index("Compare audits:")


@pytest.mark.parametrize("verb,description", [
    ("status", "the latest decision, every pool and what changes next"),
    ("why", "the setting, rule, reading and break-even of a recorded choice"),
    ("what-if", "re-solve the recorded problem; change nothing anywhere"),
    ("pin", "keep one program ladder or role on its cast"),
    ("never", "remove a seat from a ladder, group or role on the ladders page"),
    ("hold", "fix one program's lines, or lift the hold with off"),
    ("set", "change just one program's class or care")])
def test_each_cockpit_verb_help_has_a_description_without_running_handlers(monkeypatch, capsys, verb, description):
    forbid_commands(monkeypatch)
    with pytest.raises(SystemExit) as result:
        module().main([verb, "--help"])
    assert result.value.code == 0
    assert description in " ".join(capsys.readouterr().out.split())


# Reuse line A's real fixtures rather than manufacturing a second windows builder.
from test_allocator_status import db_path  # noqa: E402,F401
from test_allocator_windows import usage, ledger  # noqa: E402,F401
