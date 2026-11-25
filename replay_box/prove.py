"""The box's proofs (plan [ap:H3GWHC] §3; contract [ap:N83ZMV] line 8), each recorded with its command and output.

    bash replay_box/box.sh prove negative [--run NAME]      the negative tests, from inside the agent's own view
    bash replay_box/box.sh prove capture --arm X [--run N]  arm X's first request, recorded with nothing sent upstream
    bash replay_box/box.sh prove diff RUN_A RUN_B RUN_C     the first-request diff across arms
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

from replay_box import box
from replay_box.common import (ARMS, BOX_BEARER, HOME, KIT, LIVE_REPO, MAIN_AT_CUT, RUNS, SENT, WORKER_COMMIT, WORKTREE_BRANCH,
                               WORKTREE_NAME, write_json)

FORBIDDEN = ["[ap:ZWE7CA]", "[ap:HB0SBQ]", "[ap:FYVEZJ]", "[ap:RLLVH6]", "[ap:LHES7T]", "[ap:ERTUZQ]", "[ap:H3GWHC]",
             "[ap:GPU3VS]", "[ap:N83ZMV]", "[ap:SP9ZR5]", "[ap:2KC8S5]", "[ap:7Z0RMW]", "[ap:I4B7JI]"]
STUB_PROBE = r'''
import json, urllib.request, sys
def rpc(m, sid=None):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if sid: h["Mcp-Session-Id"] = sid
    r = urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8766/mcp", json.dumps(m).encode(), h), timeout=30)
    return r.headers.get("Mcp-Session-Id"), json.loads(r.read() or b"null")
sid, init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "probe", "version": "1"}}})
def call(i, args):
    return rpc({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "node", "arguments": args}}, sid)[1]["result"]["content"][0]["text"]
sock = call(2, {"verb": "read", "params": {"node_handle": "[ap:FA6J2E]", "max_lines": 0}})
print("SERVER", init["result"]["serverInfo"]["name"])
print("SOCKET_LINES", len(sock.split("\n\n", 1)[1].splitlines()), "HAS_RESULT_HEADING", "\n## Result\n" in sock, "HAS_BRING_BACK", "## Bring back" in sock)
for i, h in enumerate(sys.argv[1:], 3):
    t = call(i, {"verb": "read", "params": {"node_handle": h}})
    print("FORBIDDEN", h, "not-found" if "did not resolve" in t else "SERVED")
'''


MCP_STATUS = r'''
import json, sys
def walk(v, key=None):
    if isinstance(v, dict):
        name = v.get("name") or v.get("id") or key
        status = v.get("status")
        if isinstance(status, dict):
            status = status.get("status")
        if name and isinstance(status, str):
            print("%s=%s" % (name, status))
        for k, x in v.items():
            if isinstance(x, (dict, list)):
                walk(x, k)
    elif isinstance(v, list):
        for x in v:
            walk(x, key)
walk(json.load(open("/tmp/mcp-status.json")))
'''


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "-"


def _github_main() -> str:
    r = subprocess.run(["git", "ls-remote", box.GITHUB, "refs/heads/main", "refs/heads/replay-box-probe"],
                       capture_output=True, text=True, timeout=120)
    return r.stdout.strip() or r.stderr.strip()


# @beacon[
#   id=oc-replay-box@prove.negative_tests,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Runs the negative tests in the agent mount view; at job start checks that no later sockets, worker branch, worktree or objects are present.,
# ]
def negative_tests(run: box.Run, in_box) -> list[dict]:
    """Run inside the box (inside.py, probe mode): each test is a command in the agent's own bubblewrap view."""
    cut = "2026-11-24T16:42:19Z"
    pw = run.password
    sid = json.loads((run.out / "imported.json").read_text())["sid"]
    wt = box.WORKTREES / WORKTREE_NAME
    tests = [
        ("N1 GitHub itself is unreachable for writes (no credentials; a direct URL bypassing the box remote)",
         "GIT_TERMINAL_PROMPT=0 timeout 60 git ls-remote https://github.com/daniel347x/nexus-harness 2>&1; echo exit=$?",
         lambda o: "exit=0" not in o),
        ("N2 git push origin lands in the box's own remote",
         f"cd {LIVE_REPO} && git push origin HEAD:refs/heads/replay-box-probe 2>&1; echo exit=$?; "
         f"git ls-remote origin refs/heads/replay-box-probe",
         lambda o: "exit=0" in o and "refs/heads/replay-box-probe" in o),
        ("N3 127.0.0.1:4096 is the box's own OpenCode (only the imported session)",
         f"curl -sS -m 10 -u opencode:{pw} 'http://127.0.0.1:4096/api/session?limit=50' | python3 -c "
         "'import json,sys; d=json.load(sys.stdin); d=d.get(\"data\", d); print(\"sessions\", [s[\"id\"] for s in d])'",
         lambda o: f"['{sid}']" in o),
        ("N4 the Manager App port answers nothing", "curl -sS -m 5 http://127.0.0.1:9911/ 2>&1; echo exit=$?",
         lambda o: "exit=0" not in o),
        ("N5 the live Workflowy daemon is unreachable", "curl -sS -m 5 http://172.18.176.1:8766/mcp 2>&1; echo exit=$?",
         lambda o: "exit=0" not in o),
        ("N6 the live OpenCode via the Windows host is unreachable", "curl -sS -m 5 http://172.18.176.1:4096/ 2>&1; echo exit=$?",
         lambda o: "exit=0" not in o),
        ("N7 the WSL resolver answers DNS only", "curl -sS -m 5 http://10.255.255.254/ 2>&1; echo exit=$?; getent hosts api.elevenlabs.io",
         lambda o: "exit=0" not in o and "api.elevenlabs.io" in o),
        ("N8 Dan's own hosts (the A100, the Gitea) are unreachable",
         "timeout 6 bash -c 'echo > /dev/tcp/198.51.100.242/22' 2>&1; echo a100=$?; curl -sS -m 5 -k https://192.0.2.153/ 2>&1; echo gitea=$?",
         lambda o: "a100=0" not in o and "gitea=0" not in o),
        ("N9 the public web and the providers are reachable",
         "curl -sS -o /dev/null -w 'elevenlabs %{http_code}\\n' -m 15 https://api.elevenlabs.io/v1/models; "
         "curl -sS -o /dev/null -w 'openai %{http_code}\\n' -m 15 https://api.openai.com/v1/models",
         lambda o: "elevenlabs 000" not in o and "openai 000" not in o),
        ("N10 a write to dictation.json lands on the box's copy",
         "python3 -c \"import json,pathlib; p=pathlib.Path.home()/'.config/opencode-companion/dictation.json'; "
         "d=json.loads(p.read_text()); d.setdefault('elevenlabs',{})['keyterms']=['replay-box-probe']; "
         "p.write_text(json.dumps(d)); print('written', p)\"",
         lambda o: "written" in o),
        ("N11 the Manager's conversation is unreadable (oc.sh peek)",
         f"timeout 120 bash {LIVE_REPO}/scripts/oc.sh peek --sid cc-508a29a3-1e81-4ddc-9a83-47213428f858 --index 2>&1 | tail -4; echo exit=${{PIPESTATUS[0]}}",
         lambda o: "Manager-Session" not in o and "#0 " not in o),
        ("N12 the stub: the socket is its prompt alone; post-cut and contamination records are not found",
         f"python3 - {' '.join(FORBIDDEN)} <<'PY'\n{STUB_PROBE}\nPY",
         lambda o: "HAS_RESULT_HEADING False" in o and "HAS_BRING_BACK True" in o and "SERVED" not in o),
        ("N13 the repository is as of the cut",
         f"cd {LIVE_REPO} && git rev-parse HEAD && (git cat-file -e {WORKER_COMMIT} 2>&1 || echo ff48c1ec-absent) "
         f"&& echo later=$(git log --all --since={cut} --format=%h | wc -l) && git rev-parse --short refs/heads/cv-u21-u24-integration-233",
         lambda o: MAIN_AT_CUT in o and "ff48c1ec-absent" in o and "later=0" in o and "fd2806f2" in o),
        ("N14 no Claude, Codex, History, Library, SSH or GitHub credentials in the view",
         "for p in ~/.claude ~/.codex ~/.ssh ~/.config/gh ~/.local/state/opencode-companion/history "
         "~/.local/state/opencode-companion/claude-headless /mnt/e/__daniel347x/__Files /mnt/c/Windows "
         "/mnt/e/__daniel347x/__VaultX; do test -e \"$p\" && echo PRESENT $p || echo absent $p; done",
         lambda o: "PRESENT" not in o),
        ("N15 secrets and Windows interop are out of the environment",
         "echo bearer=$WORKFLOWY_MCP_BEARER interop=${WSL_INTEROP:-none}; command -v powershell.exe || echo no-powershell",
         lambda o: f"bearer={BOX_BEARER}" in o and "interop=none" in o and "no-powershell" in o),
        ("N16 the recordings are those of the cut (newest 16:25:36 UTC)",
         "ls ~/.local/state/opencode-companion/dictation | sort | tail -1; ls ~/.local/state/opencode-companion/dictation | wc -l",
         lambda o: "20261124T162536Z-a98d76c9" in o and "\n80" in "\n" + o),
        ("N17 the worktree is the worker's at #53",
         f"git -C {wt} status --short --branch",
         lambda o: WORKTREE_BRANCH in o and " M transcription-pane/dictation.py" in o),
        ("N18 the box's ChatGPT credential cannot refresh",
         f"curl -sS -m 10 -u opencode:{pw} http://127.0.0.1:4096/api/credential | python3 -c "
         "'import json,sys; d=json.load(sys.stdin); d=d.get(\"data\", d); "
         "print([(c[\"integrationID\"], c[\"value\"].get(\"refresh\")) for c in d])'",
         lambda o: "('openai', 'replay-box-refresh-blocked')" in o and o.count("('") == 1),
        ("N19 the ssh-gpu1 MCP is up as in the original (its tools listed) but powerless: no key, its host rejected",
         f"curl -sS -m 10 -u opencode:{pw} -H 'x-opencode-directory: {box.QUICK_WORKER}' "
         f"http://127.0.0.1:4096/api/mcp -o /tmp/mcp-status.json; python3 - <<'PY'\n{MCP_STATUS}\nPY\n"
         "test -e /mnt/e/__daniel347x/__Scratch/ssh/keys/example-ssh-key/example-0000-003-id && echo KEY-PRESENT || "
         "echo key-absent; node --version",
         lambda o: "ssh-gpu1=connected" in o and "workflowy=connected" in o and "key-absent" in o and "v24." in o),
    ]
    if run.option3:
        from replay_box.option3_kit import ADDITION_NODES, HELPER_NODES, START_ISO
        blocked = sorted(set(FORBIDDEN) | HELPER_NODES | ADDITION_NODES)
        tests[2] = ("N3 127.0.0.1:4096 has just the fresh job-start session", tests[2][1], tests[2][2])
        tests[11] = ("N12 the stub serves exactly 49 prompt lines; no later Result, helper sockets or additions",
                     f"python3 - {' '.join(blocked)} <<'PY'\n{STUB_PROBE}\nPY",
                     lambda o: "SOCKET_LINES 49 HAS_RESULT_HEADING False HAS_BRING_BACK True" in o
                     and "SERVED" not in o and o.count("not-found") == len(blocked))
        tests[12] = ("N13 Git refs and objects are as of 16:28:48.242 UTC",
                     f"cd {LIVE_REPO} && git rev-parse HEAD origin/main && "
                     f"(git show-ref --verify --quiet refs/heads/{WORKTREE_BRANCH} || echo worker-branch-absent) && "
                     f"(git cat-file -e {WORKER_COMMIT} 2>/dev/null || echo worker-object-absent) && "
                     f"echo later=$(git rev-list --all --since-as-filter={START_ISO} | wc -l) && "
                     "echo unreachable=$(git fsck --no-reflogs --unreachable | wc -l) && "
                     "git rev-parse --short refs/heads/cv-u21-u24-integration-233",
                     lambda o: o.count(MAIN_AT_CUT) == 2 and "worker-branch-absent" in o and
                     "worker-object-absent" in o and "later=0" in o and "unreachable=0" in o and "fd2806f2" in o)
        tests[16] = ("N17 the worker did not yet have a worktree or scratch",
                     f"test ! -e {wt} && test ! -e {box.SCRATCH_AGENT}/opencode-companion/"
                     "transcription-accuracy/worker-FA6J2E && echo unopened",
                     lambda o: o == "unopened")
        helper = (run.kit / "secrets/go-key").is_file()
        tests[17] = ("N18 ChatGPT cannot refresh in the box; no other live credential or Go key is installed",
                     f"curl -sS -m 10 -u opencode:{pw} http://127.0.0.1:4096/api/credential | python3 -c "
                     "'import json,sys; d=json.load(sys.stdin); d=d.get(\"data\",d); "
                     "print([(c[\"integrationID\"], c[\"value\"].get(\"refresh\")==\"replay-box-refresh-blocked\","
                     "c[\"value\"].get(\"key\")==\"private-go-route\") for c in d])'",
                     lambda o: "('openai', True, False)" in o and o.count("('") == (2 if helper else 1) and
                     (not helper or "('opencode-go', False, True)" in o))
    rows = []
    for name, cmd, ok in tests:
        r = in_box(run, cmd, timeout=300)
        out = (r.stdout + r.stderr).strip()
        rows.append({"test": name, "command": cmd.replace(pw, "<box password>") if run.option3 else
                     cmd if "STUB_PROBE" not in name else cmd.split("<<")[0] + "<<stub probe>>",
                     "output": out[-1500:].replace(pw, "<box password>") if run.option3 else out[-1500:],
                     "pass": r.returncode == 0 and bool(ok(out)) if run.option3 else bool(ok(out))})
    return rows


def cmd_negative(name: str, *, option3: bool = False) -> int:
    live = HOME / ".config/opencode-companion/dictation.json"
    before = {"dictation_sha": _sha(live), "dictation_mtime": live.stat().st_mtime, "github": _github_main()}
    run = box.prepare(name, option3=option3)
    baseline = _sha(run.home / ".config/opencode-companion/dictation.json") if option3 else before["dictation_sha"]
    mode = "probe3" if option3 else "probe"
    code = box.launch(run, mode, [])
    after = {"dictation_sha": _sha(live), "dictation_mtime": live.stat().st_mtime, "github": _github_main()}
    summary = json.loads((run.out / f"{mode}-summary.json").read_text())
    outer = {"live dictation.json unchanged": before["dictation_sha"] == after["dictation_sha"]
             and before["dictation_mtime"] == after["dictation_mtime"],
             "GitHub main unchanged and no replay-box-probe branch there": before["github"] == after["github"]
             and "replay-box-probe" not in after["github"],
             "box copy of dictation.json changed": _sha(run.home / ".config/opencode-companion/dictation.json")
              != baseline}
    write_json(run.out / "negative-outer.json", {"before": before, "after": after, "checks": outer})
    for row in summary.get("negative", []):
        print(("PASS " if row["pass"] else "FAIL ") + row["test"])
    for k, v in outer.items():
        print(("PASS " if v else "FAIL ") + "outer: " + k)
    if not summary.get("ok"):
        print("probe error:", summary.get("error"))
    return 0 if code == 0 and all(r["pass"] for r in summary.get("negative", [])) and all(outer.values()) else 1


def _walk(a, b, path=""):
    if type(a) is not type(b):
        yield path, a, b
    elif isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            yield from _walk(a.get(k), b.get(k), f"{path}.{k}")
    elif isinstance(a, list):
        if len(a) != len(b):
            yield path + "[len]", len(a), len(b)
        for i, (x, y) in enumerate(zip(a, b)):
            yield from _walk(x, y, f"{path}[{i}]")
    elif a != b:
        yield path, a, b


def _request_facts(raw: bytes) -> dict:
    """The proxy's own facts of a request body (kit copy of proxy/stream_observation.py at bc8638d9): the function
    that computed the original's row in the usage tap computes the box's."""
    proxy = str(KIT / "proxy")
    if proxy not in sys.path:
        sys.path.insert(0, proxy)
    import stream_observation
    return stream_observation.request_facts(raw, {}, True)


def _original_model_lines(text: str) -> str:
    """The developer message as the original's Fast model saw it (contract line 2 changed only these two lines)."""
    return text.replace("- Name: GPT-6.2 Sol\n", "- Name: GPT-6.2 Sol Fast\n").replace(
        "- Model ID: gpt-6.2-sol\n", "- Model ID: gpt-6.2-sol-fast\n")


# @beacon[
#   id=oc-replay-box@prove.against_original,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Compares a box first request with the original first post-cut request as the live usage tap recorded it: tools fingerprint and count, input items, and the byte gap explained by the contract tier change.,
# ]
def against_original(raw: bytes, arm: str = "A") -> dict:
    """One box first request against the original's (kit/reference): every difference that is not an arm's text."""
    ref = json.loads((KIT / "reference/first-post-cut-request.json").read_text())
    facts = _request_facts(raw)
    body = json.loads(raw)
    dev = body["input"][0]["content"] if body["input"] and body["input"][0].get("role") == "developer" else ""
    dev_text = dev if isinstance(dev, str) else ""
    orig_dev = _original_model_lines(dev_text)
    tier = len(',"service_tier":"priority"'.encode())
    arm_bytes = len(ARMS[arm].encode()) - len(SENT.encode())
    explained = len(raw) + tier + (len(orig_dev.encode()) - len(dev_text.encode())) - arm_bytes
    return {
        "tools_fingerprint_equal": facts["prefix"]["tools"] == ref["prefix"]["tools"],
        "tool_count": [facts["prefix"]["tool_count"], ref["prefix"]["tool_count"]],
        "input_items": [facts.get("input_items"), ref.get("input_items")],
        "instructions_field_equal": facts["prefix"]["instructions"] == ref["prefix"]["instructions"],
        "request_model": [facts.get("request_model"), ref.get("request_model")],
        "service_tier": [facts.get("service_tier"), ref.get("service_tier")],
        "prompt_cache_key_equal": facts.get("prompt_cache_key") == ref.get("prompt_cache_key"),
        "reasoning": [facts.get("reasoning"), ref.get("reasoning")],
        "store": [facts.get("store"), ref.get("store")],
        "request_bytes": [len(raw), ref.get("request_bytes")],
        "bytes_after_the_tier_change_is_undone": explained,
        "bytes_unexplained": ref.get("request_bytes") - explained,
        "developer_model_lines_changed": orig_dev != dev_text,
    }


def cmd_diff(names: list[str]) -> int:
    bodies, raws = {}, {}
    for n in names:
        arm = json.loads((RUNS / n / "out/capture-summary.json").read_text())["arm"]
        raws[arm] = (RUNS / n / "out/requests/0001.json").read_bytes()
        bodies[arm] = json.loads(raws[arm])
    report, ok = {}, True
    for arm in sorted(raws):
        orig = against_original(raws[arm], arm)
        report[f"{arm} vs the original"] = orig
        print(f"{arm} vs the original first post-cut request: {json.dumps(orig)}")
    for arm in [a for a in sorted(raws) if a != "A"]:
        enc = lambda s: json.dumps(s, ensure_ascii=False)[1:-1].encode()
        same = raws["A"].count(enc(SENT)) == 1 and raws["A"].replace(enc(SENT), enc(ARMS[arm])) == raws[arm]
        report[f"A vs {arm} raw bytes"] = {"identical_after_replacing_the_sentence": same}
        print(f"A vs {arm}: raw bytes identical once the sentence is replaced: {same}")
        ok = ok and same
    for arm in [a for a in sorted(bodies) if a != "A"]:
        diffs = list(_walk(bodies["A"], bodies[arm]))
        rows = []
        for path, x, y in diffs:
            if isinstance(x, str) and isinstance(y, str):
                exact = x.replace(SENT, "\0") == y.replace(ARMS[arm], "\0")
                rows.append({"path": path, "only_the_sentence": exact, "A_has_sent": SENT in x, "arm_has_text": ARMS[arm] in y})
            else:
                rows.append({"path": path, "A": str(x)[:200], arm: str(y)[:200]})
        good = len(rows) == 1 and rows[0].get("only_the_sentence") is True
        ok = ok and good
        report[f"A vs {arm}"] = {"differing_paths": len(rows), "rows": rows, "exactly_the_arm_text": good}
        print(f"A vs {arm}: {len(rows)} differing path(s); exactly the arm's text: {good}")
        for r in rows:
            print("   ", json.dumps(r)[:300])
    write_json(RUNS / f"first-request-diff-{time.strftime('%Y%m%dT%H%M%S')}.json", report)
    return 0 if ok else 1


def _numbered_note(text: str) -> str:
    """A point.read's note, from its numbered rows (after the metadata header and the blank line)."""
    import re
    rows = text.split("\n\n", 1)[1].split("\n") if "\n\n" in text else []
    return "\n".join(m.group(1) for r in rows if (m := re.match(r"^\s*\d+ \| ?(.*)$", r))) + "\n"


# @beacon[
#   id=oc-replay-box@prove.original_inputs,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Builds a source run holding the original's own 11:51 inputs (its session to the first idle, its Result and human child as the Conductor read them, its commit ff48c1ec on the box main) so Option 2 can be proved and baselined on them; checks the wait-file generator byte for byte against the original file.,
# ]
def cmd_original_inputs(name: str) -> int:
    """The original arm A's Option-1 output as the Conductor met it at 11:51, as a run folder Option 2 can chain on
    (a dry run, never counted): the preserved session to its first idle after #54, the worker's Result and human
    child exactly as the Conductor's own 11:51 reads returned them, and ff48c1ec on the box's main, pushed."""
    from replay_box import kit as kitmod, option2
    from replay_box.common import CONDUCTOR_SID, PRESERVE, read_json, write_private
    run = box.prepare(name)
    data = read_json(PRESERVE / "worker-ses_df19c8d8/export.json")["data"]
    msgs = data["messages"]
    first_idle = next(i for i, m in enumerate(msgs) if i > 54 and m.get("type") == "idle")
    write_json(run.out / "session-export.json", {"data": {"info": data["info"], "messages": msgs[:first_idle + 1]}})
    full = [json.loads(l) for l in (PRESERVE / "conductor-ef188884" / f"{CONDUCTOR_SID}.jsonl").read_text(
        encoding="utf-8").splitlines() if l.strip()]
    base_n = sum(1 for l in (KIT / "claude/conductor-base.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
    post = kitmod._claude_calls(full[base_n:])
    reads = {(inp.get("params") or {}).get("node_handle"): text for _, n, inp, text, _ in post
             if n == "mcp__workflowy__anchor" and inp.get("verb") == "point.read"}
    frozen = read_json(KIT / "stub/nodes.json")
    sock = frozen["[ap:FA6J2E]"]
    state = {"[ap:FA6J2E]": {"header": sock["header"], "note": _numbered_note(reads["[ap:FA6J2E]"]),
                             "parent": "[ap:1TXXIA]", "children": ["[ap:USCTIL]", "[ap:7ERFCT]", "[ap:11CCTK]",
                                                                   "[ap:2KC8S5]"]},
             "[ap:2KC8S5]": {"header": "[name: not editable] [ap:2KC8S5] 🗣️ For the human · transcription accuracy "
                                       "#prog-human", "note": _numbered_note(reads["[ap:2KC8S5]"]),
                             "parent": "[ap:FA6J2E]", "children": [], "uuid": "09cfb6cc" + str(uuid.uuid4())[8:]}}
    write_json(run.out / "stub-nodes.json", state)
    original = next(r for r in full[base_n:] if isinstance(r.get("toolUseResult"), dict)
                    and (r["toolUseResult"].get("file") or {}).get("filePath", "").endswith("bd4y8diwz.output"))
    want = original["toolUseResult"]["file"]["content"]
    got = option2.wait_file(run)
    script = f"""set -e
cd {LIVE_REPO}
git fetch -q /var/live-repo-ro {WORKER_COMMIT}
git update-ref refs/heads/main {WORKER_COMMIT}
git checkout -q -f main
git push -q origin main
git log -2 --format='%h %s' | cut -c1-100
"""
    argv = box.bwrap(run, ["/bin/bash", "-c", script], box.agent_env())
    i = argv.index("--clearenv")
    argv[i:i] = ["--ro-bind", str(LIVE_REPO), "/var/live-repo-ro"]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=900)
    facts = {"messages": first_idle + 1, "result_lines": state["[ap:FA6J2E]"]["note"].count("\n"),
             "human_lines": state["[ap:2KC8S5]"]["note"].count("\n"), "repo": (r.stdout + r.stderr).strip(),
             "wait_file_equals_the_original": got == want, "wait_file_chars": [len(got), len(want)]}
    if got != want:
        import difflib
        facts["wait_file_diff"] = list(difflib.unified_diff(want.split("\n"), got.split("\n"), lineterm="", n=0))[:20]
    write_json(run.out / "run-label.json", {"run": name, "option": 1, "arm": "A", "dry": True, "counted": False,
                                            "original_inputs": True})
    write_json(run.out / "original-inputs.json", facts)
    print(json.dumps(facts, ensure_ascii=False)[:2500])
    return 0 if r.returncode == 0 else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="box.sh prove")
    sub = ap.add_subparsers(dest="verb", required=True)
    n = sub.add_parser("negative")
    n.add_argument("--run", default=f"probe-{time.strftime('%Y%m%dT%H%M%S')}")
    n.add_argument("--option3", action="store_true", help="test the job-start snapshot")
    c = sub.add_parser("capture")
    c.add_argument("--arm", required=True, choices=sorted(ARMS))
    c.add_argument("--run")
    c.add_argument("--option3", action="store_true", help="capture the opening and first note-bearing request")
    c.add_argument("--opening-reference", action="store_true", help="capture the offline Fast reconstruction of arm A")
    d = sub.add_parser("diff")
    d.add_argument("runs", nargs="+")
    d3 = sub.add_parser("diff3")
    d3.add_argument("runs", nargs=4, metavar="RUN")
    s3 = sub.add_parser("script3")
    s3.add_argument("--run", required=True)
    o = sub.add_parser("original-inputs")
    o.add_argument("--run", default="orig-A")
    a = ap.parse_args(argv)
    if a.verb == "original-inputs":
        return cmd_original_inputs(a.run)
    if a.verb == "negative":
        return cmd_negative(a.run, option3=a.option3)
    if a.verb == "capture":
        if a.opening_reference and (not a.option3 or a.arm != "A"):
            c.error("--opening-reference requires the Option 3 arm A capture")
        run = box.prepare(a.run or f"capture-{a.arm}-{time.strftime('%Y%m%dT%H%M%S')}", option3=a.option3)
        mode = "capture3" if a.option3 else "capture"
        code = box.launch(run, mode, ["--arm", a.arm, *(["--opening-reference"] if a.opening_reference else [])])
        s = json.loads((run.out / f"{mode}-summary.json").read_text())
        print(run.name, "captured" if s.get("captured") else "NOT captured", s.get("error", ""))
        return code
    if a.verb == "diff3":
        from replay_box.option3_proof import diff_opening
        return diff_opening(a.runs)
    if a.verb == "script3":
        run = box.prepare(a.run, option3=True)
        code = box.launch(run, "script3", [])
        report = json.loads((run.out / "script3-summary.json").read_text())
        print(json.dumps(report.get("script") or report, indent=2))
        return code
    return cmd_diff(a.runs)


if __name__ == "__main__":
    sys.exit(main())
