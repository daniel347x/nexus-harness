#!/usr/bin/env python3
"""Contract C (§3) shared command receipt builder, emitter and reader.

Under `--json`, each named command boundary prints one compact JSON object as
the last nonempty line of stdout on its existing controlled return paths:

    {"receipt":1,"outcome":"ok","session":null,"socket":null,"agent":null,
     "root":null,"row":null,"allocation":null,"ignited":null,"bound":null,
     "predecessor":null,"report":null,"tools":null,"checks_failed":null,
     "error":null,"message_id":null,"ring_id":null,"ring_to":null}

Null means unavailable or inapplicable, never proof of absence. Unknown
outcomes are logged and left for callers' existing generic failure/unknown
paths; they never select a special success, retry or recovery branch.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, TextIO

LOG = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SCHEMA_VERSION_V2 = 2
FIELDS: tuple[str, ...] = (
    "receipt",
    "outcome",
    "session",
    "socket",
    "agent",
    "root",
    "row",
    "allocation",
    "ignited",
    "bound",
    "predecessor",
    "report",
    "tools",
    "checks_failed",
    "error",
    "message_id",
    "ring_id",
    "ring_to",
)
FIELD_SET = frozenset(FIELDS)
OUTCOMES = frozenset({"ok", "failed", "unknown", "not_run", "degraded", "dry_run"})
ALLOCATIONS = frozenset({"created", "adopted"})


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_opt_str(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _is_opt_bool(value: Any) -> bool:
    return value is None or isinstance(value, bool)


def _valid_predecessor(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, dict) or set(value.keys()) != {"row", "session"}:
        return False
    return _is_int(value["row"]) and isinstance(value["session"], str) and bool(value["session"])


def _valid_report(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, dict):
        return False
    keys = set(value.keys())
    if keys == {"path"}:
        return isinstance(value["path"], str) and bool(value["path"])
    if keys == {"id", "folder", "start"}:
        start = value["start"]
        return (
            isinstance(value["id"], str) and bool(value["id"])
            and isinstance(value["folder"], str) and bool(value["folder"])
            and isinstance(start, list) and bool(start)
            and all(isinstance(arg, str) for arg in start)
        )
    return False


def _valid_tools(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, list):
        return False
    return all(isinstance(item, dict) and isinstance(item.get("state"), str) for item in value)


def _valid_error(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, dict):
        return False
    if not set(value.keys()) <= {"code", "message", "extra"}:
        return False
    if not isinstance(value.get("code"), str) or not value["code"]:
        return False
    if not isinstance(value.get("message"), str):
        return False
    if "extra" in value and value["extra"] is not None and not isinstance(value["extra"], dict):
        return False
    return True


def make_error(error_or_code: BaseException | dict[str, Any] | str, message: str | None = None, *,
               extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a Contract C §1 canonical error value, preserving any structured service error."""
    if isinstance(error_or_code, dict):
        code = error_or_code.get("code")
        msg = error_or_code.get("message")
        err_extra = error_or_code.get("extra") if extra is None else extra
        out: dict[str, Any] = {
            "code": code if isinstance(code, str) and code else "operation_failed",
            "message": str(msg if msg is not None else (message or "")),
        }
        if isinstance(err_extra, dict):
            out["extra"] = err_extra
        return out
    if isinstance(error_or_code, BaseException):
        nested = getattr(error_or_code, "error", None)
        if isinstance(nested, dict) and isinstance(nested.get("code"), str) and nested["code"]:
            return make_error(nested, message=message or str(error_or_code), extra=extra)
        code_attr = getattr(error_or_code, "error_code", None)
        if not isinstance(code_attr, str) or not code_attr:
            raw_code = getattr(error_or_code, "code", None)
            code_attr = raw_code if isinstance(raw_code, str) and raw_code else "operation_failed"
        extra_attr = getattr(error_or_code, "extra", None) if extra is None else extra
        text = message if message is not None else (str(error_or_code).strip() or type(error_or_code).__name__)
        out = {"code": code_attr, "message": text}
        if isinstance(extra_attr, dict):
            out["extra"] = extra_attr
        return out
    code = error_or_code if isinstance(error_or_code, str) and error_or_code else "operation_failed"
    out = {"code": code, "message": str(message or "")}
    if extra is not None:
        if not isinstance(extra, dict):
            raise ValueError("error.extra must be a dict or None")
        out["extra"] = extra
    return out


def _is_opt_positive_int(value: Any) -> bool:
    return value is None or (_is_int(value) and value >= 1)


def _is_opt_nonempty_str(value: Any) -> bool:
    return value is None or (isinstance(value, str) and bool(value.strip()))


# @beacon[
#   id=oc-receipt@build_receipt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Build and validate one Contract C (§3) 18-field command receipt dictionary (including optional typed message_id, ring_id, and ring_to) with canonical field order and strict producer typing.,
# ]
def build_receipt(
    outcome: str,
    *,
    session: str | None = None,
    socket: str | None = None,
    agent: str | None = None,
    root: str | None = None,
    row: int | None = None,
    allocation: str | None = None,
    ignited: bool | None = None,
    bound: bool | None = None,
    predecessor: dict[str, Any] | None = None,
    report: dict[str, Any] | None = None,
    tools: list[dict[str, Any]] | None = None,
    checks_failed: int | None = None,
    error: dict[str, Any] | None = None,
    message_id: int | None = None,
    ring_id: int | None = None,
    ring_to: str | None = None,
) -> dict[str, Any]:
    """Construct and validate one exact 18-field Contract C command receipt."""
    if outcome not in OUTCOMES:
        raise ValueError(f"invalid receipt outcome: {outcome!r}")
    if not all(_is_opt_str(v) for v in (session, socket, agent, root)):
        raise ValueError("session, socket, agent and root must be strings or None")
    if row is not None and not _is_int(row):
        raise ValueError(f"row must be an int or None, got {row!r}")
    if allocation is not None and allocation not in ALLOCATIONS:
        raise ValueError(f"invalid allocation: {allocation!r}")
    if not (_is_opt_bool(ignited) and _is_opt_bool(bound)):
        raise ValueError("ignited and bound must be booleans or None")
    if not _valid_predecessor(predecessor):
        raise ValueError(f"invalid predecessor: {predecessor!r}")
    if not _valid_report(report):
        raise ValueError(f"invalid report: {report!r}")
    if not _valid_tools(tools):
        raise ValueError(f"invalid tools: {tools!r}")
    if checks_failed is not None and (not _is_int(checks_failed) or checks_failed < 0):
        raise ValueError(f"checks_failed must be a nonnegative int or None, got {checks_failed!r}")
    if not _valid_error(error):
        raise ValueError(f"invalid error: {error!r}")
    if not _is_opt_positive_int(message_id):
        raise ValueError(f"message_id must be a positive int or None, got {message_id!r}")
    if not _is_opt_positive_int(ring_id):
        raise ValueError(f"ring_id must be a positive int or None, got {ring_id!r}")
    if not _is_opt_nonempty_str(ring_to):
        raise ValueError(f"ring_to must be a non-empty string or None, got {ring_to!r}")
    return {
        "receipt": SCHEMA_VERSION,
        "outcome": outcome,
        "session": session,
        "socket": socket,
        "agent": agent,
        "root": root,
        "row": row,
        "allocation": allocation,
        "ignited": ignited,
        "bound": bound,
        "predecessor": predecessor,
        "report": report,
        "tools": tools,
        "checks_failed": checks_failed,
        "error": error,
        "message_id": message_id,
        "ring_id": ring_id,
        "ring_to": ring_to,
    }


def format_receipt(receipt: dict[str, Any]) -> str:
    """Serialize one receipt as a single compact JSON line with canonical key order."""
    ordered = {key: receipt[key] for key in FIELDS}
    return json.dumps(ordered, ensure_ascii=False, separators=(",", ":"))


# @beacon[
#   id=oc-receipt@write_receipt_file,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Publish one Contract C v2 receipt atomically beside its caller-owned path: one complete temp file in the same folder, one os.replace, so the destination is either wholly old or wholly new (schema_version 2, zero stdout).,
# ]
def write_receipt_file(path: str | Path, receipt: dict[str, Any]) -> Path:
    """Publish one validated v2 receipt atomically beside path; the destination never holds half a receipt."""
    target = Path(path)
    if not isinstance(receipt, dict) or not FIELD_SET <= set(receipt.keys()):
        raise ValueError("receipt must carry every Contract C field")
    payload = {**{key: receipt[key] for key in FIELDS}, "schema_version": SCHEMA_VERSION_V2}
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, prefix=f".{target.name}.",
                                         suffix=".tmp", encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            stream.close()
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target


# @beacon[
#   id=oc-receipt@read_receipt_file,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read one Contract C v2 18-field receipt file (carrying optional typed message_id, ring_id, and ring_to): an absent file is None, while corrupt JSON or a non-v2 or schema-violating document raises ValueError instead of fabricating success or degrading to prose.,
# ]
def read_receipt_file(path: str | Path) -> dict[str, Any] | None:
    """Read one v2 receipt file; absent is None, present-but-invalid raises ValueError."""
    target = Path(path)
    if not target.exists():
        return None
    try:
        obj = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("invalid v2 receipt file") from error
    if not isinstance(obj, dict) or obj.get("schema_version") != SCHEMA_VERSION_V2:
        raise ValueError("invalid v2 receipt file")
    if set(obj.keys()) not in (FIELD_SET, FIELD_SET | {"schema_version"}):
        raise ValueError("invalid v2 receipt file")
    if _validate_decoded({key: obj[key] for key in FIELDS}) is None:
        raise ValueError("invalid v2 receipt file")
    return obj


# @beacon[
#   id=oc-receipt@_env_receipt_file,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Return the ambient OC_RECEIPT_FILE only for the process a launcher paired it with, resolved per call from the live environment: a foreign OC_RECEIPT_PID leaves the destination to its owner, and an unpaired destination still applies.,
# ]
def _env_receipt_file() -> str | None:
    """Ambient receipt destination for this process alone; a differing OC_RECEIPT_PID defers it to its owner."""
    destination = os.environ.get("OC_RECEIPT_FILE") or None
    if destination is None:
        return None
    owner = os.environ.get("OC_RECEIPT_PID")
    if owner is not None and owner != str(os.getpid()):
        return None
    return destination


# @beacon[
#   id=oc-receipt@emit_receipt,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Emit one validated Contract C receipt: atomically to an explicit or process-paired OC_RECEIPT_FILE as schema 2 with zero stdout pollution, or as the v1 compact last stdout line when no file is requested or the ambient destination belongs to another process.,
# ]
def emit_receipt(outcome: str, *, stream: TextIO | None = None, flush_stderr: bool = True,
                 receipt_file: str | Path | None = None, **fields: Any) -> dict[str, Any]:
    """Deliver one validated receipt: the v2 file channel when requested for this process, else the v1 stdout line."""
    receipt = build_receipt(outcome, **fields)
    dest = receipt_file or _env_receipt_file()
    if dest is not None:
        write_receipt_file(dest, receipt)
        return {**receipt, "schema_version": SCHEMA_VERSION_V2}
    if flush_stderr:
        sys.stderr.flush()
    target = sys.stdout if stream is None else stream
    target.flush()
    print(format_receipt(receipt), file=target, flush=True)
    return receipt


def _validate_decoded(obj: Any) -> dict[str, Any] | None:
    if not isinstance(obj, dict) or set(obj.keys()) != FIELD_SET:
        return None
    if not (_is_int(obj["receipt"]) and obj["receipt"] == SCHEMA_VERSION):
        return None
    outcome = obj["outcome"]
    if not isinstance(outcome, str) or not outcome:
        return None
    if not all(_is_opt_str(obj[k]) for k in ("session", "socket", "agent", "root")):
        return None
    if obj["row"] is not None and not _is_int(obj["row"]):
        return None
    allocation = obj["allocation"]
    if allocation is not None and not isinstance(allocation, str):
        return None
    if not (_is_opt_bool(obj["ignited"]) and _is_opt_bool(obj["bound"])):
        return None
    if not _valid_predecessor(obj["predecessor"]):
        return None
    if not _valid_report(obj["report"]):
        return None
    if not _valid_tools(obj["tools"]):
        return None
    cf = obj["checks_failed"]
    if cf is not None and (not _is_int(cf) or cf < 0):
        return None
    if not _valid_error(obj["error"]):
        return None
    if not _is_opt_positive_int(obj["message_id"]):
        return None
    if not _is_opt_positive_int(obj["ring_id"]):
        return None
    if not _is_opt_nonempty_str(obj["ring_to"]):
        return None
    if outcome not in OUTCOMES:
        LOG.warning("unknown command receipt outcome: %r", outcome)
    if allocation is not None and allocation not in ALLOCATIONS:
        LOG.warning("unknown command receipt allocation: %r", allocation)
    return obj


# @beacon[
#   id=oc-receipt@split_receipt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Decode the last nonempty line of stdout as a Contract C (§3) receipt and return (preceding text without the receipt line, decoded receipt or None) so wrappers consume child receipts without leaking them.,
# ]
def split_receipt(text: str | None) -> tuple[str, dict[str, Any] | None]:
    """Separate a valid trailing Contract C receipt line from preceding stdout text."""
    if not text:
        return "", None
    lines = text.splitlines(keepends=True)
    idx = len(lines) - 1
    while idx >= 0 and not lines[idx].strip():
        idx -= 1
    if idx < 0:
        return text, None
    candidate = lines[idx].strip()
    if not (candidate.startswith("{") and candidate.endswith("}")):
        return text, None
    try:
        decoded = json.loads(candidate)
    except ValueError:
        return text, None
    receipt = _validate_decoded(decoded)
    if receipt is None:
        return text, None
    return "".join(lines[:idx]), receipt


# @beacon[
#   id=oc-receipt@read_receipt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The v1 stdout reader: decodes and validates the last nonempty line of stdout with no prose fallback; the v2 file channel is read_receipt_file.,
# ]
def read_receipt(text: str | None) -> dict[str, Any] | None:
    """Decode the last nonempty line of stdout as a Contract C receipt, or None."""
    return split_receipt(text)[1]


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Emit or inspect a Contract C command receipt.")
    sub = parser.add_subparsers(dest="verb", required=True)
    em = sub.add_parser("emit", help="emit one validated compact receipt line to stdout")
    em.add_argument("--outcome", required=True, choices=sorted(OUTCOMES))
    em.add_argument("--session")
    em.add_argument("--socket")
    em.add_argument("--agent")
    em.add_argument("--root")
    em.add_argument("--row", type=int)
    em.add_argument("--allocation", choices=sorted(ALLOCATIONS))
    em.add_argument("--checks-failed", type=int)
    em.add_argument("--message-id", type=int)
    em.add_argument("--ring-id", type=int)
    em.add_argument("--ring-to")
    em.add_argument("--receipt-file", help="publish a v2 receipt atomically to this caller-owned file instead of stdout")
    em.add_argument("--error-code")
    em.add_argument("--error-message")
    pk = sub.add_parser("peek-tools", help="inspect a peek --json stdout on stdin for stallwatch")
    pk.add_argument("--file", help="read peek stdout from this file instead of stdin")
    pk.add_argument("--tsv", action="store_true", help="emit observed\\tactive\\tdisplay for shell read")
    args = parser.parse_args(argv)
    if args.verb == "emit":
        err = (make_error(args.error_code or "operation_failed", args.error_message or "")
               if (args.error_code or args.error_message) else None)
        emit_receipt(
            args.outcome,
            session=args.session,
            socket=args.socket,
            agent=args.agent,
            root=args.root,
            row=args.row,
            allocation=args.allocation,
            checks_failed=args.checks_failed,
            message_id=args.message_id,
            ring_id=args.ring_id,
            ring_to=args.ring_to,
            error=err,
            receipt_file=args.receipt_file,
        )
        return 0
    if args.file:
        with open(args.file, encoding="utf-8", errors="replace") as handle:
            raw = handle.read()
    else:
        raw = sys.stdin.read()
    rec = read_receipt(raw)
    tools = rec.get("tools") if isinstance(rec, dict) else None
    if not isinstance(tools, list):
        if args.tsv:
            print("0\t0\t")
        else:
            print(json.dumps({"observed": False, "active": False, "display": ""}, ensure_ascii=False))
        return 0
    active = any(t.get("state") in ("running", "pending") for t in tools)
    display = " ".join(f"{t.get('name', '?')} [{t.get('state', '?')}]" for t in tools)
    if args.tsv:
        print(f"1\t{'1' if active else '0'}\t{display}")
    else:
        print(json.dumps({"observed": True, "active": active, "display": display}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
