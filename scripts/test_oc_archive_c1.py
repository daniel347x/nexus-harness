"""C1: actual typed root records and settled-verdict Dock close evidence."""
import pytest
from test_oc_archive_scopes import node,gate,plan,moved,kept


@pytest.mark.parametrize("artifact",["Decision","Verdict","Result","Consolidation","Handoff"])
def test_each_root_gate_record_kind_closes_without_title_or_written_cutoff(artifact):
    row = node("record",name="[ap:RECORD] arbitrary words",note=gate(artifact=artifact),modified=200)
    human = node("human",parent="record",modified=300)
    output = plan([row,human])
    assert moved(output) == {"record","human"}
    assert output["closures"]["record"]["close_at"] == 300


@pytest.mark.parametrize("key",["conductor_report","program_seal"])
def test_other_typed_root_blocks_close_and_children_mean_subtrees(key):
    row = node("record",note=f"```yaml\n{key}: {{version: 1}}\n```",modified=100)
    output = plan([row,node("child",parent="record",modified=101),node("grandchild",parent="child",modified=103)])
    assert moved(output) == {"record","child","grandchild"}
    assert output["closures"]["record"]["close_at"] == 103


@pytest.mark.parametrize("verdict",["GO","AMEND","NO-GO","REVISE","UPHOLD"])
def test_root_dock_closes_from_one_settled_verdict_child(verdict):
    dock = node("dock",is_dock=True,modified=1)
    result = node("verdict",parent="dock",note=gate(artifact="Verdict",verdict=verdict),modified=10)
    human = node("human",parent="verdict",modified=12)
    output = plan([dock,result,human,node("other",parent="dock",modified=9)])
    assert moved(output) == {"dock","verdict","human","other"}
    assert output["closures"]["dock"]["close_at"] == 12
    assert set(output["closures"]["dock"]["lineage"]) == {"verdict","human"}


@pytest.mark.parametrize("count",[0,2])
def test_root_audit_dock_no_or_two_verdicts_is_not_closed(count):
    rows = [node("dock",is_dock=True)]
    rows.extend(node(f"verdict{n}",parent="dock",note=gate(artifact="Verdict",verdict="GO"),modified=10) for n in range(count))
    output = plan(rows)
    assert moved(output) == set() and "close_evidence_missing" in kept(output)["dock"]["reasons"]


def test_later_non_lineage_edit_inside_audit_dock_keeps_it():
    rows = [node("dock",is_dock=True),node("verdict",parent="dock",note=gate(artifact="Verdict",verdict="GO"),modified=10),
            node("other",parent="dock",modified=11)]
    output = plan(rows)
    assert moved(output) == set() and "later_edit_after_close" in kept(output)["dock"]["reasons"]


@pytest.mark.parametrize("note",["authorization granted","steer this","old brief","plain note",
    "```yaml\ndispatch: {artifact: Decision}\n```","> ```yaml\n> gate_record: {artifact: Decision}\n> ```",
    "Example:\n```yaml\ngate_record: {artifact: Decision}\n```", "Example:\ngate_record:\n  artifact: Decision\n",
    pytest.param("```markdown\ngate_record:\n  artifact: Decision\n```",id="markdown-quote"),
    pytest.param("````markdown\n```yaml\ngate_record: {artifact: Decision}\n```\n````",id="nested-quote")])
def test_untyped_dispatch_and_quoted_examples_keep_no_close_evidence_with_bytes(note):
    row = node("record",name="[ap:RECORD] DECISION GO closed",note=note)
    output = plan([row])
    assert moved(output) == set()
    assert "close_evidence_missing" in kept(output)["record"]["reasons"]
    assert kept(output)["record"]["bytes"] == len((row["name"]+note).encode())


@pytest.mark.parametrize("keep",["explicit","writer","scope"])
def test_c1_evidence_never_overrides_hard_keeps_or_active_scope(keep):
    row = node("record",note=gate(artifact="Decision"))
    state = {"keep_writable":{"written":1,"nodes":["[ap:RECORD]"]}} if keep == "explicit" else (
        {"in_flight":[{"socket":"[ap:RECORD]","status":"partial"}]} if keep == "writer" else {"active_scopes":"[ap:RECORD]"})
    output = plan([row],**state)
    assert moved(output) == set() and kept(output)["record"]["extent"] == "subtree"


def test_c1_is_root_level_only_and_note_role_state_is_a_subtree_fixture():
    output = plan([node("container"),node("record",parent="container",note=gate(artifact="Decision"))])
    assert moved(output) == set()
    state = node("state",name="[ap:STATE] arbitrary",note="```yaml\nconductor_state: {version: 1}\n```")
    output = plan([state,node("child",parent="state",note="## Result\ndone")])
    assert moved(output) == set() and "fixture" in kept(output)["state"]["reasons"]


def test_multitick_actual_yaml_record_is_not_a_markdown_example():
    output = plan([node("record",note="````yaml\ngate_record: {artifact: Decision}\n````")])
    assert moved(output) == {"record"}
