"""Destination 2 per-claim pass process (`pass_one`, U4-P3) and OpenCode settler (`settle_one`, U4-P4).

Every write runs strictly as `engine` over Unit 2's core `messages` table (`engine.store.Store`) with
I-9 process witnesses (`engine.state.process`), core X11 protected-program claim proof, X-13 halt.lock
preflight + required F8 gate `X21`, bound `X3` claim hooks, native `delivery` forwarding into OpenCode
(`oc_client.oc_prompt`) and Claude/Neon I-12 host `send`, and exact `native_id` OpenCode inbox settlement.
Zero Door, Meta, Seats, Switchboard, or `proc_witness` imports.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Any
import uuid

import allocator_providers

from .. import identity
from ..state import (
    CoreExtensions,
    StateRefused,
    _write_modules_for,
    check_tx_modules,
    messages as state_messages,
    process as state_process,
    require_executable_filler,
    sessions as state_sessions,
)
from ..store import Store
from .vocab import STANDING_SEATS, parse_message_id

DEFAULT_HALT_LOCK = Path("/var/lib/oc-tripwire/halt.lock")
ROOM_ANSWER_CMD = (
    "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh room answer"
)
_VALID_STOP_KINDS = frozenset({"done", "partial", "failed", "halted", "waiting", "handoff"})


def read_halt_lock(path: Path | str = DEFAULT_HALT_LOCK) -> tuple[str, str | None]:
    """Read `/var/lib/oc-tripwire/halt.lock` outside SQLite.

    Returns:
      - ``("absent", None)`` strictly on ``FileNotFoundError``.
      - ``("active", incident_id)`` when JSON parses to an object carrying a non-empty string
        ``incident`` (canonical tripwire field) or ``incident_id`` (agreeing if both present).
      - ``("unreadable", None)`` on any other OSError, decode error, or malformed JSON (fail-closed).
    """
    lock_path = Path(path)
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ("absent", None)
    except (OSError, UnicodeDecodeError):
        return ("unreadable", None)

    try:
        parsed = json.loads(raw)
    except ValueError:
        return ("unreadable", None)
    if not isinstance(parsed, dict):
        return ("unreadable", None)

    has_inc = "incident" in parsed
    has_inc_id = "incident_id" in parsed
    if has_inc and has_inc_id and parsed["incident"] != parsed["incident_id"]:
        return ("unreadable", None)
    value = parsed.get("incident") if has_inc else parsed.get("incident_id")
    if not isinstance(value, str) or not value.strip():
        return ("unreadable", None)
    return ("active", value.strip())


def _is_seat_address(to_addr: str) -> bool:
    return to_addr in STANDING_SEATS or to_addr.startswith("program:")


def _target_program_lifecycle(tx: Any, to_addr: str, target_session: Mapping[str, Any] | None = None) -> str | None:
    prog_id: str | None = None
    if to_addr.startswith("program:"):
        prog_id = to_addr[len("program:") :]
    elif target_session is not None and target_session.get("program") is not None:
        prog_id = str(target_session["program"])
    if prog_id is None:
        return None
    prow = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
    return None if prow is None else prow["lifecycle"]


def resolve_target_session(tx: Any, to_addr: str) -> dict[str, Any] | None:
    """Resolve a canonical message `to` address to its current target `sessions` row, or None."""
    if to_addr.startswith("program:"):
        prog_id = to_addr[len("program:") :]
        prow = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
        if prow is None or prow["lifecycle"] != "open":
            return None
        row = tx.execute(
            "SELECT * FROM sessions WHERE seat = ? AND holds_seat = 1",
            (to_addr,),
        ).fetchone()
        return None if row is None else dict(row)
    if to_addr in STANDING_SEATS:
        row = tx.execute(
            "SELECT * FROM sessions WHERE seat = ? AND holds_seat = 1",
            (to_addr,),
        ).fetchone()
        return None if row is None else dict(row)
    row = tx.execute("SELECT * FROM sessions WHERE id = ?", (to_addr,)).fetchone()
    if row is None:
        return None
    sess = dict(row)
    if sess.get("program") is not None:
        prow = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (sess["program"],)).fetchone()
        if prow is None or prow["lifecycle"] != "open":
            return None
    return sess


def _read_effective_exclusions(tx: Any, target_session: Mapping[str, Any]) -> tuple[list[str] | None, str | None]:
    """Return (exclusions_list, error_code) for target_session; fails closed on unrecorded program exclusions."""
    prog_id = target_session.get("program")
    if prog_id is not None:
        prow = tx.execute(
            "SELECT lifecycle, excluded_families FROM programs WHERE id = ?",
            (prog_id,),
        ).fetchone()
        if prow is None:
            return None, "no_program"
        if prow["lifecycle"] != "open":
            return None, "program_not_open"
        raw = prow["excluded_families"]
        if raw is None:
            return None, "not_recorded"
    else:
        raw = target_session.get("excluded_families")
        if raw is None:
            return [], None

    if isinstance(raw, list):
        if not all(isinstance(x, str) and x.strip() for x in raw):
            return None, "invalid_exclusions"
        return [x.strip() for x in raw], None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None, "invalid_exclusions"
        if not isinstance(parsed, list) or not all(isinstance(x, str) and x.strip() for x in parsed):
            return None, "invalid_exclusions"
        return [x.strip() for x in parsed], None
    return None, "invalid_exclusions"


def _gone_reason(
    stored_boot_id: Any,
    *,
    boot_id_path: Path = state_process.BOOT_ID_PATH,
) -> str:
    current = state_process._read_boot_id(boot_id_path)
    if current and isinstance(stored_boot_id, str) and stored_boot_id.strip() and stored_boot_id.strip() != current:
        return "host rebooted"
    return "process gone"


def evaluate_wake(
    tx: Any,
    row: Mapping[str, Any],
    *,
    now: float,
    read_proc: Callable[..., str] = state_process.read_process,
    boot_id_path: Path = state_process.BOOT_ID_PATH,
) -> tuple[bool, str | None, str | None]:
    """Evaluate a message's wake condition on core facts and I-9 alone.

    Returns ``(is_due, rang_on, gone_detail)``. Never fires on I-9 ``'not known'``.
    """
    wake = row["wake"]
    is_ring = row["kind"] == "ring"
    if wake == "now":
        return True, None, None
    if wake.startswith("at:"):
        due_at = state_messages._parse_wake_at(wake[3:].strip())
        if due_at is not None and due_at <= now:
            return True, ("time" if is_ring else None), None
        return False, None, None
    if wake.startswith("covered:"):
        raw_mid = wake[len("covered:") :].strip()
        if not raw_mid.isdigit() or int(raw_mid) <= 0:
            return False, None, None
        root = tx.execute(
            "SELECT COALESCE(carry_of, id) AS root_id FROM messages WHERE id = ?",
            (int(raw_mid),),
        ).fetchone()
        if root is None:
            return False, None, None
        # A later cover cannot release an input whose newest carry is still waiting.
        target = tx.execute(
            """SELECT id, "to", state, passed_to, passed_seq FROM messages
               WHERE id = ? OR carry_of = ? ORDER BY id DESC LIMIT 1""",
            (root["root_id"], root["root_id"]),
        ).fetchone()
        if target["state"] == "returned":
            return True, ("returned" if is_ring else None), None
        target_sid = target["passed_to"] if target["passed_to"] is not None else target["to"]
        sess = tx.execute("SELECT * FROM sessions WHERE id = ?", (target_sid,)).fetchone()
        if sess is None and target["passed_to"] is None:
            sess = tx.execute(
                "SELECT * FROM sessions WHERE seat = ? AND holds_seat = 1",
                (target["to"],),
            ).fetchone()
        if sess is None:
            return False, None, None
        if target["state"] == "passed" and target["passed_to"] is not None:
            if target["passed_seq"] is not None and sess["covered_seq"] >= target["passed_seq"]:
                stop_kind = sess["stop_kind"] if sess["stop_kind"] in _VALID_STOP_KINDS else "done"
                return True, (f"covered:{stop_kind}" if is_ring else None), None
        if sess["close_requested_at"] is not None:
            return True, ("closed" if is_ring else None), None
        if sess["engine"] in ("claude", "antigravity"):
            pstate = read_proc(
                sess["pid"], sess["pid_start"], sess["boot_id"], boot_id_path=boot_id_path
            )
            if pstate == "gone":
                detail = _gone_reason(sess["boot_id"], boot_id_path=boot_id_path)
                return True, ("gone" if is_ring else None), detail
        return False, None, None
    if wake.startswith("gone:"):
        target_sid = wake[len("gone:") :].strip()
        if not target_sid:
            return False, None, None
        sess = tx.execute(
            "SELECT engine, pid, pid_start, boot_id, close_requested_at FROM sessions WHERE id = ?",
            (target_sid,),
        ).fetchone()
        if sess is None:
            return False, None, None
        if sess["close_requested_at"] is not None:
            return True, ("closed" if is_ring else None), None
        if sess["engine"] in ("claude", "antigravity"):
            pstate = read_proc(sess["pid"], sess["pid_start"], sess["boot_id"])
            if pstate == "gone":
                detail = _gone_reason(sess["boot_id"], boot_id_path=boot_id_path)
                return True, ("gone" if is_ring else None), detail
        return False, None, None
    return False, None, None


def check_claim_predicates(
    tx: Any,
    row: Mapping[str, Any],
    *,
    now: float,
    active_halt_incident: str | None = None,
    exts: CoreExtensions | None = None,
    read_proc: Callable[..., str] = state_process.read_process,
    boot_id_path: Path = state_process.BOOT_ID_PATH,
    catalog: Mapping[str, Any] | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None, str | None, str | None]:
    """Evaluate every §7 step 3 / step 1 predicate for one waiting message row.

    Returns ``(admitted, reason_code, target_session, rang_on, gone_detail)``.
    Raises ``StateRefused('required_piece_missing:F8', ...)`` when ``active_halt_incident`` is
    set and F8's X21 filler is absent.
    """
    if row["state"] != "waiting":
        return False, "not_waiting", None, None, None

    root = state_messages.root_of(tx, row)
    if state_messages.is_superseded(tx, int(root["id"])):
        return False, "superseded", None, None, None

    sess = resolve_target_session(tx, row["to"])
    if sess is None:
        return False, "no_target_holder", None, None, None
    if sess["close_requested_at"] is not None:
        return False, "session_closed", None, None, None

    # X-13: required F8 gate X21 when halt.lock holds live incident I.
    if active_halt_incident is not None:
        x21 = require_executable_filler("F8", "X21", registry=exts)
        try:
            x21(tx, resolved_to=sess["id"], incident_id=active_halt_incident)
        except StateRefused as err:
            return False, err.code, None, None, None

    # At most one passing row per target session.
    passing = tx.execute(
        "SELECT 1 FROM messages WHERE passed_to = ? AND state = 'passing' LIMIT 1",
        (sess["id"],),
    ).fetchone()
    if passing is not None:
        return False, "session_has_passing", None, None, None

    # First-input gate (§5.2): a seat holder receives nothing while seat_input IS NULL, and
    # receives ONLY seat_input until seat_input has reached state = 'passed'.
    if sess["holds_seat"] == 1:
        seat_input_id = sess["seat_input"]
        if seat_input_id is None:
            return False, "nothing_claimed_while_seat_input_null", None, None, None
        seat_input_row = tx.execute(
            "SELECT state FROM messages WHERE id = ?",
            (seat_input_id,),
        ).fetchone()
        if seat_input_row is None or seat_input_row["state"] != "passed":
            if int(row["id"]) != int(seat_input_id):
                return False, "first_input_gate", None, None, None

    # Engine & liveness predicate (chosen strictly from sessions.engine, never from id shape).
    engine = sess["engine"]
    if engine in ("claude", "antigravity"):
        if sess["generation"] is None:
            return False, "generation_not_recorded", None, None, None
        pstate = read_proc(sess["pid"], sess["pid_start"], sess["boot_id"])
        if pstate != "alive":
            return False, f"process_{pstate.replace(' ', '_')}", None, None, None
    elif engine == "opencode":
        # Stored-fact claim only: OpenCode process is not known; zero read_proc call.
        pass
    else:
        return False, "unknown_engine", None, None, None

    # Neon one-prompt predicate (§5.2): hold while any row on this generation is passing,
    # not known, or passed with replied_at IS NULL.
    if engine == "antigravity":
        blocking = tx.execute(
            """SELECT 1 FROM messages
               WHERE passed_to = ? AND generation = ?
                 AND (state IN ('passing', 'not known') OR (state = 'passed' AND replied_at IS NULL))
               LIMIT 1""",
            (sess["id"], sess["generation"]),
        ).fetchone()
        if blocking is not None:
            return False, "neon_prompt_open", None, None, None

    # Protected-program X11 claim predicate (D4-19; Dan [ap:JN7YK8]).
    exclusions, ex_err = _read_effective_exclusions(tx, sess)
    if ex_err is not None:
        return False, ex_err, None, None, None
    if exclusions:
        proof = state_sessions.x11_prove_claim(
            exclusions,
            engine=engine,
            model=sess["model"],
            requested_model=sess["requested_model"],
            requested_ladder=sess["requested_ladder"],
            catalog=catalog,
        )
        if not proof["proved"]:
            return False, proof["code"] or "not_proved", None, None, None

    is_due, rang_on, gone_detail = evaluate_wake(
        tx,
        row,
        now=now,
        read_proc=read_proc,
        boot_id_path=boot_id_path,
    )
    if not is_due:
        return False, "wake_not_due", None, None, None

    # FIFO per address: an older non-superseded due waiting row on the same `to` passes first
    # (unless this row is the target holder's own seat_input, which leads all other messages).
    if sess["seat_input"] is None or int(row["id"]) != int(sess["seat_input"]):
        earlier_rows = tx.execute(
            'SELECT id, kind, wake, carry_of FROM messages WHERE "to" = ? AND state = \'waiting\' AND id < ? ORDER BY id ASC',
            (row["to"], int(row["id"])),
        ).fetchall()
        for erow in earlier_rows:
            eroot = int(erow["carry_of"]) if erow["carry_of"] is not None else int(erow["id"])
            if state_messages.is_superseded(tx, eroot):
                continue
            edue, _erang, _egone = evaluate_wake(
                tx,
                erow,
                now=now,
                read_proc=read_proc,
                boot_id_path=boot_id_path,
            )
            if edue:
                return False, "not_oldest_due", None, None, None

    return True, None, sess, rang_on, gone_detail


def _parse_deadline_key(key: Any) -> tuple[str, int] | None:
    """Return ``(session_id, deadline_n)`` for a canonical ``deadline:<S>:<n>`` key, else None."""
    if not isinstance(key, str) or not key.startswith("deadline:"):
        return None
    rest = key[len("deadline:") :]
    session_id, sep, raw_n = rest.rpartition(":")
    if not sep or not session_id or not raw_n.isascii() or not raw_n.isdigit() or int(raw_n) <= 0:
        return None
    return session_id, int(raw_n)


def _read_deadline_claim_evidence(
    tx: Any,
    row: Mapping[str, Any],
    root: Mapping[str, Any],
    *,
    claim_ts: float,
) -> dict[str, Any] | None:
    """Read claim-time uncovered inputs for a ``deadline:<S>:<n>`` ring inside the claim tx via idx_messages_owes_work."""
    if row["kind"] != "ring" and root["kind"] != "ring":
        return None
    parsed = _parse_deadline_key(root.get("key"))
    if parsed is None:
        return None
    subject_sid, deadline_n = parsed
    wake = root.get("wake")
    until_raw = wake[3:].strip() if isinstance(wake, str) and wake.startswith("at:") else None
    until = state_messages._parse_wake_at(until_raw) if until_raw else None

    uncovered: list[str] = []
    subj = tx.execute("SELECT covered_seq FROM sessions WHERE id = ?", (subject_sid,)).fetchone()
    if subj is not None:
        passed_rows = tx.execute(
            """SELECT id FROM messages
               WHERE passed_to = ?
                 AND state = 'passed'
                 AND (sender IS NULL OR sender != 'job:oc-base-warm')
                 AND passed_seq > ?
               ORDER BY passed_seq ASC""",
            (subject_sid, subj["covered_seq"]),
        ).fetchall()
        for prow in passed_rows:
            uncovered.append(f"M-{int(prow['id'])}")
        passing_rows = tx.execute(
            """SELECT id FROM messages
               WHERE passed_to = ?
                 AND state = 'passing'
                 AND (sender IS NULL OR sender != 'job:oc-base-warm')
                 AND id != ?""",
            (subject_sid, int(row["id"])),
        ).fetchall()
        for prow in passing_rows:
            uncovered.append(f"M-{int(prow['id'])} (passing)")

    return {
        "session": subject_sid,
        "deadline_n": deadline_n,
        "until": until,
        "until_raw": until_raw,
        "claim_ts": float(claim_ts),
        "uncovered": uncovered,
    }


def compose_delivered_text(
    row: Mapping[str, Any],
    root: Mapping[str, Any],
    *,
    rang_on: str | None = None,
    gone_detail: str | None = None,
    deadline_claim: Mapping[str, Any] | None = None,
) -> str:
    """Compose delivered input text with `[M-<id>]`, claim-time deadline evidence, held `rang_on`, and ask answer command."""
    prefix = f"[M-{row['id']}]"
    if deadline_claim is not None:
        uncovered_items = list(deadline_claim.get("uncovered") or ())
        uncovered_str = ", ".join(uncovered_items) if uncovered_items else "none"
        claim_iso = datetime.fromtimestamp(float(deadline_claim["claim_ts"]), timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        due_at = deadline_claim.get("until")
        if due_at is not None:
            until_iso = datetime.fromtimestamp(float(due_at), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            deadline_label = f"{until_iso} (epoch {float(due_at):.3f})"
        else:
            deadline_label = str(deadline_claim.get("until_raw") or "unknown")
        body = (
            f"{deadline_claim['session']}'s recorded deadline {deadline_label} "
            f"passed without a later recorded renewal; "
            f"as of this claim ({claim_iso}), uncovered inputs: {uncovered_str}."
        )
    else:
        body = row["body"] or ""
    text = f"{prefix} {body}" if body else prefix
    eff_rang_on = rang_on if rang_on is not None else row.get("rang_on")
    if (row["kind"] == "ring" or root["kind"] == "ring") and eff_rang_on:
        if eff_rang_on == "gone" and gone_detail:
            condition_line = f"(rang_on: gone) ({gone_detail})"
        else:
            condition_line = f"(rang_on: {eff_rang_on})"
        if condition_line not in text:
            text = f"{text}\n{condition_line}"
    if row["kind"] == "ask" or root["kind"] == "ask":
        answer_line = f"Answer this ask by running: {ROOM_ANSWER_CMD} M-{root['id']} --file <path>"
        text = f"{text}\n{answer_line}"
    return text


def _mint_native_id(engine: str, message_id: int, next_claims: int, now: float) -> str:
    if engine == "opencode":
        import oc_client

        return oc_client.new_message_id(now * 1000.0)
    if engine == "claude":
        return str(uuid.uuid4())
    return f"msg-{message_id}-c{next_claims}-{uuid.uuid4().hex[:8]}"


def _default_host_send(engine: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    from claude_headless.client import Client

    client = Client()
    if engine == "claude":
        return client.call("send", **payload)
    if engine == "antigravity":
        return client.call("antigravity", operation="send", **payload)
    raise ValueError(f"unsupported host engine: {engine!r}")


def _next_passed_seq(tx: Any, session_id: str) -> int:
    row = tx.execute(
        "SELECT COALESCE(MAX(passed_seq), 0) AS max_seq FROM messages WHERE passed_to = ?",
        (session_id,),
    ).fetchone()
    return int(row["max_seq"]) + 1


def _maybe_carry_on_holder_change(
    tx: Any,
    row: Mapping[str, Any],
    passed_to: str,
    *,
    now: float,
) -> dict[str, Any] | None:
    to_addr = row["to"]
    if not _is_seat_address(to_addr):
        return None
    holder = tx.execute(
        "SELECT id FROM sessions WHERE seat = ? AND holds_seat = 1",
        (to_addr,),
    ).fetchone()
    if holder is not None and holder["id"] != passed_to:
        carried = state_messages.carry(tx, int(row["id"]), now=now)
        if carried is not None:
            return carried[0]
    return None


def _record_not_known_with_notice(
    tx: Any,
    row: Mapping[str, Any],
    *,
    claim_witness: Mapping[str, Any],
    reason: str,
    now: float,
) -> bool:
    cur = tx.execute(
        """UPDATE messages
              SET state = 'not known'
            WHERE id = ? AND state = 'passing'
              AND claim_pid = ? AND claim_start = ? AND claim_boot = ?""",
        (
            int(row["id"]),
            claim_witness["pid"],
            claim_witness["pid_start"],
            claim_witness["boot_id"],
        ),
    )
    if cur.rowcount != 1:
        return False
    state_messages.notice(
        tx,
        key=f"not-known:{row['id']}:{row['claims']}",
        sender="engine",
        to="role:primary",
        body=(
            f"Message M-{row['id']} (claim {row['claims']}, target {row['passed_to']}) "
            f"entered 'not known': {reason}. Decide drop or resend via oc.sh room mail resolve."
        ),
        now=now,
    )
    return True


# @beacon[
#   id=msg@pass_one,
#   slice_labels=opc-mail,
#   kind=ast,
#   comment=U4-P3 per-claim pass process: X-13 halt.lock preflight outside SQLite, loads declared provider catalog via allocator_providers.load_provider_data() when catalog is None (failing loud on corrupt/unreadable catalog), BEGIN IMMEDIATE CAS claim rechecking all step-3 predicates (I-9 alive/generation on Claude/Neon, stored-fact on OpenCode, X11, first-input gate, Neon one-prompt, X21 when halted, bound X3 hooks) and reading claim-time uncovered inputs via idx_messages_owes_work for deadline:<S>:<n> rings, composes delivered text with every held rang_on condition and claim-time deadline evidence, mark-before-write CAS, native delivery forwarding to oc_client.oc_prompt or Claude/Neon I-12 send, and witness-checked outcome commit (passed+seq+carry, refused->waiting/sealed, or not known+notice).,
# ]
def pass_one(
    store: Store,
    message_id: int | str,
    *,
    halt_incident: str | None = None,
    halt_lock_path: Path | str = DEFAULT_HALT_LOCK,
    host_send: Callable[[str, Mapping[str, Any]], Any] | None = None,
    opencode_prompt: Callable[..., tuple[int, Any]] | None = None,
    read_proc: Callable[..., str] = state_process.read_process,
    capture_self_witness: Callable[..., dict[str, Any] | None] = state_process.capture_witness,
    boot_id_path: Path = state_process.BOOT_ID_PATH,
    exts: CoreExtensions | None = None,
    catalog: Mapping[str, Any] | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Claim, mark, deliver, and record one waiting message as a per-claim pass process (U4-P3)."""
    mid = parse_message_id(message_id)

    # 1. X-13 preflight read of halt.lock OUTSIDE SQLite (never holds SQLite writer).
    lock_state, lock_incident = read_halt_lock(halt_lock_path)
    if halt_incident is None:
        if lock_state != "absent":
            return {
                "claimed": False,
                "outcome": "halted",
                "message_id": mid,
                "reason": "halt_lock_present" if lock_state == "active" else "halt_lock_unreadable",
            }
        active_halt_incident: str | None = None
    else:
        if lock_state == "unreadable":
            return {
                "claimed": False,
                "outcome": "halted",
                "message_id": mid,
                "reason": "halt_lock_unreadable",
            }
        if lock_state == "active":
            if lock_incident != halt_incident:
                return {
                    "claimed": False,
                    "outcome": "halted",
                    "message_id": mid,
                    "reason": "halt_incident_mismatch",
                }
            active_halt_incident = lock_incident
        else:
            # Halt already lifted: proceed normally without invoking X21.
            active_halt_incident = None

    # Whole-or-none self process witness (never claim without a complete I-9 witness).
    witness = capture_self_witness(os.getpid())
    if (
        not isinstance(witness, Mapping)
        or witness.get("pid") is None
        or witness.get("pid_start") is None
        or not witness.get("boot_id")
    ):
        raise StateRefused("witness_unavailable", "cannot capture complete I-9 process witness for pass-one")

    loaded_exts = identity.load_extension_fillers() if exts is None else exts
    eff_catalog = allocator_providers.load_provider_data() if catalog is None else catalog
    claim_modules = _write_modules_for(("X3",), exts=loaded_exts)
    ts = float(clock())

    # 2. Claim transaction: CAS waiting -> passing rechecking every predicate + X21 + X3 hooks.
    claimed_row: dict[str, Any] | None = None
    root_row: dict[str, Any] | None = None
    target_session: dict[str, Any] | None = None
    rang_on: str | None = None
    gone_detail: str | None = None
    deadline_claim: dict[str, Any] | None = None
    claim_refused_reason: str | None = None

    try:
        with store.write(claim_modules) as tx:
            check_tx_modules(tx, loaded_exts, ("X3",))
            raw = tx.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
            if raw is None:
                return {"claimed": False, "outcome": "not_found", "message_id": mid}
            row = dict(raw)
            admitted, reason, sess, r_on, g_detail = check_claim_predicates(
                tx,
                row,
                now=ts,
                active_halt_incident=active_halt_incident,
                exts=loaded_exts,
                read_proc=read_proc,
                boot_id_path=boot_id_path,
                catalog=eff_catalog,
            )
            if not admitted or sess is None:
                return {
                    "claimed": False,
                    "outcome": "not_admitted",
                    "message_id": mid,
                    "reason": reason,
                }

            next_claims = int(row["claims"]) + 1
            native_id = _mint_native_id(sess["engine"], mid, next_claims, ts)
            target_gen = sess["generation"] if sess["engine"] in ("claude", "antigravity") else None

            try:
                cur = tx.execute(
                    """UPDATE messages
                          SET state = 'passing',
                              claims = ?,
                              passed_to = ?,
                              generation = ?,
                              native_id = ?,
                              claim_pid = ?,
                              claim_start = ?,
                              claim_boot = ?,
                              rang_on = ?,
                              marked_at = NULL,
                              refused_at = NULL,
                              refused_why = NULL
                        WHERE id = ? AND state = 'waiting' AND claims = ?""",
                    (
                        next_claims,
                        sess["id"],
                        target_gen,
                        native_id,
                        witness["pid"],
                        witness["pid_start"],
                        witness["boot_id"],
                        r_on,
                        mid,
                        int(row["claims"]),
                    ),
                )
            except sqlite3.IntegrityError:
                return {
                    "claimed": False,
                    "outcome": "not_admitted",
                    "message_id": mid,
                    "reason": "session_has_passing",
                }
            if cur.rowcount != 1:
                return {
                    "claimed": False,
                    "outcome": "not_admitted",
                    "message_id": mid,
                    "reason": "claim_race_lost",
                }

            claimed_row = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone())
            root_row = state_messages.root_of(tx, claimed_row)
            target_session = sess
            rang_on = r_on
            gone_detail = g_detail
            deadline_claim = _read_deadline_claim_evidence(tx, claimed_row, root_row, claim_ts=ts)

            for _piece, hook in loaded_exts.hooks_for("X3"):
                hook(
                    tx,
                    message=claimed_row,
                    root=root_row,
                    session=target_session,
                    generation=target_gen,
                    program=target_session["program"],
                    now=ts,
                )
    except StateRefused as err:
        # Required-piece missing propagates loudly (fail-closed); X3 gate refusals abort claim cleanly.
        if err.code.startswith("required_piece_missing:"):
            raise
        claim_refused_reason = err.code
        return {
            "claimed": False,
            "outcome": "refused_by_gate",
            "message_id": mid,
            "reason": claim_refused_reason,
            "detail": err.message,
        }

    assert claimed_row is not None and root_row is not None and target_session is not None
    delivered_text = compose_delivered_text(
        claimed_row,
        root_row,
        rang_on=rang_on,
        gone_detail=gone_detail,
        deadline_claim=deadline_claim,
    )

    # 3. Mark transaction BEFORE calling any adapter (CAS on own witness).
    # For OpenCode, recheck X11 write-half against the current session row inside the mark tx
    # so an in-flight switch that nulled requested_model refuses cleanly before mark/write.
    mark_ts = float(clock())
    with store.write("state") as tx:
        if target_session["engine"] == "opencode":
            fresh_row = tx.execute("SELECT * FROM sessions WHERE id = ?", (target_session["id"],)).fetchone()
            if fresh_row is None or fresh_row["close_requested_at"] is not None:
                return {"claimed": True, "outcome": "target_unavailable_before_mark", "message_id": mid}
            fresh_sess = dict(fresh_row)
            exclusions, ex_err = _read_effective_exclusions(tx, fresh_sess)
            if ex_err is not None:
                proof_ok, proof_why = False, ex_err
            elif exclusions:
                proof = state_sessions.x11_prove_claim(
                    exclusions,
                    engine="opencode",
                    model=fresh_sess["model"],
                    requested_model=fresh_sess["requested_model"],
                    requested_ladder=fresh_sess["requested_ladder"],
                    catalog=eff_catalog,
                )
                proof_ok, proof_why = bool(proof["proved"]), proof["code"] or "not_proved"
            else:
                proof_ok, proof_why = True, None
            if not proof_ok:
                tx.execute(
                    """UPDATE messages
                          SET state = 'waiting', passed_to = NULL, generation = NULL, native_id = NULL,
                              claim_pid = NULL, claim_start = NULL, claim_boot = NULL, rang_on = NULL,
                              marked_at = NULL, refused_at = ?, refused_why = ?
                        WHERE id = ? AND state = 'passing'
                          AND claim_pid = ? AND claim_start = ? AND claim_boot = ? AND marked_at IS NULL""",
                    (mark_ts, proof_why, mid, witness["pid"], witness["pid_start"], witness["boot_id"]),
                )
                return {
                    "claimed": True,
                    "outcome": "refused",
                    "message_id": mid,
                    "refused_why": proof_why,
                }
        cur = tx.execute(
            """UPDATE messages
                  SET marked_at = ?
                WHERE id = ? AND state = 'passing'
                  AND claim_pid = ? AND claim_start = ? AND claim_boot = ?
                  AND marked_at IS NULL""",
            (
                mark_ts,
                mid,
                witness["pid"],
                witness["pid_start"],
                witness["boot_id"],
            ),
        )
        if cur.rowcount != 1:
            return {
                "claimed": True,
                "outcome": "claim_lost_before_mark",
                "message_id": mid,
            }
        claimed_row["marked_at"] = mark_ts

    # 4. Adapter write outside SQLite (I-12).
    engine = target_session["engine"]
    write_status: str
    write_detail: str | None = None

    if engine == "opencode":
        if opencode_prompt is None:
            import oc_client

            prompt_fn = oc_client.oc_prompt
        else:
            prompt_fn = opencode_prompt
        try:
            http_status, data = prompt_fn(
                target_session["id"],
                delivered_text,
                delivery=claimed_row["delivery"],
                id=claimed_row["native_id"],
            )
        except Exception as err:  # noqa: BLE001 — uncertain post-mark transport failure -> not known
            write_status = "not_known"
            write_detail = f"{type(err).__name__}: {err}"
        else:
            if 200 <= int(http_status) < 300:
                write_status = "written"
            elif 400 <= int(http_status) < 500:
                write_status = "refused"
                write_detail = f"http_{http_status}: {str(data)[:240]}"
            else:
                write_status = "not_known"
                write_detail = f"http_{http_status}: {str(data)[:240]}"
    else:
        send_fn = _default_host_send if host_send is None else host_send
        payload = {
            "execution_id": target_session["id"],
            "generation": claimed_row["generation"],
            "message_id": mid,
            "native_id": claimed_row["native_id"],
            "witness": dict(witness),
            "delivery": claimed_row["delivery"],
            "text": delivered_text,
        }
        try:
            reply = send_fn(engine, payload)
        except Exception as err:  # noqa: BLE001 — classify proved pre-write vs post-mark uncertain
            from claude_headless.client import HostError, HostNotSent, HostReplyLost

            if isinstance(err, HostNotSent):
                write_status = "refused"
                write_detail = f"host_not_sent: {err}"
            elif isinstance(err, HostReplyLost):
                write_status = "not_known"
                write_detail = f"host_reply_lost: {err}"
            elif isinstance(err, HostError):
                write_status = "refused"
                write_detail = f"{err.code}: {err}"
            else:
                write_status = "not_known"
                write_detail = f"{type(err).__name__}: {err}"
        else:
            status_val = reply.get("status") if isinstance(reply, Mapping) else None
            if status_val == "written":
                write_status = "written"
            elif status_val in ("refused", "not_written"):
                code = reply.get("code") or status_val
                detail = reply.get("detail") or ""
                write_status = "refused"
                write_detail = f"{code}: {detail}".strip(": ")
            elif status_val == "stdin_ended_mid_frame":
                write_status = "not_known"
                write_detail = f"stdin_ended_mid_frame: {reply.get('detail') or ''}".strip(": ")
            else:
                write_status = "not_known"
                write_detail = f"unexpected_host_reply: {reply!r}"

    # 5. Outcome recording transaction (CAS on own claim witness).
    end_ts = float(clock())
    with store.write("state") as tx:
        if write_status == "written":
            seq = _next_passed_seq(tx, target_session["id"])
            cur = tx.execute(
                """UPDATE messages
                      SET state = 'passed',
                          passed_at = ?,
                          passed_seq = ?
                    WHERE id = ? AND state = 'passing'
                      AND claim_pid = ? AND claim_start = ? AND claim_boot = ?""",
                (
                    end_ts,
                    seq,
                    mid,
                    witness["pid"],
                    witness["pid_start"],
                    witness["boot_id"],
                ),
            )
            if cur.rowcount != 1:
                return {"claimed": True, "outcome": "claim_lost_after_write", "message_id": mid}
            carried = _maybe_carry_on_holder_change(tx, claimed_row, target_session["id"], now=end_ts)
            return {
                "claimed": True,
                "outcome": "passed",
                "message_id": mid,
                "passed_to": target_session["id"],
                "passed_seq": seq,
                "native_id": claimed_row["native_id"],
                "delivery": claimed_row["delivery"],
                "carry_id": None if carried is None else int(carried["id"]),
            }

        if write_status == "refused":
            lifecycle = _target_program_lifecycle(tx, claimed_row["to"], target_session)
            if lifecycle == "sealed":
                cur = tx.execute(
                    """UPDATE messages
                          SET state = 'returned',
                              returned_why = 'sealed',
                              passed_to = NULL,
                              generation = NULL,
                              native_id = NULL,
                              claim_pid = NULL,
                              claim_start = NULL,
                              claim_boot = NULL,
                              rang_on = NULL,
                              marked_at = NULL,
                              refused_at = ?,
                              refused_why = ?
                        WHERE id = ? AND state = 'passing'
                          AND claim_pid = ? AND claim_start = ? AND claim_boot = ?""",
                    (
                        end_ts,
                        write_detail,
                        mid,
                        witness["pid"],
                        witness["pid_start"],
                        witness["boot_id"],
                    ),
                )
                return {
                    "claimed": True,
                    "outcome": "returned" if cur.rowcount == 1 else "claim_lost",
                    "returned_why": "sealed",
                    "message_id": mid,
                    "refused_why": write_detail,
                }
            cur = tx.execute(
                """UPDATE messages
                      SET state = 'waiting',
                          passed_to = NULL,
                          generation = NULL,
                          native_id = NULL,
                          claim_pid = NULL,
                          claim_start = NULL,
                          claim_boot = NULL,
                          rang_on = NULL,
                          marked_at = NULL,
                          refused_at = ?,
                          refused_why = ?
                    WHERE id = ? AND state = 'passing'
                      AND claim_pid = ? AND claim_start = ? AND claim_boot = ?""",
                (
                    end_ts,
                    write_detail,
                    mid,
                    witness["pid"],
                    witness["pid_start"],
                    witness["boot_id"],
                ),
            )
            return {
                "claimed": True,
                "outcome": "refused" if cur.rowcount == 1 else "claim_lost",
                "message_id": mid,
                "refused_why": write_detail,
            }

        # Uncertain / stdin_ended_mid_frame -> not known + engine notice to role:primary.
        recorded = _record_not_known_with_notice(
            tx,
            claimed_row,
            claim_witness=witness,
            reason=write_detail or "uncertain post-mark delivery outcome",
            now=end_ts,
        )
        return {
            "claimed": True,
            "outcome": "not known" if recorded else "claim_lost",
            "message_id": mid,
            "detail": write_detail,
        }


# @beacon[
#   id=msg@settle_one,
#   slice_labels=opc-mail,
#   kind=ast,
#   comment=U4-P4 OpenCode settler for dead marked OpenCode claims: verifies passing + marked_at + opencode engine + I-9 gone claim witness, queries oc_client.oc_inbox for an exact native_id match (zero text/look heuristics), and commits passed (+ carry on holder change) or not known (+ engine notice) by CAS on the dead claim witness.,
# ]
def settle_one(
    store: Store,
    message_id: int | str,
    *,
    opencode_inbox: Callable[[str], list[dict[str, Any]]] | None = None,
    read_proc: Callable[..., str] = state_process.read_process,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Settle one dead marked OpenCode claim by exact native_id match in `oc_client.oc_inbox` (U4-P4)."""
    mid = parse_message_id(message_id)

    with store.read_snapshot() as snap:
        rows = snap.read("SELECT * FROM messages WHERE id = ?", (mid,))
        if not rows:
            return {"settled": False, "outcome": "not_found", "message_id": mid}
        row = dict(rows[0])
        if row["state"] != "passing" or row["marked_at"] is None or not row["passed_to"]:
            return {"settled": False, "outcome": "not_marked_passing", "message_id": mid}
        srows = snap.read("SELECT id, engine FROM sessions WHERE id = ?", (row["passed_to"],))
        if not srows or srows[0]["engine"] != "opencode":
            return {"settled": False, "outcome": "not_opencode", "message_id": mid}

    pstate = read_proc(row["claim_pid"], row["claim_start"], row["claim_boot"])
    if pstate != "gone":
        return {
            "settled": False,
            "outcome": "claim_not_gone",
            "message_id": mid,
            "process": pstate,
        }

    if opencode_inbox is None:
        import oc_client

        inbox_fn = oc_client.oc_inbox
    else:
        inbox_fn = opencode_inbox

    inbox_items = inbox_fn(row["passed_to"])
    matched = any(
        isinstance(item, Mapping) and item.get("id") == row["native_id"]
        for item in inbox_items
    )

    dead_witness = {
        "pid": row["claim_pid"],
        "pid_start": row["claim_start"],
        "boot_id": row["claim_boot"],
    }
    ts = float(clock())

    with store.write("state") as tx:
        if matched:
            seq = _next_passed_seq(tx, row["passed_to"])
            cur = tx.execute(
                """UPDATE messages
                      SET state = 'passed',
                          passed_at = ?,
                          passed_seq = ?
                    WHERE id = ? AND state = 'passing'
                      AND claim_pid = ? AND claim_start = ? AND claim_boot = ?
                      AND marked_at IS NOT NULL""",
                (
                    ts,
                    seq,
                    mid,
                    dead_witness["pid"],
                    dead_witness["pid_start"],
                    dead_witness["boot_id"],
                ),
            )
            if cur.rowcount != 1:
                return {"settled": False, "outcome": "already_settled", "message_id": mid}
            carried = _maybe_carry_on_holder_change(tx, row, row["passed_to"], now=ts)
            return {
                "settled": True,
                "outcome": "passed",
                "message_id": mid,
                "passed_to": row["passed_to"],
                "passed_seq": seq,
                "carry_id": None if carried is None else int(carried["id"]),
            }

        recorded = _record_not_known_with_notice(
            tx,
            row,
            claim_witness=dead_witness,
            reason=f"dead marked OpenCode claim had no exact native_id {row['native_id']!r} in session inbox",
            now=ts,
        )
        if not recorded:
            return {"settled": False, "outcome": "already_settled", "message_id": mid}
        return {
            "settled": True,
            "outcome": "not known",
            "message_id": mid,
            "passed_to": row["passed_to"],
        }


# @beacon[
#   id=msg@MailWorker,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Destination 2 thin facade over pass_one (U4-P3) and settle_one (U4-P4): holds store and clock only with zero Door, Seats, Meta, or look heuristics.,
# ]
class MailWorker:
    """Thin Destination 2 worker facade over `pass_one` and `settle_one`."""

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time) -> None:
        self.store = store
        self.clock = clock

    def pass_one(self, message_id: int | str, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("clock", self.clock)
        return pass_one(self.store, message_id, **kwargs)

    def settle_one(self, message_id: int | str, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("clock", self.clock)
        return settle_one(self.store, message_id, **kwargs)
