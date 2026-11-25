"""Real file-scry readers with injected calls only; no live apply or read."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import re

import pytest
import yaml

import oc_archive_cut as A


@pytest.fixture(autouse=True)
def isolated_keystones(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "nexus_backups"))


IDS = {key:f"{n:08x}-1111-4111-8111-111111111111" for n,key in enumerate(
    ("parent","root","state","wave","one","final1","edit1","two","final2","edit2","dock","history"),1)}


def state_note(**changes):
    state = {"version":1,"active_scopes":[],"keep_writable":{"written":1,"nodes":[]},"in_flight":[]}
    state.update(changes)
    return "```yaml\n"+yaml.safe_dump({"conductor_state":state})+"```"


def records():
    def row(key,parent,note="",time=1):
        title = "⚙️ ConductorState · v1" if key == "state" else key  # MasterSpec §9.2: the live state is titled so
        return {"id":IDS[key],"name":f"[ap:{key.upper()}] {title}","parent_id":IDS.get(parent),"note":note,
                "createdAt":1,"modifiedAt":time,"completed":False}
    rows = [row("parent",None),row("root","parent"),row("state","root",state_note()),row("wave","root")]
    for n,key in enumerate(("one","two"),1):
        final = "```yaml\ngate_record:\n  artifact: Consolidation\n  kind: FINAL\n  status: accepted\n  covers: {scope: '[ap:"+key.upper()+"]'}\n```"
        rows.extend([row(key,"wave"),row(f"final{n}",key,final,10),row(f"edit{n}",key,"unclosed work",2)])
    rows.append(row("dock","parent"))
    return rows


class Fake:
    def __init__(self):
        self.rows = {r["id"]:r for r in records()}
        self.calls, self.moves = [], []
        self.after_first = None
        self.fail_second = False

    def resolve(self,handle):
        ids = [i for key,i in IDS.items() if handle in (i,f"[ap:{key.upper()}]")]
        assert len(ids) == 1, handle
        return ids[0]

    def subtree(self,identifier):
        result = [identifier]
        for r in self.rows.values():
            if r.get("parent_id") == identifier:
                result.extend(self.subtree(r["id"]))
        return result

    async def read_note(self,handle):
        r = self.rows[self.resolve(handle)]
        if self.resolve(handle)==IDS["history"] and hasattr(self,"external_live_note"):
            return r["name"],self.external_live_note
        return r["name"],r["note"]

    async def call(self,family,verb,params):
        self.calls.append((family,verb,deepcopy(params)))
        if verb == "ancestors":
            assert family == "node" and params["markers"] is False and params["metrics"] is False
            chain,identifier = [],self.resolve(params["node_handle"])
            while identifier in self.rows:
                r=self.rows[identifier]
                # Real markers-off ancestry has NO timestamps or note.
                chain.insert(0,{k:r[k] for k in ("id","name","parent_id")})
                identifier=r.get("parent_id")
            return json.dumps({"success":True,"rows":chain})
        if verb == "scry":
            assert family == "node" and params["allow_anchor_dock"] is True and params["size_limit"] > len(self.rows)
            identifier=self.resolve(params["root_handle"])
            selected=self.subtree(identifier)
            depth=params.get("depth")
            def tree(i,level):
                r=deepcopy(self.rows[i]);children=[c["id"] for c in self.rows.values() if c.get("parent_id")==i]
                limited=depth is not None and level>=depth and bool(children)
                r.update(children=[] if limited else [tree(c,level+1) for c in children],
                         children_status="truncated_by_depth" if limited else "complete")
                return r
            root=self.rows[identifier]
            terrain={"export_root_id":identifier,"export_root_name":root["name"],"export_root_note":root["note"],
                     "nodes":[tree(c["id"],1) for c in self.rows.values() if c.get("parent_id")==identifier],
                     "export_root_children_status":"complete","original_ids_seen":selected}
            Path(params["output_file"]).write_text(json.dumps(terrain))
            return json.dumps({"success":True,"mode":"file","node_count":len(selected)})
        if verb == "search":
            assert family=="node" and params["include_completed"] is True
            hits=[r for i in self.subtree(self.resolve(params["root_handle"])) if
                  re.search(params["query"],(r:=self.rows[i])["note"],re.M)]
            return "\n\n".join(f'Matched 1 lines in {r["id"]} "{r["name"]}":\n1 | conductor_state:' for r in hits)+"\nPagination: offset=0; returned_matches=1; returned_occurrences=1; has_more=false; next_offset=null."
        if verb == "dock.peek":
            return json.dumps({"success":True,"rows":[{"uuid":IDS["dock"],"name":"root · earlier record, cut at -000","ap_id":"[ap:DOCK]"}]})
        assert (family,verb)==("node","move")
        if self.fail_second and self.moves:
            raise RuntimeError("lost move acknowledgement")
        identifier=params["node_handle"]
        self.moves.append(identifier)
        self.rows[identifier]["parent_id"]=params["parent_handle"]
        if len(self.moves)==1 and self.after_first:
            self.after_first(self)
        return json.dumps({"success":True})


async def planned(wf,tmp_path):
    root,parent,rows,interface,state=await A.read_program(wf,IDS["root"],scry_dir=tmp_path)
    return root,parent,A.plan_cut(root,rows,interface,state)


def change(wf,kind):
    state={}
    if kind=="keep":state={"keep_writable":{"written":2,"nodes":["[ap:TWO]"]}}
    elif kind in ("writer","resolved","flight_dict"):
        row={"socket":"[ap:TWO]","status":"resolved (accepted)" if kind=="resolved" else "partial","role":"prose [ap:ONE]"}
        state={"in_flight":row if kind=="flight_dict" else [row]}
    elif kind=="scope":state={"active_scopes":["[ap:TWO]"]}
    elif kind=="subtree":state={"active_scopes":["subtree([ap:WAVE])"]}
    elif kind=="enclosing":state={"active_scopes":["[ap:WAVE]"]}
    elif kind=="moved":wf.rows[IDS["two"]]["parent_id"]=IDS["parent"]
    elif kind=="root_edit":wf.rows[IDS["two"]]["modifiedAt"]=20
    elif kind=="descendant_edit":wf.rows[IDS["edit2"]]["modifiedAt"]=20
    elif kind=="lineage_edit":wf.rows[IDS["final2"]]["modifiedAt"]=20
    elif kind=="missing_timestamp":
        wf.rows[IDS["two"]].pop("modifiedAt");wf.rows[IDS["two"]].pop("createdAt")
    elif kind=="malformed":wf.rows[IDS["state"]]["note"]="```yaml\nconductor_state: [broken\n```";return
    elif kind in ("history","history_external"):
        state={"keep_writable":None,"pruned_934":"moved to [ap:HISTORY]"}
        wf.rows[IDS["history"]]={"id":IDS["history"],"parent_id":IDS["parent" if kind=="history_external" else "wave"],"name":"[ap:HISTORY] arbitrary title",
            "note":"```yaml\nconductor_state_v933_pruned:\n  keep_writable_077: {written: 2, nodes: ['[ap:TWO]']}\n```","createdAt":1,"modifiedAt":2}
        if kind=="history_external":
            wf.external_live_note=wf.rows[IDS["history"]]["note"]
            wf.rows[IDS["history"]]["note"]="```yaml\nconductor_state_v933_pruned:\n  keep_writable_077: {written: 1, nodes: []}\n```"
    wf.rows[IDS["state"]]["note"]=state_note(**state)


@pytest.mark.parametrize("kind,allowed",[(k,False) for k in ("keep","writer","scope","subtree","moved","root_edit","descendant_edit","lineage_edit","missing_timestamp","malformed","history","history_external","flight_dict")]+[(k,True) for k in ("resolved","enclosing","unchanged")])
def test_narrow_contains_full_keeps_with_real_file_readers(kind,allowed,tmp_path):
    async def run():
        wf=Fake();root,_,plan=await planned(wf,tmp_path/"initial")
        entry=next(e for e in plan["program"] if e["row"]["id"]==IDS["two"])
        change(wf,kind)
        start=len(wf.calls)
        proof=await A.read_move_evidence(wf,root,entry,scry_dir=tmp_path/"narrow")
        narrow_calls=wf.calls[start:]
        assert proof["eligible"] is allowed,proof
        assert proof["artifact_bytes"]>=0 and proof["read_seconds"]>=0
        assert not any(p.name.startswith("scry-") for p in (tmp_path/"narrow").glob("*"))
        assert not any(v in ("dock.peek","config.get") for _,v,_ in narrow_calls)
        assert all(p["markers"] is False and p["metrics"] is False for _,v,p in narrow_calls if v=="ancestors")
        assert not any(v=="scry" and p["root_handle"]==IDS["root"] and "depth" not in p for _,v,p in narrow_calls)
        current_root,_,rows,interface,state=await A.read_program(wf,IDS["root"],scry_dir=tmp_path/"full")
        full=A.plan_cut(current_root,rows,interface,state)
        full_moves={i for e in full["program"]+full["working"] for i in e["member_ids"]}
        if IDS["two"] not in full_moves:
            assert not proof["eligible"],"narrow must keep every target a full recheck keeps"
        if kind=="resolved":assert IDS["two"] in full_moves
    asyncio.run(run())


def test_apply_uses_candidate_scoped_reads_and_rechecks_between_confirmed_moves(tmp_path,monkeypatch,capsys):
    monkeypatch.setattr(A,"SCRY_DIR",tmp_path)
    async def run():
        wf=Fake();root,parent,plan=await planned(wf,tmp_path)
        wf.after_first=lambda w:change(w,"keep")
        await A.apply_cut(wf,root,parent,plan)
        assert wf.moves==[IDS["one"]]
        assert len([p for _,v,p in wf.calls if v=="scry" and p["root_handle"]==IDS["root"] and "depth" not in p])==1
        assert not any(v in ("edit","export","delete","cache.refresh","config.get") for _,v,_ in wf.calls)
    asyncio.run(run())
    out=capsys.readouterr().out
    assert "KEPT NOW" in out and "1 subtrees moved" in out and '"route": "narrow-file"' in out


def test_lost_ack_stops_with_only_confirmed_moves_and_existing_dock(tmp_path,monkeypatch,capsys):
    monkeypatch.setattr(A,"SCRY_DIR",tmp_path)
    async def run():
        wf=Fake();root,parent,plan=await planned(wf,tmp_path);wf.fail_second=True
        with pytest.raises(RuntimeError,match="lost move acknowledgement"):
            await A.apply_cut(wf,root,parent,plan)
        assert wf.moves==[IDS["one"]]
        assert not any(v in ("dock.create","point.assign_id","edit","export","delete") for _,v,_ in wf.calls)
    asyncio.run(run())
    assert "STOPPED: 1 confirmed moves" in capsys.readouterr().err


def test_role_search_pages_to_end_and_rejects_missing_footer():
    class Pages:
        def __init__(self,bad=False):self.offsets=[];self.bad=bad
        async def call(self,f,v,p):
            self.offsets.append(p["offset"])
            if self.bad:return "no pagination evidence"
            row=f'Matched 1 lines in {IDS["history"]} "[ap:HISTORY] arbitrary":\n1 | conductor_state_v933_pruned:'
            return row+("\nPagination: has_more=true; next_offset=200" if not p["offset"] else "\nPagination: has_more=false; next_offset=null")
    wf=Pages();assert len(asyncio.run(A.state_role_matches(wf,IDS["root"])))==1
    assert wf.offsets==[0,200]
    with pytest.raises(A.InventoryIncomplete,match="role-search report"):
        asyncio.run(A.state_role_matches(Pages(True),IDS["root"]))


def test_complete_projected_candidates_reuse_root_read_but_keep_root_timestamp_edit(tmp_path):
    async def run():
        wf=Fake()
        for key in ("one","two"):
            wf.rows[IDS[key]]["parent_id"]=IDS["root"]
        root,_,plan=await planned(wf,tmp_path/"initial")
        entry=next(e for e in plan["program"] if e["row"]["id"]==IDS["two"])
        for edited in (False,True):
            if edited:change(wf,"root_edit")
            start=len(wf.calls)
            proof=await A.read_move_evidence(wf,root,entry,scry_dir=tmp_path/"narrow")
            assert proof["eligible"] is not edited
            scries=[p for _,v,p in wf.calls[start:] if v=="scry"]
            assert len(scries)==1 and scries[0]["root_handle"]==IDS["root"] and scries[0]["depth"]==2
    asyncio.run(run())
