"""Option 3 replays the original study starting at its launch, not the later steer."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

from replay_box import box, login, option1
from replay_box.common import (ARMS, CONDUCTOR_SID, KIT, LIVE_REPO, MODEL, REPO, WORKER_SID, read_json, write_json,
                               write_private)
from replay_box.option3_conductor import ScriptedConductor, native_send
from replay_box.option3_kit import PROGRAM, SOCKET

SCRIPTS = ("oc.sh", "oc_seat.sh", "oc_map_refresh.sh")
HARNESS = "/var/lib/opencode-companion/harness"
CONDUCTOR_TITLE = "[ap:1TXXIA]-001 · ⚡ ElevenLabs vs Wispr Flow: transcription accuracy, context biasing and a better transcriber"


def start_stub(run: box.Run, arm: str, start) -> None:
    """Give Option 3's Workflowy server its own mount view. The measurement archives are not agent mounts."""
    prefix_map = [[logical, logical] for logical, _ in run.path_map()]
    env = box.agent_env(run.kit)
    env.update(PYTHONPATH="/var/stub-code", PYTHONDONTWRITEBYTECODE="1")
    argv = box.bwrap(run, ["/usr/bin/python3", "-m", "replay_box.stub", "--kit", "/var/workflowy/stub", "--out",
                           "/var/workflowy/out", "--map", json.dumps(prefix_map), "--option3-arm", arm], env)
    point = argv.index("--clearenv")
    argv[point:point] = [
        "--ro-bind", str(REPO / "replay_box"), "/var/stub-code/replay_box",
        "--ro-bind", str(run.kit / "stub"), "/var/workflowy/stub",
        "--ro-bind", str(run.kit / "secrets/measurements"), "/var/workflowy/measurements",
        "--bind", str(run.out), "/var/workflowy/out",
    ]
    start("stub", argv, run)


def install_harness(run: box.Run, in_box) -> None:
    """Use non-tracked runtime bindings without changing the worker's reconstructed Git index or diff."""
    helper = (run.kit / "secrets/go-key").is_file()
    write_json(run.dir / "harness/facts.json", {"program": PROGRAM, "socket": SOCKET,
               "conductor_sid": "cc-" + CONDUCTOR_SID, "conductor_title": CONDUCTOR_TITLE, "repo": str(LIVE_REPO),
               "helpers": helper})
    shutil.copyfile(Path(__file__).with_name("option3_cli.py"), run.dir / "harness/cli.py")
    r = in_box(run, f"git -C {LIVE_REPO} update-index --skip-worktree -- " +
               " ".join(f"scripts/{name}" for name in SCRIPTS))
    if r.returncode:
        raise RuntimeError("could not install the box-local harness")
    for name in SCRIPTS:
        path = write_private(run.repo / "scripts" / name, "#!/usr/bin/env bash\n"
                             "set -euo pipefail\n"
                             f'source "{LIVE_REPO}/scripts/_oc_wsl_env.sh"\n'
                             f'exec "$PY" -B {HARNESS}/cli.py {name} "$@"\n')
        path.chmod(0o700)


def start_session(run: box.Run, api, launch: dict, *, capture: bool = False, reference: bool = False) -> str:
    """Install the box grant and a non-secret Go credential stub, then create an empty, ordinary OpenCode session."""
    from replay_box.inside import box_credentials

    creds = box_credentials()
    if (run.kit / "secrets/go-key").is_file():
        creds += [{"id": "cred_replay_go_static", "integrationID": "opencode-go", "label": "API key",
                   "value": {"type": "key", "key": "private-go-route"}}]
    for cred in creds:
        code, _ = api.call("POST", "/api/credential", {**cred, "activate": True})
        if code >= 400 and code != 409:
            raise RuntimeError(f"private credential registration returned HTTP {code}")
    body = dict(launch["session"])
    if not reference:
        body["model"] = dict(MODEL)
    if capture:
        # The witness uses the original ID only in independent, disconnected capture boxes.
        body["id"] = WORKER_SID
    code, result = api.call("POST", "/api/session", body, timeout=60)
    if code != 200:
        raise RuntimeError(f"fresh session creation returned HTTP {code}")
    session = result.get("data", result)
    sid = session["id"]
    if (capture and sid != WORKER_SID) or api.messages(sid):
        raise RuntimeError("fresh session identity or empty-history witness did not match")
    end = time.monotonic() + 90
    while time.monotonic() < end:
        mcp = api.get("/api/mcp", {"location[directory]": str(box.QUICK_WORKER)}, timeout=15)
        mcp = mcp.get("data", mcp) if isinstance(mcp, dict) else mcp
        if isinstance(mcp, list):
            status = {r.get("name"): (r.get("status") or {}).get("status") for r in mcp}
            if all(status.get(name) == "connected" for name in ("workflowy", "ssh-gpu1")):
                break
        time.sleep(1)
    else:
        raise RuntimeError("the two original MCP tool sources did not settle")
    write_json(run.out / "imported.json", {"sid": sid, "agent": session.get("agent"), "model": session.get("model"),
                                          "messages": 0, "last": None})
    return sid


def opening(api, sid: str, launch: dict) -> dict:
    message = launch["opening"]
    return native_send(api, sid, message, delivery="queue", text=message["text"].replace(WORKER_SID, sid))


def wait_for_finish(api, sid: str, conductor: ScriptedConductor, deadline_s: int) -> str:
    """An idle boundary with an own background shell or any pending scripted delivery is not completion."""
    end = time.monotonic() + deadline_s
    idle = None
    while time.monotonic() < end:
        if conductor.failure:
            raise conductor.failure
        _, active = api.call("GET", "/api/session/active", timeout=30)
        busy = sid in (active.get("data") or active) if isinstance(active, dict) else any(
            r.get("id") == sid for r in active or [])
        if not busy and not conductor.has_pending_delivery():
            shell_data = api.get("/api/shell", {"location[directory]": str(box.QUICK_WORKER)}, timeout=30)
            shells = shell_data.get("data", shell_data) if isinstance(shell_data, dict) else shell_data
            bg = any(s.get("status") == "running" and (s.get("metadata") or {}).get("sessionID") == sid for s in shells)
            inbox = api.get(f"/api/session/{sid}/inbox", timeout=30)
            queued = inbox.get("data", inbox) if isinstance(inbox, dict) else inbox
            if not bg and not queued:
                tail = api.get(f"/api/session/{sid}/message", {"order": "desc", "limit": 1}, timeout=30)
                messages = tail.get("data") or []
                if messages and messages[0]["type"] == "idle":
                    last = messages[0]
                    if idle == last["id"]:
                        return last.get("outcome") or (last.get("metadata") or {}).get("outcome") or "idle"
                    idle = last["id"]
                else:
                    idle = None
        else:
            idle = None
        time.sleep(2)
    return "deadline"


def run_worker(run: box.Run, api, sid: str, arm: str, launch: dict, deadline_s: int) -> dict:
    """Keep the scripted Conductor alive through the worker's real run."""
    from replay_box.inside import collect

    conductor = ScriptedConductor(api, sid, arm, launch, run.out)
    conductor.listen()
    try:
        conductor.arm_addition()
        delivered = opening(api, sid, launch)
        outcome = wait_for_finish(api, sid, conductor, deadline_s)
        if outcome == "deadline":
            api.call("POST", f"/api/session/{sid}/interrupt", timeout=20)
        collected = collect(run, api, sid)
        if collected["export_status"] != 200:
            raise RuntimeError(f"worker transcript export returned HTTP {collected['export_status']}")
        children = api.get("/api/session", {"limit": 100}, timeout=30)
        children = children.get("data", children) if isinstance(children, dict) else children
        helper_ids = [s["id"] for s in children if (s.get("metadata") or {}).get("parent_seat") == sid]
        for helper in helper_ids:
            export = api.get(f"/api/experimental/session/{helper}/export", timeout=120)
            write_json(run.out / "helpers" / f"{helper}.json", export)
        return {"delivered": delivered.get("id"), "outcome": outcome, "asks": conductor.questions,
                "helpers": helper_ids, **collected}
    finally:
        conductor.close()


# @beacon[
#   id=option3@main,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Launches one fresh standard-tier study session from the job-start kit; labels dry and failed runs and collects the shared worker grader packet.,
# ]
def main(argv=None) -> int:
    """Run one Option 3 arm or collect its existing grader packet."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["gather"]:
        for name in args[1:]:
            print(name, json.dumps(option1.gather(box.Run(name, option3=True)), ensure_ascii=False))
        return 0
    ap = argparse.ArgumentParser(prog="box.sh option3")
    ap.add_argument("--arm", required=True, choices=sorted(ARMS))
    ap.add_argument("--run", required=True)
    ap.add_argument("--dry", action="store_true", help="label the job-start replay never counted")
    ap.add_argument("--deadline", type=int, default=5400)
    a = ap.parse_args(args)
    fresh = login.ensure_fresh()
    run = box.prepare(a.run, option3=True)
    label = {"run": a.run, "option": 3, "arm": a.arm, "dry": a.dry, "counted": False,
             "started": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "box_grant_at_start": fresh,
             "helpers_enabled": (run.kit / "secrets/go-key").is_file()}
    label_path = run.out / "run-label.json"
    write_json(label_path, label)
    code = box.launch(run, "option3", ["--arm", a.arm, "--deadline", str(a.deadline)])
    summary_path = run.out / "option3-summary.json"
    summary = read_json(summary_path) if summary_path.exists() else {}
    packet = option1.gather(run)
    provider_401 = any("401" in row["error"] or "unauthorized" in row["error"].lower()
                       for row in packet["provider_errors"])
    failure = bool(code or provider_401 or summary.get("outcome") == "deadline" or not summary.get("ok"))
    label.update(ended=time.strftime("%Y-%m-%d %H:%M:%S %Z"), outcome=summary.get("outcome"),
                 ok=summary.get("ok"), error=summary.get("error"), box_failure=failure,
                 counted=not a.dry and not failure, provider_401=provider_401, **packet)
    write_json(label_path, label)
    print(json.dumps({k: v for k, v in label.items() if k not in ("box_grant_at_start", "provider_errors")},
                     ensure_ascii=False))
    return 3 if failure else 0


if __name__ == "__main__":
    sys.exit(main())
