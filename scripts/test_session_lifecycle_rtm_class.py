"""R5 d of [ap:XO8SQZ]: today's creators have no lifetime-class stamp.

[ap:E7O4O0] section 3.1 adds the distinct job/conductor/manager/standing/base
class. Existing kind, host role and standing_role are facts, not that stamp.
The test invokes pure metadata/label builders only, never launch itself.
"""
from dataclasses import fields
import inspect

import claude_manager_headless as manager
import oc_launch
from claude_headless.host import Host
from engine.meta import vocab


def test_creator_facts_do_not_yet_stamp_a_lifetime_class(monkeypatch):
    assert "lifetime_class" not in {field.name for field in fields(vocab.Start)}
    assert "lifetime_class" not in vocab.SPELLINGS
    payloads = []
    # Existing quick/dispatch/helper and warm-base creator vocabulary. A later
    # class derivation must preserve these identities rather than rename kind.
    for kind in ("seat", "helper", "warm"):
        start = vocab.Start(kind, quick=True, program="[ap:FIXTURE]", socket="[ap:SOCKET]")
        metadata = vocab.opencode(start)
        labels, record = vocab.claude(start)
        native_labels, native_record = vocab.antigravity(start)
        assert (metadata["kind"], labels["kind"], native_labels["kind"]) == (kind, kind, kind)
        assert metadata["program"] == record["program"] == native_record["program"] == "[ap:FIXTURE]"
        payloads.extend((metadata, labels, record, native_labels, native_record))

    standing, provenance = vocab.antigravity(
        vocab.Start("seat", quick=True), standing_role="watch", result_required="false")
    assert (standing["kind"], standing["standing_role"], standing["result_required"]) == ("seat", "watch", "false")
    payloads.extend((standing, provenance))

    # Actual Conductor builders, with caller/config reads supplied in memory.
    monkeypatch.setattr(oc_launch, "load_config", lambda: {"manager_session": "001"})
    monkeypatch.setattr(oc_launch, "launched_by", lambda: None)
    monkeypatch.setattr(oc_launch, "conductor_stamp", lambda *a: {"stamp_v": 1, "row": "CONDUCTOR"})
    start = oc_launch.conductor_start("[ap:FIXTURE]", 2, False, "oc_launch")
    metadata = vocab.opencode(start)
    arguments = dict(title="A Conductor", program="[ap:FIXTURE]", n=2, entry_action="start",
                     quick=False, choice={"model_ref": "fixture model", "effort": "high"},
                     composed={"kind": "fixture composer", "prompt_sha256": "a" * 64, "drifted": []})
    labels = oc_launch.claude_conductor_labels(**arguments)
    native_labels, native_record = oc_launch.agy_conductor_labels(**arguments)
    assert metadata["kind"] == labels["kind"] == "conductor"
    assert labels["registry_n"] == native_labels["registry_n"] == 2
    assert native_labels["standing_role"] == "conductor" and "kind" not in native_labels
    payloads.extend((metadata, labels, native_labels, native_record))

    labels = manager.launch_labels({"drifted": []}, "001")
    params = manager.build_launch_params(
        "A fixture Manager prompt", native_uuid="00000000-0000-4000-8000-000000000001",
        cwd="/fixture/work", model="fixture model", effort="high", labels=labels)
    assert params["role"] == "Manager" and params["labels"]["manager_session"] == "001"
    payloads.extend((labels, params))
    assert all("lifetime_class" not in payload for payload in payloads)
    # No implicit job-class 15-minute default exists here today: Claude's host
    # still has one global three-hour default. Section 3.1/4.2 changes that.
    assert inspect.signature(Host.__init__).parameters["collection_threshold"].default == 10800
