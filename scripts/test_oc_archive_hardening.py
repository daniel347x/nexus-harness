"""Stage-1b grammar/history regressions ported from the audit's isolated probes."""
import pytest
import yaml

import oc_archive_cut as A
import oc_archive_inventory as I
from test_oc_archive_scopes import node, plan, moved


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
