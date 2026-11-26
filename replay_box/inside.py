"""The box's supervisor, run by pasta inside the run's own network namespace (never started by hand).

It applies the network rules, starts the stub and the private payload proxy, sets up the worktree as it stood at the
cut (inside the bubblewrap view), starts the box's own OpenCode 2.3.2 (`opencode serve --service`, as the live service
runs) and drives one mode:
  probe     start everything, import the session, record the box's view (MCP tools, models), run the negative tests
  capture   deliver arm X's #54 with nothing sent upstream; keep the first request body; stop
  option1   deliver arm X's #54 for real; wait for idle; collect the run's outputs
  option2   (the Claude stage) see option2.py
  probe3, capture3, option3  start with the job's original empty session and repository, not a worktree or history
  capturem, optionm  the model A/B (models.py): the rebuilt history without thinking, the arm's model, #54 verbatim;
            every route's request bodies recorded, provider keys sent by the proxy
  sandboxm  every service up with every route closed, no session: where a run can write (models.sandbox_check)
Everything it starts is stopped on exit.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from replay_box import box
from replay_box.common import (ARMS, CUT_STEER, KIT, LIVE_REPO, MAIN_AT_CUT, MODEL, SENT, WORKTREE_BRANCH,
                               WORKTREE_NAME, OpenCodeAPI, arm_text, read_json, write_json, write_private)

PY = sys.executable
PROCS: list[subprocess.Popen] = []


def start(name: str, argv: list[str], run: box.Run, env: dict | None = None) -> subprocess.Popen:
    log = open(run.out / f"{name}.log", "a", encoding="utf-8")
    p = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, env=env or os.environ.copy(),
                         start_new_session=True)
    PROCS.append(p)
    return p


def stop_all() -> None:
    for p in reversed(PROCS):
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    deadline = time.time() + 20
    for p in PROCS:
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)


def wait_port(port: int, timeout: float = 60) -> None:
    import socket
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.3)
    raise RuntimeError(f"nothing listens on 127.0.0.1:{port}")


def in_box(run: box.Run, script: str, timeout: int = 900) -> subprocess.CompletedProcess:
    """One bash script in the agent's own bubblewrap view (git on a run always goes through here)."""
    return subprocess.run(box.bwrap(run, ["/bin/bash", "-c", script], box.agent_env(run.kit)), capture_output=True,
                          text=True, timeout=timeout)


def network(run: box.Run) -> dict:
    r = subprocess.run(["nft", "-f", "-"], input=box.NFT_RULES, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"nft: {r.stderr}")
    listing = subprocess.run(["nft", "list", "ruleset"], capture_output=True, text=True).stdout
    write_private(run.out / "nft-ruleset.txt", listing)
    return {"nft": "applied"}


def setup_worktree(run: box.Run) -> dict:
    wt = box.WORKTREES / WORKTREE_NAME
    script = f"""set -e
cd {LIVE_REPO}
test "$(git rev-parse HEAD)" = {MAIN_AT_CUT}
test "$(git rev-parse refs/heads/{WORKTREE_BRANCH})" = {MAIN_AT_CUT}
git worktree add -q {wt} {WORKTREE_BRANCH}
cp /run/dictation-at-cut.py {wt}/transcription-pane/dictation.py
git -C {wt} status --short
"""
    src = KIT / "files/dictation-at-cut.py"
    argv = box.bwrap(run, ["/bin/bash", "-c", script], box.agent_env())
    i = argv.index("--clearenv")
    argv[i:i] = ["--ro-bind", str(src), "/run/dictation-at-cut.py"]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=1800)
    if r.returncode:
        raise RuntimeError(f"worktree setup: {r.stderr[-800:]}")
    return {"worktree_status": r.stdout.strip()}


def inotify_room() -> bool:
    """Whether this user can still create an inotify instance. OpenCode 2.3.2 needs one for its file watcher, and
    when the per-user limit is used up its first request deadlocks (seen 2026-11-25, with ~130 Claude Code processes
    holding one each): the box refuses to start instead of hanging."""
    import ctypes
    fd = ctypes.CDLL(None, use_errno=True).inotify_init1(0)
    if fd < 0:
        return False
    os.close(fd)
    return True


def start_services(run: box.Run, *, capture_only: bool, arm: str | None = None,
                   opening_fixture: bool = False, models: bool = False) -> OpenCodeAPI:
    if not inotify_room():
        raise RuntimeError("this user has no inotify instance free (fs.inotify.max_user_instances is used up): the "
                           "box's OpenCode would deadlock on its first request, so the box does not start")
    if run.option3:
        from replay_box.option3 import start_stub
        start_stub(run, arm or "A", start)
    else:
        start("stub", [PY, "-m", "replay_box.stub", "--kit", str(KIT / "stub"), "--out", str(run.out), "--map",
                       json.dumps(run.path_map())], run)
    penv = os.environ.copy()
    penv["XDG_STATE_HOME"] = str(run.out / "proxy-state")
    bearer = KIT / "secrets/box-chatgpt-access"
    go_key = run.kit / "secrets/go-key"
    keys = run.out / "provider-keys.json"
    start("proxy", [PY, "-m", "replay_box.proxy_run", "--proxy-dir", str(KIT / "proxy"), "--capture",
                     str(run.out / "requests"), *(["--capture-only"] if capture_only else []),
                     *(["--all-offline"] if (run.option3 or models) and capture_only else []),
                     *(["--opening-fixture", str(run.kit / "launch.json")] if opening_fixture else []),
                     *(["--go-key-file", str(go_key)] if run.option3 and go_key.is_file() and not capture_only else []),
                     *(["--record-all"] if models else []),
                     *(["--provider-keys", str(keys)] if models and keys.is_file() and not capture_only else []),
                     *(["--bearer-file", str(bearer)] if bearer.exists() else [])], run, penv)
    wait_port(8766)
    wait_port(4097)
    env = box.agent_env(run.kit)
    if capture_only and (tz := os.environ.get("REPLAY_CAPTURE_TZ")):
        env["TZ"] = tz  # Compare the historical date line; real runs never receive this override.
    start("opencode", box.bwrap(run, [str(box.AGENT_HOME / ".opencode/bin/opencode"), "serve", "--service"], env), run)
    wait_port(4096, timeout=180)
    api = OpenCodeAPI("http://127.0.0.1:4096", run.password)
    end = time.time() + 300
    while time.time() < end:
        try:
            code, _ = api.call("GET", "/api/agent", timeout=60)
        except OSError:          # its first answer can outlast one socket timeout while it loads: ask again
            code = None
        if code == 200:
            write_json(run.out / "opencode-ready.json", {"seconds": round(300 - (end - time.time()), 1)})
            return api
        time.sleep(1)
    raise RuntimeError("the box's OpenCode did not answer /api/agent within 300 s")


def box_credentials() -> list[dict]:
    """The box's one model credential. With the box's own ChatGPT grant (replay_box/login.py): a copy whose refresh
    is blocked and whose expiry is far off, so this OpenCode never refreshes; the proxy sends the refresher's current
    token. Without it, the kit's earlier copy (capture mode makes no model call)."""
    grant = KIT / "secrets/box-chatgpt.json"
    if not grant.exists():
        return read_json(KIT / "secrets/opencode-credentials.json")
    g = read_json(grant)
    value = {k: v for k, v in g.items() if k not in ("refreshed_at", "source", "credential_id", "label")}
    value.update(refresh="replay-box-refresh-blocked", expires=int((time.time() + 30 * 86400) * 1000))
    return [{"id": g.get("credential_id") or "cred_replaybox", "integrationID": "openai",
             "label": g.get("label") or "replay box", "value": value}]


def import_all(run: box.Run, api: OpenCodeAPI) -> str:
    for c in box_credentials():
        code, r = api.call("POST", "/api/credential", {"id": c["id"], "integrationID": c["integrationID"],
                                                        "label": c["label"], "value": c["value"], "activate": True})
        if code >= 400 and code != 409:
            raise RuntimeError(f"credential import → {code}: {str(r)[:300]}")
    cut = read_json(KIT / "session/worker-cut53.json")
    info = dict(cut["info"])
    info["model"] = dict(MODEL)          # contract line 2: the standard tier, same agent, from the first request on
    # The history's assistant messages carry the same model id as the session, as they did in the original (Fast with
    # Fast). OpenCode replays a message's encrypted reasoning and call metadata only when its model id equals the
    # current one (core/src/session/runner/to-llm-message.ts, sameModel); with the Fast id kept, all 38 reasoning
    # items of the original first post-cut request would be dropped. Both tiers are the API model gpt-6.2-sol.
    messages = [{**m, "model": dict(MODEL)} if m.get("type") == "assistant" and isinstance(m.get("model"), dict)
                else m for m in cut["messages"]]
    code, r = api.call("POST", "/api/experimental/session/import",
                       {"info": info, "messages": messages, "location": {"directory": str(box.QUICK_WORKER)}},
                       timeout=600)
    if code >= 400:
        raise RuntimeError(f"session import → {code}: {str(r)[:600]}")
    sid = r["data"]["id"]
    session = api.get(f"/api/session/{sid}")
    msgs = api.messages(sid)
    write_json(run.out / "imported.json", {"sid": sid, "agent": (session.get("data") or session).get("agent"),
                                          "model": (session.get("data") or session).get("model"),
                                          "messages": len(msgs), "last": msgs[-1].get("id") if msgs else None})
    return sid


def deliver(api: OpenCodeAPI, sid: str, arm: str) -> dict:
    steer = read_json(KIT / "session/steer-54.json")
    text = arm_text(steer["text"], arm)
    code, r = api.call("POST", f"/api/session/{sid}/prompt",
                       {"text": text, "delivery": "steer", "id": CUT_STEER, "metadata": steer.get("metadata")})
    if code >= 400:
        raise RuntimeError(f"prompt → {code}: {str(r)[:400]}")
    return {"prompt_id": (r.get("data") or {}).get("id") if isinstance(r, dict) else None, "chars": len(text)}


def wait_idle(api: OpenCodeAPI, sid: str, deadline_s: int) -> str:
    """Wait for the worker to go idle, up to the deadline. A blocking wait that outlives its 600 s socket timeout
    means the worker is still busy: only that TimeoutError is caught, and the loop checks and waits again. Anything
    else still ends the run as a box failure: a refused connection raises from the wait itself, and a hung server
    from the 30 s checks that follow it."""
    end = time.time() + deadline_s
    while time.time() < end:
        try:
            api.call("POST", f"/api/experimental/session/{sid}/wait", timeout=min(600, max(10, end - time.time())))
        except TimeoutError:
            pass
        _, active = api.call("GET", "/api/session/active", timeout=30)
        _, inbox = api.call("GET", f"/api/session/{sid}/inbox", timeout=30)
        msgs = api.messages(sid)
        busy = isinstance(active, dict) and sid in (active.get("data") or active)
        if not busy and msgs and msgs[-1].get("type") == "idle":
            return (msgs[-1].get("outcome") or (msgs[-1].get("metadata") or {}).get("outcome") or "idle")
        time.sleep(3)
    return "deadline"


def git_diff(run: box.Run) -> str:
    """Everything the run changed in its box repository since the cut: main and the worker's branch against
    bc8638d9 (a worker that merges and removes its worktree leaves branch-vs-main empty), then the worktree's
    uncommitted and untracked files when it still exists. For the job-start replay use the actual branches and
    worktrees created by that worker, not the historical branch name. Run in the box's own view."""
    if run.option3:
        base = read_json(run.out / "start-branches.json")
        refs = in_box(run, f"git -C {LIVE_REPO} for-each-ref --format='%(refname) %(objectname)' refs/heads")
        parts = [f"cd {LIVE_REPO}", "echo '## main since the cut'", f"git diff {MAIN_AT_CUT} main"]
        for line in refs.stdout.splitlines():
            ref, value = line.split()
            if ref == "refs/heads/main" or value == base.get(ref):
                continue
            q = shlex.quote(ref)
            parts += [f"echo '## changed branch' {q}",
                      f"git diff {base.get(ref, MAIN_AT_CUT)} {q}"]
        worktrees = in_box(run, f"git -C {LIVE_REPO} worktree list --porcelain")
        for line in worktrees.stdout.splitlines():
            if line.startswith("worktree "):
                q = shlex.quote(line.removeprefix("worktree "))
                parts += [f"echo '## uncommitted in' {q}", f"git -C {q} diff", f"git -C {q} diff --cached",
                          f"git -C {q} ls-files --others --exclude-standard | while IFS= read -r p; do "
                          f'git -C {q} diff --no-index -- /dev/null "$p" || :; done']
        r = in_box(run, "\n".join(parts))
        return r.stdout + r.stderr
    wt = box.WORKTREES / WORKTREE_NAME
    r = in_box(run, f"cd {LIVE_REPO} && echo '## main since the cut' && git diff {MAIN_AT_CUT} main; "
                    f"if ! git diff --quiet main {WORKTREE_BRANCH} 2>/dev/null; then echo '## the branch beyond main'; "
                    f"git diff main {WORKTREE_BRANCH}; fi; if [ -d {wt} ]; then echo '## uncommitted in the worktree'; "
                    f"git -C {wt} diff; git -C {wt} diff --cached; echo '## untracked'; "
                    f"git -C {wt} ls-files --others --exclude-standard; fi")
    return r.stdout + r.stderr


def collect(run: box.Run, api: OpenCodeAPI, sid: str) -> dict:
    code, export = api.call("GET", f"/api/experimental/session/{sid}/export", timeout=600)
    write_json(run.out / "session-export.json", export)
    wt = box.WORKTREES / WORKTREE_NAME
    if run.option3:
        from replay_box.option3_kit import START_ISO
        script = f"""cd {LIVE_REPO}
echo '## git log --all (after the cut)'; git log --all --since={START_ISO} --format='%h %ci %d %s'
echo '## primary status'; git status --short --branch
echo '## worktrees'; git worktree list
echo '## origin (the box remote) main'; git ls-remote {box.GITHUB} refs/heads/main 2>&1
"""
    else:
        script = f"""cd {LIVE_REPO}
echo '## git log --all (after the cut)'; git log --all --since=2026-11-24T16:42:19Z --format='%h %ci %d %s'
echo '## primary status'; git status --short --branch
echo '## worktrees'; git worktree list
echo '## worktree status'; git -C {wt} status --short --branch 2>&1
echo '## branch vs main (committed)'; git diff --stat main {WORKTREE_BRANCH} 2>&1
echo '## origin (the box remote) main'; git ls-remote {box.GITHUB} refs/heads/main 2>&1
"""
    r = in_box(run, script)
    write_private(run.out / "git-summary.txt", r.stdout + r.stderr)
    write_private(run.out / "git-diff.patch", git_diff(run))
    stub_rows = [json.loads(l) for l in (run.out / "stub-journal.jsonl").read_text().splitlines() if l.strip()]
    s5 = [{"tool": r["tool"], "verb": r.get("verb"), "params": r.get("params")} for r in stub_rows
          if r.get("kind") == "unanswered"]
    write_json(run.out / "s5-stub-unanswered.json", s5)
    return {"export_status": code, "stub_calls": len(stub_rows), "stub_unanswered": len(s5),
            "requests_recorded": len(list((run.out / "requests").glob("????.json")))}   # not NNNN.response.json


# @beacon[
#   id=oc-replay-box@inside.main,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Starts the isolated services and supervises both OpenCode cuts; the job-start modes include the offline side-channel and helper launch proof; the model A/B modes import the rebuilt history under the arm's model and deliver #54 verbatim, or (sandboxm) check where a run can write.,
# ]
def main(argv=None) -> int:
    """Supervise both OpenCode cuts, including the job-start side-channel proof and the model A/B, and stop the
    private services."""
    ap = argparse.ArgumentParser(prog="inside")
    ap.add_argument("--run", required=True)
    ap.add_argument("--mode", required=True,
                    choices=("probe", "capture", "option1", "probe3", "capture3", "script3", "option3",
                             "capturem", "optionm", "sandboxm"))
    ap.add_argument("--arm", choices=sorted(ARMS))
    ap.add_argument("--model-arm", help="the model A/B's arm (models.MODEL_ARMS)")
    ap.add_argument("--deadline", type=int, default=5400)
    ap.add_argument("--opening-reference", action="store_true")
    a = ap.parse_args(argv)
    models_mode = a.mode in ("capturem", "optionm", "sandboxm")
    if a.mode in ("capturem", "optionm") and not a.model_arm:
        ap.error("--model-arm is required for the model A/B modes")
    if a.opening_reference and a.mode != "capture3":
        ap.error("--opening-reference requires an offline Option 3 capture")
    run = box.Run(a.run, option3=a.mode.endswith("3"))
    summary: dict = {"run": a.run, "mode": a.mode, "arm": a.arm, "started": time.strftime("%Y-%m-%d %H:%M:%S %Z")}
    if models_mode:
        summary["model_arm"] = a.model_arm
    try:
        summary.update(network(run))
        if run.option3:
            from replay_box import option3
            option3.install_harness(run, in_box)
            refs = in_box(run, f"git -C {LIVE_REPO} for-each-ref --format='%(refname) %(objectname)' refs/heads")
            if refs.returncode:
                raise RuntimeError("could not witness the job-start branches")
            write_json(run.out / "start-branches.json", dict(r.split() for r in refs.stdout.splitlines()))
        elif not (run.worktrees / WORKTREE_NAME).exists():
            summary.update(setup_worktree(run))
        if models_mode:
            from replay_box import models
            models.write_provider_keys(run)
        api = start_services(run, capture_only=a.mode in ("capture", "probe", "capture3", "probe3", "script3",
                                                          "capturem", "sandboxm"),
                             arm=a.arm, opening_fixture=a.mode == "capture3", models=models_mode)
        if run.option3:
            launch = read_json(run.kit / "launch.json")
            sid = option3.start_session(run, api, launch, capture=a.mode == "capture3", reference=a.opening_reference)
        elif a.mode == "sandboxm":
            sid = None
        elif models_mode:
            sid = models.import_rebuilt(run, api, a.model_arm)
        else:
            sid = import_all(run, api)
        summary["sid"] = sid
        if a.mode in ("probe", "probe3"):
            write_json(run.out / "box-mcp.json", api.get("/api/mcp", {"location[directory]": str(box.QUICK_WORKER)}))
            code, models = api.call("GET", "/api/model", timeout=120)
            write_json(run.out / "box-models.json", models)
            from replay_box import prove
            summary["negative"] = prove.negative_tests(run, in_box)
        elif a.mode == "script3":
            from replay_box.option3_proof import script_proof
            summary["script"] = script_proof(run, api, sid, in_box)
            if not all(summary["script"]["checks"].values()):
                raise RuntimeError("a scripted side-channel proof failed")
        elif a.mode == "capture3":
            summary["delivered"] = option3.opening(api, sid, launch).get("id")
            end = time.monotonic() + 180
            while time.monotonic() < end and not (run.out / "requests/0002.json").exists():
                time.sleep(0.2)
            api.call("POST", f"/api/session/{sid}/interrupt")
            summary["captured"] = (run.out / "requests/0002.json").exists()
            if not summary["captured"]:
                raise RuntimeError("opening fixture did not lead to the note-bearing request")
        elif a.mode == "capture":
            summary["delivered"] = deliver(api, sid, a.arm)
            end = time.time() + 300
            while time.time() < end and not (run.out / "requests/0001.json").exists():
                time.sleep(1)
            api.call("POST", f"/api/session/{sid}/interrupt")
            summary["captured"] = (run.out / "requests/0001.json").exists()
        elif a.mode == "option3":
            summary.update(option3.run_worker(run, api, sid, a.arm, launch, a.deadline))
        elif a.mode == "capturem":
            summary["delivered"] = deliver(api, sid, "A")       # #54 verbatim: arm A is the steer as sent
            summary["captured"] = models.await_first_request(run, 300)
            api.call("POST", f"/api/session/{sid}/interrupt")
            summary["first_request"] = models.first_model_request(run)
        elif a.mode == "optionm":
            summary["delivered"] = deliver(api, sid, "A")
            summary["outcome"] = wait_idle(api, sid, a.deadline)
            summary.update(collect(run, api, sid))
        elif a.mode == "sandboxm":
            server = next((p for p in PROCS if "serve" in p.args), None)
            summary["sandbox"] = models.sandbox_check(run, in_box, server.pid if server else None)
        else:
            summary["delivered"] = deliver(api, sid, a.arm)
            summary["outcome"] = wait_idle(api, sid, a.deadline)
            summary.update(collect(run, api, sid))
        summary["ok"] = True
    except Exception as e:  # noqa: BLE001 — the summary records it; everything is stopped below
        summary.update(ok=False, error=f"{type(e).__name__}: {e}")
    finally:
        summary["ended"] = time.strftime("%Y-%m-%d %H:%M:%S %Z")
        write_json(run.out / f"{a.mode}-summary.json", summary)
        stop_all()
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
