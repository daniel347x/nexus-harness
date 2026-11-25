"""Complete tab-free scry transport through injected clients only."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest
import oc_archive_cut as A
import oc_archive_inventory as I


@pytest.fixture(autouse=True)
def isolated_keystones(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "nexus_backups"))


def child(identifier, name, note="", priority=0, completed=False):
    return {"id":identifier,"parent_id":"root","name":name,"note":note,"priority":priority,
            "createdAt":1,"modifiedAt":2,"completed":completed,"children":[],"children_status":"complete"}


def body():
    state = "```yaml\nconductor_state:\n  version: 1\n  active_scopes: []\n  keep_writable: {written: 1, nodes: []}\n```"
    # MasterSpec §9.2: the root's state pointer names the live state, whatever its title.
    pointer = "```yaml\nprogram_interface:\n  state: \"[ap:STATE1]\"\n```"
    return {"success":True,"root":{"id":"root","parent_id":"parent","name":"[ap:ROOT] program","note":pointer},
            "children":[child("state","[ap:STATE1] unrelated title",state),child("done","[ap:DONE] socket","## Result\ndone",1,True)],
            "node_count":3,"export_root_children_status":"complete","preview_tree":[{"note":None,"children_status":"truncated_by_max_nodes"}]}


class Fake:
    def __init__(self, reply=None):
        self.reply, self.calls = deepcopy(reply or body()), []

    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass

    async def read_note(self, handle):
        raise AssertionError("unexpected per-node note read")

    async def call(self,family,verb,params):
        self.calls.append((family,verb,params))
        if verb == "scry":
            assert family == "node" and params["allow_anchor_dock"] is True and "depth" not in params
            if "output_file" in params:
                assert params["size_limit"] > self.reply["node_count"]
                terrain = {"export_root_id":self.reply["root"]["id"],"export_root_name":self.reply["root"]["name"],
                           "export_root_note":self.reply["root"]["note"],"nodes":self.reply["children"],
                           "export_root_children_status":self.reply["export_root_children_status"],
                           "original_ids_seen":["root","state","done"]}
                Path(params["output_file"]).write_text(json.dumps(terrain))
                return json.dumps({"success":True,"mode":"file","node_count":self.reply["node_count"],"terrain_file":params["output_file"]})
            assert params["size_limit"] == 0
            return json.dumps(self.reply)
        assert (family,verb) == ("node","ancestors")
        assert params["markers"] is False and params["metrics"] is False
        return json.dumps({"success":True,"rows":[{"id":"parent","name":"Session"},{"id":"root","parent_id":"parent","name":"program"}]})


@pytest.mark.parametrize("route",["file","inband"])
def test_complete_live_rows_equal_snapshot_and_root_metadata_stays_unknown(route,tmp_path):
    wf = Fake()
    root,parent,rows,interface,state = asyncio.run(A.read_program(wf,"[ap:ROOT]",read_route=route,scry_dir=tmp_path))
    assert state["version"] == 1 and parent["id"] == "parent"
    assert [r["id"] for r in rows] == ["root","state","done"]
    assert rows[-1]["completed"] and rows[-1]["sibling_order"] == 1
    assert all(root[k] is None for k in ("created_at","modified_at","completed","priority"))
    assert root["parent_id"] == "parent"
    live = A.plan_cut(root,rows,interface,state)
    snapshot = {"nodes_export":{"nodes":root["_snapshot_records"]}}
    offline = A.plan_from_snapshot(snapshot,"[ap:ROOT]",I.DOCK_TAGS)
    for key in ("summary","scope_key","scope_value","closures"):
        assert live[key] == offline[key]
    assert [e["member_ids"] for e in live["program"]] == [["done"]]
    assert "root" not in {e["row"]["id"] for e in live["program"]}
    assert len(wf.calls) == 2


@pytest.mark.parametrize("damage",["truncated","count","duplicate","none_note","root_note","missing_status","missing_children","parent"])
def test_incomplete_scry_never_reaches_planner(damage,monkeypatch,capsys):
    reply = body()
    if damage == "truncated": reply["children"][1]["children_status"] = "truncated_by_max_nodes"
    elif damage == "count": reply["node_count"] += 1
    elif damage == "duplicate": reply["children"].append(deepcopy(reply["children"][-1])); reply["node_count"] += 1
    elif damage == "none_note": reply["children"][-1]["note"] = None
    elif damage == "root_note": reply["root"]["note"] = None
    elif damage == "missing_status": del reply["export_root_children_status"]
    elif damage == "missing_children": del reply["children"][-1]["children"]
    elif damage == "parent": reply["children"][-1]["parent_id"] = "elsewhere"
    monkeypatch.setattr(A,"Workflowy",lambda:Fake(reply))
    monkeypatch.setattr(A,"plan_cut",lambda *args,**kwargs:pytest.fail("partial inventory was planned"))
    assert A.main(["[ap:ROOT]","--read-route","inband"]) == 1
    assert "inventory_incomplete" in capsys.readouterr().err


def test_file_terrain_null_note_is_an_empty_note():
    folder = {"id":"folder","name":"📁 Unit W3-U7","note":None,"parent_id":"root","children":[],"children_status":"complete"}
    terrain = {"export_root_id":"root","export_root_name":"program","export_root_note":None,"nodes":[folder],
               "export_root_children_status":"complete","original_ids_seen":["root","folder"]}
    inventory = I.inventory_from_scry({"mode":"file","node_count":2},terrain=terrain)
    assert [row["note"] for row in inventory["rows"]] == ["",""]


def test_file_original_ids_and_complete_status_are_checked():
    terrain = {"export_root_id":"root","export_root_name":"program","export_root_note":"","nodes":[],
               "export_root_children_status":"complete","original_ids_seen":["root","missing"]}
    with pytest.raises(I.InventoryIncomplete,match="original_ids_seen"):
        I.inventory_from_scry({"mode":"file","node_count":1},terrain=terrain)


@pytest.mark.parametrize("malformed_live",[False,True])
def test_external_q3_reads_only_locator_candidates_and_uses_note_role(malformed_live):
    reply = body()
    reply["children"][0]["note"] = "```yaml\nconductor_state:\n  active_scopes_127: '[ap:DONE]'\n  pruned_934: 'moved to [ap:HISTORY]'\n  in_flight: [{socket: '[ap:DONE]', role: 'archived [ap:DECOY]'}]\n" + ("  keep_writable: null\n" if malformed_live else "") + "```"
    class History(Fake):
        async def read_note(self,handle):
            assert handle == "[ap:HISTORY]"
            return "arbitrary title","```yaml\nconductor_state_v933_pruned:\n  keep_writable_077: {written: 1, nodes: ['[ap:DONE]']}\n```"
        async def call(self,family,verb,params):
            if verb == "ancestors" and params["node_handle"] == "[ap:HISTORY]":
                assert params["markers"] is False
                return json.dumps({"success":True,"rows":[{"id":"outside"},{"id":"history","name":"[ap:HISTORY] storage","parent_id":"outside"}]})
            return await super().call(family,verb,params)
    root,_,rows,_,state = asyncio.run(A.read_program(History(reply),"[ap:ROOT]",read_route="inband"))
    decoded = I.decode_cut_state(state,rows)
    assert decoded["keep"]["nodes"] == ["[ap:DONE]"]
    assert decoded["state"]["active_scopes_127"] == "[ap:DONE]"
    assert rows[-1]["id"] == "history" and not rows[-1]["in_program"]
    assert len(root["_snapshot_records"]) == 4


def test_keep_list_written_time_may_carry_prose_after_its_timestamp():
    rows = [{"id":"root","name":"[ap:ROOT] program","note":"","parent_id":None},
            {"id":"page","name":"[ap:PAGE] page","note":"","parent_id":"root"}]
    state = {"keep_writable":{"written":"2026-11-19 10:03Z, C192, at U07's accepted FINAL: live pages, handles only",
                              "nodes":["[ap:PAGE] ConductorState"]}}
    decoded = I.decode_cut_state(state,rows)
    assert decoded["keep_source"] == "live" and not [w for w in decoded["warnings"] if "invalid written" in w]
    assert I.written_time("2026-11-19 10:03Z, C192") == I.unix_time("2026-11-19T10:03:00+00:00")
    assert I.written_time("2026-10-28T09:20Z") == I.unix_time("2026-10-28T09:20:00+00:00")
    with pytest.raises(ValueError):
        I.written_time("after U07, sometime")
