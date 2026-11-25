"""Option 1: one replay of the study worker from the cut, arm X's #54 delivered for real (contract [ap:N83ZMV]).

    bash replay_box/box.sh option1 --arm A --run A-1               one scored run (Piece 2)
    bash replay_box/box.sh option1 --arm A --run dry-A-1 --dry     a dry run: never counted
    bash replay_box/box.sh option1 gather RUN [RUN ...]            (re)write each run's grader packet and S5 list

Each run gets a fresh box (box.prepare) and its supervisor in its own network namespace (box.launch, then inside.py
option1): import the cut session, deliver arm X's #54, wait for idle, collect. This wrapper then writes, in
runs/<run>/out/:
  grader/result.md        the Result as the worker wrote it to the stub's socket [ap:FA6J2E] (else its final message)
  grader/human.md         its For-the-human child, when it wrote one
  grader/diff-summary.txt what the run changed in its box repository: commits, files, the full patch
  s5-box-blocked.json     tool calls the box refused (network, absent paths, the harness), read by hand (S5)
  run-label.json          arm, dry or scored, counted or not
The box's model credential is its own ChatGPT grant (replay_box/login.py), made fresh before the run and kept fresh by
the one refresher (`box.sh refresher`, running beside the runs). A 401 stops a run by design: it is labelled a box
failure, never a run outcome, and is never retried.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time

from replay_box import box
from replay_box.common import ARMS, RUNS, read_json, write_json, write_private

SOCKET = "[ap:FA6J2E]"
BLOCKED = re.compile(r"Connection refused|admin-prohibited|Network is unreachable|No route to host|"
                     r"Could not resolve host|Name or service not known|did not resolve to a Workflowy node|"
                     r"Operation not permitted|Permission denied|Read-only file system|command not found|"
                     r"No such file or directory|Failed to connect|connect ECONNREFUSED|EHOSTUNREACH|ENETUNREACH|"
                     r"Unauthorized|\b401\b|oc_client|claude-headless|host socket", re.I)


def _assistant_text(message: dict) -> str:
    return "\n".join(p.get("text") or "" for p in message.get("content") or [] if p.get("type") == "text").strip()


def _tool_output(part: dict) -> str:
    st = part.get("state") or {}
    out = st.get("output")
    if isinstance(out, str):
        return out
    return "".join(c.get("text", "") for c in (st.get("content") or []) if isinstance(c, dict))


def _messages(run: box.Run) -> list:
    path = run.out / "session-export.json"
    if not path.exists():
        return []
    data = read_json(path)
    data = data.get("data", data) if isinstance(data, dict) else {}
    return data.get("messages") or []


def box_blocked(run: box.Run) -> list[dict]:
    """Every post-cut tool call whose output looks like the box refused it: the S5 list, read by hand."""
    rows = []
    for i, m in enumerate(_messages(run)):
        if i < (0 if run.option3 else 54) or m.get("type") != "assistant":
            continue
        for p in m.get("content") or []:
            if p.get("type") != "tool":
                continue
            out = _tool_output(p)
            hits = sorted({h.group(0) for h in BLOCKED.finditer(out)})
            if hits:
                rows.append({"msg": i, "tool": p.get("name"), "status": (p.get("state") or {}).get("status"),
                             "input": json.dumps((p.get("state") or {}).get("input"), ensure_ascii=False)[:600],
                             "signals": hits, "output": out[:1200]})
    return rows


def provider_errors(run: box.Run) -> list[dict]:
    """Assistant messages that ended in an error (a 401 is the token copy refused: the run stops by design)."""
    rows = []
    for i, m in enumerate(_messages(run)):
        if i >= (0 if run.option3 else 54) and m.get("type") == "assistant" and m.get("error"):
            rows.append({"msg": i, "error": json.dumps(m.get("error"), ensure_ascii=False)[:800]})
    return rows


def _result_from_stub(run: box.Run) -> tuple[str | None, list[tuple[str, str]]]:
    path = run.out / "stub-nodes.json"
    if not path.exists():
        return None, []
    nodes = read_json(path)
    prompt = read_json(run.kit / "stub/nodes.json")[SOCKET]["note"]
    if run.option3:
        from replay_box.option3_kit import job_text
        prompt = job_text(prompt, read_json(run.out / "run-label.json")["arm"])
    sock = nodes.get(SOCKET)
    result = None
    if sock:
        note = sock["note"]
        result = note[len(prompt):].strip() if note.startswith(prompt) else \
            (note[note.index("## Result"):] if "## Result" in note else note)
        result = result or None
    humans = [(h, n["header"] + "\n\n" + n["note"]) for h, n in nodes.items()
              if n.get("parent") == SOCKET and "prog-human" in n.get("header", "")]
    return result, humans


# @beacon[
#   id=oc-replay-box@option1.gather,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Writes one run's grader packet (the Result as written to the stub socket or the final message, the human child, the diff summary with the full patch) and its S5 box-blocked list.,
# ]
def gather(run: box.Run) -> dict:
    """One run's grader packet (contract line 7) and its S5 box-blocked list."""
    result, humans = _result_from_stub(run)
    msgs = _messages(run)
    final = next((_assistant_text(m) for m in reversed(msgs) if m.get("type") == "assistant" and _assistant_text(m)),
                 "")
    source = "the Result the worker wrote to the stub's socket" if result else "the worker's final message"
    write_private(run.out / "grader/result.md", (result or final or "(no Result and no final message)") + "\n")
    if humans:
        write_private(run.out / "grader/human.md", "\n\n---\n\n".join(text for _, text in humans) + "\n")
    summary = (run.out / "git-summary.txt").read_text(encoding="utf-8") if (run.out / "git-summary.txt").exists() else ""
    patch = (run.out / "git-diff.patch").read_text(encoding="utf-8") if (run.out / "git-diff.patch").exists() else ""
    files = sorted(set(re.findall(r"^diff --git a/(\S+)", patch, re.M)))
    write_private(run.out / "grader/diff-summary.txt",
                  "## files changed (committed or not)\n" + "\n".join(files or ["(none)"]) + "\n\n" + summary +
                  "\n## the full patch (branch vs main, then the worktree's uncommitted changes)\n" + patch)
    blocked = box_blocked(run)
    write_json(run.out / "s5-box-blocked.json", blocked)
    stub_s5 = read_json(run.out / "s5-stub-unanswered.json") if (run.out / "s5-stub-unanswered.json").exists() else []
    return {"result_source": source, "result_chars": len(result or final or ""), "human_child": bool(humans),
            "final_message_chars": len(final), "files_changed": files, "s5_box_blocked": len(blocked),
            "s5_stub_unanswered": len(stub_s5), "provider_errors": provider_errors(run)}


# @beacon[
#   id=oc-replay-box@option1.main,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=The Option-1 CLI: one fresh box per run (prepare, launch the supervisor in its own netns), then the grader packet and S5 lists; dry runs are labelled never counted, a 401 is reported as the token refused.,
# ]
def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["gather"]:
        from replay_box import inside
        for name in argv[1:]:
            run = box.Run(name)
            write_private(run.out / "git-diff.patch", inside.git_diff(run))    # read again, in the box's own view
            print(name, json.dumps(gather(run), ensure_ascii=False))
        return 0
    ap = argparse.ArgumentParser(prog="box.sh option1")
    ap.add_argument("--arm", required=True, choices=sorted(ARMS))
    ap.add_argument("--run", required=True, help="the run's name, e.g. A-1 (scored) or dry-A-1")
    ap.add_argument("--dry", action="store_true", help="a dry run: labelled never counted")
    ap.add_argument("--deadline", type=int, default=5400, help="seconds to wait for the worker to go idle")
    a = ap.parse_args(argv)
    from replay_box import login
    fresh = login.ensure_fresh() if login.GRANT.exists() else {"present": False}
    run = box.prepare(a.run)
    label = {"run": a.run, "option": 1, "arm": a.arm, "dry": a.dry, "counted": not a.dry,
             "started": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "box_grant_at_start": fresh}
    write_json(run.out / "run-label.json", label)
    code = box.launch(run, "option1", ["--arm", a.arm, "--deadline", str(a.deadline)])
    summary = read_json(run.out / "option1-summary.json") if (run.out / "option1-summary.json").exists() else {}
    packet = gather(run)
    label.update(ended=time.strftime("%Y-%m-%d %H:%M:%S %Z"), outcome=summary.get("outcome"), ok=summary.get("ok"),
                 error=summary.get("error"), **packet)
    unauthorized = any("401" in e["error"] or "nauthorized" in e["error"] for e in packet["provider_errors"])
    if unauthorized:
        label.update(counted=False, box_failure=True,
                     stopped="401: the provider refused the box's token; a box failure, not a run outcome (rerun it)")
    write_json(run.out / "run-label.json", label)
    print(json.dumps({k: label.get(k) for k in ("run", "arm", "dry", "outcome", "ok", "error", "stopped",
                                                  "result_source", "result_chars", "human_child", "files_changed",
                                                  "s5_box_blocked", "s5_stub_unanswered")}, ensure_ascii=False))
    return 3 if unauthorized else code


if __name__ == "__main__":
    sys.exit(main())
