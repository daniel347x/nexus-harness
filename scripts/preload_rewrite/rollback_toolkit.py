#!/usr/bin/env python3
"""Rollback for the Conductor preload rewrite apply (program [ap:VSDYWR], S5).

Restores the live Toolkit in place from the before-image exports and the pin.
Prints, and never runs, the git command that reverts the merge commit.

    python3 scripts/preload_rewrite/rollback_toolkit.py --dry-run
    python3 scripts/preload_rewrite/rollback_toolkit.py --apply --i-mean-it

Defaults compare the post-check baseline (halt2/after_check_*.json) with the
before-image. A dry-run writes nothing. --apply without --i-mean-it refuses
before any Workflowy call.

Before writing, the live notes are compared with that baseline. A page that
differs may hold Dan's own test edits: the run stops and lists them. Pass
--overwrite-drifted to restore those pages anyway, or --skip-drifted to restore
the rest and leave the drifted pages as they are.

The printed git revert uses -m 1 because the landing commit is a merge. Run it
only after the Workflowy restore: the revert also removes this script.
Never touches Dan's hand copy (BACKUP root 883dff2f).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

DEV = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/conductor-preload-VSDYWR")
PRIMARY = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion")
BEFORE_TOOLKIT = DEV / "halt2" / "before_apply_toolkit.json"
BEFORE_OUTSIDE = DEV / "halt2" / "before_apply_outside.json"
AFTER_CHECK_TOOLKIT = DEV / "halt2" / "after_check_toolkit.json"
AFTER_CHECK_OUTSIDE = DEV / "halt2" / "after_check_outside.json"
PIN = DEV / "s4" / "candidate_export.json"
MANIFEST = DEV / "halt2" / "apply_manifest.jsonl"
MERGE_FILE = DEV / "halt2" / "merge_commit.txt"
MERGE_COMMIT = "b666c73542893110673cafc06732da50204d3c89"

# Nodes the apply moves out of the shadow. Rollback moves each back under its pin parent.
# Filled from the manifest at runtime. Titles the apply rewrites (live handles).
TITLE_HANDLES = ["Y4DHSH", "J01J2M", "JTD9I2", "H7FOFB", "QJ37XO", "93TLNH"]


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def index_nodes(payload: dict) -> dict[str, dict]:
    nodes = payload.get("nodes") or []
    out = {}
    for n in nodes:
        uid = n.get("id") or ""
        out[uid] = n
        out[uid.split("-")[0]] = n
        m = re.match(r"\[ap:([A-Z0-9]+)\]", n.get("name") or "")
        if m:
            out[m.group(1)] = n
        handle = n.get("handle")
        if handle:
            out[handle] = n
    return out


def sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def manifest_ops() -> list[dict]:
    return [json.loads(line) for line in MANIFEST.read_text(encoding="utf-8").splitlines() if line.strip()]


def short(uid: str) -> str:
    return (uid or "").split("-")[0]


def plan(current_toolkit: dict, current_outside: dict, *, pin: dict, ops: list[dict]) -> list[dict]:
    """Restore ops: only where current bytes differ from the before-image / pin."""
    before_t = index_nodes(load_json(BEFORE_TOOLKIT))
    before_o = index_nodes(load_json(BEFORE_OUTSIDE))
    pin_ix = index_nodes(pin)
    cur_t = index_nodes(current_toolkit)
    cur_o = index_nodes(current_outside)
    restores: list[dict] = []

    def current_of(handle: str) -> dict | None:
        return cur_t.get(handle) or cur_o.get(handle)

    def before_of(handle: str) -> dict | None:
        return before_t.get(handle) or before_o.get(handle)

    # Replaced live notes, signposts, recipe pages, citation pages, manager root.
    touched: set[str] = set()
    for op in ops:
        kind = op.get("kind")
        if kind == "replace":
            touched.add(op["target_uuid"][:8] if op.get("target_uuid") else op["target"].replace("[ap:", "").replace("]", ""))
            target = op["target"]
            key = target[4:-1] if target.startswith("[ap:") else target
            touched.add(key)
        elif kind == "signpost":
            touched.add(op["target"])
        elif kind in ("citation", "manager-edit"):
            pass
    # Recipe pages the apply inserts into (live, inside the Toolkit).
    for key in ("J6Q9QZ", "OQZPRN", "NY7YRI"):
        touched.add(key)
    # Workflowy citation pages and the Manager root sentence. Repo files are not nodes.
    for key in (
        "8Z49BK", "adee3c89", "8U33GB", "H40XF6", "CDRDBM", "N0PIQU", "TRNSF9",
        "H587V4", "XRDBQB", "N4EQ7F", "USCX03", "SO7YTU", "BQP053", "4OHHH0",
        "4IW562", "73ZNJY", "RSWT0Q", "YUQ0H5", "F88XT0", "J0IM65", "XJNC7N", "8RUJEF",
    ):
        touched.add(key)

    seen = set()
    for key in sorted(touched):
        before = before_of(key)
        node_id = (before or {}).get("id") or key
        if node_id in seen or key in seen:
            continue
        seen.add(node_id)
        seen.add(key)
        before = before_of(key)
        current = current_of(key)
        if before is None or current is None:
            restores.append({"action": "missing", "handle": key, "detail": "before or current node absent; not restored"})
            continue
        bnote = before.get("note") or ""
        cnote = current.get("note") or ""
        if sha(bnote) != sha(cnote):
            restores.append({
                "action": "restore-note",
                "handle": key,
                "node_id": before.get("id"),
                "before_sha": sha(bnote),
                "current_sha": sha(cnote),
                "delta_chars": len(cnote) - len(bnote),
            })
        bname = before.get("name") or ""
        cname = current.get("name") or ""
        if key in TITLE_HANDLES or any(k in (bname, cname) for k in TITLE_HANDLES):
            if bname != cname:
                restores.append({
                    "action": "restore-title",
                    "handle": key,
                    "node_id": before.get("id"),
                    "before_name": bname,
                    "current_name": cname,
                })

    # Title pages even if the note compare above used a different key.
    for key in TITLE_HANDLES:
        before = before_of(key)
        current = current_of(key)
        if not before or not current:
            continue
        if (before.get("name") or "") != (current.get("name") or ""):
            if not any(r.get("action") == "restore-title" and r.get("handle") == key for r in restores):
                restores.append({
                    "action": "restore-title",
                    "handle": key,
                    "node_id": before.get("id"),
                    "before_name": before.get("name"),
                    "current_name": current.get("name"),
                })

    # Moved nodes: back under the pin parent; notes back to pin bytes.
    for op in ops:
        if op.get("kind") != "move":
            continue
        src = op["source"][:8]
        pin_node = pin_ix.get(src)
        if not pin_node:
            restores.append({"action": "missing", "handle": src, "detail": "pin node absent"})
            continue
        pin_parent = short(pin_node.get("parent_id") or "")
        current = cur_t.get(src) or cur_o.get(src)
        # Before apply the moved node is not in the live Toolkit export. Absence means still in the shadow.
        if current is None:
            continue
        cur_parent = short(current.get("parent_id") or "")
        if cur_parent and cur_parent != pin_parent:
            restores.append({
                "action": "move-back",
                "handle": src,
                "node_id": pin_node.get("id"),
                "ap": op.get("source_ap"),
                "from_parent": cur_parent,
                "to_parent": pin_parent,
            })
        if sha(current.get("note") or "") != sha(pin_node.get("note") or ""):
            restores.append({
                "action": "restore-note",
                "handle": src,
                "node_id": pin_node.get("id"),
                "source": "pin",
                "before_sha": sha(pin_node.get("note") or ""),
                "current_sha": sha(current.get("note") or ""),
                "delta_chars": len(current.get("note") or "") - len(pin_node.get("note") or ""),
            })
        # Travelled children (rationale, DeepSeek block): if present in current and note differs, restore from pin.
        for child in pin.get("nodes", []):
            if short(child.get("parent_id") or "") != src:
                continue
            ch = short(child["id"])
            cur_ch = cur_t.get(ch) or cur_o.get(ch)
            if cur_ch is None:
                continue
            if sha(cur_ch.get("note") or "") != sha(child.get("note") or ""):
                restores.append({
                    "action": "restore-note",
                    "handle": ch,
                    "node_id": child.get("id"),
                    "source": "pin",
                    "before_sha": sha(child.get("note") or ""),
                    "current_sha": sha(cur_ch.get("note") or ""),
                    "delta_chars": len(cur_ch.get("note") or "") - len(child.get("note") or ""),
                })

    # Rationale children of replaced pages: if they have been moved into the live tree, move back.
    rationale = next((o for o in ops if o.get("kind") == "move-rationales"), None)
    if rationale:
        for item in rationale.get("items") or []:
            rh = item["rationale"][:8]
            pin_node = pin_ix.get(rh)
            current = cur_t.get(rh) or cur_o.get(rh)
            if pin_node is None or current is None:
                continue
            pin_parent = short(pin_node.get("parent_id") or "")
            cur_parent = short(current.get("parent_id") or "")
            if cur_parent and pin_parent and cur_parent != pin_parent:
                restores.append({
                    "action": "move-back",
                    "handle": rh,
                    "node_id": pin_node.get("id"),
                    "from_parent": cur_parent,
                    "to_parent": pin_parent,
                    "kind": "rationale",
                })
            if sha(current.get("note") or "") != sha(pin_node.get("note") or ""):
                restores.append({
                    "action": "restore-note",
                    "handle": rh,
                    "node_id": pin_node.get("id"),
                    "source": "pin",
                    "before_sha": sha(pin_node.get("note") or ""),
                    "current_sha": sha(current.get("note") or ""),
                    "delta_chars": len(current.get("note") or "") - len(pin_node.get("note") or ""),
                })
    deduped = []
    seen_rows = set()
    for row in restores:
        ident = (row.get("action"), row.get("node_id") or row.get("handle"))
        if ident in seen_rows:
            continue
        seen_rows.add(ident)
        deduped.append(row)
    return deduped


def emit_ops(restores: list[dict], path: Path) -> None:
    """Exact node.edit / node.move params an agent or --apply executes. Notes are file paths."""
    notes = path.parent / "rollback_notes"
    notes.mkdir(exist_ok=True)
    before_t = index_nodes(load_json(BEFORE_TOOLKIT))
    before_o = index_nodes(load_json(BEFORE_OUTSIDE))
    pin_ix = index_nodes(load_json(PIN))
    rows = []
    for row in restores:
        action = row.get("action")
        handle = row.get("node_id") or row.get("handle")
        if action == "restore-note":
            src = pin_ix.get(row["handle"]) if row.get("source") == "pin" else (before_t.get(row["handle"]) or before_o.get(row["handle"]) or pin_ix.get(row["handle"]))
            if not src:
                continue
            dest = notes / f"{row['handle']}.md"
            dest.write_text(src.get("note") or "", encoding="utf-8")
            rows.append({"verb": "edit", "params": {"node_handle": handle, "note_file": str(dest), "diff": "none"}})
        elif action == "restore-title":
            name = row.get("before_name") or ""
            ordinary = re.sub(r"^\[ap:[A-Z0-9]+\]\s*", "", name)
            ordinary = re.sub(r"^[^\w\[]+", "", ordinary).strip()
            ordinary = re.sub(r"(?:\s+#(?:<u>)?[\w.\-]+(?:</u>)?)+$", "", ordinary).strip()
            rows.append({"verb": "edit", "params": {"node_handle": handle, "name": ordinary}})
        elif action == "move-back":
            rows.append({"verb": "move", "params": {"node_handle": handle, "parent_handle": row["to_parent"], "position": "bottom"}})
    path.write_text("\n".join(json.dumps(r) for r in rows) + ("\n" if rows else ""), encoding="utf-8")


def asyncio_apply(restores: list[dict]) -> int:
    import asyncio
    import sys as _sys
    scripts_dir = str(Path(__file__).resolve().parents[1])
    if scripts_dir not in _sys.path:
        _sys.path.insert(0, scripts_dir)
    from oc_common import WorkflowyHTTP  # noqa: E402
    from workflowy_invocation import tool_error  # noqa: E402

    ops_path = DEV / "halt2" / "rollback_ops.jsonl"
    emit_ops(restores, ops_path)

    async def run() -> int:
        async with WorkflowyHTTP() as wf:
            for line in ops_path.read_text(encoding="utf-8").splitlines():
                op = json.loads(line)
                txt = await wf.call("node", op["verb"], op["params"])
                if tool_error(txt):
                    print("ROLLBACK WRITE FAILED", txt[:400])
                    return 1
                print("restored", op["verb"], op["params"].get("node_handle"))
        return 0

    return asyncio.run(run())


def git_revert_line(commit: str | None = None) -> str:
    if not commit:
        commit = MERGE_FILE.read_text(encoding="utf-8").strip() if MERGE_FILE.exists() else MERGE_COMMIT
    return (
        f"git -C {PRIMARY} revert -m 1 --no-edit {commit}\n"
        "    # printed only; this script never runs it. -m 1 keeps main's parent. No reset of main.\n"
        "    # Run this AFTER the Workflowy restore: the revert also removes this script."
    )


def short_diff(baseline: str, live: str, width: int = 80) -> str:
    """One line naming the first difference. A drifted page may hold Dan's own test edits."""
    b_lines = (baseline or "").splitlines()
    a_lines = (live or "").splitlines()
    for i in range(max(len(b_lines), len(a_lines))):
        bl = b_lines[i] if i < len(b_lines) else ""
        al = a_lines[i] if i < len(a_lines) else ""
        if bl != al:
            return f"line {i + 1}: live {al[:width]!r} vs baseline {bl[:width]!r}"
    return f"length live {len(live or '')} vs baseline {len(baseline or '')}"


def drift_against(live: dict, baseline: dict, handles: list[str]) -> list[dict]:
    """Pages whose live note or title differs from the post-apply baseline."""
    live_ix = index_nodes(live)
    base_ix = index_nodes(baseline)
    drifted = []
    seen = set()
    for handle in handles:
        node_key = handle
        lv = live_ix.get(handle)
        bv = base_ix.get(handle)
        ident = (lv or bv or {}).get("id") or handle
        if ident in seen:
            continue
        seen.add(ident)
        if lv is None or bv is None:
            drifted.append({"handle": handle, "node_id": ident, "detail": "missing from live or baseline"})
            continue
        if sha(lv.get("note") or "") != sha(bv.get("note") or ""):
            drifted.append({
                "handle": handle,
                "node_id": lv.get("id"),
                "delta_chars": len(lv.get("note") or "") - len(bv.get("note") or ""),
                "diff": short_diff(bv.get("note") or "", lv.get("note") or ""),
            })
        if (lv.get("name") or "") != (bv.get("name") or ""):
            drifted.append({
                "handle": handle,
                "node_id": lv.get("id"),
                "kind": "title",
                "diff": "title differs from the post-apply baseline",
            })
    return drifted


def drift_exports(live_toolkit: dict, live_outside: dict, baseline_toolkit: dict, baseline_outside: dict, handles: list[str]) -> list[dict]:
    """Compare each target with the export that actually holds it. A miss is not a drift."""
    base_t = index_nodes(baseline_toolkit)
    base_o = index_nodes(baseline_outside)
    inside, outside = [], []
    seen = set()
    for handle in handles:
        if handle in seen:
            continue
        seen.add(handle)
        if handle in base_o and handle not in base_t:
            outside.append(handle)
        elif handle in base_t:
            inside.append(handle)
    return drift_against(live_toolkit, baseline_toolkit, inside) + drift_against(live_outside, baseline_outside, outside)


def target_handles(restores: list[dict]) -> list[str]:
    handles = []
    for row in restores:
        if row.get("handle"):
            handles.append(row["handle"])
        node_id = row.get("node_id") or ""
        if node_id:
            handles.append(node_id.split("-")[0])
    return handles


def apply_decision(restores: list[dict], drifted: list[dict], *, overwrite: bool, skip: bool) -> dict:
    """Stop, skip, or overwrite. A drifted page may hold Dan's own test edits."""
    drifted_ids = set()
    for row in drifted:
        if row.get("node_id"):
            drifted_ids.add(row["node_id"])
            drifted_ids.add(row["node_id"].split("-")[0])
        if row.get("handle"):
            drifted_ids.add(row["handle"])
    if drifted and not overwrite and not skip:
        return {"stop": True, "write": [], "skipped": list(restores), "drifted": drifted}
    if skip and drifted:
        write, skipped = [], []
        for row in restores:
            ident = row.get("node_id") or row.get("handle")
            short_id = (ident or "").split("-")[0]
            if ident in drifted_ids or short_id in drifted_ids or row.get("handle") in drifted_ids:
                skipped.append(row)
            else:
                write.append(row)
        return {"stop": False, "write": write, "skipped": skipped, "drifted": drifted}
    return {"stop": False, "write": list(restores), "skipped": [], "drifted": drifted}


def dispatch_apply(decision: dict, writer, *, i_mean_it: bool) -> int:
    """Refuse without --i-mean-it. Stop on drift unless the caller already chose skip or overwrite."""
    if not i_mean_it:
        print("Refusing: pass --apply --i-mean-it to restore the before-image live. Dry-run is the tested path.")
        return 2
    if decision.get("stop"):
        print("STOPPED before any write. A drifted page may hold Dan's own test edits.")
        for row in decision.get("drifted") or []:
            print(f"  drifted {row.get('handle')} {row.get('diff') or row.get('detail')}")
        print("Re-run with --skip-drifted to leave those pages, or --overwrite-drifted to restore them anyway.")
        return 3
    writer(decision.get("write") or [])
    for row in decision.get("skipped") or []:
        print(f"skipped drifted {row.get('handle')} {row.get('action')}")
    return 0


def main(argv: list[str] | None = None, writer=None) -> int:
    ap = argparse.ArgumentParser(description="Restore the pre-apply Toolkit in place.")
    ap.add_argument("--dry-run", action="store_true", help="Print the restores and write nothing. This is the default.")
    ap.add_argument("--apply", action="store_true", help="Write the restores. Refuses unless --i-mean-it is also passed.")
    ap.add_argument("--i-mean-it", action="store_true",
                    help="Required with --apply. Without it the script exits before any Workflowy call.")
    ap.add_argument("--current-toolkit", type=Path, default=AFTER_CHECK_TOOLKIT,
                    help="Post-apply Toolkit export to restore from (default: halt2/after_check_toolkit.json).")
    ap.add_argument("--current-outside", type=Path, default=AFTER_CHECK_OUTSIDE,
                    help="Post-apply outside-page export (default: halt2/after_check_outside.json).")
    ap.add_argument("--baseline-toolkit", type=Path, default=None,
                    help="Post-apply baseline for the drift check. Defaults to --current-toolkit.")
    ap.add_argument("--baseline-outside", type=Path, default=None,
                    help="Post-apply outside baseline. Defaults to --current-outside.")
    ap.add_argument("--live-toolkit", type=Path, default=None,
                    help="A fresh live Toolkit export. On --apply, required unless the writer fetches it. "
                         "A drifted page may hold Dan's own test edits.")
    ap.add_argument("--live-outside", type=Path, default=None,
                    help="A fresh live export of the outside pages. A drifted page may hold Dan's own test edits.")
    ap.add_argument("--overwrite-drifted", action="store_true",
                    help="Restore drifted pages anyway. A drifted page may hold Dan's own test edits; this overwrites them.")
    ap.add_argument("--skip-drifted", action="store_true",
                    help="Restore every page that still matches the baseline, and leave drifted pages as they are. "
                         "A drifted page may hold Dan's own test edits.")
    ap.add_argument("--write-ops", action="store_true", help="Also write halt2/rollback_ops.jsonl. A dry-run does not.")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.overwrite_drifted and args.skip_drifted:
        ap.error("pass only one of --overwrite-drifted and --skip-drifted")
    dry = not args.apply

    for path in (args.current_toolkit, args.current_outside):
        if not path.is_file():
            print(f"missing {path}")
            return 2

    ops = manifest_ops()
    pin = load_json(PIN)
    current_toolkit = load_json(args.current_toolkit)
    current_outside = load_json(args.current_outside)
    restores = plan(current_toolkit, current_outside, pin=pin, ops=ops)

    baseline_t = load_json(args.baseline_toolkit) if args.baseline_toolkit else current_toolkit
    baseline_o = load_json(args.baseline_outside) if args.baseline_outside else current_outside
    if args.live_toolkit:
        live_t = load_json(args.live_toolkit)
        live_o = load_json(args.live_outside) if args.live_outside else current_outside
    else:
        live_t, live_o = current_toolkit, current_outside
    drifted = drift_exports(live_t, live_o, baseline_t, baseline_o, target_handles(restores))
    # A handle present in both exports must not be listed twice.
    seen_drift = set()
    unique_drift = []
    for row in drifted:
        ident = (row.get("node_id"), row.get("kind"), row.get("diff") or row.get("detail"))
        if ident in seen_drift:
            continue
        seen_drift.add(ident)
        unique_drift.append(row)
    decision = apply_decision(restores, unique_drift, overwrite=args.overwrite_drifted, skip=args.skip_drifted)

    print(f"rollback {'DRY-RUN' if dry else 'APPLY'} · current toolkit {args.current_toolkit.name} · outside {args.current_outside.name}")
    print(f"ops listed: {len(restores)}")
    print(f"drifted: {len(unique_drift)}")
    if not restores:
        print("nothing to restore (current notes and titles match the before-image; moved nodes are not in the live export)")
    for row in restores:
        delta = row.get("delta_chars")
        extra = f" delta_chars={delta}" if delta is not None else ""
        print(f"  {row.get('action')} {row.get('handle')}{extra} { {k: v for k, v in row.items() if k not in ('action', 'handle', 'before_name', 'current_name')} }")
    if unique_drift:
        print("drift (a drifted page may hold Dan's own test edits):")
        for row in unique_drift:
            print(f"  drifted {row.get('handle')} {row.get('diff') or row.get('detail')}")
    print("--- git (printed, never run) ---")
    print(git_revert_line())
    if args.write_ops:
        emit_ops(restores, DEV / "halt2" / "rollback_ops.jsonl")
        print(f"op list: {DEV / 'halt2' / 'rollback_ops.jsonl'}")

    if args.self_test:
        mutated = json.loads(json.dumps(current_toolkit))
        mutated["nodes"][1]["note"] = (mutated["nodes"][1].get("note") or "") + "\nROLLBACK SELFTEST"
        pin_node = next(n for n in pin["nodes"] if n["id"].startswith("1fff0aaf"))
        planted = dict(pin_node)
        planted["parent_id"] = "f382b87e-bce3-4bb6-9cc3-455ebe272896"
        planted["note"] = (planted.get("note") or "") + "\nEDITED"
        mutated["nodes"].append(planted)
        test_plan = plan(mutated, current_outside, pin=pin, ops=ops)
        actions = {(r.get("action"), r.get("handle")) for r in test_plan}
        assert any(r.get("action") == "restore-note" for r in test_plan)
        assert any(r.get("action") == "move-back" and r.get("handle") == "1fff0aaf" for r in test_plan), actions
        identity = plan(load_json(BEFORE_TOOLKIT), load_json(BEFORE_OUTSIDE), pin=pin, ops=ops)
        assert identity == [], identity[:5]
        print("self-test: ok (fabricated note + move-back detected; identity plan empty)")

    if dry:
        return 0
    if not restores:
        print("nothing to write")
        return 0
    # Refuse before any writer, and before a live Workflowy fetch.
    if not args.i_mean_it:
        print("Refusing: pass --apply --i-mean-it to restore the before-image live. Dry-run is the tested path.")
        return 2
    if args.live_toolkit is None:
        print("Refusing: --apply needs --live-toolkit (a fresh export) so a page Dan edited while testing is not overwritten unseen.")
        return 2
    return dispatch_apply(decision, writer or asyncio_apply, i_mean_it=True)


if __name__ == "__main__":
    sys.exit(main())
