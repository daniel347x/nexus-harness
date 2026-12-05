"""The cut's archive step against a daemon that behaves like the real one did on November 30 (Unit S delete repair).

The earlier-record Dock [ap:OQUIUQ] was exported, checkpointed and then refused (`frozen_target`, rule
`export_mismatch`): the daemon's cache keeps a moved node's former priority until a full refresh
(`_apply_move_to_nodes_export_cache` changes only its parent), the export was taken from that cache before the
archive step's refresh, and §4.7's fingerprint includes child order, so the file never matched the live Dock.

`SimDaemon` keeps Workflowy's own tree and the daemon's cache apart and models exactly that: a move changes the
moved node's parent in the cache and keeps its old priority until `system.cache.refresh`; `node.export` writes the
cache's subtree; `node.delete` deletes frozen material only when `verified_export`'s fingerprint (children ordered
by priority, then id) equals the live cache's, and otherwise refuses with nothing deleted. The companion's real
export_pending, check_frozen and archive_delete run against it; nothing is mocked between them.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

import oc_archive_cut as A
import oc_archive_daily as D
import oc_export as E
import oc_freeze as F

FILE = "E:\\lib\\workflowy\\prog-ROOT-earlier-record-003.json"
RETRY = "E:\\lib\\workflowy\\prog-ROOT-earlier-record-003-retry-1.json"
TAGS = re.compile(r"(?:\s+#[\w-]+)+\s*$")


def base(name):
    return " ".join(TAGS.sub("", html.unescape(name or "")).split())


def fingerprint(root, nodes):
    """§4.7 in substance: document order; each node's id, name without trailing tags, note and child order."""
    children = {}
    for uid, record in nodes.items():
        children.setdefault(record.get("parent_id"), []).append(uid)
    entries, stack = [], [root]
    while stack:
        uid = stack.pop()
        kids = sorted(children.get(uid, []), key=lambda c: (nodes[c].get("priority", 0), c))
        entries.append({"id": uid, "name": base(nodes[uid]["name"]), "note": nodes[uid].get("note", ""),
                        "children": kids})
        stack.extend(reversed(kids))
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest(), len(entries)


def subtree(root, nodes):
    out, stack = {}, [root]
    while stack:
        uid = stack.pop()
        out[uid] = nodes[uid]
        stack.extend(c for c, r in nodes.items() if r.get("parent_id") == uid)
    return out


class SimDaemon:
    """Workflowy (`truth`) and the daemon's cache (`cache`), the freeze register's fingerprints, and the calls."""

    def __init__(self, library):
        self.library, self.truth, self.calls, self.registered, self.refreshes = library, {}, [], {}, []
        self.cache = {}
        self.on_export = None

    def add(self, uid, name, parent, note=""):
        priority = 100 * (1 + sum(1 for r in self.truth.values() if r.get("parent_id") == parent))
        self.truth[uid] = {"name": name, "note": note, "parent_id": parent, "priority": priority}
        self.cache[uid] = dict(self.truth[uid])  # a create's reply carries its real priority

    def move(self, uid, parent):
        """node.move to the bottom: Workflowy's real position; the cache only learns the new parent."""
        siblings = [r for k, r in self.truth.items() if r.get("parent_id") == parent and k != uid]
        self.truth[uid] = {**self.truth[uid], "parent_id": parent, "priority": 100 * (1 + len(siblings))}
        self.cache[uid] = {**self.cache[uid], "parent_id": parent}  # the former priority stays until a refresh

    def freeze(self, uid):
        self.registered[uid] = fingerprint(uid, subtree(uid, self.truth))[0]

    def local(self, file):
        return self.library / Path(str(file).replace("\\", "/")).name

    def frozen_in(self, uid):
        chain, node = [], uid
        while node in self.cache:
            chain.append(node)
            node = self.cache[node].get("parent_id")
        return any("#frozen" in self.cache[n]["name"] for n in [*chain, *subtree(uid, self.cache)])

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        if verb == "cache.refresh":
            result = self.refreshes.pop(0) if self.refreshes else {"success": True, "deduplicated": False}
            if result.get("success") and not result.get("deduplicated"):
                self.cache = copy.deepcopy(self.truth)
            return json.dumps(result)
        if verb == "export":
            records = [{"id": uid, **record} for uid, record in subtree(params["node_handle"], self.cache).items()]
            local = self.local(params["output_file"])
            local.write_text(json.dumps({"archive": {"name": params.get("archive_name")}, "nodes": records}))
            if self.on_export:
                self.on_export()
            return json.dumps({"success": True, "verified": True, "node_count": len(records),
                               "bytes_written": local.stat().st_size, "node_id": params["node_handle"]})
        if verb == "freeze.verify":
            results = []
            for handle in params["handles"]:
                live = fingerprint(handle, subtree(handle, self.cache))[0] if handle in self.cache else None
                answer = ("unknown" if handle not in self.registered or live is None
                          else "equal" if live == self.registered[handle] else "changed")
                results.append({"handle": handle, "root": handle, "answer": answer})
            return json.dumps({"success": True, "results": results})
        if verb == "delete":
            return json.dumps(self.delete(params))
        if verb == "archives.list":
            names = sorted(p.name for p in self.library.glob("*.json"))
            if (params or {}).get("detail") == "full":
                return json.dumps({"success": True, "files": [{"file": n, "state": "dormant"} for n in names]})
            return "📦 Archive folder\n" + "\n".join(f"{n} · dormant · dormant · name: x" for n in names)
        raise AssertionError(verb)

    def delete(self, params):
        node, export = params["node_handle"], params.get("verified_export")
        if self.frozen_in(node):
            if not export:
                return {"success": False, "error": {"code": "frozen_target", "extra": {"rule": "delete_frozen"},
                                                    "message": f"node.delete: {node} holds a frozen page. A frozen page "
                                                               "is deleted only by the archive step. Nothing was written."}}
            try:
                records = {r["id"]: r for r in json.loads(self.local(export).read_text())["nodes"]}
            except (OSError, ValueError, KeyError, TypeError) as error:
                return {"success": False, "error": {"code": "operation_failed",
                                                    "message": f"verified_export {export}: {error}"}}
            if node not in records:
                return {"success": False, "error": {"code": "operation_failed", "message":
                                                    f"verified_export {export} does not hold node {node}; nothing was deleted"}}
            if fingerprint(node, records) != fingerprint(node, subtree(node, self.cache)):
                return {"success": False, "error": {
                    "code": "frozen_target", "extra": {"rule": "export_mismatch", "export": export},
                    "message": f"node.delete: {node} holds frozen material and the export {export} does not match "
                               "the live page: its fingerprint differs, so the page changed after the export. "
                               "Nothing was deleted."}}
        for uid in subtree(node, self.truth):
            self.truth.pop(uid, None)
            self.cache.pop(uid, None)
        return {"success": True, "deleted_id": node, **({"verified_export": export} if export else {})}


@pytest.fixture
def world(monkeypatch):
    """A program whose ripe frozen roots the cut just moved into its earlier-record Dock, as on November 30.

    Program-lane roots come from the root at scattered priorities; the lane's roots come from two parents at the
    same former priority. The lane is created after every program move, so Workflowy puts it last while the cache,
    holding the moved roots' former priorities, sorts it among them (on November 30: 7th of 127, really last), and
    the lane's tied roots fall back to id order instead of the order they were moved in.
    """
    library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library" / "workflowy"
    library.mkdir(parents=True)
    monkeypatch.setattr(A.oc_history_settings, "load", lambda: SimpleNamespace(library_dir=str(library.parent)))
    sim = SimDaemon(library)
    sim.add("parent", "Session", None)
    sim.add("root", "[ap:ROOT] Program #prog-root", "parent")
    for n in range(1, 7):
        sim.add(f"keep{n}", f"live page {n}", "root")
        sim.add(f"p{n}", f"[ap:PAGE{n}] Result {n} #frozen", "root", note=f"result {n}")
        sim.add(f"p{n}c", f"Q&A inside result {n} #frozen", f"p{n}", note="an answer")
    sim.add("wx", "a steer inside a live page #frozen", "keep1", note="steered")
    sim.add("wn", "📁 Working notes", "root")
    for name in ("w2", "w1", "w3"):
        sim.add(name, f"{name} note #frozen", "wn", note=f"{name} body")
    for uid in [uid for uid, record in sim.truth.items() if "#frozen" in record["name"]]:
        sim.freeze(uid)  # every mark is registered, nested ones too, as in the November 30 export
    sim.add("dock", "Program · earlier record, cut at -003 #wfy-ns--local", "parent", note="Moved out of [ap:ROOT]")
    for n in range(1, 7):
        sim.move(f"p{n}", "dock")
    sim.add("lane", A.EARLIER_WORKING, "dock")
    for name in ("wx", "w2", "w1", "w3"):
        sim.move(name, "lane")
    frozen = ["p1", "p2", "p3", "p4", "p5", "p6", "wx", "w2", "w1", "w3"]
    A.ledger_append({"event": "cut", "dock": "dock", "dock_ap": "[ap:DOCK1]", "program": "[ap:ROOT]", "root": "root",
                     "name": "Program · earlier record, cut at -003", "file": FILE, "number": 3, "moved": 10,
                     "nodes": 16, "bytes": 900, "working_lane": 4, "frozen_roots": frozen,
                     "dock_nodes": len(subtree("dock", sim.truth))})
    order = []

    async def checkpoint(wf, handle, *, archive=None, reason=None):
        sim.calls.append(("export", "checkpoint", {"handle": handle, "archive": archive}))
        order.append("checkpoint")
        return None
    monkeypatch.setattr(E, "checkpoint", checkpoint)
    return SimpleNamespace(sim=sim, library=library)


def verbs(sim):
    return [v for _, v, _ in sim.calls]


def run(sim):
    return asyncio.run(D.export_pending(sim, True))


def test_the_cache_order_after_the_cut_is_not_workflowys():
    """The precondition of the November 30 refusal, reproduced: the stale cache orders the Dock differently."""
    sim = SimDaemon(Path("."))
    sim.add("parent", "Session", None)
    sim.add("a", "A #frozen", "parent")
    sim.add("b", "B #frozen", "parent")
    sim.add("dock", "Dock", "parent")
    sim.move("b", "dock")
    sim.move("a", "dock")
    assert fingerprint("dock", subtree("dock", sim.cache)) != fingerprint("dock", subtree("dock", sim.truth))


def test_the_earlier_record_shape_archives_through_its_verified_export(world):
    sim = world.sim
    rows, _ = run(sim)
    assert rows[0]["outcome"] == "archived", rows[0]                   # November 30: exported_not_deleted
    assert verbs(sim) == ["cache.refresh", "export", "cache.refresh", "freeze.verify", "checkpoint", "delete",
                          "archives.list"]
    delete = sim.calls[5][2]
    assert delete == {"node_handle": "dock", "verified_export": FILE}
    assert "dock" not in sim.truth and "p1c" not in sim.truth and "keep1" in sim.truth
    assert D.pending_cuts(A.ledger_read()) == []
    assert [e["file"] for e in A.ledger_read() if e.get("event") == "deleted"] == [FILE]


def test_an_ordinary_delete_of_the_dock_is_still_refused(world):
    sim = world.sim
    with pytest.raises(F.ArchiveRefused) as refused:
        asyncio.run(F.archive_delete(sim, "dock"))
    assert "delete_frozen" in str(refused.value)
    assert "dock" in sim.truth and "p1" in sim.truth


def test_an_export_of_the_stale_cache_is_refused_and_deletes_nothing(world):
    """The seam that refused on November 30: export before any refresh, refresh, then the verified delete."""
    sim = world.sim
    asyncio.run(A.jcall(sim, "node", "export", {"node_handle": "dock", "output_file": FILE, "archive_name": "x"}))
    asyncio.run(A.jcall(sim, "system", "cache.refresh", {}))
    with pytest.raises(F.ArchiveRefused) as refused:
        asyncio.run(F.archive_delete(sim, "dock", export=FILE))
    assert "export_mismatch" in str(refused.value)
    assert "dock" in sim.truth and sim.local(FILE).exists()


def test_a_frozen_page_edited_by_hand_after_the_export_deletes_nothing(world):
    sim = world.sim

    def edit():
        sim.truth["p3c"] = {**sim.truth["p3c"], "note": "edited by hand in the Workflowy page"}
    sim.on_export = edit
    rows, _ = run(sim)
    assert "delete" not in verbs(sim)
    assert rows[0]["outcome"] == "held" and "p3 changed" in rows[0]["why"]
    assert "dock" in sim.truth and not sim.local(FILE).exists()  # our own export removed; the next run exports again
    assert len(D.pending_cuts(A.ledger_read())) == 1


def test_an_unfrozen_page_in_the_dock_edited_after_the_export_deletes_nothing(world):
    sim = world.sim

    def edit():
        sim.truth["lane"] = {**sim.truth["lane"], "note": "a line typed into the lane"}
    sim.on_export = edit
    rows, _ = run(sim)
    assert verbs(sim).count("delete") == 1
    assert rows[0]["outcome"] == "exported_not_deleted" and "export_mismatch" in rows[0]["why"]
    assert "dock" in sim.truth and sim.local(FILE).exists()


def test_an_unreadable_file_deletes_nothing(world):
    sim = world.sim
    sim.on_export = lambda: sim.local(FILE).write_text("{not json")
    rows, _ = run(sim)
    assert "delete" not in verbs(sim)
    assert rows[0]["outcome"] == "held" and "cannot be read" in rows[0]["why"]
    assert "dock" in sim.truth


def test_a_file_that_holds_another_page_deletes_nothing(world):
    sim = world.sim

    def swap():
        other = [{"id": "p1", **sim.cache["p1"]}]
        sim.local(FILE).write_text(json.dumps({"nodes": other}))
    sim.on_export = swap
    rows, _ = run(sim)
    assert rows[0]["outcome"] == "exported_not_deleted" and "does not hold node dock" in rows[0]["why"]
    assert "dock" in sim.truth


def test_a_failed_checkpoint_deletes_nothing_and_keeps_the_verified_file(world, monkeypatch):
    sim = world.sim

    async def checkpoint(wf, handle, *, archive=None, reason=None):
        sim.calls.append(("export", "checkpoint", {"handle": handle}))
        raise E.ExportFailed("the repository is locked")
    monkeypatch.setattr(E, "checkpoint", checkpoint)
    rows, _ = run(sim)
    assert "checkpoint" in verbs(sim) and "delete" not in verbs(sim)
    assert rows[0]["outcome"] == "exported_not_deleted" and "nexus-data checkpoint" in rows[0]["why"]
    assert "dock" in sim.truth and sim.local(FILE).exists()
    assert len(D.pending_cuts(A.ledger_read())) == 1


def test_a_kept_verified_export_stays_untouched_and_the_piece_retries_under_a_new_name(world):
    """November 30's state: an earlier run's verified file, made from the stale cache, kept after its refused delete."""
    sim = world.sim
    asyncio.run(A.jcall(sim, "node", "export", {"node_handle": "dock", "output_file": FILE, "archive_name": "x"}))
    A.ledger_append({"event": "exported", "dock": "dock", "file": FILE, "nodes": len(subtree("dock", sim.cache))})
    asyncio.run(A.jcall(sim, "system", "cache.refresh", {}))
    kept = sim.local(FILE).read_bytes()
    sim.calls.clear()
    rows, states = run(sim)
    assert rows[0]["outcome"] == "archived", rows[0]
    assert sim.local(FILE).read_bytes() == kept                       # never overwritten, never removed
    assert sim.calls[1][2]["output_file"] == RETRY and sim.calls[5][2] == {"node_handle": "dock",
                                                                            "verified_export": RETRY}
    assert sim.calls[4][2]["archive"] == RETRY                         # the checkpoint names the file the delete names
    assert rows[0]["file"] == RETRY and rows[0]["retained"] == [FILE]
    assert [e["file"] for e in A.ledger_read() if e.get("event") == "deleted"] == [RETRY]
    assert set(states) >= {Path(FILE.replace("\\", "/")).name, Path(RETRY.replace("\\", "/")).name}
    assert "kept prog-ROOT-earlier-record-003.json" in D.export_line({**rows[0], "dock": "[ap:DOCK1]",
                                                                      "program": "[ap:ROOT]"})


def test_an_existing_file_no_run_exported_is_still_never_overwritten(world):
    sim = world.sim
    sim.local(FILE).write_text("{}")
    rows, _ = run(sim)
    assert rows[0]["outcome"] == "held" and "never overwritten" in rows[0]["why"]
    assert "export" not in verbs(sim) and sim.local(FILE).read_text() == "{}"


def test_a_refresh_before_the_export_that_joined_an_earlier_download_exports_nothing(world):
    sim = world.sim
    sim.refreshes = [{"success": True, "deduplicated": True}]
    rows, _ = run(sim)
    assert "export" not in verbs(sim) and "delete" not in verbs(sim)
    assert rows[0]["outcome"] == "held" and "joined an earlier download" in rows[0]["why"]
    assert len(D.pending_cuts(A.ledger_read())) == 1


def test_a_failed_refresh_before_the_export_stops_the_step_with_nothing_exported(world):
    sim = world.sim
    sim.refreshes = [{"success": False, "error": "boom"}]
    rows, _ = run(sim)
    assert verbs(sim) == ["cache.refresh"]
    assert rows[0]["outcome"] == "refresh_failed" and not list(world.library.glob("*.json"))


def test_the_hand_path_refreshes_before_its_export(monkeypatch):
    monkeypatch.setattr(A.oc_history_settings, "load", lambda: SimpleNamespace(library_dir="/mnt/e/lib"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        A.print_next_calls({"title": "Builder — stage 3", "ap_id": "[ap:ABC123]", "uuid": "u" * 36}, "dock-9",
                           "Builder · earlier record, cut at -007", 7, frozen=["f1"])
    lines = out.getvalue().splitlines()
    calls = [l for l in lines if "verb=" in l]
    assert [re.search(r"verb='([^']+)'", l)[1] for l in calls] == [
        "cache.refresh", "export", "cache.refresh", "freeze.verify", "delete", "archives.list"]
