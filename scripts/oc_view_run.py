#!/usr/bin/env python3
"""One detached boom run owner: deterministic ordinary updates and visible research.

Foreground requests claim or join a small local receipt. Preparation and the
sealed writer run here, with a new process session, DEVNULL stdio and no inherited
descriptors. Ordinary publication is local; text callers may attach marker-only
APs. Research publishes its exact LF answer file before its compatible cache.
The existing ``seat wait --socket`` surface reads these same receipts.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

TERMINAL = {"ready", "failed"}
HERE = Path(__file__).resolve().parent


def load_json(path, default=None):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else default
    except (OSError, ValueError):
        return default


def write_json(path, value):
    """Unique temporary names keep simultaneous own publications coherent."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def process_start(pid):
    """Linux process incarnation, not PID reuse or an elapsed-time lease."""
    try:
        return Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, ValueError, IndexError, TypeError):
        return None


def owner_alive(run):
    start = run.get("ownerStart")
    return bool(start is not None and process_start(run.get("ownerPid")) == str(start))


def _normal(handle):
    value = str(handle).strip()
    return value.upper() if re.fullmatch(r"\[ap:[a-z0-9]+\]", value, re.I) else value.lower()


async def _resolve(handle):
    from oc_view import Workflowy
    async with Workflowy(lightweight=True) as wf:
        return json.loads(await wf.call("node", "resolve", {"node_handle": handle}))


def canonical_program(handle, *, root=None, resolve=None):
    """Join aliases by canonical identity. Known accounts require no daemon probe.

    A first unknown alias needs one identity-only resolve, not an inventory/body
    read. Full UUIDs and unique directory prefixes are already local identities.
    """
    from oc_view_cache import Cache, ROOT
    root = Path(root or ROOT)
    norm = _normal(handle)
    if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", norm):
        return norm
    candidates = []
    for folder in root.iterdir() if root.exists() else []:
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        meta = load_json(folder / "program.json", {})
        if norm in {_normal(x) for x in meta.get("aliases") or []} or norm == _normal(meta.get("handle") or ""):
            return folder.name
        if re.fullmatch(r"[0-9a-f]{8,32}", norm) and folder.name.startswith(norm):
            candidates.append(folder.name)
    if len(candidates) == 1:
        return candidates[0]
    reply = (resolve or (lambda h: asyncio.run(_resolve(h))))(handle)
    identifier = reply.get("resolved_uuid") or reply.get("uuid")
    if not identifier and len(reply.get("candidates") or []) == 1:
        identifier = reply["candidates"][0].get("uuid")
    if not identifier:
        raise RuntimeError("The program's canonical identity could not be read; its core/card remains available.")
    cache = Cache(identifier, root=root)
    with cache.lock():
        meta = cache.load_program() or {}
        meta["aliases"] = list(dict.fromkeys([*(meta.get("aliases") or []), str(handle), str(identifier),
                                            *([reply["ap_id"]] if reply.get("ap_id") else [])]))
        meta["handle"] = reply.get("ap_id") or meta.get("handle") or str(handle)
        cache.save_program(meta)
    return identifier


def _purpose(card):
    # Card clock/revision changes are not a changed purpose.
    return hashlib.sha256(str(((card or {}).get("purpose") or {}).get("text") or "").encode("utf-8")).hexdigest()


def _row_data(row, window):
    from oc_view_summary import state_text
    entry = getattr(row, "entry", None)
    return {"handle": row.handle, "title": row.title, "card": getattr(row, "card", None),
            "lead": getattr(row, "lead", None), "number": getattr(row, "number", None),
            "conductors": getattr(entry, "conductors", []) or [], "members": getattr(entry, "members", []) or [],
            "leads": getattr(entry, "leads", []) or [], "numbers": getattr(entry, "numbers", {}) or {},
            "state": state_text(row, window)}


def _row(data):
    entry = SimpleNamespace(**{k: data.get(k) or ({} if k == "numbers" else [])
                               for k in ("conductors", "members", "leads", "numbers")})
    return SimpleNamespace(**{k: data.get(k) for k in ("handle", "title", "card", "lead", "number")}, entry=entry)


def _active(cache, key, configuration):
    return sorted((r for r in cache.runs() if r.get("key") == key and r.get("configuration") == configuration
                   and r.get("state") not in TERMINAL), key=lambda r: r.get("startedAt") or 0, reverse=True)


def spawn_owner(cache, run, *, popen=None):
    """Do not leave an App communicate() caller holding this owner's pipes open."""
    from oc_view_cache import SCRATCH
    command = ["bash", str(HERE / "oc.sh"), "view_run", "--program", run["program"], "--run", run["runId"],
               "--root", str(cache.directory.parent), "--scratch", str(getattr(cache, "scratch", SCRATCH))]
    process = (popen or subprocess.Popen)(command, cwd=str(HERE.parent), stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         close_fds=True, start_new_session=True)
    return process.pid, process_start(process.pid)


def _failed_entry(cache, run, error, *, quota=False, now=None):
    now = time.time() if now is None else now
    entry = cache.load_entry(run["key"]) or {"program": run["program"], "hint": run.get("hint"), "mode": run["mode"]}
    # Successful provenance and counters are deliberately untouched.
    entry["attempt"] = {"runId": run["runId"], "state": "failed", "at": now, "nextAutomaticAt": now + 3600,
                        "error": str(error), "quotaRefused": quota}
    cache.save_entry(run["key"], entry)
    return entry["attempt"]


# @beacon[
#   id=oc-view-run@request,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Claims or joins one local detached run per requested account and writer configuration; the research investigator is stored on the run and does not split that configuration; explicit full refresh upgrades unstarted work or leaves a full rebuild owed without cancelling useful work.,
# ]
def request(cache, *, key, configuration, row, hint=None, mode="summary", refresh=False, probe=None,
            json_mode=False, now=None, start=None, check_unknown=False, research_agent=None):
    """Only claims and small receipts here; expensive observation and admission belong to the owner."""
    from oc_view_cache import choose_action
    now = time.time() if now is None else now
    with cache.lock():
        active = _active(cache, key, configuration)
        if active:
            run = active[0]
            if refresh:
                if run.get("kind") != "full" or not run.get("regather"):
                    if run.get("state") == "launching":
                        run.update(kind="full", regather=True, refresh=True)
                    else:
                        run["fullOwed"] = True
                cache.save_run(run["runId"], run)
            if not owner_alive(run):
                # The lifetime flock in owner() is the final admission proof;
                # resuming this same receipt reconciles publication, never a new answer.
                try:
                    pid, witness = (start or spawn_owner)(cache, run)
                    run.update(ownerPid=pid, ownerStart=witness)
                    cache.save_run(run["runId"], run)
                except OSError as error:
                    run["warning"] = f"Owner restart unconfirmed: {error}"
            return run
        entry = cache.load_entry(key)
        # A storage failure can leave a failed receipt without its entry update.
        latest = max((r for r in cache.runs() if r.get("key") == key),
                     key=lambda r: r.get("startedAt") or 0, default=None)
        retained = Path((latest or {}).get("scratch") or cache.directory / ".absent") / "generation.json"
        if latest and latest.get("state") == "failed" and not latest.get("localPublished") and retained.is_file():
            # Reconcile an already generated/published answer locally. This is
            # not another generation attempt and does not spend quota in the
            # failed-attempt hour or repeat a research append.
            latest.update(state="publishing", error=None, fullOwed=bool(refresh))
            cache.save_run(latest["runId"], latest)
            pid, witness = (start or spawn_owner)(cache, latest)
            latest.update(ownerPid=pid, ownerStart=witness)
            cache.save_run(latest["runId"], latest)
            return latest
        if latest and latest.get("state") == "failed" and latest.get("nextAutomaticAt", 0) > now:
            entry = {**(entry or {}), "attempt": {"state": "failed", "at": latest.get("finishedAt"),
                                                 "nextAutomaticAt": latest["nextAutomaticAt"], "error": latest.get("error")}}
        action = choose_action(entry, configuration, probe=probe, refresh=refresh, now=now)
        attempt = (entry or {}).get("attempt") or {}
        retrying = bool(attempt.get("nextAutomaticAt", 0) and attempt["nextAutomaticAt"] > now)
        if not action.get("kind") and check_unknown and not retrying and (probe or {}).get("changed") is None:
            # Unknown metadata must not hold a useful account hostage. This is
            # a source check, not permission for an hourly account rewrite.
            action = {"kind": "probe", "regather": False, "reason": "Known account shown immediately; checking program metadata in the background."}
        if not action.get("kind"):
            return latest
        identifier = latest["runId"] if action["kind"] == "probe" and latest and latest.get("noGeneration") else uuid.uuid4().hex
        run = {"schema_version": 1, "runId": identifier, "program": cache.directory.name,
               "target": row["handle"], "title": row.get("title"), "key": key, "hint": hint, "mode": mode,
               "configuration": configuration, "kind": action["kind"], "regather": action.get("regather", False),
               "reason": action.get("reason"), "refresh": bool(refresh), "state": "launching", "row": row,
               "startedAt": now, "finishedAt": None, "result": None, "markers": [], "sessionId": None,
               "usage": {}, "error": None, "nextAutomaticAt": None, "json": json_mode,
               "researchAgent": research_agent,
               "previousAt": ((entry or {}).get("account") or {}).get("at")}
        from oc_doorbell import nearest_runtime
        run["callerRuntime"] = nearest_runtime(os.environ)
        run["callerSession"] = os.environ.get("CC_CONTEXT_EXECUTION_ID" if run["callerRuntime"] == "claude" else "OPENCODE_SESSION_ID")
        cache.save_run(identifier, run)
        try:
            pid, witness = (start or spawn_owner)(cache, run)
            run = cache.load_run(identifier) or run
            run.update(ownerPid=pid, ownerStart=witness)
            cache.save_run(identifier, run)
        except OSError as error:
            run.update(state="failed", finishedAt=now, error=f"Background owner did not start: {error}", nextAutomaticAt=now + 3600)
            _failed_entry(cache, run, run["error"], now=now)
            cache.save_run(identifier, run)
        return run


def update_wire(run, *, json_mode=False):
    """One receipt projection; ordinary JSON never exposes a text caller's marker AP."""
    if not run:
        return None
    from oc_view_now import wire_time
    result = run.get("result")
    if run.get("mode") == "summary":
        result = None if json_mode else next(iter(run.get("markers") or []), None)
    doorbell = ({"kind": "socket", "target": result,
                 "argv": ["seat", "wait", "--socket", result, "--max", "3000"], "requiresCallerWait": True}
                if result else None)
    return {"runId": run["runId"], "kind": "full" if run.get("kind") == "probe" else run.get("kind"),
            "state": run.get("state"), "result": result, "sessionId": run.get("sessionId"),
            "startedAt": wire_time(run.get("startedAt"), seconds=True),
            "finishedAt": wire_time(run.get("finishedAt"), seconds=True),
            "nextAutomaticAt": wire_time(run.get("nextAutomaticAt"), seconds=True),
            "doorbell": doorbell, "usage": run.get("usage") or {}, "error": run.get("error")}


def _packet_metadata(cache):
    # Instant display reads metadata only, not the large gathering.md body.
    return load_json(cache.directory / "gathering.json", {})


# @beacon[
#   id=oc-view-run@observe,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Serves the requested or labelled program fallback account and response-time native messages before quota, copying a stored investigator onto that displayed account; source bodies and unknown-freshness checks stay behind the detached receipt rather than blocking cached display.,
# ]
def observe(row, window, *, model, effort, hint=None, mode="summary", refresh=False, json_mode=False,
            cache=None, now=None, probe=None, start=None, live_reader=None, marker=None, research_agent=None):
    """Foreground account observation. No gathering, research agent or writer is called here."""
    from oc_view_cache import Cache, POLICY, account_key, cache_sweep, effective_hint
    from oc_view_story import recent_messages
    from oc_view_summary import summary_result
    now = time.time() if now is None else now
    hint = effective_hint(hint)
    cache = cache or Cache(canonical_program(row.handle))
    key = account_key(cache.directory.name, hint, mode)
    configuration = {"model": model, "effort": effort, "policy": POLICY}
    requested = cache.load_entry(key)
    displayed_key, displayed = cache.display(key)
    meta = cache.load_program() or {}
    live = (live_reader or recent_messages)(row, registry=meta.get("registry"), now=now,
                                           since_account=((displayed or {}).get("account") or {}).get("at"))
    purpose_changed = bool(requested and requested.get("cardPurpose") is not None and
                           requested["cardPurpose"] != _purpose(getattr(row, "card", None)))
    probe = {**(probe or {}), "changed": (probe or {}).get("changed"),
             "purposeChanged": purpose_changed or (probe or {}).get("purposeChanged", False)}
    run = request(cache, key=key, configuration=configuration, row=_row_data(row, window), hint=hint, mode=mode,
                  refresh=refresh, probe=probe, json_mode=json_mode, now=now, start=start,
                  check_unknown=probe.get("changed") is None, research_agent=research_agent)
    # Start ordinary work first. Optional text notification is never its dependency.
    if not json_mode and mode == "summary" and run and run.get("kind") != "probe" and run.get("state") not in TERMINAL and not run.get("markers"):
        try:
            run = (marker or attach_marker)(cache, run)
        except Exception as error:
            run = {**run, "warning": f"Text wait marker unavailable ({error}); rerun view to poll the local update."}
    own = bool(displayed and displayed_key == key)
    account = (displayed or {}).get("account")
    notes = []
    if account:
        result = {**account, "status": "ready", "error": None, "cached": True}
        label = ""
        if not own:
            focus = "unhinted" if displayed.get("hint") is None else "another focus"
            label = f"Earlier {focus} {displayed.get('mode') or 'summary'} account; this is not yet the requested {mode} answer."
            notes.append(label)
        result["text"] = (label + "\n\n" if label else "") + account["text"]
        if live.get("text"):
            result["text"] += "\n\n" + live["text"]
        if isinstance((displayed or {}).get("investigator"), dict):
            result["investigator"] = displayed["investigator"]
    else:
        failed = run and run.get("state") == "failed"
        quota = bool(((requested or {}).get("attempt") or {}).get("quotaRefused"))
        result = summary_result("skipped" if not failed or quota else "unavailable", model=model, effort=effort,
                                error=(run.get("error") if failed else "The first account is being prepared in the background."))
    if run and run.get("warning"):
        notes.append(run["warning"])
    if run and run.get("error"):
        notes.append("The requested update failed; the displayed account, if any, retains its original provenance.")
    packet = _packet_metadata(cache)
    at = (account or {}).get("at")
    result.update(mode=mode, live=live, update=run, notes=notes, _json=json_mode,
                  coverage=(displayed or {}).get("coverage"),
                  cache={"action": "fallback" if account and not own else "pending" if run and run.get("state") not in TERMINAL else "hit" if account else "none",
                         "reason": (run or {}).get("reason") or "Known account; no eligible replacement requested.",
                         "focusMatched": own if account else None,
                         "displayed": {"mode": displayed.get("mode"), "hint": displayed.get("hint")} if account else None,
                         "watermark": (displayed or {}).get("watermark"), "ageSeconds": max(0, now - at) if at else None,
                         "lastFullAt": (displayed or {}).get("lastFullAt"), "deltaCount": (displayed or {}).get("deltaCount"),
                         "freshness": "observed" if probe.get("changed") is not None else "unknown",
                         "pendingChanges": None if probe.get("changed") is None else bool(probe["changed"]),
                         "gatheringAt": packet.get("gatheredAt"), "gatheringAction": (run or {}).get("gatheringAction")})
    cache.touch(displayed_key, now=now)
    return result


def typed_marker(run, *, state=None):
    payload = {"schema_version": 1, "run_id": run["runId"], "program": run["program"],
               "target": run["target"], "mode": run["mode"], "state": state or run.get("state") or "launching"}
    if state in TERMINAL:
        payload.update(publication="acknowledged" if state == "ready" else "failed", error=run.get("error"))
    return "```yaml\nboom_view_run: " + json.dumps(payload, ensure_ascii=False) + "\n```"


def _reply(text):
    value = json.loads(text) if isinstance(text, str) else text
    if not isinstance(value, dict) or value.get("success") is False or value.get("error"):
        raise RuntimeError(f"Workflowy effect not acknowledged: {value}")
    return value


async def result_parent(wf, run):
    from oc_seat import receipt_dock, manager_session
    from oc_common import newest_manager_session
    caller = run.get("managerSession")
    if not caller and run.get("callerSession"):
        try:
            from oc_managers import caller_identity
            runtime = run.get("callerRuntime")
            env = {"CC_CONTEXT_EXECUTION_ID" if runtime == "claude" else "OPENCODE_SESSION_ID": run["callerSession"]}
            who = await asyncio.to_thread(caller_identity, env, runtime=runtime)
            caller = who.get("stamp")
        except Exception:
            pass
    try:
        parent = await receipt_dock(wf, str(caller), deliberate=True) if caller else None
    except Exception:
        parent = None
    if not parent:
        try:
            configured = manager_session()
            parent = await receipt_dock(wf, configured, deliberate=False)
            current = await newest_manager_session(wf) if not parent else None
            if current:
                parent = await receipt_dock(wf, str(current), deliberate=False)
        except Exception:
            parent = None
    if not parent:
        config = _reply(await wf.call("system", "config.get", {}))
        parent = config.get("default_dock_parent_uuid")
    if not parent:
        raise RuntimeError("No known Manager-session Dock or configured capture default is available.")
    return parent


# @beacon[
#   id=oc-view-run@capture,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Captures the wait marker or research answer AP; persists the shared canonical invocation key before research capture and recovers only that original effect after owner loss.,
# ]
async def _capture(wf, run, *, ordinary, cache=None):
    """Persist a canonical invocation identity before the research capture."""
    saved = run.get("answerCapture") if not ordinary else None
    parent = await result_parent(wf, run) if not saved else saved["params"]["parent_handle"]
    params = {
        "parent_handle": parent, "name": ("⏳ Boom wait" if ordinary else "🔬 Boom research") + " · " + (run.get("title") or run["target"]),
        "content": ("Pending local account update. This marker never contains the account; rerun view after waiting."
                    if ordinary else "Research account is being prepared. The acknowledged answer will be appended below.")
                   + "\n\n" + typed_marker(run), "ap_id": "auto"}
    if cache is not None and not ordinary:
        if saved:
            if not getattr(wf, "_invocation_capable", False):
                raise RuntimeError("Research answer capture is unconfirmed and receipt recovery is unavailable; it was not repeated.")
            from workflowy_invocation import arguments, result_text
            reply = _reply(result_text(await wf._send_tool("anchor", arguments("point.capture", saved["params"], saved["key"], "recover"))))
        else:
            from workflowy_invocation import mint_invocation_id
            saved = {"key": mint_invocation_id(), "params": params}
            _save_run(cache, run, answerCapture=saved)
            reply = _reply(await wf.call("anchor", "point.capture", params, invocation_id=saved["key"]))
    else:
        reply = _reply(await wf.call("anchor", "point.capture", params))
    handle = (reply.get("detail") or {}).get("ap_id") or reply.get("ap_id")
    if not handle:
        raise RuntimeError("Capture returned no AP-ID.")
    return handle


def attach_marker(cache, run, *, capture=None):
    """Best-effort ordinary text stub, never an account copy or a prerequisite for local success."""
    # One notification claim prevents simultaneous text callers creating duplicates.
    with cache.lock("marker-" + run["runId"]):
        run = cache.load_run(run["runId"]) or run
        if run.get("markers"):
            return run
        async def attach():
            from oc_view import Workflowy
            async with Workflowy(lightweight=True) as wf:
                handle = await _capture(wf, run, ordinary=True)
                return handle
        try:
            handle = (capture or (lambda: asyncio.run(attach())))()
            with cache.lock():
                run = cache.load_run(run["runId"]) or run
                run["markers"] = [handle]
                cache.save_run(run["runId"], run)
            if run.get("state") in TERMINAL:
                asyncio.run(complete_markers(cache, run))
        except Exception as error:
            with cache.lock():
                run = cache.load_run(run["runId"]) or run
                run["warning"] = f"Text wait marker unavailable ({error}); rerun view to poll the local update."
                cache.save_run(run["runId"], run)
        return run


async def complete_markers(cache, run, *, wf=None):
    if not run.get("markers"):
        return
    if wf is None:
        from oc_view import Workflowy
        try:
            async with Workflowy(lightweight=True) as client:
                return await complete_markers(cache, run, wf=client)
        except Exception as error:
            _save_run(cache, run, warning=f"Wait marker completion unavailable ({error}); local account readiness is unchanged.")
            return
    warnings = []
    for marker in run.get("markers") or []:
        try:
            _reply(await wf.call("node", "complete", {"node_handle": marker}))
        except Exception as error:
            warnings.append(f"Wait marker {marker} completion unconfirmed ({error}); local account readiness is unchanged.")
    if warnings:
        with cache.lock():
            latest = cache.load_run(run["runId"]) or run
            latest["warning"] = " ".join(warnings)
            cache.save_run(run["runId"], latest)


@contextlib.contextmanager
def writer_slot(root, *, sleep=time.sleep):
    """Six existing sealed calls across processes/checkouts; preparation never takes a writer slot."""
    from oc_view_summary import PARALLEL
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    held = None
    try:
        while held is None:
            for number in range(PARALLEL):
                fd = os.open(root / f".writer-{number}.lock", os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held = fd
                    break
                except BlockingIOError:
                    os.close(fd)
            if held is None:
                sleep(.1)
        yield
    finally:
        if held is not None:
            os.close(held)


def _save_run(cache, run, **changes):
    """Merge short receipt updates so a concurrent refresh/marker attachment is not lost."""
    with cache.lock():
        latest = cache.load_run(run["runId"]) or run
        latest.update(changes)
        cache.save_run(run["runId"], latest)
    run.clear()
    run.update(latest)


# @beacon[
#   id=oc-view-run@publish_answer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Publishes exact LF answer bytes under a persisted canonical invocation key, naming the investigator's actual model when research recorded one; re-entry confirms by readback or recovers the original append without a duplicate write.,
# ]
async def publish_answer(cache, run, account, *, wf):
    """Exact append with a canonical key; re-entry reads back or recovers, never duplicates."""
    from workflowy_invocation import mint_invocation_id
    scratch = Path(run["scratch"])
    output = scratch / "answer.txt"
    from oc_view_research import investigator_line
    investigated = investigator_line(run.get("investigator"))
    header = (f"Written by {account.get('model')}:{account.get('effort')} · generated at {account.get('at')} · "
              f"account {account.get('account') or 'unknown'}")
    if investigated:
        header += "\n" + investigated
    payload = f"## Boom account · {run['runId']}\n\n{header}\n\n" + account["text"] + "\n"
    output.write_text(payload.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8", newline="\n")
    expected = output.read_text(encoding="utf-8")
    if run.get("answerAcknowledged"):
        return
    params = {"node_handle": run["result"], "text_file": str(output), "separator": "\n\n"}
    key = run.get("appendInvocation") or mint_invocation_id()
    if run.get("appendStarted"):
        note = await wf.read_note_text(run["result"])
        if expected in note:
            _save_run(cache, run, answerAcknowledged=True, publication="readback")
            return
        # Query-only recovery is the existing invocation protocol. Missing or
        # unkeyed evidence is uncertainty, never permission for another append.
        if not getattr(wf, "_invocation_capable", False):
            raise RuntimeError("The research append's outcome is unknown; readback did not confirm it and keyed recovery is unavailable.")
        from workflowy_invocation import arguments, result_text
        recovered = result_text(await wf._send_tool("node", arguments("append_note", params, key, "recover")))
        _reply(recovered)
    else:
        _save_run(cache, run, appendStarted=True, appendInvocation=key, answerFile=str(output))
        _reply(await wf.call("node", "append_note", params, invocation_id=key))
    _save_run(cache, run, answerAcknowledged=True, publication="acknowledged")


def _entry_after(run, previous, account, bundle):
    delta = run["kind"] == "delta"
    return {**(previous or {}), "program": run["program"], "hint": run.get("hint"), "mode": run["mode"],
            "account": account, "configuration": run["configuration"], "cut": bundle.get("cut"),
            "purposeFingerprint": bundle.get("purposeFingerprint"), "watermark": bundle.get("watermark"),
            "purposeSources": bundle.get("purposeSources") or (previous or {}).get("purposeSources"),
            "reportVersions": bundle.get("reportVersions"), "coverage": bundle.get("coverage"),
            "manifest": [{k: v for k, v in x.items() if k != "text"} for x in bundle.get("items") or []],
            "dependencies": bundle.get("dependencies") or [], "estimatedTokens": bundle.get("fullEstimatedTokens") or bundle.get("estimatedTokens"),
            "lastFullAt": previous.get("lastFullAt") if delta and previous else account["at"],
            "deltaCount": int((previous or {}).get("deltaCount") or 0) + 1 if delta else 0,
            "cardPurpose": _purpose((run.get("row") or {}).get("card")),
            **({"investigator": run["investigator"]} if isinstance(run.get("investigator"), dict) else {}),
            "attempt": {"state": "ready", "at": account["at"], "runId": run["runId"], "nextAutomaticAt": None, "error": None},
            "lastUse": time.time(), **({"compactText": (previous or {}).get("compactText")} if run["mode"] == "summary" and run.get("hint") is None else {})}


# @beacon[
#   id=oc-view-run@owner,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The recoverable detached owner uses the existing fresh-socket large-response HTTP client across gathering research and writer waits; freshness ownership and local or byte-exact research publication remain unchanged.,
# ]
async def owner(cache, run_id, *, wf=None, gather=None, researcher=None, writer=None, quota=None, clock=time.time):
    """The same lifecycle in both phases, with uncapped source-response transport.

    The SDK's SSE event limit rejects large complete program inventories and
    disguises that local parse failure as a lost reply. The existing stdlib
    client preserves invocation recovery without that limit. SealClient also
    opens a fresh socket for each original request, avoiding the daemon's idle
    keep-alive closure during research/writer waits without resending effects.
    A stopped gatherer or model return is not publication readiness.
    """
    from oc_view_cache import SCRATCH, choose_action, cache_sweep
    from oc_view_story import gather_program, current_material
    from oc_view_summary import build_prompt, summarize_one, quota_check
    run = cache.load_run(run_id)
    if not run or run.get("state") in TERMINAL:
        return run
    try:
        with cache.lock("run-" + run_id, blocking=False):
            with cache.lock("key-" + run["key"]):
                _save_run(cache, run, ownerPid=os.getpid(), ownerStart=process_start(os.getpid()))
                scratch = Path(run.get("scratch") or Path(getattr(cache, "scratch", SCRATCH)) / run_id)
                scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
                _save_run(cache, run, scratch=str(scratch))
                write_json(scratch / "run.json", {k: run.get(k) for k in ("runId", "program", "ownerPid", "ownerStart", "state")})
                if wf is None:
                    from oc_seal import SealClient
                    async with SealClient() as client:
                        return await _execute(cache, run, client, gather or gather_program, researcher, writer or summarize_one,
                                              quota or quota_check, current_material, build_prompt, clock)
                return await _execute(cache, run, wf, gather or gather_program, researcher, writer or summarize_one,
                                      quota or quota_check, current_material, build_prompt, clock)
    except BlockingIOError:
        return cache.load_run(run_id)  # Another incarnation already owns this same receipt.
    except Exception as error:
        _save_run(cache, run, state="failed", finishedAt=clock(), error=str(error), nextAutomaticAt=clock() + 3600)
        try:
            with cache.lock():
                _failed_entry(cache, run, str(error), now=clock())
        except OSError as storage:
            _save_run(cache, run, warning=f"Account failure receipt could not be saved: {storage}")
        if run.get("mode") == "summary":
            await complete_markers(cache, run, wf=wf)
        elif run.get("result") and wf is not None and not run.get("answerAcknowledged"):
            try:
                _reply(await wf.call("node", "append_note", {"node_handle": run["result"],
                      "text": "## Boom update failed\n\n" + str(error) + "\n\n" + typed_marker(run, state="failed")}))
            except Exception:
                pass  # The local failure remains authoritative and the answer AP is preserved.
        return run
    finally:
        cache_sweep(root=cache.directory.parent, scratch=getattr(cache, "scratch", None), now=clock())


async def _purpose_probe(wf, run, previous, metadata):
    """Verify only orientation/assignment when metadata cannot settle a purpose exception.

    A growing quick socket's appended Result is not a changed assignment. These
    reads are behind the immediate display, never an instant changed-AP dump.
    """
    if previous.get("cardPurpose") is not None and previous["cardPurpose"] != _purpose(run["row"].get("card")):
        return True
    sources = previous.get("purposeSources") or []
    if not sources:
        return metadata.get("purposeChanged")
    from oc_view_story import _hash, _read_reference, RESULT
    from oc_common import cached_note, registry_from_note
    from oc_view import _record_handle, _record_briefs, _record_number
    try:
        _name, root_note = await cached_note(wf, run["target"])
        interface, registry = registry_from_note(root_note)
        newest = max(registry, key=_record_number, default={})
        current = set(_record_briefs(newest))
        seed = (interface or {}).get("seed") or {}
        sky = _record_handle(seed.get("skyview"))
        if sky:
            current.add(sky)
        expected = {s.get("handle") for s in sources if s.get("class") in ("brief", "skyview")}
        if current != expected:
            return True
        candidates = set(metadata.get("purposeChangedSources") or []) | set(metadata.get("purposeUncertainSources") or [])
        for source in sources:
            if source["id"] not in candidates:
                continue
            row = await _read_reference(wf, source.get("handle") or source["id"], 0)
            note = row.get("note") or ""
            if source.get("class") == "assignment":
                match = RESULT.search(note)
                note = note[:match.start()] if match else note
            if _hash(note) != source.get("contractFingerprint"):
                return True
        return False
    except Exception:
        return metadata.get("purposeChanged")  # Unknown remains qualified, not invented unchanged evidence.


def _research_cut(bundle, selected, previous):
    """Metadata seen is not research evidence incorporated; carry only actual rendered source witnesses."""
    import copy
    cut = copy.deepcopy(bundle.get("cut") or {"nodes": {}, "messages": {}})
    old = (previous.get("cut") or {}).get("nodes") or {}
    for identifier, version in cut.get("nodes", {}).items():
        before = old.get(identifier) or {}
        if not (before.get("incorporated") and before.get("fingerprint") is not None and
                before.get("fingerprint") == version.get("fingerprint")):
            version.update(incorporated=False, ranges=[], deliberatelyOmitted=["Not selected for this research focus."])
    for item in selected.get("items") or []:
        if item.get("status") == "missing":
            continue
        provenance = (item.get("file") or {}).get("provenance") or {}
        for identifier, version in (provenance.get("cut") or {}).get("nodes", {}).items():
            if version.get("incorporated"):
                cut.setdefault("nodes", {})[identifier] = version
        handles = [call.get("params", {}).get("node_handle") for call in item.get("calls") or []
                   if call.get("family") in ("node", "anchor") and call.get("verb") in ("read", "point.read")]
        for identifier, version in cut.get("nodes", {}).items():
            if identifier in handles or version.get("handle") in handles:
                version.update(incorporated=True, pending=False)
    return cut


async def _execute(cache, run, wf, gather, researcher, writer, quota, current_reader, prompt_builder, clock):
    """Resolve program-record triggers before preparing or publishing either mode's account."""
    from oc_view_cache import choose_action
    scratch = Path(run["scratch"])
    if run.get("state") == "summarizing" and not load_json(scratch / "generation.json"):
        # The one-shot writer owns its process/pipes. After owner loss its
        # unobserved result is not permission to launch a duplicate model call.
        raise RuntimeError("The owner stopped during the sealed call and no result was retained. The original call was not replayed; its outcome is unobservable.")
    while True:
        previous = cache.load_entry(run["key"]) or {}
        packet = None if run.get("regather") else cache.load_gathering()
        recovered = load_json(scratch / "generation.json")
        if recovered and recovered.get("account", {}).get("text"):
            account, bundle = recovered["account"], recovered["bundle"]
        else:
            _save_run(cache, run, state="gathering")
            row = _row(run["row"])
            current = current_reader(row)
            if asyncio.iscoroutine(current):
                current = await current
            frozen = load_json(scratch / "research-input.json")
            resuming = bool(run["mode"] == "research" and run.get("sessionId") and run.get("manifestPath") and
                            run.get("gathererSocket") and frozen)
            if resuming:
                bundle, packet, previous = frozen["bundle"], frozen.get("packet"), frozen.get("previous") or previous
                _save_run(cache, run, resumeGatherer=True)
            elif gather.__module__ == "oc_view_story" and (run["kind"] == "probe" or
                    run["mode"] == "research" and packet and run["kind"] != "delta" and not run.get("regather")):
                from oc_view_story import probe_program
                metadata = await probe_program(run["target"], wf=wf,
                                               previous_cut=previous.get("cut") or (packet or {}).get("cut"),
                                               purpose_sources=previous.get("purposeSources") or (packet or {}).get("purposeSources"))
                purpose = await _purpose_probe(wf, run, previous, metadata) if previous else metadata.get("purposeChanged")
                action = choose_action(previous, run["configuration"], probe={"changed": metadata.get("changed"),
                                       "purposeChanged": purpose, "estimatedTokens": previous.get("estimatedTokens")},
                                       refresh=run.get("refresh", False), now=clock())
                if run["kind"] == "probe" and not action.get("kind"):
                    _save_run(cache, run, state="ready", finishedAt=clock(), noGeneration=True,
                              reason=action.get("reason"), freshness="metadata-only")
                    await complete_markers(cache, run, wf=wf)
                    shutil.rmtree(scratch)
                    return run
                if (run["mode"] == "research" and packet and run["kind"] != "delta" and
                        action.get("kind") != "probe" and not action.get("regather")):
                    # New research focus: previous actual packet, a fresh
                    # identities-only list, and current context, not all AP bodies.
                    # Unknown due-ness is not a new focus: it still needs the
                    # collector below to distinguish program progress from context.
                    bundle = {**metadata, "text": "Fresh source identities are in the supplied inventory. Select from the previous full gathering and supplement missing/stale/partial sources.",
                              "items": [], "purposeFingerprint": previous.get("purposeFingerprint") or packet.get("purposeFingerprint"),
                              "purposeSources": packet.get("purposeSources") or [],
                              "watermark": previous.get("watermark"), "registry": (cache.load_program() or {}).get("registry") or [],
                              "current": current, "gatheringAction": "supplement", "estimatedTokens": previous.get("estimatedTokens"),
                              "fullEstimatedTokens": previous.get("estimatedTokens"), "policy": packet.get("policy")}
                    _save_run(cache, run, kind=action.get("kind") or "focus", regather=False)
                else:
                    if action.get("kind") and action["kind"] != "probe":
                        _save_run(cache, run, kind=action["kind"], regather=action.get("regather", False))
                    bundle = await gather(run["target"], wf=wf, card=run["row"].get("card"), sessions=run["row"].get("members"),
                                          previous_cut=previous.get("cut"), packet=packet, regather=run.get("regather", False),
                                          delta=run["kind"] in ("delta", "probe"), current=current)
            else:
                bundle = await gather(run["target"], wf=wf, card=run["row"].get("card"), sessions=run["row"].get("members"),
                                      previous_cut=previous.get("cut"), packet=packet, regather=run.get("regather", False),
                                      delta=run["kind"] in ("delta", "probe"), current=current)
            purpose_changed = bool(previous.get("purposeFingerprint") and bundle.get("purposeFingerprint") != previous["purposeFingerprint"])
            probe = {"changed": bundle.get("changed"), "purposeChanged": purpose_changed,
                     "estimatedTokens": bundle.get("fullEstimatedTokens") or previous.get("estimatedTokens") or bundle.get("estimatedTokens"),
                     "deltaTokens": bundle.get("estimatedTokens")}
            if not resuming and (run["kind"] in ("probe", "delta") or purpose_changed and not run.get("regather")):
                action = choose_action(previous, run["configuration"], probe=probe, refresh=run.get("refresh", False), now=clock())
                if not action.get("kind") or action["kind"] == "probe":
                    _save_run(cache, run, state="ready", finishedAt=clock(), noGeneration=True,
                              reason=action.get("reason") or "No eligible new program records; the known account was reused.")
                    await complete_markers(cache, run, wf=wf)
                    shutil.rmtree(scratch)
                    return run
                _save_run(cache, run, kind=action["kind"], regather=action.get("regather", False), reason=action.get("reason"))
                if run["kind"] != "delta":
                    bundle = await gather(run["target"], wf=wf, card=run["row"].get("card"), sessions=run["row"].get("members"),
                                          previous_cut=previous.get("cut"), packet=packet, regather=run.get("regather", False),
                                          delta=False, current=current)
            _save_run(cache, run, observedCut=bundle.get("cut"), gatheringAction=bundle.get("gatheringAction"))
            if run["mode"] == "summary" and not run.get("json") and not run.get("markers"):
                # A metadata-only check creates no notification garbage. Attach
                # the optional marker only once actual generation is selected.
                try:
                    with cache.lock("marker-" + run["runId"]):
                        latest = cache.load_run(run["runId"]) or run
                        if not latest.get("markers"):
                            handle = await _capture(wf, run, ordinary=True)
                            _save_run(cache, run, markers=[handle])
                except Exception as error:
                    _save_run(cache, run, warning=f"Text wait marker unavailable ({error}); rerun view to poll locally.")
            refusal, quota_line = await asyncio.to_thread(quota)
            _save_run(cache, run, quota=quota_line)
            if refusal:
                with cache.lock():
                    _failed_entry(cache, run, refusal, quota=True, now=clock())
                _save_run(cache, run, state="failed", finishedAt=clock(), error=refusal, quotaRefused=True,
                          nextAutomaticAt=clock() + 3600)
                await complete_markers(cache, run, wf=wf)
                shutil.rmtree(scratch)
                return run
            if run["mode"] == "research":
                if not run.get("result"):
                    _save_run(cache, run, result=await _capture(wf, run, ordinary=False, cache=cache))
                if researcher is None:
                    from oc_view_research import gather_research
                    researcher = gather_research
                _save_run(cache, run, previous=previous)
                if not resuming:
                    write_json(scratch / "research-input.json", {"bundle": bundle, "packet": packet, "previous": previous})
                async def progress(**changes):
                    state = changes.pop("phase", None)
                    _save_run(cache, run, **({"state": state} if state else {}), **changes)
                selected = await researcher(run, bundle, packet=packet, wf=wf, progress=progress)
                # The renderer's actual selected bodies are the research evidence;
                # deterministic framing/current material still belongs to this owner.
                cut = _research_cut(bundle, selected, previous)
                orientation = bundle.get("orientation") or ""
                if orientation and orientation in selected.get("text", ""):
                    orientation = ""
                bundle = {**bundle, **selected, "cut": cut, "orientation": orientation, "history": "", "overlays": ""}
                _save_run(cache, run, usage=selected.get("usage") or {},
                          sessionId=selected.get("sessionId") or run.get("sessionId"),
                          investigator=selected.get("investigator") or run.get("investigator"))
            # Native messages are current context, not a generation trigger.
            # Refresh them after preparation/research using the gathered registry,
            # without rewriting files an active gatherer may still be reading.
            latest_row = _row(run["row"])
            latest_row.registry = bundle.get("registry") or []
            latest_row.quick = bundle.get("quick")
            current = current_reader(latest_row)
            if asyncio.iscoroutine(current):
                current = await current
            if run["mode"] == "summary" and "measurements" in bundle:
                from oc_view_story import _finalize
                bundle.setdefault("cut", {})["messages"] = {}
                bundle = _finalize(bundle, current)
            elif isinstance(current, dict):
                from oc_view_story import _hash
                bundle.setdefault("cut", {})["messages"] = {
                    m.get("id") or _hash([m.get("sessionId"), m.get("at"), m.get("text")]):
                        {"sessionId": m.get("sessionId"), "at": m.get("at"), "fingerprint": _hash(m.get("text") or ""), "incorporated": True}
                    for m in current.get("messages") or []}
            _save_run(cache, run, state="rendering")
            prompt = prompt_builder(bundle, card=run["row"].get("card"),
                                    prior=previous.get("account") if run["kind"] == "delta" else None,
                                    current=current, hint=run.get("hint"), now=clock(), state=run["row"].get("state"))
            (scratch / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
            _save_run(cache, run, state="summarizing", promptCharacters=len(prompt), promptBytes=len(prompt.encode("utf-8")),
                      estimatedTokens=(len(prompt) + 3) // 4)
            def call():
                with writer_slot(cache.directory.parent):
                    return writer(prompt, run["configuration"]["model"], run["configuration"]["effort"], hint=run.get("hint"))
            account = await asyncio.to_thread(call)
            if account.get("status") != "ready" or not str(account.get("text") or "").strip():
                raise RuntimeError(account.get("error") or "The account writer returned no useful text.")
            account["runId"] = run["runId"]
            # This recovery file prevents regenerating after publication/storage loss.
            write_json(scratch / "generation.json", {"account": account, "bundle": bundle})
        _save_run(cache, run, state="publishing", usage={**(run.get("usage") or {}), "sealed": {
                  "usage": account.get("usage") or {}, "model": account.get("model"), "effort": account.get("effort"),
                  "account": account.get("account"), "seconds": account.get("seconds")}})
        if run["mode"] == "research":
            await publish_answer(cache, run, account, wf=wf)
            if not run.get("terminalMarkerAcknowledged"):
                _reply(await wf.call("node", "append_note", {"node_handle": run["result"],
                      "text": "## Boom update ready\n\n" + typed_marker(run, state="ready")}))
                _save_run(cache, run, terminalMarkerAcknowledged=True)
        with cache.lock():
            current_entry = cache.load_entry(run["key"]) or {}
            old_at = (current_entry.get("account") or {}).get("at") or 0
            if old_at > (account.get("at") or 0) and (current_entry.get("account") or {}).get("runId") != run["runId"]:
                raise RuntimeError("A newer account generation already exists; this late result was retained, not overwritten.")
            if run["kind"] != "delta":
                cache.store_gathering({**bundle, "text": bundle.get("text") or "", "gatheredAt": clock(),
                                       "hint": run.get("hint"), "mode": run["mode"], "policy": bundle.get("policy") or run["configuration"]["policy"],
                                       "accountPolicy": run["configuration"]["policy"]})
            entry = _entry_after(run, previous, account, bundle)
            cache.save_entry(run["key"], entry)
            meta = cache.load_program() or {}
            meta.update(handle=run["target"], registry=bundle.get("registry"), lastUse=clock(),
                        aliases=list(dict.fromkeys([*(meta.get("aliases") or []), run["target"], run["program"]])))
            cache.save_program(meta)
        _save_run(cache, run, localPublished=True)
        latest = cache.load_run(run["runId"]) or run
        if latest.get("fullOwed"):
            (scratch / "generation.json").unlink(missing_ok=True)
            (scratch / "research-input.json").unlink(missing_ok=True)
            _save_run(cache, run, kind="full", regather=True, refresh=True, fullOwed=False, previousAt=account["at"],
                      state="gathering", answerAcknowledged=False, appendStarted=False, appendInvocation=None,
                      terminalMarkerAcknowledged=False, resumeGatherer=False, sessionId=None, gathererSocket=None,
                      manifestPath=None, gathererInputs=None,
                      priorCycles=[*(run.get("priorCycles") or []), {"usage": run.get("usage"), "finishedAt": clock()}])
            continue
        _save_run(cache, run, state="ready", finishedAt=clock(), error=None, nextAutomaticAt=None)
        await complete_markers(cache, run, wf=wf)
        shutil.rmtree(scratch)
        return run


def find_run(run_id, *, root=None, program=None):
    """Read-only receipt lookup for the existing typed socket wait."""
    from oc_view_cache import ROOT
    root = Path(root or ROOT)
    paths = [root / program / "runs" / run_id / "run.json"] if program else root.glob(f"*/runs/{run_id}/run.json")
    for path in paths:
        value = load_json(path)
        if value and value.get("runId") == run_id:
            return value
    return None


def main(argv=None):
    """Internal launcher route, not another public boom/research command."""
    from oc_view_cache import Cache, ROOT, SCRATCH
    parser = argparse.ArgumentParser(description="Internal detached boom owner")
    parser.add_argument("--program", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--scratch", type=Path, default=SCRATCH)
    args = parser.parse_args(argv)
    cache = Cache(args.program, root=args.root, scratch=args.scratch)
    result = asyncio.run(owner(cache, args.run))
    return 0 if result and result.get("state") == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
