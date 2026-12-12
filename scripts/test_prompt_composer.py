"""Focused unit checks for the declarative composer, beside immutable AP acceptance."""
from __future__ import annotations

import copy
from pathlib import Path
import tomllib

import pytest

import prompt_composer as pc


def manifest(*, outer="omit", leaf="replace", leaf_form="inline", fragment=None):
    leaf_action = {"action": leaf}
    if leaf == "replace":
        leaf_action.update({"text": "NATIVE"} if fragment is None else {"fragment": str(fragment)})
    return pc.SlotManifest(
        Path("fixture.toml"),
        {"sample": {"path": "sample.md", "slots": {
            "outer": {"form": "block", "allow_inner_slots": True, "required": False},
            "next_outer": {"form": "block", "allow_inner_slots": True, "required": False},
            "leaf": {"form": leaf_form, "allow_inner_slots": False, "required": False},
        }}},
        {"sample_profile": {"runtime": "claude", "role": "worker", "slots": {"sample": {
            "outer": outer, "next_outer": outer, "leaf": leaf_action,
        }}}},
    )


def resolve(text, *, strict=False, **kwargs):
    return pc.resolve_slots(text, doc_id="sample", runtime="claude", role="worker",
                            manifest=manifest(**kwargs), strict=strict)


@pytest.mark.parametrize("outer", ["omit", "keep_default"])
@pytest.mark.parametrize("body,fault,kept", [
    ("A <!-- @slot:leaf -->B", "slot_unclosed:leaf", "A B\n"),
    ("A <!-- @slot:leaf -->B<!-- @end:wrong --> C", "slot_id_mismatch:leaf:wrong", "A B C\n"),
    ("A <!-- @slot:leaf -->B\n<!-- @end:leaf -->", "slot_form_mismatch:leaf", "A B\n"),
    ("A <!-- @slot:leaf -->B <!-- @slot:BAD --> C<!-- @end:leaf -->", "slot_malformed@L2",
     "A B <!-- @slot:BAD --> C\n"),
    ("A <!-- @slot:leaf -->B<!-- @end:leaf --> <!-- @slot:leaf -->C<!-- @end:leaf -->",
     "slot_duplicate:leaf", "A NATIVE C\n"),
    ("A <!-- @slot:unknown -->B<!-- @end:unknown --> C", "slot_undeclared:unknown", "A B C\n"),
])
def test_inner_fault_does_not_taint_intact_outer(outer, body, fault, kept):
    text = "<!-- @slot:outer -->\n" + body + "\n<!-- @end:outer -->\nTAIL\n"
    output, _, faults, warnings = resolve(text, outer=outer)
    assert fault in faults
    assert all("PROMPT SLOT DRIFT" in warning for warning in warnings)
    assert output == ("TAIL\n" if outer == "omit" else kept + "TAIL\n")
    with pytest.raises(pc.PromptSlotError) as raised:
        resolve(text, outer=outer, strict=True)
    assert fault in raised.value.faults and raised.value.doc_id == "sample"


def test_depth_one_malformed_taints_outer_only():
    text = "<!-- @slot:outer -->\nBODY\n<!-- @end:BAD -->\n<!-- @end:outer -->\nTAIL"
    output, _, faults, _ = resolve(text)
    assert output == "BODY\n<!-- @end:BAD -->\nTAIL"
    assert faults == ["slot_malformed@L3"]


def test_depth_two_leaf_nesting_then_mismatch_preserves_doubtful_outer():
    text = ("<!-- @slot:outer -->\nA <!-- @slot:leaf -->B "
            "<!-- @slot:unknown -->C<!-- @end:unknown --> D<!-- @end:leaf -->\n"
            "<!-- @end:outer -->\nTAIL")
    output, _, faults, _ = resolve(text)
    # The old leaf close now mismatches outer; its doubtful interval must survive.
    assert output == "A B C D\nTAIL"
    assert faults == ["slot_nested:leaf:unknown", "slot_undeclared:unknown",
                      "slot_id_mismatch:outer:leaf", "slot_stray_end:outer@L3"]


def test_depth_two_container_nesting_unwinds_both_frames():
    text = ("<!-- @slot:outer -->\nA <!-- @slot:leaf -->B\n"
            "<!-- @slot:next_outer -->\nHIDDEN\n<!-- @end:next_outer -->\nTAIL")
    output, applied, faults, _ = resolve(text)
    assert output == "A B\nTAIL"
    assert applied == ["next_outer"]
    assert faults == ["slot_unclosed:leaf", "slot_nested:outer:next_outer"]


def test_eof_unwinds_inner_then_outer_without_truncation():
    output, _, faults, _ = resolve("HEAD\n<!-- @slot:outer -->\nA <!-- @slot:leaf -->B\nTAIL")
    assert output == "HEAD\nA B\nTAIL"
    assert faults == ["slot_unclosed:leaf", "slot_unclosed:outer"]


def test_inline_fragment_trims_only_one_eof_newline(tmp_path):
    fragment = tmp_path / "inline.md"
    fragment.write_bytes(b"R\n\n")
    output, _, faults, _ = resolve("A <!-- @slot:leaf -->B<!-- @end:leaf --> C\r\n",
                                  fragment=fragment)
    assert output == "A R\n C\r\n"
    assert faults == []


def test_replacement_paths_use_only_declared_stable_entries(monkeypatch):
    import published_source
    calls = []

    def entry(relative, *, origin):
        calls.append((relative, origin))
        return "/stable/" + relative

    monkeypatch.setattr(published_source, "stable_entry", entry)
    cfg = manifest()
    cfg.profiles["sample_profile"]["slots"]["sample"]["leaf"]["text"] = (
        "{{OC_SEAT}} {{OC_SELF_RESUME}} {{OC_SH}}")
    output, _, faults, _ = pc.resolve_slots(
        "A <!-- @slot:leaf -->B<!-- @end:leaf --> C", doc_id="sample",
        runtime="claude", role="worker", manifest=cfg)
    assert output == "A /stable/scripts/oc_seat.sh /stable/scripts/oc_self_resume.sh /stable/scripts/oc.sh C"
    assert faults == []
    assert [relative for relative, _ in calls] == [
        "scripts/oc_seat.sh", "scripts/oc_self_resume.sh", "scripts/oc.sh"]
    assert all(origin == pc.__file__ for _, origin in calls)


@pytest.mark.parametrize("mutation", ["schema", "doc", "slot", "action"])
def test_manifest_rejects_unknown_configuration(mutation):
    data = tomllib.loads(pc.DEFAULT_PATH.read_text())
    data = copy.deepcopy(data)
    if mutation == "schema":
        data["schema_version"] = True
    elif mutation == "doc":
        data["profiles"]["opencode_manager"]["parts"][0]["doc"] = "unknown"
    elif mutation == "slot":
        data["profiles"]["opencode_manager"]["slots"]["manager"]["unknown"] = "omit"
    else:
        data["profiles"]["opencode_manager"]["slots"]["manager"]["native_context"] = "unknown"
    with pytest.raises(pc.PromptCompositionError):
        pc._validate(data, Path("bad.toml"))


def test_cached_manifest_uses_one_stat_without_resolve(monkeypatch):
    loaded = pc.load_manifest()
    real_stat = pc.os.stat
    calls = []

    def stat(path, *args, **kwargs):
        calls.append(path)
        return real_stat(path, *args, **kwargs)

    def no_resolve(*args, **kwargs):
        raise AssertionError("default manifest hot path must not resolve a path")

    monkeypatch.setattr(pc.os, "stat", stat)
    monkeypatch.setattr(Path, "resolve", no_resolve)
    assert pc.load_manifest() is loaded
    assert calls == [pc._DEFAULT_RESOLVED]


def test_manifest_cache_does_not_mask_a_corrupt_edit(tmp_path):
    path = tmp_path / "slots.toml"
    path.write_bytes(pc.DEFAULT_PATH.read_bytes())
    pc.load_manifest(path=path)
    path.write_text("[broken")
    with pytest.raises(pc.PromptCompositionError):
        pc.load_manifest(path=path)
