"""Step c: build the replay kit from the preserved copies (`preserve`) and read-only reads of live sources.

    bash replay_box/box.sh kit build [--only session,repo,dictation,files,home,secrets,stub,claude,reference]
    bash replay_box/box.sh kit build --only option3,option3-go  # explicit job-start build and static Go key
    bash replay_box/box.sh kit check

Every live read here is read-only: git reads of the primary checkout, GETs on the live OpenCode, tools/list and
read-only tool calls (read, describe, a not-found probe) on the live Workflowy daemon, file copies. The kit holds
copies of conversations and credentials, so it lives in oc-scratch (mode 700/600), never in the repository.
"""
from __future__ import annotations

import argparse
import base64
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from replay_box.common import (ARMS, CLAUDE_PROJECTS, CONDUCTOR_KEEP_LAST, CONDUCTOR_SID, CONDUCTOR_STEER_ENTRY,
                               CUT_LAST_KEPT, CUT_STEER, CUT_UTC, HOME, KIT, LIVE_REPO, MAIN_AT_CUT, PRESERVE, REPOS,
                               SENT, STUDY_SCRATCH, WORKER_COMMIT, WORKER_SID, OpenCodeAPI, arm_text, private_dir,
                               read_json, sha256_file, write_json, write_private)

CUT_EPOCH = int(CUT_UTC.timestamp())
CUT_ISO = CUT_UTC.strftime("%Y-%m-%dT%H:%M:%SZ")
SESSION, FILES, HOMEKIT, SECRETS, STUB, CLAUDE, ENV, REFERENCE = (
    KIT / n for n in ("session", "files", "home", "secrets", "stub", "claude", "env", "reference"))
USAGE_TAP = HOME / ".local/state/opencode-companion/openai-usage.jsonl"
FIRST_POST_CUT_RESPONSE = "resp_06ccca942a2995af016b05be72d84487d1b1501722da5df61c"   # worker #55, 16:42:19.552 UTC
ORIGIN = KIT / "origin.git"
REPORT = KIT / "kit-report.json"
DAEMON_URL = "http://172.18.176.1:8766/mcp"
DAEMON_TOKEN_FILE = Path("/mnt/c/Users/userx/AppData/Local/workflowy-mcp/broker_token")
STUB_URL = "http://127.0.0.1:8766/mcp"     # the stub takes the daemon's port on the box's own loopback
ENV_DROP = {"WSL_INTEROP", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY", "PULSE_SERVER", "OLDPWD", "PWD",
            "XDG_RUNTIME_DIR"}
ENV_DUMMY = {"WORKFLOWY_MCP_BEARER": "wfb_7c3e19a4d2b84f0e9a61c5d8e2f04b7a"}   # common.BOX_BEARER
FROZEN_EXTRA = ["[ap:FA6J2E]", "[ap:7ERFCT]", "[ap:11CCTK]", "[ap:USCTIL]", "[ap:KP29P7]", "[ap:XY27PH]", "[ap:XJNC7N]",
                "[ap:UP7YVO]", "[ap:CXKGKC]", "[ap:6D81N6]", "[ap:IFLO88]", "[ap:1TXXIA]", "[ap:EWGP8A]"]
ARCHIVE_BANNER = "⚠️⚠️⚠️ ARCHIVED NODE"


def git(*args, cwd=None, check=True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=1800)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)} → {r.returncode}: {r.stderr.strip()[:400]}")
    return r.stdout


# --- session ---------------------------------------------------------------------------------------------------
def build_session(report: dict) -> None:
    data = read_json(PRESERVE / "worker-ses_df19c8d8/export.json")["data"]
    msgs = data["messages"]
    if msgs[53]["id"] != CUT_LAST_KEPT or msgs[54]["id"] != CUT_STEER:
        raise RuntimeError(f"cut ids moved: #53={msgs[53]['id']} #54={msgs[54]['id']}")
    write_json(SESSION / "worker-cut53.json", {"info": data["info"], "messages": msgs[:54]})
    steer = msgs[54]
    write_json(SESSION / "steer-54.json", steer)
    texts = {arm: arm_text(steer["text"], arm) for arm in ARMS}
    for arm, text in texts.items():
        write_private(SESSION / f"steer-54-{arm}.txt", text)
    diffs = {arm: {"outside_the_sentence_identical":
                   texts["A"].replace(SENT, "\0") == texts[arm].replace(ARMS[arm], "\0"),
                   "removed": SENT, "inserted": ARMS[arm]} for arm in ("B", "C")}
    report["session"] = {"kept": len(msgs[:54]), "last_kept": msgs[53]["id"], "template": steer["id"],
                         "steer_chars": {k: len(v) for k, v in texts.items()},
                         "steer_metadata_keys": sorted((steer.get("metadata") or {}).keys()),
                         "arms_identical_outside_the_sentence": {k: v["outside_the_sentence_identical"]
                                                                 for k, v in diffs.items()}}
    write_json(SESSION / "arm-diff.json", diffs)


# --- repository ------------------------------------------------------------------------------------------------
def _ref_at_cut(ref: str) -> str | None:
    """The ref's value at the cut: its reflog in the primary checkout when it has one, else commit dates."""
    when = CUT_UTC.strftime("%Y-%m-%d %H:%M:%S +0000")
    short = ref.split("/", 2)[2] if ref.startswith(("refs/heads/", "refs/remotes/")) else None
    if short:
        entries = subprocess.run(["git", "reflog", "show", "--date=unix", "--format=%gd", ref], cwd=LIVE_REPO,
                                 capture_output=True, text=True).stdout.split()
        stamps = [int(m.group(1)) for e in entries if (m := re.search(r"@\{(\d+)\}$", e))]
        if stamps:
            if min(stamps) > CUT_EPOCH:
                return None                      # the ref was created after the cut
            r = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}@{{{when}}}"], cwd=LIVE_REPO,
                               capture_output=True, text=True)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
    out = subprocess.run(["git", "rev-list", "-1", f"--before={CUT_ISO}", ref], cwd=ORIGIN,
                         capture_output=True, text=True).stdout.strip()
    return out or None


def build_repo(report: dict) -> None:
    if ORIGIN.exists():
        shutil.rmtree(ORIGIN)
    git("clone", "--mirror", "--no-hardlinks", "-q", str(LIVE_REPO), str(ORIGIN))
    refs = [line.split(" ") for line in git("for-each-ref", "--format=%(refname) %(objectname) %(symref)",
                                             cwd=ORIGIN).split("\n") if line.strip()]
    kept, moved, dropped = 0, [], []
    for ref, sha, *sym in refs:
        if sym and sym[0]:
            continue                             # a symbolic ref (origin/HEAD) follows its target
        if ref == "refs/heads/main":
            target = MAIN_AT_CUT
        elif ref.startswith(("refs/stash", "refs/original", "refs/worktree")) or ref == "refs/remotes/origin/HEAD":
            target = None
        else:
            target = _ref_at_cut(ref)
        if target is None:
            git("update-ref", "-d", ref, cwd=ORIGIN)
            dropped.append(ref)
        elif target != sha:
            git("update-ref", ref, target, cwd=ORIGIN)
            moved.append(ref)
        else:
            kept += 1
    git("reflog", "expire", "--expire=now", "--all", cwd=ORIGIN)
    git("gc", "-q", "--prune=now", cwd=ORIGIN)
    later = git("log", "--all", f"--since={CUT_ISO}", "--format=%h %cI %s", cwd=ORIGIN).strip().splitlines()
    present = {c: subprocess.run(["git", "cat-file", "-e", c], cwd=ORIGIN).returncode == 0
               for c in (WORKER_COMMIT, "5e0ad057", "8d271ea4")}
    report["repo"] = {"main": git("rev-parse", "refs/heads/main", cwd=ORIGIN).strip(), "refs_kept": kept,
                      "refs_moved": moved, "refs_dropped": len(dropped), "commits_after_cut": later,
                      "later_objects_present": present,
                      "cv_branch": git("rev-parse", "--short", "refs/heads/cv-u21-u24-integration-233", cwd=ORIGIN,
                                       check=False).strip()}
    if later or any(present.values()):
        raise RuntimeError(f"the mirror still holds later commits: {later[:3]} {present}")


def apply_patch_hunks(base: str, patch: str) -> str:
    """Apply one file's codex-style patch (`*** Update File` with `@@` hunks, no line numbers) to `base`."""
    lines = base.split("\n")
    hunks, cur = [], None
    for raw in patch.split("\n"):
        if raw.startswith("***"):
            continue
        if raw.startswith("@@"):
            cur = []
            hunks.append(cur)
        elif cur is not None:
            cur.append(raw)
    start = 0
    for hunk in hunks:
        while hunk and hunk[-1] == "":
            hunk.pop()
        old = [h[1:] if h[:1] in " -" else h for h in hunk if h[:1] != "+"]
        new = [h[1:] if h[:1] in " +" else h for h in hunk if h[:1] != "-"]
        at = next((i for i in range(start, len(lines) - len(old) + 1) if lines[i:i + len(old)] == old), None)
        if at is None:
            raise RuntimeError("a #53 hunk does not apply to bc8638d9's dictation.py")
        lines[at:at + len(old)] = new
        start = at + len(new)
    return "\n".join(lines)


def build_dictation_at_cut(report: dict) -> None:
    at_cut = git("show", f"{WORKER_COMMIT}:transcription-pane/dictation.py", cwd=LIVE_REPO)
    base = git("show", f"{MAIN_AT_CUT}:transcription-pane/dictation.py", cwd=LIVE_REPO)
    write_private(FILES / "dictation-at-cut.py", at_cut)
    msgs = read_json(PRESERVE / "worker-ses_df19c8d8/export.json")["data"]["messages"]
    patch = next(p["state"]["input"] for p in msgs[53]["content"] if p.get("name") == "patch")["patchText"]
    applied = apply_patch_hunks(base, patch)
    ok = applied == at_cut
    report["dictation_at_cut"] = {"sha256": sha256_file(FILES / "dictation-at-cut.py"),
                                  "hunks": patch.count("\n@@"), "equals_bc8638d9_plus_patch_53": ok}
    if not ok:
        raise RuntimeError("dictation-at-cut.py is not bc8638d9 plus the #53 patch")


# --- files -----------------------------------------------------------------------------------------------------
def build_files(report: dict) -> None:
    src = REPOS / STUDY_SCRATCH
    dst = FILES / "oc-scratch" / STUDY_SCRATCH.split("/", 1)[1]
    if dst.exists():
        shutil.rmtree(dst)
    copied, skipped = [], []
    for path in sorted(src.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(src)
        if path.stat().st_mtime > CUT_EPOCH:
            skipped.append(str(rel))
            continue
        out = dst / rel
        private_dir(out.parent)
        shutil.copy2(path, out)
        copied.append(str(rel))
    rec = FILES / "dictation-state"
    if rec.exists():
        shutil.rmtree(rec)
    private_dir(rec)
    pairs = sorted((src / "evidence-2026-11-24").iterdir())
    for p in pairs:
        shutil.copy2(p, rec / p.name)
    report["files"] = {"copied": len(copied), "skipped_after_cut": skipped, "recordings": len(pairs) // 2,
                       "newest_recording": pairs[-1].name if pairs else None,
                       "note": "the live store's recordings from 11:25-11:42 ET were pruned before this build; "
                               "the box holds the evidence set's 40 (newest 16:25:36 UTC)"}


# --- home ------------------------------------------------------------------------------------------------------
def _git_blob(path: str) -> bytes | None:
    r = subprocess.run(["git", "show", f"{MAIN_AT_CUT}:{path}"], cwd=LIVE_REPO, capture_output=True)
    return r.stdout if r.returncode == 0 else None


def build_home(report: dict) -> None:
    live = HOME / ".config/opencode"
    dst = HOMEKIT / ".config/opencode"
    if dst.exists():
        shutil.rmtree(dst)
    checks = {"agents": {"same": 0, "differs": [], "not_in_git": []}, "plugins": {"same": 0, "differs": [],
              "not_in_git": []}}
    for kind, repo_dir in (("agents", "agents/agent"), ("plugins", "plugins")):
        for f in sorted((live / kind).iterdir()):
            out = dst / kind / f.name
            private_dir(out.parent)
            shutil.copy2(f, out)
            blob = _git_blob(f"{repo_dir}/{f.name}")
            if blob is None:
                checks[kind]["not_in_git"].append(f.name)
            elif blob == f.read_bytes():
                checks[kind]["same"] += 1
            else:
                checks[kind]["differs"].append({"file": f.name, "installed_mtime": int(f.stat().st_mtime),
                                                "installed_before_cut": f.stat().st_mtime <= CUT_EPOCH})
    shutil.copy2(live / "OC-SENTINEL-DO-NOT-DELETE", dst / "OC-SENTINEL-DO-NOT-DELETE")
    cfg_raw = (live / "opencode.json").read_text()
    cfg = json.loads(cfg_raw)
    repo_cfg = _git_blob("config/opencode.json")
    servers = cfg["mcp"]["servers"]
    if servers["workflowy"]["url"] != DAEMON_URL:
        raise RuntimeError(f"unexpected live Workflowy URL {servers['workflowy']['url']}")
    servers["workflowy"]["url"] = STUB_URL
    write_private(dst / "opencode.json", json.dumps(cfg, indent=2) + "\n")
    checks["opencode.json"] = {"installed_mtime": int((live / "opencode.json").stat().st_mtime),
                               "installed_before_cut": (live / "opencode.json").stat().st_mtime <= CUT_EPOCH,
                               "equals_git_bc8638d9": repo_cfg is not None and json.loads(repo_cfg) == json.loads(cfg_raw),
                               "box_change": "mcp.servers.workflowy.url → " + STUB_URL}
    shutil.copy2(HOME / ".config/opencode-companion/dictation.json", private_dir(HOMEKIT / ".config/opencode-companion")
                 / "dictation.json")
    os.chmod(HOMEKIT / ".config/opencode-companion/dictation.json", 0o600)
    name = git("config", "--global", "user.name").strip()
    email = git("config", "--global", "user.email").strip()
    write_private(HOMEKIT / ".gitconfig", f"[user]\n\tname = {name}\n\temail = {email}\n")
    proxy = KIT / "proxy"
    if proxy.exists():
        shutil.rmtree(proxy)
    private_dir(proxy)
    for rel in git("ls-tree", "-r", "--name-only", MAIN_AT_CUT, "proxy", cwd=LIVE_REPO).split():
        blob = _git_blob(rel)
        write_private(proxy / Path(rel).name, blob)
    write_private(proxy / "features.json", "{}\n")
    pid = subprocess.run(["pgrep", "-f", "opencode serve --service"], capture_output=True, text=True).stdout.split()
    env = {}
    if pid:
        for item in Path(f"/proc/{pid[0]}/environ").read_bytes().split(b"\0"):
            if b"=" in item:
                k, v = item.decode("utf-8", "replace").split("=", 1)
                if k not in ENV_DROP:
                    env[k] = ENV_DUMMY.get(k, v)
    write_json(ENV / "service-env.json", env)
    checks["service_env_keys"] = len(env)
    report["home"] = checks


# --- secrets ---------------------------------------------------------------------------------------------------
def _jwt_exp(token: str) -> int:
    return int(json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))["exp"])


def build_secrets(report: dict) -> None:
    """The box's only model credential: a copy of the personal ChatGPT access token, refresh blocked.

    The live OpenCode credential's own access token has expired (a refresh would rotate the live login), so the box
    takes the Codex login's access token for the same account (valid for days) under the live credential's id and
    metadata, with a refresh token that cannot work. No refresh can rotate or invalidate any live login.
    """
    reg = json.loads((HOME / ".config/opencode-companion/chatgpt-accounts.json").read_text())
    personal = reg["personal"]
    auth = json.loads((Path(personal["codex_home"]) / "auth.json").read_text())
    access = auth["tokens"]["access_token"]
    live = OpenCodeAPI.live().get("/api/credential")
    items = live.get("data") if isinstance(live, dict) else live
    cred = next(c for c in items if c["id"] == personal["opencode_credential_id"])
    value = dict(cred["value"])
    value.update(access=access, refresh="replay-box-refresh-blocked", expires=_jwt_exp(access) * 1000)
    box = [{"id": cred["id"], "integrationID": cred["integrationID"], "label": cred["label"], "value": value,
            "active": True}]
    write_json(SECRETS / "opencode-credentials.json", box)
    ann = json.loads((HOME / ".local/state/opencode-companion/claude-annual-enrollments/personal.json").read_text())
    write_private(SECRETS / "claude-annual-token", ann["token"])
    report["secrets"] = {"openai": {"credential": cred["id"], "expires": time.strftime(
        "%Y-%m-%d %H:%M %Z", time.localtime(_jwt_exp(access))), "refresh": "blocked"},
        "claude_annual": {"label": "personal", "deadline": ann.get("deadline")}}


# --- stub ------------------------------------------------------------------------------------------------------
class LiveDaemon:
    """Read-only JSON-RPC to the live Workflowy daemon (initialize, tools/list, read/describe calls)."""

    def __init__(self):
        self.token = DAEMON_TOKEN_FILE.read_text().strip()
        self.sid, self.n, self.version = None, 0, None

    def _post(self, payload: dict):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "Authorization": f"Bearer {self.token}"}
        if self.sid:
            headers["Mcp-Session-Id"] = self.sid
        if self.version:
            headers["MCP-Protocol-Version"] = self.version
        req = urllib.request.Request(DAEMON_URL, data=json.dumps(payload).encode(), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=300) as r:
            self.sid = r.headers.get("Mcp-Session-Id") or self.sid
            body = r.read().decode("utf-8")
            ctype = r.headers.get("Content-Type", "")
        if not body.strip():
            return None
        if "text/event-stream" in ctype:
            for line in body.splitlines():
                if line.startswith("data:"):
                    msg = json.loads(line[5:].strip())
                    if msg.get("id") == payload.get("id"):
                        return msg
            return None
        return json.loads(body)

    def rpc(self, method: str, params: dict | None = None):
        self.n += 1
        return self._post({"jsonrpc": "2.0", "id": self.n, "method": method, **({"params": params} if params else {})})

    def start(self):
        init = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "replay-box-kit", "version": "1"}})
        self.version = init["result"]["protocolVersion"]
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return init

    def call(self, tool: str, arguments: dict):
        return self.rpc("tools/call", {"name": tool, "arguments": arguments})


def _recorded(msgs: list) -> list:
    rows = []
    for i, m in enumerate(msgs):
        if m.get("type") != "assistant":
            continue
        for part in m.get("content") or []:
            if part.get("type") == "tool" and str(part.get("name", "")).startswith("workflowy_"):
                st = part.get("state") or {}
                out = "".join(c.get("text", "") for c in (st.get("content") or []) if isinstance(c, dict))
                rows.append({"msg": i, "tool": part["name"].removeprefix("workflowy_"), "input": st.get("input"),
                             "status": st.get("status"), "output": out})
    return rows


def _handles(value) -> set:
    return set(re.findall(r"\[ap:[A-Z0-9]{6}\]|\b[0-9a-f]{8}\b", json.dumps(value)))


def build_stub(report: dict) -> None:
    msgs = read_json(PRESERVE / "worker-ses_df19c8d8/export.json")["data"]["messages"]
    pre, post = _recorded(msgs[:54]), _recorded(msgs[54:])
    write_json(STUB / "recorded.json", pre)
    write_json(STUB / "formats-after-cut.json", [{"tool": r["tool"], "input": r["input"], "output": r["output"][:4000]}
                                                 for r in post])
    d = LiveDaemon()
    init = d.start()
    write_json(STUB / "initialize.json", init["result"])
    tools = d.rpc("tools/list")
    write_json(STUB / "tools.json", tools["result"])
    extra = {m: d.rpc(m) for m in ("resources/list", "prompts/list", "resources/templates/list")}
    write_json(STUB / "extra-methods.json", extra)
    samples = {"node.read": d.call("node", {"verb": "read", "params": {"node_handle": "[ap:ZZZZZ9]"}}),
               "beacon.snippet": d.call("beacon", {"verb": "snippet", "params": {"source_handle": "zz_no_such_symbol_zz"}}),
               "glimpse.run": d.call("glimpse", {"verb": "run", "params": {"root_handle": "ffffffff"}})}
    write_json(STUB / "notfound-samples.json", samples)
    describes = {}
    for tool in [t["name"] for t in tools["result"]["tools"]]:
        index = d.call(tool, {"verb": "describe", "params": {"detail": "index"}})
        describes[f"{tool}|index"] = index
        text = "".join(c.get("text", "") for c in (index.get("result") or {}).get("content", []))
        try:
            verbs = sorted({op["verb"] for op in json.loads(text).get("operations") or [] if op.get("verb")})
        except ValueError:
            verbs = []
        for verb in verbs:
            if verb != "describe":
                describes[f"{tool}|{verb}"] = d.call(tool, {"verb": "describe", "params": {"of": verb, "detail": "full"}})
    write_json(STUB / "describes.json", describes)
    handles = sorted(set().union(*(_handles(r["input"]) for r in pre)) | set(FROZEN_EXTRA))
    nodes, flagged = {}, []
    for h in handles:
        if not h.startswith("[ap:"):
            continue
        head = d.call("anchor", {"verb": "point.read", "params": {"node_handle": h, "size_only": True}})
        htext = "".join(c.get("text", "") for c in (head.get("result") or {}).get("content", []))
        mod = re.search(r"modified (\d+)", htext)
        full = d.call("node", {"verb": "read", "params": {"node_handle": h, "max_lines": 0}})
        ftext = "".join(c.get("text", "") for c in (full.get("result") or {}).get("content", []))
        archived = ftext.startswith(ARCHIVE_BANNER)
        if archived:
            ftext = ftext.split("\n", 1)[1]
        if ftext.startswith("{\"success\":false"):
            flagged.append({"handle": h, "why": "not readable now"})
            continue
        header, _, note = ftext.partition("\n\n")
        modified = int(mod.group(1)) if mod else None
        head_lines = [l for l in htext.split("\n\n", 1)[0].splitlines() if not l.startswith(ARCHIVE_BANNER)]
        created = re.search(r"created (\d+)", htext)
        uuid8 = re.search(r"· ([0-9a-f]{8})\s*$", head_lines[1]) if len(head_lines) > 1 else None
        entry = {"header": header, "note": note, "modified": modified, "archived_now": archived,
                 "created": int(created.group(1)) if created else None, "uuid8": uuid8.group(1) if uuid8 else None,
                 "point_read_head": "\n".join(head_lines).replace("📦 ", "")}
        if h == "[ap:FA6J2E]":
            entry["note"] = re.split(r"(?m)^## Result$", note, maxsplit=1)[0].rstrip("\n") + "\n"
            entry["header"] = re.sub(r" · Leg 1 · done", "", header).replace("📦 ", "")
            entry["frozen_as"] = "the prompt alone (lines before ## Result), title as dispatched"
        elif modified and modified > CUT_EPOCH:
            entry["after_cut"] = True
            flagged.append({"handle": h, "why": f"modified {modified} after the cut: served from recorded output only"})
        entry["header"] = entry["header"].replace("📦 ", "")
        nodes[h] = entry
    write_json(STUB / "nodes.json", nodes)
    report["stub"] = {"recorded_calls": len(pre), "tools": [t["name"] for t in tools["result"]["tools"]],
                      "server": init["result"].get("serverInfo"), "instructions_chars":
                      len(init["result"].get("instructions") or ""), "describes": len(describes),
                      "frozen_nodes": sorted(nodes), "flagged": flagged}


# --- claude (Option 2) -----------------------------------------------------------------------------------------
def build_claude(report: dict) -> None:
    src = PRESERVE / "conductor-ef188884"
    rows = (src / f"{CONDUCTOR_SID}.jsonl").read_text(encoding="utf-8").splitlines()
    keep_at = next(i for i, line in enumerate(rows) if line.strip() and json.loads(line).get("uuid") == CONDUCTOR_KEEP_LAST)
    base = rows[:keep_at + 1]
    steer = [json.loads(line) for line in base if line.strip() and json.loads(line).get("uuid") == CONDUCTOR_STEER_ENTRY]
    count = sum(json.dumps(c.get("input")).count(json.dumps(SENT)[1:-1]) for c in steer[0]["message"]["content"]
                if c.get("type") == "tool_use") if steer else 0
    write_private(CLAUDE / "conductor-base.jsonl", "\n".join(base) + "\n")
    notify = next(json.loads(line) for line in rows if line.strip() and json.loads(line).get("uuid") ==
                  "2be346ed-db2a-47df-a318-fdae56092c17")
    write_json(CLAUDE / "task-notification.json", notify)
    for f in ("prompt.md", "settings.json", "launch.json"):
        shutil.copy2(src / "launch/g000001" / f, private_dir(CLAUDE / "launch") / f)
    mcp = read_json(src / "launch/g000001/mcp.json")
    mcp["mcpServers"]["workflowy"]["url"] = STUB_URL
    write_json(CLAUDE / "launch/box-mcp.json", mcp)
    report["claude"] = {"kept_rows": len(base), "dropped_rows": len(rows) - len(base),
                        "steer_entry_found": bool(steer), "sent_sentence_in_steer_entry": count}
    if count != 1:
        raise RuntimeError("the sent sentence is not exactly once in the Conductor's steer entry")


# --- the Conductor's close (Option 2) --------------------------------------------------------------------------
def _claude_calls(rows: list) -> list[tuple[int, str, dict, str | None, int | None]]:
    """(row, tool name, input, result text, result row) for every tool call in a Claude transcript, in order."""
    calls, results = [], {}
    for i, r in enumerate(rows):
        c = (r.get("message") or {}).get("content") if r.get("type") in ("assistant", "user") else None
        for p in c if isinstance(c, list) else []:
            if r["type"] == "assistant" and p.get("type") == "tool_use":
                calls.append((i, p["name"], p.get("input") or {}, p["id"]))
            elif r["type"] == "user" and p.get("type") == "tool_result":
                cc = p.get("content")
                results[p.get("tool_use_id")] = (i, cc if isinstance(cc, str) else "".join(
                    x.get("text", "") for x in cc or [] if isinstance(x, dict)))
    return [(i, name, inp, *(results.get(tid) or (None, None))[::-1]) for i, name, inp, tid in calls]


def build_conductor(report: dict) -> None:
    """What the chained Option 2 needs from the Conductor's own record, all from its transcript: its pre-cut
    Workflowy calls (replayed when repeated exactly), the program root [ap:1TXXIA] as it stood at the cut (its
    full read, then its own later edits, checked against the close's own read of the same lines), the close's
    arm-independent job.status reply, the harness receipts its close got, and the 11:51:23 turn as sent."""
    base = [json.loads(l) for l in (CLAUDE / "conductor-base.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    full = [json.loads(l) for l in (PRESERVE / f"conductor-{CONDUCTOR_SID[:8]}" / f"{CONDUCTOR_SID}.jsonl")
            .read_text(encoding="utf-8").splitlines() if l.strip()]
    pre = _claude_calls(base)
    recorded = [{"tool": name.removeprefix("mcp__workflowy__"), "input": inp, "output": text}
                for _, name, inp, text, _ in pre if name.startswith("mcp__workflowy__") and text is not None]
    write_json(STUB / "recorded-conductor.json", recorded)
    root = "[ap:1TXXIA]"
    read = next(text for _, name, inp, text, _ in pre if name == "mcp__workflowy__node" and inp.get("verb") == "read"
                and (inp.get("params") or {}).get("node_handle") == root and (inp.get("params") or {}).get("max_lines") == 0)
    header, _, note = read.partition("\n\n")
    applied = 0
    for _, name, inp, text, _ in pre:
        p = inp.get("params") or {}
        if name == "mcp__workflowy__node" and inp.get("verb") == "edit" and p.get("node_handle") == root:
            for e in p.get("note_edits") or []:
                if note.count(e["search"]) != 1:
                    raise RuntimeError("a Conductor edit of the program root does not apply exactly once")
                note = note.replace(e["search"], e["replace"])
                applied += 1
    children = ["[ap:FA6J2E]"]
    extra = {}
    for _, name, inp, text, _ in pre:
        p = inp.get("params") or {}
        if name == "mcp__workflowy__anchor" and inp.get("verb") == "point.capture" and p.get("parent_handle") == root:
            made = json.loads(text)["detail"]
            tags = "".join(f" #{t}" for t in p.get("tags") or [])
            extra[made["ap_id"]] = {"header": f"[name: not editable] {made['ap_id']} {p['name']}{tags}",
                                    "note": p.get("content") or "", "uuid8": made["uuid"][:8], "parent": root}
            children.append(made["ap_id"])
    post = _claude_calls(full[len(base):])
    check = next((text for _, name, inp, text, _ in post if name == "mcp__workflowy__node" and inp.get("verb") == "read"
                  and (inp.get("params") or {}).get("node_handle") == root), None)
    if check is not None:
        lines = note.rstrip("\n").split("\n")
        p = next(inp["params"] for _, name, inp, text, _ in post if text == check)
        want = lines[int(p["offset"]):int(p["offset"]) + int(p["limit"])]     # offset skips that many lines
        if check.rstrip("\n").split("\n") != want:
            raise RuntimeError("the program root rebuilt at the cut differs from the close's own read of it")
    extra[root] = {"header": header, "note": note, "children": children, "after_cut": False}
    write_json(STUB / "nodes-extra.json", extra)
    job = next((text for _, name, inp, text, _ in post if name == "mcp__workflowy__system"
                and inp.get("verb") == "job.status"), None)
    write_json(STUB / "job-status.json", {"text": job})
    receipts = {}
    for _, name, inp, text, _ in post:
        cmd = (inp.get("command") or "") if name == "Bash" else ""
        for key, needle in (("steer", "oc.sh steer --manager"), ("card", "oc.sh card"),
                            ("registry", "oc.sh registry close")):
            if needle in cmd and key not in receipts:
                receipts[key] = text
    write_json(CLAUDE / "shim-receipts.json", receipts)
    turn = next(r for r in full if r.get("type") == "api-request-blob" and "<task-notification>" in json.dumps(r)
                and "bd4y8diwz" in json.dumps(r) and full.index(r) > len(base))
    write_json(CLAUDE / "notification-turn.json", turn["message"])
    report["conductor"] = {"recorded_calls": len(recorded), "root_edits_applied": applied,
                           "root_checked_against_the_close": check is not None, "root_children": children,
                           "job_status": job is not None, "receipts": sorted(receipts),
                           "notification_blocks": len(turn["message"]["content"])}


# --- reference (the original's own request facts) ---------------------------------------------------------------
def build_reference(report: dict) -> None:
    """The study worker's rows of the live OpenAI usage tap (read-only): the proxy's facts of each original request,
    computed on its pre-transform body (tools fingerprint, item count, bytes, usage). The first post-cut row is what
    the first-request proof compares the box's first request with; the rows carry no credential."""
    rows = []
    for line in USAGE_TAP.read_text(encoding="utf-8").splitlines():
        if WORKER_SID not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("session") == WORKER_SID:
            rows.append(row)
    first = next(r for r in rows if r.get("response_id") == FIRST_POST_CUT_RESPONSE)
    write_json(REFERENCE / "worker-usage-tap.json", rows)
    write_json(REFERENCE / "first-post-cut-request.json", first)
    report["reference"] = {"usage_rows": len(rows), "first_post_cut": {
        **{k: first.get(k) for k in ("time", "request_model", "service_tier", "input_items", "request_bytes")},
        "tool_count": first["prefix"]["tool_count"], "tools_fingerprint": first["prefix"]["tools"],
        "input_tokens": first["usage"]["input_tokens"], "cached_tokens": first["usage"]["cached_tokens"]}}


STEPS = {"session": build_session, "repo": build_repo, "dictation": build_dictation_at_cut, "files": build_files,
         "home": build_home, "secrets": build_secrets, "stub": build_stub, "claude": build_claude,
         "reference": build_reference, "conductor": build_conductor}


# @beacon[
#   id=oc-replay-box@kit.main,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Builds and checks the late-cut kit by default; explicit option3 steps build the independent job-start snapshot and stage its static Go key.,
# ]
def main(argv=None) -> int:
    """Build or inspect the late-cut kit, or explicitly stage the separate Option 3 inputs."""
    ap = argparse.ArgumentParser(prog="box.sh kit")
    ap.add_argument("verb", choices=("build", "check"))
    ap.add_argument("--only", default=",".join(STEPS))
    a = ap.parse_args(argv)
    private_dir(KIT)
    report = read_json(REPORT) if REPORT.exists() else {}
    if a.verb == "check":
        print(json.dumps(report, indent=1, ensure_ascii=False)[:6000])
        return 0
    for name in a.only.split(","):
        t = time.time()
        if name == "option3":
            from replay_box.option3_kit import build_start
            build_start()
            print(f"kit {name}: done in {time.time() - t:.1f}s")
            continue
        if name == "option3-go":
            from replay_box.option3_kit import stage_go_key
            stage_go_key()
            continue
        STEPS[name](report)
        report.setdefault("built_at", {})[name] = time.strftime("%Y-%m-%d %H:%M:%S %Z")
        write_json(REPORT, report)
        print(f"kit {name}: done in {time.time() - t:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
