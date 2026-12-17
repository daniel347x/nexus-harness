"""Canonical relay artifact files and exact, read-only value retrieval.

Artifact writes fail closed on any lock or I/O error: canonical bytes are fsynced to
a sibling temporary file, atomically replaced onto the target path, and the parent
directory is fsynced. A retained identical file is adopted; conflicting bytes raise
RuntimeError; any OSError propagates explicitly without swallowing.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path


def canonical_json(value) -> bytes:
    """The contract's UTF-8 encoding of a selected non-string JSON value."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def value_bytes(value) -> bytes:
    """Strings hash their decoded UTF-8 bytes; other values hash canonical JSON."""
    return value.encode("utf-8") if isinstance(value, str) else canonical_json(value)


def select_value(value, json_path):
    """Follow object keys and array indices without excerpting the selected value."""
    for component in json_path:
        value = value[component]
    return value


def _fsync_dir(directory: Path) -> None:
    """Fsync a directory descriptor so an atomic rename is durable; fails closed on OSError."""
    dir_fd = os.open(str(directory), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def write_artifact(path: Path, payload: dict) -> dict:
    """Stage canonical bytes beside the destination, fsync file and parent dir, and atomically rename.

    A retained identical file is adopted; a different body is never replaced.
    Every I/O or lock error propagates explicitly (fail closed).
    """
    path = path.expanduser().resolve()
    raw = canonical_json(payload) + b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != raw:
            raise RuntimeError(f"Artifact publication conflict: {path} has different bytes")
    else:
        fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".partial", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            _fsync_dir(path.parent)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    return {"file": str(path), "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest()}


def file_locator(handle: str, key, artifact: dict, payload: dict, json_path: list) -> dict:
    """An exact selected-value locator, distinct from the whole-file artifact digest."""
    raw = value_bytes(select_value(payload, json_path))
    return {"handle": handle, "key": key, "file": artifact["file"],
            "json_path": json_path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


# @beacon[
#   id=relay-file-records@read_locator,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Reads exactly the selected artifact value without writing or starting anything; returns available bytes even on a size or digest mismatch and reports a missing file, unreadable file, or missing path explicitly.,
# ]
def read_locator(locator: dict) -> tuple[bytes | None, str | None]:
    """Read and verify one value; a mismatch reports, never suppresses available output.

    JSON is decoded inside this process. Only the selected value goes to the
    caller, so an agent need not load a whole artifact into its context.
    """
    path = Path(locator["file"])
    try:
        with path.open(encoding="utf-8") as stream:
            payload = json.load(stream)
    except FileNotFoundError:
        return None, f"Evidence file missing: {path}"
    except (OSError, ValueError) as error:
        return None, f"Evidence file unreadable: {path}: {str(error).replace(chr(10), ' ')}"
    try:
        raw = value_bytes(select_value(payload, locator["json_path"]))
    except (KeyError, IndexError, TypeError) as error:
        return None, f"Evidence value missing: {path} at {locator['json_path']}: {error}"
    differences = []
    if len(raw) != locator["bytes"]:
        differences.append(f"bytes expected {locator['bytes']}, found {len(raw)}")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != locator["sha256"]:
        differences.append(f"sha256 expected {locator['sha256']}, found {digest}")
    return raw, (f"Evidence differs: {path}: " + "; ".join(differences)) if differences else None
