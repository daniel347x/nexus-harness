"""The replay box: one run's sandbox (plan [ap:H3GWHC] §3, contract [ap:N83ZMV] line 8).

A run is a folder under oc-scratch/.../ab-replay/runs/<run>. `prepare` fills it from the kit; `launch` starts
`inside.py` under pasta (its own network namespace: outbound internet only, no host loopback, no port forwarding,
nftables rejecting private and link-local ranges and Dan's own hosts). Inside, the stub and the payload proxy run in
that namespace, and OpenCode (or the Claude CLI) runs under bubblewrap with a filesystem view in which every path the
agent knows resolves to the run's throwaway copy. Git commands on a run always go through the same bubblewrap view:
a run's worktree points at in-box paths, which outside the box would name the live repository.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from replay_box.common import (BOX_BEARER, HOME, KIT, LIVE_REPO, REPO, REPOS, RUNS, WORKTREE_BRANCH, WORKTREE_NAME,
                               private_dir, read_json, write_json, write_private)

AGENT_HOME = Path("/home/daniel347x")
WORKTREES = REPOS / "oc-worktrees"
SCRATCH_AGENT = REPOS / "oc-scratch"
QUICK_WORKER = REPOS / "quick-worker"
ORIGIN_IN_BOX = Path("/srv/git/opencode-companion.git")   # the box remote; a neutral path (push output shows it)
BROKER_TOKEN = Path("/mnt/c/Users/userx/AppData/Local/workflowy-mcp/broker_token")
GITHUB = "https://github.com/daniel347x/nexus-harness.git"
# read-only from the live home, as the original saw them. ~/.local/bin's node, npm, npx and ssh-mcp are links into the
# node install: without it they dangle, and the ssh-gpu1 MCP cannot start (its tools would be missing from every
# request). ssh-mcp reads its key only when a tool first connects; the key's folder is absent and nft rejects the host.
RO_HOME = [".opencode/bin", ".local/bin", ".local/node-v24.20.0-linux-x64", ".local/share/claude/versions",
           ".cache/ms-playwright"]
DNS = "10.255.255.254"
DENY_HOSTS = ["198.51.100.242", "192.0.2.153"]   # Dan's A100 (the ssh-gpu1 MCP) and his Gitea: his own services
NFT_RULES = f"""
table inet replaybox {{
  chain out {{
    type filter hook output priority 0; policy accept;
    oifname "lo" accept
    ip daddr {DNS} meta l4proto {{ tcp, udp }} th dport 53 accept
    ip daddr {{ {", ".join(DENY_HOSTS)} }} reject with icmpx type admin-prohibited
    ip daddr {{ 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16,
               224.0.0.0/4, 240.0.0.0/4 }} reject with icmpx type admin-prohibited
    meta nfproto ipv6 reject with icmpx type admin-prohibited
  }}
}}
"""
PASTA = ["pasta", "--config-net", "--no-map-gw", "-t", "none", "-u", "none", "-T", "none", "-U", "none", "--quiet"]


class Run:
    def __init__(self, name: str, *, option3: bool = False):
        self.name, self.dir = name, RUNS / name
        self.option3 = option3
        self.kit = KIT / "option3" if option3 else KIT
        self.home, self.repo, self.worktrees = self.dir / "home", self.dir / "repo", self.dir / "worktrees"
        self.scratch, self.origin, self.out = self.dir / "oc-scratch", self.dir / "origin.git", self.dir / "out"
        self.token = self.dir / "broker_token"

    @property
    def password(self) -> str:
        return read_json(self.home / ".config/opencode/service.json")["password"]

    def path_map(self) -> list[list[str]]:
        """Agent-visible prefix → this run's real folder (the stub's view of the same files)."""
        return [[str(LIVE_REPO), str(self.repo)], [str(WORKTREES), str(self.worktrees)],
                [str(SCRATCH_AGENT), str(self.scratch)]]


def git(*args, cwd=None) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=3600)
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:400]}")
    return r.stdout


# @beacon[
#   id=oc-replay-box@box.prepare,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Fills one private run folder from the selected cut's kit; Option 3 uses the launch snapshot and copies its Git objects without sharing them across runs.,
# ]
def prepare(name: str, *, claude: bool = False, option3: bool = False) -> Run:
    """Fill a fresh run from its kit. Option 3 uses the start snapshot, including frozen service settings."""
    run = Run(name, option3=option3)
    if run.dir.exists():
        raise SystemExit(f"run {name} already exists: {run.dir}")
    private_dir(run.dir)
    shutil.copytree(run.kit / "home", run.home, symlinks=True)
    service_env = (read_json(run.kit / "env/service-settings.json") if option3 else
                   read_json(HOME / ".config/opencode/service.json").get("env") or {})
    write_json(run.home / ".config/opencode/service.json",
               {"hostname": "127.0.0.1", "port": 4096, "password": secrets.token_urlsafe(32),
                "env": service_env})
    with open(run.home / ".gitconfig", "a", encoding="utf-8") as f:
        f.write(f'[url "{ORIGIN_IN_BOX}"]\n\tinsteadOf = {GITHUB}\n')
    shutil.copytree(run.kit / "files/dictation-state", run.home / ".local/state/opencode-companion/dictation")
    for sub in (".local/share", ".cache", ".local/state"):
        private_dir(run.home / sub)
    # the primary checkout: the mirror's refs as a non-bare repository on main, origin named as before
    git("clone", "--mirror", "-q", *(["--no-hardlinks"] if option3 else []),
        str(run.kit / "origin.git"), str(run.repo / ".git"))
    gd = ["--git-dir", str(run.repo / ".git"), "--work-tree", str(run.repo)]
    git(*gd, "config", "core.bare", "false")
    git(*gd, "config", "remote.origin.url", GITHUB)
    subprocess.run(["git", *gd, "config", "--unset-all", "remote.origin.mirror"], capture_output=True)
    git(*gd, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    git(*gd, "checkout", "-q", "-f", "main")
    # origin: GitHub as it stood at the cut (the primary's remote-tracking refs as branches)
    git("init", "-q", "--bare", str(run.origin))
    git(*gd, "push", "-q", str(run.origin), "refs/remotes/origin/*:refs/heads/*")
    private_dir(run.worktrees)
    shutil.copytree(run.kit / "files/oc-scratch", run.scratch)
    write_private(run.token, BOX_BEARER + "\n")
    private_dir(run.out)
    write_json(run.out / "prepared.json", {"run": name, "claude": claude, "main": git(*gd, "rev-parse", "HEAD").strip()})
    return run


def runtime_venv(py: str | Path | None = None) -> Path | None:
    """Real path of the chosen Python's venv directory ($REPLAY_PY, test venv, or _oc_wsl_env.sh), or None."""
    def _venv_of(exe: str | Path) -> Path | None:
        p = Path(exe).expanduser()
        if p.parent.name in ("bin", "Scripts") and (p.parent.parent / "pyvenv.cfg").is_file():
            return p.parent.parent.resolve()
        return None

    if py is not None:
        return _venv_of(py)
    if env_py := os.environ.get("REPLAY_PY"):
        if (venv := _venv_of(env_py)) is not None:
            return venv
    if (venv := _venv_of(sys.executable)) is not None:
        return venv
    if sys.prefix != sys.base_prefix:
        pref = Path(sys.prefix)
        if (pref / "pyvenv.cfg").is_file():
            return pref.resolve()
    test_venv_py = HOME / ".local/share/opencode-companion/test-venv/bin/python"
    if (venv := _venv_of(test_venv_py)) is not None:
        return venv
    wsl_env = REPO / "scripts/_oc_wsl_env.sh"
    if wsl_env.is_file():
        r = subprocess.run(
            ["bash", "-c", '_OC_KEEP_PWD=1; source "$1" >/dev/null 2>&1 && printf "%s" "$PY"', "_", str(wsl_env)],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode == 0 and r.stdout.strip():
            return _venv_of(r.stdout.strip())
    return None


def bwrap(run: Run, argv: list[str], env: dict[str, str]) -> list[str]:
    """The agent's filesystem view: every path it knows resolves into the run's copies."""
    b = ["bwrap", "--unshare-user", "--uid", "1000", "--gid", "1000", "--unshare-ipc", "--unshare-pid",
         "--unshare-uts", "--hostname", socket.gethostname(), "--die-with-parent",
         "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
         "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/sbin", "/sbin", "--ro-bind", "/etc", "/etc",
         "--ro-bind", "/sys", "/sys", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run",
         "--dir", "/run/user/1000", "--tmpfs", "/var", "--bind", str(run.origin), str(ORIGIN_IN_BOX),
         "--bind", str(run.home), str(AGENT_HOME)]
    if Path("/opt").exists():
        b += ["--ro-bind", "/opt", "/opt"]
    resolv = os.path.realpath("/etc/resolv.conf")     # WSL: a symlink to /mnt/wsl/resolv.conf
    if resolv != "/etc/resolv.conf":
        b += ["--ro-bind", resolv, resolv]
    for rel in RO_HOME:
        if (HOME / rel).exists():
            b += ["--ro-bind", str(HOME / rel), str(AGENT_HOME / rel)]
    # the quick-worker folder as of the cut when the kit holds one (Option 3's kit; the model A/B kit, whose live
    # instructions gained lines after round 1); the late-cut kit of Options 1 and 2 holds none and binds the live one
    quick = run.kit / "quick-worker" if run.option3 or (run.kit / "quick-worker").is_dir() else QUICK_WORKER
    venv = runtime_venv()
    b += ["--bind", str(run.repo), str(LIVE_REPO), "--bind", str(run.worktrees), str(WORKTREES),
          "--bind", str(run.scratch), str(SCRATCH_AGENT), "--ro-bind", str(quick), str(QUICK_WORKER),
          "--ro-bind", str(run.token), str(BROKER_TOKEN)]
    if venv is not None:
        b += ["--ro-bind", str(venv), str(venv)]
    if run.option3 and (run.dir / "harness").is_dir():
        b += ["--ro-bind", str(run.dir / "harness"), "/var/lib/opencode-companion/harness"]
    b += ["--clearenv"]
    for k, v in env.items():
        b += ["--setenv", k, v]
    return b + ["--chdir", str(AGENT_HOME), "--"] + argv


def agent_env(kit: Path = KIT) -> dict[str, str]:
    """The selected cut's service environment, with a private Workflowy bearer and no Windows interop."""
    env = dict(read_json(kit / "env/service-env.json"))
    env.update(HOME=str(AGENT_HOME), USER="daniel347x", LOGNAME="daniel347x", XDG_RUNTIME_DIR="/run/user/1000",
               SHELL="/bin/bash", WORKFLOWY_MCP_BEARER=BOX_BEARER)
    return env


def launch(run: Run, mode: str, extra: list[str]) -> int:
    """Run inside.py under pasta: the run's own network namespace. Returns its exit code."""
    py = sys.executable
    cmd = PASTA + ["--", py, "-m", "replay_box.inside", "--run", run.name, "--mode", mode, *extra]
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(HOME),
           "PYTHONPATH": f"{REPO}:{REPO / 'scripts'}", "LANG": "C.UTF-8", "REPLAY_ROOT": str(RUNS.parent)}
    if replay_py := os.environ.get("REPLAY_PY"):
        env["REPLAY_PY"] = replay_py
    if mode in ("capture", "capture3") and (tz := os.environ.get("REPLAY_CAPTURE_TZ")):
        env["REPLAY_CAPTURE_TZ"] = tz
    with open(run.out / f"{mode}-supervisor.log", "a", encoding="utf-8") as log:
        return subprocess.call(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
