"""The crunch file (config/claude-crunch.json): one committed switch for Dan's Claude-less days, never an admission gate.

The boom's ladder crunches are typed now: `engine.sqlite3` holds them as `crunch_overlay:boom` rows, and the
file's retired `seat_ladders` key only earns one deprecation warning.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_crunch
import published_source

CRUNCH = {"desk_reports_auto": False}
RETIRED = {"seat_ladders": {"helpers": {"preferred": ["deprecated-file-rung"]}}}
PAGE = {
    "boom_answerers": {"preferred": ["opus55-xhigh"], "acceptable": [], "last_resort": ["sol61-xhigh"]},
    "boom_gatherers": {"preferred": ["grok47sub-xhigh"], "acceptable": ["glm54sub-max"],
                       "company_facing": {"preferred": ["grok47sub-xhigh"], "acceptable": ["haiku55-xhigh"]}},
    "helpers": {"preferred": ["ds41go-flash"]},
}
OVERLAY = {
    "boom_answerers": {"preferred": ["sol61-xhigh"]},
    "boom_gatherers": {"preferred": ["glm54sub-max"],
                       "acceptable": ["ds41opendesign-flash", "ds41go-flash"]},
}


def seed_boom_overlay(ladders, *, scope_kind="crunch_overlay", scope_key="boom", rungs=None):
    """Write the boom's typed crunch overlay into this test's own engine store."""
    from engine.alloc import Allocator
    from engine.store import Store

    store = Store.open()
    try:
        writer = Allocator(store)
        for name, tiers in ladders.items():
            ladder_id = f"{scope_kind}:{scope_key}:{name}"
            rows = []
            if rungs is not None:
                rows = rungs(name)
            else:
                for tier, seats in tiers.items():
                    listed = [seats] if isinstance(seats, str) else list(seats)
                    rows += [{"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": seat}
                             for ordinal, seat in enumerate(listed)]
            writer.create_ladder(row={"ladder_id": ladder_id, "scope_kind": scope_kind, "scope_key": scope_key,
                                      "ladder_name": name, "roles_json": ["implementer"], "enabled": 1,
                                      "no_chinese": 0, "source": "dan", "updated_by": "fixture"}, rungs=rows)
    finally:
        store.close()


def test_policy_reads_the_published_file_and_an_absent_unreadable_or_malformed_one_is_empty(tmp_path, monkeypatch):
    """The file is read from the newest published main; nothing that can go wrong with it is ever a refusal."""
    monkeypatch.setattr(published_source, "latest_published_root", lambda origin: tmp_path)
    monkeypatch.setattr(claude_crunch, "_read", claude_crunch._published)   # the suite's own switch is off
    assert claude_crunch.policy() == {}
    path = tmp_path / claude_crunch.FILE
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(CRUNCH), encoding="utf-8")
    assert claude_crunch.policy() == CRUNCH
    path.write_text("not json", encoding="utf-8")
    assert claude_crunch.policy() == {}
    path.write_text("[1, 2]", encoding="utf-8")
    assert claude_crunch.policy() == {}
    path.unlink()

    def lost(origin):
        raise OSError("no published tree")
    monkeypatch.setattr(published_source, "latest_published_root", lost)
    assert claude_crunch.policy() == {} and claude_crunch.desk_reports_auto() is True


def test_the_typed_boom_overlay_replaces_a_named_ladder_whole_and_keeps_its_company_facing_order():
    seed_boom_overlay(OVERLAY)
    out = claude_crunch.ladders(PAGE)
    # The page's Opus rung is gone with its tiers; an absent tier is empty.
    assert out["boom_answerers"] == {"preferred": ["sol61-xhigh"], "acceptable": [], "last_resort": []}
    assert out["boom_gatherers"] == {
        "company_facing": {"preferred": ["grok47sub-xhigh"], "acceptable": ["haiku55-xhigh"]},
        "preferred": ["glm54sub-max"], "acceptable": ["ds41opendesign-flash", "ds41go-flash"], "last_resort": []}
    assert out["helpers"] == PAGE["helpers"]                     # a ladder it does not name is as read
    assert PAGE["boom_answerers"]["preferred"] == ["opus55-xhigh"]   # the page as read is not touched


def test_no_typed_overlay_leaves_every_ladder_as_read(monkeypatch):
    monkeypatch.setattr(claude_crunch, "_read", lambda: {})
    assert claude_crunch.ladders(PAGE) == PAGE and claude_crunch.ladders(None) == {}
    # A global ladder alone is not a crunch overlay: the ordinary ladders are already the page's own authority.
    seed_boom_overlay({"helpers": {"preferred": ["sol61-xhigh"]}}, scope_kind="global", scope_key="*")
    assert claude_crunch.ladders(PAGE) == PAGE


def test_a_retired_file_seat_ladders_is_one_deprecation_and_is_never_applied(capsys, monkeypatch):
    import claude_crunch as crunch
    seed_boom_overlay(OVERLAY)
    monkeypatch.setattr(crunch, "_read", lambda: RETIRED)
    out = crunch.ladders(PAGE)
    warning = capsys.readouterr().err.lower()
    assert "seat_ladders" in warning and "deprecated" in warning
    assert "deprecated-file-rung" not in json.dumps(out)
    assert out["boom_answerers"]["preferred"] == ["sol61-xhigh"]


def test_the_source_names_the_typed_overlay_scope():
    assert claude_crunch.source("[ap:UM3CSW]") == "[ap:UM3CSW]"      # no overlay row, no crunch in force
    assert claude_crunch.source(None) is None
    seed_boom_overlay(OVERLAY)
    assert claude_crunch.source("[ap:UM3CSW]") == "[ap:UM3CSW] · crunch_overlay:boom"
    assert claude_crunch.source(None) == "engine.sqlite3 · crunch_overlay:boom"


def test_desk_reports_pause_only_on_a_json_false(monkeypatch):
    assert claude_crunch.desk_reports_auto() is True
    for value in (False,):
        monkeypatch.setattr(claude_crunch, "_read", lambda value=value: {"desk_reports_auto": value})
        assert claude_crunch.desk_reports_auto() is False
    for value in (True, 0, None, "false", "no"):
        monkeypatch.setattr(claude_crunch, "_read", lambda value=value: {"desk_reports_auto": value})
        assert claude_crunch.desk_reports_auto() is True


def test_committed_crunch_file_keeps_sol_first_and_adds_neon_on_both_boom_ladders(monkeypatch):
    committed = json.loads((Path(__file__).resolve().parents[1] / claude_crunch.FILE).read_text(encoding="utf-8"))
    monkeypatch.setattr(claude_crunch, "_read", lambda: committed)
    out = claude_crunch.ladders(PAGE)
    assert out["boom_answerers"] == {"preferred": ["sol61-xhigh"], "acceptable": ["neon-xhigh"], "last_resort": []}
    assert out["boom_gatherers"]["preferred"] == ["glm54sub-max"]
    assert out["boom_gatherers"]["acceptable"] == [
        "ds41opendesign-flash", "ds41ollama-flash", "ds41cmdcode-flash", "ds41go-flash"]
    assert out["boom_gatherers"]["last_resort"] == ["neon-xhigh"]
    assert out["boom_gatherers"]["company_facing"] == PAGE["boom_gatherers"]["company_facing"]
