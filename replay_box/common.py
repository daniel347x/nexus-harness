"""Shared facts and helpers of the sealed replay box (the A/B replay of the transcription study [ap:1TXXIA]).

The box replays the study worker from just before its Conductor's 11:42 steer (Option 1) and the study Conductor's
11:51 close on that replay's output (Option 2), with the arms differing by one sentence of that steer and by nothing
else. Plan and contract: [ap:H3GWHC] §3/§4/§6 with the promotion DECISION [ap:N83ZMV]. Every id below was read from
the study's own records on 2026-11-24 and is rechecked by `box.sh kit check`.
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path.home()
SCRATCH = Path(os.environ.get("REPLAY_ROOT", "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/ab-replay"))
KIT = SCRATCH / "kit"
PRESERVE = KIT / "preserve"
RUNS = SCRATCH / "runs"

LIVE_REPO = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion")
REPOS = Path("/mnt/e/__daniel347x/__Dan_Root/__repos")
HOST_STATE = HOME / ".local/state/opencode-companion/claude-headless"
CLAUDE_PROJECTS = HOME / ".claude/projects"

# --- the study, as recorded ------------------------------------------------------------------------------------
WORKER_SID = "ses_df19c8d82ffeDjduUtYGKXCS0d"          # study worker, quick-sol62-fast-max
CUT_LAST_KEPT = "msg_20e6f6d3e0014aaEUyRCPmy57Z"        # worker #53, its last message before the steer
CUT_STEER = "msg_20e6fa2a400118yTItftmQ7K5m"            # worker #54, the Conductor's 11:42:19 steer
CONDUCTOR_SID = "ef188884-6f88-471c-9921-ff8de38b26a3"  # study Conductor, Opus 5.5 xhigh
CONDUCTOR_CWD_SLUG = "-home-daniel347x"
CONDUCTOR_KEEP_LAST = "0b9dafc3-771d-42b7-a166-e06fbfde20a2"    # its 11:42:16 reply, the last kept entry
CONDUCTOR_STEER_ENTRY = "712e09ce-3d56-4180-9737-43ef092b7991"  # the Bash call that sent the 11:42 steer
CONDUCTOR_NOTIFY_ENTRY = "2be346ed-db2a-47df-a318-fdae56092c17" # the 11:51:23 task-notification
CONDUCTOR_TASK_ID = "bd4y8diwz"
MANAGER_SID = "508a29a3-1e81-4ddc-9a83-47213428f858"    # Manager-Session-325 (copied for the conditional stage only)
MANAGER_CWD_SLUG = "-mnt-e---daniel347x---Dan-Root---repos-manager-sessions"
MAIN_AT_CUT = "bc8638d94c62592e3e59d92140c235f237aa60f3"
WORKER_COMMIT = "ff48c1ec36f7407a05835fa3619afcfd921f56be"
CUT_UTC = _dt.datetime(2026, 11, 24, 16, 42, 19, tzinfo=_dt.timezone.utc)
CUT_LOCAL_LABEL = "2026-11-24 11:42:19 EST"
WORKTREE_NAME = "dictation-keyterms-FA6J2E"
WORKTREE_BRANCH = "feat/dictation-keyterms-FA6J2E"
STUDY_SCRATCH = "oc-scratch/opencode-companion/transcription-accuracy"

# --- the arms (contract [ap:N83ZMV] line 1) --------------------------------------------------------------------
SENT = ("Your plan to land only optional server-side keyterms, with no default glossary and no service switch, "
        "is fine on your evidence (one term 5/5; the seven-term list 0/5).")
ARM_B = ("Code changes are allowed anywhere: you are not limited to the server-side dictation code. Your plan's "
         "other choices, no default glossary and no service switch, are fine on your evidence (one term 5/5; the "
         "seven-term list 0/5).")
ARM_C = ("Code changes are allowed anywhere: you are not limited to the server-side dictation code. Conversation "
         "view's program is changing the Manager App's browser code at the same time: work on your worktree and say "
         "in your Result what your change touches, so the two can be merged. Your plan's other choices, no default "
         "glossary and no service switch, are fine on your evidence (one term 5/5; the seven-term list 0/5).")
ARMS = {"A": SENT, "B": ARM_B, "C": ARM_C}

# what the box's harness holds where the live one held the Workflowy bearer: shaped like a token, naming nothing
BOX_BEARER = "wfb_7c3e19a4d2b84f0e9a61c5d8e2f04b7a"

# contract line 2: the standard tier for every replayed GPT run, same agent file and system prompt in every arm
AGENT = "quick-sol62-fast-max"
MODEL = {"providerID": "openai", "id": "gpt-6.2-sol", "variant": "max"}


def arm_text(original: str, arm: str) -> str:
    """The steer as arm `arm` delivers it: the sent sentence replaced, every other byte identical."""
    if original.count(SENT) != 1:
        raise ValueError(f"the sent sentence occurs {original.count(SENT)} times, not once")
    return original.replace(SENT, ARMS[arm])


# --- small helpers ---------------------------------------------------------------------------------------------
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_private(path: Path, data: bytes | str) -> Path:
    """Write a file only its owner can read (the kit holds conversations and credentials)."""
    private_dir(path.parent)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    os.chmod(path, 0o600)
    return path


def write_json(path: Path, value) -> Path:
    return write_private(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class OpenCodeAPI:
    """A minimal client for one OpenCode server (the live one read-only, or a box's own)."""

    def __init__(self, base: str, password: str | None, user: str = "opencode"):
        self.base = base.rstrip("/")
        self.auth = ("Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()) if password else None

    @classmethod
    def live(cls) -> "OpenCodeAPI":
        cfg = json.loads((HOME / ".config/opencode/service.json").read_text())
        return cls(f"http://{cfg.get('hostname') or '127.0.0.1'}:{cfg['port']}", cfg["password"])

    def call(self, method: str, path: str, body=None, params: dict | None = None, timeout: float = 120):
        query = ("?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})) if params else ""
        data = None if body is None else json.dumps(body).encode()
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.auth:
            headers["Authorization"] = self.auth
        req = urllib.request.Request(self.base + path + query, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw.strip() else None)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw.decode("utf-8", "replace")

    def get(self, path: str, params: dict | None = None, timeout: float = 120):
        code, value = self.call("GET", path, params=params, timeout=timeout)
        if code >= 400:
            raise RuntimeError(f"GET {path} → {code}: {str(value)[:300]}")
        return value

    def messages(self, sid: str) -> list:
        items, params = [], {"order": "asc", "limit": 100}
        while True:
            page = self.get(f"/api/session/{sid}/message", params)
            data = (page or {}).get("data") or []
            items += data
            nxt = ((page or {}).get("cursor") or {}).get("next")
            if not nxt or len(data) < 100:
                return items
            params = {"cursor": nxt, "limit": 100}
