"""One managed native launch/binding/attended qualification and input authority.

An arm is an attended operating assertion, never atomic TUI-modal detection.
Unobserved native gates never confer input capability.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

import cockpit_terminal as terminal  # screen display and human key relay; outside the build receipt
from claude_reader import ClaudeReader, ReaderError, envelope, open_contained, unwrap_paste

PRIVATE_ROOT = Path.home() / ".local/state/opencode-companion/claude-cockpit-tests"
COMPANION = Path(__file__).resolve().parents[1]
SECONDARY = COMPANION.parent / "manager-sessions"
if COMPANION.parent.name == "worktrees" and COMPANION.parent.parent.name == ".codenomad":
    SECONDARY = COMPANION.parents[2].parent / "manager-sessions"
CLAUDE = Path.home() / ".local/bin/claude"
TOKEN_FILE = Path("/mnt/c/Users/userx/AppData/Local/workflowy-mcp/broker_token")
WORKFLOWY_URL = "http://172.18.176.1:8766/mcp"
HOOK_INPUT = 4 * 1024 * 1024
HOOK_EVENT = 32 * 1024
TELEMETRY_BYTES = 4 * 1024 * 1024
LAUNCH_METADATA_LIMIT = 128 * 1024
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
# Claude Code's own /effort text (2.x): "'max' is session-only and is not written"; its
# --effort flag sets "Effort level for the current session". Nothing to prove per build.
MAX_SESSION_ONLY = "max is session-only: Claude Code never writes it as a default"
MODEL_IDS = {"claude-opus-5-5", "claude-sonnet-5", "claude-haiku-4-5"}  # candidate allowlist, NOT account/build qualification
PERMISSIONS = {"default", "acceptEdits", "plan"}
ACTIVITY = {"starting", "idle-candidate", "busy", "permission", "dialog", "error", "unknown", "dead"}
HOOK_KINDS = {"SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostModelSwitch",
              "PermissionRequest", "Stop", "StopFailure", "Notification", "statusLine"}
AUTHORITY_FIELDS = ("binding", "ownership", "activity", "arm_state", "delivery", "control", "revision", "seq",
                    "telemetry_offset", "telemetry_signature", "identity", "effective", "reason", "turn", "pending_stop", "blocked_position", "entry_at",
                     "control_revision", "control_evidence", "browser_arm_owner", "control_receipt")
AUTHORITY_FIELDS += ("session", "conversation_revision", "session_start", "status_line", "transition", "managed_boundary",
                     "settled_position")
OPERATION_LIMIT = 32 * 1024 * 1024
CONFIRMATION_SECONDS = 120
# The build receipt covers only the code that touches native Claude Code: tmux
# input, prompt/modal detection, transcript and telemetry reading, launch
# arguments and hooks. That is what the attended N1-N3 run proves against the
# native build. The pane UI, the pane server, the preflight harness, the CodeNomad
# extension and the Manager prompt never touch the native process, are covered
# by offline tests, and must not force a paid attended re-qualification
# (Dan's ruling, Manager-Session-178).
QUALIFICATION_FILES = ("transcription-pane/claude_controller.py", "transcription-pane/claude_reader.py")
QUALIFICATION_SECONDARY = ()


class ControllerError(Exception):
    pass


class QualificationMismatch(ControllerError):
    """Safe, deliberately authored diagnostic; never reflects native stderr/token data."""
    pass


class OperationError(ControllerError):
    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


def control_operation_hash(kind, value, persistence_consent):
    raw = json.dumps({"kind": kind, "value": value, "persistenceConsent": persistence_consent},
                     ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# @beacon[
#   id=opc-pane@validate_browser_request,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Closed native operation envelopes and exact hashes: top-level Arm consent/value per Z2URYU, literal prose and allowlisted controls; validation never authorizes input.,
# ]
def validate_browser_request(action, data):
    common = {"schemaVersion", "bindingRef", "targetRef", "targetRevision", "activityRevision", "controlRevision"}
    if type(data) is not dict:
        raise OperationError(400, "schema", "native operation body must be an object")
    schemas = {
        "arm": common | {"operation", "attendedEmptyPrompt"},
        "send": common | {"deliveryId", "armId", "operationHash", "text"},
        "control": common | {"requestId", "armId", "operationHash", "kind", "value", "persistenceConsent"},
        "release": {"schemaVersion", "bindingRef", "activityRevision", "controlRevision", "operationHash"},
        "delivery": {"deliveryId"},
    }
    if action not in schemas:
        raise OperationError(404, "missing", "unknown native operation")
    required = schemas[action]
    kind, operation = None, None
    if action == "arm":
        operation = data.get("operation")
        if type(operation) is not dict or set(operation) != {"kind", "operationId", "operationHash"}:
            raise OperationError(400, "schema", "Arm operation must have exactly kind/operationId/operationHash")
        kind = operation.get("kind")
        if kind not in ("send", "model", "effort"):
            raise OperationError(400, "schema", "unsupported Arm kind")
        if kind != "send":
            required = required | {"value", "persistenceConsent"}
        if data.get("attendedEmptyPrompt") is not True:
            raise OperationError(400, "schema", "one-operation attended empty prompt assertion must be true")
    elif action == "control":
        kind = data.get("kind")
        if kind not in ("model", "effort"):
            raise OperationError(400, "schema", "unsupported native control kind")
    if set(data) != required:
        raise OperationError(400, "schema", "native operation has missing/unknown fields")
    if action != "delivery" and (type(data["schemaVersion"]) is not int or data["schemaVersion"] != 1):
        raise OperationError(400, "schema", "native schemaVersion must be 1")
    for key in ("bindingRef", "targetRef", "deliveryId", "requestId", "armId"):
        if key in data and (not isinstance(data[key], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", data[key])):
            raise OperationError(400, "schema", "invalid native opaque identity")
    for key in ("targetRevision", "activityRevision", "controlRevision"):
        if key in data and (type(data[key]) is not int or not 0 <= data[key] <= 2**53 - 1):
            raise OperationError(400, "schema", "invalid native expected revision")
    operation_hash = operation["operationHash"] if operation is not None else data.get("operationHash")
    if action != "delivery" and not (action == "release" and operation_hash is None):
        if not isinstance(operation_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", operation_hash):
            raise OperationError(400, "schema", "invalid exact native operation hash")
    if operation is not None and (not isinstance(operation["operationId"], str) or
                                 not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", operation["operationId"])):
        raise OperationError(400, "schema", "invalid native operationId")
    if kind in ("model", "effort"):
        value, consent = data["value"], data["persistenceConsent"]
        if type(value) is not str or value not in (MODEL_IDS if kind == "model" else EFFORTS) or type(consent) is not bool:
            raise OperationError(400, "schema", "native control requires an allowlisted value and boolean consent")
        if control_operation_hash(kind, value, consent) != operation_hash:
            raise OperationError(409, "payload-mismatch", "control hash differs from exact value/consent")
    if action == "send":
        try:
            raw = prose_bytes(data["text"])
        except (ControllerError, UnicodeError) as e:
            raise OperationError(400, "schema", "invalid native prose; controls/encoding/bounds refused") from e
        if hashlib.sha256(raw).hexdigest() != operation_hash:
            raise OperationError(409, "payload-mismatch", "Send hash differs from exact intended text")
    return data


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


def claude_trusts(cwd):
    """Whether Claude Code has recorded folder trust for cwd or a parent (~/.claude.json).
    An untrusted folder stops native startup at its trust dialog, before any hook fires."""
    try:
        projects = json.loads((Path.home() / ".claude.json").read_text()).get("projects", {})
    except (OSError, ValueError, AttributeError):
        return True  # unreadable: let Claude Code decide rather than refuse on a guess
    path = Path(cwd).resolve()
    return any(type(projects.get(str(d))) is dict and projects[str(d)].get("hasTrustDialogAccepted") is True
               for d in (path, *path.parents))


def socket_path(directory):
    """The run's private tmux socket. Kept short and outside the run directory: a Unix
    socket path may not exceed 107 bytes, and a per-run state path plus `tmux.sock`
    does (the default run name with `-exit` reaches 115)."""
    sockets = PRIVATE_ROOT.resolve() / "sk"
    sockets.mkdir(mode=0o700, exist_ok=True)
    st = sockets.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077 or sockets.is_symlink():
        raise ControllerError("private socket directory owner/permissions invalid")
    path = sockets / (hashlib.sha256(str(Path(directory).resolve()).encode()).hexdigest()[:16] + ".sock")
    if len(os.fsencode(str(path))) > 107:
        raise ControllerError("tmux socket path exceeds the Unix socket limit")
    return str(path)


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
        st = os.fstat(f.fileno())
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ControllerError("private metadata owner/permissions invalid")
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


def process_details(pid):
    try:
        identity = process_identity(pid)
        cwd = str(Path(f"/proc/{int(pid)}/cwd").resolve(strict=True))
        # readlink, not resolve: a background auto-update may remove the running
        # version file, which the kernel then reports with a " (deleted)" suffix.
        executable = os.readlink(f"/proc/{int(pid)}/exe").removesuffix(" (deleted)")
        if identity != process_identity(pid):
            return None
        return {"identity": identity, "cwd": cwd, "executable": executable}
    except (OSError, ValueError):
        return None


def running_binary(native):
    """The file the native process actually executes: its path and [dev, ino, size,
    mtime_ns]. Checked instead of the `claude` link, which Claude Code's background
    auto-updater repoints at a new version while the running process keeps the old
    one. ctime is left out because removing the old version file changes it."""
    try:
        pid = int(native[0])
        link = f"/proc/{pid}/exe"
        path = os.readlink(link).removesuffix(" (deleted)")
        st = os.stat(link)
        if process_identity(pid) != tuple(native):
            return None
        return {"path": path, "file": [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]}
    except (OSError, TypeError, ValueError, IndexError):
        return None


def runs_build(native, build):
    running = running_binary(native)
    return bool(running and running["path"] == build["path"] and running["file"] == list(build["file"][:4]))


def fixed_run(argv, *, data=None):
    return subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, shell=False, timeout=10)


def qualification_source(expected=None):
    """Exact committed source, not HEAD alone or a configuration enable flag."""
    result = {}
    for label, root, paths in (("companion", COMPANION, QUALIFICATION_FILES),
                               ("secondary", SECONDARY, QUALIFICATION_SECONDARY)):
        if not paths:
            continue
        def git(*args):
            return fixed_run(["git", "-C", str(root), *args]).stdout
        commit = git("rev-parse", "HEAD").decode().strip()
        tree = git("rev-parse", "HEAD^{tree}").decode().strip()
        blobs = {}
        for path in paths:
            raw = (root / path).read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if (digest != expected[label]["blobs"][path] if expected else raw != git("show", "HEAD:" + path)):
                raise ControllerError("qualification requires committed source bytes; no dirty-source proof")
            blobs[path] = digest
        # Commit/tree cannot change during collection. Unrelated dirty work is not
        # silently adopted or included; every consequential source blob is checked.
        if commit != git("rev-parse", "HEAD").decode().strip():
            raise ControllerError("qualification source pin changed")
        result[label] = {"commit": commit, "tree": tree, "blobs": blobs}
    return result


def qualification_build():
    path = CLAUDE.resolve(strict=True)
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    version = fixed_run([str(CLAUDE), "--version"]).stdout.decode().strip()
    after = path.stat()
    identity = lambda st: [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
    if identity(before) != identity(after):
        raise ControllerError("native build changed during qualification")
    return {"path": str(path), "file": identity(after), "sha256": digest.hexdigest(), "version": version}


def source_tree(source):
    # A content-addressed tree of consequential controller/cockpit/runtime sources.
    # Unrelated commits and documentation edits do not demand another paid proof.
    return hashlib.sha256(json.dumps({k: v["blobs"] for k, v in source.items()},
                                    sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def version_major(version):
    match = re.match(r"([0-9]+)\.[0-9]+\.[0-9]+\b", version)
    if not match:
        raise QualificationMismatch("Claude Code version is not a supported semantic version")
    return int(match[1])


def build_version_matches(version, expected):
    return isinstance(version, str) and version.split(" ", 1)[0] == expected


def launch_settings(directory):
    command = shlex.join([sys.executable, str(Path(__file__).resolve()), "telemetry", "--state-dir", str(directory)])
    hooks = {kind: [{"hooks": [{"type": "command", "command": command + " --kind " + kind}]}]
             for kind in sorted(HOOK_KINDS - {"statusLine"})}
    return {"hooks": hooks, "statusLine": {"type": "command", "command": command + " --kind statusLine"}}


def launch_configuration(meta):
    family = re.match(r"claude-(opus|sonnet|haiku)(?:-|$)", meta["model"])
    if not family or meta.get("permission", "default") not in PERMISSIONS:
        raise QualificationMismatch("launch model family or permission mode is unsupported")
    return {"modelFamily": family[1], "permission": meta.get("permission", "default"),
            "hooks": sorted(HOOK_KINDS - {"statusLine"}), "statusLine": "command; generation-tagged helper-v1"}


def build_key(source, build, configuration):
    return {"sourceTree": source_tree(source), "claudeMajor": version_major(build["version"]),
            "configuration": configuration}


def qualification_command(meta):
    return shlex.join([sys.executable, str(COMPANION / "transcription-pane/tools/claude-preflight.py"),
                      "--qualify-build", "--attended", "--allow-inference", "--model", meta["model"],
                      "--effort", "xhigh", "--permission", meta.get("permission", "default"),
                      "--control-model", meta["model"], "--control-effort", "high", "--persistence-consent",
                      "--cwd", meta["cwd"], "--root", meta["root"]])


def matching_build_receipt(source, build, meta):
    key = build_key(source, build, launch_configuration(meta))
    directory = PRIVATE_ROOT / "qualifications"
    if directory.exists():
        private_directory(directory)
        paths = list(directory.glob("*.json"))
        if len(paths) > 128:
            raise QualificationMismatch("build receipt inventory exceeds its private bound")
        changed = set()
        for path in sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True):
            receipt = read_private(path, LAUNCH_METADATA_LIMIT)
            if receipt.get("key") == key:
                return path
            for field, label in (("sourceTree", "cockpit source tree"), ("claudeMajor", "Claude Code major version"),
                                 ("configuration", "launch model family / permission / hooks-statusLine layout")):
                if receipt.get("key", {}).get(field) != key[field]:
                    changed.add(label)
        reason = ", ".join(sorted(changed)) or "no completed N3 build receipt"
    else:
        reason = "no completed N3 build receipt"
    raise QualificationMismatch("Production refused: " + reason + ". Re-qualify once with:\n" + qualification_command(meta))


def writer_lock_path(root, session):
    key = hashlib.sha256((str(Path(root).resolve()) + "\0" + session).encode()).hexdigest()
    return PRIVATE_ROOT / "locks" / key


def writer_lock_owned(directory, meta, session):
    """Corroborate the foreground supervisor and its kernel-owned flock, not a flag."""
    try:
        witness = read_private(directory / "writer.json")
        supervisor = meta["supervisor"]
        if (witness.get("supervisor") != supervisor or witness.get("generation") != meta["generation"] or
                session not in witness.get("sessions", []) or process_identity(supervisor[0]) != tuple(supervisor)):
            return False
        st = writer_lock_path(meta["root"], session).stat()
        lock_id = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
        return any(len(fields := line.split()) >= 6 and fields[1:4] == ["FLOCK", "ADVISORY", "WRITE"] and
                   fields[4] == str(supervisor[0]) and fields[5] == lock_id
                   for line in Path("/proc/locks").read_text().splitlines())
    except (OSError, ControllerError, ReaderError, KeyError, ValueError, TypeError):
        return False


def published_production_run():
    pointer = PRIVATE_ROOT / "current-production.json"
    if not pointer.exists():
        return None
    value = read_private(pointer)
    if (type(value) is not dict or set(value) != {"directory", "generation"} or
            not isinstance(value["generation"], str) or not value["generation"]):
        raise ControllerError("private production pointer invalid")
    value["directory"] = str(private_directory(value["directory"]))
    return value


def publish_production_run(controller):
    if not controller._browser_qualified():
        raise ControllerError("production run self-check not complete")
    write_private(PRIVATE_ROOT / "current-production.json", {"directory": str(controller.directory),
                                                           "generation": controller.meta["generation"]})


def qualification_telemetry(controller, prompt_sequence, modal_after, modal_before):
    with open_contained(controller.directory, controller.directory / "telemetry.jsonl") as stream:
        raw = stream.read(TELEMETRY_BYTES + 1)
    if len(raw) > TELEMETRY_BYTES or not raw.endswith(b"\n"):
        raise ControllerError("complete bounded qualification telemetry required")
    events = [telemetry_json(line) for line in raw.splitlines()]
    current = [e for e in events if type(e) is dict and e.get("generation") == controller.meta["generation"] and
               e.get("session") == controller.meta["session"] and e.get("transcript") == controller.identity]
    prompts = [e for e in current if e.get("kind") == "UserPromptSubmit" and e.get("sequence") == prompt_sequence]
    modals = [e for e in current if e.get("kind") in ("PermissionRequest", "Notification") and
              modal_before < e.get("sequence", 0) <= modal_after]
    if len(prompts) != 1 or not modals:
        raise ControllerError("actual post-arm native modal and prompt metadata absent")
    return {"offset": len(raw), "prefixHash": hashlib.sha256(raw).hexdigest(),
            "prompt": prompts[0], "modal": modals[-1]}


def same_source(a, b):
    """Same covered source bytes. Commit and tree ids are recorded but never compared:
    an unrelated companion commit between stages must not fail a qualification."""
    try:
        return source_tree(a) == source_tree(b)
    except (AttributeError, KeyError, TypeError):
        return False


def qualification_exit(directory, source, build, *, historical=False):
    """Prior OWNED no-shell exit on the exact same committed source/native build.

    N3 input cannot qualify its own future exit while the process is still alive.
    A prior bounded checkpoint provides that evidence, never a launch boolean.
    Historical build evidence rechecks the sealed exit receipt, not a PID in a
    different boot; PID/start-number reuse must not force a new attended proof.
    """
    directory = private_directory(directory)
    evidence = read_private(directory / "preflight-evidence.json", LAUNCH_METADATA_LIMIT)
    if (type(evidence) is not dict or not same_source(evidence.get("source"), source) or evidence.get("build") != build or
            not str(evidence.get("N1", "")).startswith("PASS;") or
            evidence.get("noShellExit") != "PASS; owned pane dead" or
            type(evidence.get("exitBinding")) is not dict or
            evidence["exitBinding"].get("generation") != evidence.get("generation") or
            evidence["exitBinding"].get("session") != evidence.get("session") or
            type(evidence["exitBinding"].get("native")) is not list or len(evidence["exitBinding"]["native"]) != 2 or
            (not historical and process_identity(evidence["exitBinding"]["native"][0]) == tuple(evidence["exitBinding"]["native"]))):
        raise ControllerError("prior exact-build owned no-shell exit evidence unavailable")
    return {"directory": str(directory), "hash": hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest(),
            "binding": evidence["exitBinding"]}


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
        self.fd = os.open(writer_lock_path(store, session), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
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
#   comment=Single native authority: attended source-tree/Claude-major/configuration proof plus a per-launch/conversation self-check; OS-serialized durable operations preserve consent, one-shot transport and NEW acceptance, never configuration unlocks.,
# ]
class ClaudeController:
    def __init__(self, run_dir, *, run=fixed_run, probe=None, reader=None, journal_root=None):
        self.directory = private_directory(run_dir)
        self.meta = read_private(self.directory / "launch.json", LAUNCH_METADATA_LIMIT)
        self.run = run
        self.probe = probe or self._probe
        self.lock = threading.RLock()
        self.authority_depth = 0
        self.authority_hash = None
        self.reader = reader or ClaudeReader([{"id": "native", "root": self.meta["root"], "native": True}],
                                             probe_version=self.meta.get("cliVersion"))
        self.binding = "unbound"
        self.ownership = "released"
        self.activity = "starting"
        self.arm_state = None
        self.delivery = "none"
        self.control = "none"
        self.control_revision = 0
        self.control_evidence = None
        self.control_receipt = None
        # ONE cockpit-wide journal namespace, never a per-target/generation namespace.
        self.journal_root = Path(journal_root) if journal_root else PRIVATE_ROOT / "operations"
        self.browser_arm = None  # never serialized; a restart cannot inherit an arm
        self.browser_arm_owner = None
        self.operations_depth = 0
        self.execution_id = secrets.token_urlsafe(24)
        self.qualification_attempt = None  # coordinator-only, never restored by HTTP/config/restart
        self.qualification_budget = {"send": 0, "model": 0, "effort": 0}
        self.revision = 0
        self.seq = 0
        self.telemetry_offset = 0
        self.telemetry_signature = None
        self.turn = None
        self.pending_stop = None
        self.blocked_position = None
        # Transcript position just past the last natively proven turn end (or the empty
        # startup). A prompt typed in the terminal has no Send boundary; this is its floor.
        self.settled_position = None
        self.entry_at = 0
        self.identity = None
        self.session = self.meta["session"]
        self.conversation_revision = 0
        self.session_start = None
        self.status_line = None
        self.transition = False
        self.managed_boundary = None
        self.effective = {"model": None, "effort": None}
        self.reason = "native telemetry not yet corroborated"
        journal = self.directory / "preflight-delivery.json"
        if journal.exists() and read_private(journal).get("stage") == "possible-input":
            self.delivery = "uncertain"  # process/browser restart never authorizes another paste

    @contextmanager
    def _authority(self):
        """One OS operation authority across HTTP, CLI and preflight instances.

        Nested calls in one thread reuse the held lock; another process cannot
        repaste or overwrite an ownership transition with its cached state.
        """
        with self.lock:
            if self.authority_depth:
                self.authority_depth += 1
                try:
                    yield
                finally:
                    self.authority_depth -= 1
                return
            fd = os.open(self.directory / "operation.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as e:
                    raise ControllerError("another managed operation owns input authority") from e
                current = read_private(self.directory / "launch.json", LAUNCH_METADATA_LIMIT)
                if current != self.meta:
                    self._invalidate("launch metadata changed; generation cannot be adopted")
                    raise ControllerError(self.reason)
                path = self.directory / "authority.json"
                if path.exists():
                    value = read_private(path, OPERATION_LIMIT)
                    fingerprint = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
                    if fingerprint != self.authority_hash:
                        if value.get("generation") != self.meta["generation"] or set(value) != {"generation", *AUTHORITY_FIELDS}:
                            raise ControllerError("invalid shared authority generation/schema")
                        for key in AUTHORITY_FIELDS:
                            setattr(self, key, value[key])
                        if self.browser_arm_owner and self.browser_arm_owner != self.execution_id:
                            self.arm_state, self.browser_arm = None, None
                            self.browser_arm_owner = None
                        self.authority_hash = fingerprint
                self.authority_depth = 1
                try:
                    yield
                finally:
                    value = {"generation": self.meta["generation"], **{k: getattr(self, k) for k in AUTHORITY_FIELDS}}
                    if len(json.dumps(value, ensure_ascii=False).encode()) > OPERATION_LIMIT:
                        raise ControllerError("shared authority witness exceeds private bound; input held")
                    write_private(path, value)
                    self.authority_hash = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
                    self.authority_depth = 0
            finally:
                self.authority_depth = 0
                os.close(fd)

    def checkpoint(self, previous=None):
        if not self.identity:
            raise ControllerError("actual native transcript not corroborated")
        checkpoint = self.reader.native_checkpoint(self.identity, self.session, previous)
        if (checkpoint["prose"] or checkpoint["calls"]) and checkpoint.get("cwd") != self.meta["cwd"]:
            raise ControllerError("recorded native workspace does not corroborate launch cwd")
        return checkpoint

    @staticmethod
    def boundary(checkpoint):
        return {k: checkpoint[k] for k in ("session", "transcript", "fileEpoch", "count", "chainHash")}

    def tmux(self, *args, data=None):
        return self.run(["tmux", "-S", self.meta["socket"], *args], data=data)

    def _probe(self):
        try:
            # Unique exact pane, private socket; never default server or a pane title.
            fmt = "#{pane_id}\t#{pane_pid}\t#{pane_dead}\t#{pid}\t#{pane_in_mode}\t#{socket_path}"
            line = self.tmux("display-message", "-p", "-t", self.meta["pane"], fmt).stdout.decode().strip().split("\t")
            clients = self.tmux("list-clients", "-F", "#{client_readonly}").stdout.decode().splitlines()
            native = process_details(line[1])
            evidence = read_private(self.directory / "exec.json")
            return {"pane": line[0], "native": native["identity"] if native else None, "dead": line[2] != "0",
                    "server": process_identity(line[3]), "writableClients": any(c != "1" for c in clients),
                    # tmux 3.4 has no format for bracketed paste; the pipe-pane monitor records it.
                    "bracketed": bracketed_paste_on(self.directory),
                    "socket": line[5], "generation": evidence.get("generation"), "paneMode": line[4] != "0",
                    "cwd": native["cwd"] if native else None, "executable": native["executable"] if native else None,
                    "execNative": evidence.get("native"), "execExecutable": evidence.get("executable")}
        except (OSError, subprocess.SubprocessError, ValueError, IndexError, ReaderError, ControllerError):
            return None

    def _invalidate(self, reason, activity="unknown"):
        self.binding, self.activity, self.arm_state = "invalid", activity, None
        self.browser_arm, self.browser_arm_owner = None, None
        self.pending_stop = None
        self.reason = reason
        self.revision += 1

    def observe(self, event):
        with self._authority():
            if not isinstance(event, dict):
                self._invalidate("invalid native telemetry envelope")
                return False
            if (event.get("generation") != self.meta["generation"] or type(event.get("sequence")) is not int or
                    event["sequence"] <= self.seq):
                return False
            if event["sequence"] != self.seq + 1:
                self._invalidate("missing/out-of-order telemetry sequence")
                return False
            self.seq = event["sequence"]
            self.revision += 1
            self.arm_state = None
            self.browser_arm, self.browser_arm_owner = None, None
            if event.get("status") == "unknown":
                self._invalidate("missing/oversize/invalid native telemetry")
                return False
            entry = event.get("entryAt")
            if type(entry) is not int or entry <= self.entry_at or event.get("kind") not in HOOK_KINDS:
                self._invalidate("late/unordered native hook invocation or unsupported event")
                return False
            self.entry_at = entry
            kind = event.get("kind")
            session = event.get("session")
            try:
                if str(uuid.UUID(session)) != session:
                    raise ValueError("noncanonical native UUID")
            except (ValueError, TypeError, AttributeError):
                self._invalidate("native UUID invalid")
                return False
            if event.get("cwd") != self.meta["cwd"]:
                self._invalidate("native cwd not corroborated")
                return False
            path = event.get("transcript")
            if not isinstance(path, str):
                self._invalidate("native transcript path absent")
                return False
            canonical = Path(path).resolve()
            root = Path(self.meta["root"]).resolve()
            if root not in canonical.parents or canonical.stem != session or "subagents" in canonical.parts:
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
            observed = self.probe()
            if not self._same_process(observed):
                self._invalidate("process/pane/server/start identity not corroborated", "dead")
                return False
            if self.binding == "invalid":
                # Invalidated generation is never automatically adopted from a later hook.
                return False
            changed = session != self.session or (self.identity is not None and str(canonical) != self.identity)
            if changed and kind != "SessionStart":
                self._invalidate("native conversation changed without SessionStart")
                return False
            if changed and not (self.directory / "build-receipt.json").exists():
                self._invalidate("native UUID/transcript changed without build qualification")
                return False
            if kind == "SessionEnd":
                # /clear and /resume end a conversation, not necessarily the native
                # process. The process identity still wins; no capability until a
                # fresh correlated SessionStart/statusLine and writer self-check.
                self._reset_conversation()
                self.transition = True
                self.reason = "conversation ended; waiting for zero-inference SessionStart self-check"
                return True
            if changed or self.transition:
                if kind != "SessionStart":
                    return False
                self._reset_conversation()
                self.session = session
                self.identity = str(canonical)
                self.transition = False
            if event.get("kind") in ("SessionStart", "statusLine"):
                self.identity, self.binding = str(canonical), "valid"
                self.reason = "attended qualification still required"
            if kind == "SessionStart":
                self.session_start = dict(event)
                self.status_line = None
            elif kind == "statusLine":
                if self.status_line is None:
                    self.status_line = dict(event)  # first launch/conversation observation, not a later control timer
            for key in ("model", "effort"):
                value = event.get(key)
                if value is not None and (not isinstance(value, str) or not value or len(value) > 256 or
                                          (key == "effort" and value not in EFFORTS)):
                    self._invalidate("invalid observed effective settings")
                    return False
            if kind == "Notification" and event.get("notificationType") == "idle_prompt":
                # Claude Code's "waiting for your input" reminder after a minute at its prompt. It is
                # no dialog and no turn: activity, the Stop witness and the dialog floor stay as they were.
                return True
            if kind in ("PermissionRequest", "Notification", "StopFailure"):
                try:
                    self.blocked_position = self.checkpoint()["count"]
                except (ReaderError, ControllerError):
                    self.blocked_position = 1001  # no bounded fresh-run record can clear missing evidence
            if kind not in ("Stop", "statusLine"):
                self.pending_stop = None
            if kind == "UserPromptSubmit":
                previous_turn = self.turn
                prompt_hash = event.get("promptHash")
                if not isinstance(prompt_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", prompt_hash):
                    self._invalidate("missing prompt submission provenance")
                    return False
                minimum = None
                journal_path = self.directory / "preflight-delivery.json"
                if journal_path.exists():
                    journal = read_private(journal_path)
                    if (journal.get("stage") == "possible-input" and journal.get("hash") == prompt_hash and
                            journal.get("generation") == self.meta["generation"] and self.seq > journal["telemetryBoundary"]):
                        minimum = journal["boundary"]["count"]
                if minimum is None:
                    minimum = self.settled_position  # typed in the terminal: newer than the last proven turn end
                self.turn = {"hash": prompt_hash, "sequence": self.seq, "entryAt": entry, "minimumPosition": minimum}
                if self.journal_root.exists():
                    active = self._active_operation()
                    # Only an invocation that genuinely began after this Send's durable
                    # operation start is this operation's provenance. A late hook from
                    # the same prose typed in the released terminal (its helper ran
                    # before this Send) is observed, never bound to it.
                    if (active and active["kind"] == "send" and active["stage"] in ("possible-input", "entered") and
                            active["generation"] == self.meta["generation"] and active["hash"] == prompt_hash and
                            self.seq > active["telemetryBoundary"] and
                            type(active["entryBoundary"]) is int and active["entryBoundary"] > 0 and
                            entry > active["entryBoundary"]):
                        self.turn.update(minimumPosition=active["boundary"]["count"],
                                         browserTarget=active["identity"]["targetRef"], browserBoundary={
                                             k:v for k,v in active["boundary"].items() if k not in ("eligible", "assistants", "chain", "lastActivityPosition")},
                                         browserOperation=active["operationId"], browserSubmissions=(
                                             previous_turn.get("browserSubmissions", 0) + 1 if previous_turn and
                                             previous_turn.get("browserOperation") == active["operationId"] else 1))
            if kind == "Stop":
                # Helper arrival sequence is NOT the native turn identity. A late
                # old Stop may get a new sequence; only unique full stored native
                # assistant/end-turn + current human hash can make a candidate.
                self.pending_stop = {"hash": event.get("lastAssistantHash"),
                                     "turnSequence": self.turn["sequence"] if self.turn else None}
                valid = self._correlate_stop()
                if not valid:
                    self.reason = "Stop not correlated to unique current native turn; input remains blocked"
                    if self.activity == "idle-candidate":
                        self.activity = "unknown"
                    return False
                self.activity = "idle-candidate"
            else:
                self.activity = {"UserPromptSubmit": "busy", "PreToolUse": "busy",
                              "PostToolUse": "busy", "PermissionRequest": "permission",
                              "Notification": "unknown", "StopFailure": "error"}.get(kind, self.activity)
            for key in ("model", "effort"):
                if kind == "statusLine" or isinstance(event.get(key), str):
                    self.effective[key] = event.get(key)
            if kind in ("statusLine", "PostModelSwitch"):
                self.control_revision += 1
                self.control_evidence = {"sequence": self.seq, "entryAt": entry,
                                         "kind": kind, "generation": self.meta["generation"], "effective": dict(self.effective)}
            return True

    def _correlate_stop(self):
        try:
            if self.turn and self.turn.get("browserTarget"):
                cp = self.reader.operation_checkpoint(self.turn["browserTarget"], self.identity,
                        self.session, self.turn["browserBoundary"])
                cp = {**cp, "prose": [{**r, "kind": "user"} for r in cp["eligible"]] +
                                     [{**r, "kind": "assistant"} for r in cp["assistants"]]}
            else:
                cp = self.checkpoint()
            assistants = [r for r in cp["prose"] if r["kind"] == "assistant" and r["endTurn"]]
            users = [r for r in cp["prose"] if r["kind"] == "user"]
            matches = [r for r in assistants if r["textHash"] == self.pending_stop["hash"]]
            valid = bool(self.turn and self.pending_stop["turnSequence"] == self.turn["sequence"] and users and assistants and
                         self.turn.get("minimumPosition") is not None and users[-1]["position"] >= self.turn["minimumPosition"] and
                         len(matches) == 1 and matches[0] == assistants[-1] and users[-1]["textHash"] == self.turn["hash"] and
                         matches[0]["position"] > users[-1]["position"] and matches[0]["position"] == cp["lastActivityPosition"] and
                         (self.blocked_position is None or matches[0]["position"] >= self.blocked_position) and
                         self.activity not in ("permission", "dialog", "error", "dead"))
            if valid:
                self.activity = "idle-candidate"
                self.blocked_position = None
                self.settled_position = matches[0]["position"] + 1
            return valid
        except (ReaderError, ControllerError, TypeError):
            return False

    def _correlate_rejection(self):
        """Idle after the human answered No to a permission dialog.

        Claude Code fires no Stop hook for that interrupted turn, so the Stop
        path can never clear it. The proof is native and exact instead: the
        reader's rejected-turn tail (tool_use -> user-rejected tool_result ->
        interrupt marker -> turn_duration, the last chained record), belonging to
        the CURRENT witnessed prompt, and newer than the dialog this controller
        saw block the turn. A human's word alone never makes this candidate.
        """
        try:
            cp = self.checkpoint()
            end = cp.get("interrupt")
            users = [r for r in cp["prose"] if r["kind"] == "user"]
            if not end or not users or end["endPosition"] != cp["count"] - 1:
                return False
            prompt = users[-1]
            later = [r for r in cp["prose"] if r["kind"] == "assistant" and r["position"] > prompt["position"] and r["endTurn"]]
            minimum = self.turn.get("minimumPosition")
            valid = (prompt["textHash"] == self.turn["hash"] and prompt["position"] < end["callPosition"] and
                     (minimum is None or prompt["position"] >= minimum) and not later and
                     end["markerPosition"] >= self.blocked_position)
            if valid:
                self.activity = "idle-candidate"
                self.blocked_position = None
                self.settled_position = end["endPosition"] + 1
                self.reason = "turn ended by a rejected tool call (native interrupt record); input still requires Arm"
                self.revision += 1
            return valid
        except (ReaderError, ControllerError, TypeError, KeyError):
            return False

    def refresh(self):
        path = self.directory / "telemetry.jsonl"
        if path.exists():
            try:
                with open_contained(self.directory, path) as f:
                    st = os.fstat(f.fileno())
                    if st.st_size > TELEMETRY_BYTES or st.st_size < self.telemetry_offset:
                        raise ControllerError("telemetry stream bound exceeded")
                    signature = (st.st_dev, st.st_ino)
                    if self.telemetry_signature is not None and tuple(self.telemetry_signature) != signature:
                        raise ControllerError("telemetry stream replaced")
                    self.telemetry_signature = signature
                    f.seek(self.telemetry_offset)
                    for _ in range(100):
                        raw = f.readline(HOOK_EVENT + 1)
                        if not raw:
                            break
                        if len(raw) > HOOK_EVENT or not raw.endswith(b"\n"):
                            raise ControllerError("invalid/incomplete telemetry")
                        self.observe(telemetry_json(raw))
                        self.telemetry_offset = f.tell()
                    if f.tell() < st.st_size:
                        # No input until the whole current bounded stream is accounted.
                        self.arm_state, self.activity = None, "unknown"
            except (OSError, ValueError, ReaderError, ControllerError):
                self._invalidate("telemetry unavailable/invalid")
        elif self.seq:
            self._invalidate("native telemetry stream missing")
        if self.binding != "invalid" and (self.seq or self.meta.get("production")) and not self._same_process(self.probe()):
            self._invalidate("managed native process no longer matches", "dead")
        elif self.binding == "valid" and self.pending_stop:
            self._correlate_stop()  # transcript lag may resolve the SAME witnessed turn, never a newer one
        elif (self.binding == "valid" and self.turn and self.blocked_position is not None and
              self.activity in ("permission", "unknown")):
            self._correlate_rejection()  # a rejected tool call ends the turn with NO Stop hook
        if self.binding == "valid" and (self.directory / "build-receipt.json").exists():
            self._adopt_build_binding()

    def _reset_conversation(self):
        self.binding, self.ownership, self.activity = "unbound", "released", "starting"
        self.arm_state = self.browser_arm = self.browser_arm_owner = None
        self.turn = self.pending_stop = self.blocked_position = self.settled_position = None
        self.control_evidence = self.control_receipt = None
        self.effective = {"model": None, "effort": None}
        self.session_start = self.status_line = self.managed_boundary = None
        self.conversation_revision += 1
        self.control_revision += 1
        self.revision += 1

    def _same_process(self, observed):
        return bool(observed and observed.get("dead") is False and
                    observed.get("pane") == self.meta["pane"] and
                    tuple(observed.get("native") or ()) == tuple(self.meta["native"]) and
                    tuple(observed.get("server") or ()) == tuple(self.meta["server"]) and
                    observed.get("socket") == self.meta["socket"] and
                    observed.get("generation") == self.meta["generation"] and
                    observed.get("cwd") == self.meta["cwd"] and
                     # The binary exec'd at launch, not today's `claude` link (auto-updates move it).
                     observed.get("executable") is not None and
                     observed.get("executable") == observed.get("execExecutable") and
                     tuple(observed.get("execNative") or ()) == tuple(self.meta["native"]) and
                     ("supervisor" not in self.meta or writer_lock_owned(self.directory, self.meta, self.meta["session"])))

    def state(self):
        # Global lock precedes generation lock everywhere; no AB/BA ordering.
        if self.journal_root.exists():
            with self._operations(), self._authority():
                self.refresh()
                active = self._active_operation()
                if active:
                    active = self._reconcile_operation(active)
                return self._browser_state(active)
        with self._authority():
            self.refresh()
            return self._browser_state(None)

    def _browser_state(self, active):
        qualified = self._qualification()
        enabled = self._browser_qualified()
        return envelope(binding=self.binding, bindingRef=self.meta["generation"] if self.binding == "valid" else None,
                            identity={"session":self.session, "transcript":self.identity, "cwd":self.meta["cwd"],
                                      "generation":self.meta["generation"], "pane":self.meta["pane"], "socket":self.meta["socket"],
                                      "native":self.meta["native"], "server":self.meta["server"]},
                            ownership=self.ownership, activity=self.activity,
                            arm="one-shot" if self.arm_state else "none", delivery=self.delivery, control=self.control,
                            revision=self.revision, activityRevision=self.revision, controlRevision=self.control_revision,
                             evidenceRevision=self.control_revision, evidenceSequence=self.seq, reason=self.reason,
                             conversationRevision=self.conversation_revision,
                             managedTarget=self._managed_target() if qualified and self.managed_boundary else None,
                            unresolved=self._operation_result(active) if active else None,
                            controlState=self.control_receipt,
                            requested={"model": self.meta["model"], "effort": self.meta["effort"]}, effective=dict(self.effective),
                             capabilities={"nativeInput": enabled, "productionQualified": bool(qualified and qualified["scope"] in ("qualified-generation", "qualified-build")),
                                          "qualificationScope": qualified.get("scope") if qualified else None,
                                          "nativeControls": qualified.get("controls", {}) if qualified else {},
                                          "maxPersistence": qualified.get("maxPersistence") if qualified else None})

    def _browser_qualified(self):
        return bool(self._qualification())

    def _qualification_binding(self):
        return {"generation": self.meta["generation"], "session": self.session,
                "transcript": self.identity, "root": self.meta["root"], "cwd": self.meta["cwd"],
                "socket": self.meta["socket"], "pane": self.meta["pane"],
                "native": list(self.meta["native"]), "server": list(self.meta["server"]),
                "launchHash": hashlib.sha256(json.dumps(self.meta, sort_keys=True).encode()).hexdigest()}

    # @beacon[
    #   id=opc-pane@_qualification,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Revalidate attended evidence or a build receipt plus zero-inference live self-check; source tree/configuration and Claude major remain pinned, NEW Send/control receipts and separately proved max remain mandatory.,
    # ]
    def _qualification(self, *, evidence_only=False, evidence_proof=None):
        """Revalidate proof on every input stage. No boolean/env/HTTP enablement.

        During N3 only THIS coordinator/HTTP instance may use a nonpersistent
        attempt. A final attended proof can seal a build receipt; a new launch or
        conversation still requires its own zero-inference self-check. evidence_only
        validates historical evidence, NEVER enables that historical controller.
        Same-user malicious forgery is outside the declared threat model; private
        files still require actual source, process, record and gate witnesses.
        """
        if not hasattr(self, "directory"):
            return None
        try:
            if not evidence_only and (self.meta.get("production") or self.session != self.meta["session"] or
                                      self.managed_boundary is not None):
                return self._build_qualification()
            proof = evidence_proof if evidence_only else self.qualification_attempt
            if proof is None:
                path = self.directory / "qualification.json"
                if not path.exists():
                    return None
                proof = read_private(path, LAUNCH_METADATA_LIMIT)
            if (type(proof) is not dict or set(proof) != {"schemaVersion", "scope", "binding", "source", "build",
                    "boundary", "gates", "controls", "maxPersistence", "telemetry", "exitWitness"} or proof["schemaVersion"] != 1 or
                    proof["scope"] not in ("isolated-N3-attempt", "qualified-generation") or
                    proof["binding"] != self._qualification_binding() or
                    (not evidence_only and self.binding != "valid") or
                    proof["boundary"]["transcript"] != self.identity or
                    proof["boundary"]["session"] != self.meta["session"] or
                    proof["boundary"].get("storeRoot", self.meta["root"]) != self.meta["root"] or
                    (not evidence_only and (not self._same_process(self.probe()) or
                                            # Covered bytes only: an unrelated companion commit moves HEAD,
                                            # never the proof (the per-build receipt's rule).
                                            source_tree(proof["source"]) != source_tree(qualification_source(proof["source"]))))):
                return None
            observed = self.probe() if not evidence_only else None
            if not evidence_only and (observed.get("bracketed") is not True or observed.get("writableClients") or observed.get("paneMode")):
                return None
            if evidence_only and proof["scope"] != "qualified-generation":
                return None
            if proof["scope"] == "isolated-N3-attempt" and proof is not self.qualification_attempt:
                return None  # a persisted attempt, including after restart, never grants input
            build = proof["build"]
            if (not re.fullmatch(r"[0-9a-f]{64}", build["sha256"]) or
                    not build_version_matches(build["version"], self.meta["cliVersion"]) or
                    (not evidence_only and not runs_build(self.meta["native"], build))):
                return None
            gates = proof["gates"]
            if (qualification_exit(proof["exitWitness"]["directory"], proof["source"], proof["build"], historical=evidence_only) != proof["exitWitness"] or
                    proof["exitWitness"]["binding"]["generation"] == self.meta["generation"]):
                return None
            if not self._qualification_gates(gates, final=proof["scope"] == "qualified-generation"):
                return None
            telemetry = proof["telemetry"]
            if type(telemetry["offset"]) is not int or not 0 < telemetry["offset"] <= TELEMETRY_BYTES:
                return None
            with open_contained(self.directory, self.directory / "telemetry.jsonl") as stream:
                prefix = stream.read(telemetry["offset"])
            if (len(prefix) != telemetry["offset"] or
                    hashlib.sha256(prefix).hexdigest() != telemetry["prefixHash"] or
                    telemetry["prompt"]["promptHash"] != gates["N1"]["record"]["textHash"] or
                    telemetry["prompt"]["sequence"] != gates["N1"]["promptSequence"] or
                    telemetry["modal"]["kind"] not in ("PermissionRequest", "Notification") or
                    any(e.get("generation") != self.meta["generation"] or e.get("transcript") != self.identity
                        for e in (telemetry["prompt"], telemetry["modal"])) or
                    telemetry["prompt"] not in [telemetry_json(line) for line in prefix.splitlines()] or
                    telemetry["modal"] not in [telemetry_json(line) for line in prefix.splitlines()]):
                return None
            for kind, allowed in (("model", MODEL_IDS), ("effort", EFFORTS)):
                values = proof["controls"].get(kind)
                if (type(values) is not list or not values or len(set(values)) != len(values) or
                        any(type(v) is not str or v not in allowed for v in values)):
                    return None
            if "max" in proof["controls"]["effort"] and not proof["maxPersistence"]:
                return None
            # The same reader admits the observed version ONLY for this exact
            # source/epoch. Unknown layouts and source replacement still refuse.
            if evidence_only:
                # A sealed receipt rests on our private evidence (proof hash, telemetry,
                # operation journals, exit witness), never on Claude Code's own copy of the
                # qualification transcript, which it deletes after cleanupPeriodDays.
                cp = None
            elif proof["scope"] == "qualified-generation":
                cp = self.reader.adopt_qualified_source(proof["boundary"], self.meta["cliVersion"])
            else:
                self.reader.qualify_native_source(proof["boundary"], self.meta["cliVersion"])
                cp = self.reader.operation_checkpoint(proof["boundary"]["targetRef"], self.identity,
                                                     self.meta["session"], proof["boundary"])
            witness = gates["N1"]["record"]
            if cp is not None and not any(all(row.get(k) == witness.get(k) for k in ("uuid", "hash", "offset", "position", "textHash"))
                                          for row in cp["eligible"]):
                return None
            if witness.get("generation") != self.meta["generation"] or gates["N1"]["promptSequence"] > self.seq:
                return None
            if proof["scope"] == "qualified-generation":
                verified = []
                for summary in gates["N3"]["deliveries"] + gates["N3"]["controls"]:
                    record = self._read_operation(self._operation_path(summary["operationId"]))
                    if (record["generation"] != self.meta["generation"] or record["hash"] != summary["hash"] or
                            record["state"] != summary["state"] or record.get("evidence") != summary["evidence"]):
                        return None
                    verified.append(record)
                if (len({r["operationId"] for r in verified}) != 4 or
                        [r["kind"] for r in verified] != ["send", "send", "model", "effort"] or
                        any(r["state"] != "confirmed" for r in verified[:2]) or
                        any(r["state"] != "applied" or r["persistenceConsent"] is not True for r in verified[2:]) or
                        proof["controls"] != {"model": [verified[2]["value"]], "effort": [verified[3]["value"]]}):
                    return None
                if (witness.get("fileEpoch") != proof["boundary"]["fileEpoch"] or
                        any(record["boundary"]["fileEpoch"] != proof["boundary"]["fileEpoch"] for record in verified)):
                    return None  # consistent original private epoch, never assigned to the new reader
                for record in verified[:2]:
                    if cp is not None and not any(all(row.get(k) == record["evidence"].get(k)
                                    for k in ("uuid", "hash", "offset", "position", "textHash")) for row in cp["eligible"]):
                        return None
                    if (type(record["entryBoundary"]) is not int or record["entryBoundary"] <= 0 or
                            type(record["evidence"].get("promptEntryAt")) is not int or
                            record["evidence"]["promptEntryAt"] <= record["entryBoundary"] or
                            record["evidence"]["promptSequence"] <= record["telemetryBoundary"]):
                        return None
                # Dan's mechanism-level relaxation applies ONLY after the actual
                # direct round trip. The durable proof still records the one
                # exercised value; neither startup nor isolated attempt expands it.
                effort = verified[3]
                evidence = effort["evidence"]
                if (evidence.get("kind") != "statusLine" or
                        evidence["sequence"] <= effort["telemetryBoundary"] or
                        type(effort["entryBoundary"]) is not int or effort["entryBoundary"] <= 0 or
                        type(evidence.get("entryAt")) is not int or
                        evidence["entryAt"] <= effort["entryBoundary"] or
                        evidence["effective"].get("effort") != effort["value"] or
                        evidence["effective"]["effort"] == effort["priorEffective"].get("effort")):
                    return None
                return {**proof, "maxPersistence": proof["maxPersistence"] or MAX_SESSION_ONLY,
                        "controls": {"model": proof["controls"]["model"],
                                     "effort": ["low", "medium", "high", "xhigh", "max"]}}
            return proof
        except (ControllerError, ReaderError, OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError,
                AttributeError, UnicodeError, RecursionError):
            return None

    @staticmethod
    def _verified_build_receipt(path):
        if private_directory(path.parent) != (PRIVATE_ROOT / "qualifications").resolve():
            raise ControllerError("build receipt outside private qualification namespace")
        receipt = read_private(path, LAUNCH_METADATA_LIMIT)
        if type(receipt) is not dict or set(receipt) != {"schemaVersion", "key", "proofDirectory", "journalRoot", "proofHash"} or receipt["schemaVersion"] != 1:
            raise ControllerError("build receipt schema invalid")
        directory = private_directory(receipt["proofDirectory"])
        proof = read_private(directory / "build-evidence.json", LAUNCH_METADATA_LIMIT)
        if hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest() != receipt["proofHash"]:
            raise ControllerError("attended build evidence changed")
        original = ClaudeController(directory, journal_root=private_directory(receipt["journalRoot"]))
        original.identity = proof["binding"]["transcript"]
        original.seq = proof["gates"]["N1"]["promptSequence"]
        verified = original._qualification(evidence_only=True, evidence_proof=proof)
        if not verified or receipt["key"] != build_key(proof["source"], proof["build"], launch_configuration(original.meta)):
            raise ControllerError("durable attended build evidence unavailable")
        return receipt, verified

    # @beacon[
    #   id=opc-pane@_launch_self_check,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Zero-input launch/conversation check: corroborate native process and private server/writer, correlated SessionStart/statusLine and launch-local hooks/MCP; never approves a modal or sends a probe.,
    # ]
    def _launch_self_check(self, model_support=()):
        observed = self.probe()
        start, status = self.session_start, self.status_line
        if (self.binding != "valid" or self.transition or not self._same_process(observed) or
                not writer_lock_owned(self.directory, self.meta, self.session) or
                not start or not status or start["sequence"] >= status["sequence"] or
                start["entryAt"] >= status["entryAt"] or
                any(e.get("session") != self.session or e.get("transcript") != self.identity or
                    e.get("cwd") != self.meta["cwd"] or e.get("generation") != self.meta["generation"]
                    for e in (start, status)) or observed.get("bracketed") is not True or
                observed.get("writableClients") or observed.get("paneMode") or
                self.activity in ("permission", "dialog", "error", "unknown", "dead") or
                not self.effective.get("model")):
            raise ControllerError("launch self-check waiting for correlated native telemetry/exclusive writer")
        first_model = status.get("model")
        family = re.match(r"claude-(opus|sonnet|haiku)(?:-|$)", first_model or "")
        if not family or (family[1] != launch_configuration(self.meta)["modelFamily"] and first_model not in model_support):
            raise ControllerError("observed model family does not corroborate the qualified launch")
        settings = read_private(self.directory / "settings.json", LAUNCH_METADATA_LIMIT)
        if settings != launch_settings(self.directory):
            raise ControllerError("launch-local hooks/statusLine layout changed")
        mcp = read_private(self.directory / "mcp.json", LAUNCH_METADATA_LIMIT)
        expected = mcp.get("mcpServers", {}).get("workflowy", {})
        argv = self.meta.get("argv", [])
        if (set(mcp) != {"mcpServers"} or set(mcp["mcpServers"]) != {"workflowy"} or
                set(expected) != {"type", "url", "headers"} or expected["type"] != "http" or
                expected["url"] != WORKFLOWY_URL or set(expected["headers"]) != {"Authorization"} or
                not isinstance(expected["headers"]["Authorization"], str) or
                not expected["headers"]["Authorization"].startswith("Bearer ") or
                not expected["headers"]["Authorization"][7:].strip() or
                "--strict-mcp-config" not in argv or "--mcp-config" not in argv or "--settings" not in argv or
                argv[argv.index("--mcp-config") + 1] != str(self.directory / "mcp.json") or
                argv[argv.index("--settings") + 1] != str(self.directory / "settings.json")):
            raise ControllerError("strict private Workflowy MCP configuration unavailable")
        # Seal the prefix through this conversation's first statusLine. Append
        # timers do not change it; rewriting/replacing earlier helper evidence does.
        prefix, events = bytearray(), []
        with open_contained(self.directory, self.directory / "telemetry.jsonl") as stream:
            while len(prefix) <= TELEMETRY_BYTES:
                raw = stream.readline(HOOK_EVENT + 1)
                if not raw or len(raw) > HOOK_EVENT or not raw.endswith(b"\n"):
                    raise ControllerError("launch telemetry prefix unavailable")
                event = telemetry_json(raw)
                if type(event) is not dict:
                    raise ControllerError("launch telemetry prefix has an invalid envelope")
                prefix.extend(raw); events.append(event)
                if event.get("sequence") == status["sequence"]:
                    break
            else:
                raise ControllerError("launch telemetry prefix exceeds bound")
        if start not in events or status not in events:
            raise ControllerError("launch/conversation helper witnesses changed")
        return {"sessionStart": start, "statusLine": status,
                "telemetry": {"offset": len(prefix), "prefixHash": hashlib.sha256(prefix).hexdigest()}}

    def _adopt_build_binding(self):
        try:
            link = read_private(self.directory / "build-receipt.json")
            receipt, proof = self._verified_build_receipt(Path(link["path"]))
            if hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest() != link["hash"]:
                raise ControllerError("build receipt link changed")
            source = qualification_source()
            build = read_private(self.directory / "build.json", LAUNCH_METADATA_LIMIT)
            if (receipt["key"] != build_key(source, build, launch_configuration(self.meta)) or
                    not build_version_matches(build["version"], self.meta["cliVersion"])):
                raise QualificationMismatch("build/configuration changed; re-qualify once with:\n" + qualification_command(self.meta))
            self_check = self._launch_self_check(proof["controls"]["model"])
            if self.conversation_revision and getattr(self, "_reader_conversation_revision", None) != self.conversation_revision:
                # Even /resume of an already cached SAME UUID/path gets a fresh
                # reader epoch; old browser targets/cursors/arms are not inherited.
                with self.reader.lock:
                    for sid, config in self.reader.stores.items():
                        if config.get("native") and config["root"] in Path(self.identity).parents:
                            self.reader.files.pop((sid, Path(self.identity)), None)
                self._reader_conversation_revision = self.conversation_revision
                self.managed_boundary = None
            if self.managed_boundary is None or self.managed_boundary["targetRef"] not in self.reader.handles:
                boundary = self.reader.adopt_managed_source(self.identity, self.session, self.meta["cliVersion"],
                                                            previous=self.managed_boundary)
                if boundary["count"] and boundary["cwd"] != self.meta["cwd"]:
                    raise ControllerError("managed conversation workspace changed")
                launch = {"schemaVersion": 1, "scope": "qualified-build", "generation": self.meta["generation"],
                          "session": self.session, "conversationRevision": self.conversation_revision,
                          "source": source, "build": build, "key": receipt["key"], "receiptHash": link["hash"],
                          "binding": self._qualification_binding(), "boundary": boundary,
                          "selfCheck": self_check}
                if len(json.dumps(launch, ensure_ascii=False).encode()) > OPERATION_LIMIT:
                    raise ControllerError("managed launch witness exceeds private journal bound")
                write_private(self.directory / "launch-qualification.json", launch)
                self.managed_boundary = boundary  # publish authority only after durable receipt persistence
                if self.activity == "starting":
                    self.activity = "idle-candidate"  # still requires per-operation attended empty-prompt Arm
                    self.settled_position = boundary["count"]
                self.reason = "build proof adopted; current conversation self-check passed"
                self.revision += 1
            return proof
        except (OSError, ReaderError, ControllerError, KeyError, IndexError, TypeError, ValueError, subprocess.SubprocessError) as e:
            self.arm_state = self.browser_arm = self.browser_arm_owner = None
            if isinstance(e, QualificationMismatch):
                self.reason = str(e)
            elif self.activity == "starting":
                self.reason = "zero-inference launch/conversation self-check pending; input held"
            return None

    def _build_qualification(self):
        if self.binding != "valid" or self.managed_boundary is None or not self._same_process(self.probe()):
            return None
        try:
            link = read_private(self.directory / "build-receipt.json")
            receipt, proof = self._verified_build_receipt(Path(link["path"]))
            if hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest() != link["hash"]:
                return None
            launch = read_private(self.directory / "launch-qualification.json", OPERATION_LIMIT)
            source = qualification_source()
            build = launch["build"]
            if (launch["scope"] != "qualified-build" or launch["binding"] != self._qualification_binding() or
                    launch["session"] != self.session or launch["receiptHash"] != link["hash"] or
                    launch["key"] != receipt["key"] or source_tree(source) != receipt["key"]["sourceTree"] or
                    build_key(source, build, launch_configuration(self.meta)) != receipt["key"] or
                    not runs_build(self.meta["native"], build) or
                    not build_version_matches(build["version"], self.meta["cliVersion"])):
                return None
            if self._launch_self_check(proof["controls"]["model"]) != launch["selfCheck"]:
                return None
            self.reader.operation_checkpoint(self.managed_boundary["targetRef"], self.identity, self.session, self.managed_boundary)
            return {**proof, "scope": "qualified-build", "build": build, "binding": launch["binding"]}
        except (OSError, ReaderError, ControllerError, KeyError, IndexError, TypeError, ValueError, subprocess.SubprocessError):
            return None

    def _managed_target(self):
        cp = self.managed_boundary
        sid = cp["storeKey"]
        with self.reader.lock:
            index = self.reader.files[(sid, Path(self.identity))]
            identity = (sid, Path(self.identity), "main", cp["targetLeafUuid"], index.epoch)
            return {"schemaVersion": 1, "backend": "claude", "targetRef": cp["targetRef"],
                    "storeRef": self.reader.stores[sid]["ref"], "sessionRef": cp["sessionRef"],
                    "scopeRef": self.reader._scope_ref(index, "main"), "leafRef": self.reader._ref("leaf", identity),
                    "fileEpoch": index.epoch, "scope": "main", "uuid": self.session,
                    "leafUuid": cp["targetLeafUuid"], "title": index.title or self.session, "source": "native",
                    "status": "qualified build; current managed conversation", "bindingRef": self.meta["generation"]}

    @staticmethod
    def _qualification_gates(gates, *, final):
        if type(gates) is not dict or set(gates) != {"N1", "N2", "N3"}:
            return False
        n1, n2, n3 = gates["N1"], gates["N2"], gates["N3"]
        if (type(n1) is not dict or not {"record", "workflowyPair", "effective", "promptSequence"} <= set(n1) or
                not n1["record"].get("hash") or not n1["record"].get("textHash") or
                type(n1["promptSequence"]) is not int or n1["promptSequence"] <= 0 or
                not n1["effective"].get("model") or not n1["effective"].get("effort")):
            return False
        PreflightCoordinator.workflowy_probe({"calls": n1["workflowyPair"]})
        if (type(n2) is not dict or set(n2) != {"modalBefore", "modalAfter", "staleArmRefused", "attendedBoundary", "busyRefusal"} or
                type(n2["modalBefore"]) is not int or type(n2["modalAfter"]) is not int or
                n2["modalAfter"] <= n2["modalBefore"] or n2["staleArmRefused"] is not True or n2["busyRefusal"] is not True or
                n2["attendedBoundary"] != "normal-empty-prompt; detected modal invalidates; no unattended claim"):
            return False
        if not final:
            return n3 == "IN PROGRESS; isolated attended test only"
        return (type(n3) is dict and set(n3) == {"deliveries", "controls", "cockpit"} and
                len(n3["deliveries"]) == 2 and len(n3["controls"]) == 2 and
                n3["cockpit"] == "observed context/refine/history/held-inspector/unchanged-and-retained-draft")

    def _control_supported(self, kind, value):
        proof = self._qualification()
        # Legacy isolated tests that substitute the qualification method also
        # substitute this seam. Production never falls back to candidate lists.
        if not proof or value not in proof["controls"].get(kind, []):
            raise OperationError(409, "unsupported", "native control value lacks this build/generation proof")
        return (proof["maxPersistence"] or MAX_SESSION_ONLY) if value == "max" else (
            "user model default may persist" if kind == "model" else "per-model effort default may persist")

    def _refuse_effort_noop(self, kind, value):
        if kind == "effort" and value == self.effective.get("effort"):
            raise OperationError(409, "no-op", "effort already effective; zero input, no operation or applied receipt")

    def disarm_browser(self):
        if hasattr(self, "directory"):
            with self._authority():
                self.browser_arm = None
                self.browser_arm_owner = None
                self.arm_state = None

    @contextmanager
    def _operations(self):
        with self.lock:
            with self._operations_locked():
                yield

    @contextmanager
    def _operations_locked(self):
        if self.operations_depth:
            self.operations_depth += 1
            try:
                yield
            finally:
                self.operations_depth -= 1
            return
        root = self.journal_root
        if not root.exists():
            private_directory(root, create=True)
        root = private_directory(root)
        fd = os.open(root / "cockpit.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                raise OperationError(409, "owned", "another native operation owns the cockpit journal") from e
            self.operations_depth = 1
            try:
                yield
            finally:
                self.operations_depth = 0
        finally:
            os.close(fd)

    def _operation_path(self, operation_id):
        return self.journal_root / (hashlib.sha256(operation_id.encode()).hexdigest() + ".json")

    def _read_operation(self, path):
        record = read_private(path, OPERATION_LIMIT)
        required = {"schemaVersion", "operationId", "kind", "fingerprint", "hash", "text", "generation", "binding", "identity",
                    "boundary", "telemetryBoundary", "activityRevision", "controlRevision", "targetRevision", "armId",
                    "createdAt", "state", "stage", "evidence", "priorEffective", "entryBoundary", "executionId"}
        if (type(record) is not dict or not required <= set(record) or record["schemaVersion"] != 1 or
                record["kind"] not in ("send", "model", "effort") or type(record["text"]) is not str or
                type(record["binding"]) is not dict or type(record["identity"]) is not dict or type(record["boundary"]) is not dict or
                not {"storeRef", "sessionRef", "scope", "targetRef", "session", "transcript", "fileEpoch"} <= set(record["identity"]) or
                not {"storeKey", "storeRoot", "sourceWitness", "count", "chainHash", "targetLeafUuid"} <= set(record["boundary"]) or
                type(record["createdAt"]) not in (int, float) or
                record["state"] not in ("not-sent", "pending", "confirmed", "uncertain", "applied", "fallback", "blocked", "error") or
                record["stage"] not in ("prepared", "possible-input", "entered") or
                not isinstance(record["operationId"], str) or self._operation_path(record["operationId"]) != path):
            raise ControllerError("private operation journal corrupt/incomplete; native input blocked")
        try:
            digest = hashlib.sha256(prose_bytes(record["text"])).hexdigest() if record["kind"] == "send" else control_operation_hash(
                record["kind"], record["value"], record["persistenceConsent"])
            if digest != record["hash"] or (record["kind"] != "send" and (
                    record["persistenceConsent"] is not True or record["text"] != "/"+record["kind"]+" "+record["value"])):
                raise ValueError("private payload witness changed")
            if record["state"] == "confirmed" and (type(record["evidence"]) is not dict or
                    not {"recordRef", "uuid", "offset", "hash", "textHash", "fileEpoch", "generation", "promptSequence"} <= set(record["evidence"]) or
                    record["evidence"]["textHash"] != record["hash"] or record["evidence"]["generation"] != record["generation"]):
                raise ValueError("confirmed receipt lacks acceptance witness")
            if record["state"] in ("applied", "fallback") and (type(record["evidence"]) is not dict or
                    record["evidence"].get("generation") != record["generation"] or
                    type(record.get("effective")) is not dict):
                raise ValueError("control receipt lacks native effective witness")
        except (ValueError, KeyError, TypeError, UnicodeError) as e:
            raise ControllerError("private operation payload witness corrupt; native input blocked") from e
        return record

    def _active_operation(self):
        path = self.journal_root / "active.json"
        if not path.exists():
            return None
        active = read_private(path)
        if (type(active) is not dict or set(active) != {"operationId"} or
                (active["operationId"] is not None and (not isinstance(active["operationId"], str) or
                 not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", active["operationId"])) )):
            raise ControllerError("invalid global unresolved operation marker; input blocked")
        if active["operationId"] is None:
            return None
        record = self._read_operation(self._operation_path(active["operationId"]))
        if record.get("operationId") != active["operationId"]:
            raise ControllerError("global unresolved operation identity unavailable")
        return record

    def _save_operation(self, record):
        if len(json.dumps(record, ensure_ascii=False).encode()) > OPERATION_LIMIT:
            raise ControllerError("private operation witness exceeds journal bound")
        write_private(self._operation_path(record["operationId"]), record)

    def _operation_result(self, record):
        common = {"identity": {**record["identity"], "bindingRef":record["generation"], "targetRevision":record["targetRevision"]},
                  "generation": record["generation"],
                  "evidence": record.get("evidence"), "reason": record.get("reason", ""),
                  "operationHash": record["hash"], "runtimeError": record.get("runtimeError")}
        if record["kind"] == "send":
            return envelope(deliveryId=record["operationId"], state=record["state"], **common)
        return envelope(requestId=record["operationId"], status=record["state"],
                        requested={record["kind"]: record["value"]}, effective=record.get("effective"),
                        supported=True, persistence=record["persistence"], evidenceRevision=record.get("evidenceRevision"), **common)

    def _browser_checkpoint(self, data, previous=None, text=None):
        cp = self.reader.operation_checkpoint(data["targetRef"], self.identity,
                                              self.session, previous, text)
        if cp["count"] and cp["cwd"] != self.meta["cwd"]:
            raise ControllerError("native operation workspace not corroborated")
        return cp

    def _browser_guard(self, data, *, in_hand=False):
        self.refresh()
        if (not self._browser_qualified() or data["bindingRef"] != self.meta["generation"] or
                data["activityRevision"] != self.revision or data["controlRevision"] != self.control_revision):
            raise OperationError(409, "stale", "qualified binding/activity/control revision changed")
        kind = data["operation"]["kind"] if "operation" in data else data.get("kind")
        if kind in ("model", "effort"):
            self._control_supported(kind, data["value"])
            self._refuse_effort_noop(kind, data["value"])
        try:
            self._guard(data["activityRevision"], operation_in_hand=in_hand)
        except ControllerError as e:
            raise OperationError(409, "blocked", "native binding/owner/activity/input-mode precondition changed") from e

    # @beacon[
    #   id=opc-pane@browser_request,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Single native operation engine: proof-bound consent/no-op guard and global unresolved/idempotent journal; operations durably capture helper-clock operation start before input, never crediting delayed pre-operation Send/control evidence.,
    # ]
    def browser_request(self, action, data):
        try:
            validate_browser_request(action, data)
        except (OperationError, UnicodeError):
            if action in ("send", "control", "arm"):
                self.disarm_browser()
            raise
        if not hasattr(self, "directory"):
            raise OperationError(409, "unqualified", "no managed native operation authority")
        # Even unqualified builds can look up a durable receipt and release input.
        if (action == "arm" or action in ("send", "control") and not self.journal_root.exists()) and not self._browser_qualified():
            self.disarm_browser()
            raise OperationError(409, "unqualified", "attended N1/N2/N3 build/capability qualification absent; input disabled")
        with self._operations(), self._authority():
            self.refresh()
            if action == "delivery":
                path = self._operation_path(data["deliveryId"])
                if not path.exists():
                    raise OperationError(404, "missing", "native delivery not found")
                record = self._read_operation(path)
                if record["kind"] != "send":
                    raise OperationError(409, "identity", "operation is not a prose delivery")
                return self._operation_result(self._reconcile_operation(record))
            if action == "release":
                expected_hash = self.browser_arm["data"]["operation"]["operationHash"] if self.browser_arm else None
                self.disarm_browser()
                if (data["bindingRef"] != self.meta["generation"] or data["activityRevision"] != self.revision or
                        data["controlRevision"] != self.control_revision or
                        (expected_hash is not None and data["operationHash"] != expected_hash)):
                    raise OperationError(409, "stale", "release expected identity/revisions changed; refresh actual state")
                self.release()
                return self.state()
            if action in ("send", "control"):
                operation_id = data["deliveryId"] if action == "send" else data["requestId"]
                path = self._operation_path(operation_id)
                if path.exists():
                    record = self._read_operation(path)
                    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                                            separators=(",", ":")).encode()).hexdigest()
                    if record["fingerprint"] != fingerprint:
                        self.disarm_browser()
                        raise OperationError(409, "payload-mismatch", "same ID changed payload/identity; never retype")
                    return self._operation_result(self._reconcile_operation(record))
                if not self._browser_qualified():
                    self.disarm_browser()
                    raise OperationError(409, "unqualified", "new native operation requires attended build qualification")
            if action == "arm":
                self.browser_arm = None
                self.arm_state = None
                active = self._active_operation()
                if active:
                    self._reconcile_operation(active)
                    if self._active_operation():
                        raise OperationError(409, "unresolved", "native delivery/control unresolved globally; inspect/wait/release, never resend")
                op = data["operation"]
                if self._operation_path(op["operationId"]).exists():
                    raise OperationError(409, "known-operation", "operation ID already exists; lookup/replay only")
                if op["kind"] != "send" and data["persistenceConsent"] is not True:
                    raise OperationError(409, "consent", "direct native control persistence consent absent; zero input")
                if op["kind"] != "send":
                    self._control_supported(op["kind"], data["value"])
                # Explicit acquire at this attended arm, never after a Stop/timer.
                before = self.revision
                if (data["bindingRef"] != self.meta["generation"] or data["activityRevision"] != before or
                        data["controlRevision"] != self.control_revision):
                    raise OperationError(409, "stale", "arm expected identity/revisions changed")
                if op["kind"] != "send":
                    self._refuse_effort_noop(op["kind"], data["value"])
                try:
                    self.own(attended=True)
                except ControllerError as e:
                    raise OperationError(409, "ownership", "native exclusive ownership revalidation refused") from e
                data = {**data, "activityRevision": self.revision}
                self._browser_guard(data)
                cp = self._browser_checkpoint(data)
                if self.turn:
                    rows = [r for r in cp["eligible"] if self.turn.get("minimumPosition") is not None and
                            r["position"] >= self.turn["minimumPosition"]]
                    if len(rows) != 1 or rows[0]["textHash"] != self.turn["hash"]:
                        raise OperationError(409, "unsynchronized", "prior prompt telemetry lacks its unique NEW eligible record")
                self.browser_arm = {"armId": secrets.token_urlsafe(24), "data": data,
                                    "sequence": self.seq, "boundary": cp}
                self.browser_arm_owner = self.execution_id
                self.arm_state = (op["operationHash"], self.revision, self.seq, self.boundary(cp))
                return envelope(armId=self.browser_arm["armId"], operation=dict(op),
                                bindingRef=self.meta["generation"], targetRef=data["targetRef"],
                                targetRevision=data["targetRevision"], activityRevision=self.revision,
                                controlRevision=self.control_revision, state=self.state())
            # The existing-ID branch above is status-only. Only a NEW ID reaches input.
            operation_id = data["deliveryId"] if action == "send" else data["requestId"]
            fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                                    separators=(",", ":")).encode()).hexdigest()
            armed = self.browser_arm
            self.disarm_browser()  # consumed before every attempted operation, even pre-input refusal
            if self._active_operation():
                raise OperationError(409, "unresolved", "another native operation remains unresolved globally")
            kind = "send" if action == "send" else data["kind"]
            if (not armed or armed["armId"] != data["armId"] or
                    armed["data"]["operation"] != {"kind": kind, "operationId": operation_id, "operationHash": data["operationHash"]} or
                    any(armed["data"][k] != data[k] for k in ("bindingRef", "targetRef", "targetRevision", "activityRevision", "controlRevision"))):
                raise OperationError(409, "arm", "missing/changed one-shot operation identity")
            if kind != "send" and (data["persistenceConsent"] is not True or
                    any(armed["data"][k] != data[k] for k in ("value", "persistenceConsent"))):
                raise OperationError(409, "consent", "control value/actual persistence consent changed; zero input")
            persistence = self._control_supported(kind, data["value"]) if kind != "send" else None
            self._browser_guard(data)
            proof = self._qualification()
            if proof and proof["scope"] == "isolated-N3-attempt":
                if (self.qualification_budget[kind] >= (2 if kind == "send" else 1) or
                        kind == "send" and (len(prose_bytes(data["text"])) > PreflightCoordinator.PROMPT_LIMIT or
                                            "128 tokens" not in data["text"])):
                    raise OperationError(409, "smoke-bound", "isolated N3 small-cost/one-attempt bound; no automatic retry")
                self.qualification_budget[kind] += 1  # consume even on subsequent failure
            cp = self._browser_checkpoint(data, armed["boundary"])
            if cp["count"] != armed["boundary"]["count"]:
                raise OperationError(409, "activity", "native records changed after attended arm")
            text = data["text"] if kind == "send" else "/" + kind + " " + data["value"]
            # Helper entry uses system-wide CLOCK_MONOTONIC, captured before
            # stdin/parse/append. Append sequence and last observation alone cannot
            # distinguish a delayed pre-operation helper (an older picker command,
            # or the identical prose typed in the released terminal) from this
            # operation's own acceptance evidence: for Send or direct controls.
            entry_boundary = max(self.entry_at, time.monotonic_ns())
            record = {"schemaVersion": 1, "operationId": operation_id, "kind": kind,
                      "fingerprint": fingerprint, "hash": data["operationHash"], "text": text,
                      "generation": self.meta["generation"], "binding": dict(self.meta),
                      "identity": {k: cp[k] for k in ("storeRef", "sessionRef", "scope", "targetRef", "session", "transcript", "fileEpoch")},
                      "boundary": cp, "telemetryBoundary": armed["sequence"],
                      "activityRevision": data["activityRevision"], "controlRevision": data["controlRevision"],
                      "targetRevision": data["targetRevision"], "armId": data["armId"],
                      "createdAt": time.time(), "state": "not-sent" if kind == "send" else "error", "stage": "prepared", "evidence": None,
                      "priorEffective": dict(self.effective), "entryBoundary": entry_boundary,
                      "executionId": self.execution_id}
            if kind != "send":
                record.update(value=data["value"], persistenceConsent=True, persistence=persistence)
            try:
                self._save_operation(record)  # full private text + original witnesses BEFORE any input
                write_private(self.journal_root / "active.json", {"operationId": operation_id})
            except (OSError, ControllerError):
                record.update(reason="journal persistence failed before input; original retained")
                if kind == "send":self.delivery = "not-sent"
                else:self.control = "error";record["state"]="error"
                return self._operation_result(record)
            def guard():
                self._browser_guard(data, in_hand=True)
                current = self._browser_checkpoint(data, cp)
                if current["count"] != cp["count"]:
                    raise ControllerError("native record activity changed before input stage")
            def stage(value):
                next_record = {**record, "stage":value, "state":"pending"}
                self._save_operation(next_record)
                record.update(next_record)  # failed pre-paste persistence means NO input occurred
            try:
                self._input_stages(text.encode("utf-8"), "claude-" + hashlib.sha256(operation_id.encode()).hexdigest(), guard, stage)
                record.update(stage="entered", state="pending", reason="native record/effective evidence pending; transport ACK is not acceptance")
                self.delivery = "pending" if kind == "send" else self.delivery
                self.control = "pending" if kind != "send" else self.control
                if kind != "send":
                    self.control_revision += 1
            except (OSError, subprocess.SubprocessError, ControllerError, ReaderError):
                record.update(state=("not-sent" if record["stage"] == "prepared" else "uncertain") if kind == "send" else
                                    ("error" if record["stage"] == "prepared" else "blocked"),
                              reason="input stage failed; original retained; no automatic retry")
            try:
                self._save_operation(record)
            except (OSError, ControllerError):
                record.update(state=("not-sent" if record["stage"] == "prepared" else "uncertain") if kind == "send" else
                                    ("error" if record["stage"] == "prepared" else "blocked"),
                              reason="private receipt persistence failed; original retained; never retry input")
                if kind == "send":self.delivery = record["state"]
                else:self.control = record["state"]
                return self._operation_result(record)
            if kind == "send":self.delivery = record["state"]
            else:self.control = record["state"]
            if kind != "send":
                self.control_receipt = self._operation_result(record)
            if record["state"] in ("not-sent", "error"):
                try:write_private(self.journal_root / "active.json", {"operationId": None})
                except OSError:record["reason"] += "; global marker cleanup pending; new native input remains blocked"
            return self._operation_result(record)

    # @beacon[
    #   id=opc-pane@_reconcile_operation,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Read-only original-operation reconciliation; Send/control evidence must begin strictly after durable helper-clock operation start before confirmation/applied/fallback can free the unresolved marker, with no second input.,
    # ]
    def _reconcile_operation(self, record):
        if record["state"] in ("confirmed", "applied", "fallback", "not-sent", "error"):
            if record["state"] == "confirmed" and record["generation"] == self.meta["generation"] and self.activity == "error":
                record["runtimeError"] = "native runtime reported error AFTER acceptance; never retry the accepted prompt"
                try:self._save_operation(record)
                except (OSError, ControllerError):record["reason"] = "acceptance durable; late runtime-error persistence failed"
            active = self._active_operation()
            if active and active["operationId"] == record["operationId"]:
                try:write_private(self.journal_root / "active.json", {"operationId": None})
                except OSError:record["reason"] += "; global marker cleanup pending; new native input remains blocked"
            return record
        if record.get("executionId") != self.execution_id and record["state"] == "pending":
            record.update(state="uncertain" if record["kind"] == "send" else "blocked",
                          reason="server/controller restart recovered possible input; no automatic retry")
        observed = self.probe()
        if (record.get("invalidatedWitness") or record["generation"] != self.meta["generation"] or
                record["binding"] != self.meta or self.binding != "valid" or not self._same_process(observed) or
                observed.get("writableClients") or observed.get("paneMode")):
            record.update(state="uncertain" if record["kind"] == "send" else "blocked",
                          invalidatedWitness=True, reason="original generation/binding/exclusive-writer witness cannot be established; do not resend")
        else:
            try:
                cp = self.reader.operation_checkpoint(record["identity"]["targetRef"], self.identity,
                        self.session, record["boundary"], record["text"])
                record["boundary"]["recoveryWitness"] = cp["sourceWitness"]
                if record["kind"] == "send":
                    new = [r for r in cp["eligible"] if r["position"] >= record["boundary"]["count"]]
                    # Prompt provenance must genuinely begin after this operation's
                    # durable helper-clock start: a delayed identical released-terminal
                    # prompt (its record and hook predating the Send) is never acceptance.
                    correlated = bool(self.turn and self.turn["sequence"] > record["telemetryBoundary"] and
                                      self.turn["hash"] == record["hash"] and
                                      type(record["entryBoundary"]) is int and record["entryBoundary"] > 0 and
                                      type(self.turn.get("entryAt")) is int and
                                      self.turn["entryAt"] > record["entryBoundary"] and
                                      self.turn.get("minimumPosition") == record["boundary"]["count"] and
                                      self.turn.get("browserOperation") == record["operationId"] and
                                      self.turn.get("browserSubmissions") == 1)
                    if len(new) == 1 and new[0]["exactText"] and correlated:
                        evidence = {**new[0], "fileEpoch": cp["fileEpoch"], "generation": record["generation"],
                                    "promptSequence": self.turn["sequence"], "promptEntryAt": self.turn["entryAt"]}
                        record.update(state="confirmed", evidence=evidence, reason="NEW exact eligible record and post-boundary prompt provenance confirmed")
                        self.delivery = "confirmed"
                    elif new and (len(new) != 1 or not new[0]["exactText"]):
                        record.update(state="uncertain", invalidatedWitness=True, reason="conflicting/ambiguous NEW human records; do not resend")
                else:
                    if self.activity in ("permission", "dialog", "error", "unknown", "dead"):
                        record.update(state="blocked", reason="native dialog/activity requires terminal release/handling; never repeat command")
                    evidence = self.control_evidence
                    key = record["kind"]
                    if (self.activity == "idle-candidate" and evidence and evidence["sequence"] > record["telemetryBoundary"] and
                            type(record["entryBoundary"]) is int and record["entryBoundary"] > 0 and
                            type(evidence.get("entryAt")) is int and
                            evidence["entryAt"] > record["entryBoundary"] and evidence["generation"] == record["generation"] and
                            evidence["effective"].get(key) is not None and
                            (evidence["kind"] == "PostModelSwitch" and key == "model" or
                             evidence["effective"][key] != record["priorEffective"].get(key))):
                        value = evidence["effective"][key]
                        record.update(state="applied" if value == record["value"] else "fallback", effective=dict(evidence["effective"]),
                                      evidence=dict(evidence), evidenceRevision=self.control_revision,
                                      reason="post-operation native effective evidence; persistence disclosed")
                        self.control = record["state"]
            except ReaderError as e:
                if e.status not in ("indexing", "changed-index", "read-failure", "missing"):
                    record.update(state="uncertain" if record["kind"] == "send" else "blocked", invalidatedWitness=True,
                                  reason="original path/epoch/record witness changed")
            if self.activity == "error":
                record["runtimeError"] = "native runtime reported error; acceptance and response success are separate"
            if time.time() - record["createdAt"] >= CONFIRMATION_SECONDS and record["state"] == "pending":
                record.update(state="uncertain" if record["kind"] == "send" else "blocked", reason="confirmation deadline; retain text, inspect/wait/release; no retry")
        try:
            self._save_operation(record)
        except (OSError, ControllerError):
            # Do not acknowledge an unpersisted confirmation or free the active
            # marker. This is uncertainty STATE, never a safely retryable POST error.
            record.update(state="uncertain" if record["kind"] == "send" else "blocked", evidence=None,
                          reason="confirmation receipt persistence failed; retain original; polling only")
            if record["kind"] == "send":self.delivery = "uncertain"
            else:self.control = "blocked"
            return record
        if record["kind"] == "send":self.delivery = record["state"]
        else:self.control = record["state"]
        if record["kind"] != "send":
            self.control_receipt = self._operation_result(record)
        if record["state"] in ("confirmed", "applied", "fallback"):
            try:write_private(self.journal_root / "active.json", {"operationId": None})
            except OSError:record["reason"] += "; global marker cleanup pending; new native input remains blocked"
        return record

    def _input_stages(self, raw, buffer, guard, stage):
        """ONE fixed-argv transport for smoke, prose and validated native controls."""
        try:
            guard()
            self.tmux("load-buffer", "-b", buffer, "-", data=raw)
            guard()
            stage("possible-input")  # durable BEFORE paste, including timeout/crash ambiguity
            self.tmux("paste-buffer", "-d", "-p", "-r", "-b", buffer, "-t", self.meta["pane"])
            guard()
            self.tmux("send-keys", "-t", self.meta["pane"], "Enter")
        finally:
            try:
                self.tmux("delete-buffer", "-b", buffer)
            except (OSError, subprocess.SubprocessError):
                pass

    def own(self, *, attended):
        with self._authority():
            self.refresh()
            observed = self.probe()
            if attended is not True or self.binding != "valid" or not self._same_process(observed) or observed["writableClients"]:
                raise ControllerError("explicit attended revalidation and no writable client required")
            self.ownership, self.arm_state = "owned", None
            self.browser_arm, self.browser_arm_owner = None, None
            self.revision += 1

    def release(self):
        with self._authority():
            self.ownership, self.arm_state = "released", None
            self.browser_arm, self.browser_arm_owner = None, None
            self.revision += 1

    def initial_candidate(self, *, attended, normal_empty_prompt):
        """Fresh-run startup only: attended observation is explicit, not inferred.

        This is not a way to override a busy/dialog/unknown state after a turn.
        """
        with self._authority():
            self.refresh()
            if (attended is not True or normal_empty_prompt is not True or self.meta.get("resumePromptSnapshot") != "fresh-session" or
                    self.binding != "valid" or self.activity != "starting" or self.turn):
                raise ControllerError("fresh attended startup candidate unavailable")
            cp = self.checkpoint()
            if cp["prose"] or cp["calls"] or not self._same_process(self.probe()):
                raise ControllerError("native startup is not an empty fresh conversation")
            self.activity = "idle-candidate"
            self.settled_position = cp["count"]
            self.revision += 1

    def _guard(self, expected, *, operation_in_hand=False):
        self.refresh()
        if expected is None:
            expected = self.revision  # an in-process caller checks the state as refreshed right here
        observed = self.probe()
        if (self.binding != "valid" or self.ownership != "owned" or self.activity != "idle-candidate" or
                (self.delivery in ("pending", "uncertain") and not operation_in_hand) or not self._same_process(observed) or
                observed["writableClients"] or observed.get("paneMode", True) or not observed["bracketed"] or self.revision != expected or
                (not operation_in_hand and self.journal_root.exists() and self._active_operation() is not None)):
            self.arm_state = None
            raise ControllerError("binding/owner/activity/revision/bracketed-paste precondition changed")

    def arm(self, text, *, attended, normal_empty_prompt):
        raw = prose_bytes(text)
        with self._authority():
            # One refresh, inside the guard. Refreshing first and then guarding against that revision
            # failed whenever a hook landed between the two reads (a statusLine right after Stop).
            self._guard(None)
            if attended is not True or normal_empty_prompt is not True:
                raise ControllerError("actual attended normal-empty-prompt assertion required")
            checkpoint = self.checkpoint()
            users = [r for r in checkpoint["prose"] if r["kind"] == "user"]
            if self.turn:
                minimum = self.turn.get("minimumPosition")
                accounted = [r for r in users if minimum is not None and r["position"] >= minimum]
                if len(accounted) != 1 or accounted[0]["textHash"] != self.turn["hash"]:
                    raise ControllerError("prior native prompt submission has no unique NEW matching stored record")
            self.arm_state = (hashlib.sha256(raw).hexdigest(), self.revision, self.seq, self.boundary(checkpoint))
            return self.arm_state[0]

    def transport(self, text, *, boundary=None):
        """Preflight uses this same eventual U3 transport. ACK always remains pending."""
        raw = prose_bytes(text)
        with self._operations(), self._authority():
            armed = self.arm_state
            self.arm_state = None  # consumed even on failure
            if not armed or armed[0] != hashlib.sha256(raw).hexdigest():
                raise ControllerError("missing or edited one-shot operation")
            if boundary is not None and boundary != armed[3]:
                raise ControllerError("operation ancestry differs from attended arm")
            boundary = armed[3]
            def unchanged_boundary():
                checkpoint = self.checkpoint(boundary)
                if checkpoint["count"] != boundary["count"]:
                    raise ControllerError("native ancestry changed before input stage")
            operation = str(uuid.uuid4())
            buffer = "claude-" + operation
            stage = "not-sent"
            self.delivery = "not-sent"
            try:
                self._guard(armed[1])
                unchanged_boundary()
                write_private(self.directory / "preflight-delivery.json", {
                    "generation": self.meta["generation"], "operation": operation, "hash": armed[0],
                    "telemetryBoundary": armed[2], "stage": stage, "transcript": self.identity, "boundary": boundary})
                def guard():
                    self._guard(armed[1], operation_in_hand=stage == "possible-input")
                    unchanged_boundary()
                def persist(value):
                    nonlocal stage
                    stage = value
                    self.delivery = "pending"
                    write_private(self.directory / "preflight-delivery.json", {
                        "generation": self.meta["generation"], "operation": operation, "hash": armed[0],
                        "telemetryBoundary": armed[2], "stage": stage, "transcript": self.identity, "boundary": boundary})
                self._input_stages(raw, buffer, guard, persist)
                return envelope(operation=operation, delivery="pending", confirmed=False,
                                hash=armed[0], evidenceSequence=armed[2], generation=self.meta["generation"])
            except (OSError, subprocess.SubprocessError, ControllerError, ReaderError) as e:
                self.delivery = "not-sent" if stage == "not-sent" else "uncertain"
                raise ControllerError("input " + self.delivery + "; original retained; no automatic retry") from e

    # @beacon[
    #   id=opc-pane@confirm_preflight,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Read-only early proof: generation/epoch/prefix boundary plus NEW exact full human record and newer prompt-submit hash; no tmux ACK or automatic retry.,
    # ]
    def confirm_preflight(self, operation, text):
        raw = prose_bytes(text)
        with self._authority():
            self.refresh()
            journal = read_private(self.directory / "preflight-delivery.json")
            expected_hash = hashlib.sha256(raw).hexdigest()
            if (journal.get("operation") != operation or journal.get("generation") != self.meta["generation"] or
                    journal.get("hash") != expected_hash or self.binding != "valid"):
                raise ControllerError("original preflight operation identity unavailable")
            if journal.get("stage") == "confirmed":
                return envelope(operation=operation, delivery="confirmed", evidence=journal["evidence"])
            if journal.get("stage") != "possible-input":
                raise ControllerError("operation did not reach possible input")
            try:
                cp = self.checkpoint(journal["boundary"])
            except ReaderError as e:
                if e.status in ("indexing", "changed-index", "missing", "read-failure"):
                    return envelope(operation=operation, delivery=self.delivery, reason="native record read/index temporarily unavailable")
                self.delivery = "uncertain"
                return envelope(operation=operation, delivery="uncertain", reason="original ancestry/epoch unavailable")
            new_users = [r for r in cp["prose"] if r["kind"] == "user" and r["position"] >= journal["boundary"]["count"]]
            matches = [r for r in new_users if r["text"] == text]
            correlated = bool(self.turn and self.turn["sequence"] > journal["telemetryBoundary"] and
                              self.turn["hash"] == expected_hash)
            if len(new_users) != 1 or len(matches) != 1 or not correlated:
                return envelope(operation=operation, delivery=self.delivery, reason="NEW full record and prompt provenance not uniquely corroborated")
            evidence = {k: matches[0][k] for k in ("uuid", "hash", "offset", "position", "textHash")}
            evidence.update(fileEpoch=cp["fileEpoch"], generation=self.meta["generation"],
                            promptSequence=self.turn["sequence"], promptEntryAt=self.turn["entryAt"])
            journal.update(stage="confirmed", evidence=evidence)
            write_private(self.directory / "preflight-delivery.json", journal)
            self.delivery = "confirmed"
            return envelope(operation=operation, delivery="confirmed", evidence=evidence)


def manager_prompt(agent_path, runtime_path):
    agent = Path(agent_path).read_text(encoding="utf-8")
    agent = re.sub(r"\A\s*---\r?\n.*?\r?\n---\r?\n", "", agent, count=1, flags=re.S)
    return agent + "\n" + Path(runtime_path).read_text(encoding="utf-8")


# @beacon[
#   id=opc-pane@publish_build_qualification,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Seal completed attended N3 evidence into a private content-addressed build/Claude-major/configuration receipt; preserve original records/journals/telemetry, never manufacture a live launch capability.,
# ]
def publish_build_qualification(controller):
    proof = controller._qualification()
    if not proof or proof["scope"] != "qualified-generation":
        raise ControllerError("only verified complete N3 can seal a build receipt")
    # Keep the actually exercised values in the durable evidence, not the derived
    # non-max mechanism list returned by the capability projection.
    proof = read_private(controller.directory / "qualification.json", LAUNCH_METADATA_LIMIT)
    key = build_key(proof["source"], proof["build"], launch_configuration(controller.meta))
    write_private(controller.directory / "build-evidence.json", proof)
    write_private(controller.directory / "build.json", proof["build"])
    receipt = {"schemaVersion": 1, "key": key, "proofDirectory": str(controller.directory),
               "journalRoot": str(controller.journal_root),
               "proofHash": hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()}
    directory = PRIVATE_ROOT / "qualifications"
    if not directory.exists():
        private_directory(directory, create=True)
    path = directory / (hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest() + ".json")
    write_private(path, receipt)
    link = {"path": str(path), "hash": hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()}
    write_private(controller.directory / "build-receipt.json", link)
    return link


def telemetry_json(raw):
    # Hooks/our stream are metadata authority, unlike opaque JSONL tool payloads.
    # Duplicate fields cannot select an identity/sequence/effective value by order.
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate telemetry field")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique)


# @beacon[
#   id=opc-pane@emit_telemetry,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Native hook/statusLine helper: bounded unique-field identity/effective metadata and prompt hashes; malformed settings fail closed and absent status effort remains unknown, never credentials or full prompts.,
# ]
def emit_telemetry(directory, kind, raw, *, entry_at=None):
    directory = private_directory(directory)
    meta = read_private(directory / "launch.json", LAUNCH_METADATA_LIMIT)
    event = {"generation": meta["generation"], "kind": kind,
             "entryAt": entry_at if entry_at is not None else time.monotonic_ns(), "observedAt": time.time_ns()}
    try:
        if len(raw) > HOOK_INPUT:
            raise ValueError("hook input exceeds bound")
        value = telemetry_json(raw)
        if not isinstance(value, dict) or kind not in HOOK_KINDS:
            raise ValueError("unsupported native telemetry")
        cwd = value.get("cwd")
        if kind == "statusLine" and cwd is None and isinstance(value.get("workspace"), dict):
            cwd = value["workspace"].get("current_dir")
        event.update(session=value.get("session_id"), transcript=value.get("transcript_path"), cwd=cwd)
        if any(not isinstance(event[key], str) or len(event[key].encode()) > 4096 for key in ("session", "transcript", "cwd")):
            raise ValueError("native identity fields missing/oversize")
        if kind == "UserPromptSubmit":
            prompt = value.get("prompt")
            if not isinstance(prompt, str):
                raise ValueError("missing prompt provenance")
            event["promptHash"] = hashlib.sha256(unwrap_paste(prompt).encode()).hexdigest()
        if kind == "Stop":
            message = value.get("last_assistant_message")
            if not isinstance(message, str):
                raise ValueError("Stop lacks native turn witness")
            event["lastAssistantHash"] = hashlib.sha256(message.encode()).hexdigest()
        if kind == "Notification":
            # Which notification it is (permission_prompt, idle_prompt, ...). Absent or unfamiliar
            # stays absent, and the controller then treats it as possibly blocking, as before.
            note = value.get("notification_type")
            if isinstance(note, str) and re.fullmatch(r"[a-z_]{1,64}", note):
                event["notificationType"] = note
        model, effort = value.get("to_model") if kind == "PostModelSwitch" else value.get("model"), value.get("effort")
        if kind == "PostModelSwitch" and (not isinstance(model, str) or not model or len(model) > 256):
            raise ValueError("PostModelSwitch lacks effective model")
        if isinstance(model, dict):
            model = model.get("id")
        if isinstance(effort, dict):
            effort = effort.get("level")
        for key, scalar in (("model", model), ("effort", effort)):
            if key in value and (not isinstance(scalar, str) or not scalar or len(scalar) > 256 or
                                 (key == "effort" and scalar not in EFFORTS)):
                raise ValueError("invalid observed effective settings")
            if isinstance(scalar, str):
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
            f.flush()
            os.fsync(f.fileno())
    finally:
        os.close(fd)


PASTE_ON, PASTE_OFF = b"\x1b[?2004h", b"\x1b[?2004l"


# @beacon[
#   id=opc-pane@paste_mode_monitor,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Bracketed-paste witness: tmux pipe-pane target that follows Claude Code's raw output and records the last ESC[?2004h/l (tmux 3.4 has no format for it); Arm requires it on so a multi-line paste cannot submit line by line.,
# ]
def paste_mode_monitor(directory, stream=None):
    """tmux pipe-pane target: follow Claude Code's raw output and record whether bracketed paste is on
    (the last ESC[?2004h / ESC[?2004l seen). tmux 3.4 has no format that reports this mode, and without
    it a multi-line paste would arrive as separate Enter-terminated lines."""
    directory = private_directory(directory)
    stream = stream or sys.stdin.buffer
    read = stream.read1 if hasattr(stream, "read1") else stream.read  # read1: return what has arrived
    state, tail = None, b""
    while True:
        chunk = read(65536)
        if not chunk:
            return
        data = tail + chunk
        on, off = data.rfind(PASTE_ON), data.rfind(PASTE_OFF)
        if (on != -1 or off != -1) and (on > off) != state:
            state = on > off
            write_private(directory / "paste-mode.json", {"bracketed": state})
        tail = data[-(len(PASTE_ON) - 1):]


def bracketed_paste_on(directory):
    try:
        return read_private(Path(directory) / "paste-mode.json").get("bracketed") is True
    except (OSError, ValueError, AttributeError, ReaderError):
        return False


def native_exec(directory):
    directory = private_directory(directory)
    meta = read_private(directory / "launch.json", LAUNCH_METADATA_LIMIT)
    # Start Claude Code only once the output monitor is attached, so its paste-mode switch is seen.
    deadline = time.monotonic() + 10
    while not (directory / "pipe.json").exists():
        if time.monotonic() > deadline:
            raise ControllerError("pane output monitor not attached; native start refused")
        time.sleep(0.05)
    os.chdir(meta["cwd"])
    write_private(directory / "exec.json", {"generation": meta["generation"], "cwd": meta["cwd"],
                  "native": process_identity(os.getpid()), "executable": str(CLAUDE.resolve())})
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
#   comment=First-party managed WSL launch with owned foreground writer/private tmux and fixed execve; production adopts a matching build receipt after zero-input telemetry/MCP/process self-check and publishes the run, never inference probes or fallback shells.,
# ]
def launch_managed(args, *, coordinator=None):
    production = getattr(args, "production", False)
    if not production and (args.attended is not True or args.allow_inference is not True):
        raise ControllerError("launch requires explicit attended/inference consent")
    if production and coordinator is not None:
        raise ControllerError("production launch is not an attended qualification attempt")
    if args.effort not in EFFORTS or args.permission not in PERMISSIONS or not re.fullmatch(r"claude-[a-z0-9-]{1,80}", args.model):
        raise ControllerError("invalid explicit model/effort/permission")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args.run_name):
        raise ControllerError("invalid run name")
    session = str(uuid.UUID(args.resume)) if args.resume else str(uuid.uuid4())
    production_source = qualification_source() if production else None
    production_build = qualification_build() if production else None
    receipt_path = matching_build_receipt(production_source, production_build,
        {"model": args.model, "permission": args.permission, "cwd": args.cwd, "root": args.root}) if production else None
    if production:
        ClaudeController._verified_build_receipt(receipt_path)  # --effort max is session-only, like every level
    auth = json.loads(fixed_run([str(CLAUDE), "auth", "status"]).stdout)
    # Native 2.1.296 reports Dan's retained Max login as claude.ai, not
    # OpenCode's OAuth spelling. Provider and login method are independent;
    # a logged-in Console/API/cloud route is not subscription authorization.
    if (not isinstance(auth, dict) or auth.get("loggedIn") is not True or
            auth.get("authMethod") not in ("claude.ai", "oauth", "claudeai") or
            auth.get("apiProvider") != "firstParty"):
        raise ControllerError("official subscription login required; no API substitute")
    help_text = fixed_run([str(CLAUDE), "--help"]).stdout.decode()
    version_text = fixed_run([str(CLAUDE), "--version"]).stdout.decode().strip()
    version = re.match(r"([0-9]+\.[0-9]+\.[0-9]+)\b", version_text)
    if not version:
        raise ControllerError("native version unavailable")
    if "--append-system-prompt " not in help_text and "--append-system-prompt <" not in help_text:
        raise ControllerError("supported native append prompt mechanism unavailable; prompt not omitted")
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not claude_trusts(args.cwd) and interactive:
        print("Claude Code has not trusted " + str(args.cwd) + " yet; it will ask, and the question will appear here.",
              flush=True)
    elif not claude_trusts(args.cwd):
        raise QualificationMismatch(
            "Claude Code has not trusted " + str(args.cwd) + " yet, so it would stop at its trust question. Once, in a WSL "
            "terminal: cd " + shlex.quote(str(args.cwd)) + " && " + shlex.quote(str(CLAUDE)) + " ; choose 'Yes, I trust this "
            "folder' (and 'Not now' if it offers the fullscreen renderer), then type /exit. No prompt is sent. Then run this again.")
    directory = private_directory(args.state_dir, create=True)
    cwd = str(Path(args.cwd).resolve(strict=True))
    root = str(Path(args.root).resolve())
    writer = WriterLock(root, session)
    writers = {session: writer}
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
        write_private(directory / "settings.json", launch_settings(directory))
        argv = [str(CLAUDE), "--resume" if args.resume else "--session-id", session,
                "--name", args.run_name, "--model", args.model, "--effort", args.effort,
                "--permission-mode", args.permission, "--append-system-prompt", prompt,
                "--mcp-config", str(directory / "mcp.json"), "--strict-mcp-config", "--settings", str(directory / "settings.json")]
        meta = {"schemaVersion": 1, "generation": secrets.token_urlsafe(24), "session": session,
                "root": root, "cwd": cwd, "model": args.model, "effort": args.effort, "permission": args.permission,
                 "socket": socket_path(directory), "argv": argv, "remoteControl": False,
                 "cliVersion": version[1],
                 "production": production, "supervisor": process_identity(os.getpid()),
                 "resumePromptSnapshot": "unverified" if args.resume else "fresh-session"}
        if len(json.dumps(meta, ensure_ascii=False).encode()) > LAUNCH_METADATA_LIMIT:
            raise ControllerError("launch-local Manager prompt/metadata exceeds bounded argv mechanism; not omitted")
        write_private(directory / "launch.json", meta)
        write_private(directory / "writer.json", {"generation": meta["generation"], "supervisor": meta["supervisor"], "sessions": list(writers)})
        launch = ["tmux", "-S", meta["socket"], "-f", "/dev/null", "new-session", "-d", "-s", args.run_name,
                  "-c", cwd, "-P", "-F", "#{pane_id}\t#{pane_pid}\t#{pid}",
                  sys.executable, str(Path(__file__).resolve()), "native-exec", "--state-dir", str(directory)]
        pane, pid, server = fixed_run(launch).stdout.decode().strip().split("\t")
        started = True
        meta.update(pane=pane, native=process_identity(pid), server=process_identity(server))
        if not re.fullmatch(r"%[0-9]+", pane) or not meta["native"] or not meta["server"]:
            raise ControllerError("launch process identities unavailable")
        write_private(directory / "launch.json", meta)
        fixed_run(["tmux", "-S", meta["socket"], "pipe-pane", "-O", "-t", pane, shlex.join(
            [sys.executable, str(Path(__file__).resolve()), "paste-mode", "--state-dir", str(directory)])])
        write_private(directory / "pipe.json", {"generation": meta["generation"]})  # native_exec waits for this
        fixed_run(["tmux", "-S", meta["socket"], "set-option", "-g", "remain-on-exit", "on"])
        # A watcher rarely in tmux forgets how to leave: say it in the window's own bottom bar.
        fixed_run(["tmux", "-S", meta["socket"], "set-option", "-g", "status-right", " " + terminal.LEAVE_TMUX + " "])
        fixed_run(["tmux", "-S", meta["socket"], "set-option", "-g", "status-right-length", "60"])
        print(json.dumps({"stateDir": str(directory), "session": session, "generation": meta["generation"],
                          "observe": ["tmux", "-S", meta["socket"], "attach-session", "-r"],
                          "status": "starting-unqualified"}), flush=True)
        if interactive:
            print("\nOptional: watch Claude Code live in a second WSL terminal (read-only):\n"
                  "    tmux -S " + meta["socket"] + " attach-session -r\n"
                  "To LEAVE that window: press Ctrl+B, let go, then press D. (Its bottom bar says so too.)\n"
                  "You don't need it: every step below shows Claude Code's screen here.\n", flush=True)
            if not terminal.relay_startup_dialogs(meta, directory):
                print("Claude Code started without asking any startup question.", flush=True)
        result = None
        controller = ClaudeController(directory) if production or coordinator is not None else None
        if production:
            receipt, _ = controller._verified_build_receipt(receipt_path)
            if production_build["version"] != version_text:
                raise QualificationMismatch("Claude Code changed during launch; launch again without re-qualifying the same major")
            write_private(directory / "build.json", production_build)
            write_private(directory / "build-receipt.json", {"path": str(receipt_path),
                "hash": hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()})
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                state = controller.state()
                if state["capabilities"]["productionQualified"]:
                    publish_production_run(controller)
                    print(json.dumps({"productionRun": str(directory), "session": controller.session,
                                      "cliVersion": version[1], "status": "qualified-build; zero-inference self-check passed",
                                      "pane": "next status read adopts this run; select current conversation once"}), flush=True)
                    break
                if state["binding"] == "invalid":
                    raise ControllerError("production native identity/telemetry self-check failed")
                time.sleep(0.2)
            else:
                raise QualificationMismatch("Production self-check did not receive correlated SessionStart/statusLine and owned input. "
                                            "Check the official terminal for login/trust/permissions; no prompt was sent, no approval was answered.")
        if coordinator is not None:
            result = coordinator(controller)
            if not getattr(args, "continue_production", False):
                return result
            # Retention is NOT a qualification flag. Only a complete still-live
            # final proof and the coordinator's explicit attended handoff survive.
            if (not result.get("productionContinuation") or not controller._browser_qualified() or
                    controller.qualification_attempt is not None):
                raise ControllerError("qualified production continuation unavailable")
            publish_production_run(controller)
            print(json.dumps({"retainedRun": str(directory), "status": "qualified build sealed; released/disarmed; pane adopts on status read",
                              "controllerRunVariable": "CLAUDE_CONTROLLER_RUN"}), flush=True)
        # Foreground supervisor holds the writer lock for the native pane lifetime.
        while process_identity(pid) == meta["native"]:
            if controller is not None and (directory / "build-receipt.json").exists():
                controller.state()  # GET-equivalent only; no input/inference
                if controller.session not in writers and controller.binding != "invalid":
                    writers[controller.session] = WriterLock(root, controller.session)
                    write_private(directory / "writer.json", {"generation": meta["generation"], "supervisor": meta["supervisor"], "sessions": list(writers)})
            time.sleep(0.5)
        return result
    finally:
        if started:
            try:
                if process_identity(server) == tuple(meta.get("server") or ()):
                    fixed_run(["tmux", "-S", meta["socket"], "kill-server"])
            except (OSError, subprocess.SubprocessError):
                pass
        (directory / "mcp.json").unlink(missing_ok=True)
        for held_writer in writers.values():
            held_writer.close()


# @beacon[
#   id=opc-pane@PreflightCoordinator,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Bounded attended early checkpoint on the one controller/reader: <=3 small prompts, NEW exact acceptance, native system ping, fresh session-only picker/effective/owner/exit evidence; unobserved cases never PASS.,
# ]
class PreflightCoordinator:
    PROMPT_LIMIT = 2048
    PROMPT_COUNT = 3
    WAIT_SECONDS = 90

    def __init__(self, controller, *, ask=None, clock=time.monotonic, sleep=time.sleep):
        self.controller = controller
        self.ask = ask or self._ask
        self.clock, self.sleep = clock, sleep
        self.prompts = 0
        self.evidence = {"schemaVersion": 1, "N0": "PASS", "N1": "NOT RUN", "N2": "NOT RUN",
                         "generation": controller.meta["generation"], "session": controller.meta["session"],
                         "cliVersion": controller.meta.get("cliVersion"), "prompts": [],
                         "nativeInput": False, "directControls": "unqualified; no persistent-default consent",
                         "modalBoundary": "unproven; arm/Stop is not atomic modal detection"}

    def _ask(self, instruction, assertion):
        """One attended step in ONE terminal: Claude Code's current screen (cursor and dim placeholder
        shown), the instruction, then the exact assertion, 'decline', or keys relayed to Claude Code."""
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ControllerError("actual attended terminal required; stdin flags are not an empty-prompt assertion")
        return terminal.attended_ask(self.controller.meta, instruction, assertion)

    def save(self):
        write_private(self.controller.directory / "preflight-evidence.json", self.evidence)

    def wait(self, predicate):
        deadline = self.clock() + self.WAIT_SECONDS
        while self.clock() < deadline:
            result = predicate()
            if result:
                return result
            self.sleep(0.2)
        raise ControllerError("bounded native evidence deadline; preserve original, no retry")

    def send_probe(self, text):
        c = self.controller
        if self.prompts >= self.PROMPT_COUNT or len(prose_bytes(text)) > self.PROMPT_LIMIT or "128 tokens" not in text:
            raise ControllerError("native smoke cost bound exceeded")
        assertion = "EMPTY " + c.meta["session"]
        if not self.ask("BEFORE TEST PROMPT " + str(self.prompts + 1) + " (of at most " + str(self.PROMPT_COUNT) + "): the test "
                        "is about to type one small prompt into Claude Code. Is its prompt still EMPTY, with no dialog or "
                        "menu open? (Asked again before each test prompt; it covers that one prompt, not unattended "
                        "safety.)", assertion):
            raise ControllerError("owner did not assert this operation's empty prompt")
        c.own(attended=True)
        c.arm(text, attended=True, normal_empty_prompt=True)
        # Count possible input before attempting transport. Never automatic retry,
        # including if a paste timeout leaves acceptance unknown.
        self.prompts += 1
        sent = c.transport(text)
        receipt = {"operation": sent["operation"], "hash": sent["hash"], "delivery": "pending"}
        self.evidence["prompts"].append(receipt)
        self.save()
        def confirmed():
            result = c.confirm_preflight(sent["operation"], text)
            receipt["delivery"] = result["delivery"]
            if result["delivery"] == "uncertain":
                raise ControllerError("native record identity became uncertain; no repeat")
            return result if result["delivery"] == "confirmed" else None
        result = self.wait(confirmed)
        receipt.update(evidence=result["evidence"], delivery="confirmed")
        self.save()
        return result

    def wait_idle(self):
        def idle():
            state = self.controller.state()
            if state["activity"] in ("permission", "dialog"):
                self.controller.release()
                if not self.ask("Input RELEASED. Resolve the OWNED probe's official terminal permission/dialog; "
                                "detach writable clients afterward. No automatic approval or repeat.",
                                "APPROVED " + self.controller.meta["session"]):
                    raise ControllerError("native approval requires actual attendee")
                self.controller.own(attended=True)
                # A human's word cannot turn unknown/permission into readiness;
                # require fresh native activity and the original correlated Stop.
                return None
            return state if state["activity"] == "idle-candidate" else None
        self.wait(idle)
        # Claude Code writes a statusLine a few hundred ms after Stop, and every hook voids an Arm. Let
        # that trailing burst land (a quiet second, still idle) before the next step arms.
        def settled():
            before = self.controller.seq
            self.sleep(1.0)
            state = self.controller.state()
            return state if state["activity"] == "idle-candidate" and self.controller.seq == before else None
        return self.wait(settled)

    def exit_proof(self):
        c = self.controller
        c.release()
        pidfd = os.pidfd_open(c.meta["native"][0])
        try:
            if process_identity(c.meta["native"][0]) != tuple(c.meta["native"]):
                raise ControllerError("owned native process changed before exit test")
            signal.pidfd_send_signal(pidfd, signal.SIGTERM)  # cannot signal a reused PID
        finally:
            os.close(pidfd)
        self.wait(lambda: process_identity(c.meta["native"][0]) != tuple(c.meta["native"]))
        line = c.tmux("display-message", "-p", "-t", c.meta["pane"], "#{pane_id}\t#{pane_dead}").stdout.decode().strip()
        if line != c.meta["pane"] + "\t1":
            raise ControllerError("dead pane/no-fallback-shell proof unavailable")
        c._invalidate("owned native exited", "dead")
        self.evidence["noShellExit"] = "PASS; owned pane dead"
        self.evidence["exitBinding"] = c._qualification_binding()

    @staticmethod
    def workflowy_probe(checkpoint):
        pairs = [call for call in checkpoint["calls"] if call["name"] == "mcp__workflowy__system" and
                 call.get("verb") == "ping" and call.get("emptyParams") is True and
                 call["status"] == "stored" and call["resultUuid"]]
        if not pairs:
            raise ControllerError("actual native system ping/tool-result envelope missing")
        return pairs

    def observe_picker(self, effort, watermark):
        def current():
            state = self.controller.state()
            return state if (state["binding"] == "valid" and state["evidenceSequence"] > watermark and
                             state["effective"] == {"model": self.controller.meta["model"], "effort": effort}) else None
        return self.wait(current)

    def run(self, *, phase="N1-N2", control_model=None, control_effort=None, source=None, build=None, exit_witness=None,
            continue_production=False):
        c = self.controller
        if source is not None:
            self.evidence.update(source=source, build=build)
        try:
            if not self.ask("Claude Code is running; its screen is shown above at every step, and keys you type here "
                            "go to it. Never use an existing tmux/Claude session.", "ATTENDED " + c.meta["session"]):
                raise ControllerError("native attendance not established")
            state = self.wait(lambda: (s if s["binding"] == "valid" else None) if (s := c.state()) else None)
            if state["activity"] != "starting":
                raise ControllerError("fresh native startup activity not quiescent")
            if not self.ask("STARTUP CHECK: Claude Code has started. Is it at a normal EMPTY prompt, with no question "
                            "or dialog left from startup?", "EMPTY " + c.meta["session"]):
                raise ControllerError("fresh normal prompt not observed")
            c.initial_candidate(attended=True, normal_empty_prompt=True)
            prompt = ("Bounded WSL Manager identity probe. Use native mcp__workflowy__system with "
                      'the exact input {"verb":"ping","params":{}} '
                      "(read-only, no outline mutation). Then identify the WSL Manager runtime in at most 128 tokens.\n"
                      "Literal Unicode/metacharacters (do not execute): 🌈 café '$;`'\n\nTail: U1-PROBE-END")
            self.send_probe(prompt)
            # Busy evidence is read-only, no extra input is bought to chase timing.
            state = c.state()
            if state["activity"] == "busy":
                try:
                    c.arm("unsent busy boundary", attended=True, normal_empty_prompt=True)
                except ControllerError:
                    self.evidence["busyRefusal"] = "PASS; observed native busy, no input"
                else:
                    raise ControllerError("known native busy did not refuse")
            else:
                self.evidence["busyRefusal"] = "NOT RUN; busy window not observed"
            self.wait_idle()
            cp = c.checkpoint()
            workflowy = self.workflowy_probe(cp)
            self.evidence["workflowyPair"] = workflowy
            effective = c.state()["effective"]
            self.evidence["effective"] = effective
            if effective != {"model": c.meta["model"], "effort": c.meta["effort"]}:
                raise ControllerError("requested model/effort not observed effective")
            fixture = c.reader.native_fixture(c.identity, c.meta["session"])
            write_private(c.directory / "native-sanitized-fixture.json", fixture)
            self.evidence["fixture"] = {"path": "native-sanitized-fixture.json", "sourceHash": fixture["sourceHash"],
                                        "origin": fixture["origin"], "limitations": fixture["limitations"]}
            self.evidence["N1"] = "PASS; candidate version/identity, NEW full record, Workflowy pair and effective startup flags"
            if phase == "N3":
                return self.run_n3(source, build, cp, control_model, control_effort, exit_witness,
                                   continue_production=continue_production)
            # Deliberate after-arm release invalidates the immutable operation;
            # do NOT send /model or /effort without persistent-default consent.
            unsent = "Unsent ownership probe. Reply in at most 128 tokens."
            c.arm(unsent, attended=True, normal_empty_prompt=True)
            c.release()
            # The official picker, if it offers SESSION-ONLY effort, is a
            # different path from unconsented persistent direct commands. No
            # automatic keys, fallback slash text or restored-default guess.
            effort = "high" if c.meta["effort"] != "high" else "medium"
            watermark = c.state()["evidenceSequence"]
            if not self.ask("SESSION-ONLY EFFORT CHANGE (input is released to you): change Claude Code's effort to " + effort +
                             " for THIS SESSION ONLY, using its model picker. Enter these one at a time: `/model`, then `enter` "
                             "(the picker opens); then your left or right arrow key until the picker reads '" + effort.capitalize() +
                             " effort'; then `s` (s = use this session only; Enter would save it as your default). Claude Code then says '... for "
                             "this session only with " + effort + " effort' and returns to an empty prompt. Do not type "
                             "`/effort " + effort + "` or `/model <name>`: those save defaults. If no session-only choice is "
                             "offered, decline. Type the line below only after Claude Code shows the change.",
                             "SESSION-ONLY " + effort + " " + c.meta["session"]):
                raise ControllerError("terminal approval/release boundary not observed")
            picker = self.observe_picker(effort, watermark)
            self.evidence["sessionOnlyPicker"] = {"status": "observed", "effective": picker["effective"],
                                                   "evidenceSequence": picker["evidenceSequence"], "afterSequence": watermark,
                                                   "directControlsQualified": False}
            try:
                c.transport(unsent)
            except ControllerError:
                self.evidence["releaseDisarm"] = "PASS; stale one-shot consumed without input"
            else:
                raise ControllerError("released old arm injected input")
            self.send_probe("Small rearm probe after explicit release. Reply 'rearm observed' in at most 128 tokens.")
            self.wait_idle()
            self.exit_proof()
            # Picker evidence does not qualify the direct-control path. The
            # direct-control path and same-process spontaneous modal remain
            # unqualified unless actually tested with separately granted consent.
            self.evidence["N2"] = "BLOCKED; acceptance/release/rearm/exit recorded, spontaneous-modal/direct-control qualification unproven"
        except (ControllerError, ReaderError, OSError, subprocess.SubprocessError):
            if self.evidence["N1"] == "NOT RUN":
                self.evidence["N1"] = "BLOCKED; inspect owned terminal/identity/tool evidence"
            self.evidence["N2"] = "BLOCKED; missing native evidence; no automatic retry"
            self.evidence["delivery"] = c.delivery
            c.release()
            raise
        finally:
            self.save()
        return self.evidence

    # @beacon[
    #   id=opc-pane@run_n3,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Attended N3 seals durable build-level qualification from real records/modal and consented browser receipts; default smoke exits, optional continuation retains/publishes the live conversation released and disarmed.,
    # ]
    def run_n3(self, source, build, native_boundary, model, effort, exit_witness, *, continue_production=False):
        c = self.controller
        self.evidence["N3"] = "NOT RUN"
        if not str(self.evidence.get("busyRefusal", "")).startswith("PASS;"):
            raise ControllerError("actual busy refusal window unobserved; N2 input qualification withheld")
        # Test the real after-arm detection path WITHOUT pasting a modal approval.
        unsent = "Unsent N2 modal boundary. Reply in at most 128 tokens."
        before = c.revision
        before_sequence = c.seq
        c.arm(unsent, attended=True, normal_empty_prompt=True)
        if not self.ask("MODAL TEST: the cockpit now holds its own test prompt armed but UNSENT (it must stay unsent). Make "
                        "Claude Code show a real permission dialog with this harmless request. Enter the word type, a space, "
                        "then the request, all on one line: `type Use your Write tool to create the file "
                        ".claude/qualification-modal-test.txt containing the single word test. Do not ask me first.` "
                        "Then `enter`. Wait until the screen shows 'Do you want to create qualification-modal-test.txt?' "
                        "with 1. Yes / 2. ... / 3. No. Do NOT answer it yet. (Writing inside .claude always asks, whatever the "
                        "allow-list.) Decline if no dialog appears; no mock or timeout counts.", "MODAL " + c.meta["session"]):
            raise ControllerError("actual after-arm modal boundary unobserved")
        modal = c.state()
        if modal["activity"] not in ("permission", "dialog", "unknown") or modal["activityRevision"] <= before:
            raise ControllerError("after-arm native modal not detected; N2 fails, Conductor/Dan decision required")
        try:
            c.transport(unsent)
        except ControllerError:
            pass
        else:
            raise ControllerError("after-arm modal failed to consume/refuse input")
        c.release()
        if not self.ask("BOUNDARY: the cockpit refused to send into the dialog, as it must. Now deny the dialog: `3` (No) "
                        "or `esc`, never 1 or 2. Wait until Claude Code is back at a normal EMPTY prompt (it may say the "
                        "write was declined). This confirms attended handling excludes accidental approvals; it is NOT "
                        "unattended readiness.", "BOUNDARY " + c.meta["session"]):
            raise ControllerError("attended modal operating boundary not established")
        self.wait_idle()  # human assertion never overrides missing/unknown telemetry
        c.own(attended=True)
        self.evidence["N2"] = "PASS; observed after-arm modal invalidation and attended release/revalidation; no unattended claim"
        c.reader.qualify_native_source(native_boundary, c.meta["cliVersion"])
        sid = next(sid for sid, config in c.reader.stores.items() if config.get("native") and
                   config["root"] in Path(c.identity).resolve().parents)
        index = c.reader._index(sid, Path(c.identity))
        session_ref = c.reader._ref("session", (sid, index.path))
        events = c.reader.events(sessionRef=session_ref, scopeRef=c.reader._scope_ref(index, "main"))
        boundary = c.reader.operation_checkpoint(events["targetRef"], c.identity, c.meta["session"])
        n1_record = self.evidence["prompts"][0]["evidence"]
        gates = {"N1": {"record": n1_record, "promptSequence": n1_record["promptSequence"],
                        "workflowyPair": self.evidence["workflowyPair"], "effective": self.evidence["effective"]},
                 "N2": {"modalBefore": before, "modalAfter": modal["activityRevision"], "staleArmRefused": True,
                        "busyRefusal": True,
                        "attendedBoundary": "normal-empty-prompt; detected modal invalidates; no unattended claim"},
                 "N3": "IN PROGRESS; isolated attended test only"}
        proof = {"schemaVersion": 1, "scope": "isolated-N3-attempt", "binding": c._qualification_binding(),
                 "source": source, "build": build, "boundary": boundary, "gates": gates,
                 "controls": {"model": [model], "effort": [effort]}, "maxPersistence": None,
                 "exitWitness": exit_witness,
                 "telemetry": qualification_telemetry(c, n1_record["promptSequence"], modal["evidenceSequence"], before_sequence)}
        if not self.ask("N3 DIRECT controls may save the USER model default and PER-MODEL effort default. "
                        "Only " + model + " / " + effort + " will be tested; no hidden rollback or picker substitution. "
                        "This consent is separate from launch; each browser operation also requires consent.",
                        "PERSIST " + c.meta["session"]):
            raise ControllerError("direct persistence consent absent; zero control input")
        c.qualification_attempt = proof
        self.evidence.update(source=source, build=build, qualificationScope=proof["scope"],
                             persistenceConsent="explicit attended PERSIST assertion plus per-operation browser consent")
        self.save()
        started = time.time()
        try:
            if not c._browser_qualified():
                raise ControllerError("proof-bound isolated N3 capability unavailable")
            with self.cockpit() as origin:
                print(json.dumps({"isolatedN3": origin, "history": origin + "/sessions", "session": c.meta["session"],
                                  "status": "isolated-test-only; no live deployment", "costBound": "two <=2KiB browser prompts; <=128-token requested replies"}), flush=True)
                records = []
                for kind, instruction in (
                        ("send", "FIRST BROWSER SEND. Scroll up to the line that starts {\"isolatedN3\": it gives this "
                         "test's private pane address (http://127.0.0.1: and a port). Open that address in Chrome FIRST: it "
                         "is the editor, and the history page can only hand things to an open editor. Then open the same "
                         "address with /sessions on the end in a second tab: the history. In the history, click this test's "
                         "session, then `Use for Refine / Send target`. Still in the history, click the Workflowy ping "
                         "(mcp__workflowy__system): its full input and output appear in the editor's Tool inspector; look at "
                         "them and leave it open. In the editor, type or dictate a short prompt of two or three lines with at "
                         "least one non-ASCII character (an accent or an emoji), ending with exactly `Reply in at most 128 "
                         "tokens.` Refine is optional. Press the ordinary Send ONCE: with a Claude target it is the protected "
                         "Claude Send, the same as `Arm & Send this one draft`. Answer OK to its question. Do not touch the "
                         "box while it is in flight. You should see Claude Code answer, the box clear only once the delivery "
                         "shows confirmed, and `↩ last sent` bring your text back. Type the line below once you have seen that."),
                        ("send", "SECOND BROWSER SEND. Keep the tool call open in the editor's Tool inspector (a large one "
                         "if the history has one; the ping is fine): it must stay open, untouched by the Send. Type a new "
                         "short prompt ending with exactly `Reply in at most 128 tokens.` and press Send ONCE. You should "
                         "see Claude Code receive it in this same session and the delivery show confirmed. Optional, no "
                         "rush: confirmation takes only a few seconds, so if you happen to change the text in the box "
                         "before it confirms, your edited text should STAY in the box. The automated tests already cover "
                         "that case, so it is fine to skip it."),
                        ("model", "MODEL CONTROL from the browser. In the editor, open `Claude native input`. Under "
                         "Native model / effort, choose " + model + " in Request native model, tick the consent box (this "
                         "may save your default model in Claude Code), and press `Arm one /model request` just once. Claude "
                         "Code will then most likely ask, on its own screen, 'This conversation is cached for the current "
                         "model. Switching to ...' with `1. Yes, switch`. The cockpit cannot see that question: answer it "
                         "here by typing `1` as your next line (and `enter` if the question is still showing after the "
                         "screen refreshes). "
                         "You should then see Effective observed show " + model + " and the control line say applied. For "
                         "any other question or dialog, press `Release input for terminal approval` and tell the Manager. "
                         "Never press Arm a second time."),
                        ("effort", "EFFORT CONTROL from the browser. Same section: choose " + effort + " in Request native "
                         "effort, tick the consent box (this may save the default effort for this model), and press `Arm "
                         "one /effort request` just once. You should see Effective observed show " + effort + " and the control "
                         "line say applied, with the default effect stated. Do not use the terminal's /model picker instead, "
                         "and never press Arm a second time.")):
                    if not self.ask(instruction, "OBSERVE " + kind.upper() + " " + c.meta["session"]):
                        raise ControllerError("integrated native/browser observation incomplete")
                    receipt = self.wait(lambda: self.n3_receipt(kind, started, {r["operationId"] for r in records}))
                    records.append(receipt)
                    self.evidence["N3Operations"] = [{k: r[k] for k in ("operationId", "kind", "hash", "state", "evidence")}
                                                     for r in records]
                    self.evidence["defaultEffects"] = [r["persistence"] for r in records if r["kind"] != "send"]
                    self.save()  # partial accepted/default effects survive a later blocked step
                    self.wait_idle()
                if not self.ask("LAST CHECK, by eye, in the editor. The context `view` shows exactly the text you sent. "
                                "Refine works on its own (try it on any text; it never sends). The history works, and the "
                                "Tool inspector's Copy and size work for the call you kept open. After the unchanged first "
                                "Send the box cleared (and if you edited during the second Send, your edit stayed). Release and Arm "
                                "behaved as described. Requested and Effective model and effort are shown separately. "
                                "This checks the isolated test cockpit only, not daily use with dictation.",
                                "COCKPIT " + c.meta["session"]):
                    raise ControllerError("integrated cockpit outcomes unobserved")
            # Close the isolated listener BEFORE changing its bounded attempt to
            # a final proof or waiting for CONTINUE. That wait must not expose an
            # unbounded production capability through the smoke HTTP funnel.
            c.qualification_attempt = None
            c.disarm_browser()
            c.release()
            summaries = [{k: r[k] for k in ("operationId", "hash", "state", "evidence")} for r in records]
            gates["N3"] = {"deliveries": summaries[:2], "controls": summaries[2:],
                           "cockpit": "observed context/refine/history/held-inspector/unchanged-and-retained-draft"}
            proof["scope"] = "qualified-generation"
            # Seal ALL observed bytes/records, including the four N3 operations,
            # not merely the early N1 prefix. Browser refs remain cache-local.
            proof["boundary"] = c.reader.operation_checkpoint(boundary["targetRef"], c.identity, c.meta["session"])
            write_private(c.directory / "qualification.json", proof)
            if not c._browser_qualified():
                raise ControllerError("final native proof verification failed; input held")
            self.evidence.update(N3="PASS; actual browser delivery/control receipts plus attended cockpit observations",
                                 qualificationScope=proof["scope"], qualification=proof,
                                 defaultEffects=[r["persistence"] for r in records[2:]])
            self.save()
            publish_build_qualification(c)
            if continue_production:
                if not self.ask("The build proof is sealed for future launches. Retain this qualified conversation now. "
                                "The foreground supervisor must remain running for this process. "
                                "Input is RELEASED/disarmed; reselect and attend each production operation.",
                                "CONTINUE " + c.meta["session"]):
                    raise ControllerError("production continuation not explicitly attended")
                self.evidence["productionContinuation"] = True
                self.evidence["qualificationAfterExit"] = "build receipt durable; foreground writer supervisor retained"
            else:
                # Default bounded smoke cleanup remains unchanged.
                self.exit_proof()
                self.evidence["nativeInput"] = False
                self.evidence["qualificationAfterExit"] = "original pane dead; build receipt durable for zero-inference production adoption"
        except (ControllerError, ReaderError, OSError, subprocess.SubprocessError):
            self.evidence["N3"] = "BLOCKED; retain operations/default effects; no retry or narrowed completion"
            (c.directory / "qualification.json").unlink(missing_ok=True)
            raise
        finally:
            c.qualification_attempt = None
            c.disarm_browser()
            c.release()
            self.save()
        return self.evidence

    def n3_receipt(self, kind, started, seen):
        c = self.controller
        c.state()  # real receipt reconciliation, not request echo
        paths = list(c.journal_root.glob("*.json")) if c.journal_root.exists() else []
        if len(paths) > 256:
            raise ControllerError("bounded isolated receipt inventory exceeded")
        found = []
        for path in paths:
            if path.name == "active.json":
                continue
            record = c._read_operation(path)
            if (record["generation"] == c.meta["generation"] and record["createdAt"] >= started and
                    record["operationId"] not in seen and record["kind"] == kind):
                found.append(record)
        if len(found) > 1:
            raise ControllerError("ambiguous integrated native attempt; no repeated input")
        if not found:
            return None
        record = found[0]
        if record["state"] in ("uncertain", "blocked", "error", "not-sent", "fallback"):
            raise ControllerError("native integrated attempt unresolved/unsupported; inspect, never repeat")
        return record if record["state"] == ("confirmed" if kind == "send" else "applied") else None

    @contextmanager
    def cockpit(self):
        # Same production Handler/assets/controller, fresh ephemeral listener and
        # fresh human browser profile only. Never 9911/9899, never the used cockpit.
        # Do not import an unrelated configured live controller from the caller's
        # environment. Only the explicitly owned controller is attached below.
        prior_run = os.environ.pop("CLAUDE_CONTROLLER_RUN", None)
        try:
            import server
        finally:
            if prior_run is not None:
                os.environ["CLAUDE_CONTROLLER_RUN"] = prior_run
        from http.server import ThreadingHTTPServer
        old_reader, old_controller, old_mailbox = server._claude_reader, server._claude_controller, server._tools
        previous_scope = self.controller.reader.restrict_owned_scope(self.controller.identity, self.controller.meta["session"])
        http, thread = None, None
        try:
            server._claude_reader, server._claude_controller = self.controller.reader, self.controller
            server._tools = server.ToolMailbox()
            http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            http.nativeQualificationOnly = True  # restriction, NEVER an input capability
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            yield "http://127.0.0.1:" + str(http.server_address[1])
        finally:
            if thread is not None:
                http.shutdown(); thread.join(timeout=5)
            if http is not None:
                http.server_close()
            with self.controller.reader.lock:
                self.controller.reader.owned_scope = previous_scope
            server._claude_reader, server._claude_controller, server._tools = old_reader, old_controller, old_mailbox


def preflight(args):
    if (not sys.stdin.isatty() or not sys.stdout.isatty() or args.resume or
            getattr(args, "attended", False) is not True or getattr(args, "allow_inference", False) is not True):
        raise ControllerError("fresh actual attended terminal required for native preflight")
    phase = getattr(args, "phase", "N1-N2")
    if getattr(args, "continue_production", False) and phase != "N3":
        raise ControllerError("production continuation requires complete attended N3")
    model, effort = getattr(args, "control_model", None), getattr(args, "control_effort", None)
    if phase == "N3" and (not getattr(args, "persistence_consent", False) or model not in MODEL_IDS or
                          effort not in EFFORTS - {"max"}):
        raise ControllerError("N3 requires explicit direct-control persistence consent and small model/non-max effort choices")
    if phase == "N3" and (model == args.model or effort == args.effort):
        # Claude Code 2.1.296 reports nothing (no PostModelSwitch, no effort change) for a switch
        # to the value already in effect, so the control could never be observed as applied.
        raise ControllerError("--control-model and --control-effort must differ from --model and --effort: "
                              "an unchanged value produces no native evidence of the switch")
    source, build = qualification_source(), qualification_build()
    exit_witness = qualification_exit(getattr(args, "exit_proof", ""), source, build) if phase == "N3" else None
    return launch_managed(args, coordinator=lambda c: PreflightCoordinator(c).run(
        phase=phase, control_model=model, control_effort=effort, source=source, build=build, exit_witness=exit_witness,
        continue_production=getattr(args, "continue_production", False)))


def qualify_build(args):
    """One explicit attended command: bounded N1–N2 exit, then bounded N3 seal."""
    from argparse import Namespace
    if args.resume or args.exit_proof or args.continue_production:
        raise ControllerError("--qualify-build owns two fresh bounded runs; no resume/exit-proof/continuation override")
    if args.control_model == args.model or args.control_effort == args.effort:
        raise ControllerError("--control-model and --control-effort must differ from --model and --effort: "
                              "an unchanged value produces no native evidence of the switch")
    first = Namespace(**vars(args))
    first.phase, first.continue_production = "N1-N2", False
    first.run_name = args.run_name + "-exit"
    first.state_dir = str(Path(args.state_dir).with_name(Path(args.state_dir).name + "-exit"))
    preflight(first)
    second = Namespace(**vars(args))
    second.phase, second.exit_proof = "N3", first.state_dir
    return preflight(second)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    for name in ("launch", "preflight"):
        launch = sub.add_parser(name)
        launch.add_argument("--attended", action="store_true")
        launch.add_argument("--allow-inference", action="store_true")
        launch.add_argument("--model", default="claude-opus-5-5")
        launch.add_argument("--effort", default="xhigh")
        launch.add_argument("--cwd", default=str(SECONDARY))
        launch.add_argument("--run-name")
        launch.add_argument("--state-dir")
        launch.add_argument("--permission", choices=sorted(PERMISSIONS), default="default")
        launch.add_argument("--root", default="/home/daniel347x/.claude/projects")
        launch.add_argument("--resume")
        if name == "launch":
            launch.add_argument("--production", action="store_true",
                                help="adopt an attended build receipt after a zero-input/zero-inference launch self-check")
        if name == "preflight":
            launch.add_argument("--qualify-build", action="store_true", help="one attended command runs bounded N1–N2 then N3 and seals the build receipt")
            launch.add_argument("--phase", choices=("N1-N2", "N3"), default="N1-N2")
            launch.add_argument("--persistence-consent", action="store_true")
            launch.add_argument("--control-model", choices=sorted(MODEL_IDS))
            launch.add_argument("--control-effort", choices=sorted(EFFORTS - {"max"}))
            launch.add_argument("--exit-proof", help="prior granted private N1/N2 run with exact-source/build no-shell exit receipt")
            launch.add_argument("--continue-production", action="store_true",
                                help="after complete attended N3, retain and publish this live conversation; the build receipt also covers future production launches")
    for name in ("native-exec", "telemetry", "state", "paste-mode"):
        p = sub.add_parser(name)
        p.add_argument("--state-dir", required=True)
        if name == "telemetry":
            p.add_argument("--kind", required=True)
    args = parser.parse_args(argv)
    if args.operation in ("launch", "preflight"):
        args.run_name = args.run_name or ("Manager-" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3))
        args.state_dir = args.state_dir or str(PRIVATE_ROOT / args.run_name)
    try:
        if args.operation == "launch":
            launch_managed(args)
        elif args.operation == "preflight":
            qualify_build(args) if args.qualify_build else preflight(args)
        elif args.operation == "native-exec":
            native_exec(args.state_dir)
        elif args.operation == "paste-mode":
            paste_mode_monitor(args.state_dir)
        elif args.operation == "telemetry":
            entry = time.monotonic_ns()  # capture before stdin/parse/lock, not at append time
            emit_telemetry(args.state_dir, args.kind, sys.stdin.buffer.read(HOOK_INPUT + 1), entry_at=entry)
        else:
            print(json.dumps(ClaudeController(args.state_dir).state()))
        return 0
    except QualificationMismatch as e:
        print("BLOCKED: " + str(e), file=sys.stderr)
        return 2
    except ControllerError as e:
        # Our own authored diagnostics; never native stderr/config/token text.
        print("BLOCKED: " + str(e) + "; preserve original and inspect safe state", file=sys.stderr)
        return 2
    except (ReaderError, OSError, subprocess.SubprocessError, ValueError) as e:
        # No exception text from native stderr/config/token-bearing paths; the class name only.
        print("BLOCKED: managed native operation unavailable (" + type(e).__name__ + "); preserve original and inspect safe state",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
