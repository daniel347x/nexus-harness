"""R5 d of [ap:XO8SQZ], flipped on purpose by U05 ([ap:DJYJQ4]): the creators'
lifetime-class stamp of [ap:E7O4O0] section 3.1.

Every start built through ``engine.meta.vocab`` now stamps its class beside the
other launch facts, derived from typed facts (kind, standing_role, launcher):
job, base, standing, conductor. It is a label or metadata key, never a host
record field. The Manager's launch labels (``claude_manager_headless``) stamp
``manager`` under the same vocab key (U05 Job 2); a Manager launched before
that still reads ``manager`` by its place. The host's one global collection
threshold is unchanged: section 4.2's grace per class is the host build's.
The test invokes pure metadata/label builders only, never launch itself.
"""
from dataclasses import fields
import inspect

import claude_manager_headless as manager
import oc_launch
from claude_headless.host import Host
from engine.meta import vocab


def test_creator_facts_stamp_a_lifetime_class(monkeypatch):
    assert "lifetime_class" in {field.name for field in fields(vocab.Start)}
    assert vocab.SPELLINGS["lifetime_class"] == ("lifetime_class", "lifetime_class", None)   # never a record field
    stamped, records = [], []
    # Existing quick/dispatch/helper and warm-base creator vocabulary: the class
    # derivation preserves these identities rather than renaming kind.
    for kind, cls in (("seat", "job"), ("helper", "job"), ("warm", "base")):
        start = vocab.Start(kind, quick=True, program="[ap:FIXTURE]", socket="[ap:SOCKET]")
        metadata = vocab.opencode(start)
        labels, record = vocab.claude(start)
        native_labels, native_record = vocab.antigravity(start)
        assert (metadata["kind"], labels["kind"], native_labels["kind"]) == (kind, kind, kind)
        assert metadata["program"] == record["program"] == native_record["program"] == "[ap:FIXTURE]"
        assert metadata["lifetime_class"] == labels["lifetime_class"] == native_labels["lifetime_class"] == cls
        records.extend((record, native_record))

    standing, provenance = vocab.antigravity(
        vocab.Start("standing", quick=True), standing_role="watch", result_required="false")
    assert (standing["kind"], standing["standing_role"], standing["result_required"]) == ("standing", "watch", "false")
    assert standing["lifetime_class"] == "standing"
    assert standing["accounting_owner"] == "standing:watch"
    records.append(provenance)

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
    assert metadata["lifetime_class"] == labels["lifetime_class"] == native_labels["lifetime_class"] == "conductor"
    records.append(native_record)
    assert vocab.class_of(metadata) == vocab.class_of({"labels": labels}) == "conductor"
    assert vocab.class_of({"metadata": {"kind": "seat"}}) == "unknown"          # an unstamped session (§3.1)

    labels = manager.launch_labels({"drifted": []}, "001")
    params = manager.build_launch_params(
        "A fixture Manager prompt", native_uuid="00000000-0000-4000-8000-000000000001",
        cwd="/fixture/work", model="fixture model", effort="high", labels=labels)
    assert params["role"] == "Manager" and params["labels"]["manager_session"] == "1"
    # Flipped on purpose by U05 Job 2: the Manager's launch labels stamp manager under vocab's key; the host's
    # launch request carries it as a label, never as a request field.
    assert labels["lifetime_class"] == params["labels"]["lifetime_class"] == "manager"
    assert vocab.class_of({"labels": params["labels"]}) == "manager" and "lifetime_class" not in params
    assert manager.launch_labels({"drifted": []}) == {
        "kind": "manager", "lifetime_class": "manager", "accounting_owner": "manager"}  # no Manager Session: still stamped
    assert all("lifetime_class" not in record for record in records)        # a label, never a host record field
    # Flipped on purpose by P2 H2.4 (N3): the single global threshold and cadence are gone from Host.__init__;
    # class graces live solely in session_card.GRACE (15 min job/base, 3 h conductor/manager/standing/unknown).
    from session_card import GRACE
    params = inspect.signature(Host.__init__).parameters
    assert "collection_threshold" not in params and "collection_cadence" not in params
    assert "grace_override" in params
    assert GRACE["job"] == 900 and GRACE["manager"] == 10800
