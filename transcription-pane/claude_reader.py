"""Configured-root Claude history. Bodies stay in JSONL; opaque refs never contain paths.

Windows 2.1.185 and synthetic-v1 are fixture validated. Other versions are
browse-with-diagnostics, never a native control/readiness qualification.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

SOURCE_LIMIT = 16 * 1024 * 1024
BODY_LIMIT = PAGE_LIMIT = 8 * 1024 * 1024
PAGE_EVENTS = 100
SCAN_BYTES = 1024 * 1024
SCAN_LINES = 1000
INDEX_RECORDS = 100_000
INDEX_FILES = 32
INDEX_SUMMARY_BYTES = 256 * 1024 * 1024
HANDLE_LIMIT = 50_000
DISCOVERY_STEPS = 1000
INVENTORY_FILES = 4096
SUMMARY_FILES_PER_PAGE = 8
PREVIEW_DATA_LIMIT = 64 * 1024
PREVIEW_DATA_NODES = 2048
PREVIEW_DATA_DEPTH = 32
SUPPORTED_VERSIONS = {"2.1.185", "synthetic-v1"}
# Claude Code 2.1.2xx stores a pasted prompt as <pasted_content id=X>\nTEXT\n</pasted_content id=X>
# (and its UserPromptSubmit hook reports it so); the human's prompt is TEXT.
PASTE_WRAPPER = re.compile(r'\s*<pasted_content id="([^"\n]{1,64})">\n(.*)\n</pasted_content id="\1">\s*', re.S)


def unwrap_paste(text):
    """The prompt as pasted: unwraps a prompt that is exactly one Claude Code paste wrapper, else unchanged."""
    match = PASTE_WRAPPER.fullmatch(text) if isinstance(text, str) else None
    return match.group(2) if match else text
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
OPAQUE = re.compile(r"[A-Za-z0-9_-]{24,64}\Z")


class ReaderError(Exception):
    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


def envelope(**values):
    return {"schemaVersion": 1, "backend": "claude", **values}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def utf8_tail(text, size):
    return text.encode("utf-8")[-size:].decode("utf-8", errors="ignore") if size > 0 else ""


@dataclass
class Span:
    start: int
    end: int
    kind: str
    scalar: object = None
    children: list = field(default_factory=list)

    def members(self):
        if self.kind != "object":
            raise ValueError("expected object")
        result = {}
        for key, value in self.children:
            if key in result:
                raise ValueError("duplicate structural field: " + key)
            result[key] = value
        return result


# @beacon[
#   id=opc-pane@parse_record,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Validate native JSON with lexical spans; only structural objects reject duplicate keys, opaque payloads keep their original tokens.,
# ]
def parse_record(raw):
    """A bounded JSON grammar, not a regex payload extractor or numeric round trip."""
    text = raw.decode("utf-8", errors="strict")
    pos, tokens = 0, 0
    decoder = json.JSONDecoder()

    def ws():
        nonlocal pos
        while pos < len(text) and text[pos] in " \t\r\n":
            pos += 1

    def value(depth=0):
        nonlocal pos, tokens
        tokens += 1
        if tokens > 500_000 or depth > 128:
            raise ValueError("JSON parser limit")
        ws()
        start = pos
        if pos >= len(text):
            raise ValueError("incomplete JSON value")
        c = text[pos]
        if c in "{[":
            pos += 1
            items = []
            closing = "}" if c == "{" else "]"
            ws()
            if pos < len(text) and text[pos] == closing:
                pos += 1
                return Span(start, pos, "object" if c == "{" else "array", children=items)
            while True:
                if c == "{":
                    key = value(depth + 1)
                    if key.kind != "string":
                        raise ValueError("object key is not a string")
                    ws()
                    if pos >= len(text) or text[pos] != ":":
                        raise ValueError("missing colon")
                    pos += 1
                    items.append((key.scalar, value(depth + 1)))
                else:
                    items.append(value(depth + 1))
                ws()
                if pos >= len(text):
                    raise ValueError("unclosed container")
                sep = text[pos]
                pos += 1
                if sep == closing:
                    break
                if sep != ",":
                    raise ValueError("invalid separator")
            return Span(start, pos, "object" if c == "{" else "array", children=items)
        if c == '"':
            scalar, pos = decoder.raw_decode(text, pos)
            # Reject lone surrogates: these cannot be a UTF-8 Copy snapshot.
            scalar.encode("utf-8", errors="strict")
            return Span(start, pos, "string", scalar)
        for token, scalar in (("true", True), ("false", False), ("null", None)):
            if text.startswith(token, pos):
                pos += len(token)
                return Span(start, pos, token, scalar)
        match = re.match(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", text[pos:])
        if not match:
            raise ValueError("invalid JSON token")
        pos += len(match[0])
        return Span(start, pos, "number")

    root = value()
    ws()
    if pos != len(text):
        raise ValueError("trailing JSON data")
    root.members()
    return text, root


def scalar(fields, key, kind=None, default=None):
    node = fields.get(key)
    if node is None:
        return default
    if kind and node.kind != kind:
        raise ValueError("invalid structural field: " + key)
    return node.scalar


def projection(text, node):
    if node is None:
        return None
    return node.scalar if node.kind == "string" else text[node.start:node.end]


# @beacon[
#   id=opc-pane@preview_data,
#   slice_labels=opc-pane,opc-codenomad-tools,
#   kind=ast,
#   comment=Bounded structural input transport facts and original string lengths/Unicode edges; only shared JS renders/sorts/crops, raw selected snapshots stay unchanged.,
# ]
def preview_data(text, span):
    """Transport facts only; the shared JS core owns crop/sort/render."""
    nodes, used = 0, 0

    def charge(value):
        nonlocal used
        used += len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if used > PREVIEW_DATA_LIMIT:
            raise ValueError("descriptor byte limit")

    def project(value, depth=0):
        nonlocal nodes
        nodes += 1
        if nodes > PREVIEW_DATA_NODES or depth > PREVIEW_DATA_DEPTH:
            raise ValueError("descriptor structure limit")
        if value.kind == "string":
            original = value.scalar
            # JSON.stringify string code-point length without a serialized copy.
            length = 2 + sum(2 if c in '\\"\b\t\n\f\r' else 6 if ord(c) < 32 else 1 for c in original)
            result = {"kind": "string", "characters": len(original), "jsonCharacters": length,
                      "head": original[:128], "tail": original[-128:]}
        elif value.kind == "number":
            lexeme = text[value.start:value.end]
            if len(lexeme) > 128 or (re.fullmatch(r"-?[0-9]+", lexeme) and abs(int(lexeme)) > 2**53 - 1):
                raise ValueError("opaque numeric precision")
            result = {"kind": "number", "lexeme": lexeme}
        elif value.kind in ("null", "true", "false"):
            result = {"kind": value.kind}
        elif value.kind == "array":
            charge({"kind": "array", "items": []})
            return {"kind": "array", "items": [project(child, depth + 1) for child in value.children]}
        elif value.kind == "object":
            members = value.members()  # ambiguous payload duplicates remain raw, not previewable
            charge({"kind": "object", "entries": []})
            entries = []
            for key, child in members.items():
                if len(key.encode("utf-8")) > 4096:
                    raise ValueError("descriptor key limit")
                charge([key, None])
                entries.append([key, project(child, depth + 1)])
            return {"kind": "object", "entries": entries}
        else:
            raise ValueError("unsupported preview value")
        charge(result)
        return result

    try:
        if span is None:
            return {"schemaVersion": 1, "status": "unavailable", "reason": "input missing"}
        result = {"schemaVersion": 1, "status": "available", "value": project(span)}
        if len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > PREVIEW_DATA_LIMIT:
            raise ValueError("descriptor byte limit")
        return result
    except (ValueError, UnicodeError, RecursionError) as error:
        return {"schemaVersion": 1, "status": "unavailable", "reason": str(error)[:128]}


def result_projection(text, node):
    if node is None:
        return None
    if node.kind != "array":
        return projection(text, node)
    pieces = []
    for block in node.children:
        fields = block.members() if block.kind == "object" else {}
        if scalar(fields, "type", "string") == "text":
            pieces.append(scalar(fields, "text", "string"))
        else:
            pieces.append(text[block.start:block.end])
    return "\n\n".join(pieces)


def open_contained(root, path):
    """No symlink components, no FIFO blocking, canonical containment at every open.

    dir_fd/O_NOFOLLOW traversal also closes directory replacement races on Linux.
    Root is pinned canonically by startup configuration, never browser input.
    """
    root, path = Path(root), Path(path)
    try:
        relative = path.relative_to(root)
        if not relative.parts or any(p in ("", ".", "..") or "%" in p for p in relative.parts):
            raise ValueError("invalid contained path")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in relative.parts[:-1]:
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = nxt
            body = os.open(relative.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        finally:
            os.close(fd)
        if not stat.S_ISREG(os.fstat(body).st_mode):
            os.close(body)
            raise ValueError("not a regular file")
        return os.fdopen(body, "rb")
    except FileNotFoundError as e:
        raise ReaderError(404, "missing", "source or artifact missing") from e
    except (OSError, ValueError) as e:
        raise ReaderError(403, "containment", "source containment refused") from e


@dataclass
class Record:
    offset: int
    length: int
    hash: str
    uuid: str | None = None
    parent: str | None = None
    scope: str = "main"
    kind: str = "diagnostic"
    reason: str | None = None
    version: str | None = None
    calls: list = field(default_factory=list)
    results: list = field(default_factory=list)
    prose_bytes: int = 0
    replay: int = 0


@dataclass
class FileIndex:
    path: Path
    root: Path
    session: str
    store: str
    epoch: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    signature: tuple | None = None
    offset: int = 0
    records: list = field(default_factory=list)
    by_uuid: dict = field(default_factory=dict)
    ambiguous: set = field(default_factory=set)
    cwds: set = field(default_factory=set)
    title: str | None = None
    revision: int = 0
    status: str = "indexing"
    summary_bytes: int = 0
    # Rolling digest verifies preexisting bytes on a detected rewrite; not body storage.
    prefix_hash: object = field(default_factory=hashlib.sha256)


# @beacon[
#   id=opc-pane@ClaudeReader,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Single configured-root native history authority: incremental offset index, type-valid structural paths/epochs, lexical opaque snapshots and independently classified prose context.,
# ]
class ClaudeReader:
    def __init__(self, stores=None, *, scan_bytes=SCAN_BYTES, index_files=INDEX_FILES,
                 index_records=INDEX_RECORDS, summary_limit=INDEX_SUMMARY_BYTES, probe_version=None):
        stores = stores if stores is not None else [{"id": "native", "root": "/home/daniel347x/.claude/projects", "native": True}]
        self.stores = {}
        for config in stores:
            if set(config) - {"id", "root", "native"} or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", config["id"]):
                raise ValueError("invalid configured store")
            root = Path(config["root"]).expanduser().resolve()
            self.stores[config["id"]] = {**config, "root": root, "ref": secrets.token_urlsafe(24)}
        self.scan_bytes, self.index_files, self.index_records = scan_bytes, index_files, index_records
        self.summary_limit = summary_limit
        self.probe_version = probe_version  # narrow opt-in candidate evidence, not general fixture support
        self.qualified_sources = {}  # exact controller-qualified native source/epoch, never global version support
        self.managed_sources = {}  # build/self-check authorized native incarnations; never a public version/root option
        self.owned_scope = None  # isolated coordinator restriction only, not a browser path selector
        self.files, self.handles, self.reverse = OrderedDict(), OrderedDict(), {}
        self.inventory = OrderedDict()
        self.discovery = None
        self.discovery_done = False
        self.inventory_generation = secrets.token_urlsafe(24)
        self.inventory_revision = 0
        self.lock = threading.RLock()

    def _ref(self, kind, identity):
        key = (kind, identity)
        existing = self.reverse.get(key)
        if existing in self.handles:
            self.handles.move_to_end(existing)
            return existing
        ref = secrets.token_urlsafe(24)
        self.handles[ref] = key
        self.reverse[key] = ref
        while len(self.handles) > HANDLE_LIMIT:
            old, value = self.handles.popitem(last=False)
            self.reverse.pop(value, None)
        return ref

    def _get(self, ref, kind):
        if not isinstance(ref, str) or not OPAQUE.fullmatch(ref):
            raise ReaderError(400, "schema", "invalid opaque " + kind + " handle")
        value = self.handles.get(ref)
        if value is None:
            raise ReaderError(409, "stale", "handle expired; reselect")
        if value[0] != kind:
            raise ReaderError(400, "schema", "wrong handle kind")
        return value[1]

    def _walk(self):
        if self.owned_scope is not None:
            yield ("file", self.owned_scope)
            return
        for sid, config in self.stores.items():
            root = config["root"]
            if not root.is_dir():
                yield ("diagnostic", {"storeRef": config["ref"], "status": "no-history"})
                continue
            # scandir is incremental; no recursively materialized full file inventory.
            stack = [os.scandir(root)]
            try:
                while stack:
                    try:
                        entry = next(stack[-1])
                    except StopIteration:
                        stack.pop().close()
                        continue
                    yield ("progress", None)
                    if entry.is_symlink():
                        continue
                    relative = Path(entry.path).relative_to(root)
                    if entry.is_dir(follow_symlinks=False):
                        if len(relative.parts) <= 4:
                            stack.append(os.scandir(entry.path))
                    elif entry.is_file(follow_symlinks=False) and entry.name.endswith(".jsonl"):
                        if UUID.fullmatch(Path(entry.name).stem) or ("subagents" in relative.parts and entry.name.startswith("agent-")):
                            yield ("file", (sid, Path(entry.path)))
            finally:
                for iterator in stack:
                    iterator.close()

    def _discover(self):
        if self.discovery_done:
            return [], True
        if self.discovery is None:
            self.discovery = self._walk()
        diagnostics, complete = [], False
        for _ in range(DISCOVERY_STEPS):
            try:
                kind, value = next(self.discovery)
            except StopIteration:
                self.discovery = None
                self.discovery_done = True
                complete = True
                break
            except OSError:
                self.discovery = None
                diagnostics.append({"status": "read-failure"})
                break
            if kind == "diagnostic":
                diagnostics.append(value)
            if kind == "file" and value not in self.inventory:
                sid, path = value
                session = path.stem
                if "subagents" in path.relative_to(self.stores[sid]["root"]).parts:
                    # Native layout: <UUID>/subagents/agent-<ID>.jsonl. No project-name decoding.
                    parts = path.relative_to(self.stores[sid]["root"]).parts
                    at = parts.index("subagents")
                    session = parts[at - 1] if at else ""
                    if not UUID.fullmatch(session):
                        diagnostics.append({"status": "unsupported-trace", "label": path.name})
                        continue
                self.inventory[value] = {"session": session, "status": "indexing", "cwd": "unknown", "title": session}
                self.inventory_revision += 1
                self.inventory[value]["sequence"] = self.inventory_revision
                # Never discover more unreturned summaries than one page can consume.
                # The directory iterator is the continuation, not an all-store database.
                if len(self.inventory) >= SUMMARY_FILES_PER_PAGE:
                    break
        return diagnostics, complete

    def _index(self, sid, path):
        if self.owned_scope is not None and (sid, Path(path)) != self.owned_scope:
            raise ReaderError(403, "contained", "isolated qualification reads only its exact owned transcript")
        key = (sid, path)
        if key not in self.files:
            self.files[key] = FileIndex(path, self.stores[sid]["root"], self.inventory[key]["session"], sid)
        self.files.move_to_end(key)
        while len(self.files) > self.index_files:
            self.files.popitem(last=False)
        index = self.files[key]
        try:
            self._refresh(index)
        except ReaderError as e:
            if not (e.status == "missing" and index.signature is None and not index.records and
                    (sid, path, index.epoch) in self.managed_sources):
                raise
            index.status = "complete"  # SessionStart may precede native creation; never create JSONL ourselves
        self.inventory[key]["status"] = index.status
        while len(self.files) > 1 and sum(i.summary_bytes for i in self.files.values()) > self.summary_limit:
            self.files.popitem(last=False)
        return index

    def _reset(self, index):
        fresh = FileIndex(index.path, index.root, index.session, index.store)
        index.__dict__.clear()
        index.__dict__.update(fresh.__dict__)

    @staticmethod
    def _signature(source):
        st = os.fstat(source.fileno())
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def _stable(self, index):
        if index.signature is None and (index.store, index.path, index.epoch) in self.managed_sources:
            if index.path.exists() or index.path.is_symlink():
                raise ReaderError(409, "changed-index", "fresh managed transcript appeared; refresh before use")
            return
        with open_contained(index.root, index.path) as source:
            current = self._signature(source)
        if current != index.signature:
            raise ReaderError(409, "changed-index", "source changed during read; refresh with original epoch")

    def _refresh(self, index):
        with open_contained(index.root, index.path) as source:
            st = os.fstat(source.fileno())
            signature = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            if index.signature and (signature[:2] != index.signature[:2] or st.st_size < index.offset):
                self._reset(index)
            elif index.signature and signature != index.signature and index.offset:
                # A detected change can combine rewrite + append. Verify the indexed prefix,
                # never assume growth means append-only. Work is bounded per index operation:
                # large-prefix validation reports indexing and continues on the next request.
                witness = getattr(index, "validation", None)
                if witness is None or witness[0] != signature:
                    witness = [signature, 0, hashlib.sha256()]
                    index.validation = witness
                source.seek(witness[1])
                chunk = source.read(min(self.scan_bytes, index.offset - witness[1]))
                witness[2].update(chunk)
                witness[1] += len(chunk)
                if witness[1] < index.offset:
                    index.status = "validating"
                    return
                del index.validation
                if witness[2].digest() != index.prefix_hash.digest():
                    self._reset(index)
            source.seek(index.offset)
            work = lines = 0
            if getattr(index, "skip", None):
                start, length = index.skip
                chunk = source.readline(self.scan_bytes)
                index.prefix_hash.update(chunk)
                index.offset = source.tell()
                index.skip = (start, length + len(chunk))
                if chunk.endswith(b"\n"):
                    index.records.append(Record(start, index.skip[1], "", reason="source-limit"))
                    index.summary_bytes += 640
                    index.revision += 1
                    del index.skip
                index.signature = signature
                index.status = "source-limit" if getattr(index, "skip", None) else "indexing"
                return
            while work < self.scan_bytes and lines < SCAN_LINES:
                if len(index.records) >= self.index_records or index.summary_bytes >= self.summary_limit:
                    index.status = "index-limit"
                    break
                at = source.tell()
                raw = source.readline(SOURCE_LIMIT + 1)
                if not raw:
                    index.status = "complete"
                    break
                if len(raw) > SOURCE_LIMIT:
                    index.prefix_hash.update(raw)
                    index.offset = source.tell()
                    if raw.endswith(b"\n"):
                        index.records.append(Record(at, len(raw), "", reason="source-limit"))
                        index.summary_bytes += 640
                        index.revision += 1
                        index.status = "indexing"
                    else:
                        index.skip = (at, len(raw))
                        index.status = "source-limit"
                    break
                if not raw.endswith(b"\n"):
                    index.status = "incomplete-tail"
                    break
                record = self._summarize(index, raw, at)
                footprint = 640 + 2 * len(repr(record).encode("utf-8"))
                if index.summary_bytes + footprint > self.summary_limit:
                    if index.by_uuid.get((record.scope, record.uuid)) is record:
                        del index.by_uuid[(record.scope, record.uuid)]
                    index.status = "index-limit"
                    break
                index.records.append(record)
                index.summary_bytes += footprint
                index.prefix_hash.update(raw)
                index.offset = source.tell()
                work += len(raw)
                lines += 1
                index.revision += 1
                index.status = "indexing"
            if source.tell() == st.st_size and index.offset == st.st_size:
                index.status = "complete"
            index.signature = signature
        key = (index.store, index.path)
        sequence = self.inventory.get(key, {}).get("sequence", 0)
        self.inventory[key] = {
            "sequence": sequence,
            "session": index.session, "status": index.status,
            "title": index.title or index.session,
            "cwd": next(iter(index.cwds)) if len(index.cwds) == 1 else "mixed" if index.cwds else "unknown"}
        self.inventory.move_to_end(key)
        while len(self.inventory) > INVENTORY_FILES:
            self.inventory.popitem(last=False)

    def _summarize(self, index, raw, offset):
        record = Record(offset, len(raw), digest(raw))
        try:
            text, root = parse_record(raw)
            fields = root.members()
            kind = scalar(fields, "type", "string")
            session = scalar(fields, "sessionId", "string")
            if session is not None and session != index.session:
                raise ValueError("session identity mismatch")
            if kind in ("ai-title", "custom-title"):
                title = scalar(fields, "aiTitle" if kind == "ai-title" else "customTitle", "string")
                if title is not None:
                    index.title = title[:4096]
            cwd = scalar(fields, "cwd", "string")
            if cwd is not None:
                if len(index.cwds) < 2:
                    index.cwds.add(cwd if len(cwd) <= 4096 else "unknown")
            uuid = scalar(fields, "uuid", "string")
            if "parentUuid" in fields and fields["parentUuid"].kind not in ("string", "null"):
                raise ValueError("invalid parent UUID type")
            parent = scalar(fields, "parentUuid")
            if parent is not None and (not isinstance(parent, str) or not UUID.fullmatch(parent)):
                raise ValueError("invalid parent UUID")
            if uuid is not None and not UUID.fullmatch(uuid):
                raise ValueError("invalid record UUID")
            record.uuid, record.parent = uuid, parent
            agent = scalar(fields, "agentId", "string")
            if agent is not None and (not agent or len(agent) > 256):
                raise ValueError("invalid agent identity")
            side = scalar(fields, "isSidechain", default=False)
            if type(side) is not bool:
                raise ValueError("invalid sidechain flag")
            trace = "subagents" in index.path.relative_to(index.root).parts
            record.scope = ("agent:" + (agent or index.path.stem)) if trace or agent else "sidechain" if side else "main"
            version = scalar(fields, "version", "string")
            record.version = version
            managed_version = self.managed_sources.get((index.store, index.path, index.epoch))
            same_major = bool(managed_version and version and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) and
                              version.split(".")[0] == managed_version.split(".")[0])
            if version not in (None, *SUPPORTED_VERSIONS) and self.qualified_sources.get(
                    (index.store, index.path, index.epoch)) != version and not same_major:
                record.reason = "unsupported-version:" + version
            if uuid:
                key = (record.scope, uuid)
                prior = index.by_uuid.get(key)
                if prior:
                    if prior.hash == record.hash:
                        prior.replay += 1
                        record.kind = "replay"
                        return record
                    index.ambiguous.add(key)
                    record.reason = "conflicting-uuid"
                else:
                    index.by_uuid[key] = record
            record.kind = kind if kind in ("user", "assistant", "attachment", "system") else "metadata"
            if record.kind in ("user", "assistant"):
                if not uuid or session is None or "parentUuid" not in fields:
                    raise ValueError("missing conversation identity")
                if version is None:
                    record.reason = "unsupported-version:missing"
                if "isMeta" in fields and fields["isMeta"].kind not in ("true", "false"):
                    raise ValueError("invalid isMeta")
                message = fields["message"].members()
                if scalar(message, "role", "string") != kind:
                    raise ValueError("message role mismatch")
                if "origin" in fields:
                    scalar(fields["origin"].members(), "kind", "string")
                if "sourceToolAssistantUUID" in fields:
                    source_uuid = scalar(fields, "sourceToolAssistantUUID", "string")
                    if not source_uuid or not UUID.fullmatch(source_uuid):
                        raise ValueError("invalid source assistant UUID")
                blocks = self._blocks(message)
                prose = self._prose(fields, message, record, main_only=False)
                record.prose_bytes = len(prose.encode("utf-8"))
                for number, block in blocks:
                    b = block.members()
                    typ = scalar(b, "type", "string")
                    if typ == "text":
                        if "text" not in b:
                            raise ValueError("missing text block body")
                        scalar(b, "text", "string")
                    elif typ == "tool_use":
                        callid = scalar(b, "id", "string")
                        name = scalar(b, "name", "string")
                        if kind != "assistant" or not callid or not name or len(callid) > 256 or len(name) > 256:
                            raise ValueError("invalid tool use")
                        inp = projection(text, b.get("input"))
                        record.calls.append({"block": number, "id": callid, "name": name[:256],
                                             "inputBytes": None if inp is None else len(inp.encode("utf-8")),
                                              "previewData": preview_data(text, b.get("input"))})
                    elif typ == "tool_result":
                        callid = scalar(b, "tool_use_id", "string")
                        error = scalar(b, "is_error", default=False)
                        if kind != "user" or not callid or len(callid) > 256 or type(error) is not bool:
                            raise ValueError("invalid tool result")
                        out = result_projection(text, b.get("content"))
                        if "savedArtifact" in b and version == "synthetic-v1":
                            metadata = b["savedArtifact"].members()
                            if (not scalar(metadata, "relativePath", "string") or
                                    scalar(metadata, "completeness", "string") not in ("full", "limited")):
                                raise ValueError("unsupported saved artifact metadata")
                        if "savedArtifact" in b and version != "synthetic-v1":
                            record.reason = "unsupported-artifact-reference"
                        record.results.append({"block": number, "id": callid, "error": error,
                                               "source": scalar(fields, "sourceToolAssistantUUID", "string"),
                                               "outputBytes": None if out is None else len(out.encode("utf-8"))})
                    elif typ not in ("text", "thinking", "redacted_thinking"):
                        record.reason = "unsupported-block:" + str(typ)
            elif kind not in ("attachment", "system", "ai-title", "custom-title", "last-prompt", "mode",
                              "permission-mode", "bridge-session", "queue-operation", "file-history-snapshot") and (
                    uuid is not None or "parentUuid" in fields or "message" in fields):
                # Unknown kinds carrying conversation identity may be prose: refuse. Pure session
                # bookkeeping (agent-name, atis-latch, cost-state, ...) cannot be, and every Claude Code
                # minor release adds some, so it is ignored rather than blocking the reader.
                record.reason = "unknown-metadata:" + str(kind)
        except (ValueError, KeyError, TypeError, UnicodeError, RecursionError) as e:
            record.kind, record.reason = "diagnostic", "malformed:" + str(e)[:256]
        return record

    @staticmethod
    def _blocks(message):
        content = message.get("content")
        if content is None or content.kind not in ("string", "array"):
            raise ValueError("unsupported message content")
        return list(enumerate(content.children)) if content.kind == "array" else []

    @staticmethod
    def _prose(fields, message, record, *, main_only=True):
        if (main_only and record.scope != "main") or scalar(fields, "isMeta", default=False):
            return ""
        content = message.get("content")
        if record.kind == "user":
            origin = fields.get("origin")
            if origin is None or scalar(origin.members(), "kind", "string") != "human":
                return ""
        def permitted(value):
            if not isinstance(value, str):
                raise ValueError("invalid text block")
            markers = ("<command-", "<local-command-", "<system-reminder>", "<bash-input>", "<bash-stdout>")
            return not value.lstrip().startswith(markers) and not (record.kind == "user" and value.lstrip().startswith(("/", "!")))
        if content.kind == "string":
            prose = content.scalar if permitted(content.scalar) else ""
            if record.kind == "user":
                prose = unwrap_paste(prose)
        else:
            pieces = []
            for block in content.children:
                b = block.members()
                if scalar(b, "type", "string") == "text":
                    value = scalar(b, "text", "string")
                    if permitted(value):
                        pieces.append(value)
            prose = "\n\n".join(pieces)
        # Native command/internal output strings are not human conversation context.
        if record.kind == "user" and (prose.lstrip().startswith(("/", "!", "<command-", "<local-command-", "<system-reminder>"))):
            return ""
        return prose

    def _read(self, index, record):
        if record.length > SOURCE_LIMIT:
            raise ReaderError(413, "source-limit", "record exceeds source read limit")
        with open_contained(index.root, index.path) as source:
            st = os.fstat(source.fileno())
            if index.signature and (st.st_dev, st.st_ino) != index.signature[:2]:
                self._reset(index)
                raise ReaderError(409, "stale-epoch", "file replaced; reselect")
            source.seek(record.offset)
            raw = source.read(record.length)
        if digest(raw) != record.hash:
            self._reset(index)
            raise ReaderError(409, "stale-epoch", "indexed record changed; reselect")
        self._stable(index)
        return parse_record(raw)

    def _session(self, ref):
        sid, path = self._get(ref, "session")
        if (sid, path) not in self.inventory:
            # The opaque handle already authorizes this exact discovered path. No
            # browser-provided path; summary eviction is not source reinterpretation.
            session = self._session_uuid(sid, path)
            self.inventory[(sid, path)] = {"session": session, "sequence": 0, "title": session,
                                          "cwd": "unknown", "status": "indexing"}
        return self._index(sid, path)

    def _session_uuid(self, sid, path):
        relative = path.relative_to(self.stores[sid]["root"])
        if "subagents" in relative.parts:
            at = relative.parts.index("subagents")
            return relative.parts[at - 1]
        return path.stem

    def _scope_ref(self, index, scope):
        return self._ref("scope", (index.store, index.path, scope))

    def sessions(self, cursor=None, storeRef=None, workspace=None):
        with self.lock:
            if not cursor:
                if self.discovery is not None:
                    self.discovery.close()
                self.discovery = None
                self.inventory_generation = secrets.token_urlsafe(24)
                self.inventory.clear()
                self.inventory_revision = 0
                self.discovery_done = False
            start = 0
            if cursor:
                generation, start, old_filter, old_workspace = self._get(cursor, "inventory-cursor")
                if generation != self.inventory_generation:
                    raise ReaderError(409, "stale", "inventory scan restarted; reselect")
                if (old_filter, old_workspace) != (storeRef, workspace):
                    raise ReaderError(400, "schema", "cursor filter mismatch")
                # Returned summaries are safely evicted; index bodies were never cached.
                for key in list(self.inventory):
                    if self.inventory[key].get("sequence", 0) <= start:
                        del self.inventory[key]
            diagnostics, discovery_done = self._discover()
            sid_filter = None
            if storeRef:
                matches = [sid for sid, config in self.stores.items() if config["ref"] == storeRef]
                if not matches:
                    raise ReaderError(409, "stale", "unknown store; reselect")
                sid_filter = matches[0]
            rows, work = [], 0
            items = list(self.inventory.items())
            end = start
            for position in range(len(items)):
                (sid, path), summary = items[position]
                if summary.get("sequence", 0) <= start:
                    continue
                if work >= SUMMARY_FILES_PER_PAGE:
                    break
                end = max(end, summary.get("sequence", 0))
                if sid_filter and sid != sid_filter:
                    continue
                work += 1
                try:
                    index = self._index(sid, path)
                    summary = self.inventory[(sid, path)]
                    scopes = sorted({r.scope for r in index.records}) or ["main"]
                    epoch = index.epoch
                except ReaderError as e:
                    summary = {**summary, "status": e.status}
                    scopes, epoch = [], None
                if workspace is not None and summary["cwd"] != workspace:
                    continue
                config = self.stores[sid]
                rows.append({"storeRef": config["ref"], "sessionRef": self._ref("session", (sid, path)),
                             "uuid": summary["session"], "title": summary["title"], "cwd": summary["cwd"],
                             "status": summary["status"], "fileEpoch": epoch,
                             "scopes": [{"label": s, "scopeRef": self._scope_ref(index, s)} for s in scopes],
                             "capabilities": {"history": True, "nativeInput": False},
                             "source": "native" if config.get("native") else "windows-history"})
            more = any(s.get("sequence", 0) > end for s in self.inventory.values()) or not discovery_done
            return envelope(sessions=rows, diagnostics=diagnostics, hasMore=more,
                            nextCursor=self._ref("inventory-cursor", (self.inventory_generation, end, storeRef, workspace)) if more else None,
                            inventoryRevision=self.inventory_revision, status="complete" if discovery_done else "discovering")

    def _path(self, index, scope, leafRef=None):
        records = {r.uuid: r for r in index.records if r.scope == scope and r.uuid and r.kind != "replay"}
        parents = {r.parent for r in records.values() if r.parent in records}
        leaves = [r for uid, r in records.items() if uid not in parents]
        choices = [{"leafRef": self._ref("leaf", (index.store, index.path, scope, r.uuid, index.epoch)),
                    "uuid": r.uuid} for r in leaves]
        if leafRef:
            sid, path, sc, uid, epoch = self._get(leafRef, "leaf")
            if uid is None and (sid, path, epoch) in self.managed_sources and (sid, path, sc, epoch) == (index.store, index.path, scope, index.epoch):
                return [], choices  # private empty root target, not an invented human record
            if (sid, path, sc, epoch) != (index.store, index.path, scope, index.epoch) or uid not in records:
                raise ReaderError(409, "stale-epoch", "leaf identity changed; reselect")
            leaf = records[uid]
        elif len(leaves) == 1:
            leaf = leaves[0]
        else:
            if not records and (index.store, index.path, index.epoch) in self.managed_sources:
                return [], choices
            return None, choices
        path, seen = [], set()
        at = leaf
        while at:
            if at.uuid in seen or (scope, at.uuid) in index.ambiguous or at.kind == "diagnostic":
                raise ReaderError(409, "ambiguous", "unsupported or conflicting parent chain")
            # Prefix witnesses validated by _refresh and stable file signature cover
            # metadata ancestry; only returned/selected bodies require full rereads.
            seen.add(at.uuid)
            path.append(at)
            if at.parent is not None and at.parent not in records:
                raise ReaderError(409, "ambiguous", "missing parent linkage")
            at = records.get(at.parent)
        self._stable(index)
        return list(reversed(path)), choices

    def _extension(self, index, scope, selected):
        current, choices = self._path(index, scope)
        if not selected:
            if current is None:
                raise ReaderError(409, "ambiguous", "empty managed root has multiple descendant leaves")
            return current, choices
        if current is None:
            descendants = []
            for choice in choices:
                path, _ = self._path(index, scope, choice["leafRef"])
                if any(r.uuid == selected[-1].uuid for r in path):
                    descendants.append(path)
            if len(descendants) != 1:
                raise ReaderError(409, "ambiguous", "multiple descendant leaves; explicitly reselect")
            current = descendants[0]
        boundary = selected[-1].uuid
        if not any(r.uuid == boundary for r in current):
            raise ReaderError(409, "stale", "selected path no longer extends boundary")
        return current, choices

    def _target(self, targetRef):
        sid, path, scope, uid, epoch = self._get(targetRef, "target")
        index = self._index(sid, path)
        if index.epoch != epoch:
            raise ReaderError(409, "stale-epoch", "target epoch changed; reselect")
        leaf = self._ref("leaf", (sid, path, scope, uid, epoch))
        selected, choices = self._path(index, scope, leaf)
        if index.status not in ("complete", "incomplete-tail"):
            raise ReaderError(409, "indexing", "target validation requires complete index")
        return index, scope, selected, choices

    # @beacon[
    #   id=opc-pane@events,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Whole-event chronological snapshot/delta paging; saturated indexes retain the indexed prefix and truthful later-history limit metadata without enabling incomplete targets.,
    # ]
    def events(self, *, sessionRef=None, scopeRef=None, leafRef=None, fileEpoch=None, targetRef=None, cursor=None):
        with self.lock:
            if targetRef:
                if any((sessionRef, scopeRef, leafRef, fileEpoch)):
                    raise ReaderError(400, "schema", "mixed addressing forms")
                index, scope, selected, choices = self._target(targetRef)
            else:
                if not sessionRef or not scopeRef:
                    raise ReaderError(400, "schema", "sessionRef and scopeRef required")
                index = self._session(sessionRef)
                sid, path, scope = self._get(scopeRef, "scope")
                if (sid, path) != (index.store, index.path):
                    raise ReaderError(409, "ambiguous", "scope/session mismatch")
                if fileEpoch and fileEpoch != index.epoch:
                    raise ReaderError(409, "stale-epoch", "epoch changed; reselect")
                if cursor and not leafRef:
                    expected = self._get(cursor, "event-cursor")[0]
                    if expected[:3] != (index.store, index.path, scope) or expected[4] != index.epoch:
                        raise ReaderError(409, "stale-epoch", "cursor scope/epoch changed")
                    leafRef = self._ref("leaf", expected) if expected[3] is not None else None
                selected, choices = self._path(index, scope, leafRef) if index.status in ("complete", "incomplete-tail", "index-limit") else (None, [])
            path_status = "index-limit" if index.status == "index-limit" else (
                "complete" if selected is not None else "ambiguous" if index.status == "complete" else index.status)
            selected = selected or []
            uid = selected[-1].uuid if selected else None
            identity = (index.store, index.path, scope, uid, index.epoch)
            start = 0
            diagnostic_start = 0
            snapshot_revision = index.revision
            if cursor:
                value = self._get(cursor, "event-cursor")
                expected, start, direction, boundary_revision = value[:4]
                diagnostic_start = value[4] if len(value) > 4 else 0
                if expected != identity:
                    raise ReaderError(409, "stale-epoch", "cursor scope/leaf/epoch mismatch")
                if boundary_revision > index.revision:
                    raise ReaderError(409, "stale", "index revision reset")
                snapshot_revision = boundary_revision
                if direction == "delta":
                    selected, choices = self._extension(index, scope, selected)
                    uid = selected[-1].uuid if selected else None
                    identity = (index.store, index.path, scope, uid, index.epoch)
                    snapshot_revision = index.revision
            # Incomplete history remains browseable, never a complete context/input
            # target. Keep the existing _target/checkpoint/snapshot refusals intact.
            target = self._ref("target", identity) if scope == "main" and (selected or (index.store, index.path, index.epoch) in self.managed_sources) and index.status != "index-limit" else None
            rows, diagnostics, used, end = [], [], 0, start
            for number in range(start, len(selected)):
                record = selected[number]
                row = self._event(index, record, selected, identity)
                size = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
                if size > PAGE_LIMIT - 32 * 1024:
                    row = {"recordRef": row["recordRef"], "kind": record.kind, "status": "response-limit",
                           "bodyBytes": size, "text": None, "limitBytes": PAGE_LIMIT}
                    size = len(json.dumps(row).encode())
                if rows and (len(rows) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 32 * 1024):
                    break
                rows.append(row)
                used += size
                end = number + 1
            # Malformed/unknown boundaries share scope/epoch/snapshot paging;
            # exhaustion of prose does not mean exhaustion of diagnostics.
            boundaries = [r for r in index.records[:snapshot_revision]
                          if r.reason and (r.scope == scope or r.kind == "diagnostic")]
            diagnostic_end = min(diagnostic_start + 100, len(boundaries))
            for record in boundaries[diagnostic_start:diagnostic_end]:
                diagnostics.append({"offset": record.offset, "status": record.reason,
                                    "recordRef": self._ref("record", (index.store, index.path, record.scope, index.epoch, record.uuid, record.offset))})
            more = end < len(selected) or diagnostic_end < len(boundaries)
            return envelope(sessionRef=self._ref("session", (index.store, index.path)),
                            scopeRef=self._scope_ref(index, scope), leafRef=self._ref("leaf", identity),
                            fileEpoch=index.epoch, targetRef=target, events=rows, branches=choices,
                            traces=sorted({r.scope for r in index.records if r.scope != "main"}),
                            diagnostics=diagnostics, indexRevision=index.revision, snapshotRevision=snapshot_revision,
                            status=path_status, hasMore=more,
                            indexLimit={"status": "index-limit", "message": "Later history not indexed; only the indexed prefix is available.",
                                        "indexedRecords": len(index.records), "indexedBytes": index.offset,
                                        "sourceBytes": index.signature[2], "summaryBytes": index.summary_bytes,
                                        "summaryLimitBytes": self.summary_limit, "recordLimit": self.index_records}
                                       if index.status == "index-limit" else None,
                            change="append" if cursor and direction == "delta" else "snapshot",
                            nextCursor=self._ref("event-cursor", (identity, end, "forward", snapshot_revision, diagnostic_end)) if more else None,
                            deltaCursor=self._ref("event-cursor", (identity, len(selected), "delta", snapshot_revision, len(boundaries))) if selected else None)

    def _join(self, index, call_record, call, selected):
        candidates = [(r, c) for r in selected for c in r.calls if c["id"] == call["id"]]
        results = [(r, b) for r in selected for b in r.results if b["id"] == call["id"]]
        if len(candidates) != 1 or len(results) > 1:
            return "ambiguous", None
        if not results:
            return "pending-or-missing", None
        result, block = results[0]
        if block["source"] is not None and block["source"] != call_record.uuid:
            return "ambiguous", None
        return "error" if block["error"] else "stored", (result, block)

    def _event(self, index, record, selected, identity):
        if record.kind not in ("user", "assistant"):
            self._stable(index)
            return {"recordRef": self._ref("record", (index.store, index.path, record.scope, index.epoch, record.uuid, record.offset)),
                    "uuid": record.uuid, "kind": record.kind, "scope": record.scope,
                    "status": record.reason or "metadata", "text": "", "textBytes": 0,
                    "calls": [], "orphanResults": [], "replays": record.replay}
        text, root = self._read(index, record)
        fields = root.members()
        prose = self._prose(fields, fields["message"].members(), record, main_only=False) if record.kind in ("user", "assistant") else ""
        size = len(prose.encode("utf-8"))
        calls = []
        for call in record.calls:
            status, result = self._join(index, record, call, selected)
            cref = self._ref("call", (identity, record.uuid, call["block"], call["id"]))
            calls.append({**call, "callRef": cref, "status": status,
                          "outputBytes": result[1]["outputBytes"] if result else None})
        orphans = [b["id"] for b in record.results if not any(c["id"] == b["id"] for r in selected for c in r.calls)]
        return {"recordRef": self._ref("record", (index.store, index.path, record.scope, index.epoch, record.uuid, record.offset)),
                "uuid": record.uuid, "kind": record.kind, "scope": record.scope,
                "status": "body-limit" if size > BODY_LIMIT else record.reason or "stored",
                "text": prose if size <= BODY_LIMIT else None, "textBytes": size,
                "calls": calls, "orphanResults": orphans, "replays": record.replay}

    # @beacon[
    #   id=opc-pane@qualify_native_source,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Controller-only observed-version promotion for one exact native source/epoch/logical prefix; preserve parser/layout refusals and general operation bounds, never global version support or an HTTP flag.,
    # ]
    def qualify_native_source(self, previous, version):
        """Controller-only observed-layout promotion, scoped to original incarnation.

        No HTTP root/version flag; a replacement or evicted epoch loses promotion.
        Source witnesses are rechecked through the existing native reader before
        changing ONLY unsupported-version diagnostics in that exact cached source.
        """
        with self.lock:
            matches = [(sid, c) for sid, c in self.stores.items() if c.get("native") and
                       c["root"] in Path(previous["transcript"]).resolve().parents]
            if len(matches) != 1:
                raise ReaderError(409, "ambiguous", "qualified native index unavailable")
            sid, config = matches[0]
            path = Path(previous["transcript"])
            if path.stem != previous["session"] or self.probe_version != version:
                raise ReaderError(409, "identity", "qualified native source identity unavailable")
            index = self._index(sid, path)
            selected, choices = self._path(index, "main")
            if (index.epoch != previous["fileEpoch"] or index.status != "complete" or not selected or
                    len(choices) != 1 or len(selected) < previous["count"] or
                    any(r.kind in ("user", "assistant") and r.version != version for r in selected) or
                    any(r.reason and r.reason != "unsupported-version:" + version for r in selected)):
                raise ReaderError(409, "stale-epoch", "qualified native source incarnation/layout unavailable")
            prefix = digest(json.dumps([[r.uuid, r.hash] for r in selected][:previous["count"]],
                                       separators=(",", ":")).encode())
            if prefix != previous["chainHash"]:
                raise ReaderError(409, "stale-epoch", "qualified native logical prefix changed")
            self.qualified_sources = {k: v for k, v in self.qualified_sources.items()
                                      if k[1] != path and k in {(i.store, i.path, i.epoch) for i in self.files.values()}}
            self.qualified_sources[(index.store, index.path, index.epoch)] = version
            for row in index.records:
                if row.reason == "unsupported-version:" + version:
                    row.reason = None
            self._stable(index)

    def restrict_owned_scope(self, transcript, session):
        """Isolated coordinator: discovery and indexed reads see only its bound UUID.

        Never an HTTP/config root option. Normal reader behavior is unchanged.
        Return the previous restriction so the owned ephemeral server can restore
        it when closed; the transcript itself is never copied or modified.
        """
        with self.lock:
            path = Path(transcript)
            matches = [(sid, c) for sid, c in self.stores.items() if c.get("native") and
                       c["root"] in path.resolve().parents]
            if len(matches) != 1 or path.stem != session:
                raise ReaderError(403, "contained", "exact managed native source required")
            with open_contained(matches[0][1]["root"], path):
                pass
            previous = self.owned_scope
            self.owned_scope = (matches[0][0], path)
            return previous

    # @beacon[
    #   id=opc-pane@adopt_qualified_source,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Controller-private qualified-generation adoption: revalidate configured native store and file incarnation plus complete byte/logical/version witnesses; issue fresh target/epoch identities rather than copying browser handles.,
    # ]
    def adopt_qualified_source(self, previous, version):
        """Consume a controller-validated FINAL proof, never a browser selector.

        Cache identities and probe_version are not authority in a distinct reader.
        Keep this reader's epoch/handles; only the exact witnessed layout is promoted.
        """
        with self.lock:
            sid = previous["storeKey"]
            config = self.stores.get(sid)
            path = Path(previous["transcript"])
            if (not config or not config.get("native") or str(config["root"]) != previous["storeRoot"] or
                    not path.is_absolute() or path.stem != previous["session"] or
                    path.resolve() != path or config["root"] not in path.parents):
                raise ReaderError(409, "identity", "qualified configured native source unavailable")
            witness = previous["sourceWitness"]
            with open_contained(config["root"], path) as stream:
                st = os.fstat(stream.fileno())
                if (list((st.st_dev, st.st_ino)) != witness["incarnation"] or
                        type(witness["offset"]) is not int or witness["offset"] <= 0 or st.st_size < witness["offset"]):
                    raise ReaderError(409, "stale-epoch", "qualified file replaced/truncated")
                prefix = hashlib.sha256()
                remaining = witness["offset"]
                while remaining:
                    block = stream.read(min(SCAN_BYTES, remaining))
                    if not block:
                        raise ReaderError(409, "stale-epoch", "qualified byte prefix unavailable")
                    prefix.update(block); remaining -= len(block)
                if prefix.hexdigest() != witness["prefixHash"]:
                    raise ReaderError(409, "stale-epoch", "qualified byte prefix rewritten")
            self.inventory.setdefault((sid, path), {"session": previous["session"], "sequence": 0,
                "cwd": "unknown", "title": previous["session"], "status": "indexing"})
            index = self._index(sid, path)
            selected, choices = self._path(index, "main")
            count = previous["count"]
            chain = [[r.uuid, r.hash] for r in selected or []]
            if (list(index.signature[:2]) != witness["incarnation"] or
                    index.status != "complete" or not selected or len(choices) != 1 or
                    type(count) is not int or count <= 0 or len(chain) < count or
                    chain[:count] != previous["chain"] or
                    digest(json.dumps(chain[:count], separators=(",", ":")).encode()) != previous["chainHash"] or
                    any(r.kind in ("user", "assistant") and r.version != version for r in selected) or
                    any(r.reason and r.reason != "unsupported-version:" + version for r in selected)):
                raise ReaderError(409, "unsupported", "qualified logical prefix/version/layout changed")
            self._stable(index)
            self.qualified_sources[(index.store, index.path, index.epoch)] = version
            for row in index.records:
                if row.reason == "unsupported-version:" + version:
                    row.reason = None
            target = self._ref("target", (index.store, index.path, "main", selected[-1].uuid, index.epoch))
            return self.operation_checkpoint(target, str(path), previous["session"])

    # @beacon[
    #   id=opc-pane@adopt_managed_source,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Controller-private build/self-check adoption for one contained native conversation, including a fresh empty root; validate layout and prior incarnation/prefix, issue fresh handles and accept same-major record versions only in this source.,
    # ]
    def adopt_managed_source(self, transcript, session, version, previous=None):
        with self.lock:
            path = Path(transcript)
            matches = [(sid, c) for sid, c in self.stores.items() if c.get("native") and c["root"] in path.resolve().parents]
            if (len(matches) != 1 or not path.is_absolute() or path.resolve() != path or
                    path.stem != session or "subagents" in path.parts or not UUID.fullmatch(session) or
                    not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)):
                raise ReaderError(409, "identity", "managed native conversation identity unavailable")
            sid, config = matches[0]
            if previous:
                if previous["session"] != session or previous["transcript"] != transcript or previous["storeRoot"] != str(config["root"]):
                    raise ReaderError(409, "identity", "managed source changed during reader adoption")
                witness = previous["sourceWitness"]
                if witness["incarnation"] is not None:
                    with open_contained(config["root"], path) as stream:
                        st = os.fstat(stream.fileno())
                        if [st.st_dev, st.st_ino] != witness["incarnation"] or st.st_size < witness["offset"]:
                            raise ReaderError(409, "stale-epoch", "managed file replaced/truncated")
                        prefix, remaining = hashlib.sha256(), witness["offset"]
                        while remaining:
                            block = stream.read(min(SCAN_BYTES, remaining))
                            if not block:
                                raise ReaderError(409, "stale-epoch", "managed prefix unavailable")
                            prefix.update(block); remaining -= len(block)
                        if prefix.hexdigest() != witness["prefixHash"]:
                            raise ReaderError(409, "stale-epoch", "managed byte prefix rewritten")
            self.inventory.setdefault((sid, path), {"session": session, "sequence": 0, "cwd": "unknown", "title": session, "status": "indexing"})
            try:
                index = self._index(sid, path)
            except ReaderError as e:
                if e.status != "missing":
                    raise
                index = self.files[(sid, path)]
                if index.signature is not None or index.records:
                    raise
                index.status = "complete"
            selected, choices = self._path(index, "main") if index.signature is not None else ([], [])
            if selected is None and not choices and not index.records:
                selected = []
            if (index.status != "complete" or selected is None or len(choices) > 1 or
                    any(r.kind in ("user", "assistant") and (not r.version or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", r.version) or
                        r.version.split(".")[0] != version.split(".")[0]) for r in selected) or
                    any(r.reason and r.reason != "unsupported-version:" + str(r.version) for r in index.records)):
                raise ReaderError(409, "unsupported", "managed source layout/version/main path unavailable")
            chain = [[r.uuid, r.hash] for r in selected]
            if previous and (chain[:previous["count"]] != previous["chain"] or len(chain) < previous["count"]):
                raise ReaderError(409, "stale-epoch", "managed logical prefix changed")
            resident = {(i.store, i.path, i.epoch) for i in self.files.values()}
            self.managed_sources = {k: v for k, v in self.managed_sources.items() if k in resident}
            self.managed_sources[(sid, path, index.epoch)] = version
            for row in index.records:
                if row.reason == "unsupported-version:" + str(row.version):
                    row.reason = None
            target = self._ref("target", (sid, path, "main", selected[-1].uuid if selected else None, index.epoch))
            return self.operation_checkpoint(target, transcript, session)

    # @beacon[
    #   id=opc-pane@operation_checkpoint,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Controller-only acceptance witness: exact original main path/epoch/prefix and NEW full human hashes; private receipt recovery never copies old browser epochs into the current reader, including fresh empty roots.,
    # ]
    def operation_checkpoint(self, target_ref, transcript, session, previous=None, expected_text=None):
        """Metadata only; never another parser/body store or a browser path route.

        The selected target may be an ancestor of the current unique main leaf.
        Every prior logical record/hash must still be its prefix. Replays do not
        create candidates, and filtered mixed user content cannot acknowledge input.
        """
        with self.lock:
            recovered_epoch = None
            try:
                index, scope, pinned, _ = self._target(target_ref)
            except ReaderError as error:
                if not previous or error.status != "stale":
                    raise
                # Only the controller's PRIVATE durable witness can restore a
                # lost cache handle. No public request can select a filesystem path.
                config = self.stores.get(previous["storeKey"])
                if (not config or not config.get("native") or str(config["root"]) != previous["storeRoot"] or
                        previous["session"] != session or previous["transcript"] != transcript or
                        previous["targetRef"] != target_ref):
                    raise ReaderError(409, "identity", "original durable native store identity unavailable")
                self.inventory.setdefault((previous["storeKey"], Path(transcript)), {
                    "session":session, "sequence":0, "cwd":"unknown", "title":session, "status":"indexing"})
                index = self._index(previous["storeKey"], Path(transcript))
                if index.status != "complete":
                    raise ReaderError(409, "indexing", "restored native index still incomplete")
                witness = previous.get("recoveryWitness", previous["sourceWitness"])
                if witness["incarnation"] is None and (previous["count"] != 0 or witness["offset"] != 0 or
                        witness["prefixHash"] != hashlib.sha256(b"").hexdigest()):
                    raise ReaderError(409, "stale-epoch", "invalid original empty-root source witness")
                still_empty = (index.signature is None and witness["incarnation"] is None and
                               (index.store, index.path, index.epoch) in self.managed_sources)
                if not still_empty:
                    with open_contained(config["root"], Path(transcript)) as f:
                        st = os.fstat(f.fileno())
                        if witness["incarnation"] is not None and ([st.st_dev, st.st_ino] != witness["incarnation"] or st.st_size < witness["offset"]):
                            raise ReaderError(409, "stale-epoch", "original file incarnation replaced/truncated")
                        prefix = hashlib.sha256()
                        remaining = witness["offset"]
                        while remaining:
                            block = f.read(min(SCAN_BYTES, remaining))
                            if not block:
                                raise ReaderError(409, "stale-epoch", "original prefix unavailable")
                            prefix.update(block); remaining -= len(block)
                        if prefix.hexdigest() != witness["prefixHash"]:
                            raise ReaderError(409, "stale-epoch", "original durable byte prefix changed")
                # Incarnation/prefix/record hashes prove the SAME epoch; do not
                # invent acceptance from merely equal text in a new file/run.
                # Echo it only in this PRIVATE original-operation witness. The
                # new reader's live epoch/targets remain fresh and independently valid.
                recovered_epoch = previous["fileEpoch"]
                scope = "main"
                leaf = self._ref("leaf", (index.store, index.path, scope, previous["targetLeafUuid"], index.epoch))
                pinned, _ = self._path(index, scope, leaf)
            if (scope != "main" or not self.stores[index.store].get("native") or
                    str(index.path) != transcript or index.session != session):
                raise ReaderError(409, "identity", "operation requires exact bound native main target")
            if index.status != "complete":
                raise ReaderError(409, "indexing", "complete native operation index required")
            selected, choices = self._path(index, "main")
            managed = (index.store, index.path, index.epoch) in self.managed_sources
            if selected is None or len(choices) > 1 or (not selected and not managed) or selected[:len(pinned)] != pinned:
                raise ReaderError(409, "ambiguous", "operation main path is not uniquely extending target")
            if any(r.reason for r in selected):
                raise ReaderError(409, "unsupported", "operation path contains unsupported records")
            chain = [[r.uuid, r.hash] for r in selected]
            base = previous["count"] if previous else len(chain)
            prefix = digest(json.dumps(chain[:base], separators=(",", ":")).encode())
            full_identity = {"storeRef": self.stores[index.store]["ref"],
                             "sessionRef": self._ref("session", (index.store, index.path)), "scope": scope, "targetRef": target_ref,
                             "session": session, "transcript": transcript, "fileEpoch": recovered_epoch or index.epoch,
                             "storeKey": index.store, "storeRoot": str(index.root), "targetLeafUuid": pinned[-1].uuid if pinned else None}
            if previous:
                # Opaque store/session handles are cache-local; the durable store,
                # UUID/path/incarnation and complete byte/logical prefix are authority.
                full_identity.update(storeRef=previous["storeRef"], sessionRef=previous["sessionRef"])
            if previous and (any(previous[k] != v for k, v in full_identity.items()) or
                             base > len(chain) or previous["chainHash"] != prefix):
                raise ReaderError(409, "stale-epoch", "original operation path/epoch/logical prefix changed")
            eligible, assistants = [], []
            for position, record in enumerate(selected):
                if record.kind not in ("user", "assistant") or record.calls or record.results:
                    continue
                wire, tree = self._read(index, record)
                fields = tree.members()
                message = fields["message"].members()
                text = self._prose(fields, message, record)
                content = message["content"]
                pure = content.kind == "string" or (content.kind == "array" and all(
                    scalar(b.members(), "type", "string") == "text" for b in content.children))
                full = content.scalar if content.kind == "string" else "\n\n".join(
                    scalar(b.members(), "text", "string", default="") for b in content.children
                    if scalar(b.members(), "type", "string") == "text") if content.kind == "array" else None
                if not text or not pure or text != (unwrap_paste(full) if record.kind == "user" else full):
                    continue
                raw = text.encode("utf-8", "strict")
                if len(raw) > BODY_LIMIT:
                    raise ReaderError(413, "body-limit", "full operation prose exceeds reader bound")
                witness = {"uuid": record.uuid, "hash": record.hash, "offset": record.offset,
                           "position": position, "textHash": digest(raw),
                           "recordRef": self._ref("record", (index.store, index.path, record.scope,
                                                           index.epoch, record.uuid, record.offset)),
                           "exactText": expected_text is not None and text == expected_text}
                if record.kind == "user":
                    # Queued/delayed-origin rows are not a production acceptance witness.
                    if scalar(fields, "promptSource", "string") != "queued":
                        eligible.append(witness)
                else:
                    assistants.append({**witness, "endTurn": scalar(message, "stop_reason", "string") == "end_turn"})
            self._stable(index)
            return {**full_identity, "count": len(chain), "chain": chain,
                    "chainHash": digest(json.dumps(chain, separators=(",", ":")).encode()),
                    "sourceWitness": {"incarnation":list(index.signature[:2]) if index.signature is not None else None, "offset":index.offset,
                                      "prefixHash":index.prefix_hash.hexdigest()},
                    "leafUuid": selected[-1].uuid if selected else None, "eligible": eligible, "assistants": assistants,
                    # The last conversation record. Claude Code appends system records (stop_hook_summary,
                    # turn_duration) after the reply, so the chain's last record is not the turn's end.
                    "lastActivityPosition": max((n for n, r in enumerate(selected) if r.kind in ("user", "assistant")), default=-1),
                    "cwd": next(iter(index.cwds)) if len(index.cwds) == 1 else "unknown"}

    # @beacon[
    #   id=opc-pane@native_checkpoint,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Controller-only native witness: bounded fresh-run main ancestry/full prose and tool snapshot hashes/counts, exact safe system-ping envelope; never browser paths, arbitrary body logs or transport ACKs.,
    # ]
    def native_checkpoint(self, transcript, session, previous=None):
        """Trusted controller seam, not an HTTP path parameter.

        A checkpoint is metadata plus small, exact prose for the attended probe,
        not a second history store. Fresh smoke is bounded to 1000 records/2 KiB
        per human prompt; the general history reader retains its larger limits.
        """
        path = Path(transcript)
        with self.lock:
            stores = [(sid, c) for sid, c in self.stores.items()
                      if c.get("native") and c["root"] in path.resolve().parents]
            if len(stores) != 1 or path.stem != session or "subagents" in path.parts:
                raise ReaderError(409, "ambiguous", "native checkpoint requires exact main native path")
            sid, config = stores[0]
            # Validate the original path, not only its resolved symlink target.
            self.inventory.setdefault((sid, path), {"session": session, "sequence": 0,
                                                   "cwd": "unknown", "title": session, "status": "indexing"})
            try:
                with open_contained(config["root"], path):
                    pass
                index = self._index(sid, path)
            except ReaderError as e:
                # Fresh native SessionStart may precede creation of its JSONL.
                # Preserve ONE empty FileEpoch in the same index, never create or
                # repair source history. Once any file existed, missing is an outage.
                if e.status != "missing":
                    raise
                index = self.files.setdefault((sid, path), FileIndex(path, config["root"], session, sid))
                if index.signature is not None or index.records or (previous and previous["count"]):
                    raise
                index.status = "complete"
            if index.status != "complete" or len(index.records) > 1000:
                raise ReaderError(409, "indexing", "complete bounded fresh-run native index required")
            if any(r.reason and r.reason != "unsupported-version:" + str(self.probe_version) for r in index.records):
                raise ReaderError(409, "unsupported", "native probe has unsupported/malformed records")
            selected, choices = self._path(index, "main") if index.signature is not None else ([], [])
            if selected is None:
                # Ambiguity is two or more competing leaves. A file holding only session bookkeeping
                # (Claude Code 2.1.2xx writes title/mode/... lines before the first prompt) is an
                # empty conversation, not an ambiguous one.
                if choices:
                    raise ReaderError(409, "ambiguous", "native main ancestry is ambiguous")
                selected = []
            chain = [(r.uuid, r.hash) for r in selected]
            count = previous["count"] if previous else len(chain)
            prefix = digest(json.dumps(chain[:count], separators=(",", ":")).encode())
            if previous and (previous["fileEpoch"] != index.epoch or previous["count"] > len(chain) or
                             previous["chainHash"] != prefix or previous["transcript"] != str(path) or
                             previous["session"] != session):
                raise ReaderError(409, "stale-epoch", "native pre-operation ancestry changed")
            prose, calls = [], []
            for position, record in enumerate(selected):
                if record.kind not in ("user", "assistant"):
                    continue
                wire, tree = self._read(index, record)
                fields = tree.members()
                message = fields["message"].members()
                text = self._prose(fields, message, record)
                if text and not record.calls and not record.results:
                    if len(text.encode()) > 8192:
                        raise ReaderError(413, "body-limit", "bounded native probe prose exceeded")
                    # User acceptance must be the complete content, not a filtered
                    # mixed array which happens to contain the intended substring.
                    content = message["content"]
                    pure = content.kind == "string" or all(
                        scalar(b.members(), "type", "string") == "text" for b in content.children)
                    full = content.scalar if content.kind == "string" else "\n\n".join(
                        scalar(b.members(), "text", "string", default="") for b in content.children
                        if scalar(b.members(), "type", "string") == "text")
                    if record.kind == "assistant" or (pure and unwrap_paste(full) == text):
                        prose.append({"uuid": record.uuid, "hash": record.hash, "offset": record.offset,
                                      "position": position, "kind": record.kind, "text": text,
                                      "textHash": digest(text.encode()),
                                      "endTurn": scalar(message, "stop_reason", "string") == "end_turn"})
                for call in record.calls:
                    status, result = self._join(index, record, call, selected)
                    block = message["content"].children[call["block"]].members()
                    inp = projection(wire, block.get("input"))
                    # The private checkpoint carries hashes/counts, not arbitrary
                    # tool bodies. Only the harmless system-ping envelope is used
                    # by preflight. Opaque duplicate payloads still remain legal
                    # raw data; ambiguous envelopes cannot qualify the probe.
                    verb, empty_params = None, False
                    try:
                        payload = block["input"].members()
                        candidate = scalar(payload, "verb", "string")
                        verb = "ping" if candidate == "ping" and call["name"] == "mcp__workflowy__system" else None
                        empty_params = (set(payload) == {"verb", "params"} and
                                        payload["params"].kind == "object" and not payload["params"].children)
                    except (KeyError, ValueError):
                        pass
                    out = None
                    if result:
                        result_wire, result_tree = self._read(index, result[0])
                        result_block = result_tree.members()["message"].members()["content"].children[result[1]["block"]].members()
                        out = result_projection(result_wire, result_block.get("content"))
                    calls.append({"name": call["name"], "status": status,
                                  "uuid": record.uuid, "id": call["id"],
                                  "resultUuid": result[0].uuid if result else None,
                                  "verb": verb, "emptyParams": empty_params,
                                  "inputBytes": len(inp.encode()) if inp is not None else None,
                                  "outputBytes": len(out.encode()) if out is not None else None,
                                  "inputHash": digest(inp.encode()) if inp is not None else None,
                                  "outputHash": digest(out.encode()) if out is not None else None})
            interrupt = self._rejected_turn_end(index, selected)
            if index.signature is not None:
                self._stable(index)
            return {"session": session, "transcript": str(path), "fileEpoch": index.epoch,
                    "count": len(chain), "chainHash": digest(json.dumps(chain, separators=(",", ":")).encode()),
                    "lastActivityPosition": max((n for n, r in enumerate(selected) if r.kind in ("user", "assistant")), default=-1),
                    "cwd": next(iter(index.cwds)) if len(index.cwds) == 1 else "unknown",
                    "prose": prose, "calls": calls, "interrupt": interrupt}

    INTERRUPT_MARKER = "[Request interrupted by user for tool use]"

    def _rejected_turn_end(self, index, selected):
        """The native end of a turn whose tool call the human rejected, or None.

        Claude Code fires NO Stop hook when the human answers No to a permission
        dialog: the turn is interrupted. Its only native end-of-turn evidence is
        the transcript tail, exactly: the assistant tool_use (stop_reason
        tool_use) -> the user tool_result marked toolDenialKind user-rejected for
        that call -> the synthetic "[Request interrupted by user for tool use]"
        user record -> system turn_duration as the LAST chained record. Anything
        else (a later record, another shape, Esc mid-generation) is not this proof.
        """
        # `selected` IS the parent chain, so adjacency here is native linkage. Claude Code may chain
        # attachment records (reminders, hook context) between the pieces; they carry no turn activity.
        anchors = [(n, r) for n, r in enumerate(selected) if r.kind != "attachment"][-4:]
        if len(anchors) < 4 or anchors[-1][0] != len(selected) - 1:
            return None
        (call_at, call_rec), (result_at, result_rec), (marker_at, marker_rec), (end_at, end_rec) = anchors
        if (call_rec.kind, result_rec.kind, marker_rec.kind, end_rec.kind) != ("assistant", "user", "user", "system"):
            return None
        if not call_rec.calls or len(result_rec.results) != 1 or marker_rec.calls or marker_rec.results:
            return None
        try:
            end = self._read(index, end_rec)[1].members()
            if scalar(end, "subtype", "string") != "turn_duration":
                return None
            marker = self._read(index, marker_rec)[1].members()
            if scalar(marker, "isMeta", default=False) or "origin" in marker:
                return None
            content = marker["message"].members()["content"]
            if content.kind == "string":
                text = content.scalar
            elif len(content.children) == 1 and scalar(content.children[0].members(), "type", "string") == "text":
                text = scalar(content.children[0].members(), "text", "string")
            else:
                return None
            if text != self.INTERRUPT_MARKER:
                return None
            result = self._read(index, result_rec)[1].members()
            outcome = result_rec.results[0]
            if (scalar(result, "toolDenialKind", "string") != "user-rejected" or
                    outcome["source"] != call_rec.uuid or outcome["id"] not in {c["id"] for c in call_rec.calls}):
                return None
            call = self._read(index, call_rec)[1].members()
            if scalar(call["message"].members(), "stop_reason", "string") != "tool_use":
                return None
        except (KeyError, ValueError, TypeError):
            return None
        return {"callPosition": call_at, "resultPosition": result_at, "markerPosition": marker_at, "endPosition": end_at,
                "callId": outcome["id"], "callUuid": call_rec.uuid, "endUuid": end_rec.uuid}

    # @beacon[
    #   id=opc-pane@native_fixture,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Acquired-probe sanitizer: original source/snapshot hashes and a minimal typed field-layout fixture; no private prose/tool bodies, no claimed giant/branch/offload proof.,
    # ]
    def native_fixture(self, transcript, session):
        """Minimal sanitized FIELD-LAYOUT projection, never original native bytes.

        Private probe output only; a worker must review/commit any acquired fixture
        separately. Unknown shapes remain refused by native_checkpoint.
        """
        with self.lock:
            cp = self.native_checkpoint(transcript, session)
            matches = [i for i in self.files.values() if str(i.path) == transcript and i.session == session]
            if len(matches) != 1:
                raise ReaderError(409, "ambiguous", "native fixture source unavailable")
            index = matches[0]
            selected, _ = self._path(index, "main")
            if not selected or len(selected) > 50:
                raise ReaderError(413, "body-limit", "minimal native probe fixture bound")
            ids = {r.uuid: f"00000000-0000-4000-8000-{n + 100:012d}" for n, r in enumerate(selected)}
            calls, rows, sizes, providers = {}, [], [], {}
            fixture_session = "00000000-0000-4000-8000-000000000001"
            for record in selected:
                wire, root = self._read(index, record)
                fields = root.members()
                if record.kind not in ("user", "assistant", "system", "attachment"):
                    continue
                row = {"type": record.kind, "sessionId": fixture_session, "uuid": ids[record.uuid],
                       "parentUuid": ids.get(record.parent), "cwd": "/sanitized/native", "isSidechain": False,
                       "version": scalar(fields, "version", "string")}
                if "origin" in fields:
                    origin = scalar(fields["origin"].members(), "kind", "string")
                    if origin is not None:
                        row["origin"] = {"kind": origin}
                if "sourceToolAssistantUUID" in fields:
                    row["sourceToolAssistantUUID"] = ids.get(scalar(fields, "sourceToolAssistantUUID", "string"))
                if record.kind in ("user", "assistant"):
                    message = fields["message"].members()
                    content = message["content"]
                    if content.kind == "string":
                        projected = "sanitized native prose" if content.scalar else ""
                    else:
                        projected = []
                        for block in content.children:
                            b = block.members()
                            kind = scalar(b, "type", "string")
                            value = {"type": kind}
                            if kind == "text":
                                value["text"] = "sanitized native prose" if scalar(b, "text", "string") else ""
                            elif kind == "tool_use":
                                call = scalar(b, "id", "string")
                                value.update(id=calls.setdefault(call, "native-call-" + str(len(calls))), name=scalar(b, "name", "string"))
                                if "input" in b:
                                    inp = b["input"]
                                    value["input"] = ({"sanitized": True} if inp.kind == "object" else [] if inp.kind == "array" else
                                                      "sanitized input" if inp.kind == "string" else 0 if inp.kind == "number" else inp.scalar)
                                    raw = projection(wire, inp)
                                    sizes.append({"call": value["id"], "inputBytes": len(raw.encode()), "inputHash": digest(raw.encode())})
                            elif kind == "tool_result":
                                call = scalar(b, "tool_use_id", "string")
                                value["tool_use_id"] = calls.setdefault(call, "native-call-" + str(len(calls)))
                                if "content" in b:
                                    result = b["content"]
                                    if result.kind == "array":
                                        value["content"] = []
                                        for item in result.children:
                                            typ = scalar(item.members(), "type", "string")
                                            value["content"].append({"type": typ, "text": "sanitized result"} if typ == "text" else
                                                                    {"type": typ, "sanitized": True})
                                    else:
                                        value["content"] = "sanitized result" if result.kind == "string" and result.scalar else result.scalar
                                    raw = result_projection(wire, result)
                                    sizes.append({"call": value["tool_use_id"], "outputBytes": len(raw.encode()), "outputHash": digest(raw.encode())})
                                if "is_error" in b:
                                    value["is_error"] = scalar(b, "is_error")
                            elif kind in ("thinking", "redacted_thinking"):
                                # No private reasoning/signatures in the acquired fixture.
                                value = {"type": "redacted_thinking"}
                            projected.append(value)
                    row["message"] = {"role": record.kind, "content": projected}
                    if "id" in message:
                        provider = scalar(message, "id", "string")
                        row["message"]["id"] = providers.setdefault(provider, "sanitized-provider-" + str(len(providers)))
                    if "stop_reason" in message:
                        row["message"]["stop_reason"] = scalar(message, "stop_reason")
                rows.append(row)
            self._stable(index)
            return {"origin": "actual native probe; sanitized field-layout projection, NOT original bytes",
                    "sourceHash": index.prefix_hash.hexdigest(), "fileEpoch": cp["fileEpoch"],
                    "records": rows, "rawSnapshotEvidence": sizes,
                    "limitations": "No giant/branch/subagent/offload proof; thinking removed; tool bodies sanitized"}

    def validate_target(self, targetRef):
        with self.lock:
            index, scope, selected, _ = self._target(targetRef)
            return envelope(targetRef=targetRef, fileEpoch=index.epoch, scopeRef=self._scope_ref(index, scope),
                            leafUuid=selected[-1].uuid if selected else None, indexRevision=index.revision, status="valid")

    def context(self, targetRef, targetRevision, budgetBytes=50 * 1024):
        if type(budgetBytes) is not int or not 5 * 1024 <= budgetBytes <= 400 * 1024:
            raise ReaderError(400, "schema", "native context budget must be 5–400 KiB")
        if type(targetRevision) is not int or not 0 <= targetRevision <= 2**53 - 1:
            raise ReaderError(400, "schema", "invalid targetRevision")
        with self.lock:
            index, scope, selected, _ = self._target(targetRef)
            if scope != "main":
                raise ReaderError(409, "ambiguous", "context requires main path")
            pinned_uid = selected[-1].uuid if selected else None
            if not selected and (index.store, index.path, index.epoch) in self.managed_sources:
                # A controller-issued fresh root is a live conversation anchor,
                # not a historical leaf. Read its ONE unique extension; refuse a
                # fork rather than guess. The echoed target identity remains root.
                selected, _ = self._extension(index, scope, selected)
            blocks, users, diagnostics = [], 0, []
            for record in reversed(selected):
                if record.kind not in ("user", "assistant"):
                    diagnostics.append({"uuid": record.uuid, "reason": "control-or-metadata"})
                    continue
                text, root = self._read(index, record)
                fields = root.members()
                prose = self._prose(fields, fields["message"].members(), record)
                if not prose or record.reason or record.prose_bytes > BODY_LIMIT:
                    diagnostics.append({"uuid": record.uuid, "reason": record.reason or "excluded-or-body-limit"})
                    continue
                label = "[USER]" if record.kind == "user" else "[ASSISTANT]"
                block = label + "\n" + prose
                existing = len("\n\n---\n\n".join(reversed(blocks)).encode("utf-8"))
                separator = 7 if blocks else 0
                room = budgetBytes - existing - separator
                if len(block.encode("utf-8")) > room:
                    remaining = room - len((label + "\n…").encode("utf-8"))
                    if remaining > 0:
                        blocks.append(label + "\n…" + utf8_tail(prose, remaining))
                        users += record.kind == "user"
                    break
                blocks.append(block)
                users += record.kind == "user"
            result = "\n\n---\n\n".join(reversed(blocks))
            self._stable(index)  # replacement during projection must not publish a usable context witness
            return envelope(targetRef=targetRef, targetRevision=targetRevision,
                            storeRef=self.stores[index.store]["ref"],
                            leafRef=self._ref("leaf", (index.store, index.path, scope, pinned_uid, index.epoch)),
                            sessionRef=self._ref("session", (index.store, index.path)),
                            scopeRef=self._scope_ref(index, scope), fileEpoch=index.epoch,
                            leafUuid=pinned_uid, indexRevision=index.revision,
                            text=result, bytes=len(result.encode("utf-8")), turns=len(blocks), users=users,
                            readAt=int(time.time() * 1000), exclusions=diagnostics[:100], status="stored")

    def snapshot(self, callRef, fileEpoch):
        with self.lock:
            identity, uid, number, callid = self._get(callRef, "call")
            sid, path, scope, leaf, epoch = identity
            index = self._index(sid, path)
            if epoch != fileEpoch or epoch != index.epoch:
                raise ReaderError(409, "stale-epoch", "call witness changed; reselect")
            selected, _ = self._path(index, scope, self._ref("leaf", identity))
            selected, _ = self._extension(index, scope, selected)
            if index.status not in ("complete", "incomplete-tail"):
                raise ReaderError(409, "indexing", "selected snapshot unavailable during indexing")
            matches = [(r, c) for r in selected for c in r.calls if (r.uuid, c["block"], c["id"]) == (uid, number, callid)]
            if len(matches) != 1:
                raise ReaderError(409, "ambiguous", "call witness unavailable")
            record, call = matches[0]
            text, root = self._read(index, record)
            block = root.members()["message"].members()["content"].children[number].members()
            inp = projection(text, block.get("input"))
            status, result = self._join(index, record, call, selected)
            out, artifact = None, None
            if result:
                rr, rb = result
                wire, tree = self._read(index, rr)
                resultblock = tree.members()["message"].members()["content"].children[rb["block"]].members()
                out = result_projection(wire, resultblock.get("content"))
                # Synthetic-v1 metadata is policy evidence only; no undocumented native regex.
                saved = resultblock.get("savedArtifact")
                if saved and scalar(tree.members(), "version", "string") == "synthetic-v1":
                    metadata = saved.members()
                    rel = scalar(metadata, "relativePath", "string")
                    completeness = scalar(metadata, "completeness", "string")
                    if rel and completeness in ("full", "limited"):
                        artifact_path = index.path.parent / "tool-results" / rel
                        artifact = self._ref("artifact", (callRef, epoch, artifact_path, completeness))
            counts = [None if value is None else len(value.encode("utf-8")) for value in (inp, out)]
            if sum(v or 0 for v in counts) > BODY_LIMIT:
                raise ReaderError(413, "body-limit", "combined stored snapshot exceeds 8 MiB; not cropped")
            return envelope(callRef=callRef, fileEpoch=epoch, input=inp, output=out,
                            inputBytes=counts[0], outputBytes=counts[1], status=status,
                            inputAvailability="stored" if inp is not None else "missing",
                            outputAvailability="stored" if out is not None else status,
                            caption="stored", artifactRef=artifact, provenance="recorded-jsonl")

    def artifact(self, artifactRef, callRef, fileEpoch):
        with self.lock:
            expected, epoch, path, completeness = self._get(artifactRef, "artifact")
            if (expected, epoch) != (callRef, fileEpoch):
                raise ReaderError(409, "ambiguous", "artifact call/epoch witness mismatch")
            self.snapshot(callRef, fileEpoch)
            identity = self._get(callRef, "call")[0]
            index = self.files[(identity[0], identity[1])]
            approved = index.path.parent / "tool-results"
            # Root walk must also validate the project/tool-results directory components.
            if approved not in path.parents:
                raise ReaderError(403, "containment", "artifact outside approved tool-results")
            with open_contained(index.root, path) as source:
                if os.fstat(source.fileno()).st_size > SOURCE_LIMIT:
                    raise ReaderError(413, "source-limit", "artifact source exceeds 16 MiB")
                raw = source.read(BODY_LIMIT + 1)
            if len(raw) > BODY_LIMIT:
                raise ReaderError(413, "body-limit", "saved artifact exceeds 8 MiB; not cropped")
            try:
                text = raw.decode("utf-8")
            except UnicodeError as e:
                raise ReaderError(409, "unsupported", "artifact is not UTF-8 text") from e
            return envelope(artifactRef=artifactRef, callRef=callRef, fileEpoch=fileEpoch,
                            text=text, bytes=len(raw), availability="stored", completeness=completeness,
                            caption="saved " + completeness + " artifact; recorded snapshot unchanged")
