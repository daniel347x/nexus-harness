"""Cut-owned artifact lifecycle, with four-file scry and exact keystone fakes."""
import asyncio
import json
from copy import deepcopy
from pathlib import Path
import shutil

import pytest

import oc_archive_cut as A

IDS = {key:f"{n:08x}-1111-4111-8111-111111111111" for n,key in enumerate(
    ("parent","root","state","wave","one","final1","edit1","two","final2","edit2","dock","history"),1)}


def records():
    """A complete program subtree beneath IDS['root']: a state record, two waves with their children, a Dock."""
    def row(key,parent,note=""):
        return {"id":IDS[key],"name":f"[ap:{key.upper()}] {key}","parent_id":IDS.get(parent),"note":note,
                "createdAt":1,"modifiedAt":1,"completed":False}
    rows = [row("parent",None),row("root","parent"),row("state","root"),row("wave","root")]
    for n,key in enumerate(("one","two"),1):
        rows.extend([row(key,"wave"),row(f"final{n}",key),row(f"edit{n}",key)])
    rows.append(row("dock","parent"))
    return rows


class Fake:
    """The file-scry daemon: an in-memory tree answered through node.scry/ancestors/move only."""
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


class ReadAborted(BaseException):
    pass


class Files(Fake):
    def __init__(self, directory):
        super().__init__()
        self.backups = directory / "nexus_backups"
        self.backups.mkdir()
        self.outputs, self.backup_files = [], []
        self.damage = None
        self.key = "normal"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def call(self, family, verb, params):
        if verb == "freeze.status":
            self.calls.append((family, verb, params))
            return json.dumps({"success": False, "operation": None,
                               "error": {"code": "unknown_operation",
                                         "message": "Unknown node operation 'freeze.status'."}})
        reply = await super().call(family, verb, params)
        if verb != "scry":
            return reply
        output = Path(params["output_file"])
        self.outputs.append(output)
        raw = output.read_bytes()
        for suffix in (".original.json", ".md", ".original.md"):
            output.with_suffix(suffix).write_bytes(raw)
        if self.damage == "transport":
            raise RuntimeError("injected transport failure")  # no reply/path exists
        if self.damage == "aborted":
            raise ReadAborted("injected BaseException")
        key = self.backups / f"owned-{len(self.outputs)}.json"
        if self.key == "outside":
            key = self.backups.parent / "outside.json"
        key.write_bytes(raw)
        self.backup_files.append(key)
        ack = json.loads(reply)
        if self.key != "missing":
            ack["keystone_backup_path"] = str(key)
        else:
            key.unlink()  # the old daemon's missing-key reply provides no owned path
        if self.damage == "inventory":
            terrain = json.loads(raw)
            terrain["export_root_children_status"] = "truncated_by_depth"
            output.write_text(json.dumps(terrain))
        elif self.damage == "json":
            output.write_text("not terrain JSON")
        elif self.damage == "jcall":
            ack.update(success=False, error="injected jcall failure")
        return json.dumps(ack)


@pytest.fixture(autouse=True)
def isolated_default(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "SCRY_DIR", tmp_path / "runs")
    monkeypatch.delenv("OC_ARCHIVE_CUT_SCRY_DIR", raising=False)
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "nexus_backups"))


def assert_clean(wf):
    assert wf.outputs
    assert not list(A.SCRY_DIR.iterdir())
    assert all(not path.parent.exists() for path in wf.outputs)
    assert all(not path.exists() for path in wf.backup_files)


async def invoke(wf):
    """The one remaining read path: one complete file-scry plus its keystone, cleaned by its own run owner."""
    return await A.read_program(wf, IDS["root"])


def test_all_read_paths_remove_four_files_and_their_exact_keystones(tmp_path, capsys):
    wf = Files(tmp_path)
    foreign = wf.backups / "another-call.json"
    foreign.write_text("not ours")
    result = asyncio.run(invoke(wf))
    assert result[0]["_read_artifact"] is None
    assert_clean(wf)
    assert foreign.read_text() == "not ours"
    out = capsys.readouterr().out
    assert "CLEANUP: removed " in out and "keystones 0 B" not in out


@pytest.mark.parametrize("damage,exception", [
    ("inventory", A.InventoryIncomplete), ("json", json.JSONDecodeError),
    ("jcall", RuntimeError), ("transport", RuntimeError), ("aborted", ReadAborted),
])
def test_failed_reads_clean_before_propagating_the_original_error(damage, exception, tmp_path):
    wf = Files(tmp_path)
    wf.damage = damage
    with pytest.raises(exception):
        asyncio.run(invoke(wf))
    assert_clean(wf)


def test_rmtree_failure_is_warned_retried_and_does_not_skip_other_reads(tmp_path, monkeypatch, capsys):
    wf = Files(tmp_path)
    real = shutil.rmtree
    failed = []
    def transient(path, *args, **kwargs):
        if Path(path).name.startswith("scry-") and not failed:
            failed.append(path)
            raise OSError("injected rmtree failure")
        return real(path, *args, **kwargs)
    monkeypatch.setattr(shutil, "rmtree", transient)
    asyncio.run(invoke(wf))
    assert failed
    assert_clean(wf)
    assert "WARN: scry cleanup failed" in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["stat", "rmtree"])
def test_cleanup_fault_never_masks_bad_terrain(fault, tmp_path, monkeypatch, capsys):
    wf = Files(tmp_path)
    wf.damage = "json"
    failed = []
    if fault == "stat":
        real = Path.stat
        def transient(path, *args, **kwargs):
            if path.name == "inventory.terrain.json" and not failed:
                failed.append(path)
                raise OSError("injected stat failure")
            return real(path, *args, **kwargs)
        monkeypatch.setattr(Path, "stat", transient)
    else:
        real = shutil.rmtree
        def transient(path, *args, **kwargs):
            if not failed:
                failed.append(path)
                raise OSError("injected rmtree failure")
            return real(path, *args, **kwargs)
        monkeypatch.setattr(shutil, "rmtree", transient)
    with pytest.raises(json.JSONDecodeError):
        asyncio.run(A.read_program(wf, IDS["root"]))
    assert failed
    assert_clean(wf)
    assert "WARN:" in capsys.readouterr().out


@pytest.mark.parametrize("key", ["missing", "outside", "failed_delete"])
def test_unavailable_keystone_cleanup_warns_without_failing_the_run(key, tmp_path, monkeypatch, capsys):
    wf = Files(tmp_path)
    wf.key = key
    monkeypatch.setattr(A, "Workflowy", lambda: wf)
    if key == "failed_delete":
        real = Path.unlink
        def denied(path, *args, **kwargs):
            if path.parent == wf.backups:
                raise PermissionError("injected keystone delete failure")
            return real(path, *args, **kwargs)
        monkeypatch.setattr(Path, "unlink", denied)
    assert A.main([IDS["root"]]) == 0
    out = capsys.readouterr().out
    assert "WARN:" in out
    assert not list(A.SCRY_DIR.iterdir())
    if key == "missing":
        assert "keystone identification: 0 new byte-identical matches; nothing deleted" in out
    else:
        assert wf.backup_files[0].exists()
        assert ("outside nexus_backups" if key == "outside" else "keystone cleanup failed") in out


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("keep", [False, True])
def test_cli_owns_one_run_directory_and_retains_only_requested_outputs(apply, keep, tmp_path, monkeypatch):
    wf = Files(tmp_path)
    monkeypatch.setattr(A, "Workflowy", lambda: wf)
    monkeypatch.setattr(A.tempfile, "gettempdir", lambda: str(tmp_path))
    plan_path, inventory_path = tmp_path / "plan.json", tmp_path / "inventory.json"
    args = [IDS["root"], "--plan-out", str(plan_path), "--inventory-out", str(inventory_path)]
    if apply:
        args.append("--apply")
    if keep:
        args.append("--keep-scry")
    assert A.main(args) == 0
    assert len({p.parent.parent for p in wf.outputs}) == 1
    assert inventory_path.exists()
    plan = json.loads(plan_path.read_text())
    if keep:
        assert Path(plan["read_artifact"]).exists()
        assert all(len(list(p.parent.iterdir())) == 4 for p in wf.outputs)
        assert all(p.exists() for p in wf.backup_files)
    else:
        assert plan["read_artifact"] is None
        assert_clean(wf)
    if apply:
        assert (tmp_path / "oc_archive_cut.lock").exists()  # flock inode stays stable


@pytest.mark.parametrize("setting", ["flag", "environment"])
def test_explicit_scry_root_selects_location_but_not_retention(setting, tmp_path, monkeypatch):
    wf = Files(tmp_path)
    monkeypatch.setattr(A, "Workflowy", lambda: wf)
    chosen = tmp_path / "chosen-root"
    args = [IDS["root"]]
    if setting == "flag":
        args += ["--scry-dir", str(chosen)]
    else:
        monkeypatch.setenv("OC_ARCHIVE_CUT_SCRY_DIR", str(chosen))
    assert A.main(args) == 0
    assert all(p.parent.parent.parent == chosen for p in wf.outputs)
    assert not list(chosen.iterdir())
    assert not A.SCRY_DIR.exists()


def test_windows_keystone_translation_targets_only_the_returned_file(monkeypatch):
    owner = A.ScryArtifacts()
    path = owner.keystone({"keystone_backup_path": r"Z:\Runtime\nexus_backups\this-read.json"})
    assert str(path) == "/mnt/z/Runtime/nexus_backups/this-read.json"
    removed = []
    monkeypatch.setattr(Path, "unlink", lambda path: removed.append(path))
    owner.remove_keystone(path)
    assert removed == [path]


def test_keystone_leaf_symlink_does_not_authorize_deleting_its_target(tmp_path):
    backups = tmp_path / "nexus_backups"
    backups.mkdir()
    target = backups / "another-call.json"
    target.write_text("another caller's file")
    link = backups / "this-read.json"
    link.symlink_to(target)
    owner = A.ScryArtifacts()
    owner.remove_keystone(owner.keystone({"keystone_backup_path": str(link)}))
    assert not link.exists()
    assert target.read_text() == "another caller's file"
