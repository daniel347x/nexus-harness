"""Level-four claims and the dedicated claim-writer run (spec §7).

Command handlers follow oc_mem's ``fn(args, cfg) -> int`` convention. Topic
inventory is always read from nexus-data's Git HEAD, not its working tree or
the derived index. Only the quotation text is Dan's; headings are the writer's.
"""
from __future__ import annotations

from datetime import date, datetime, time as day_time, timedelta, timezone
import fcntl
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
from zoneinfo import ZoneInfo

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from oc_export_git import Repo
from memory import formats, ids, quote, seats, store
from memory.gitwriter import MemoryWriter, Queued, RequestFailed
from published_source import latest_published_root, stable_entry

REPO = Path(__file__).resolve().parents[2]
_DEFAULT_REPO = REPO
NY = ZoneInfo("America/New_York")
KINDS = {"decision", "priority", "rule", "plan", "circumstance", "idea"}
SCOPES = {"one-off", "time-bounded", "standing"}
DEFAULT_DAYS = {"circumstance": 3, "priority": 7, "plan": 14, "decision": 30}
TOPIC = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _instant(value) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=value.tzinfo or timezone.utc).astimezone(timezone.utc)
    if isinstance(value, date):
        return datetime.combine(value, day_time(), timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    return _instant(datetime.fromisoformat(str(value).replace("Z", "+00:00")))


def _iso(value) -> str:
    stamp = _instant(value)
    precision = "milliseconds" if stamp.microsecond else "seconds"
    return stamp.isoformat(timespec=precision).replace("+00:00", "Z")


def _milliseconds(value) -> int:
    return int(_instant(value).timestamp() * 1000)


def _emit(args, data: dict, text: str) -> None:
    print(json.dumps(data, ensure_ascii=False) if getattr(args, "json", False) else text)


def _allowed(args) -> str | None:
    category = seats.caller_category()
    if category in {"claim-writer", "terminal"}:
        return category
    _emit(args, {"error": f"Only the claim writer or a terminal may write level 4; caller is {category}."},
          f"Refused: only the claim writer or a terminal may write level 4; caller is {category}.")
    return None


def _written_by(category: str) -> str:
    if category == "terminal":
        return "terminal"
    who = seats.caller_details()["identity"]
    return "claim-writer " + str(who.get("conversation") or "unknown session")


def _repo(cfg) -> Repo:
    path = cfg.get("nexus_data")
    if not path:
        from oc_export import load_settings
        path = load_settings().repository
    return Repo(Path(path).expanduser())


# @beacon[
#   id=memory-claims@read_topics,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Reads every committed Markdown topic file under memory/claims at HEAD via repo.ls_files plus one git show subprocess per topic file; called outside locks by cmd_claim_add, _change_claim, cmd_claims_list and _start_run, and inside writer.lock by gitwriter claim and horizon appliers.,
# ]
def read_topics(repo: Repo) -> dict[str, dict]:
    """Read the exact §2.4 records at HEAD; uncommitted files are not inventory."""
    topics = {}
    for rel in repo.ls_files("memory/claims/"):
        if re.fullmatch(r"memory/claims/[^/]+\.md", rel):
            text = repo.show(rel)
            if text is not None:
                topics[Path(rel).stem] = formats.parse_topic_file(text)
    return topics


def _all_claims(topics) -> list[dict]:
    return [claim for topic in topics.values() for claim in topic["claims"]]


def _stale(claim, now) -> bool:
    return bool(claim.get("holds_until") and _instant(claim["holds_until"]) < now)


def _run_file(cfg, run: str) -> Path:
    try:
        parsed = ids.parse_id(run, expected_kind="CW")
    except ValueError as error:
        raise ValueError("a claim-writer run must be CW-YYYYMMDD-HHMMSS") from error
    if len(parsed.seq_str) != 6:
        raise ValueError("a claim-writer run must be CW-YYYYMMDD-HHMMSS")
    return Path(cfg["state_dir"]).expanduser() / "claims/runs" / run / "run.json"


def _save_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    side = path.with_name("." + path.name + ".tmp")
    side.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    side.replace(path)


def _record_run(cfg, run, *, written=(), refused=(), superseded=(), commit=None, horizon=None):
    if not run:
        return
    path = _run_file(cfg, run)
    data = json.loads(path.read_text(encoding="utf-8"))
    counts = data.setdefault("counts", {})
    for key, rows in (("written", written), ("refused", refused), ("superseded", superseded)):
        counts[key] = counts.get(key, 0) + len(rows)
    counts["topics"] = sorted(set(counts.get("topics", [])) | {row["topic"] for row in written})
    if written or refused:
        data.setdefault("batches", []).append({
            "at": _milliseconds(_now()), "written": list(written), "refused": list(refused),
            "superseded": list(superseded), "commit": commit,
        })
    if horizon is not None:
        data["horizon_commit"] = horizon
    _save_json(path, data)


def _ingest(levels: str) -> None:
    """Refresh through the checkout's launcher; an unbuilt A2 is not a failure."""
    command = ["bash", str(REPO / "scripts/oc.sh"), "mem", "ingest",
               "--levels", levels, "--no-embed"]
    done = subprocess.run(command, capture_output=True, text=True, timeout=3600)
    text = (done.stdout or "") + (done.stderr or "")
    # A1 returns 1 for an explicitly requested, not-yet-built level. Do not
    # disguise an actual reader failure merely because A2 is also absent.
    missing_only = done.returncode == 1 and "not built yet (piece A2)" in text
    for line in text.splitlines():
        if line.startswith("ingest L") and ": {" in line:
            result = json.loads(line.split(": ", 1)[1])
            if isinstance(result, dict) and (result.get("exit_code", 0) or result.get("error")):
                missing_only = False
    if done.returncode and (not missing_only or "ingest failed:" in text):
        raise RuntimeError(f"Memory ingest exited {done.returncode}: {text.strip()}")
    if text.strip():
        print(text.rstrip(), file=sys.stderr)


def _verified_quote(db, draft) -> dict:
    """Verify the whole turn, then every piece against the said original only."""
    if not isinstance(draft, dict) or not isinstance(draft.get("text"), str):
        raise ValueError("quotation needs ref and text")
    ref = draft.get("ref")
    if not isinstance(ref, str) or not re.fullmatch(r"h:.+¶\d+", ref):
        raise ValueError("quotation ref must name a level-1 paragraph")
    source = store.chunk_by_ref(db, ref)
    if source is None or source["level"] != 1:
        raise ValueError("quotation ref is not a level-1 paragraph in the index")
    cls = source["class"]
    if cls not in {"said", "relayed"}:
        raise ValueError(f"quotation paragraph is {cls}, not said or verified relayed words")
    text = draft["text"]
    if not quote.check(text, store.doc_text(db, ref)):
        raise ValueError("quotation does not verify word for word in its level-1 turn")
    verified = quote.find(db, text, source_ref=ref, classes=(cls,))
    if not verified.found:
        raise ValueError("quotation does not verify in an allowed paragraph of its turn")
    if cls == "relayed":
        verified = quote.find(db, text, classes=("said",))
        if not verified.found:
            raise ValueError("relayed quotation has no verified said original")
    # Interpretation of §2.3 and §7, confirmed by the Conductor: the first
    # piece's said class cannot license later pieces from pasted agent text.
    # Keep the locked quotation algorithm, but test only this original turn's
    # said paragraphs after whole-turn verification and relay replacement.
    said_text = "\n\n".join(row["text"] for row in db.execute(
        "SELECT c.text FROM chunks c JOIN docs d USING(doc_id) "
        "WHERE d.key=? AND c.class='said' ORDER BY c.seq", (verified.doc,)))
    if not quote.check(text, said_text):
        raise ValueError("quotation includes words outside the original turn's said paragraphs")
    return {"ref": verified.ref, "said_at": _iso(verified.turn_ts),
            "session": verified.session, "class": "said", "text": text}


def _prepare_claim(db, draft, topics, existing, *, now, by, run) -> dict:
    if not isinstance(draft, dict):
        raise ValueError("quotation draft must be a mapping")
    quotes = draft.get("quotes")
    if not isinstance(quotes, list) or not quotes:
        raise ValueError("at least one quotation is required")
    verified = [_verified_quote(db, item) for item in quotes]
    topic = draft.get("topic", "")
    if not isinstance(topic, str) or len(topic) > 40 or not TOPIC.fullmatch(topic):
        raise ValueError("quotation draft needs a kebab-case topic of at most 40 characters")
    if draft.get("kind") not in KINDS or draft.get("scope") not in SCOPES:
        raise ValueError("quotation draft has an unknown kind or scope")
    if not isinstance(draft.get("heading"), str) or not draft["heading"].strip():
        raise ValueError("quotation draft needs a heading in the writer's words")
    if topic not in topics and not (draft.get("topic_title") and draft.get("topic_header")):
        raise ValueError("quotation draft for a new topic needs topic_title and topic_header")
    supersedes = draft.get("supersedes") or []
    if not isinstance(supersedes, list):
        raise ValueError("quotation draft supersedes must be a list")
    for ident in supersedes:
        if not isinstance(ident, str) or ident not in existing or existing[ident]["state"] != "active":
            raise ValueError(f"quotation draft supersedes a missing or non-active claim: {ident}")
    said_at = max((item["said_at"] for item in verified), key=_instant)
    until = draft.get("holds_until")
    if until is None and draft["kind"] in DEFAULT_DAYS:
        # Defaults run from Dan's said_at, never the date the writer catches up.
        until = _instant(said_at) + timedelta(days=DEFAULT_DAYS[draft["kind"]])
    if until is not None:
        until = _iso(until)
    return {"heading": draft["heading"], "level": 4, "kind": draft["kind"], "scope": draft["scope"],
            "state": "active", "said_at": said_at, "holds_until": until, "confirmed_at": None,
            "topic": topic, "programs": draft.get("programs") or [], "quotes": verified,
            "supersedes": list(dict.fromkeys(supersedes)), "superseded_by": None, "revoked": None,
            "written": {"by": by, "at": _iso(now), "run": run}}


def _message(subject: str, reason: str, by: str) -> str:
    return f"{subject}\n\nReason: {reason}\nLevel: 4\nWritten-By: {by}\n"


# @beacon[
#   id=memory-claims@cmd_claim_add,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Writes verified level-4 claims for the claim writer or a terminal: reads HEAD topics via read_topics and verifies quotations against the index, then submits a durable claim request through MemoryWriter whose pure applier re-reads HEAD topics under writer.lock, allocates CLM-YYYYMMDD-NNN ids, and commits exact topic files.,
# ]
def cmd_claim_add(args, cfg) -> int:
    """Verify quotations against the index, then commit through a durable claim request."""
    dry = getattr(args, "dry_run", False)
    category = seats.caller_category() if dry else _allowed(args)
    if category is None:
        return 1
    run = getattr(args, "run", None)
    if run:
        # Read before a nexus-data write, so an invalid run cannot hide a commit.
        json.loads(_run_file(cfg, run).read_text(encoding="utf-8"))
    payload = yaml.safe_load(Path(args.file).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("claims"), list):
        raise ValueError("a claim draft needs a claims list")
    repo, now = _repo(cfg), _now()
    by = _written_by(category) if category in {"terminal", "claim-writer"} else category
    topics = read_topics(repo)
    existing = {item["id"]: item for item in _all_claims(topics)}
    prepared_entries, refused = [], []
    preview_accepted, preview_superseded = [], []
    for n, draft in enumerate(payload["claims"], 1):
        try:
            claim = _prepare_claim(args.store, draft, topics, existing, now=now, by=by, run=run)
        except (ValueError, TypeError, KeyError) as error:
            reason = str(error)
            if "quotation" not in reason.lower():
                reason = "quotation draft refused: " + reason
            refused.append({"item": n, "heading": draft.get("heading") if isinstance(draft, dict) else None,
                            "reason": reason})
            continue
        slug = claim["topic"]
        if slug not in topics:
            header = "\n".join(line if line.startswith(">") else "> " + line
                               for line in str(draft["topic_header"]).splitlines())
            topics[slug] = {"title": draft["topic_title"], "header": header, "claims": []}
        prepared_entries.append({
            "item": n,
            "claim": claim,
            "topic_title": draft.get("topic_title"),
            "topic_header": draft.get("topic_header"),
        })
        preview_accepted.append(claim)
        topics[slug]["claims"].append(claim)
        for ident in claim["supersedes"]:
            old = existing[ident]
            old["state"] = "superseded"
            old["superseded_by"] = claim
            preview_superseded.append(ident)

    accepted, superseded, commit = [], [], None
    if dry:
        accepted, superseded = preview_accepted, preview_superseded
        if accepted:
            prefix = f"CLM-{now:%Y%m%d}-"
            occupied = [
                int(item["id"][len(prefix):])
                for item in _all_claims(topics)
                if isinstance(item.get("id"), str) and item["id"].startswith(prefix)
                and item["id"][len(prefix):].isdigit()
            ]
            counter = max(occupied, default=0)
            for claim in accepted:
                counter += 1
                claim["id"] = ids.format_id("CLM", now, counter)
            for item in _all_claims(topics):
                if isinstance(item.get("superseded_by"), dict):
                    item["superseded_by"] = item["superseded_by"]["id"]
    elif prepared_entries:
        mw = MemoryWriter(repo.path, Path(cfg["state_dir"]))
        req = mw.submit(
            "claim",
            f"claim:add:{run or 'terminal'}:{_milliseconds(now)}",
            {
                "action": "add",
                "claims": prepared_entries,
                "day": f"{now:%Y%m%d}",
                "run": run,
                "by": by,
                "reason": "oc.sh mem claim add",
            },
        )
        try:
            done = mw.complete(req["id"])
        except Queued as queued:
            _emit(args, {"queued": True, "request_id": queued.request_id, "identity": queued.identity},
                  f"queued · {queued.identity}")
            return 4
        res = done.get("result") or {}
        accepted = res.get("accepted") or []
        refused.extend(res.get("refused") or [])
        superseded = res.get("superseded") or []
        commit = None if done.get("commit") in (None, "noop") else done.get("commit")
    data = {"written": [] if dry else accepted, "accepted": accepted, "refused": refused,
            "superseded": superseded, "commit": commit, "dry_run": dry}
    if not dry:
        _record_run(cfg, run, written=accepted, refused=refused, superseded=superseded, commit=commit)
    lines = [f"{'Dry run: ' if dry else ''}{len(accepted)} claims accepted · {len(refused)} refused"
             + (f" · commit {commit}" if commit else "")]
    lines.extend(f"Refused item {item['item']}: {item['reason']}" for item in refused)
    lines.extend(f"{claim['id']} · {claim['topic']} · {claim['heading']}" for claim in accepted)
    _emit(args, data, "\n".join(lines))
    if accepted and not dry:
        _ingest("4")
    return 1 if refused else 0


def _find_claim(topics, ident):
    for topic in topics.values():
        for claim in topic["claims"]:
            if claim["id"] == ident:
                return claim
    raise ValueError(f"claim not found: {ident}")


def _change_claim(args, cfg, operation) -> int:
    category = _allowed(args)
    if category is None:
        return 1
    repo = _repo(cfg)
    topics = read_topics(repo)
    ident = getattr(args, "claim_id", None) or args.id
    claim = _find_claim(topics, ident)
    now, by = _now(), _written_by(category)
    req_payload = {
        "action": operation,
        "claim_id": ident,
        "topic": claim["topic"],
        "by": by,
        "message": _message(f"memory · L4 · {ident} · {operation}", f"oc.sh mem claim {operation}", by),
    }
    if operation == "revoke":
        req_payload.update(at=_iso(now), reason=args.reason, by_turn=getattr(args, "by_turn", None))
    else:
        turn = store.chunk_by_ref(args.store, args.by_turn)
        if turn is None or turn["level"] != 1 or turn["class"] != "said":
            _emit(args, {"error": "Confirmation needs a said level-1 turn."},
                  "Refused: confirmation needs a said level-1 turn.")
            return 1
        req_payload["confirmed_at"] = _iso(turn["event_ts"])
    mw = MemoryWriter(repo.path, Path(cfg["state_dir"]))
    req = mw.submit("claim", f"claim:{operation}:{ident}", req_payload)
    try:
        done = mw.complete(req["id"])
    except Queued as queued:
        _emit(args, {"queued": True, "request_id": queued.request_id, "identity": queued.identity},
              f"queued · {queued.identity}")
        return 4
    except RequestFailed as failed:
        raise ValueError(failed.error) from None
    sha = None if done.get("commit") in (None, "noop") else done.get("commit")
    updated = (done.get("result") or {}).get("claim") or claim
    _emit(args, {"claim": updated, "commit": sha}, f"{ident} · {operation} · commit {sha or 'unchanged'}")
    _ingest("4")
    return 0


def cmd_claim_revoke(args, cfg) -> int:
    """Keep the claim and its wording, recording its revocation and reason."""
    return _change_claim(args, cfg, "revoke")


def cmd_claim_confirm(args, cfg) -> int:
    """Record the date of Dan's confirming level-one turn."""
    return _change_claim(args, cfg, "confirm")


def cmd_claims_list(args, cfg) -> int:
    """Any caller may read HEAD; stale is computed and never persisted."""
    topics, now = read_topics(_repo(cfg)), _now()
    wanted = getattr(args, "state", "active")
    rows = []
    for claim in _all_claims(topics):
        if getattr(args, "topic", None) and claim["topic"] != args.topic:
            continue
        stale = _stale(claim, now)
        if wanted == "active" and (claim["state"] != "active" or stale):
            continue
        if wanted == "stale" and (claim["state"] != "active" or not stale):
            continue
        rows.append({**claim, "stale": stale})
    data = {"claims": rows, "topics": [{"slug": slug, "title": topic["title"], "header": topic["header"],
                                      "claims": len(topic["claims"])} for slug, topic in topics.items()]}
    text = "\n".join(f"{row['id']} · {row['kind']} · {row['scope']} · "
                     f"{'stale' if row['stale'] and row['state'] == 'active' else row['state']} · "
                     f"{row['holds_until'] or 'until replaced'} · {row['topic']} · {row['heading']}"
                     for row in rows) or "No claims in this selection."
    _emit(args, data, text)
    return 0


# @beacon[
#   id=memory-claims@cmd_claims_horizon,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Compiles the capped horizon from every topic file at Git HEAD via a durable horizon request through MemoryWriter; only the claim writer or a terminal may submit it.,
# ]
def cmd_claims_horizon(args, cfg) -> int:
    """Compile orientation, never evidence, through a durable horizon request."""
    category = _allowed(args)
    if category is None:
        return 1
    run = getattr(args, "run", None)
    if run:
        json.loads(_run_file(cfg, run).read_text(encoding="utf-8"))
    repo, now = _repo(cfg), _now()
    mw = MemoryWriter(repo.path, Path(cfg["state_dir"]))
    req = mw.submit(
        "horizon",
        f"horizon:{run or 'terminal'}",
        {"now_iso": _iso(now), "by": _written_by(category), "run": run, "reason": "oc.sh mem claims horizon"},
    )
    try:
        done = mw.complete(req["id"])
    except Queued as queued:
        _emit(args, {"queued": True, "request_id": queued.request_id, "identity": queued.identity},
              f"queued · {queued.identity}")
        return 4
    sha = None if done.get("commit") in (None, "noop") else done.get("commit")
    res = done.get("result") or {}
    active = int(res.get("active", 0))
    nbytes = int(res.get("bytes", 0))
    if run:
        _record_run(cfg, run, horizon=sha or repo.git(
            "log", "-1", "--format=%H", "--", "memory/horizon.md").strip())
    _emit(args, {"active": active, "commit": sha, "bytes": nbytes},
          f"Horizon · {active} active claims · {nbytes} bytes · commit {sha or 'unchanged'}")
    return 0


# @beacon[
#   id=memory-claims@build_digest,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Builds one Eastern day's ordered level-one digest with Manager context labelled separately paragraph classes and refs abbreviated pasted text ruling-answer marks and the company routing flag.,
# ]
def build_digest(db, day: str, *, since=None, until=None, company_pattern: str = "") -> str:
    """One §7.3 day; company matching sees full source paragraphs, not previews."""
    local_day = date.fromisoformat(day)
    start = datetime.combine(local_day, day_time(), NY)
    end = datetime.combine(local_day + timedelta(days=1), day_time(), NY)
    lower = max(_milliseconds(start), _milliseconds(since) if since is not None else 0)
    upper = min(_milliseconds(end), _milliseconds(until) if until is not None else _milliseconds(end))
    docs = db.execute("SELECT * FROM docs WHERE level=1 AND event_ts>=? AND event_ts<? "
                      "ORDER BY event_ts,key", (lower, upper)).fetchall()
    body, original = [], []
    for doc in docs:
        stamp = _instant(doc["event_ts"]).astimezone(NY)
        turn = doc["key"].rsplit("#", 1)[-1][:8]
        body.append(f"### {stamp:%H:%M %Z} · {doc['session']} · turn {turn} · {doc['key']}\n")
        chunks = db.execute("SELECT * FROM chunks WHERE doc_id=? ORDER BY seq", (doc["doc_id"],)).fetchall()
        context = next((row["text"][-600:] for row in chunks
                        if row["seq"] == 1 and row["class"] == "context"), "")
        body.append("> answering the Manager: " + context.replace("\n", "\n> ") + "\n")
        for chunk in chunks:
            if chunk["class"] == "context":
                continue
            text, cls, seq = chunk["text"], chunk["class"], chunk["seq"]
            original.append(text)
            ref = f"{doc['key']}¶{seq}"
            targets = db.execute("SELECT DISTINCT dst FROM edges WHERE src=? "
                                 "AND rel IN ('answers','confirms','overrules') ORDER BY dst", (ref,))
            marks = "".join(f" [answers {row['dst'].removeprefix('ruling:')}]" for row in targets
                            if row["dst"].startswith("ruling:DR-"))
            if cls == "pasted":
                body.append(f"[pasted ¶{seq} · {len(text):,} characters: {text[:200]}…]{marks}\n")
            else:
                body.append(f"[{cls} ¶{seq}]{marks} {text}\n")
    front = {"day": day, "turns": len(docs), "characters": sum(len(text) for text in original)}
    if company_pattern and re.search(company_pattern, "\n\n".join(original), re.I):
        front["company"] = True
    return "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True) + "---\n\n" + "\n".join(body)


def _inventory(topics, now) -> str:
    lines = ["# Claims inventory", "", "Active and stale claims (stale is computed, never stored):", ""]
    for claim in _all_claims(topics):
        if claim["state"] == "active":
            state = "stale" if _stale(claim, now) else "active"
            lines.append(f"{claim['id']} · {claim['kind']} · {claim['scope']} · {state} · "
                         f"{claim.get('holds_until') or 'until replaced'} · {claim['topic']} · {claim['heading']}")
    lines.extend(["", "## Topics", ""])
    lines.extend(f"{slug} · {topic['title']} · {len(topic['claims'])} claims"
                 for slug, topic in topics.items())
    return "\n".join(lines) + "\n"


def _quoted_spans(text):
    try:
        from memory.l2_sessions import quotation_spans
    except ImportError:
        # claims run also works while A2 has not landed. Once it is present,
        # its source reader owns span extraction, including relayed labels.
        pass
    else:
        return list(dict.fromkeys(span for _, span in quotation_spans(text)))
    spans = [match.group(1) for match in re.finditer(r'["“]([^"”\n]{20,})["”]', text)]
    block = []
    for line in [*text.splitlines(), ""]:
        if line.lstrip().startswith(">"):
            block.append(line.lstrip()[1:].strip())
        elif block:
            spans.append("\n".join(block))
            block = []
    return list(dict.fromkeys(spans))


def _l2_leads(db, since: int, until: int) -> str:
    docs = db.execute("SELECT * FROM docs WHERE level=2 AND "
                      "((event_ts>=? AND event_ts<?) OR (modified_ts>=? AND modified_ts<?)) "
                      "ORDER BY coalesce(modified_ts,event_ts),key", (since, until, since, until)).fetchall()
    if not docs:
        return "No level-2 leads are indexed in this window.\n"
    lines = ["# Level-2 leads", "", "Leads only: every claim still quotes level 1.", ""]
    for doc in docs:
        lines.append(f"## {doc['title'] or '(untitled)'} · {doc['ap'] or 'no AP-ID'} · "
                     f"{doc['session'] or 'no session'} · ref {doc['key']}")
        paragraphs = db.execute("SELECT seq,text FROM chunks WHERE doc_id=? AND class!='context' "
                                "ORDER BY seq", (doc["doc_id"],)).fetchall()
        spans = []
        for chunk in paragraphs:
            ref = f"{doc['key']}¶{chunk['seq']}"
            # A2 owns the verified edges. Use those refs when present; expose
            # unverified quotation spans too, so the writer sees leads not hits.
            edges = db.execute("SELECT * FROM edges WHERE src IN (?,?) AND rel IN ('quotes','relays')",
                               (ref, doc["key"])).fetchall()
            for edge in edges:
                meta = json.loads(edge["meta_json"])
                span = meta.get("text") or meta.get("quote") or meta.get("span")
                if span:
                    spans.append((str(span), edge["dst"] if edge["how"] == "verified" else None))
            for span in _quoted_spans(chunk["text"]):
                found = quote.find(db, span, session=doc["session"])
                spans.append((span, found.ref if found.found else None))
        seen = set()
        for span, target in spans:
            if span in seen:
                continue
            seen.add(span)
            lines.append(f"- {json.dumps(span, ensure_ascii=False)} · "
                         + (f"✓ {target}" if target else "✗ not found"))
        if not spans:
            lines.append("No quotation spans in the indexed page.")
        lines.append("")
    return "\n".join(lines) + "\n"


def _previous_runs(cfg) -> list[dict]:
    root = Path(cfg["state_dir"]).expanduser() / "claims/runs"
    return [json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(root.glob("CW-*/run.json"), reverse=True)]


def _window(since, previous, now) -> tuple[int, int]:
    if since is not None:
        match = re.fullmatch(r"([1-7])d", since)
        if not match:
            raise ValueError("--since must be 1d through 7d")
        start = now - timedelta(days=int(match.group(1)))
    else:
        prior = _instant(previous["until"]) if previous else now - timedelta(days=1)
        start = max(now - timedelta(days=7), min(prior, now - timedelta(days=1)))
    return _milliseconds(start), _milliseconds(now)


def _first_message(data, folder: Path, cfg, execution_id: str) -> str:
    launcher = "bash " + shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
    helper_launcher = shlex.quote(str(stable_entry("scripts/oc_seat.sh", origin=__file__)))
    settings = cfg.get("seats", {})
    helper = settings.get("helper_agent", "quick-ds41ollama-flash")
    company = settings.get("company_helper_agent", "quick-haiku55-high")
    working = cfg.get("workflowy", {}).get("working_parent")
    run = data["run"]
    lines = [
        f"Run {run}. Your session id is {execution_id}.",
        f"Run folder: {folder}",
        f"Window: {_iso(data['since'])} through {_iso(data['until'])}.",
        f"Extraction helper: {helper}. Company helper: {company}.",
        f"Working-pages node for helper sockets: {working}.",
        "", "Read inventory.md and l2-leads.md, and horizon.md if present, in this run folder.",
        "Digests (each paragraph ref is its turn's doc key followed by ¶ and its printed paragraph number):",
    ]
    for digest in data["digests"]:
        lines.append(f"- {digest['path']} · {digest['characters']:,} characters · {digest['bytes']:,} bytes · "
                     f"company: {str(digest['company']).lower()} · helper agent {digest['agent']} · "
                     f"filled helper prompt {digest['helper_prompt']} · output {digest['output']}")
    lines.extend([
        "", "Helper procedure:",
        "1. Read each filled helper prompt above. Capture a socket under the working-pages node with "
        "anchor.point.capture (ap_id: auto), its note the filled extract prompt.",
        f'2. Start it: bash {helper_launcher} quick --agent ‹that digest\'s agent› --socket "[ap:H]" '
        f"--parent-seat {execution_id} --no-wait",
        f"3. Wait on each helper with bash {helper_launcher} wait ‹helper id› --max 540, "
        "in the background (exit 2 = still running: wait again).",
        "4. Never end the turn while a helper runs with no wait on it.",
        "5. Read each candidates/‹day›.yaml when its helper is done.",
        "A window under 150,000 characters you may extract yourself.",
        "", "Write drafts/claims.yaml in this format (topic_title and topic_header are needed for a new topic):",
        "```yaml",
        "claims:",
        "  - topic: audits-and-findings",
        '    topic_title: "Audits and findings"',
        '    topic_header: "Three to five lines in your words describing this thread."',
        '    heading: "Your sentence of what Dan decided"',
        "    kind: rule",
        "    scope: standing",
        "    holds_until: null",
        '    programs: ["[ap:31RYU5]"]',
        '    quotes: [{ref: "h:‹History key›#‹turn id›¶3", text: "His exact words from that paragraph"}]',
        "    supersedes: []",
        "```",
        "", "Commands (absolute launcher for this checkout):",
        f"{launcher} mem claim add --run {run} --file {shlex.quote(str(folder / 'drafts/claims.yaml'))}",
        f"{launcher} mem claims horizon --run {run}",
        f"{launcher} mem claims finish --run {run}",
        f'{launcher} mem search "‹words›" --levels 1,2,4',
        f'{launcher} mem show "‹ref›"',
        f'{launcher} mem verify "‹exact quotation›" --source "‹ref›"',
        "", "Extract, judge with hindsight, write the real claims, compile horizon, then finish.",
        "If none are worth a claim, say so in your final account; still compile horizon and finish.",
        "Your final account names the helpers, claims written and refused, and the horizon commit.",
    ])
    return "\n".join(lines) + "\n"


def _summary(data) -> str:
    counts = data.get("counts") or {}
    return (f"{data['run']} · {data['state']} · seat {data.get('session') or 'not started'}\n"
            f"Claims written: {counts.get('written', 0)} · refused: {counts.get('refused', 0)} · "
            f"superseded: {counts.get('superseded', 0)} · topics: {', '.join(counts.get('topics', [])) or 'none'}\n"
            f"Horizon commit: {data.get('horizon_commit') or 'none'}")


def _start_run(args, cfg):
    import oc_claude
    from oc_backend import SeatError

    previous = _previous_runs(cfg)
    if previous and previous[0].get("session"):
        try:
            busy = oc_claude.status(previous[0]["session"])["busy"]
        except SeatError as error:
            _emit(args, {"error": str(error)}, f"Claim-writer status failed: {error}")
            return 3, None
        if busy:
            _emit(args, {"skipped": True, "run": previous[0]["run"], "session": previous[0]["session"]},
                  f"Claim writer {previous[0]['session']} is still busy; no new run started.")
            return 0, None
    now = _now()
    since, until = _window(getattr(args, "since", None), previous[0] if previous else None, now)
    root = Path(cfg["state_dir"]).expanduser() / "claims/runs"
    stamp = now
    run = ids.format_run_id("CW", stamp)
    while (root / run).exists():
        stamp += timedelta(seconds=1)
        run = ids.format_run_id("CW", stamp)
    folder = (root / run).resolve()
    folder.mkdir(parents=True)
    path = folder / "run.json"
    data = {"run": run, "since": since, "until": until, "session": None, "state": "starting",
            "started_at": _milliseconds(now), "finished_at": None,
            "counts": {"written": 0, "refused": 0, "superseded": 0, "topics": []}}
    _save_json(path, data)
    try:
        _ingest("1,2")
        repo = _repo(cfg)
        (folder / "inventory.md").write_text(_inventory(read_topics(repo), now), encoding="utf-8")
        (folder / "l2-leads.md").write_text(_l2_leads(args.store, since, until), encoding="utf-8")
        horizon = repo.show("memory/horizon.md")
        if horizon is not None:
            (folder / "horizon.md").write_text(horizon, encoding="utf-8")
        for name in ("candidates", "drafts", "helpers"):
            (folder / name).mkdir()
        extract_root = REPO if REPO != _DEFAULT_REPO else latest_published_root(__file__)
        extract = (extract_root / "agents/memory/claim-extract.md").read_text(encoding="utf-8")
        first_day = _instant(since).astimezone(NY).date()
        last_day = _instant(until - 1).astimezone(NY).date()
        digests = []
        settings = cfg.get("seats", {})
        day = first_day
        while day <= last_day:
            text = build_digest(args.store, day.isoformat(), since=since, until=until,
                                company_pattern=cfg.get("company_pattern", ""))
            digest = folder / f"digest-{day}.md"
            digest.write_text(text, encoding="utf-8")
            front = yaml.safe_load(text.split("---", 2)[1])
            output = folder / f"candidates/{day}.yaml"
            helper_prompt = folder / f"helpers/extract-{day}.md"
            helper_prompt.write_text(extract.replace("‹digest path›", str(digest)).replace(
                "‹output path›", str(output)), encoding="utf-8")
            company = front.get("company", False)
            agent = settings.get("company_helper_agent", "quick-haiku55-high") if company else settings.get(
                "helper_agent", "quick-ds41ollama-flash")
            digests.append({"day": day.isoformat(), "path": str(digest), "characters": len(text),
                            "bytes": len(text.encode("utf-8")), "turns": front["turns"], "company": company,
                            "agent": agent, "helper_prompt": str(helper_prompt), "output": str(output)})
            day += timedelta(days=1)
        data["digests"] = digests
        _save_json(path, data)

        def message(execution_id):
            data["session"] = execution_id
            _save_json(path, data)
            return _first_message(data, folder, cfg, execution_id)

        receipt = seats.start_seat("claim-writer", folder, message,
                                   **cfg["seats"]["claim_writer"], extra_labels={"run": run})
        data = json.loads(path.read_text(encoding="utf-8"))
        data["session"] = receipt["execution_id"]
        if data["state"] == "starting":
            data["state"] = "running"
        _save_json(path, data)
        return 0, data
    except Exception as error:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(state="failed", finished_at=_milliseconds(_now()), error=str(error))
        _save_json(path, data)
        _emit(args, data, f"{run} failed: {error}")
        return (3 if isinstance(error, SeatError) else 1), None


# @beacon[
#   id=memory-claims@cmd_claims_run,
#   slice_labels=opc-memory,opc-addressing,
#   kind=ast,
#   comment=Any caller may start one unattended claim-writer run after ingesting levels one and two; builds Eastern-day digests filled helper prompts and HEAD inventory launches the explicitly configured frontier seat and reports SeatError as exit three without retry.,
# ]
def cmd_claims_run(args, cfg) -> int:
    """One run at a time; no caller restriction and no vector prerequisite."""
    import oc_claude

    folder = Path(cfg["state_dir"]).expanduser() / "claims"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _emit(args, {"skipped": True}, "A claim-writer run is being started; no new run started.")
            return 0
        code, data = _start_run(args, cfg)
    if data is None:
        return code
    wait_command = ("bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh "
                    f"wait {data['session']} --max 540")
    if getattr(args, "no_wait", False):
        _emit(args, {**data, "wait_command": wait_command}, _summary(data) + "\nWait: " + wait_command)
        return 0
    while True:
        code = oc_claude.wait(data["session"], max_s=540, out=lambda line: print(line, file=sys.stderr))
        if code != 2:
            break
    data = json.loads(_run_file(cfg, data["run"]).read_text(encoding="utf-8"))
    _emit(args, data, _summary(data))
    return 0 if code == 0 and data["state"] == "finished" else 1


def cmd_claims_finish(args, cfg) -> int:
    """Close the run with its actual command receipts, never inferred claims."""
    if _allowed(args) is None:
        return 1
    path = _run_file(cfg, args.run)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(state="finished", finished_at=_milliseconds(_now()))
    data.setdefault("counts", {"written": 0, "refused": 0, "superseded": 0, "topics": []})
    _save_json(path, data)
    _emit(args, data, _summary(data))
    return 0
