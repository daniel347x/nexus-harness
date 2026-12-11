"""All corrections use a fake Workflowy. Nothing here can write a live note."""
import asyncio
import copy
import json
from pathlib import Path

import pytest

import oc_allocator_statements as statements
from oc_common import extract_yaml_block, quick_policy


class FakeWorkflowy:
    def __init__(self, notes, children=None):
        self.notes = dict(notes)
        _CURRENT["notes"] = self.notes
        self.child_rows = children or {}
        self.calls = []
        self.fail_on = None

    async def read_note(self, handle):
        if handle == self.fail_on:
            raise RuntimeError("Workflowy is unreachable")
        return f"Title {handle}", self.notes[handle]

    async def children(self, handle):
        return self.child_rows.get(handle, [])

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        assert family == "node"
        handle = params["node_handle"]
        if verb == "append_note":
            self.notes[handle] += params["separator"] + params["text"]
        elif "note" in params:
            self.notes[handle] = params["note"]
        else:
            assert verb == "edit"
            assert self.notes[handle].count(params["note_search"]) == 1
            self.notes[handle] = self.notes[handle].replace(params["note_search"], params["note_replace"], 1)
        return json.dumps({"success": True, "edits_applied": 1})


_CURRENT = {}


@pytest.fixture(autouse=True)
def _room_policy(monkeypatch):
    """W1-F3: _program reads Room.policy; serve it from this fake Workflowy's notes."""
    import oc_common
    from engine.room import Room

    def policy(self, handle, **kw):
        note = _CURRENT.get("notes", {}).get(handle, "")
        block = oc_common.extract_yaml_block(note, "policy") or {}
        pol = block.get("policy") if isinstance(block.get("policy"), dict) else {}
        iface = oc_common.extract_yaml_block(note, "program_interface") or {}
        seed = ((iface.get("program_interface") or {}).get("seed") or {}) if isinstance(iface, dict) else {}
        pointer = seed.get("stage_configuration") if isinstance(seed, dict) else None
        stage_handle = pointer.get("handle") if isinstance(pointer, dict) else pointer
        notes = _CURRENT.get("notes", {})
        if not stage_handle and pol.get("profile") != "quick":
            stage_handle = "stage" if "stage" in notes else None   # the fixture's one declared StageConfiguration
        stage_note = notes.get(stage_handle, "") if stage_handle else ""
        stage_block = oc_common.extract_yaml_block(stage_note, "stage_configuration") or {}
        stage = stage_block.get("stage_configuration") if isinstance(stage_block.get("stage_configuration"), dict) else {}
        merged = {**stage, **pol}
        kind = "quick" if merged.get("profile") == "quick" else "full"
        return {"ok": True, "data": {"kind": kind, "policy": merged, "stage_config_handle": stage_handle}}

    class FakeRoom:
        class _Store:
            def close(self):
                pass
        store = _Store()

        def policy(self, handle, **kw):
            return policy(self, handle, **kw)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: FakeRoom()))


def run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture(autouse=True)
def _tenure_history(monkeypatch):
    """W4-A: program tenures come from seats_tenures via Room; these cases supply the history they need here."""
    supplied: dict[str, list[dict]] = {}
    monkeypatch.setattr(statements, "_room_tenures", lambda program: list(supplied.get(program, [])))
    return supplied


def fixture_read():
    wf = FakeWorkflowy({
        "ladders": "Keep this opening.\n```yaml\nseat_ladders: {work: {preferred: [sol]}}\nroles: {implementer: work}\n```\nTail.",
        "queue": '```yaml\nallocator_queue:\n  - {program: "[ap:P]", words: full program}\n'
                 '  - {program: "[ap:Q]", words: quick program}\n```\n',
        "[ap:P]": "```yaml\npolicy: {class: important, care: flexible}\n```\n",
        "[ap:Q]": "```yaml\npolicy: {profile: quick, worker: sol, row: Q1, maps: [map], "
                    "conductor_model: anthropic/claude-test#max}\nquick_state: {state: running}\n```\n",
        "stage": "```yaml\nstage_configuration:\n  cast:\n    - {role: implementer, agent: sol}\n```\n",
    }, {"[ap:P]": [{"uuid": "stage", "name": "⚙️ StageConfiguration · rev 2"}]})
    _CURRENT["notes"] = wf.notes
    return wf


def test_read_and_settings_keep_last_good_atomically(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "state"))
    configured = statements.settings("ladders", "queue", "cockpit")
    assert json.loads((tmp_path / "state/settings.json").read_text()) == configured
    wf = fixture_read()
    out = tmp_path / "out.json"
    result = run(statements.read(wf, configured, now=1234, out=out))
    assert result["schema"] == "allocator-statements/1"
    assert result["programs"]["[ap:P]"]["cast"] == [{"role": "implementer", "agent": "sol"}]
    assert result["programs"]["[ap:Q]"]["cast"][0] == {"role": "quick worker", "agent": "sol"}
    assert result["programs"]["[ap:Q]"]["conductor_model"] == "anthropic/claude-test#max"
    saved = (tmp_path / "state/statements.json").read_bytes()
    assert saved == out.read_bytes()
    wf.fail_on = "[ap:Q]"
    with pytest.raises(RuntimeError, match="unreachable"):
        run(statements.read(wf, configured, now=4567, out=out))
    assert (tmp_path / "state/statements.json").read_bytes() == saved == out.read_bytes()
    assert not list((tmp_path / "state").glob(".*.json.*"))
    assert not wf.calls


def test_declared_stage_configuration_is_read_without_title_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    wf = fixture_read()
    wf.notes["[ap:P]"] += "```yaml\nprogram_interface:\n  seed:\n    stage_configuration: {handle: stage}\n```\n"
    async def no_discovery(handle):
        pytest.fail("A declared StageConfiguration handle must be read directly.")
    wf.children = no_discovery
    result = run(statements.read(wf, {"ladders": "ladders", "queue": "queue"}, now=1234))
    assert result["programs"]["[ap:P]"]["cast"] == [{"role": "implementer", "agent": "sol"}]


def test_unknown_yaml_date_does_not_refuse_a_good_read(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    wf = fixture_read()
    wf.notes["ladders"] = wf.notes["ladders"].replace("roles:", "reviewed: 2026-11-16\nroles:")
    result = run(statements.read(wf, {"ladders": "ladders", "queue": "queue"}, now=1234))
    assert result["ladders"]["block"]["reviewed"] == "2026-11-16"


CONDUCTOR_CASES = json.loads(
    (Path(__file__).parent / "fixtures/allocator/compile/conductor-envelope.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", CONDUCTOR_CASES, ids=lambda case: case["name"])
def test_running_conductor_envelope_reaches_compiler_and_cockpit(case, agents):
    import oc_allocator_compile as compile
    import oc_allocator_cockpit as cockpit

    # A wrapper with a different model and level must not supply a missing cast.
    (agents / "conductor.md").write_text("---\nmodel: anthropic/claude-test#high\n---\n")
    root = "[ap:P]"
    running = {"sessions": [{"program": root, "role": "conductor", "agent": "conductor", **case["session"]}]}
    original = copy.deepcopy(running)
    wf = FakeWorkflowy({root: ""})
    data = run(statements._program(wf, root, running))
    assert data["conductor_model"] == case["expected_model"]
    assert data["cast"] == [{"role": "Conductor", "model": case["expected_model"]}]
    assert data["running_sessions"] == original["sessions"]
    assert running == original and not wf.calls

    compiled = compile.compile_programs({
        "ladders": {"block": {
            "seat_ladders": {"conductor": {"preferred": ["conductor"]}},
            "roles": {"Conductor": "conductor"},
        }},
        "queue": {"entries": [{"program": root}]}, "programs": {root: data},
    }, {}, str(agents))["programs"][0]
    cast = compiled["cast"]
    assert len(cast) == 1 and cast[0].get("seat") == case["expected_seat"]
    selected = {"seats": {"conductor": {"agent": "conductor", "seat": "claude-opus-5-5@xhigh"}}}
    display = cockpit._seats(selected, compiled)
    if case["expected_seat"] is None:
        assert "seat" not in cast[0] and not cast[0].get("routes")
        assert display.startswith("no proven seat changes (cast comparison unavailable;")
        assert "some cast identities are unreadable" in display and "--all" in display
    elif case["expected_seat"] == "claude-opus-5-5@xhigh":
        assert cast[0]["routes"] == [{"agent": None, "pool": "claude"}]
        assert display == "as written"
    else:
        assert display == "conductor: claude-opus-5-5@xhigh"


@pytest.mark.parametrize("source", ["policy", "seats tenures"])
def test_declared_conductor_model_still_precedes_running_fallback(source, _tenure_history):
    note = "```yaml\npolicy: {conductor_model: anthropic/declared-model#max}\n```\n"
    if source == "seats tenures":
        _tenure_history["p"] = [{"session": "ses_p", "model": "anthropic/interface-model", "variant": "high"}]
    running = {"sessions": [{"program": "p", "role": "conductor", "model": {
        "providerID": "anthropic", "id": "claude-opus-5-5", "variant": "xhigh",
    }}]}
    result = run(statements._program(FakeWorkflowy({"p": note}), "p", running))
    expected = "anthropic/interface-model#high" if source == "seats tenures" else "anthropic/declared-model#max"
    assert result["conductor_model"] == expected
    assert result["cast"] == [{"role": "Conductor", "model": expected}]


def test_running_conductor_fallback_keeps_last_matching_session():
    def session(program, role, model_id, variant):
        return {"program": program, "role": role, "model": {
            "providerID": "anthropic", "id": model_id, "variant": variant,
        }}

    running = {"sessions": [
        session("p", "conductor", "older-model", "high"),
        session("p", "Conductor", "claude-opus-5-5", "xhigh"),
        session("other", "conductor", "other-program", "max"),
        session("p", "implementer", "worker-model", "max"),
    ]}
    result = run(statements._program(FakeWorkflowy({"p": ""}), "p", running))
    assert result["conductor_model"] == "anthropic/claude-opus-5-5#xhigh"
    assert result["running_sessions"] == [row for row in running["sessions"] if row["program"] == "p"]


@pytest.mark.parametrize("running", [None, {"sessions": [{"program": "other", "role": "conductor"}]}])
def test_no_observed_conductor_does_not_invent_a_cast_row(running):
    result = run(statements._program(FakeWorkflowy({"p": ""}), "p", running))
    assert result["conductor_model"] is None and result["cast"] == []


@pytest.mark.parametrize("bad_key", ["seat_ladders", "allocator_queue"])
def test_bad_statement_preserves_last_good(tmp_path, monkeypatch, bad_key):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    path = tmp_path / "statements.json"
    path.write_bytes(b"last good bytes\n")
    wf = fixture_read()
    wf.notes["ladders" if bad_key == "seat_ladders" else "queue"] = "not YAML"
    with pytest.raises(ValueError, match="no readable"):
        run(statements.read(wf, {"ladders": "ladders", "queue": "queue"}))
    assert path.read_bytes() == b"last good bytes\n"


POLICY = (
    "Dan's words before.\n\n```yaml\n"
    "policy:\n"
    "  profile: quick # keep this\n"
    "  worker: sol\n"
    "  class: ordinary # class comment stays\n"
    "  care: flexible\n"
    "  exceptions:\n"
    "    builders:\n"
    "      only: [sol, glm] # binding list\n"
    "      care: open # keep the comment\n"
    "    audits: {care: careful, only: [opus]} # sibling\n"
    "  hold_lines: 2 # line comment\n"
    "  maps: [one, two]\n"
    "  row: Q1\n"
    "quick_state: {state: running}\n"
    "```\n\nDan's words after.\n"
)


def test_pin_hold_set_change_exactly_their_keys():
    wf = FakeWorkflowy({"p": POLICY})
    assert run(statements.pin(wf, "p", "builders"))
    expected = POLICY.replace("care: open # keep the comment", "care: strict # keep the comment")
    assert wf.notes["p"] == expected
    assert run(statements.hold(wf, "p", "3"))
    expected = expected.replace("hold_lines: 2", "hold_lines: 3")
    assert wf.notes["p"] == expected
    assert run(statements.set(wf, "p", "class", "important"))
    expected = expected.replace("class: ordinary", "class: important")
    assert wf.notes["p"] == expected
    assert run(statements.set(wf, "p", "care", "8"))
    expected = expected.replace("care: flexible", "care: 8")
    assert wf.notes["p"] == expected
    assert run(statements.pin(wf, "p", "builders", off=True))
    expected = expected.replace("      care: strict # keep the comment\n", "")
    assert wf.notes["p"] == expected
    assert run(statements.hold(wf, "p", "off"))
    expected = expected.replace("  hold_lines: 3 # line comment\n", "")
    assert wf.notes["p"] == expected
    assert all(verb == "edit" for _, verb, _ in wf.calls)
    assert all(params["note_search"].startswith("```yaml\n") for _, _, params in wf.calls)


@pytest.mark.parametrize("flow", [False, True])
def test_missing_keys_preserve_sibling_bytes_and_order(flow):
    block = ("policy: {worker: sol, maps: [a, b], row: Q1}\nquick_state: {state: running}\n"
             if flow else "policy:\n  worker: sol\n  maps: [a, b]\n  row: Q1\nquick_state: {state: running}\n")
    note = "Before.\n```yaml\n" + block + "```\nAfter.\n"
    wf = FakeWorkflowy({"p": note})
    run(statements.pin(wf, "p", "builders"))
    run(statements.hold(wf, "p", 2))
    run(statements.set(wf, "p", "class", "important"))
    new = extract_yaml_block(wf.notes["p"], "policy")
    assert new["policy"] == {
        "worker": "sol", "maps": ["a", "b"], "row": "Q1", "hold_lines": 2,
        "exceptions": {"builders": {"care": "strict"}}, "class": "important",
    }
    assert "worker: sol" in wf.notes["p"] and "maps: [a, b]" in wf.notes["p"] and "row: Q1" in wf.notes["p"]
    assert wf.notes["p"].endswith("quick_state: {state: running}\n```\nAfter.\n")


def test_duplicate_selected_block_writes_nothing():
    note = "```yaml\npolicy: {care: flexible}\n```\n" * 2
    wf = FakeWorkflowy({"p": note})
    with pytest.raises(ValueError, match="exactly once"):
        run(statements.set(wf, "p", "care", "open"))
    assert not wf.calls and wf.notes["p"] == note


def test_absent_policy_appends_only_the_minimal_block():
    note = "A full program.\n```yaml\nprogram_interface: {schema_version: 1}\n```\n"
    wf = FakeWorkflowy({"p": note})
    assert run(statements.hold(wf, "p", 2))
    assert wf.notes["p"].startswith(note)
    assert quick_policy(wf.notes["p"]) == quick_policy(note)
    assert wf.notes["p"] == note + "\n```yaml\npolicy:\n  hold_lines: 2\n```"
    assert extract_yaml_block(wf.notes["p"], "policy") == {"policy": {"hold_lines": 2}}
    assert wf.calls[0][1] == "append_note"


CORRECTION_FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures/allocator/compile/key-corrections.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", CORRECTION_FIXTURE["cases"], ids=lambda case: case["name"])
def test_correction_compile_seam_preserves_unnamed_labels(case, agents, monkeypatch, capsys):
    import oc_allocator_compile as compile

    for name, ref in CORRECTION_FIXTURE["agents"].items():
        (agents / f"{name}.md").write_text(f"---\nmodel: {ref}\n---\n", encoding="utf-8")
    wf = FakeWorkflowy({"p": case["note"]})

    class Context:
        async def __aenter__(self):
            return wf

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr(statements, "Workflowy", Context)
    for step in case["steps"]:
        assert statements.main(step["args"]) == 0
        assert capsys.readouterr().out == " ".join(step["args"]) + ": changed.\n"
        data = run(statements._program(wf, "p"))
        assert data["policy"] == step["policy"]
        p = compile.compile_programs({
            "ladders": {"block": CORRECTION_FIXTURE["ladders"]},
            "queue": {"entries": [{"program": "p", "words": case["words"], **case["queue"]}]},
            "programs": {"p": data},
        }, {}, str(agents))["programs"][0]
        assert (p["class"], p["care"]) == (step["class"], step["care"])
        assert p["hold_lines"] == step["policy"].get("hold_lines")
        assert p["ladders"]["findings"]["strict"] == bool(
            ((step["policy"].get("exceptions") or {}).get("findings") or {}).get("care") == "strict")
    if "policy:" not in case["note"]:
        assert wf.notes["p"].startswith(case["note"])
        assert wf.calls[0][1] == "append_note"
    else:
        assert "class: critical # Dan's root choice" in wf.notes["p"]
        assert wf.notes["p"].endswith("```\nAfter.\n")


def test_astra_and_fable_only_list_admits_named_deciding_seat(agents):
    import oc_allocator_compile as compile

    for name, ref in CORRECTION_FIXTURE["agents"].items():
        (agents / f"{name}.md").write_text(f"---\nmodel: {ref}\n---\n", encoding="utf-8")
    wf = FakeWorkflowy({"p": "```yaml\npolicy:\n  care: flexible\n  exceptions:\n"
                             "    findings: {only: [astra-max]}\n"
                             "    deciding: {only: [fable52-max]}\n```\n"})
    data = run(statements._program(wf, "p"))
    p = compile.compile_programs({
        "ladders": {"block": CORRECTION_FIXTURE["ladders"]},
        "queue": {"entries": [{"program": "p", "words": "Astra and Fable fixture"}]},
        "programs": {"p": data},
    }, {}, str(agents))["programs"][0]
    assert p["ladders"]["findings"]["seats"][0]["agent"] == "astra-max"
    assert p["ladders"]["deciding"]["seats"][0]["agent"] == "fable52-max"
    assert p["ladders"]["deciding"]["seats"][0]["tier"] == "last_resort"
    assert p["ladders"]["deciding"]["named_only"]
    assert p["notes"] == []
    assert not wf.calls


def test_pin_off_receipt_distinguishes_changed_and_already_removed(monkeypatch, capsys):
    wf = FakeWorkflowy({"p": "```yaml\npolicy: {exceptions: {findings: {care: strict}}}\n```\n"})

    class Context:
        async def __aenter__(self):
            return wf

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr(statements, "Workflowy", Context)
    assert statements.main(["pin", "p", "findings", "off"]) == 0
    assert capsys.readouterr().out == "pin p findings off: changed.\n"
    assert statements.main(["pin", "p", "findings", "off"]) == 0
    assert capsys.readouterr().out == "pin p findings off: already as requested.\n"
    assert len(wf.calls) == 1


@pytest.fixture
def agents(tmp_path, monkeypatch):
    directory = tmp_path / "agents"
    directory.mkdir()
    for name, ref in {"sol": "openai/gpt-test#max", "glm": "zai-coding-plan/glm-test#max",
                      "quick-glm": "zai-coding-plan/glm-test#max"}.items():
        (directory / f"{name}.md").write_text(f"---\nmodel: {ref}\n---\n")
    return directory


def test_never_removes_only_target_entries_in_tiers_ratings_and_company_block(agents):
    note = (
        "Opening.\n```yaml\nseat_ladders:\n"
        "  findings:\n"
        "    preferred: [sol, glm, quick-glm] # keep the other seat\n"
        "    ratings: {glm: 4, sol: 1} # keep this\n"
        "    company_facing: {acceptable: [glm, sol]}\n"
        "  deciding:\n"
        "    acceptable:\n"
        "      - glm # remove this item\n"
        "      - sol # leave this item\n"
        "  other: {preferred: [glm]}\n"
        "roles: {finder: findings}\n"
        "groups: {audits: [findings, deciding]}\n"
        "rules: {extra: text}\n"
        "```\nClosing.\n"
    )
    expected = note.replace("[sol, glm, quick-glm]", "[sol]").replace("{glm: 4, sol: 1}", "{sol: 1}")
    expected = expected.replace("[glm, sol]", "[sol]").replace("      - glm # remove this item\n", "")
    wf = FakeWorkflowy({"l": note})
    assert run(statements.never(wf, "glm", "audits", {"ladders": "l"}, agents_dir=agents))
    assert wf.notes["l"] == expected
    assert len(wf.calls) == 1
    # A role names only the ladder the page maps it to.
    assert not run(statements.never(wf, "glm", "finder", {"ladders": "l"}, agents_dir=agents))


def test_removing_flow_last_key_and_empty_sequence():
    assert statements._edit_path("policy: {care: open, hold_lines: 2}\n", ["policy", "hold_lines"], remove=True) == \
        "policy: {care: open}\n"
    assert statements._edit_path("policy: {hold_lines: 2}\n", ["policy", "hold_lines"], remove=True) == "policy: {}\n"


def test_alias_occurrence_is_edited_without_changing_its_anchor():
    body = "defaults: &defaults {care: open, only: [sol]}\npolicy:\n  exceptions:\n    builders: *defaults\n"
    edited = statements._edit_path(body, ["policy", "exceptions", "builders", "care"], "strict")
    assert edited.startswith("defaults: &defaults {care: open, only: [sol]}\n")
    assert yaml_policy(edited)["exceptions"]["builders"] == {"care": "strict", "only": ["sol"]}


def test_pin_off_then_on_with_an_empty_block_mapping():
    wf = FakeWorkflowy({"p": "```yaml\npolicy:\n  exceptions:\n    builders:\n      care: strict\n```\n"})
    run(statements.pin(wf, "p", "builders", off=True))
    run(statements.pin(wf, "p", "builders"))
    assert yaml_policy(wf.notes["p"].split("```yaml\n", 1)[1].rsplit("```", 1)[0])["exceptions"]["builders"] == {"care": "strict"}


def yaml_policy(body):
    return extract_yaml_block("```yaml\n" + body + "```", "policy")["policy"]


def test_publish_uses_one_edit_of_only_the_configured_cockpit(tmp_path):
    file = tmp_path / "cockpit.txt"
    file.write_text("The allocator's cockpit.\nAll figures are labelled.\n")
    wf = FakeWorkflowy({"cockpit": "Old cockpit.", "other": "Keep this note."})
    assert run(statements.publish(wf, file, {"cockpit_node": "cockpit"})) == "cockpit"
    assert wf.notes["cockpit"] == file.read_text()
    assert wf.notes["other"] == "Keep this note."
    assert len(wf.calls) == 1 and wf.calls[0][1] == "edit"
    with pytest.raises(ValueError, match="missing cockpit_node"):
        run(statements.publish(wf, file, {}))
    assert len(wf.calls) == 1


@pytest.mark.parametrize("verb", ["read", "settings", "pin", "never", "hold", "set", "publish"])
def test_every_statements_verb_answers_help(verb):
    with pytest.raises(SystemExit) as result:
        statements.main([verb, "--help"])
    assert result.value.code == 0


def test_missing_publish_setting_is_named_without_opening_workflowy(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    monkeypatch.setattr(statements, "Workflowy", lambda: pytest.fail("No client should open for a missing setting."))
    assert statements.main(["publish", "--file", str(tmp_path / "cockpit.txt")]) == 2
    assert "missing cockpit_node" in capsys.readouterr().err


def test_main_help_and_read_error_leave_state(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    with pytest.raises(SystemExit) as help_exit:
        statements.main(["--help"])
    assert help_exit.value.code == 0
    assert statements.main(["settings", "--ladders", "l", "--queue", "q"]) == 0
    assert (tmp_path / "settings.json").exists()
    wf = fixture_read()
    wf.fail_on = "l"
    class Context:
        async def __aenter__(self):
            return wf
        async def __aexit__(self, *args):
            return None
    monkeypatch.setattr(statements, "Workflowy", Context)
    monkeypatch.setattr(statements, "_launch", lambda *args: {"sessions": []})
    assert statements.main(["read"]) == 2
    assert "unreachable" in capsys.readouterr().err


def test_demand_quick_policy_and_rootless_queue_reach_compile(tmp_path, monkeypatch, agents):
    import oc_allocator_compile as compile
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    wf = fixture_read()
    wf.notes["[ap:Q]"] = wf.notes["[ap:Q]"].replace(
        "profile: quick", "profile: quick, demand: {shape: quick}")
    wf.notes["queue"] = wf.notes["queue"].replace(
        "```\n", "  - {words: rootless job, demand: {shape: full, cadence: daily}}\n```\n")
    result = run(statements.read(wf, {"ladders": "ladders", "queue": "queue"}, now=1234))
    compiled = compile.compile_programs(result, {}, str(agents))["programs"]
    assert result["programs"]["[ap:Q]"]["policy"]["demand"] == {"shape": "quick"}
    assert compiled[1]["demand"]["source"] == "policy" and compiled[1]["demand"]["lines_possible"] == 1
    assert compiled[2]["demand"]["source"] == "queue_entry" and compiled[2]["demand"]["cadence"] == "daily"
    assert not wf.calls


def test_demand_absent_statements_keep_exact_existing_keys_and_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    result = run(statements.read(fixture_read(), {"ladders": "ladders", "queue": "queue"}, now=1234))
    expected = {
        "[ap:P]": {"title": "Title [ap:P]", "policy": {
                       "class": "important", "care": "flexible",
                       "cast": [{"role": "implementer", "agent": "sol"}]},
                   "policy_present": True, "cast": [{"role": "implementer", "agent": "sol"}],
                   "conductor_model": None, "company_facing": False, "running_sessions": []},
        "[ap:Q]": {"title": "Title [ap:Q]", "policy": {
            "profile": "quick", "worker": "sol", "row": "Q1", "maps": ["map"],
            "conductor_model": "anthropic/claude-test#max"},
            "policy_present": True, "cast": [{"role": "quick worker", "agent": "sol"},
                                           {"role": "Conductor", "model": "anthropic/claude-test#max"}],
            "conductor_model": "anthropic/claude-test#max", "company_facing": False, "running_sessions": []},
    }
    assert result["programs"] == expected
    result["programs"] = expected
    assert (tmp_path / "statements.json").read_bytes() == (
        json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def test_demand_program_interface_is_ignored_and_unparsed_stage_has_no_section(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    wf = fixture_read()
    baseline = run(statements.read(wf, {"ladders": "ladders", "queue": "queue"}, now=1234))
    wf.notes["[ap:P]"] += "```yaml\nprogram_interface: {demand: {shape: quick}}\n```\n"
    assert run(statements.read(wf, {"ladders": "ladders", "queue": "queue"}, now=1234)) == baseline
    wf.notes["stage"] = "```yaml\nstage_configuration: [unclosed\n  demand: {shape: full}\n```\n"
    result = run(statements.read(wf, {"ladders": "ladders", "queue": "queue"}, now=1234))
    assert "demand" not in result["programs"]["[ap:P]"]
    assert result["programs"]["[ap:P]"]["cast"] == []
    assert not wf.calls
