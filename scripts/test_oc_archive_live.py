"""Complete tab-free scry transport and pure inventory decoding through injected clients only."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest
import oc_archive_cut as A
import oc_archive_inventory as I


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


class FakeWF:
    """Injected scry client recording transport parameters and writing the file-route terrain."""

    def __init__(self, reply, terrain=None):
        self.reply = reply
        self.terrain = terrain
        self.calls = []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, dict(params)))
        assert (family, verb) == ("node", "scry")
        assert params["root_handle"] == "[ap:ROOT]"
        assert params["allow_anchor_dock"] is True
        if "output_file" in params:
            assert self.terrain is not None
            assert params["size_limit"] == sys.maxsize
            assert "depth" not in params
            Path(params["output_file"]).write_text(json.dumps(self.terrain))
            return json.dumps(self.reply)
        assert "depth" not in params
        assert params["size_limit"] == 0
        return json.dumps(self.reply)


def test_scry_source_inband_and_file_transports(tmp_path):
    reply = body()
    wf = FakeWF(reply)
    got, terrain, output = asyncio.run(A.scry_source(wf, "[ap:ROOT]", read_route="inband", scry_dir=tmp_path / "scry"))
    assert got == reply and terrain is None and output is None
    assert len(wf.calls) == 1

    terrain = {"export_root_id": "root", "export_root_name": "[ap:ROOT] program", "export_root_note": None,
               "nodes": reply["children"], "export_root_children_status": "complete",
               "original_ids_seen": ["root", "state", "done"]}
    file_reply = {"success": True, "mode": "file", "node_count": 3}
    wf = FakeWF(file_reply, terrain)
    got, got_terrain, output = asyncio.run(A.scry_source(wf, "[ap:ROOT]", read_route="file", scry_dir=tmp_path / "scry"))
    assert got == file_reply and got_terrain == terrain and output is None
    assert not any((tmp_path / "scry").iterdir())           # its own temporary run directory was removed


@pytest.mark.parametrize("damage",["truncated","root_truncated","count","duplicate","missing_note","root_note","invalid_note","missing_status","missing_children","parent"])
def test_incomplete_scry_is_refused_by_inventory(damage):
    reply = body()
    if damage == "truncated":
        reply["children"][1].update(note=None,children_status="truncated_by_max_nodes")
    elif damage == "root_truncated":
        reply["root"]["note"] = None
        reply["export_root_children_status"] = "truncated_by_depth"
    elif damage == "count": reply["node_count"] += 1
    elif damage == "duplicate": reply["children"].append(deepcopy(reply["children"][-1])); reply["node_count"] += 1
    elif damage == "missing_note": del reply["children"][-1]["note"]
    elif damage == "root_note": del reply["root"]["note"]
    elif damage == "invalid_note": reply["children"][-1]["note"] = {"unread":True}
    elif damage == "missing_status": del reply["export_root_children_status"]
    elif damage == "missing_children": del reply["children"][-1]["children"]
    elif damage == "parent": reply["children"][-1]["parent_id"] = "elsewhere"
    with pytest.raises(I.InventoryIncomplete) as raised:
        I.inventory_from_scry(reply)
    assert "inventory_incomplete" in str(raised.value)


@pytest.mark.parametrize("route",["file","inband"])
def test_complete_scry_null_notes_are_empty_in_both_transports(route):
    leaf = {**child("leaf","A record","Keep the whole record: café 🧭."),"parent_id":"folder"}
    folder = {"id":"folder","name":"📁 Unit W3-U7","note":None,"parent_id":"root","children":[leaf],"children_status":"complete"}
    terrain = {"export_root_id":"root","export_root_name":"program","export_root_note":None,"nodes":[folder],
               "export_root_children_status":"complete","original_ids_seen":["root","folder","leaf"]}
    reply = ({"mode":"file","node_count":3} if route == "file" else
             {"root":{"id":"root","name":"program","note":None},"children":[folder],
              "node_count":3,"export_root_children_status":"complete"})
    before = deepcopy((reply,terrain))
    inventory = I.inventory_from_scry(reply,terrain=terrain)
    assert [row["id"] for row in inventory["rows"]] == ["root","folder","leaf"]
    assert [row["note"] for row in inventory["rows"]] == ["","",leaf["note"]]
    assert [record["note"] for record in inventory["records"]] == ["","",leaf["note"]]
    assert inventory["rows"][1]["self_bytes"] == len(folder["name"].encode("utf-8"))
    assert inventory["rows"][2]["parent_id"] == "folder"
    assert (reply,terrain) == before


def test_file_original_ids_and_complete_status_are_checked():
    terrain = {"export_root_id":"root","export_root_name":"program","export_root_note":"","nodes":[],
               "export_root_children_status":"complete","original_ids_seen":["root","missing"]}
    with pytest.raises(I.InventoryIncomplete,match="original_ids_seen"):
        I.inventory_from_scry({"mode":"file","node_count":1},terrain=terrain)
