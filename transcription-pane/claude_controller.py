"""One managed native launch/binding/preflight transport. No browser input in U1.

An arm is an attended operating assertion, never atomic TUI-modal detection.
All native qualification remains false until actual gates are recorded externally.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from claude_reader import ClaudeReader, ReaderError, envelope, open_contained

PRIVATE_ROOT = Path.home() / ".local/state/opencode-companion/claude-cockpit-tests"
COMPANION = Path(__file__).resolve().parents[1]
SECONDARY = COMPANION.parent / "manager-sessions"
CLAUDE = Path.home() / ".local/bin/claude"
TOKEN_FILE = Path("/mnt/c/Users/userx/AppData/Local/workflowy-mcp/broker_token")
WORKFLOWY_URL = "http://172.18.176.1:8766/mcp"
HOOK_INPUT = 4 * 1024 * 1024
HOOK_EVENT = 32 * 1024
TELEMETRY_BYTES = 4 * 1024 * 1024
LAUNCH_METADATA_LIMIT = 128 * 1024
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
PERMISSIONS = {"default", "acceptEdits", "plan"}
ACTIVITY = {"starting", "idle-candidate", "busy", "permission", "dialog", "error", "unknown", "dead"}


class ControllerError(Exception):
    pass


def private_directory(path, *, create=False):
    path = Path(path)
    root = PRIVATE_ROOT.resolve()
    if path.is_symlink() or root not in path.resolve().parents:
        raise ControllerError("state directory must be a new granted private per-run directory")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if create:
        path.mkdir(mode=0o700, parents=False, exist_ok=False)
    st = path.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077 or not path.is_dir():
        raise ControllerError("private state owner/permissions invalid")
    return path.resolve()


def write_private(path, value):
    temp = path.with_name(path.name + "." + secrets.token_hex(8))
    raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read_private(path, limit=HOOK_EVENT):
    with open_contained(path.parent, path) as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ControllerError("private metadata exceeds bound")
    return json.loads(raw)


def process_identity(pid):
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text()
        # comm can contain spaces/parentheses. Field 22 follows the last closing ')'.
        start = raw.rsplit(")", 1)[1].split()[19]
        return (int(pid), start)
    except (OSError, ValueError, IndexError):
        return None


def fixed_run(argv, *, data=None):
    return subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, shell=False, timeout=10)


def prose_bytes(text):
    if not isinstance(text, str) or not text.strip():
        raise ControllerError("empty prose")
    if text.lstrip().startswith(("/", "!")):
        raise ControllerError("reserved native command prefix; no input")
    if any((ord(c) < 32 and c not in "\n\t") or 0x7f <= ord(c) < 0xa0 for c in text):
        raise ControllerError("terminal control character; no normalization")
    raw = text.encode("utf-8", "strict")
    if len(raw) > HOOK_INPUT:
        raise ControllerError("prose exceeds 4 MiB")
    return raw


class WriterLock:
    def __init__(self, store, session):
        lock_root = PRIVATE_ROOT / "locks"
        lock_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = hashlib.sha256((str(Path(store).resolve()) + "\0" + session).encode()).hexdigest()
        self.fd = os.open(lock_root / key, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(self.fd)
            raise ControllerError("managed writer already owns this store/UUID") from e

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


# @beacon[
#   id=opc-pane@ClaudeController,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Generation-bound single native controller: orthogonal activity/ownership, bounded hooks and one-shot guarded stdin-buffer transport; U1 browser input disabled.,
# ]
class ClaudeController:
    def __init__(self, run_dir, *, run=fixed_run, probe=None):
        self.directory = private_directory(run_dir)
        self.meta = read_private(self.directory / "launch.json", LAUNCH_METADATA_LIMIT)
        self.run = run
        self.probe = probe or self._probe
        self.lock = threading.RLock()
        self.binding = "unbound"
        self.ownership = "released"
        self.activity = "starting"
        self.arm_state = None
        self.delivery = "none"
        self.control = "none"
        self.revision = 0
        self.seq = 0
        self.telemetry_offset = 0
        self.identity = None
        self.effective = {"model": None, "effort": None}
        self.reason = "native telemetry not yet corroborated"
        journal = self.directory / "preflight-delivery.json"
        if journal.exists() and read_private(journal).get("stage") == "possible-input":
            self.delivery = "uncertain"  # process/browser restart never authorizes another paste

    def tmux(self, *args, data=None):
        return self.run(["tmux", "-S", self.meta["socket"], *args], data=data)

    def _probe(self):
        try:
            # Unique exact pane, private socket; never default server or a pane title.
            fmt = "#{pane_id}\t#{pane_pid}\t#{pane_dead}\t#{pid}\t#{pane_in_mode}\t#{alternate_on}\t#{pane_current_command}"
            line = self.tmux("display-message", "-p", "-t", self.meta["pane"], fmt).stdout.decode().strip().split("\t")
            clients = self.tmux("list-clients", "-F", "#{client_readonly}").stdout.decode().splitlines()
            return {"pane": line[0], "native": process_identity(line[1]), "dead": line[2] != "0",
                    "server": process_identity(line[3]), "writableClients": any(c != "1" for c in clients),
                    # tmux 3.4 exposes bracketed-paste application mode as pane format.
                    "bracketed": self.tmux("display-message", "-p", "-t", self.meta["pane"], "#{pane_bracketed_paste}").stdout.strip() == b"1",
                    "socket": self.meta["socket"], "generation": self.meta["generation"]}
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return None

    def _invalidate(self, reason, activity="unknown"):
        self.binding, self.activity, self.arm_state = "invalid", activity, None
        self.reason = reason
        self.revision += 1

    def observe(self, event):
        with self.lock:
            if (event.get("generation") != self.meta["generation"] or type(event.get("sequence")) is not int or
                    event["sequence"] <= self.seq):
                return False
            self.seq = event["sequence"]
            self.revision += 1
            self.arm_state = None
            if event.get("status") == "unknown":
                self._invalidate("missing/oversize/invalid native telemetry")
                return False
            if event.get("session") != self.meta["session"]:
                self._invalidate("native UUID changed")
                return False
            path = event.get("transcript")
            if not isinstance(path, str):
                self._invalidate("native transcript path absent")
                return False
            canonical = Path(path).resolve()
            root = Path(self.meta["root"]).resolve()
            if root not in canonical.parents or canonical.stem != self.meta["session"]:
                self._invalidate("native transcript outside configured root or UUID")
                return False
            # Symlink/special-file and replacement revalidation is also performed by reader on use.
            if canonical.exists():
                try:
                    with open_contained(root, Path(path)):
                        pass
                except ReaderError:
                    self._invalidate("native transcript containment")
                    return False
            if self.identity is not None and str(canonical) != self.identity:
                self._invalidate("native transcript changed")
                return False
            if event.get("kind") == "SessionEnd":
                self._invalidate("native SessionEnd", "dead")
                return False
            observed = self.probe()
            if not self._same_process(observed):
                self._invalidate("process/pane/server/start identity not corroborated", "dead")
                return False
            if self.binding == "invalid":
                # Invalidated generation is never automatically adopted from a later hook.
                return False
            if event.get("kind") in ("SessionStart", "statusLine"):
                self.identity, self.binding = str(canonical), "valid"
                self.reason = "attended qualification still required"
            self.activity = {"Stop": "idle-candidate", "UserPromptSubmit": "busy", "PreToolUse": "busy",
                             "PostToolUse": "busy", "PermissionRequest": "permission",
                             "Notification": "unknown", "StopFailure": "error"}.get(event.get("kind"), self.activity)
            for key in ("model", "effort"):
                if isinstance(event.get(key), str):
                    self.effective[key] = event[key]
            return True

    def refresh(self):
        path = self.directory / "telemetry.jsonl"
        if path.exists():
            try:
                with open_contained(self.directory, path) as f:
                    if os.fstat(f.fileno()).st_size > TELEMETRY_BYTES:
                        raise ControllerError("telemetry stream bound exceeded")
                    f.seek(self.telemetry_offset)
                    for _ in range(100):
                        raw = f.readline(HOOK_EVENT + 1)
                        if not raw:
                            break
                        if len(raw) > HOOK_EVENT or not raw.endswith(b"\n"):
                            raise ControllerError("invalid/incomplete telemetry")
                        self.observe(json.loads(raw))
                        self.telemetry_offset = f.tell()
            except (OSError, ValueError, ReaderError, ControllerError):
                self._invalidate("telemetry unavailable/invalid")
        if self.binding == "valid" and not self._same_process(self.probe()):
            self._invalidate("managed native process no longer matches", "dead")

    def _same_process(self, observed):
        return bool(observed and not observed["dead"] and
                    observed["pane"] == self.meta["pane"] and
                    tuple(observed["native"] or ()) == tuple(self.meta["native"]) and
                    tuple(observed["server"] or ()) == tuple(self.meta["server"]) and
                    observed["socket"] == self.meta["socket"] and
                    observed["generation"] == self.meta["generation"])

    def state(self):
        with self.lock:
            self.refresh()
            return envelope(binding=self.binding, bindingRef=self.meta["generation"] if self.binding == "valid" else None,
                            ownership=self.ownership, activity=self.activity,
                            arm="one-shot" if self.arm_state else "none", delivery=self.delivery, control=self.control,
                            revision=self.revision, evidenceSequence=self.seq, reason=self.reason,
                            requested={"model": self.meta["model"], "effort": self.meta["effort"]}, effective=self.effective,
                            capabilities={"nativeInput": False, "productionQualified": False})

    def own(self, *, attended):
        with self.lock:
            self.refresh()
            observed = self.probe()
            if attended is not True or self.binding != "valid" or not self._same_process(observed) or observed["writableClients"]:
                raise ControllerError("explicit attended revalidation and no writable client required")
            self.ownership, self.arm_state = "owned", None
            self.revision += 1

    def release(self):
        with self.lock:
            self.ownership, self.arm_state = "released", None
            self.revision += 1

    def _guard(self, expected, *, operation_in_hand=False):
        self.refresh()
        observed = self.probe()
        if (self.binding != "valid" or self.ownership != "owned" or self.activity != "idle-candidate" or
                (self.delivery in ("pending", "uncertain") and not operation_in_hand) or not self._same_process(observed) or
                observed["writableClients"] or not observed["bracketed"] or self.revision != expected):
            self.arm_state = None
            raise ControllerError("binding/owner/activity/revision/bracketed-paste precondition changed")

    def arm(self, text, *, attended, normal_empty_prompt):
        raw = prose_bytes(text)
        with self.lock:
            self.refresh()
            self._guard(self.revision)
            if attended is not True or normal_empty_prompt is not True:
                raise ControllerError("actual attended normal-empty-prompt assertion required")
            self.arm_state = (hashlib.sha256(raw).hexdigest(), self.revision, self.seq)
            return self.arm_state[0]

    def transport(self, text):
        """Preflight uses this same eventual U3 transport. ACK always remains pending."""
        raw = prose_bytes(text)
        with self.lock:
            armed = self.arm_state
            self.arm_state = None  # consumed even on failure
            if not armed or armed[0] != hashlib.sha256(raw).hexdigest():
                raise ControllerError("missing or edited one-shot operation")
            operation = str(uuid.uuid4())
            buffer = "claude-" + operation
            stage = "not-sent"
            self.delivery = "not-sent"
            try:
                self._guard(armed[1])
                write_private(self.directory / "preflight-delivery.json", {
                    "generation": self.meta["generation"], "operation": operation, "hash": armed[0],
                    "telemetryBoundary": armed[2], "stage": stage, "transcript": self.identity})
                self.tmux("load-buffer", "-b", buffer, "-", data=raw)
                self._guard(armed[1])
                # Persist possible-input state BEFORE invoking paste; timeout/partial failure is uncertain.
                stage = "possible-input"
                self.delivery = "pending"
                write_private(self.directory / "preflight-delivery.json", {
                    "generation": self.meta["generation"], "operation": operation, "hash": armed[0],
                    "telemetryBoundary": armed[2], "stage": stage, "transcript": self.identity})
                self.tmux("paste-buffer", "-d", "-p", "-r", "-b", buffer, "-t", self.meta["pane"])
                # Delivery already pending is the operation in hand, not permission to repeat it.
                self._guard(armed[1], operation_in_hand=True)
                self.tmux("send-keys", "-t", self.meta["pane"], "Enter")
                return envelope(operation=operation, delivery="pending", confirmed=False,
                                hash=armed[0], evidenceSequence=armed[2], generation=self.meta["generation"])
            except (OSError, subprocess.SubprocessError, ControllerError) as e:
                self.delivery = "not-sent" if stage == "not-sent" else "uncertain"
                raise ControllerError("input " + self.delivery + "; original retained; no automatic retry") from e
            finally:
                try:
                    self.tmux("delete-buffer", "-b", buffer)
                except (OSError, subprocess.SubprocessError):
                    pass  # cleanup never repeats input


def manager_prompt(agent_path, runtime_path):
    agent = Path(agent_path).read_text(encoding="utf-8")
    agent = re.sub(r"\A\s*---\r?\n.*?\r?\n---\r?\n", "", agent, count=1, flags=re.S)
    return agent + "\n" + Path(runtime_path).read_text(encoding="utf-8")


# @beacon[
#   id=opc-pane@emit_telemetry,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Native hook/statusLine helper: bounded input becomes generation/identity/sequence metadata and prompt hash only, never full prompts or credentials.,
# ]
def emit_telemetry(directory, kind, raw):
    directory = private_directory(directory)
    meta = read_private(directory / "launch.json", LAUNCH_METADATA_LIMIT)
    event = {"generation": meta["generation"], "kind": kind, "observedAt": time.time_ns()}
    try:
        if len(raw) > HOOK_INPUT:
            raise ValueError("hook input exceeds bound")
        value = json.loads(raw)
        event.update(session=value.get("session_id"), transcript=value.get("transcript_path"))
        if kind == "UserPromptSubmit":
            prompt = value.get("prompt")
            if not isinstance(prompt, str):
                raise ValueError("missing prompt provenance")
            event["promptHash"] = hashlib.sha256(prompt.encode()).hexdigest()
        model, effort = value.get("model"), value.get("effort")
        if isinstance(model, dict):
            model = model.get("id")
        if isinstance(effort, dict):
            effort = effort.get("level")
        for key, scalar in (("model", model), ("effort", effort)):
            if isinstance(scalar, str) and len(scalar) <= 256:
                event[key] = scalar
    except (ValueError, TypeError, UnicodeError):
        event["status"] = "unknown"
    fd = os.open(directory / "telemetry.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        counter = directory / "sequence.json"
        seq = read_private(counter)["sequence"] if counter.exists() else 0
        event["sequence"] = seq + 1
        data = (json.dumps(event, ensure_ascii=False) + "\n").encode()
        if len(data) > HOOK_EVENT:
            data = (json.dumps({"generation": meta["generation"], "sequence": seq + 1, "status": "unknown"}) + "\n").encode()
        write_private(counter, {"sequence": seq + 1})
        out = os.open(directory / "telemetry.jsonl", os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(out, "ab") as f:
            f.write(data)
    finally:
        os.close(fd)


def native_exec(directory):
    directory = private_directory(directory)
    meta = read_private(directory / "launch.json", LAUNCH_METADATA_LIMIT)
    os.chdir(meta["cwd"])
    environment = os.environ.copy()
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
        environment.pop(key, None)  # subscription only, never inspect/replay inherited tokens
    environment.update(MAX_MCP_OUTPUT_TOKENS="250000", MCP_TOOL_TIMEOUT="3600000",
                       MCP_TIMEOUT="60000", DISABLE_AUTO_COMPACT="1")
    os.execve(str(CLAUDE), meta["argv"], environment)


# @beacon[
#   id=opc-pane@launch_managed,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Explicit subscription-only managed WSL launch: private server, OS-held UUID writer lock, local Manager/MCP/settings and fixed execve helper; no fallback shell.,
# ]
def launch_managed(args):
    if args.attended is not True or args.allow_inference is not True:
        raise ControllerError("launch requires explicit attended/inference consent")
    if args.effort not in EFFORTS or args.permission not in PERMISSIONS or not re.fullmatch(r"claude-[a-z0-9-]{1,80}", args.model):
        raise ControllerError("invalid explicit model/effort/permission")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args.run_name):
        raise ControllerError("invalid run name")
    session = str(uuid.UUID(args.resume)) if args.resume else str(uuid.uuid4())
    auth = json.loads(fixed_run([str(CLAUDE), "auth", "status"]).stdout)
    if auth.get("loggedIn") is not True or auth.get("authMethod") not in ("oauth", "claudeai"):
        raise ControllerError("official subscription login required; no API substitute")
    help_text = fixed_run([str(CLAUDE), "--help"]).stdout.decode()
    if "--append-system-prompt " not in help_text and "--append-system-prompt <" not in help_text:
        raise ControllerError("supported native append prompt mechanism unavailable; prompt not omitted")
    directory = private_directory(args.state_dir, create=True)
    cwd = str(Path(args.cwd).resolve(strict=True))
    root = str(Path(args.root).resolve())
    writer = WriterLock(root, session)
    started = False
    try:
        prompt = manager_prompt(COMPANION / "agents/agent/manager.md", SECONDARY / "claude/claude-runtime-wsl.md")
        # Verify reachable WSL daemon before touching token contents. Token is consumed
        # only here into private transient config, never returned/logged/argv/Git.
        try:
            urllib.request.urlopen(WORKFLOWY_URL, timeout=5).close()
        except urllib.error.HTTPError as e:
            if e.code not in (400, 401, 405, 406):
                raise ControllerError("Workflowy daemon not reachable") from e
        config = {"mcpServers": {"workflowy": {"type": "http", "url": WORKFLOWY_URL,
                  "headers": {"Authorization": "Bearer " + TOKEN_FILE.read_text().strip()}}}}
        write_private(directory / "mcp.json", config)
        del config
        command = shlex.join([sys.executable, str(Path(__file__).resolve()), "telemetry", "--state-dir", str(directory)])
        hooks = {kind: [{"hooks": [{"type": "command", "command": command + " --kind " + kind}]}]
                 for kind in ("SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "StopFailure", "Notification")}
        write_private(directory / "settings.json", {"hooks": hooks, "statusLine": {"type": "command", "command": command + " --kind statusLine"}})
        argv = [str(CLAUDE), "--resume" if args.resume else "--session-id", session,
                "--name", args.run_name, "--model", args.model, "--effort", args.effort,
                "--permission-mode", args.permission, "--append-system-prompt", prompt,
                "--mcp-config", str(directory / "mcp.json"), "--strict-mcp-config", "--settings", str(directory / "settings.json")]
        meta = {"schemaVersion": 1, "generation": secrets.token_urlsafe(24), "session": session,
                "root": root, "cwd": cwd, "model": args.model, "effort": args.effort, "permission": args.permission,
                "socket": str(directory / "tmux.sock"), "argv": argv, "remoteControl": False,
                "resumePromptSnapshot": "unverified" if args.resume else "fresh-session"}
        if len(json.dumps(meta, ensure_ascii=False).encode()) > LAUNCH_METADATA_LIMIT:
            raise ControllerError("launch-local Manager prompt/metadata exceeds bounded argv mechanism; not omitted")
        write_private(directory / "launch.json", meta)
        launch = ["tmux", "-S", meta["socket"], "-f", "/dev/null", "new-session", "-d", "-s", args.run_name,
                  "-c", cwd, "-P", "-F", "#{pane_id}\t#{pane_pid}\t#{pid}",
                  sys.executable, str(Path(__file__).resolve()), "native-exec", "--state-dir", str(directory)]
        pane, pid, server = fixed_run(launch).stdout.decode().strip().split("\t")
        started = True
        meta.update(pane=pane, native=process_identity(pid), server=process_identity(server))
        if not re.fullmatch(r"%[0-9]+", pane) or not meta["native"] or not meta["server"]:
            raise ControllerError("launch process identities unavailable")
        write_private(directory / "launch.json", meta)
        fixed_run(["tmux", "-S", meta["socket"], "set-option", "-g", "remain-on-exit", "on"])
        print(json.dumps({"stateDir": str(directory), "session": session, "generation": meta["generation"],
                          "observe": ["tmux", "-S", meta["socket"], "attach-session", "-r"],
                          "status": "starting-unqualified"}), flush=True)
        # Foreground supervisor holds the writer lock for the native pane lifetime.
        while process_identity(pid) == meta["native"]:
            time.sleep(0.5)
    finally:
        if started:
            try:
                fixed_run(["tmux", "-S", str(directory / "tmux.sock"), "kill-server"])
            except (OSError, subprocess.SubprocessError):
                pass
        (directory / "mcp.json").unlink(missing_ok=True)
        writer.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    launch = sub.add_parser("launch")
    launch.add_argument("--attended", action="store_true")
    launch.add_argument("--allow-inference", action="store_true")
    for key in ("model", "effort", "cwd", "run-name", "state-dir"):
        launch.add_argument("--" + key, required=True)
    launch.add_argument("--permission", choices=sorted(PERMISSIONS), default="default")
    launch.add_argument("--root", default="/home/daniel347x/.claude/projects")
    launch.add_argument("--resume")
    for name in ("native-exec", "telemetry", "state"):
        p = sub.add_parser(name)
        p.add_argument("--state-dir", required=True)
        if name == "telemetry":
            p.add_argument("--kind", required=True)
    args = parser.parse_args(argv)
    try:
        if args.operation == "launch":
            launch_managed(args)
        elif args.operation == "native-exec":
            native_exec(args.state_dir)
        elif args.operation == "telemetry":
            emit_telemetry(args.state_dir, args.kind, sys.stdin.buffer.read(HOOK_INPUT + 1))
        else:
            print(json.dumps(ClaudeController(args.state_dir).state()))
        return 0
    except (ControllerError, ReaderError, OSError, subprocess.SubprocessError, ValueError):
        # No exception text from native stderr/config/token-bearing paths.
        print("BLOCKED: managed native operation unavailable; preserve original and inspect safe state", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
