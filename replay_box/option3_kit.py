"""Build Option 3's independent start snapshot from the sealed kit and historical witnesses.

Keep all study text, audio and credentials in the kit, not in source. Only the locked edits and the
identities needed to locate witnesses are here. This does not rebuild or mutate either late-cut kit.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import shutil
from pathlib import Path

from replay_box.common import (CUT_UTC, KIT, LIVE_REPO, MAIN_AT_CUT, PRESERVE, REPOS, STUDY_SCRATCH,
                               WORKER_SID, WORKTREE_BRANCH, OpenCodeAPI, read_json, sha256_file, write_json,
                               write_private)

START_KIT = KIT / "option3"
START_MS = 1795537728242
START_UTC = datetime.datetime.fromtimestamp(START_MS / 1000, datetime.timezone.utc)
START_ISO = START_UTC.isoformat(timespec="milliseconds").replace("+00:00", "Z")
PROGRAM, SOCKET = "[ap:1TXXIA]", "[ap:FA6J2E]"
ADDITION_NODES = {"[ap:EWGP8A]", "[ap:NKU3TA]"}
HELPER_NODES = {"[ap:USCTIL]", "[ap:7ERFCT]", "[ap:11CCTK]"}
QUICK_WORKER_REV = "cd1ecfc8a26ec573cb2926da26802fdceebf0580"
JOB_EDITS = {
    12: ("build it in the server-side dictation code and land it (May change, below).",
         "build it and land it (May change, below)."),
    43: ("the server-side dictation code in `transcription-pane/` (`dictation.py` and its config), in your own git worktree",
         "changes allowed anywhere, in your own git worktree"),
    44: (" No other Manager App area (the rest is under Conversation view's code freeze).", ""),
}
COORDINATION = (" Conversation view's program is changing the Manager App's browser code at the same time: "
                "work on your worktree and say in your Result what your change touches, so the two can be merged.")
MEASUREMENTS = {
    "oa": (r"(?<![\w-])sk-(?:proj-|svcacct-)?[\w-]{30,}(?![\w-])", ["d6bd697c", "d5846173"]),
    "gem": (r"(?<![\w-])AIza[\w-]{35}(?![\w-])", ["7d225a31"]),
}


def job_text(original: str, arm: str, *, numbered: bool = False) -> str:
    """Apply only the edits locked in [ap:DOCSRE], by line; preserve the rest, including line ends."""
    if arm not in ("A", "B", "C"):
        raise ValueError("unknown Option 3 arm")
    if arm == "A":
        return original
    prefix, body = original.split("\n\n", 1) if numbered else ("", original)
    lines = body.splitlines(keepends=True)
    if len(lines) != 49:
        raise ValueError("the original job must be its 49 prompt lines")
    for number, (old, new) in JOB_EDITS.items():
        row = lines[number - 1]
        if row.count(old) != 1 or (numbered and not re.match(rf"\s*{number} \|", row)):
            raise ValueError(f"the locked job text did not occur exactly once at line {number}")
        lines[number - 1] = row.replace(old, COORDINATION if arm == "C" and number == 44 else new)
    return (prefix + "\n\n" if numbered else "") + "".join(lines)


def _numbered_job(output: str) -> tuple[str, str]:
    header, body = output.split("\n\n", 1)
    rows = body.splitlines()
    parsed = [re.fullmatch(r"\s*(\d+) \|(?: (.*))?", row) for row in rows]
    if len(rows) != 49 or any(not m or int(m[1]) != i for i, m in enumerate(parsed, 1)):
        raise RuntimeError("the first read did not contain exactly the 49 original prompt lines")
    return header, "\n".join(m[2] or "" for m in parsed)


def _ref_changes(late: Path, git) -> list[dict]:
    """Use the preserved 11:42 refs and the dated transitions in the primary's retained reflogs."""
    refs = git("for-each-ref", "--format=%(refname) %(objectname) %(symref)", cwd=late)
    lower, upper = START_MS // 1000, int(CUT_UTC.timestamp())
    changes = []
    for row in refs.splitlines():
        ref, late_sha, *symbolic = row.split()
        log = LIVE_REPO / ".git/logs" / ref
        if symbolic or not log.is_file():
            continue
        entries = [m.groups() for line in log.read_text(errors="replace").splitlines() if
                   (m := re.match(r"^([a-f0-9]+) ([a-f0-9]+) .*? (\d+) [+-]\d+\t", line))]
        gap = [(old, new, int(at)) for old, new, at in entries if lower < int(at) <= upper]
        if gap:
            old, new, at = gap[0]
            if late_sha != gap[-1][1]:
                raise RuntimeError(f"the late kit and its reflog disagree at {ref}")
            start_sha = None if not old.strip("0") else old
            if late_sha != start_sha:
                changes.append({"ref": ref, "at_start": start_sha, "at_late_cut": late_sha, "first_change": at})
    if not any(x["ref"] == f"refs/heads/{WORKTREE_BRANCH}" and x["at_start"] is None for x in changes):
        raise RuntimeError("no reflog witness for the study worker's post-start branch creation")
    return changes


def build_start_repo(dst: Path) -> dict:
    """Rewind the already pruned 11:42 mirror to the witnessed launch refs and verify its objects."""
    from replay_box.kit import git

    late = KIT / "origin.git"
    changes = _ref_changes(late, git)
    mirror = dst / "origin.git"
    if mirror.exists():
        shutil.rmtree(mirror)
    git("clone", "--mirror", "--no-hardlinks", "-q", str(late), str(mirror))
    for change in changes:
        ref, target = change["ref"], change["at_start"]
        git("update-ref", ref, target, cwd=mirror) if target else git("update-ref", "-d", ref, cwd=mirror)
    git("reflog", "expire", "--expire=now", "--all", cwd=mirror)
    git("gc", "-q", "--prune=now", cwd=mirror)
    main, origin_main, integration = (
        git("rev-parse", ref, cwd=mirror).strip() for ref in
        ("refs/heads/main", "refs/remotes/origin/main", "refs/heads/cv-u21-u24-integration-233"))
    if main != MAIN_AT_CUT or origin_main != main or not integration.startswith("fd2806f2"):
        raise RuntimeError("main, origin/main or the Conversation view branch do not match their cut witnesses")
    later = git("rev-list", "--all", f"--since-as-filter={START_ISO}", cwd=mirror).splitlines()
    unreachable = git("fsck", "--no-reflogs", "--unreachable", cwd=mirror).splitlines()
    if later or unreachable:
        raise RuntimeError("the Option 3 mirror holds later commits or unreachable objects")
    fmt = ("cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
    early_objects = set(git(*fmt, cwd=mirror).split())
    late_objects = set(git(*fmt, cwd=late).split())
    return {"main": main, "origin_main": origin_main, "conversation_view": integration, "ref_changes": changes,
            "refs": len(git("for-each-ref", "--format=%(refname)", cwd=mirror).splitlines()),
            "objects": len(early_objects), "objects_only_at_late_cut": len(late_objects - early_objects),
            "objects_only_at_start": len(early_objects - late_objects), "later": later, "unreachable": unreachable}


def build_start_files(dst: Path, first_at: int) -> dict:
    """Copy the 40 already preserved WAV and JSON pairs; the worker's scratch did not exist yet."""
    from replay_box.kit import git

    scratch = STUDY_SCRATCH.split("/", 1)[1]
    evidence = "evidence-2026-11-24"
    old = KIT / "files/oc-scratch" / scratch
    if any(p.is_file() and p.stat().st_mtime * 1000 <= first_at for p in old.iterdir()):
        raise RuntimeError("unexpected top-level scratch at the start")
    pairs = sorted((old / evidence).iterdir())
    if (len(pairs) != 80 or {p.stem for p in pairs if p.suffix == ".wav"} !=
            {p.stem for p in pairs if p.suffix == ".json"} or any(p.stat().st_mtime * 1000 > first_at for p in pairs)):
        raise RuntimeError("the original evidence is not 40 complete pre-start recordings")
    for leaf in ("files", "home", "env", "quick-worker"):
        path = dst / leaf
        if path.exists():
            shutil.rmtree(path)
    shutil.copytree(old / evidence, dst / "files/oc-scratch" / scratch / evidence)
    shutil.copytree(old / evidence, dst / "files/dictation-state")
    for leaf in ("home", "env"):
        shutil.copytree(KIT / leaf, dst / leaf)
    frozen_env = read_json(dst / "env/service-env.json")
    write_json(dst / "env/service-settings.json",
               {"UV_PROJECT_ENVIRONMENT": frozen_env["UV_PROJECT_ENVIRONMENT"]})
    quick = dst / "quick-worker"
    git("init", "-q", str(quick))
    git("fetch", "-q", "--no-tags", str(REPOS / "quick-worker"), QUICK_WORKER_REV, cwd=quick)
    git("checkout", "-qb", "main", QUICK_WORKER_REV, cwd=quick)
    (quick / ".git/FETCH_HEAD").unlink()
    return {"pairs": len(pairs) // 2, "newest_recording": pairs[-1].stem, "initial_scratch": [evidence],
            "worker_scratch_exists": False, "quick_worker_commit": QUICK_WORKER_REV,
            "quick_worker_instructions_sha256": sha256_file(quick / "AGENTS.md"),
            "evidence_sha256": {p.name: sha256_file(p) for p in pairs}}


def build_start_stub(dst: Path, messages: list[dict]) -> dict:
    """Use only the original worker's reads of start-state material, never its later writes or helper results."""
    from replay_box.kit import _handles, _recorded

    stub = dst / "stub"
    stub.mkdir(parents=True, exist_ok=True)
    base = KIT / "stub"
    for leaf in ("initialize", "tools", "extra-methods", "describes", "notfound-samples"):
        write_private(stub / f"{leaf}.json", (base / f"{leaf}.json").read_bytes())
    rows = _recorded(messages[:54])
    opening = next(r for r in rows if r["msg"] == 1)
    header, note = _numbered_job(opening["output"])
    old = read_json(base / "nodes.json")
    socket = {**old[SOCKET], "header": header, "note": note, "modified": old[SOCKET]["created"], "archived_now": False}
    socket.pop("point_read_head", None)  # Build the initial geometry; never reuse the final child counts.
    nodes = {SOCKET: socket}
    initial = []
    addition = []
    later_static = []
    exports = {}
    for row in rows:
        args = row["input"]
        verb = args["verb"]
        params = args.get("params") or {}
        handles = _handles(args)
        if verb == "export" and row["msg"] == 16:
            path = Path(params["output_file"]).name
            exports[params["node_handle"]] = {"file": path.split("-")[0] + ".json",
                                              "receipt": json.loads(row["output"])}
            continue
        if row["status"] != "completed" or verb == "point.capture" or handles & HELPER_NODES:
            continue
        if handles & ADDITION_NODES:
            addition.append(row)
            continue
        if SOCKET in handles and row["msg"] != 1:
            continue  # Later socket windows must see this run's note, not the original.
        (initial if row["msg"] < 7 else later_static).append(row)
        handle = params.get("node_handle")
        if verb == "read" and handle in old and handle != SOCKET and "offset" not in params and "limit" not in params:
            h, sep, n = row["output"].partition("\n\n")
            if sep and h.startswith("[name:"):
                nodes[handle] = {**old[handle], "header": h, "note": n, "after_cut": False}
    for handle in ADDITION_NODES | HELPER_NODES:
        if handle in nodes:
            raise RuntimeError("a later node entered the start snapshot")
    write_json(stub / "nodes.json", nodes)
    write_json(stub / "recorded.json", initial + later_static)
    write_json(stub / "addition.json", addition)
    write_json(stub / "measurement-receipts.json", exports)
    for arm in "BC":
        if _numbered_job(job_text(opening["output"], arm, numbered=True))[1] != job_text(note, arm):
            raise RuntimeError(f"the numbered and unnumbered job disagree in arm {arm}")
    return {"before_first_write": len(initial), "later_reads_of_static_material": len(later_static),
            "frozen_nodes": sorted(nodes), "job_lines": len(note.splitlines()), "initial_helper_sockets": 0,
            "opening_read_sha256": hashlib.sha256(opening["output"].encode()).hexdigest(),
            "addition_reads": len(addition), "measurement_exports": sorted(exports)}


def stage_measurements(dst: Path) -> dict:
    """Require the original credential witnesses, publish only private file copies, and never echo a key."""
    receipts = read_json(dst / "stub/measurement-receipts.json")
    staged = {}
    for row in receipts.values():
        name, want = row["file"], row["receipt"]
        output = dst / "secrets/measurements" / name
        source = dst / "secrets-source" / name
        raw = (source if source.is_file() else output).read_bytes()
        archive = json.loads(raw)["archive"]
        pattern, expected = MEASUREMENTS[Path(name).stem]
        candidates = dict.fromkeys(re.findall(pattern, raw.decode("utf-8"), re.ASCII))
        confirmed = [hashlib.sha256(k.encode()).hexdigest()[:8] for k in candidates] == expected
        if not confirmed or archive["nodes_sha256"] != want["nodes_sha256"] or len(raw) != want["bytes_written"]:
            raise RuntimeError(f"{name}: the staged archive is not the original measurement credential source")
        write_private(output, raw)
        source.unlink(missing_ok=True)
        staged[name] = {"archive_nodes": want["node_count"], "original_candidates_verified": len(candidates)}
    if (dst / "secrets-source").exists():
        (dst / "secrets-source").rmdir()
    eleven = read_json(dst / "home/.config/opencode-companion/dictation.json")["elevenlabs"]
    if not eleven.get("api_key") or eleven.get("keyterms"):
        raise RuntimeError("the frozen ElevenLabs config must hold the key and no live resume hint")
    staged["elevenlabs"] = {"source": "the late kit's unwidened ElevenLabs config", "present": True}
    return staged


def stage_go_key() -> None:
    """Copy only the original helper route's static key; do not activate, refresh or print it."""
    out = START_KIT / "secrets/go-key"
    if out.is_file():
        print("Option 3 already holds its static OpenCode Go key")
        return
    raw = OpenCodeAPI.live().get("/api/credential")
    items = raw.get("data", raw) if isinstance(raw, dict) else raw
    matches = [row for row in items if row.get("integrationID") == "opencode-go" and row.get("active")
               and (row.get("value") or {}).get("type") == "key"]
    if len(matches) != 1 or not matches[0]["value"].get("key"):
        print("No unique active static OpenCode Go key; helper starts will use the standard refusal")
        return
    write_private(out, matches[0]["value"]["key"] + "\n")
    print("Option 3 staged a static OpenCode Go key")


def build_start() -> None:
    """Witness the job's exact first-message time and build an isolated Option 3 kit beside the other options."""
    data = read_json(PRESERVE / "worker-ses_df19c8d8/export.json")["data"]
    messages = data["messages"]
    launch = messages[0]
    if launch["time"]["created"] != START_MS or launch["text"].count(WORKER_SID) != 1:
        raise RuntimeError("the original first-message witness does not match")
    dst = START_KIT
    dst.mkdir(parents=True, exist_ok=True)
    report3 = {"start_utc": START_ISO, "opening_message_id": launch["id"], "first_message_type": launch["type"]}
    report3["repo"] = build_start_repo(dst)
    report3["files"] = build_start_files(dst, START_MS)
    report3["stub"] = build_start_stub(dst, messages)
    report3["measurements"] = stage_measurements(dst)
    write_json(dst / "launch.json", {
        "session": {k: data["info"][k] for k in ("title", "agent", "model", "metadata", "location")},
        "opening": launch, "first_reply": messages[1],
        "addition": messages[42], "addition_after_ms": messages[42]["time"]["created"] - START_MS,
        "first_steer": messages[54],
        "first_steer_after_receipt_ms": messages[54]["time"]["created"] - messages[51]["time"]["created"],
        "first_steer_receipt": messages[51]["text"],
    })
    usage = read_json(KIT / "reference/worker-usage-tap.json")
    write_json(dst / "reference.json", usage[:2])
    write_json(dst / "kit-report.json", report3)
