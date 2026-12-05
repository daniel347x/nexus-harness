"""One table for the shared landing grammar and its original heading positions."""
import pytest

from oc_landing import Landing, read_landing
import oc_freeze_sweep as sweep
import oc_socket_wait as socket_wait


@pytest.mark.parametrize("note,expected", [
    (None, Landing("none", None)),
    ("", Landing("none", None)),
    ("Write `## Result` here.", Landing("none", None)),
    ("## Results to expect\n", Landing("none", None)),
    ("## Partiality\n", Landing("none", None)),
    ("## Result\nbody", Landing("result", 0)),
    ("prompt\n\n## PARTIAL\nbody", Landing("partial", 2)),
    ("##\tResult: detail\n", Landing("result", 0)),
    ("##  PARTIAL · stopped\n", Landing("partial", 0)),
    ("## Result (PARTIAL)\n", Landing("result", 0)),
    ("## Result\n## PARTIAL\n", Landing("partial", 1)),
    ("## PARTIAL\n## Result\n", Landing("result", 1)),
    ("## Result\n## Continuation 2\n", Landing("none", 1)),
    ("## Continuation\n", Landing("none", 0)),
    ("## Result\n## Continuation\n## PARTIAL\n", Landing("partial", 2)),
    ("## PARTIAL\n## Continuation\n## Result\n", Landing("result", 2)),
    ("**PARTIAL**\n", Landing("none", None)),
    ("**Result**\n", Landing("none", None)),
    ("## **PARTIAL**\n", Landing("none", None)),
    ("## **Result**\n", Landing("none", None)),
    ("## ✅ Result\n", Landing("none", None)),
    ("# Result\n", Landing("none", None)),
    ("### PARTIAL\n", Landing("none", None)),
    ("###### Result\n", Landing("none", None)),
    (" ## Result\n", Landing("none", None)),
    ("> ## Result\n", Landing("none", None)),
    ("`## Result`\n", Landing("none", None)),
    ("##result\n", Landing("none", None)),
    ("## result\n", Landing("none", None)),
    ("## Partial\n", Landing("none", None)),
    ("## continuation\n", Landing("none", None)),
    ("```\n## Result\n```\n", Landing("none", None)),
    ("~~~markdown\n## PARTIAL\n~~~\n", Landing("none", None)),
    ("````markdown\n```\n## Result\n````\n## PARTIAL\n", Landing("partial", 4)),
    ("~~~markdown\n```\n## Result\n~~~\n", Landing("none", None)),
    ("## Result\n```markdown\n## PARTIAL\n", Landing("result", 0)),
    ("  ```markdown\n## Result\n  ```\n## PARTIAL\n", Landing("partial", 3)),
    ("````\n## PARTIAL\n`````\n## Result\n", Landing("result", 3)),
    ("````\n## PARTIAL\n```\n## Result\n", Landing("none", None)),
    ("## Result\n```\n## Continuation\n```\n", Landing("result", 0)),
    ("A sentence mentions ``` but is not a fence.\n## Result\n", Landing("result", 1)),
    ("A code span `with ``` inside`.\n## Result\n", Landing("result", 1)),
    ("inline ```markdown\n## Result\nexample ends ```\n## PARTIAL\n", Landing("partial", 3)),
    ("## Task\r\nprompt\r\n## Result\r\n", Landing("result", 2)),
    ("## Task\rprompt\r## PARTIAL\r", Landing("partial", 2)),
])
def test_one_landing_rule_and_wait_and_sweep_adapters(note, expected):
    marker = read_landing(note)
    assert marker == expected
    wait_expected = ({"result": "Result", "partial": "PARTIAL"}[marker.state], marker.line) \
        if marker.state != "none" else None
    assert socket_wait.landed(note) == wait_expected
    sweep_expected = marker.state if marker.state != "none" else (
        "continuation" if marker.line is not None else None)
    assert sweep.final_heading(note) == sweep_expected


@pytest.mark.parametrize("note,expected", [
    ("## PARTIAL\n## Result\n", Landing("partial", 0)),
    ("## Result\n## PARTIAL\n", Landing("result", 0)),
    ("## Continuation\n## Result\n", Landing("result", 1)),
    ("## Result\n## Continuation\n", Landing("result", 0)),
    ("## Continuation\n", Landing("none", None)),
    ("```markdown\n## Result\n```\n## PARTIAL\n", Landing("partial", 3)),
    ("**PARTIAL**\n### Result\n## Result\n", Landing("result", 2)),
])
def test_assignment_boundary_is_the_first_landing_with_the_same_grammar(note, expected):
    assert read_landing(note, first=True) == expected
