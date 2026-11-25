"""Stage-1b grammar/history regressions ported from the audit's isolated probes."""
import asyncio
import pytest
import yaml

import oc_archive_cut as A
import oc_archive_inventory as I
from test_oc_archive_scopes import node, plan, moved
from test_oc_archive_narrow import Fake, IDS, planned, state_note


@pytest.fixture(autouse=True)
def isolated_keystones(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "nexus_backups"))


def history(identifier, version, written=2):
    state = {"version": version, "keep_writable": {"written": written, "nodes": ["OPEN00"]}}
    return node(identifier, note="```yaml\n" + yaml.safe_dump({"conductor_state": state}) + "```", modified=1)


@pytest.mark.parametrize("version", ["broken", {"not": "an integer"}, [1], float("inf")])
def test_malformed_history_version_is_reported_not_raised(version):
    output = plan([node("socket", "OPEN00", note="## Result\nFinished."), history("hist00", version)],
                  keep_writable=None, history="[ap:HIST00]")
    assert "socket" not in moved(output)
    assert output["keep_source"] == "hist00:conductor_state:keep_writable"
    assert any("keep_writable_malformed:" in w and "unknown version" in w for w in output["warnings"])


@pytest.mark.parametrize("unknown_written,expected", [(2, "known"), (3, "unknown")])
def test_unknown_history_version_ranks_after_written_time_and_below_known_on_a_tie(unknown_written, expected):
    output = I.decode_cut_state({"history": "[ap:KNOWN] [ap:UNKNOWN]"},
                                [history("known", -1), history("unknown", "broken", unknown_written)])
    assert output["keep_source"].startswith(expected + ":")
    assert any("unknown version" in w for w in output["warnings"])


@pytest.mark.parametrize("entry,missing", [("OPEN00 QQQQQQ", "QQQQQQ"), ("OPEN00 XYZ", "XYZ"),
    ("OPEN00 QQQQQQ explanatory prose", "QQQQQQ")])
def test_second_all_letter_bare_core_is_named_when_missing(entry, missing):
    output = plan([node("socket", "OPEN00", note="## Result\nFinished.")],
                  keep_writable={"written": 1, "nodes": [entry]})
    assert "socket" not in moved(output)
    assert any(missing + " not found" in w for w in output["warnings"])
    assert all("explanatory" not in w and "prose" not in w for w in output["warnings"])


@pytest.mark.parametrize("missing", ["QQQQQQ", "XYZ"])
def test_missing_mnemonic_inside_subtree_wrapper_is_named(missing):
    output = plan([node("socket", "OPEN00", note="## Result\nFinished.")],
                  active_scopes=[f"subtree(OPEN00 {missing}) [ap:ROOT]"])
    assert any(missing + " not found" in w for w in output["warnings"])


def test_lowercase_known_support_in_multi_handle_wrapper_has_subtree_extent():
    rows = [node("primary", "OPEN00"), node("support", "MNEMONIC"),
            node("done", parent="support", note="## Result\nFinished.")]
    output = plan(rows, active_scopes=["subtree(OPEN00 mnemonic)"])
    assert "done" not in moved(output)
    kinds = {c["id"]: c["extent"] for c in output["scope_entries"][0]["classifications"]}
    assert kinds == {"primary": "subtree", "support": "subtree"}


@pytest.mark.parametrize("prefix,suffix", [("⭐ ", " completed socket"), (" \t", " completed socket"),
    ("🏷️", "completed socket"), ("👩‍👩‍👧‍👦 ", " completed socket"), ("1️⃣ ", " completed socket"),
    ("‼️", " completed socket"), ("ℹ️", " completed socket"), ("↔️", " completed socket"),
    ("", "completed socket")])
def test_explicit_keep_resolves_an_ap_after_supported_leading_decoration(prefix, suffix):
    candidate = node("socket", "OPEN00", name=prefix + "[ap:OPEN00]" + suffix, note="## Result\nFinished.")
    decoy = node("decoy", name="A title cites [ap:OPEN00]", note="## Result\nDone.")
    output = plan([candidate, decoy], keep_writable={"written": 1, "nodes": ["[ap:OPEN00]"]})
    assert "socket" not in moved(output) and "decoy" in moved(output)
    assert I.HandleIndex([candidate, decoy]).candidates("OPEN00") == ["socket"]
    assert I.inventory_row(candidate)["ap_id"] == "[ap:OPEN00]"
    assert I.inventory_row(decoy)["ap_id"] is None
    for ordinary in ("‼", "ℹ", "↔", "1", "*", "#", "ordinary "):
        assert I.inventory_row({**candidate, "name": ordinary + "[ap:OPEN00]"})["ap_id"] is None


def test_history_prose_cannot_override_the_locator_keep_list():
    legitimate, decoy = history("legit", 1, 2), history("decoy", 2, 3)
    decoy["note"] = decoy["note"].replace("OPEN00", "OTHER00")
    output = plan([node("socket", "OPEN00", note="## Result\nDone."),
                   node("other", "OTHER00", note="## Result\nDone."), legitimate, decoy],
                  keep_writable=None, pruned_1="[ap:LEGIT]", in_flight=[{"resolved": True, "role": "see [ap:DECOY]"}])
    assert output["keep_source"].startswith("legit:")
    assert "socket" not in moved(output) and "other" in moved(output)


def test_snapshot_external_history_discovery_uses_only_the_locator_set():
    state = {"pruned_1": "[ap:LEGIT]", "role": "see [ap:DECOY]"}
    records = [node("root", parent="parent"), node("socket", "OPEN00"),
               node("state", note="```yaml\n" + yaml.safe_dump({"conductor_state": state}) + "```",
                    name="[ap:STATE] ⚙️ ConductorState · v1"),
               {**history("legit", 1), "parent_id": "elsewhere"},
               {**history("decoy", 2, 3), "parent_id": "elsewhere"}]
    inventory = I.inventory_from_snapshot({"nodes_export": {"nodes": records}}, "[ap:ROOT]", I.DOCK_TAGS)
    assert {r["id"] for r in inventory["rows"]} == {"root", "socket", "state", "legit"}
    assert I.decode_cut_state(state, inventory["rows"])["keep_source"].startswith("legit:")


def test_narrow_history_authority_matches_the_locator_only_planner(tmp_path, monkeypatch):
    monkeypatch.setitem(IDS, "decoy", "00000020-1111-4111-8111-111111111111")
    async def run():
        wf = Fake()
        root, _, output = await planned(wf, tmp_path / "initial")
        entry = next(e for e in output["program"] if e["row"]["id"] == IDS["two"])
        for key, written, nodes in (("history", 2, ["[ap:TWO]"]), ("decoy", 3, [])):
            state = {"version": 1, "keep_writable": {"written": written, "nodes": nodes}}
            wf.rows[IDS[key]] = {"id": IDS[key], "name": f"[ap:{key.upper()}] history", "parent_id": IDS["root"],
                                "note": "```yaml\n" + yaml.safe_dump({"conductor_state": state}) + "```", "createdAt": 1, "modifiedAt": 2}
        wf.rows[IDS["state"]]["note"] = state_note(keep_writable=None, pruned_1="[ap:HISTORY]",
            in_flight=[{"resolved": True, "role": "see [ap:DECOY]"}])
        proof = await A.read_move_evidence(wf, root, entry, scry_dir=tmp_path / "narrow")
        assert not proof["eligible"] and "keep_writable" in proof["reasons"]
    asyncio.run(run())


def test_tilde_fenced_result_is_not_an_actual_result():
    candidate = node("socket", note="Still writing; example:\n~~~markdown\n## Result\nnot written yet\n~~~\n")
    assert "socket" not in moved(plan([candidate]))


def test_tilde_fenced_partial_does_not_cancel_the_actual_result():
    candidate = node("socket", note="## Result\nDelivered.\n~~~markdown\n## PARTIAL\nexample only\n~~~\n")
    assert "socket" in moved(plan([candidate]))


def test_tilde_markdown_gate_is_not_authority_but_yaml_gate_still_is():
    note = "~~~markdown\ngate_record:\n  artifact: Decision\n~~~\n"
    candidate = node("decision", note=note)
    assert "decision" not in moved(plan([candidate]))
    assert "decision" in moved(plan([{**candidate, "note": note.replace("~~~markdown", "~~~yaml")}]))


@pytest.mark.parametrize("designation", ["#prog-skyview", "#prog-ledger--expand", "#prog-card",
    "⚙️ ConductorState", "📒 Ledger", "Program Seal", "standing Brief", "state-note"])
def test_current_ancestor_fixture_is_a_full_keep_and_a_narrow_keep(designation, tmp_path):
    async def run():
        wf = Fake()
        root, _, original = await planned(wf, tmp_path / "initial")
        entry = next(e for e in original["program"] if e["row"]["id"] == IDS["two"])
        ancestor = wf.rows[IDS["wave"]]
        if designation.startswith("#"):
            ancestor["name"] += " " + designation
        elif designation == "state-note":
            ancestor["note"] = state_note()
        else:
            ancestor["name"] = "[ap:WAVE] " + designation
        proof = await A.read_move_evidence(wf, root, entry, scry_dir=tmp_path / "narrow")
        current, _, rows, interface, state = await A.read_program(wf, IDS["root"], scry_dir=tmp_path / "full")
        assert IDS["two"] not in moved(A.plan_cut(current, rows, interface, state))
        # MasterSpec §9.2: a second root child titled ⚙️ ConductorState makes the state ambiguous: held, not a fixture.
        assert not proof["eligible"] and ("fixture" in proof["reasons"] or designation == "⚙️ ConductorState")

        # The same current predicate must not turn connective placement into a
        # subtree keep; the finished descendant still moves without extra reads.
        for placement in (A.WORKING, "📚 Doctrine pointers"):
            wf.rows[IDS["wave"]] = {**ancestor, "name": "[ap:WAVE] " + placement, "note": ""}
            proof = await A.read_move_evidence(wf, root, entry, scry_dir=tmp_path / "placement")
            assert proof["eligible"]
    asyncio.run(run())


@pytest.mark.parametrize("field", ["keep", "scope"])
def test_recheck_names_unknown_mnemonic_without_turning_it_into_a_keep(field, tmp_path, capsys):
    async def run():
        wf = Fake()
        root, _, output = await planned(wf, tmp_path / "initial")
        entry = next(e for e in output["program"] if e["row"]["id"] == IDS["two"])
        change = ({"keep_writable": {"written": 2, "nodes": ["ONE QQQQQQ"]}} if field == "keep" else
                  {"active_scopes": ["subtree(ONE QQQQQQ)"]})
        wf.rows[IDS["state"]]["note"] = state_note(**change)
        proof = await A.read_move_evidence(wf, root, entry, scry_dir=tmp_path / "narrow")
        assert proof["eligible"]
        assert any("QQQQQQ not found" in w for w in proof["warnings"])
    asyncio.run(run())
    assert "WARN: recheck handle (frozen/current projection): QQQQQQ not found" in capsys.readouterr().out


@pytest.mark.parametrize("fence", ["```", "~~~"])
@pytest.mark.parametrize("prefix", ["   ", "\t", "inline "])
def test_indented_or_inline_fenced_result_is_not_completion_and_yaml_own_records_survive(fence, prefix):
    note = f"{prefix}{fence}markdown\n## Result\nexample\n{prefix}{fence}\n"
    assert "socket" not in moved(plan([node("socket", note=note)]))
    # YAML own records still count before the shared bare-fallback stripper;
    # only actual line-leading whitespace, not an inline prose label, is a fence.
    indent = prefix if not prefix.strip() else ""
    yaml_note = f"{indent}{fence}yaml\ngate_record:\n  artifact: Decision\n{indent}{fence}\n"
    assert "decision" in moved(plan([node("decision", note=yaml_note)]))


@pytest.mark.parametrize("fence", ["```", "~~~"])
@pytest.mark.parametrize("prefix", ["   ", "\t", "inline "])
def test_indented_or_inline_fenced_partial_cannot_cancel_the_actual_result(fence, prefix):
    note = f"## Result\nDelivered.\n{prefix}{fence}markdown\n## PARTIAL\nexample\n{prefix}{fence}\n"
    assert "socket" in moved(plan([node("socket", note=note)]))
