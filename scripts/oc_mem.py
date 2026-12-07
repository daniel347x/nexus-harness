#!/usr/bin/env python3
"""Dan's six-level memory CLI, behind `bash scripts/oc.sh mem`.

Extension contract (spec §14): every lazy-dispatched function is fn(args, cfg).
args is argparse.Namespace, cfg is memory.config.Config (mapping and attributes).
args.store is the open memory.store.Index for every command; args.levels is a
list of integers or None; args.kinds is a list of strings or None. Return an
integer exit code, None for success, or a dictionary (ingest/embed counts).
Command handlers own their normal output; ingest dictionaries are printed by
this driver and logged. Missing modules/names print not built yet (piece X).
Only import/name lookup is caught as a missing piece, never a handler's failure.

Lazy names: l2_sessions.ingest; l3_nexus.ingest; l45_files.ingest_claims /
ingest_rulings; embed.embed_pending / probe; claims.cmd_claim_add / revoke /
confirm and cmd_claims_run / list / horizon / finish; units.install / status /
on / off. L6 calls l2_sessions.ingest with args.levels=[6] and args.l6_dock.
"""
from __future__ import annotations

import argparse
import contextlib
from dataclasses import asdict
from datetime import datetime
import fcntl
import importlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory import config, edges, labels, quote, refs, search, store
from oc_common import prose_flag

PIECES = {"l2_sessions": "A2", "l3_nexus": "A2", "l3_history": "P1", "l45_files": "A2", "embed": "B",
          "claims": "C", "units": "E"}


def numbers(value):
    try:
        levels = [int(n) for n in value.split(",")]
        if not levels or any(n not in range(1, 7) for n in levels):
            raise ValueError
        return list(dict.fromkeys(levels))
    except ValueError:
        raise argparse.ArgumentTypeError("levels must be a comma-separated list from 1 to 6") from None


# @beacon[
#   id=opc-memory@build_parser,
#   slice_labels=opc-memory-time,
#   kind=ast,
#   comment=Declares current-memory reads, explicit compact conversion or backup-copy proof, and the explicit one-off prune-misfiled-l2 cleanup; search keeps its event-since lower bound with no upper or as-of mode.,
# ]
def build_parser():
    """Declare memory commands; compact is explicit and never an ingest action."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("search", help="search current evidence in labelled level blocks",
        description="Search indexed source versions, not memory as of a past moment.",
        epilog="The event lower bound filters admitted hits only; related context, show and walk "
               "remain current reads. There is no upper event-date bound or historical as-of mode.")
    prose_flag(p, "question", required=True, help="the words to look for")
    prose_flag(p, "--also", action="append", default=[],
               help="another phrase the hit may contain instead; repeatable")
    prose_flag(p, "--exact", action="append", default=[],
               help="a phrase that must appear in the hit; repeatable")
    p.add_argument("--levels", type=numbers)
    p.add_argument("--for", dest="for_", choices=("decide", "card", "precedent", "any"), default="any")
    p.add_argument("--bar", type=numbers)
    for name in ("program", "session"):
        p.add_argument("--" + name)
    p.add_argument("--event-since", metavar="DATE_OR_AGE",
        help="inclusive source-event lower bound, not when memory learned the text; "
             "14d/6h/2w, an Eastern date or naive timestamp, or an ISO timestamp with an offset; "
             "undated notes remain included")
    p.add_argument("--history", action="store_true",
        help="include old words without recency discount, not earlier memory versions")
    p.add_argument("--top", type=int)
    p.add_argument("--no-vectors", action="store_true")
    live = p.add_mutually_exclusive_group()
    live.add_argument("--live", action="store_true", default=None)
    live.add_argument("--no-live", dest="live", action="store_false")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show", help="read a hit and its surrounding paragraphs")
    p.add_argument("ref")
    p.add_argument("--around", type=int, default=2)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("walk", help="follow evidence edges")
    p.add_argument("ref")
    p.add_argument("--rel", type=lambda s: s.split(","))
    p.add_argument("--in", dest="incoming", action="store_true")
    p.add_argument("--to-level", type=int, choices=range(1, 7))
    p.add_argument("--depth", type=int, default=2)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("verify", help="verify an exact quotation against a whole L1 turn")
    prose_flag(p, "quotation", required=True, help="the exact words to verify")
    p.add_argument("--source")
    p.add_argument("--session")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("status")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("ingest")
    p.add_argument("--levels", type=numbers)
    p.add_argument("--since")
    p.add_argument("--full", action="store_true")
    p.add_argument("--archives", action="store_true")
    p.add_argument("--l6-dock", action="append", default=[])
    p.add_argument("--no-embed", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("embed")
    p.add_argument("--levels", type=numbers)
    p.add_argument("--kinds", type=lambda s: s.split(","))
    p.add_argument("--provider", choices=("openrouter", "local"))
    p.add_argument("--limit", type=int)
    p.add_argument("--probe", action="store_true")
    p.add_argument("--rebuild-cache", action="store_true",
                   help="rebuild all six derived matrices without embedding")
    p.add_argument("--retire-space", choices=("pplx-ctx-1024",),
                   help="retire legacy vectors and caches and compact the derived index")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("compact", help="explicit compact-index conversion at a Manager-picked quiet moment")
    p.add_argument("--copy", metavar="INDEX", help="prove conversion on this backup copy, without timer actions")
    p.add_argument("--output", metavar="INDEX", help="destination for --copy")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("prune-misfiled-l2",
                       help="explicit one-off removal of misfiled program-cut Docks from level 2")
    p.add_argument("--copy", metavar="INDEX", help="run against this index copy without touching the live index")
    p.add_argument("--cache-dir", metavar="DIR", help="override cache dir (for refreshing L2 vectors/ beside --copy)")
    p.add_argument("--dry-run", action="store_true", help="report matching L2 program-cut Docks without deleting")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("selftest")
    p.add_argument("--l1-day")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("claims")
    commands = p.add_subparsers(dest="claims_command", required=True)
    q = commands.add_parser("run")
    q.add_argument("--since")
    q.add_argument("--no-wait", action="store_true")
    q = commands.add_parser("list")
    q.add_argument("--state", choices=("active", "stale", "all"), default="active")
    q.add_argument("--topic")
    for name in ("horizon", "finish"):
        q = commands.add_parser(name)
        q.add_argument("--run", required=name == "finish")
    for q in commands.choices.values():
        q.add_argument("--json", action="store_true")
    p = sub.add_parser("claim")
    commands = p.add_subparsers(dest="claim_command", required=True)
    q = commands.add_parser("add")
    q.add_argument("--run")
    q.add_argument("--file", required=True)
    q.add_argument("--dry-run", action="store_true")
    q = commands.add_parser("revoke")
    q.add_argument("id")
    prose_flag(q, "--reason", required=True, help="why the claim is withdrawn")
    q.add_argument("--by-turn")
    q = commands.add_parser("confirm")
    q.add_argument("id")
    q.add_argument("--by-turn", required=True)
    for q in commands.choices.values():
        q.add_argument("--json", action="store_true")
    p = sub.add_parser("timers")
    actions = p.add_mutually_exclusive_group()
    for name in ("install", "on", "off", "status"):
        actions.add_argument("--" + name, action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    return ap


def lazy(module: str, name: str):
    try:
        return getattr(importlib.import_module("memory." + module), name)
    except (ImportError, AttributeError):
        return None


def dispatch(module, name, args, cfg):
    fn = lazy(module, name)
    if fn is None:
        print(f"not built yet (piece {PIECES[module]})")
        return 1
    result = fn(args, cfg)
    if isinstance(result, dict):
        print(json.dumps(result, ensure_ascii=False))
        return 0
    return result or 0


# @beacon[
#   id=opc-memory@cmd_ingest,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Updates all sources and keywords under ingest.lock, taken non-blocking (a second ingest, such as the Desk's level-5 child while the 15-minute timer runs, prints skipped and exits 0), applies immediate L1-L2 and hourly L3-L6 vectors across every needed level, advances covered source observations, prunes whole aged-out documents above L1 with pruned-level vectors/ refresh, and appends one line to ingest.log.,
# ]
def cmd_ingest(args, cfg):
    """Index every change now; apply vector cadence before recording covered pages."""
    from memory import l1_history
    state = Path(cfg["state_dir"])
    state.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    record = {"at": int(time.time() * 1000), "command": "ingest", "levels": {}, "tokens": 0, "dollars": 0}
    with (state / "ingest.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("ingest: another run is already going; skipped")
            record.update(skipped=True, seconds=round(time.monotonic() - started, 3))
            append_log(state, record)
            return 0
        try:
            explicit = args.levels is not None
            levels = args.levels or list(range(1, 7))
            failed, missing = False, []
            for level in levels:
                if level == 6 and not (args.l6_dock or cfg.get("l6_docks")):
                    record["levels"]["6"] = {"documents": 0, "why": "no Docks named"}
                    continue
                if level == 1:
                    fn = l1_history.ingest
                else:
                    module, name = {2: ("l2_sessions", "ingest"), 3: ("l3_nexus", "ingest"),
                                    4: ("l45_files", "ingest_claims"), 5: ("l45_files", "ingest_rulings"),
                                    6: ("l2_sessions", "ingest")}[level]
                    fn = lazy(module, name)
                if fn is None:
                    print(f"ingest L{level}: not built yet (piece A2)")
                    missing.append(level)
                    continue
                part = argparse.Namespace(**vars(args))
                part.levels = [level]
                history_result = None
                if level == 3:
                    history_fn = lazy("l3_history", "ingest")
                    if history_fn:
                        history_result = history_fn(part, cfg)
                result = fn(part, cfg)
                if isinstance(result, int):
                    failed |= result != 0
                    result = {"exit_code": result}
                if history_result is not None:
                    result = {**(result or {}), "history": history_result}
                record["levels"][str(level)] = result or {}
                print(f"ingest L{level}: " + json.dumps(result, ensure_ascii=False))
            if 1 in levels or 3 in levels:
                fn = lazy("app_notes", "ingest")
                if fn is not None:
                    record["app_notes"] = fn(args, cfg)
                    print("ingest App notes: " + json.dumps(record["app_notes"], ensure_ascii=False))
            covered_levels = set(levels) | set(record.get("app_notes", {}).get("levels_changed", []))
            if record["levels"].get("1", {}).get("companions_changed"):
                covered_levels.add(3)
            if not args.no_embed:
                fn = lazy("embed", "embed_pending")
                if fn is None:
                    print("embed: not built yet (piece B) · keyword only")
                else:
                    embed_args = argparse.Namespace(**vars(args))
                    embed_args.kinds, embed_args.provider, embed_args.limit, embed_args.probe = None, None, None, False
                    embed_args.ingest = True
                    embed_args.levels = sorted(covered_levels)
                    embedded = fn(embed_args, cfg)
                    record["embed"] = embedded
                    if isinstance(embedded, dict):
                        record["tokens"] = embedded.get("tokens", 0)
                        record["dollars"] = embedded.get("dollars", 0)
            from memory.embed import observe_documents
            from memory.retention import prune as prune_expired
            from memory.spaces import configured_space
            observed_args = argparse.Namespace(levels=sorted(covered_levels))
            observe_documents(args.store, observed_args, space=configured_space(cfg))
            if "retention_days" in cfg:
                pruned = prune_expired(args.store, cfg, levels=sorted(covered_levels))
                record["prune"] = pruned
                if pruned["documents"]:
                    print("prune: " + json.dumps(pruned, ensure_ascii=False))
            record["missing_levels"] = missing
            record["exit_code"] = int(failed or explicit and bool(missing))
        except Exception as error:
            record["error"] = f"{type(error).__name__}: {error}"
            record["exit_code"] = 1
            print("ingest failed: " + record["error"], file=sys.stderr)
        finally:
            record["seconds"] = round(time.monotonic() - started, 3)
            store.set_meta(args.store, "last_ingest", json.dumps(record))
            args.store.commit()
            append_log(state, record)
        print(f"ingest finished in {record['seconds']:.3f} s")
        return record["exit_code"]


def append_log(state, record):
    state.mkdir(parents=True, exist_ok=True)
    with (state / "ingest.log").open("a", encoding="utf-8") as log:
        log.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def cmd_verify(args, cfg):
    session = args.session
    if session and not session.startswith("Manager-Session-"):
        session = "Manager-Session-" + session
    result = quote.find(args.store, args.quotation, source_ref=args.source, session=session)
    data = result.to_dict()
    if result.found:
        hit = args.store.chunk_by_ref(result.ref)
        data["date"] = labels.hit_json(hit)["date"]
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    elif result.found:
        print(f"PASS · [L1·{result.class_}] {data['date'] or 'date unknown'} · {result.session} · ref {result.ref}")
    else:
        print("FAIL · quotation did not verify" + (f" · nearest lead: {result.lead}" if result.lead else ""))
    return 0 if result.found else 1


# @beacon[
#   id=opc-memory@status_data,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Collects memory status counts, watermarks, retention summary and last 10 ingest.log entries by reading the entire unbounded ingest.log into memory via read_text().splitlines()[-10:].,
# ]
def status_data(db, cfg):
    from memory.codec import index_sizes
    from memory.spaces import configured_space
    space = configured_space(cfg)
    levels = {}
    for level in range(1, 7):
        docs = db.execute("SELECT count(*),max(event_ts) FROM docs WHERE level=?", (level,)).fetchone()
        chunks = db.execute("""SELECT count(*),sum(c.retrievable),count(v.chunk_id)
            FROM chunks c LEFT JOIN vec v ON v.chunk_id=c.chunk_id AND v.space=?
              AND v.model=? AND length(v.v) IN (?,?) WHERE c.level=?""",
            (space.name, space.model, *index_sizes(db, space.dimensions), level)).fetchone()
        levels[str(level)] = {"documents": docs[0], "chunks": chunks[0], "retrievable": chunks[1] or 0,
                              "vectors": chunks[2], "newest_event_ts": docs[1]}
    state = Path(cfg["state_dir"])
    log = state / "ingest.log"
    # Small state only: keep the most recent ingest and embed lines.
    last = []
    if log.is_file():
        for line in log.read_text(encoding="utf-8").splitlines()[-10:]:
            try:
                last.append(json.loads(line))
            except ValueError:
                pass
    intent = state / "git-intent.json"
    timers = {"state": "not built yet (piece E)"}
    fn = lazy("units", "status")
    if fn:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            result = fn(argparse.Namespace(store=db, json=True, status=True), cfg)
        try:
            timers = result if isinstance(result, dict) else json.loads(buffer.getvalue())
        except ValueError:
            timers = {"text": buffer.getvalue().strip(), "exit_code": result}
    from memory import retention
    return {"levels": levels, "watermarks": dict(db.execute("SELECT key,value FROM meta")),
            "retention_days": retention.window_summary(cfg),
            "last_runs": last, "pending_intent": json.loads(intent.read_text()) if intent.is_file() else None,
            "timers": timers, "embed_mode": store.get_meta(db, "embed_mode", "not built yet"),
            "embed_space": space.name, "embed_dimensions": space.dimensions}


def cmd_status(args, cfg):
    data = status_data(args.store, cfg)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        for level, row in data["levels"].items():
            newest = (datetime.fromtimestamp(row["newest_event_ts"] / 1000, search.NY).strftime(
                "%Y-%m-%d %H:%M %Z") if row["newest_event_ts"] is not None else "not filled")
            print(f"L{level} · {labels.LEVELS[int(level)]} · {row['documents']} documents · "
                  f"{row['chunks']} chunks · {row['vectors']} vectors · newest {newest}")
        print("watermarks: " + json.dumps(data["watermarks"], ensure_ascii=False))
        print("last runs: " + json.dumps(data["last_runs"], ensure_ascii=False))
        print("pending intent: " + json.dumps(data["pending_intent"], ensure_ascii=False))
        print("timers: " + json.dumps(data["timers"], ensure_ascii=False))
        print(f"embed mode: {data['embed_mode']} · {data['embed_space']} · "
              f"{data['embed_dimensions']} dimensions")
    return 0


# @beacon[
#   id=opc-memory@mem_show,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Shows current indexed chunks and edges plus named Reply sources from History without a date window; authors and unknown dates stay explicit.,
# ]
def cmd_show(args, cfg):
    hit = args.store.chunk_by_ref(args.ref)
    if hit is None:
        print("ref not found: " + args.ref)
        return 1
    rows = args.store.execute(store.JOINED + " WHERE c.doc_id=? AND c.seq BETWEEN ? AND ? ORDER BY c.seq",
        (hit["doc_id"], max(0, hit["seq"] - args.around), hit["seq"] + args.around))
    chunks = []
    for row in rows:
        chunk = store.row_dict(row)
        if (hit["level"] == 1 and chunk["class"] == "context" and chunk["seq"] == 0
                and not hit.get("meta", {}).get("reply_targets")):
            chunk["text"] = chunk["text"].replace("answering the Manager:", "the message before his:")
        chunks.append(labels.hit_json(chunk))
    linked = [dict(e) for e in args.store.execute(
        "SELECT * FROM edges WHERE src IN (?,?) OR dst IN (?,?)",
        (hit["ref"], hit["doc_key"], hit["ref"], hit["doc_key"]))]
    answering, sources = None, []
    if hit["level"] == 1:
        from memory.manager_turns import history_turns
        by_session = {}
        for edge in linked:
            if edge["rel"] != "replies_to" or edge["src"] != hit["doc_key"]:
                continue
            target = edge["dst"]
            key, ident = refs.history_parts(target)
            if key not in by_session:
                by_session[key] = history_turns(key)
            original = next((t for t in by_session[key] if (t.get("id") or "s" + str(t["seq"])) == ident), {})
            row = args.store.chunk_by_ref(target)
            text = original.get("text") or (args.store.doc_text(target) if row else "")
            author = (row or {}).get("author") or (
                "source assistant, not Dan" if original.get("role") == "assistant" else "source author unknown")
            sources.append({"ref": target, "text": text[:6000], "author": author,
                            "relation": edges.relation_label(edge["rel"], edge["how"])})
        answering = "\n\n".join(s["text"] for s in sources if s["text"]) or None
    data = {"hit": labels.hit_json(hit), "chunks": chunks, "answering": answering,
            "answering_author": sources[0]["author"] if sources else None,
            "answering_sources": sources, "edges": linked}
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(labels.hit_header(hit))
        for chunk in chunks:
            print(f"¶{chunk['seq']}" + (" (context)" if chunk["class"] == "context" else "") + " · " + chunk["text"])
        for source in sources:
            print(f"{source['relation']} · author {source['author']} · ref {source['ref']}:\n{source['text']}")
        for edge in linked:
            print(f"{edge['src']} -- {edges.relation_label(edge['rel'], edge['how'])} "
                  f"({edge['how']}) → {edge['dst']}")
        print("ref " + hit["ref"])
    return 0


# @beacon[
#   id=opc-memory@walk_data,
#   slice_labels=opc-memory-time,
#   kind=ast,
#   comment=Traverses current evidence edges by direction relation and depth with labelled source hits; search date bounds do not constrain this separate read.,
# ]
def walk_data(db, ref, *, rels=None, incoming=False, to_level=None, depth=2):
    frontier, seen, result = [ref], {ref}, []
    for n in range(depth):
        next_refs = []
        for source in frontier:
            seeds = search.edge_scope(db, source)
            for seed in dict.fromkeys(seeds):
                sql = "SELECT * FROM edges WHERE " + ("dst" if incoming else "src") + "=?"
                params = [seed]
                if rels:
                    sql += " AND rel IN (" + ",".join("?" for _ in rels) + ")"
                    params.extend(rels)
                for edge in db.execute(sql, params):
                    target = edge["src" if incoming else "dst"]
                    if target in seen:
                        continue
                    seen.add(target)
                    hit = db.chunk_by_ref(target)
                    result.append({"depth": n + 1, "ref": target, "rel": edge["rel"], "how": edge["how"],
                                   "label": edges.relation_label(edge["rel"], edge["how"]),
                                   "hit": labels.hit_json(hit) if hit else None})
                    if not hit or hit["level"] != to_level:
                        next_refs.append(target)
        frontier = next_refs
    return result


def cmd_walk(args, cfg):
    rows = walk_data(args.store, args.ref, rels=args.rel, incoming=args.incoming,
                     to_level=args.to_level, depth=args.depth)
    if args.json:
        print(json.dumps({"ref": args.ref, "nodes": rows}, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            header = labels.hit_header(row["hit"]) if row["hit"] else row["ref"]
            print(f"{row['depth']} · {row['label']} ({row['how']}) · {header} · ref {row['ref']}")
    return 0


def cmd_selftest(args, cfg):
    if args.json and not args.l1_day:
        text_args = argparse.Namespace(**{**vars(args), "json": False})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cmd_selftest(text_args, cfg)
        print(json.dumps({"passed": code == 0, "checks": buffer.getvalue().splitlines()},
                         ensure_ascii=False, indent=2))
        return code
    from memory import l1_history
    days = [args.l1_day] if args.l1_day else ["2026-12-01", "2026-12-02"]
    results = [l1_history.day_check(day) for day in days]
    if args.json:
        print(json.dumps({"days": results, "passed": all(r["passed"] for r in results)}, ensure_ascii=False, indent=2))
    else:
        for result in results:
            for head in result["heads"]:
                print(head)
            print(f"{'PASS' if result['passed'] else 'FAIL'} · L1 day {result['day']} · "
                  f"{result['user_turns']} user turns · {result['kept']} kept · dropped "
                  + json.dumps(result["dropped"], ensure_ascii=False))
            for failure in result["failures"]:
                print("FAIL · said contamination · " + failure)
    passed = all(r["passed"] for r in results)
    if not args.l1_day:
        for text in ("No shadow. Just bring it live.",
                     "if the fix is only one reordered line, why didn't it just go and make the fix?",
                     "My entire day, all day, every day, is just answering stupid little questions"):
            verified = quote.find(args.store, text)
            answer = search.search(args.store, search.Query(text, levels=[1], no_vectors=True), cfg)
            hits = answer["levels"]["1"]
            ok = verified.found and bool(hits) and hits[0]["doc"] == verified.doc
            print(f"{'PASS' if ok else 'FAIL'} · quotation and first L1 hit · {text} · ref {verified.ref}")
            passed &= ok
        l2 = search.search(args.store, search.Query("merge notes Fable Neon claim writing", levels=[2],
                                                   no_vectors=True), cfg)["levels"]["2"]
        ok = any(h.get("ap") in ("MPDSOD", "[ap:MPDSOD]") and h.get("climbs_to") for h in l2)
        print(f"{'PASS' if ok else 'FAIL'} · Manager merge notes verified to L1")
        passed &= ok
        answer = search.search(args.store, search.Query("shadow", no_vectors=True), cfg)
        ok = not answer["footer"]["meaning"] and all(h["label"].startswith("L") and h["ref"] and h["date"]
            for block in answer["levels"].values() for h in block)
        print(f"{'PASS' if ok else 'FAIL'} · keyword-only footer and labelled hits")
        passed &= ok
        claim_answer = search.search(args.store, search.Query("shadow", levels=[4], no_vectors=True), cfg)
        ok = all(h["level"] == 4 and h["label"].startswith("L4·claim") for h in claim_answer["levels"]["4"])
        print(f"{'PASS' if ok else 'FAIL'} · level 4 returns only claims")
        passed &= ok
        fn = lazy("claims", "cmd_claim_add")
        candidate = args.store.execute(store.JOINED + " WHERE c.level=1 AND c.class='said' AND c.retrievable=1"
                                      " ORDER BY d.event_ts DESC LIMIT 1").fetchone()
        ok = False
        detail = "not built yet (piece C)" if fn is None else "no said quotation in the index"
        if fn is not None and candidate is not None:
            candidate = store.row_dict(candidate)
            changed = "A deliberately changed quotation: " + candidate["text"]
            scratch = Path(cfg["cache_dir"]) / "scratch"
            scratch.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="selftest-", dir=scratch) as folder:
                draft = Path(folder) / "bad-quote.yaml"
                draft.write_text(json.dumps({"claims": [{"topic": "memory-selftest", "topic_title": "Memory selftest",
                    "topic_header": "A dry-run check, never written.", "heading": "A deliberately wrong quotation",
                    "kind": "rule", "scope": "standing", "holds_until": None, "programs": [],
                    "quotes": [{"ref": candidate["ref"], "text": changed}], "supersedes": []}]}), encoding="utf-8")
                claim_args = argparse.Namespace(store=args.store, file=str(draft), run=None, dry_run=True, json=True)
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
                    code = fn(claim_args, cfg)
                detail = buffer.getvalue().strip()
                ok = code == 1 and not quote.check(changed, args.store.doc_text(candidate["doc_key"]))
        print(f"{'PASS' if ok else 'FAIL'} · changed quotation claim dry-run refused · {detail}")
        passed &= ok
        contaminated = []
        for row in args.store.execute("SELECT key,meta_json FROM docs WHERE level=1"):
            meta = json.loads(row["meta_json"])
            if (meta.get("labels") or {}).get("kind") in ("desk", "proxy", "claim-writer"):
                contaminated.append(row["key"])
        ok = not contaminated
        print(f"{'PASS' if ok else 'FAIL'} · no Desk, proxy or claim-writer documents at L1")
        passed &= ok
        rulings = list(args.store.execute("SELECT key,meta_json FROM docs WHERE level=5 AND state!='wiped'"))
        ok = any((json.loads(r["meta_json"]).get("sent") or {}).get("state") == "delivered" and
                 args.store.execute("SELECT 1 FROM edges WHERE src=? AND rel='appears_in'", (r["key"],)).fetchone()
                 for r in rulings)
        print(f"{'PASS' if ok else 'FAIL'} · delivered Desk ruling and stamped appears_in edge")
        passed &= ok
    return 0 if passed else 1


# @beacon[
#   id=opc-memory@main,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Dispatches memory reads and ingest without implicit conversion; every command but compact and prune-misfiled-l2 first opens the index read-write through store.open_index (search, show and walk included: 'index cannot be opened', exit 1, when its open fails); compact and prune-misfiled-l2 run before that open so a copy proof cannot write live data or touch timers.,
# ]
def main(argv=None):
    """Dispatch explicit conversion and cleanup before ordinary index open; keep timer ingest unchanged."""
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.command == "search" and args.top is not None and args.top < 1:
        ap.error("--top must be positive")
    if args.command == "compact" and bool(args.copy) != bool(args.output):
        ap.error("--copy and --output are used together")
    cfg = config.load()
    if args.command == "compact":
        from memory.compact import run
        try:
            print(json.dumps(run(args, cfg), ensure_ascii=False, indent=2))
            return 0
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
            print(f"index conversion failed: {error}", file=sys.stderr)
            return 1
    if args.command == "prune-misfiled-l2":
        from memory.retention import prune_misfiled_l2
        try:
            result = prune_misfiled_l2(args, cfg)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
            print(f"misfiled L2 prune failed: {error}", file=sys.stderr)
            return 1
    try:
        db = store.open_index(cfg=cfg)
    except (OSError, sqlite3.Error) as error:
        print(f"index cannot be opened: {error}", file=sys.stderr)
        return 1
    args.store = db
    try:
        if args.command == "search":
            fields = {name: getattr(args, name) for name in search.Query.__dataclass_fields__ if hasattr(args, name)}
            answer = search.search(db, search.Query(**fields), cfg)
            print(search.render_json(answer) if args.json else search.render_text(answer))
            return 0
        if args.command == "embed":
            started = time.monotonic()
            fn = lazy("embed", "probe" if args.probe else "embed_pending")
            details = {}
            if fn is None:
                print("not built yet (piece B)")
                result = 1
            else:
                returned = fn(args, cfg)
                if isinstance(returned, dict):
                    details = returned
                    print(json.dumps(returned, ensure_ascii=False))
                    result = returned.get("exit_code", 0)
                else:
                    result = returned or 0
            append_log(Path(cfg["state_dir"]), {"at": int(time.time() * 1000), "command": "embed",
                "levels": args.levels, "counts": details, "seconds": round(time.monotonic() - started, 3),
                "exit_code": result, "tokens": details.get("tokens", 0),
                "dollars": details.get("dollars", 0)})
            return result
        if args.command in ("claim", "claims"):
            action = getattr(args, args.command + "_command")
            # Both spellings are convenient for later handlers; the positional is id.
            if hasattr(args, "id"):
                args.claim_id = args.id
            return dispatch("claims", "cmd_" + args.command + "_" + action, args, cfg)
        if args.command == "timers":
            action = next((name for name in ("install", "on", "off") if getattr(args, name)), "status")
            return dispatch("units", action, args, cfg)
        return globals()["cmd_" + args.command](args, cfg)
    except ValueError as error:
        print(f"bad input: {error}", file=sys.stderr)
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
