"""Level-four claims and the dedicated claim-writer run (spec §7).

``claims.sqlite3`` is the sole authority for claims and runs; the committed
``nexus-data/memory/claims/*.md`` files are a strictly one-way S10 render of it.
Command handlers follow oc_mem's ``fn(args, cfg) -> int`` convention. Only the
quotation text is Dan's; headings are the writer's.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time as day_time, timedelta, timezone
import fcntl
import hashlib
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
from anchor_ids import parse_handle as _parse_handle
from memory import formats, ids as memory_ids, quote, seats, store, vocab
from memory.claims_store import ClaimsStore, RunNotRunningError
from memory.gitwriter import MemoryWriter, Queued, RequestFailed
from published_source import latest_published_root, stable_entry

REPO = Path(__file__).resolve().parents[2]
_DEFAULT_REPO = REPO
NY = ZoneInfo("America/New_York")
_VOCAB = vocab.load_vocab()
KINDS = set(_VOCAB.claim_kinds)
SCOPES = set(_VOCAB.claim_scopes)
DEFAULT_DAYS = dict(_VOCAB.claim_default_days)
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


def _caller_identity(*, room=None, env=None) -> tuple[str, str | None]:
    """Identify level-4 writer caller strictly via I-3 session_identity + Room.session(sid)."""
    from engine import identity

    try:
        sid = identity.session_identity(env)
    except identity.IdentityRefused as err:
        if err.code == "no_identity":
            return "terminal", None
        raise

    owned_store = None
    target_room = room
    if target_room is None:
        from engine.room import Room
        from engine.store import Store

        owned_store = Store.open()
        target_room = Room(owned_store)
    try:
        ans = target_room.session(sid, live=False)
    finally:
        if owned_store is not None:
            owned_store.close()
    if isinstance(ans, dict) and ans.get("ok") is True and isinstance(ans.get("data"), dict):
        if ans["data"].get("started_by_job") == "job:oc-mem-claims":
            return "claim-writer", sid
    return "other", sid


def _allowed(args, *, room=None, env=None) -> tuple[str, str | None] | None:
    category, sid = _caller_identity(room=room, env=env)
    if category in {"claim-writer", "terminal"}:
        return category, sid
    detail = f"{category} ({sid})" if sid else category
    _emit(args, {"error": f"Only the claim writer or a terminal may write level 4; caller is {detail}."},
          f"Refused: only the claim writer or a terminal may write level 4; caller is {detail}.")
    return None


def _written_by(category: str, sid: str | None = None) -> str:
    if category == "terminal":
        return "terminal"
    return "claim-writer " + str(sid or "unknown session")


def _repo(cfg) -> Repo:
    path = cfg.get("nexus_data")
    if not path:
        from oc_export import load_settings
        path = load_settings().repository
    return Repo(Path(path).expanduser())


def _claims_store(cfg) -> ClaimsStore:
    """The one durable authority for claims and claim-writer runs."""
    return ClaimsStore.from_config(cfg)


def _stale(claim, now) -> bool:
    return bool(claim.get("holds_until") and _instant(claim["holds_until"]) < now)


def _record_run(cfg, run, *, written=(), refused=(), superseded=(), commit=None, horizon=None):
    """Accumulate one command's receipts in the durable run row."""
    if not run:
        return
    with _claims_store(cfg) as claims:
        record = claims.get_run(memory_ids.parse_id(run, expected_kind="CW").canonical)
        if record is None:
            return
        counts = record.get("counts") or {}
        for key, rows in (("written", written), ("refused", refused), ("superseded", superseded)):
            counts[key] = int(counts.get(key) or 0) + len(rows)
        counts["topics"] = sorted(set(counts.get("topics") or [])
                                  | {row["topic"] for row in written})
        batches = list(record.get("batches") or [])
        if written or refused:
            batches.append({
                "at": _milliseconds(_now()), "written": list(written), "refused": list(refused),
                "superseded": list(superseded), "commit": commit,
            })
        summary = {"counts": counts, "batches": batches}
        if horizon is not None:
            summary["horizon_commit"] = horizon
        claims.update_run(record["run"], summary=summary)


def _ingest(levels: str) -> None:
    """Refresh through the checkout's launcher; an unbuilt A2 is not a failure."""
    command = ["bash", str(REPO / "scripts/oc.sh"), "mem", "ingest",
               "--levels", levels, "--no-embed"]
    done = subprocess.run(command, capture_output=True, text=True)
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
    book = vocab.load_vocab()
    if not isinstance(draft, dict):
        raise ValueError("quotation draft must be a mapping")
    quotes = draft.get("quotes")
    if not isinstance(quotes, list) or not quotes:
        raise ValueError("at least one quotation is required")
    verified = [_verified_quote(db, item) for item in quotes]
    topic = draft.get("topic", "")
    if not isinstance(topic, str) or len(topic) > 40 or not TOPIC.fullmatch(topic):
        raise ValueError("quotation draft needs a kebab-case topic of at most 40 characters")
    if draft.get("kind") not in book.claim_kinds or draft.get("scope") not in book.claim_scopes:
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
    programs = []
    for value in draft.get("programs") or []:
        handle = _parse_handle(value)
        if handle.kind != "ap":
            raise ValueError(f"quotation draft program must be an [ap:CORE] handle: {value!r}")
        programs.append(handle.canonical)
    said_at = max((item["said_at"] for item in verified), key=_instant)
    until = draft.get("holds_until")
    if until is None and draft["kind"] in book.claim_default_days:
        # Defaults run from Dan's said_at, never the date the writer catches up.
        until = _instant(said_at) + timedelta(days=book.claim_default_days[draft["kind"]])
    if until is not None:
        until = _iso(until)
    body = draft.get("body")
    if not isinstance(body, str) or not body.strip():
        body = "\n\n".join(item["text"] for item in verified) or draft["heading"]
    return {"heading": draft["heading"], "body": body, "level": 4, "kind": draft["kind"],
            "scope": draft["scope"], "state": "active", "said_at": said_at,
            "holds_until": until, "confirmed_at": None, "topic": topic,
            "programs": programs, "quotes": verified,
            "supersedes": list(dict.fromkeys(supersedes)), "superseded_by": None, "revoked": None,
            "written": {"by": by, "at": _iso(now), "run": run}}


def _message(subject: str, reason: str, by: str) -> str:
    return f"{subject}\n\nReason: {reason}\nLevel: 4\nWritten-By: {by}\n"


@dataclass(frozen=True)
class DigestBundle:
    """One Eastern day's digest: its identity, counts and the exact Markdown written."""

    day: str
    turns: int
    characters: int
    company: bool
    markdown: str


# @beacon[
#   id=memory-claims@cmd_claim_add,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Writes verified level-4 claims for the claim writer (I-3 started_by_job='job:oc-mem-claims') or a terminal: verifies quotations against the index, enforces mem_claim_runs.state='running' whenever --run is supplied (refusing run_not_running), commits rows to claims.sqlite3 first, then submits one strictly one-way S10 topic render request whose applier reads only ClaimsStore.,
# ]
def cmd_claim_add(args, cfg, *, room=None, env=None) -> int:
    """Verify quotations against the index, commit to SQLite, then request a one-way render."""
    dry = getattr(args, "dry_run", False)
    if dry:
        category, sid = _caller_identity(room=room, env=env)
    else:
        allowed = _allowed(args, room=room, env=env)
        if allowed is None:
            return 1
        category, sid = allowed
    run = getattr(args, "run", None)
    payload = yaml.safe_load(Path(args.file).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("claims"), list):
        raise ValueError("a claim draft needs a claims list")
    repo, now = _repo(cfg), _now()
    by = _written_by(category, sid) if category in {"terminal", "claim-writer"} else category
    day = f"{now:%Y%m%d}"
    with _claims_store(cfg) as claims:
        if run:
            canonical_run = memory_ids.parse_id(run, expected_kind="CW").canonical
            claims.require_running(canonical_run)
        topics = {topic["slug"]: topic for topic in claims.list_topics()}
        existing = {claim["id"]: claim for claim in claims.list_claims()}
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
                topics[slug] = {"slug": slug, "title": draft.get("topic_title"), "claims": 0}
            prepared_entries.append({
                "item": n,
                "claim": claim,
                "topic_title": draft.get("topic_title"),
                "topic_header": draft.get("topic_header"),
            })
            preview_accepted.append(claim)
            for ident in claim["supersedes"]:
                existing[ident]["state"] = "superseded"
                preview_superseded.append(ident)
        accepted, superseded, commit = [], [], None
        if dry:
            accepted, superseded = preview_accepted, preview_superseded
            if accepted:
                counter = int(claims.next_claim_id(day).rsplit("-", 1)[1])
                for claim in accepted:
                    claim["id"] = memory_ids.format_id("CLM", day, counter)
                    counter += 1
                for item in existing.values():
                    if isinstance(item.get("superseded_by"), dict):
                        item["superseded_by"] = item["superseded_by"]["id"]
        elif prepared_entries:
            res = claims.add_claims(prepared_entries, day=day, now_ms=_milliseconds(now))
            accepted = res["accepted"]
            refused.extend(res["refused"])
            superseded = res["superseded"]
            changed = res["changed_slugs"]
            topic_headers = {entry["claim"]["topic"]: entry["topic_header"]
                             for entry in prepared_entries if entry.get("topic_header")}
            mw = MemoryWriter(repo.path, Path(cfg["state_dir"]))
            req = mw.submit(
                "claim",
                f"claim:render:{run or 'terminal'}:{_milliseconds(now)}",
                {
                    "action": "render_topics",
                    "slugs": changed,
                    "topics": changed,
                    "target_slug": changed[0] if len(changed) == 1 else None,
                    "topic_headers": topic_headers,
                    "claims_db_path": str(claims.path),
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


def _change_claim(args, cfg, operation, *, room=None, env=None) -> int:
    allowed = _allowed(args, room=room, env=env)
    if allowed is None:
        return 1
    category, sid = allowed
    ident = getattr(args, "claim_id", None) or getattr(args, "id", None)
    now, by = _now(), _written_by(category, sid)
    with _claims_store(cfg) as claims:
        if claims.get_claim(ident) is None:
            raise ValueError(f"claim not found: {ident}")
        if operation == "revoke":
            updated = claims.revoke_claim(
                ident, revoked_at=_iso(now), reason=args.reason, now_ms=_milliseconds(now))
        else:
            turn = store.chunk_by_ref(args.store, args.by_turn)
            if turn is None or turn["level"] != 1 or turn["class"] != "said":
                _emit(args, {"error": "Confirmation needs a said level-1 turn."},
                      "Refused: confirmation needs a said level-1 turn.")
                return 1
            updated = claims.confirm_claim(
                ident, confirmed_at=_iso(turn["event_ts"]), now_ms=_milliseconds(now))
        req_payload = {
            "action": "render_topics",
            "claim_id": ident,
            "topic": updated["topic"],
            "target_slug": updated["topic"],
            "slugs": [updated["topic"]],
            "topics": [updated["topic"]],
            "claims_db_path": str(claims.path),
            "by": by,
            "message": _message(f"memory · L4 · {ident} · {operation}",
                                f"oc.sh mem claim {operation}", by),
        }
        mw = MemoryWriter(_repo(cfg).path, Path(cfg["state_dir"]))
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
    """Any caller may read the durable store; stale is computed and never persisted."""
    now = _now()
    with _claims_store(cfg) as claims:
        topics = claims.list_topics()
        rows = []
        for claim in claims.list_claims():
            if getattr(args, "topic", None) and claim["topic"] != args.topic:
                continue
            stale = _stale(claim, now)
            if getattr(args, "state", "active") == "active" and (claim["state"] != "active" or stale):
                continue
            if getattr(args, "state", "active") == "stale" and (claim["state"] != "active" or not stale):
                continue
            rows.append({**claim, "stale": stale})
        listing = [{"slug": topic["slug"], "title": topic["title"],
                    "header": claims.topic_payload(topic["slug"])["header"],
                    "claims": topic["claims"]} for topic in topics]
    data = {"claims": rows, "topics": listing}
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
#   comment=Compiles the capped horizon strictly from claims.sqlite3 through one durable horizon request whose applier reads only ClaimsStore; only the claim writer or a terminal may submit it.,
# ]
def cmd_claims_horizon(args, cfg, *, room=None, env=None) -> int:
    """Compile orientation, never evidence, through a durable horizon request."""
    allowed = _allowed(args, room=room, env=env)
    if allowed is None:
        return 1
    category, sid = allowed
    run = getattr(args, "run", None)
    repo, now = _repo(cfg), _now()
    with _claims_store(cfg) as claims:
        if run and claims.get_run(memory_ids.parse_id(run, expected_kind="CW").canonical) is None:
            raise ValueError(f"claim-writer run not found: {run}")
        mw = MemoryWriter(repo.path, Path(cfg["state_dir"]))
        req = mw.submit(
            "horizon",
            f"horizon:{run or 'terminal'}",
            {"action": "render_horizon", "claims_db_path": str(claims.path),
             "now_iso": _iso(now), "by": _written_by(category, sid), "run": run,
             "reason": "oc.sh mem claims horizon"},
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
#   comment=Builds one Eastern day's ordered level-one digest with Manager context labelled separately paragraph classes and refs abbreviated pasted text ruling-answer marks and the company routing flag, returned as a typed DigestBundle so no frontmatter is re-parsed.,
# ]
def build_digest(db, day: str, *, since=None, until=None,
                 company_pattern: str = "") -> DigestBundle:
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
    characters = sum(len(text) for text in original)
    company = bool(company_pattern and re.search(company_pattern, "\n\n".join(original), re.I))
    front = {"day": day, "turns": len(docs), "characters": characters}
    if company:
        front["company"] = True
    markdown = "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True) + "---\n\n" + "\n".join(body)
    return DigestBundle(day=day, turns=len(docs), characters=characters,
                        company=company, markdown=markdown)


def _inventory(claims, now) -> str:
    lines = ["# Claims inventory", "", "Active and stale claims (stale is computed, never stored):", ""]
    for claim in claims.list_claims():
        if claim["state"] == "active":
            state = "stale" if _stale(claim, now) else "active"
            lines.append(f"{claim['id']} · {claim['kind']} · {claim['scope']} · {state} · "
                         f"{claim.get('holds_until') or 'until replaced'} · {claim['topic']} · {claim['heading']}")
    lines.extend(["", "## Topics", ""])
    lines.extend(f"{topic['slug']} · {topic['title']} · {topic['claims']} claims"
                 for topic in claims.list_topics())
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


# A claims day starts at 12:30 UTC (07:30 EST); the hourly timer fires at :30.
_DAY_STARTS = day_time(12, 30)
# Dan's third approved timeout ([ap:MGS0KW]): 1-hour cutoff on oc-mem-claims with no data loss.
_CUTOFF = timedelta(hours=1)


def _send_notice(key: str, body: str, *, store_handle=None, env=None, send_notice=None) -> dict:
    """Send one keyed act-2 notice to role:primary through Core Mail.send (job:oc-mem-claims)."""
    if send_notice is not None:
        return send_notice(key=key, body=body, to="role:primary")
    from engine.msg.store import Mail
    from engine.store import Store

    owned = None
    target_store = store_handle
    if target_store is None:
        owned = Store.open()
        target_store = owned
    try:
        row, created = Mail(target_store).send(
            kind="notice",
            to="role:primary",
            key=key,
            body=body,
            act="notice",
            env=env,
            attested_actor=True,
        )
        return {"ok": True, "message_id": row["id"], "created": created, "key": key}
    finally:
        if owned is not None:
            owned.close()


def _close_claims_session(
    session_id: str,
    *,
    store_handle=None,
    room=None,
    host=None,
    env=None,
    close_session=None,
) -> dict:
    """Invoke Core listed-job 'close' on a session with started_by_job='job:oc-mem-claims'."""
    if close_session is not None:
        return close_session(session_id)
    import oc_backend
    import oc_client
    from engine.room import Room
    from engine.state import StateRefused, close_write_modules, sessions as state_sessions
    from engine.store import Store

    owned = None
    target_store = store_handle
    target_room = room
    if target_store is None:
        owned = Store.open()
        target_store = owned
    if target_room is None:
        target_room = Room(target_store)
    try:
        sess_ans = target_room.session(session_id, live=False)
        if not isinstance(sess_ans, dict) or sess_ans.get("ok") is not True or not isinstance(sess_ans.get("data"), dict):
            err = (sess_ans or {}).get("error") if isinstance(sess_ans, dict) else {}
            return {
                "ok": False,
                "code": (err or {}).get("code") or "no_session_row",
                "message": (err or {}).get("message") or f"session {session_id!r} has no row",
            }
        engine = sess_ans["data"]["engine"]
        try:
            with target_store.write(close_write_modules()) as tx:
                state_sessions.request_close(tx, session=session_id, attested_actor=True, env=env)
                closed_ans = target_room.session(session_id, tx=tx, live=False)
        except StateRefused as exc:
            return {"ok": False, "code": exc.code, "message": exc.message}
        generation = closed_ans["data"]["generation"]
        state_sessions.wait_for_no_passing(target_store, session=session_id)
        if engine == "opencode":
            oc_client.oc_interrupt(session_id)
        elif engine == "claude":
            conn = host if host is not None else oc_backend.HostConnection(oc_backend.host_socket(), wait=True)
            conn.call("close_session", session_id=session_id, generation=generation)
        elif engine == "antigravity":
            conn = host if host is not None else oc_backend.HostConnection(oc_backend.host_socket(), wait=True)
            conn.call("antigravity", operation="close", session_id=session_id, generation=generation)
        return {"ok": True, "session": session_id, "engine": engine}
    finally:
        if owned is not None:
            owned.close()


def _window(since, previous, now) -> tuple[int, int]:
    """Compute [since, until]; default anchors strictly on the newest finished run only."""
    if since is not None:
        match = re.fullmatch(r"([1-7])d", since)
        if not match:
            raise ValueError("--since must be 1d through 7d")
        start = now - timedelta(days=int(match.group(1)))
    else:
        runs = [previous] if isinstance(previous, dict) else (previous or ())
        anchor = next((run for run in runs if run.get("state") == "finished"), None)
        prior = _instant(anchor["until"]) if anchor else now - timedelta(days=1)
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
        "inventory.md holds every claim already written, a cut-off earlier run's included: never write one again.",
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
        f"When done, close this seat last with: {launcher} card --done --covers M-‹id› --close",
    ])
    return "\n".join(lines) + "\n"


def _summary(data) -> str:
    counts = data.get("counts") or {}
    return (f"{data['run']} · {data['state']} · seat {data.get('session') or 'not started'}\n"
            f"Claims written: {counts.get('written', 0)} · refused: {counts.get('refused', 0)} · "
            f"superseded: {counts.get('superseded', 0)} · topics: {', '.join(counts.get('topics', [])) or 'none'}\n"
            f"Horizon commit: {data.get('horizon_commit') or 'none'}")


# @beacon[
#   id=memory-claims@_start_run,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Start one unattended claim-writer run under run.lock using bounded mem_claim_runs queries, hourly done-today skip, Room/I-9/close_requested_at predecessor check and Dan's [ap:MGS0KW] 1-hour Core close cutoff across Claude/Neon/OpenCode, keyed act-2 role:primary notices, finished-only window anchoring (Condition 3a), full digest + inventory.md rebuild (Condition 3b), synchronous U2-P5 launch, and monotone post-start session writeback.,
# ]
def _start_run(
    args,
    cfg,
    *,
    store_handle=None,
    room=None,
    host=None,
    env=None,
    close_session=None,
    send_notice=None,
    dispatch=None,
    check_policy=None,
    resolve_backend=None,
    ingest_fn=None,
):
    from oc_backend import SeatError

    now = _now()
    now_ms = _milliseconds(now)
    day_start = datetime.combine(now.date(), _DAY_STARTS, timezone.utc)
    if day_start > now:
        day_start -= timedelta(days=1)

    owned_store = None
    target_store = store_handle
    target_room = room

    def _ensure_room():
        nonlocal owned_store, target_store, target_room
        if target_room is None:
            from engine.room import Room
            from engine.store import Store

            if target_store is None:
                owned_store = Store.open()
                target_store = owned_store
            target_room = Room(target_store)
        return target_room

    claims = _claims_store(cfg)
    try:
        # 1. Hourly check-and-retry ([ap:MGS0KW] Choice 1): skip once a run finished today;
        # an explicit --since always runs.
        if getattr(args, "since", None) is None and claims.has_finished_since(_milliseconds(day_start)):
            _emit(args, {"skipped": True, "reason": "finished today"},
                  "A claim-writer run already finished today; no new run started.")
            return 0, None

        # 2. Interrupted 'starting' rows (launcher exited before writeback): honest state + notice.
        for stale in claims.interrupted_starting():
            stale_run = stale["run"]
            claims.mark_failed_null_session(
                stale_run,
                finished_at_ms=now_ms,
                error="launcher_exited_before_writeback",
            )
            _send_notice(
                f"claims-launch-unrecorded:{stale_run}",
                f"Memory claims: run {stale_run} exited before recording its session id "
                "(launcher_exited_before_writeback); marked failed and proceeding to start a new run.",
                store_handle=target_store,
                env=env,
                send_notice=send_notice,
            )

        # 3. Bounded active / awaiting-drain predecessor check & Dan's 1-hour cutoff ([ap:MGS0KW] Choice 2).
        for prev in claims.active_or_awaiting_drain():
            prev_run = prev["run"]
            prev_state = prev["state"]
            prev_sid = prev["session"]
            r = _ensure_room()
            sess_ans = r.session(prev_sid, live=True)
            if not isinstance(sess_ans, dict) or sess_ans.get("ok") is not True or not isinstance(sess_ans.get("data"), dict):
                err = (sess_ans or {}).get("error") if isinstance(sess_ans, dict) else {"message": str(sess_ans)}
                _emit(args, {"error": err, "run": prev_run, "session": prev_sid},
                      f"Claim-writer session read for {prev_sid} ({prev_run}) failed: {err}")
                return 3, None
            sdata = sess_ans["data"]
            engine = sdata.get("engine")
            proc = sdata.get("process")
            close_req = sdata.get("close_requested_at")
            age = now - _instant(prev["started_at"])
            minutes = int(age.total_seconds() // 60)

            if engine in ("claude", "antigravity"):
                if prev_state == "running":
                    if proc == "alive":
                        if age < _CUTOFF:
                            _emit(args, {"skipped": True, "run": prev_run, "session": prev_sid},
                                  f"Claim writer {prev_sid} ({prev_run}) is still working, {minutes} minutes in; no new run started.")
                            return 0, None
                        closed = _close_claims_session(
                            prev_sid,
                            store_handle=target_store,
                            room=r,
                            host=host,
                            env=env,
                            close_session=close_session,
                        )
                        if not closed.get("ok"):
                            _emit(args, {"error": closed, "run": prev_run, "session": prev_sid},
                                  f"Claim-writer close of {prev_sid} refused: "
                                  f"{closed.get('code')}: {closed.get('message')}; no new run started.")
                            return 3, None
                        why = f"timed out: session {prev_sid} closed via job:oc-mem-claims at {minutes} minutes"
                        claims.mark_timed_out(prev_run, error=why)
                        _send_notice(
                            f"claims-timed-out:{prev_run}",
                            f"Memory claims: run {prev_run} ({prev_sid}) hit the 1-hour cutoff and was closed "
                            "via job:oc-mem-claims; marked timed_out. The next hourly tick starts cleanly once gone.",
                            store_handle=target_store,
                            env=env,
                            send_notice=send_notice,
                        )
                        _emit(args, {"timed_out": True, "run": prev_run, "session": prev_sid},
                              f"Claim writer {prev_sid} ({prev_run}) closed at 1-hour cutoff; marked timed_out.")
                        return 0, None
                    if proc == "gone":
                        claims.update_run(
                            prev_run,
                            state="failed",
                            finished_at_ms=now_ms,
                            error="session_gone_without_finishing",
                        )
                        _send_notice(
                            f"claims-unfinished:{prev_run}",
                            f"Memory claims: run {prev_run} ({prev_sid}) is gone without finishing; "
                            "marked failed and starting a new run now over the same days.",
                            store_handle=target_store,
                            env=env,
                            send_notice=send_notice,
                        )
                        continue
                    _emit(args, {"error": "process_not_known", "run": prev_run, "session": prev_sid},
                          f"Claim writer {prev_sid} ({prev_run}) process state is {proc!r}; failing closed.")
                    return 3, None
                else:
                    # prev_state == 'timed_out' with finished_at_ms IS NULL
                    if proc == "gone":
                        claims.update_run(prev_run, finished_at_ms=now_ms)
                        continue
                    _send_notice(
                        f"claims-held:{prev_run}",
                        f"Memory claims: timed_out run {prev_run} ({prev_sid}) still reads process={proc!r}; "
                        "holding without starting a new run until gone.",
                        store_handle=target_store,
                        env=env,
                        send_notice=send_notice,
                    )
                    _emit(args, {"held": True, "run": prev_run, "session": prev_sid, "process": proc},
                          f"Claim writer {prev_sid} ({prev_run}) is timed_out and still {proc}; holding.")
                    return 0, None
            elif engine == "opencode":
                # OpenCode uses ONLY core's sole closure fact close_requested_at and started_at;
                # never stop_kind and never /api/session/active.
                if prev_state == "running":
                    if close_req is not None:
                        claims.update_run(
                            prev_run,
                            state="failed",
                            finished_at_ms=now_ms,
                            error="session_closed_without_finishing",
                        )
                        _send_notice(
                            f"claims-unfinished:{prev_run}",
                            f"Memory claims: OpenCode run {prev_run} ({prev_sid}) closed without finishing; "
                            "marked failed and starting a new run now over the same days.",
                            store_handle=target_store,
                            env=env,
                            send_notice=send_notice,
                        )
                        continue
                    if age < _CUTOFF:
                        _emit(args, {"skipped": True, "run": prev_run, "session": prev_sid},
                              f"Claim writer {prev_sid} ({prev_run}) is still working, {minutes} minutes in; no new run started.")
                        return 0, None
                    closed = _close_claims_session(
                        prev_sid,
                        store_handle=target_store,
                        room=r,
                        host=host,
                        env=env,
                        close_session=close_session,
                    )
                    if not closed.get("ok"):
                        _emit(args, {"error": closed, "run": prev_run, "session": prev_sid},
                              f"Claim-writer close of {prev_sid} refused: "
                              f"{closed.get('code')}: {closed.get('message')}; no new run started.")
                        return 3, None
                    why = f"timed out: opencode session {prev_sid} closed via job:oc-mem-claims at {minutes} minutes"
                    claims.mark_timed_out(prev_run, error=why)
                    _send_notice(
                        f"claims-timed-out:{prev_run}",
                        f"Memory claims: OpenCode run {prev_run} ({prev_sid}) hit the 1-hour cutoff and was closed "
                        "via job:oc-mem-claims; marked timed_out. The next hourly tick starts cleanly.",
                        store_handle=target_store,
                        env=env,
                        send_notice=send_notice,
                    )
                    _emit(args, {"timed_out": True, "run": prev_run, "session": prev_sid},
                          f"Claim writer {prev_sid} ({prev_run}) closed at 1-hour cutoff; marked timed_out.")
                    return 0, None
                else:
                    # prev_state == 'timed_out' with finished_at_ms IS NULL
                    if close_req is not None:
                        claims.update_run(prev_run, finished_at_ms=now_ms)
                        continue
                    _send_notice(
                        f"claims-held:{prev_run}",
                        f"Memory claims: timed_out OpenCode run {prev_run} ({prev_sid}) still has "
                        "close_requested_at NULL; holding without starting a new run.",
                        store_handle=target_store,
                        env=env,
                        send_notice=send_notice,
                    )
                    _emit(args, {"held": True, "run": prev_run, "session": prev_sid},
                          f"Claim writer {prev_sid} ({prev_run}) is timed_out without close_requested_at; holding.")
                    return 0, None
            else:
                _emit(args, {"error": f"unknown_engine: {engine!r}", "run": prev_run, "session": prev_sid},
                      f"Claim writer {prev_sid} ({prev_run}) has unknown engine {engine!r}; failing closed.")
                return 3, None

        # 4. No-data-loss window anchor (Condition 3a): strictly newest finished run.
        anchor = claims.newest_finished()
        since, until = _window(getattr(args, "since", None), anchor, now)
        root = Path(cfg["state_dir"]).expanduser() / "claims/runs"
        run = claims.allocate_run_id(now)
        folder = (root / run).resolve()
        folder.mkdir(parents=True)
        for name in ("candidates", "drafts", "helpers"):
            (folder / name).mkdir()
        claims.create_run(
            run, state="starting", started_at_ms=now_ms,
            summary={"since": since, "until": until,
                     "counts": {"written": 0, "refused": 0, "superseded": 0, "topics": []},
                     "digests": []})
        try:
            (ingest_fn or _ingest)("1,2")
            all_claims = claims.list_claims()
            (folder / "inventory.md").write_text(_inventory(claims, now), encoding="utf-8")
            (folder / "l2-leads.md").write_text(_l2_leads(args.store, since, until), encoding="utf-8")
            horizon = (formats.render_horizon(all_claims, now) if all_claims
                       else _repo(cfg).show("memory/horizon.md"))
            if horizon is not None:
                (folder / "horizon.md").write_text(horizon, encoding="utf-8")
            extract_root = REPO if REPO != _DEFAULT_REPO else latest_published_root(__file__)
            extract = (extract_root / "agents/memory/claim-extract.md").read_text(encoding="utf-8")
            first_day = _instant(since).astimezone(NY).date()
            last_day = _instant(until - 1).astimezone(NY).date()
            digests = []
            settings = cfg.get("seats", {})
            day = first_day
            while day <= last_day:
                bundle = build_digest(args.store, day.isoformat(), since=since, until=until,
                                      company_pattern=cfg.get("company_pattern", ""))
                digest = folder / f"digest-{day}.md"
                digest.write_text(bundle.markdown, encoding="utf-8")
                output = folder / f"candidates/{day}.yaml"
                helper_prompt = folder / f"helpers/extract-{day}.md"
                helper_prompt.write_text(extract.replace("‹digest path›", str(digest)).replace(
                    "‹output path›", str(output)), encoding="utf-8")
                agent = settings.get("company_helper_agent", "quick-haiku55-high") if bundle.company else settings.get(
                    "helper_agent", "quick-ds41ollama-flash")
                digests.append({"day": day.isoformat(), "path": str(digest),
                                "characters": bundle.characters,
                                "bytes": len(bundle.markdown.encode("utf-8")),
                                "turns": bundle.turns, "company": bundle.company,
                                "agent": agent, "helper_prompt": str(helper_prompt),
                                "output": str(output)})
                claims.record_run_day(
                    run, day.isoformat(), turn_count=bundle.turns,
                    digest_sha=hashlib.sha256(bundle.markdown.encode("utf-8")).hexdigest())
                day += timedelta(days=1)
            run_data = claims.update_run(run, summary={"digests": digests})

            def message(execution_id):
                return _first_message(run_data, folder, cfg, execution_id)

            seat_cfg = dict(cfg["seats"]["claim_writer"])
            receipt = seats.start_seat(
                "claim-writer",
                folder,
                message,
                model=seat_cfg.get("model"),
                effort=seat_cfg.get("effort"),
                context_target=seat_cfg.get("context_target", 0.65),
                agent=seat_cfg.get("agent"),
                row=seat_cfg.get("row"),
                role="worker",
                title=f"Claims {run}",
                m1_key=f"claims:{run}",
                attested_job_start=True,
                close_on_done=1,
                store=target_store,
                room=target_room,
                host=host,
                env=env,
                dispatch=dispatch,
                check_policy=check_policy,
                resolve_backend=resolve_backend,
            )
            data = claims.mark_running_if_starting(run, receipt["execution_id"])
            return 0, data
        except Exception as error:
            data = claims.mark_failed_null_session(
                run, finished_at_ms=_milliseconds(_now()), error=str(error))
            _emit(args, data, f"{run} failed: {error}")
            return (3 if isinstance(error, SeatError) else 1), None
    finally:
        claims.close()
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=memory-claims@cmd_claims_run,
#   slice_labels=opc-memory,opc-addressing,
#   kind=ast,
#   comment=The hourly oc-mem-claims timer entry: under claims/run.lock runs _start_run (hourly done-today skip, bounded active/awaiting-drain predecessor check and Dan's [ap:MGS0KW] 1-hour Core close cutoff across Claude/Neon/OpenCode, finished-only window anchoring, full digest/inventory rebuild, synchronous U2-P5 launch, and monotone post-start session writeback) and returns immediately with zero wait loop.,
# ]
def cmd_claims_run(
    args,
    cfg,
    *,
    store_handle=None,
    room=None,
    host=None,
    env=None,
    close_session=None,
    send_notice=None,
    dispatch=None,
    check_policy=None,
    resolve_backend=None,
    ingest_fn=None,
) -> int:
    """One run at a time, and one finished run a claims day; returns cleanly once started."""
    folder = Path(cfg["state_dir"]).expanduser() / "claims"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _emit(args, {"skipped": True}, "A claim-writer run is being started; no new run started.")
            return 0
        code, data = _start_run(
            args,
            cfg,
            store_handle=store_handle,
            room=room,
            host=host,
            env=env,
            close_session=close_session,
            send_notice=send_notice,
            dispatch=dispatch,
            check_policy=check_policy,
            resolve_backend=resolve_backend,
            ingest_fn=ingest_fn,
        )
    if data is None:
        return code
    _emit(args, data, _summary(data))
    return 0


def cmd_claims_finish(args, cfg, *, room=None, env=None) -> int:
    """Close the run via strict CAS WHERE state='running'; refuses run_not_running after cutoff."""
    if _allowed(args, room=room, env=env) is None:
        return 1
    run = memory_ids.parse_id(args.run, expected_kind="CW").canonical
    with _claims_store(cfg) as claims:
        data = claims.finish_run(run, _milliseconds(_now()))
    data.setdefault("counts", {"written": 0, "refused": 0, "superseded": 0, "topics": []})
    _emit(args, data, _summary(data))
    return 0
