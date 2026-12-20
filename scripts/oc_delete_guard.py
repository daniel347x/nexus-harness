#!/usr/bin/env python3
"""oc.sh delete_guard: Destination 2 delete-guard switch, status, check, and bridge (docs/delete-guard.md).

  bash …/oc.sh delete_guard mode [--json]                        # read live N-3 mode from Room.delete_guard_mode()
  bash …/oc.sh delete_guard mode enforce|shadow|off              # write live N-3 mode (role:primary CAS)
  bash …/oc.sh delete_guard status [--json]                      # live N-3 mode, static path policy, active decisions
  bash …/oc.sh delete_guard check --cwd DIR -- 'rm -rf …'        # judge command text (never runs it; ignores mode)
  bash …/oc.sh delete_guard check --with-decisions -- 'rm -rf …' # full admission path (live N-3 mode + decisions)

Internal: `bridge` (OpenCode plugin call: one JSON request on stdin, one JSON answer on stdout; non-zero on crash).
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_headless import delete_guard as guard  # noqa: E402
from engine import identity  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.operations.store import VALID_DELETE_GUARD_MODES, set_delete_guard_mode  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.store import Store, StoreError  # noqa: E402


def _read_mode_raw(store: Store | None, db_path: str | None) -> tuple[dict[str, Any], str | None]:
    """Perform one Room.delete_guard_mode() read; returns (raw_answer, store_open_error)."""
    opened: Store | None = None
    try:
        if store is not None:
            return Room.over(store).delete_guard_mode(), None
        opened = Store.reader(db_path)
        return Room.over(opened).delete_guard_mode(), None
    except (OSError, sqlite3.Error, StoreError, ValueError, RuntimeError) as error:
        err_text = f"{type(error).__name__}: {error}"
        return {"ok": False, "code": "unknown_coverage", "message": err_text}, err_text
    finally:
        if opened is not None:
            opened.close()


def _format_refusal_summary(refusal: Any) -> str:
    if isinstance(refusal, dict):
        piece = refusal.get("form")
        target = refusal.get("target")
        reason = refusal.get("reason") or refusal.get("message") or refusal.get("outcome")
        head = f"{piece} {target}".strip() if piece or target else ""
        if head and reason:
            return f"{head}: {reason}"
        if reason:
            return str(reason)
        return json.dumps(refusal, sort_keys=True, ensure_ascii=False)
    if refusal is None:
        return "refused by delete guard"
    return str(refusal)


def active_delete_decisions(decisions_dir: Path | str | None = None) -> int:
    """Distinct active delete decision count from backup.decisions; raises loudly on corrupt files or read errors."""
    from backup import decisions

    active = decisions.load_active(decisions_dir)
    corrupt = tuple(getattr(active, "corrupt_files", ()) or ())
    if corrupt:
        raise guard.BackupDecisionStoreError(
            f"corrupt active decision file(s): {', '.join(corrupt)}"
        )
    return len({d.decision_id for pairs in active.delete_targets.values() for d, _ in pairs})


# @beacon[
#   id=opc@oc_delete_guard.cmd_mode,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=oc.sh delete_guard mode [enforce|shadow|off]: reads live N-3 delete_guard_mode via Room.delete_guard_mode() (reporting not known and fail-closed enforce when absent/unreadable) and writes strictly through engine.operations.store.set_delete_guard_mode (role:primary I-3 attestation + version CAS; exit 4 on StateRefused).,
# ]
def cmd_mode(
    args: argparse.Namespace,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
) -> int:
    db_path = getattr(args, "db", None)
    as_json = bool(getattr(args, "json", False))

    if args.mode is None:
        raw, _open_err = _read_mode_raw(store, db_path)
        if raw.get("ok") is True and isinstance(raw.get("data"), dict):
            data = raw["data"]
            if as_json:
                print(json.dumps({"ok": True, "status": "recorded", **data}, ensure_ascii=False))
            else:
                print(
                    f"delete guard: {data['mode']} · version {data['version']} · "
                    f"set_at {data['set_at']} · set_by {data['set_by']}"
                )
            return 0
        code = str(raw.get("code") or "unknown_coverage")
        msg = str(raw.get("message") or "delete_guard_mode unavailable")
        is_absent = code == "not_found"
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": is_absent,
                        "status": "not known",
                        "effective_mode": "enforce",
                        "code": code,
                        "reason": msg,
                        "enforcing_fail_closed": True,
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(f"delete guard: not known ({code}: {msg}) · enforcing fail-closed")
        return 0 if is_absent else 1

    if args.mode not in VALID_DELETE_GUARD_MODES:
        print(
            f"REFUSED: invalid_argument: mode must be one of {sorted(VALID_DELETE_GUARD_MODES)}, got {args.mode!r}",
            file=sys.stderr,
        )
        return 4

    opened: Store | None = None
    try:
        active_store = store
        if active_store is None:
            opened = Store.open(db_path)
            active_store = opened

        explicit_expected = getattr(args, "expected_version", None)
        if explicit_expected is not None:
            expected_version = explicit_expected
        else:
            current = Room.over(active_store).delete_guard_mode()
            if current.get("ok") is True and isinstance(current.get("data"), dict):
                expected_version = int(current["data"]["version"])
            elif current.get("code") == "not_found":
                expected_version = 0
            else:
                code = str(current.get("code") or "unknown_coverage")
                msg = str(current.get("message") or "cannot read current delete_guard_mode version")
                print(f"REFUSED: {code}: {msg}", file=sys.stderr)
                return 4

        row = set_delete_guard_mode(
            active_store,
            mode=args.mode,
            expected_version=expected_version,
            env=env,
        )
    except StateRefused as err:
        print(f"REFUSED: {err.code}: {err.message}", file=sys.stderr)
        return 4
    except (OSError, sqlite3.Error, StoreError, ValueError, RuntimeError) as err:
        print(f"ERROR: {type(err).__name__}: {err}", file=sys.stderr)
        return 1
    finally:
        if opened is not None:
            opened.close()

    if as_json:
        print(json.dumps({"ok": True, **row}, ensure_ascii=False))
    else:
        print(f"delete guard: {row['mode']} · version {row['version']} · set_by {row['set_by']}")
    return 0


# @beacon[
#   id=opc@oc_delete_guard.cmd_status,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=oc.sh delete_guard status: reads live N-3 mode from Room.delete_guard_mode(), static path policy from config/delete-guard.json, and active delete decisions from backup.decisions.load_active() with zero swallowed errors (corrupt files or read errors report not known loudly and exit non-zero).,
# ]
def cmd_status(
    args: argparse.Namespace,
    *,
    store: Store | None = None,
    decisions_dir: Path | str | None = None,
    config_path: Path | str | None = None,
) -> int:
    db_path = getattr(args, "db", None)
    eff_decisions_dir = decisions_dir if decisions_dir is not None else getattr(args, "decisions_dir", None)
    as_json = bool(getattr(args, "json", False))
    had_error = False

    raw_mode, _open_err = _read_mode_raw(store, db_path)
    if raw_mode.get("ok") is True and isinstance(raw_mode.get("data"), dict):
        data = raw_mode["data"]
        mode_payload: dict[str, Any] = {"status": "recorded", **data}
        mode_line = (
            f"delete guard: {data['mode']} · version {data['version']} · "
            f"set_at {data['set_at']} · set_by {data['set_by']}"
        )
    else:
        code = str(raw_mode.get("code") or "unknown_coverage")
        msg = str(raw_mode.get("message") or "delete_guard_mode unavailable")
        if code != "not_found":
            had_error = True
        mode_payload = {
            "status": "not known",
            "effective_mode": "enforce",
            "code": code,
            "reason": msg,
            "enforcing_fail_closed": True,
        }
        mode_line = f"delete guard: not known ({code}: {msg}) · enforcing fail-closed"

    try:
        decl = guard._load_path_declarations(config_path)
        policy_payload: dict[str, Any] = {
            "status": "ok",
            "protected_abs": len(decl["protected_abs"]),
            "protected_home_rel": len(decl["protected_home_rel"]),
            "dangerous_abs": len(decl["dangerous_abs"]),
            "managed_home_rel": len(decl["managed_home_rel"]),
        }
        policy_line = (
            f"path policy: {len(decl['protected_abs'])} protected_abs · "
            f"{len(decl['protected_home_rel'])} protected_home_rel · "
            f"{len(decl['dangerous_abs'])} dangerous_abs · "
            f"{len(decl['managed_home_rel'])} managed_home_rel"
        )
    except (OSError, ValueError) as err:
        had_error = True
        err_text = f"{type(err).__name__}: {err}"
        policy_payload = {"status": "not known", "reason": err_text}
        policy_line = f"path policy: not known ({err_text})"

    try:
        count = active_delete_decisions(eff_decisions_dir)
        decisions_payload: dict[str, Any] = {"status": "ok", "active_count": count}
        decisions_line = f"active delete decisions: {count}"
    except (guard.BackupDecisionStoreError, OSError, ValueError, RuntimeError, ImportError) as err:
        had_error = True
        err_text = f"{type(err).__name__}: {err}"
        decisions_payload = {"status": "not known", "reason": err_text}
        decisions_line = f"active delete decisions: not known ({err_text})"

    if as_json:
        print(
            json.dumps(
                {
                    "ok": not had_error,
                    "mode": mode_payload,
                    "path_policy": policy_payload,
                    "active_delete_decisions": decisions_payload,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(mode_line)
        print(policy_line)
        print(decisions_line)
    return 1 if had_error else 0


# @beacon[
#   id=opc@oc_delete_guard.send_denial_notice,
#   slice_labels=opc-claude-seats,opc-delete-guard,opc-mail,
#   kind=ast,
#   comment=Sends one call-ID-keyed blocked-delete notice (delete-guard:<session>:<call_id>) to role:desk via Mail.send with its steering default strictly under I-3 session_identity attestation: refuses missing/blank session or call_id with invalid_argument (zero command hash), refuses missing/invalid I-3 identity loudly (zero invented sender), and emits refusal-code-truthful action guidance with complete decision and correlated-answer templates (danger and managed do not invite backup decisions; ask numbers are caller-supplied).,
# ]
def send_denial_notice(
    store: Store,
    *,
    session: str | None,
    call_id: str | None,
    command_summary: str,
    refusal: Any,
    cwd: str | None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Commit one attested, call-keyed Desk notice with complete caller-supplied action templates."""
    if not isinstance(session, str) or not session.strip():
        raise StateRefused("invalid_argument", f"session must be a non-empty string, got {session!r}")
    if not isinstance(call_id, str) or not call_id.strip():
        raise StateRefused("invalid_argument", f"call_id must be a non-empty string, got {call_id!r}")
    norm_session = session.strip()
    norm_call_id = call_id.strip()
    key = f"delete-guard:{norm_session}:{norm_call_id}"

    masked_cmd = guard.mask(str(command_summary or ""))[:400]
    why = _format_refusal_summary(refusal)
    folder = cwd if isinstance(cwd, str) and cwd else "not recorded"
    refusal_code = refusal.get("code") if isinstance(refusal, dict) else None
    if refusal_code == "managed":
        action_line = (
            "History-managed store — cannot be approved via `oc.sh backup decide`; "
            "explicit cleanup uses `oc.sh history purge --key K [--apply]`."
        )
    elif refusal_code == "danger":
        action_line = (
            "Protected root — cannot be approved via `oc.sh backup decide`; "
            "inspect the blocked delete and answer any follow-up via `oc.sh room answer M-<n> --file F` "
            "using the actual ask number and answer file."
        )
    else:
        action_line = (
            "Review with `oc.sh backup decide --action delete --by-role ROLE --by-ref REF "
            "--reason-file F --apply PATH` if justified, using the actual role, reference, reason and path; "
            "answer via `oc.sh room answer M-<n> --file F` using the actual ask number and answer file."
        )
    body = (
        f"Delete guard denied a shell delete in session {norm_session} (call {norm_call_id}).\n"
        f"cwd: {folder}\n"
        f"command: {masked_cmd}\n"
        f"refusal: {why}\n"
        f"{action_line}"
    )
    msg, created = Mail(store).send(
        kind="notice",
        to="role:desk",
        key=key,
        body=body,
        env=env,
        now=now,
    )
    return {
        "sent": True,
        "key": key,
        "message_id": int(msg["id"]),
        "created": bool(created),
        "sender": msg["sender"],
    }


def _emit_bridge_denial_notice(
    *,
    store: Store | None,
    db_path: str | None,
    session: Any,
    call_id: Any,
    command: Any,
    cwd: Any,
    decision: guard.Decision,
    env: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Attempt I-3 attested denial notice after a deny; never overturns the denial and never invents a sender."""
    if not isinstance(call_id, str) or not call_id.strip():
        return {
            "sent": False,
            "status": "not_attested",
            "code": "missing_call_id",
            "message": "native call_id not supplied; denial notice not sent",
        }
    if not isinstance(session, str) or not session.strip():
        return {
            "sent": False,
            "status": "not_attested",
            "code": "invalid_argument",
            "message": "session id not supplied; denial notice not sent",
        }

    caller_env = os.environ if env is None else env
    try:
        identity.session_identity(caller_env)
    except IdentityRefused as err:
        return {
            "sent": False,
            "status": "not_attested",
            "code": err.code,
            "message": err.message,
        }

    opened_writer: Store | None = None
    try:
        if store is not None and not getattr(store, "read_only", False):
            writer_store = store
        else:
            opened_writer = Store.open(db_path)
            writer_store = opened_writer
        refusal_info = decision.record.get("refusal") or {
            "outcome": decision.record.get("outcome"),
            "message": decision.message,
        }
        return send_denial_notice(
            writer_store,
            session=session,
            call_id=call_id,
            command_summary=str(command or ""),
            refusal=refusal_info,
            cwd=cwd if isinstance(cwd, str) else None,
            env=caller_env,
        )
    except StateRefused as err:
        return {
            "sent": False,
            "status": "not_attested",
            "code": err.code,
            "message": err.message,
        }
    except (StoreError, OSError, sqlite3.Error) as err:
        return {
            "sent": False,
            "status": "send_failed",
            "code": type(err).__name__,
            "message": str(err),
        }
    finally:
        if opened_writer is not None:
            opened_writer.close()


# @beacon[
#   id=opc@oc_delete_guard.cmd_bridge,
#   slice_labels=opc-claude-seats,opc-delete-guard,
#   kind=ast,
#   comment=The OpenCode plugin's single bridge call (plugins/delete-guard.ts): reads JSON {command, cwd, session, chain, backend, context, call_id, environment, judge_only, approved} on stdin, reads N-3 delete_guard_mode and I-15 Room.session_chain once through one Store.reader(), runs delete_guard.check passing _emit_bridge_denial_notice as notice_sender (one cross-engine Desk-notice gate inside check(), omitting notices on code='managed'), and fails closed emitting named denial JSON with exit 1 on any parse/judge/check crash.,
# ]
def cmd_bridge(
    args: argparse.Namespace,
    *,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    decisions_dir: Path | str | None = None,
    config_path: Path | str | None = None,
) -> int:
    db_path = getattr(args, "db", None)
    eff_decisions_dir = decisions_dir if decisions_dir is not None else getattr(args, "decisions_dir", None)

    try:
        raw_text = sys.stdin.read()
        if not raw_text.strip():
            raise ValueError("empty bridge request on stdin")
        request = json.loads(raw_text)
        if not isinstance(request, dict):
            raise ValueError("bridge request must be a JSON object")
    except Exception as error:  # noqa: BLE001 — fail closed with named denial JSON and non-zero exit
        print(
            json.dumps(
                {
                    "deny": True,
                    "outcome": "guard_error",
                    "code": type(error).__name__,
                    "message": (
                        f"Refused by the delete guard: malformed bridge request "
                        f"({type(error).__name__}: {error}). Nothing in this command ran."
                    ),
                },
                ensure_ascii=False,
            )
        )
        return 1

    try:
        environment = request.get("environment")
        if environment is not None:
            if not isinstance(environment, dict) or "home" not in environment or "repos" not in environment:
                raise ValueError("environment must be an object with 'home' and 'repos'")
            guard_env = guard.Env(home=environment["home"], repos=environment["repos"])
        else:
            guard_env = None
    except Exception as error:  # noqa: BLE001 — fail closed with named denial JSON and non-zero exit
        print(
            json.dumps(
                {
                    "deny": True,
                    "outcome": "guard_error",
                    "code": type(error).__name__,
                    "message": (
                        f"Refused by the delete guard: invalid bridge environment "
                        f"({type(error).__name__}: {error}). Nothing in this command ran."
                    ),
                },
                ensure_ascii=False,
            )
        )
        return 1

    if request.get("judge_only"):
        try:
            refusal = guard.judge(
                request.get("command"),
                request.get("cwd"),
                guard_env,
                approved=request.get("approved"),
                config_path=config_path,
            )
        except Exception as error:  # noqa: BLE001 — never exit 0 on judge crash
            print(
                json.dumps(
                    {
                        "refuse": True,
                        "deny": True,
                        "outcome": "guard_error",
                        "error": type(error).__name__,
                        "code": type(error).__name__,
                        "message": (
                            f"Refused by the delete guard: judge failed "
                            f"({type(error).__name__}: {error}). Nothing in this command ran."
                        ),
                    },
                    ensure_ascii=False,
                )
            )
            return 1
        print(
            json.dumps(
                {
                    "refuse": bool(refusal),
                    "refusal": refusal.record() if refusal else None,
                    "message_head": f"`{refusal.piece}`: {refusal.reason}" if refusal else None,
                },
                ensure_ascii=False,
            )
        )
        return 0

    opened_reader: Store | None = None
    try:
        read_store = store
        store_open_error: str | None = None
        if read_store is None:
            try:
                opened_reader = Store.reader(db_path)
                read_store = opened_reader
            except (OSError, sqlite3.Error, StoreError, ValueError, RuntimeError) as err:
                store_open_error = f"{type(err).__name__}: {err}"

        if store_open_error is not None:
            raw_mode_answer: dict[str, Any] = {
                "ok": False,
                "code": "unknown_coverage",
                "message": store_open_error,
            }
            session_chain_reader = lambda _c, err=store_open_error: {
                "ok": False,
                "code": "unknown_coverage",
                "message": err,
            }
        else:
            assert read_store is not None
            room = Room.over(read_store)
            try:
                raw_mode_answer = room.delete_guard_mode()
            except (OSError, sqlite3.Error, StoreError, ValueError, RuntimeError) as err:
                raw_mode_answer = {
                    "ok": False,
                    "code": "unknown_coverage",
                    "message": f"{type(err).__name__}: {err}",
                }
            session_chain_reader = room.session_chain

        eff_mode, mode_not_known_reason = guard.read_mode(mode_reader=lambda: raw_mode_answer)
        mode_status = "not known" if mode_not_known_reason else "recorded"

        decision = guard.check(
            request.get("command"),
            request.get("cwd"),
            session=request.get("session"),
            backend=request.get("backend") or "opencode",
            context=request.get("context"),
            env=guard_env,
            chain=request.get("chain"),
            config_path=config_path,
            decisions_dir=eff_decisions_dir,
            session_chain_reader=session_chain_reader,
            mode_reader=lambda: raw_mode_answer,
            call_id=request.get("call_id"),
            notice_sender=lambda **kw: _emit_bridge_denial_notice(
                store=store,
                db_path=db_path,
                env=env,
                **kw,
            ),
        )

        record = decision.record if decision else {}
        notice: dict[str, Any] | None = record.get("notice")
        answer: dict[str, Any] = {
            "deny": bool(decision and decision.deny),
            "mode": record.get("mode", eff_mode),
            "mode_status": record.get("mode_status", mode_status),
            "message": decision.message if decision else None,
            "outcome": record.get("outcome") if decision else "pass",
            "lineage": record.get("lineage"),
            "notice": notice,
        }
        if mode_not_known_reason is not None:
            answer["mode_reason"] = record.get("mode_reason", mode_not_known_reason)
        print(json.dumps(answer, ensure_ascii=False))
        return 0
    except Exception as error:  # noqa: BLE001 — fail closed with named denial JSON and non-zero exit
        print(
            json.dumps(
                {
                    "deny": True,
                    "outcome": "guard_error",
                    "code": type(error).__name__,
                    "message": (
                        f"Refused by the delete guard: bridge check failed "
                        f"({type(error).__name__}: {error}). Nothing in this command ran."
                    ),
                },
                ensure_ascii=False,
            )
        )
        return 1
    finally:
        if opened_reader is not None:
            opened_reader.close()


def cmd_check(
    args: argparse.Namespace,
    *,
    store: Store | None = None,
    decisions_dir: Path | str | None = None,
    config_path: Path | str | None = None,
) -> int:
    command = " ".join(args.command)
    db_path = getattr(args, "db", None)
    eff_decisions_dir = decisions_dir if decisions_dir is not None else getattr(args, "decisions_dir", None)

    if args.with_decisions:
        raw_mode, _open_err = _read_mode_raw(store, db_path)
        eff_mode, mode_not_known_reason = guard.read_mode(mode_reader=lambda: raw_mode)
        mode_status = "not known" if mode_not_known_reason else "recorded"
        decision = guard.check(
            command,
            args.cwd,
            session=None,
            chain=None,
            backend="cli",
            store=store,
            mode_reader=lambda: raw_mode,
            decisions_dir=eff_decisions_dir,
            config_path=config_path,
        )
        record = decision.record if decision else {}
        payload: dict[str, Any] = {
            "deny": bool(decision and decision.deny),
            "mode": record.get("mode", eff_mode),
            "mode_status": record.get("mode_status", mode_status),
            "message": decision.message if decision else None,
            "outcome": record.get("outcome") if decision else "pass",
            "decisions": list(record.get("decisions") or []),
        }
        if mode_not_known_reason is not None:
            payload["mode_reason"] = record.get("mode_reason", mode_not_known_reason)
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return 1 if decision and decision.deny else 0

    refusal = guard.judge(command, args.cwd, config_path=config_path)
    print(
        json.dumps(
            {"refuse": bool(refusal), **({"refusal": refusal.record()} if refusal else {})},
            ensure_ascii=False,
            indent=1,
        )
    )
    return 1 if refusal else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="oc.sh delete_guard",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="verb", required=True)

    p_mode = sub.add_parser("mode", help="show or set the live N-3 delete-guard mode")
    p_mode.add_argument("mode", nargs="?", choices=guard.MODES)
    p_mode.add_argument("--expected-version", type=int, default=None, help="explicit CAS version")
    p_mode.add_argument("--json", action="store_true", help="emit JSON output")
    p_mode.add_argument("--db", default=None, help="explicit engine store path")
    p_mode.set_defaults(func=cmd_mode)

    p_status = sub.add_parser("status", help="live mode, static path policy, and active delete decisions")
    p_status.add_argument("--json", action="store_true", help="emit JSON output")
    p_status.add_argument("--db", default=None, help="explicit engine store path")
    p_status.add_argument("--decisions-dir", default=None, help="explicit backup decisions directory")
    p_status.set_defaults(func=cmd_status)

    p_bridge = sub.add_parser("bridge", help="(internal) the OpenCode plugin call: JSON on stdin and stdout")
    p_bridge.add_argument("--db", default=None, help="explicit engine store path")
    p_bridge.add_argument("--decisions-dir", default=None, help="explicit backup decisions directory")
    p_bridge.set_defaults(func=cmd_bridge)

    p_check = sub.add_parser("check", help="judge command text without execution; --with-decisions uses live mode")
    p_check.add_argument("--cwd", default=None)
    p_check.add_argument(
        "--with-decisions",
        action="store_true",
        help="run the full admission path (live N-3 mode honoured, decisions consulted, command never executed)",
    )
    p_check.add_argument("--db", default=None, help="explicit engine store path")
    p_check.add_argument("--decisions-dir", default=None, help="explicit backup decisions directory")
    p_check.add_argument("command", nargs="+")
    p_check.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
