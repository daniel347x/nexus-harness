"""Level-four claims and the dedicated claim-writer run (spec §7).

Command handlers follow oc_mem's ``fn(args, cfg) -> int`` convention. Topic
inventory is always read from nexus-data's Git HEAD, not its working tree or
the derived index. Only the quotation text is Dan's; headings are the writer's.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, time as day_time, timedelta, timezone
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
from memory import formats, quote, seats, store
from memory.gitwriter import MemoryWriter

REPO = Path(__file__).resolve().parents[2]
NY = ZoneInfo("America/New_York")
KINDS = {"decision", "priority", "rule", "plan", "circumstance", "idea"}
SCOPES = {"one-off", "time-bounded", "standing"}
DEFAULT_DAYS = {"circumstance": 3, "priority": 7, "plan": 14, "decision": 30}
TOPIC = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
RUN = re.compile(r"CW-\d{8}-\d{6}")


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
    return _instant(value).isoformat(timespec="seconds").replace("+00:00", "Z")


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
    if not RUN.fullmatch(run):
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
            "at": _iso(_now()), "written": list(written), "refused": list(refused),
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
    said_at = max(item["said_at"] for item in verified)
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
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Writes a batch of level-4 claims after the word-for-word quotation check and the class rule; only the claim writer or a terminal may write; superseding and new claims share one exact-path memory commit.,
# ]
def cmd_claim_add(args, cfg) -> int:
    """Validate each draft independently; commit the accepted batch once."""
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
    topics = read_topics(repo)
    existing = {item["id"]: item for item in _all_claims(topics)}
    by = _written_by(category) if category in {"terminal", "claim-writer"} else category
    accepted, refused, changed, superseded = [], [], set(), []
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
        accepted.append(claim)
        topics[slug]["claims"].append(claim)
        changed.add(slug)
        for ident in claim["supersedes"]:
            old = existing[ident]
            old["state"] = "superseded"
            # The allocated id is filled below, immediately before the commit.
            old["superseded_by"] = claim
            changed.add(old["topic"])
            superseded.append(ident)
    commit = None
    if accepted:
        # The claim writer is the only owner of memory/claims/. Allocate from
        # committed headings at HEAD immediately before S takes the export lock;
        # the export and Desk may move HEAD but never allocate claim ids.
        day = now.strftime("%Y%m%d")
        prefix = f"CLM-{day}-"
        occupied = []
        for rel in repo.ls_files("memory/claims/"):
            text = repo.show(rel) or ""
            occupied.extend(int(match.group(1)) for match in re.finditer(
                rf"^## {prefix}(\d+)(?: ·|$)", text, re.M))
        counter = max(occupied, default=0)
        for claim in accepted:
            counter += 1
            claim["id"] = prefix + f"{counter:03d}"
        for item in _all_claims(topics):
            if isinstance(item.get("superseded_by"), dict):
                item["superseded_by"] = item["superseded_by"]["id"]
        if not dry:
            files = {f"memory/claims/{slug}.md": formats.render_topic_file(topics[slug]).encode("utf-8")
                     for slug in sorted(changed)}
            subject = f"memory · L4 · {run or 'terminal'} · {len(accepted)} claims ({len(superseded)} supersede)"
            commit = MemoryWriter(repo.path, Path(cfg["state_dir"])).commit(
                files, _message(subject, "oc.sh mem claim add", by))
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
    if operation == "revoke":
        claim["state"] = "revoked"
        claim["revoked"] = {"at": _iso(now), "reason": args.reason,
                            "by_turn": getattr(args, "by_turn", None)}
    else:
        turn = store.chunk_by_ref(args.store, args.by_turn)
        if turn is None or turn["level"] != 1 or turn["class"] != "said":
            _emit(args, {"error": "Confirmation needs a said level-1 turn."},
                  "Refused: confirmation needs a said level-1 turn.")
            return 1
        claim["confirmed_at"] = _iso(turn["event_ts"])
    rel = f"memory/claims/{claim['topic']}.md"
    sha = MemoryWriter(repo.path, Path(cfg["state_dir"])).commit(
        {rel: formats.render_topic_file(topics[claim["topic"]]).encode("utf-8")},
        _message(f"memory · L4 · {ident} · {operation}", f"oc.sh mem claim {operation}", by))
    _emit(args, {"claim": claim, "commit": sha}, f"{ident} · {operation} · commit {sha or 'unchanged'}")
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
#   comment=Compiles the capped horizon from every topic file at Git HEAD using the shared deterministic renderer; only the claim writer or a terminal may commit it through the memory writer.,
# ]
def cmd_claims_horizon(args, cfg) -> int:
    """Compile orientation, never evidence, in one exact-path commit."""
    category = _allowed(args)
    if category is None:
        return 1
    run = getattr(args, "run", None)
    if run:
        json.loads(_run_file(cfg, run).read_text(encoding="utf-8"))
    repo, now = _repo(cfg), _now()
    claims = _all_claims(read_topics(repo))
    text = formats.render_horizon(claims, now)
    active = sum(item["state"] == "active" for item in claims)
    sha = MemoryWriter(repo.path, Path(cfg["state_dir"])).commit(
        {"memory/horizon.md": text.encode("utf-8")},
        _message(f"memory · horizon · {active} active claims", "oc.sh mem claims horizon", _written_by(category)))
    if run:
        _record_run(cfg, run, horizon=sha or repo.git(
            "log", "-1", "--format=%H", "--", "memory/horizon.md").strip())
    _emit(args, {"active": active, "commit": sha, "bytes": len(text.encode("utf-8"))},
          f"Horizon · {active} active claims · {len(text.encode('utf-8'))} bytes · "
          f"commit {sha or 'unchanged'}")
    return 0
