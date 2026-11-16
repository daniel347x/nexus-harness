"""Recorded cockpit fixtures: no live statements writes or program actions."""
import copy
import importlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
FIXTURES = Path(__file__).parent / "fixtures" / "allocator" / "cockpit"


def module():
    return importlib.import_module("oc_allocator_cockpit")


@pytest.fixture
def look():
    return json.loads((FIXTURES / "look.json").read_text())


@pytest.fixture
def home(tmp_path, monkeypatch, look):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    (tmp_path / "looks").mkdir()
    (tmp_path / "looks" / "fixture.json").write_text(json.dumps(look))
    (tmp_path / "state.json").write_text(json.dumps(
        {"schema": "allocator-state/1", "mode": "dry_run", "last_allocation": "looks/fixture.json"}))
    return tmp_path


def compile_fixture(look):
    return {"schema": "allocator-programs/1", "programs": [
        {"key": row["key"], "cast": [{"role": "implementer", "agent": "sol61-xhigh"}],
         "ladders": {"implementers": {"roles": ["implementer"]}}} for row in look["programs"]]}


def test_all_cockpit_parts_and_language(look):
    text = module().render(look, {"mode": "dry_run"}, compile_fixture(look))
    for part in ("ALLOCATOR", "Next change expected", "POOLS", "PROGRAMS", "WAITING",
                 "DUE NEXT", "NEEDS YOU", "LAST CHANGES", "MODE · dry run"):
        assert part in text
    assert "Astra and Fable are two passes" in text
    assert "prompt author:" in text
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


@pytest.mark.parametrize(("state", "phrase"), [
    ({"frozen": True}, "frozen"), ({"mode": "acting", "acting_on": ["*"]}, "acting on all"),
    ({"mode": "dry_run"}, "dry run")])
def test_modes(look, state, phrase):
    assert f"MODE · {phrase}" in module().render(look, state, {})


def test_pool_slice_is_exactly_line_a(look, usage, ledger, db_path):
    import allocator_status
    from test_allocator_status import running
    report = allocator_status.build_status(usage, running(), now=look["look"],
                                            ledger_settings=ledger, ledger_path=db_path)
    raw = allocator_status.render_status(report)
    expected = raw[raw.index("POOLS"):raw.index("PROGRAM BURN")]
    rendered = module().render(look, {}, {}, pools=report)
    assert expected == rendered[rendered.index("POOLS"):rendered.index("PROGRAMS")]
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
    before = (home / "state.json").read_bytes()
    assert module().main(["status"]) == 0
    text = capsys.readouterr().out
    assert "last look 60 min ago" in text and "Conversation view" in text
    assert "a stale meter still renders" in text
    assert (home / "cockpit.txt").read_text() == text
    assert (home / "state.json").read_bytes() == before
    assert {p.name for p in home.iterdir()} == {"looks", "state.json", "cockpit.txt"}


def test_no_look_is_success_and_out_keeps_its_meaning(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "state"))
    stub_pools(monkeypatch, 1794816000)
    out = tmp_path / "out"
    assert module().main(["status", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "POOLS" in text and "no look has run yet: oc.sh allocator run" in text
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


def test_publish_missing_gate_writes_local_then_reports(home, monkeypatch, look, capsys):
    stub_pools(monkeypatch, look["look"])
    calls = []
    def missing(arguments):
        calls.append(arguments)
        return {"exit_code": 2, "stderr": "invalid choice: 'publish'", "stdout": ""}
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


# Reuse line A's real fixtures rather than manufacturing a second windows builder.
from test_allocator_status import db_path  # noqa: E402,F401
from test_allocator_windows import usage, ledger  # noqa: E402,F401
