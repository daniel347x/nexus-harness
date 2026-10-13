"""One managed native launch/binding/preflight transport. No browser input in U1.

An arm is an attended operating assertion, never atomic TUI-modal detection.
All native qualification remains false until actual gates are recorded externally.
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
MODEL_IDS = {"claude-opus-5-5", "claude-sonnet-5", "claude-haiku-4-5"}  # candidate allowlist, NOT account/build qualification
PERMISSIONS = {"default", "acceptEdits", "plan"}
ACTIVITY = {"starting", "idle-candidate", "busy", "permission", "dialog", "error", "unknown", "dead"}
HOOK_KINDS = {"SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse",
              "PermissionRequest", "Stop", "StopFailure", "Notification", "statusLine"}
AUTHORITY_FIELDS = ("binding", "ownership", "activity", "arm_state", "delivery", "control", "revision", "seq",
                    "telemetry_offset", "telemetry_signature", "identity", "effective", "reason", "turn", "pending_stop", "blocked_position", "entry_at")


class ControllerError(Exception):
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


def process_details(pid):
    try:
        identity = process_identity(pid)
        cwd = str(Path(f"/proc/{int(pid)}/cwd").resolve(strict=True))
        executable = str(Path(f"/proc/{int(pid)}/exe").resolve(strict=True))
        if identity != process_identity(pid):
            return None
        return {"identity": identity, "cwd": cwd, "executable": executable}
    except (OSError, ValueError):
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
#   comment=Single generation-bound native authority: OS-serialized shared state, exact process/cwd/socket evidence, turn-correlated hooks and guarded one-shot transport; browser input disabled.,
# ]
class ClaudeController:
    def __init__(self, run_dir, *, run=fixed_run, probe=None, reader=None):
        self.directory = private_directory(run_dir)
        self.meta = read_private(self.directory / "launch.json", LAUNCH_METADATA_LIMIT)
        self.run = run
        self.probe = probe or self._probe
        self.lock = threading.RLock()
        self.authority_depth = 0
        self.authority_hash = None
        self.reader = reader or ClaudeReader([{"id": "managed", "root": self.meta["root"], "native": True}],
                                             probe_version=self.meta.get("cliVersion"))
        self.binding = "unbound"
        self.ownership = "released"
        self.activity = "starting"
        self.arm_state = None
        self.delivery = "none"
        self.control = "none"
        self.revision = 0
        self.seq = 0
        self.telemetry_offset = 0
        self.telemetry_signature = None
        self.turn = None
        self.pending_stop = None
        self.blocked_position = None
        self.entry_at = 0
        self.identity = None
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
                    value = read_private(path)
                    fingerprint = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
                    if fingerprint != self.authority_hash:
                        if value.get("generation") != self.meta["generation"] or set(value) != {"generation", *AUTHORITY_FIELDS}:
                            raise ControllerError("invalid shared authority generation/schema")
                        for key in AUTHORITY_FIELDS:
                            setattr(self, key, value[key])
                        self.authority_hash = fingerprint
                self.authority_depth = 1
                try:
                    yield
                finally:
                    value = {"generation": self.meta["generation"], **{k: getattr(self, k) for k in AUTHORITY_FIELDS}}
                    write_private(path, value)
                    self.authority_hash = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
                    self.authority_depth = 0
            finally:
                self.authority_depth = 0
                os.close(fd)

    def checkpoint(self, previous=None):
        if not self.identity:
            raise ControllerError("actual native transcript not corroborated")
        checkpoint = self.reader.native_checkpoint(self.identity, self.meta["session"], previous)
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
                    # tmux 3.4 exposes bracketed-paste application mode as pane format.
                    "bracketed": self.tmux("display-message", "-p", "-t", self.meta["pane"], "#{pane_bracketed_paste}").stdout.strip() == b"1",
                    "socket": line[5], "generation": evidence.get("generation"), "paneMode": line[4] != "0",
                    "cwd": native["cwd"] if native else None, "executable": native["executable"] if native else None,
                    "execNative": evidence.get("native")}
        except (OSError, subprocess.SubprocessError, ValueError, IndexError, ReaderError, ControllerError):
            return None

    def _invalidate(self, reason, activity="unknown"):
        self.binding, self.activity, self.arm_state = "invalid", activity, None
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
            if event.get("status") == "unknown":
                self._invalidate("missing/oversize/invalid native telemetry")
                return False
            entry = event.get("entryAt")
            if type(entry) is not int or entry <= self.entry_at or event.get("kind") not in HOOK_KINDS:
                self._invalidate("late/unordered native hook invocation or unsupported event")
                return False
            self.entry_at = entry
            if event.get("session") != self.meta["session"]:
                self._invalidate("native UUID changed")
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
            kind = event["kind"]
            for key in ("model", "effort"):
                value = event.get(key)
                if value is not None and (not isinstance(value, str) or not value or len(value) > 256 or
                                          (key == "effort" and value not in EFFORTS)):
                    self._invalidate("invalid observed effective settings")
                    return False
            if kind in ("PermissionRequest", "Notification", "StopFailure"):
                try:
                    self.blocked_position = self.checkpoint()["count"]
                except (ReaderError, ControllerError):
                    self.blocked_position = 1001  # no bounded fresh-run record can clear missing evidence
            if kind not in ("Stop", "statusLine"):
                self.pending_stop = None
            if kind == "UserPromptSubmit":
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
                self.turn = {"hash": prompt_hash, "sequence": self.seq, "entryAt": entry, "minimumPosition": minimum}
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
            return True

    def _correlate_stop(self):
        try:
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
            return valid
        except (ReaderError, ControllerError, TypeError):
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
        if self.binding == "valid" and not self._same_process(self.probe()):
            self._invalidate("managed native process no longer matches", "dead")
        elif self.binding == "valid" and self.pending_stop:
            self._correlate_stop()  # transcript lag may resolve the SAME witnessed turn, never a newer one

    def _same_process(self, observed):
        return bool(observed and observed.get("dead") is False and
                    observed.get("pane") == self.meta["pane"] and
                    tuple(observed.get("native") or ()) == tuple(self.meta["native"]) and
                    tuple(observed.get("server") or ()) == tuple(self.meta["server"]) and
                    observed.get("socket") == self.meta["socket"] and
                    observed.get("generation") == self.meta["generation"] and
                    observed.get("cwd") == self.meta["cwd"] and
                    observed.get("executable") == str(CLAUDE.resolve()) and
                    tuple(observed.get("execNative") or ()) == tuple(self.meta["native"]))

    def state(self):
        with self._authority():
            self.refresh()
            return envelope(binding=self.binding, bindingRef=self.meta["generation"] if self.binding == "valid" else None,
                            ownership=self.ownership, activity=self.activity,
                            arm="one-shot" if self.arm_state else "none", delivery=self.delivery, control=self.control,
                            revision=self.revision, evidenceSequence=self.seq, reason=self.reason,
                            requested={"model": self.meta["model"], "effort": self.meta["effort"]}, effective=dict(self.effective),
                            capabilities={"nativeInput": False, "productionQualified": False})

    def browser_request(self, action, data):
        validate_browser_request(action, data)
        # Explicit offline gate. This is NOT an alternate preflight transport,
        # an acceptance ACK, or an authorization derived from a simulated arm.
        raise OperationError(409, "unqualified", "native operation engine/qualification incomplete; input disabled")

    def own(self, *, attended):
        with self._authority():
            self.refresh()
            observed = self.probe()
            if attended is not True or self.binding != "valid" or not self._same_process(observed) or observed["writableClients"]:
                raise ControllerError("explicit attended revalidation and no writable client required")
            self.ownership, self.arm_state = "owned", None
            self.revision += 1

    def release(self):
        with self._authority():
            self.ownership, self.arm_state = "released", None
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
            self.revision += 1

    def _guard(self, expected, *, operation_in_hand=False):
        self.refresh()
        observed = self.probe()
        if (self.binding != "valid" or self.ownership != "owned" or self.activity != "idle-candidate" or
                (self.delivery in ("pending", "uncertain") and not operation_in_hand) or not self._same_process(observed) or
                observed["writableClients"] or observed.get("paneMode", True) or not observed["bracketed"] or self.revision != expected):
            self.arm_state = None
            raise ControllerError("binding/owner/activity/revision/bracketed-paste precondition changed")

    def arm(self, text, *, attended, normal_empty_prompt):
        raw = prose_bytes(text)
        with self._authority():
            self.refresh()
            self._guard(self.revision)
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
        with self._authority():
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
                self.tmux("load-buffer", "-b", buffer, "-", data=raw)
                self._guard(armed[1])
                unchanged_boundary()
                # Persist possible-input state BEFORE invoking paste; timeout/partial failure is uncertain.
                stage = "possible-input"
                self.delivery = "pending"
                write_private(self.directory / "preflight-delivery.json", {
                    "generation": self.meta["generation"], "operation": operation, "hash": armed[0],
                    "telemetryBoundary": armed[2], "stage": stage, "transcript": self.identity, "boundary": boundary})
                self.tmux("paste-buffer", "-d", "-p", "-r", "-b", buffer, "-t", self.meta["pane"])
                # Delivery already pending is the operation in hand, not permission to repeat it.
                self._guard(armed[1], operation_in_hand=True)
                unchanged_boundary()
                self.tmux("send-keys", "-t", self.meta["pane"], "Enter")
                return envelope(operation=operation, delivery="pending", confirmed=False,
                                hash=armed[0], evidenceSequence=armed[2], generation=self.meta["generation"])
            except (OSError, subprocess.SubprocessError, ControllerError, ReaderError) as e:
                self.delivery = "not-sent" if stage == "not-sent" else "uncertain"
                raise ControllerError("input " + self.delivery + "; original retained; no automatic retry") from e
            finally:
                try:
                    self.tmux("delete-buffer", "-b", buffer)
                except (OSError, subprocess.SubprocessError):
                    pass  # cleanup never repeats input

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
            event["promptHash"] = hashlib.sha256(prompt.encode()).hexdigest()
        if kind == "Stop":
            message = value.get("last_assistant_message")
            if not isinstance(message, str):
                raise ValueError("Stop lacks native turn witness")
            event["lastAssistantHash"] = hashlib.sha256(message.encode()).hexdigest()
        model, effort = value.get("model"), value.get("effort")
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


def native_exec(directory):
    directory = private_directory(directory)
    meta = read_private(directory / "launch.json", LAUNCH_METADATA_LIMIT)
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
#   comment=Explicit first-party subscription managed WSL launch: validate native auth shape, private server/UUID writer lock, local Manager/MCP/settings and fixed execve helper; no fallback shell.,
# ]
def launch_managed(args, *, coordinator=None):
    if args.attended is not True or args.allow_inference is not True:
        raise ControllerError("launch requires explicit attended/inference consent")
    if args.effort not in EFFORTS or args.permission not in PERMISSIONS or not re.fullmatch(r"claude-[a-z0-9-]{1,80}", args.model):
        raise ControllerError("invalid explicit model/effort/permission")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args.run_name):
        raise ControllerError("invalid run name")
    session = str(uuid.UUID(args.resume)) if args.resume else str(uuid.uuid4())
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
                "cliVersion": version[1],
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
        if coordinator is not None:
            return coordinator(ClaudeController(directory))
        # Foreground supervisor holds the writer lock for the native pane lifetime.
        while process_identity(pid) == meta["native"]:
            time.sleep(0.5)
    finally:
        if started:
            try:
                if process_identity(server) == tuple(meta.get("server") or ()):
                    fixed_run(["tmux", "-S", str(directory / "tmux.sock"), "kill-server"])
            except (OSError, subprocess.SubprocessError):
                pass
        (directory / "mcp.json").unlink(missing_ok=True)
        writer.close()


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

    @staticmethod
    def _ask(instruction, assertion):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ControllerError("actual attended terminal required; stdin flags are not an empty-prompt assertion")
        return input(instruction + "\nType exactly " + assertion + ": ").strip() == assertion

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
        if not self.ask("Observe ONLY the bound read-only terminal: normal EMPTY prose prompt, no dialog/menu. "
                        "This asserts the precondition for one small probe, not unattended safety.", assertion):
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
        return self.wait(idle)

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

    def run(self):
        c = self.controller
        try:
            if not self.ask("Attach the exact printed private socket READ-ONLY (-r). If startup trust/permission "
                            "needs approval, input is RELEASED: use the official terminal, then detach its writable "
                            "client. Never use an existing tmux/Claude session.", "ATTENDED " + c.meta["session"]):
                raise ControllerError("native attendance not established")
            state = self.wait(lambda: (s if s["binding"] == "valid" else None) if (s := c.state()) else None)
            if state["activity"] != "starting":
                raise ControllerError("fresh native startup activity not quiescent")
            if not self.ask("Observe the fresh bound terminal at a normal EMPTY prompt after startup approvals.",
                            "EMPTY " + c.meta["session"]):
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
            if not self.ask("Input is RELEASED/disarmed. Use the official SESSION-ONLY picker to change effort to " + effort +
                             "; do NOT use persistent /effort or /model commands. If session-only selection is unavailable, "
                             "decline: no substitute is authorized. Return to a normal empty prompt, detach writable clients. "
                             "This tests picker/release, not spontaneous-modal atomicity.", "SESSION-ONLY " + effort + " " + c.meta["session"]):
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


def preflight(args):
    if not sys.stdin.isatty() or not sys.stdout.isatty() or args.resume:
        raise ControllerError("fresh actual attended terminal required for native preflight")
    return launch_managed(args, coordinator=lambda c: PreflightCoordinator(c).run())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    for name in ("launch", "preflight"):
        launch = sub.add_parser(name)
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
        elif args.operation == "preflight":
            preflight(args)
        elif args.operation == "native-exec":
            native_exec(args.state_dir)
        elif args.operation == "telemetry":
            entry = time.monotonic_ns()  # capture before stdin/parse/lock, not at append time
            emit_telemetry(args.state_dir, args.kind, sys.stdin.buffer.read(HOOK_INPUT + 1), entry_at=entry)
        else:
            print(json.dumps(ClaudeController(args.state_dir).state()))
        return 0
    except (ControllerError, ReaderError, OSError, subprocess.SubprocessError, ValueError):
        # No exception text from native stderr/config/token-bearing paths.
        print("BLOCKED: managed native operation unavailable; preserve original and inspect safe state", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
