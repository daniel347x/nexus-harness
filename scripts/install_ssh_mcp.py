#!/usr/bin/env python3
"""install_ssh_mcp.py — add the ssh-gpu1 MCP server + open permissions in opencode.json.

Dan-ruled (Sept 13 2026): "just open up the permissions" — no prompt may ever stall an
unattended worker run. Backs up first (.bak4), merges (never clobbers), prints the result.
The ssh-mcp entry mirrors the proven TypingMind blob verbatim (Windows-npx interop runs
it as a Windows process, so Windows paths for --key are correct).
"""
import json, os, shutil, sys

CFG = os.path.expanduser("~/.config/opencode/opencode.json")
BAK = CFG + ".bak4"

shutil.copy2(CFG, BAK)
with open(CFG) as f:
    cfg = json.load(f)

cfg.setdefault("mcp", {}).setdefault("servers", {})["ssh-gpu1"] = {
    "type": "local",
    # WSL-native node install (Windows-npx interop blew the ~30s MCP spawn timeout:
    # 'server unavailable key=ssh-gpu1 status=failed'). Absolute path = zero PATH dependency.
    "command": ["/home/daniel347x/.local/bin/ssh-mcp",
                "--host=198.51.100.121",
                "--port=22",
                "--user=ubuntu",
                "--key=/mnt/e/__daniel347x/__Scratch/ssh/keys/example-ssh-key/example-0000-003-id",
                "--timeout=3600000",
                "--maxChars=none"],
}

# ⚠️ DO NOT add a per-server "timeout" field: the installed v1.18.30 binary REJECTS it
# ("configuration compatibility diagnostic ... kind=invalid ... malformed") and the
# malformed server entry takes the WHOLE MCP server down (both workflowy and ssh-gpu1
# vanished from sessions). The source clone shows the field; the binary doesn't accept it
# (clone != binary, the third instance of the recorded version-skew lesson).
# Long-call strategy instead: ssh-mcp background sessions (open-session + read-session-output
# polls — each call short) for anything > ~60s; the MCP SDK callTool default cap applies.
for _srv in cfg["mcp"]["servers"].values():
    _srv.pop("timeout", None)

# Global permissions: maximum, per Dan's explicit ruling — unattended workers must never
# stall on a prompt. (bash/edit as plain allow; the pattern-rule form also exists if ever
# needed to tighten specific commands later.)
cfg["permission"] = {
    "edit": "allow",
    "bash": "allow",
    "external_directory": "allow",
    "webfetch": "allow",
    "doom_loop": "allow",
}

with open(CFG, "w") as f:
    json.dump(cfg, f, indent=2)
    f.write("\n")

# verify round-trip
with open(CFG) as f:
    check = json.load(f)
assert "ssh-gpu1" in check["mcp"]["servers"], "ssh-gpu1 missing after write"
assert check["permission"]["external_directory"] == "allow", "permission missing after write"
print("OK — backup at", BAK)
print("mcp.servers:", list(check["mcp"]["servers"].keys()))
print("permission:", check["permission"])
