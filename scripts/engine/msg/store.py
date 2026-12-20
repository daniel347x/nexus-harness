"""Mail: Destination 2 sending door (`Mail.send`, U4-P1) and single-job loop pass (`Mail.step`, U4-P2).

`Mail.send` resolves callers strictly via I-3 (session identity + check_caller, or kernel-attested listed unit +
act) with zero caller-supplied raw sender override, validates
closed sendable kinds, locked §5.5 wakes, explicit delivery, root-only supersedes, and session-sender reply
addresses for answers, and delegates once to `engine.state.messages.send_message`.

`Mail.step` runs one bounded single-job loop pass reading only SQLite rows, `/proc` via I-9, and
`/var/lib/oc-tripwire/halt.lock` outside SQLite (zero engine/host calls): settles dead claims, returns
superseded and session-closed waiting rows (never sealed-program waiting rows), emits snapshot-prechecked
post-acceptance `program-blocked:` notices via `inspect_recipient` and `resolve_sender_notice_target`
(keeping original program mail strictly `waiting`), picks the oldest due waiting message per target
session (evaluating X11 read-only and required F8 gate `X21` when halted), and launches transient user
units (`oc-pass-<id>-<k>`, `oc-pass-recovery-<id>-<k>`, `oc-settle-<id>-<claims>`).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
import subprocess
import sys
import time
import traceback
from typing import Any

import allocator_providers
from published_source import stable_entry

from .. import identity
from ..state import (
    CoreExtensions,
    StateRefused,
    messages as state_messages,
    process as state_process,
    require_executable_filler,
    sessions as state_sessions,
)
from ..store import StaleBuildError, Store, Tx
from .vocab import (
    DELIVERIES,
    SENDABLE_KINDS,
    InvalidEnvelope,
    parse_recipient,
    parse_record_ap,
    parse_wake,
)
from .worker import (
    DEFAULT_HALT_LOCK,
    _is_seat_address,
    _maybe_carry_on_holder_change,
    _next_passed_seq,
    _record_not_known_with_notice,
    _target_program_lifecycle,
    check_claim_predicates,
    inspect_recipient,
    read_halt_lock,
)


def default_oc_sh() -> Path:
    """Canonical stable path to scripts/oc.sh for launched transient units."""
    return stable_entry("scripts/oc.sh", origin=__file__)


def build_pass_unit_cmd(
    message_id: int,
    next_claims: int,
    *,
    halt_incident: str | None = None,
    halt_lock_path: Path | str = DEFAULT_HALT_LOCK,
    oc_sh: Path | str | None = None,
) -> list[str]:
    """Build the exact `systemd-run --user` command for one pass unit (ordinary or X-13 recovery)."""
    launcher = str(default_oc_sh() if oc_sh is None else Path(oc_sh))
    if halt_incident is None:
        unit_name = f"oc-pass-{message_id}-{next_claims}"
        return [
            "systemd-run",
            "--user",
            "--no-block",
            "--collect",
            "--unit",
            unit_name,
            "-p",
            f"ConditionPathExists=!{Path(halt_lock_path)}",
            "/bin/bash",
            launcher,
            "engine",
            "pass-one",
            str(message_id),
        ]
    unit_name = f"oc-pass-recovery-{message_id}-{next_claims}"
    return [
        "systemd-run",
        "--user",
        "--no-block",
        "--collect",
        "--unit",
        unit_name,
        "/bin/bash",
        launcher,
        "engine",
        "pass-one",
        str(message_id),
        "--halt-incident",
        halt_incident,
    ]


def build_settle_unit_cmd(
    message_id: int,
    claims: int,
    *,
    oc_sh: Path | str | None = None,
) -> list[str]:
    """Build the exact `systemd-run --user` command for one OpenCode settler unit."""
    launcher = str(default_oc_sh() if oc_sh is None else Path(oc_sh))
    unit_name = f"oc-settle-{message_id}-{claims}"
    return [
        "systemd-run",
        "--user",
        "--no-block",
        "--collect",
        "--unit",
        unit_name,
        "/bin/bash",
        launcher,
        "engine",
        "settle-one",
        str(message_id),
    ]


def _launch_failure_detail(res: Any) -> str | None:
    """Return failure detail if `res` carries a nonzero `returncode`, else None."""
    rc = getattr(res, "returncode", 0)
    if rc is None or rc == 0:
        return None
    output = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()[:240]
    return f"exit {rc}: {output}" if output else f"exit {rc}"


def _default_launch_unit(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(cmd, capture_output=True, text=True)
    detail = _launch_failure_detail(res)
    if detail is not None:
        raise RuntimeError(f"systemd-run failed ({detail})")
    return res


class _ReadOnlyCursor:
    """Minimal cursor adapter returned by `_ReadOnlyTxView.execute`."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return list(self._rows)


class _ReadOnlyTxView:
    """Read-only `.execute()`/`.read()` view over `Store.read_snapshot()` enforcing zero writes."""

    def __init__(self, snap: Any) -> None:
        self._snap = snap

    def execute(self, sql: str, args: Any = ()) -> _ReadOnlyCursor:
        return _ReadOnlyCursor(self._snap.read(sql, args))

    def read(self, sql: str, args: Any = ()) -> list[Any]:
        return self._snap.read(sql, args)


_BLOCKED_NOTICE_KINDS: frozenset[str] = frozenset({"steer", "ask", "answer", "carry"})


# @beacon[
#   id=msg@_evaluate_program_blocked_notice,
#   slice_labels=opc-mail,opc-session-lifecycle,
#   kind=ast,
#   comment=Pure read-only predicate shared by Mail.step snapshot precheck and transactional revalidation for program-blocked notices: admits steer/ask/answer/carry plus owner-verified current F5 deadline reports (via Deadlines.current_report, never ordinary timer/covered rings), routes current F5 reports directly to role:primary without CLI-warning suppression while keeping original waiting rows and all non-F5 predicates unchanged.,
# ]
def _evaluate_program_blocked_notice(
    tx: Any,
    row: Mapping[str, Any],
    *,
    now: float,
    read_proc: Callable[..., str] = state_process.read_process,
    boot_id_path: Path = state_process.BOOT_ID_PATH,
) -> dict[str, str] | None:
    """Evaluate whether one waiting program-addressed row triggers a `program-blocked:` notice (§3.2).

    Pure read-only predicate shared by `Mail.step` Step 2's snapshot precheck and transactional
    revalidation. Returns `{notice_key, target, body}` or `None`.
    """
    if row["state"] != "waiting":
        return None
    to_addr = row["to"]
    if not isinstance(to_addr, str) or not to_addr.startswith("program:"):
        return None
    if row["sender"] == "job:oc-base-warm":
        return None

    kind = row["kind"]
    is_current_f5_report = False
    if kind == "ring":
        from ..supervision.deadlines import Deadlines

        if Deadlines.current_report(tx, row) is None:
            return None
        is_current_f5_report = True
    elif kind in _BLOCKED_NOTICE_KINDS:
        if kind == "carry":
            from ..supervision.deadlines import Deadlines

            is_current_f5_report = Deadlines.current_report(tx, row) is not None
    else:
        return None

    mid = int(row["id"])
    root_id = int(row["carry_of"]) if row["carry_of"] is not None else mid
    if state_messages.is_superseded(tx, root_id):
        return None

    wake_due, _rang_on, _gone_detail = state_messages.evaluate_wake(
        tx,
        row,
        now=now,
        read_proc=read_proc,
        boot_id_path=boot_id_path,
    )
    if not wake_due:
        return None

    disp = inspect_recipient(
        tx,
        to_addr,
        delivery=row["delivery"],
        read_proc=read_proc,
        boot_id_path=boot_id_path,
    )
    if disp["program_lifecycle"] != "open" or disp["disposition"] not in ("holder_closed", "no_holder"):
        return None

    holder = disp["holder_row"]
    if not is_current_f5_report:
        holder_closed_at_or_after_accept = (
            disp["disposition"] == "holder_closed"
            and holder is not None
            and holder["close_requested_at"] is not None
            and row["created_at"] is not None
            and float(holder["close_requested_at"]) >= float(row["created_at"])
        )
        if not holder_closed_at_or_after_accept:
            sender = row["sender"]
            sender_row = (
                tx.execute(
                    "SELECT close_requested_at FROM sessions WHERE id = ?",
                    (sender,),
                ).fetchone()
                if isinstance(sender, str) and sender
                else None
            )
            if sender_row is not None and sender_row["close_requested_at"] is None:
                return None

        target = state_messages.resolve_sender_notice_target(
            tx,
            row["sender"],
            exclude_to=to_addr,
            fallback_if_excluded="role:primary",
        )
        if target is None:
            return None
    else:
        target = "role:primary"

    holder_token = str(holder["id"]) if holder is not None else "no-holder"
    notice_key = f"program-blocked:{mid}:{holder_token}:{target}"
    prog_id = str(disp["program"] or to_addr[len("program:") :])
    if disp["disposition"] == "holder_closed" and holder is not None:
        reason_detail = f"holder_closed (holder {holder['id']} has close requested)"
    else:
        reason_detail = "no_holder (no current Conductor)"
    body = (
        f"Message M-{mid} ({row['kind']}) to {to_addr} is blocked ({reason_detail}): "
        f"stored (waiting), NOT delivered; resume required "
        f'(oc.sh launch "{prog_id}" --resume ...). '
        f"Existing message M-{mid} remains waiting and will deliver automatically after successor startup."
    )
    return {
        "notice_key": notice_key,
        "target": target,
        "body": body,
    }


# @beacon[
#   id=msg@Mail,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Destination 2 Mail facade over Unit 2's core state.messages table and Store.write('state'): holds store and clock only, exposing Mail.send (single sending door, U4-P1) and Mail.step (single-job loop pass, U4-P2).,
# ]
class Mail:
    """Single Destination 2 sending door (`send`) and single-job loop pass (`step`) over core `messages`."""

    def __init__(self, store: Store, *, clock=time.time) -> None:
        self.store = store
        self.clock = clock

    # @beacon[
    #   id=msg@Mail.send,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Validate closed SENDABLE_KINDS, locked §5.5 wakes, delivery, record handle, optional free sender reference ref (D4-12), §5.4 recipient, root-only supersedes, and session-sender answer address, then delegate once to engine.state.messages.send_message under I-3 attestation (forwarding CH-F4-1 provenance) with zero raw sender override.,
    # ]
    def send(
        self,
        *,
        kind: str,
        body: str | None,
        key: str | None = None,
        to: str | None = None,
        delivery: str | None = None,
        record: str | None = None,
        reply_to: int | None = None,
        supersedes: int | None = None,
        wake: str | None = None,
        ref: str | None = None,
        door: str | None = None,
        original_text: str | None = None,
        reply_segments_json: str | None = None,
        author_kind: str | None = None,
        act: str | None = None,
        env: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        now: float | None = None,
        tx: Tx | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Validate envelope and commit one message row through core `engine.state.messages.send_message`."""
        if not isinstance(kind, str) or kind not in SENDABLE_KINDS:
            raise InvalidEnvelope(
                f"kind {kind!r} is not sendable through Mail.send; allowed: {', '.join(sorted(SENDABLE_KINDS))}"
            )
        norm_wake = parse_wake(wake)
        if delivery is not None and (not isinstance(delivery, str) or delivery not in DELIVERIES):
            raise InvalidEnvelope(f"delivery must be 'steer' or 'queue', got {delivery!r}")
        norm_record = parse_record_ap(record)
        norm_ref: str | None = None
        if ref is not None:
            if not isinstance(ref, str) or not ref.strip():
                raise StateRefused("invalid_argument", f"ref must be a non-empty string or None, got {ref!r}")
            norm_ref = ref.strip()
        if supersedes is not None and (type(supersedes) is not int or supersedes <= 0):
            raise InvalidEnvelope(f"supersedes must be a positive integer message id, got {supersedes!r}")

        if kind == "answer":
            if to is not None:
                raise InvalidEnvelope("kind='answer' addresses the root ask's session sender; omit 'to'")
            if type(reply_to) is not int or reply_to <= 0:
                raise StateRefused("invalid_argument", "kind='answer' requires a positive integer reply_to")
            norm_to: str | None = None
            norm_key: str | None = key
        else:
            if not isinstance(key, str) or not key.strip():
                raise InvalidEnvelope("key must be a non-empty string")
            norm_key = key.strip()
            norm_to = parse_recipient(to)  # type: ignore[arg-type]

        ts = float(self.clock()) if now is None else float(now)

        def _commit(cur_tx: Tx) -> tuple[dict[str, Any], bool]:
            if supersedes is not None:
                sup_row = cur_tx.execute(
                    "SELECT id, carry_of FROM messages WHERE id = ?",
                    (supersedes,),
                ).fetchone()
                if sup_row is None:
                    raise StateRefused("not_found", f"supersedes target M-{supersedes} not found")
                if sup_row["carry_of"] is not None:
                    raise InvalidEnvelope(
                        f"supersedes M-{supersedes} is a carry; must name a root message"
                    )

            if kind == "answer":
                root = state_messages.root_of(cur_tx, reply_to)
                if root["kind"] != "ask":
                    raise StateRefused(
                        "invalid_argument",
                        f"answer target M-{root['id']} has kind {root['kind']!r}, expected 'ask'",
                    )
                root_sender = root["sender"]
                if (
                    not isinstance(root_sender, str)
                    or not root_sender
                    or cur_tx.execute(
                        "SELECT 1 FROM sessions WHERE id = ?",
                        (root_sender,),
                    ).fetchone()
                    is None
                ):
                    raise StateRefused(
                        "no_reply_address",
                        f"ask M-{root['id']} has no session sender",
                    )

            return state_messages.send_message(
                cur_tx,
                kind=kind,
                body=body,
                key=norm_key,
                to=norm_to,
                delivery=delivery,
                sender=None,
                record=norm_record,
                reply_to=reply_to,
                supersedes=supersedes,
                wake=norm_wake,
                ref=norm_ref,
                door=door,
                original_text=original_text,
                reply_segments_json=reply_segments_json,
                author_kind=author_kind,
                act=act,
                env=env,
                attested_actor=attested_actor,
                now=ts,
            )

        if tx is not None:
            return _commit(tx)
        with self.store.write("state") as cur_tx:
            return _commit(cur_tx)

    # @beacon[
    #   id=msg@Mail.step,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Single-job Destination 2 loop pass (U4-P2 + X-13 SH-U4-02 + AOSNVP R1 + TDTYRZ R2B) making zero engine/host calls: loads declared provider catalog via allocator_providers.load_provider_data() when catalog is None (failing loud on corrupt/unreadable catalog), settles dead claims via I-9 (leaving not known passing), returns superseded/session-closed waiting rows (never sealed) resolving sender targets via state_messages.resolve_sender_notice_target for atomic keyed session-closed:<mid>:<target> notices (excluding warm/self/active covered: rings across carry_of), emits snapshot-prechecked and tx-revalidated program-blocked:<mid>:<holder_token>:<target> notices via inspect_recipient and resolve_sender_notice_target on open holder_closed/no_holder programs when holder closed at/after accept or sender is closed/non-session (leaving original program mail strictly waiting), evaluates due waiting rows with read-only X11 and halt.lock/X21 gate, and launches transient oc-pass, oc-pass-recovery, and oc-settle user units inspecting returncode with independent per-item transactions so any raise or launch refusal suppresses WATCHDOG=1. Step 2 returns waiting rows session_closed when the target row is closed through sessions.row_is_closed (flag or everyday park; never idle).,
    # ]
    def step(
        self,
        *,
        now: float | None = None,
        halt_lock_path: Path | str = DEFAULT_HALT_LOCK,
        launch_unit: Callable[[list[str]], Any] | None = None,
        read_proc: Callable[..., str] = state_process.read_process,
        boot_id_path: Path = state_process.BOOT_ID_PATH,
        exts: CoreExtensions | None = None,
        catalog: Mapping[str, Any] | None = None,
        oc_sh: Path | str | None = None,
    ) -> dict[str, Any]:
        """Run one bounded single-job loop pass reading only SQLite rows, `/proc` (I-9), and `halt.lock`."""
        ts = float(self.clock()) if now is None else float(now)
        launcher = _default_launch_unit if launch_unit is None else launch_unit
        oc_sh_path = default_oc_sh() if oc_sh is None else Path(oc_sh)
        eff_catalog = allocator_providers.load_provider_data() if catalog is None else catalog

        # Read halt.lock once per pass outside SQLite (X-13 SH-U4-02).
        lock_state, lock_incident = read_halt_lock(halt_lock_path)

        settled: list[dict[str, Any]] = []
        returned: list[dict[str, Any]] = []
        picked: list[dict[str, Any]] = []
        launched: list[dict[str, Any]] = []
        settlers_launched: list[dict[str, Any]] = []
        errors: list[str] = []

        def _run_tx(label: str, fn: Callable[[Tx], Any]) -> Any:
            try:
                with self.store.write("state") as cur_tx:
                    return fn(cur_tx)
            except StaleBuildError:
                raise
            except Exception as exc:  # noqa: BLE001 — roll back alone, journal traceback, withhold WATCHDOG=1
                traceback.print_exc(file=sys.stderr)
                errors.append(f"{label}: {type(exc).__name__}: {exc}")
                return None

        # Step 1: Settle dead claims via I-9 (alive / not known stay passing).
        passing_rows: list[dict[str, Any]] = []
        target_engines: dict[str, str] = {}
        with self.store.read_snapshot() as snap:
            for raw in snap.read("SELECT * FROM messages WHERE state = 'passing' ORDER BY id ASC"):
                item = dict(raw)
                passing_rows.append(item)
                pt = item.get("passed_to")
                if pt and pt not in target_engines:
                    srows = snap.read("SELECT engine FROM sessions WHERE id = ?", (pt,))
                    if srows:
                        target_engines[pt] = srows[0]["engine"]

        for row in passing_rows:
            mid = int(row["id"])
            pstate = read_proc(row["claim_pid"], row["claim_start"], row["claim_boot"])
            if pstate != "gone":
                continue

            dead_witness = {
                "pid": row["claim_pid"],
                "pid_start": row["claim_start"],
                "boot_id": row["claim_boot"],
            }

            if row["marked_at"] is None:
                def _settle_unmarked(
                    cur_tx: Tx,
                    *,
                    _mid: int = mid,
                    _w: dict[str, Any] = dead_witness,
                ) -> dict[str, Any] | None:
                    fresh = cur_tx.execute("SELECT * FROM messages WHERE id = ?", (_mid,)).fetchone()
                    if (
                        fresh is None
                        or fresh["state"] != "passing"
                        or fresh["marked_at"] is not None
                        or fresh["claim_pid"] != _w["pid"]
                        or fresh["claim_start"] != _w["pid_start"]
                        or fresh["claim_boot"] != _w["boot_id"]
                    ):
                        return None
                    srow = (
                        cur_tx.execute("SELECT * FROM sessions WHERE id = ?", (fresh["passed_to"],)).fetchone()
                        if fresh["passed_to"]
                        else None
                    )
                    lifecycle = _target_program_lifecycle(cur_tx, fresh["to"], dict(srow) if srow else None)
                    if lifecycle == "sealed":
                        cur = cur_tx.execute(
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
                                      marked_at = NULL
                                WHERE id = ? AND state = 'passing'
                                  AND claim_pid = ? AND claim_start = ? AND claim_boot = ?
                                  AND marked_at IS NULL""",
                            (_mid, _w["pid"], _w["pid_start"], _w["boot_id"]),
                        )
                        if cur.rowcount == 1:
                            return {"id": _mid, "outcome": "returned", "returned_why": "sealed"}
                        return None
                    cur = cur_tx.execute(
                        """UPDATE messages
                              SET state = 'waiting',
                                  passed_to = NULL,
                                  generation = NULL,
                                  native_id = NULL,
                                  claim_pid = NULL,
                                  claim_start = NULL,
                                  claim_boot = NULL,
                                  rang_on = NULL,
                                  marked_at = NULL
                            WHERE id = ? AND state = 'passing'
                              AND claim_pid = ? AND claim_start = ? AND claim_boot = ?
                              AND marked_at IS NULL""",
                        (_mid, _w["pid"], _w["pid_start"], _w["boot_id"]),
                    )
                    if cur.rowcount == 1:
                        return {"id": _mid, "outcome": "waiting"}
                    return None

                res = _run_tx(f"settle-unmarked:M-{mid}", _settle_unmarked)
                if res is not None:
                    settled.append(res)
                continue

            engine = target_engines.get(row["passed_to"] or "")
            if engine == "claude":
                def _settle_claude(
                    cur_tx: Tx,
                    *,
                    _mid: int = mid,
                    _w: dict[str, Any] = dead_witness,
                ) -> dict[str, Any] | None:
                    fresh = cur_tx.execute("SELECT * FROM messages WHERE id = ?", (_mid,)).fetchone()
                    if (
                        fresh is None
                        or fresh["state"] != "passing"
                        or fresh["marked_at"] is None
                        or fresh["claim_pid"] != _w["pid"]
                        or fresh["claim_start"] != _w["pid_start"]
                        or fresh["claim_boot"] != _w["boot_id"]
                    ):
                        return None
                    if _record_not_known_with_notice(
                        cur_tx,
                        dict(fresh),
                        claim_witness=_w,
                        reason="dead marked Claude pass process",
                        now=ts,
                    ):
                        return {"id": _mid, "outcome": "not known"}
                    return None

                res = _run_tx(f"settle-claude:M-{mid}", _settle_claude)
                if res is not None:
                    settled.append(res)
            elif engine == "antigravity":
                def _settle_neon(
                    cur_tx: Tx,
                    *,
                    _mid: int = mid,
                    _w: dict[str, Any] = dead_witness,
                ) -> dict[str, Any] | None:
                    fresh = cur_tx.execute("SELECT * FROM messages WHERE id = ?", (_mid,)).fetchone()
                    if (
                        fresh is None
                        or fresh["state"] != "passing"
                        or fresh["marked_at"] is None
                        or fresh["claim_pid"] != _w["pid"]
                        or fresh["claim_start"] != _w["pid_start"]
                        or fresh["claim_boot"] != _w["boot_id"]
                    ):
                        return None
                    fresh_dict = dict(fresh)
                    if fresh_dict["replied_at"] is not None:
                        seq = _next_passed_seq(cur_tx, fresh_dict["passed_to"])
                        cur = cur_tx.execute(
                            """UPDATE messages
                                  SET state = 'passed',
                                      passed_at = ?,
                                      passed_seq = ?
                                WHERE id = ? AND state = 'passing'
                                  AND claim_pid = ? AND claim_start = ? AND claim_boot = ?
                                  AND marked_at IS NOT NULL AND replied_at IS NOT NULL""",
                            (ts, seq, _mid, _w["pid"], _w["pid_start"], _w["boot_id"]),
                        )
                        if cur.rowcount == 1:
                            carried = _maybe_carry_on_holder_change(
                                cur_tx,
                                fresh_dict,
                                fresh_dict["passed_to"],
                                now=ts,
                            )
                            return {
                                "id": _mid,
                                "outcome": "passed",
                                "passed_seq": seq,
                                "carry_id": None if carried is None else int(carried["id"]),
                            }
                        return None
                    if _record_not_known_with_notice(
                        cur_tx,
                        fresh_dict,
                        claim_witness=_w,
                        reason="dead marked Neon pass process without recorded reply",
                        now=ts,
                    ):
                        return {"id": _mid, "outcome": "not known"}
                    return None

                res = _run_tx(f"settle-neon:M-{mid}", _settle_neon)
                if res is not None:
                    settled.append(res)
            elif engine == "opencode":
                # Tolerated (X-13 amend-x13.md:37,84): no halted-mode settler branch during a halt.
                if lock_state == "absent":
                    cmd = build_settle_unit_cmd(mid, int(row["claims"]), oc_sh=oc_sh_path)
                    try:
                        res = launcher(cmd)
                        fail_detail = _launch_failure_detail(res)
                        if fail_detail is not None:
                            err_msg = f"launch-settle:M-{mid}: {fail_detail}"
                            print(err_msg, file=sys.stderr, flush=True)
                            errors.append(err_msg)
                        else:
                            settlers_launched.append(
                                {"id": mid, "unit": f"oc-settle-{mid}-{int(row['claims'])}", "cmd": cmd}
                            )
                    except StaleBuildError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        traceback.print_exc(file=sys.stderr)
                        errors.append(f"launch-settle:M-{mid}: {type(exc).__name__}: {exc}")

        # Step 2: Final-fact returns on waiting rows (superseded, or session_closed on a closed target: flag or everyday park, never idle; NEVER sealed)
        # and post-acceptance program-blocked notices (leaving program waiting rows strictly waiting).
        return_candidates: list[int] = []
        blocked_candidates: list[int] = []
        with self.store.read_snapshot() as snap:
            view = _ReadOnlyTxView(snap)
            for raw in snap.read(
                'SELECT id, "to", kind, sender, delivery, wake, carry_of, created_at, state '
                "FROM messages WHERE state = 'waiting' ORDER BY id ASC"
            ):
                row = dict(raw)
                mid = int(row["id"])
                root_id = int(row["carry_of"]) if row["carry_of"] is not None else mid
                if state_messages.is_superseded(view, root_id):
                    return_candidates.append(mid)
                    continue
                if not _is_seat_address(row["to"]):
                    srows = snap.read("SELECT close_requested_at, parked_reason FROM sessions WHERE id = ?", (row["to"],))
                    if srows and state_sessions.row_is_closed(srows[0]):
                        return_candidates.append(mid)
                    continue
                blocked = _evaluate_program_blocked_notice(
                    view,
                    row,
                    now=ts,
                    read_proc=read_proc,
                    boot_id_path=boot_id_path,
                )
                if blocked is not None and not snap.read(
                    "SELECT 1 FROM messages WHERE key = ?",
                    (blocked["notice_key"],),
                ):
                    blocked_candidates.append(mid)

        for mid in return_candidates:
            def _return_one(cur_tx: Tx, *, _mid: int = mid) -> dict[str, Any] | None:
                fresh = cur_tx.execute(
                    'SELECT id, "to", kind, sender, state, carry_of FROM messages WHERE id = ?',
                    (_mid,),
                ).fetchone()
                if fresh is None or fresh["state"] != "waiting":
                    return None
                root_id = int(fresh["carry_of"]) if fresh["carry_of"] is not None else _mid
                if state_messages.is_superseded(cur_tx, root_id):
                    cur = cur_tx.execute(
                        "UPDATE messages SET state = 'returned', returned_why = 'superseded' "
                        "WHERE id = ? AND state = 'waiting'",
                        (_mid,),
                    )
                    if cur.rowcount == 1:
                        return {"id": _mid, "returned_why": "superseded"}
                    return None
                if not _is_seat_address(fresh["to"]):
                    srow = cur_tx.execute(
                        "SELECT close_requested_at, parked_reason FROM sessions WHERE id = ?",
                        (fresh["to"],),
                    ).fetchone()
                    if srow is not None and state_sessions.row_is_closed(srow):
                        cur = cur_tx.execute(
                            "UPDATE messages SET state = 'returned', returned_why = 'session_closed' "
                            "WHERE id = ? AND state = 'waiting'",
                            (_mid,),
                        )
                        if cur.rowcount == 1:
                            if (
                                fresh["kind"] in _BLOCKED_NOTICE_KINDS
                                and fresh["sender"] != "job:oc-base-warm"
                            ):
                                sender = fresh["sender"]
                                target = state_messages.resolve_sender_notice_target(
                                    cur_tx,
                                    sender,
                                    exclude_to=fresh["to"],
                                    fallback_if_excluded=None,
                                )
                                if target is not None:
                                    carry_ids = [
                                        int(r["id"])
                                        for r in cur_tx.execute(
                                            "SELECT id FROM messages WHERE carry_of = ? ORDER BY id ASC",
                                            (root_id,),
                                        ).fetchall()
                                    ]
                                    chain_ids = sorted({root_id, _mid, *carry_ids})
                                    ring_wakes = tuple(f"covered:{cid}" for cid in chain_ids)
                                    ring_addresses = [target]
                                    sender_row = (
                                        cur_tx.execute(
                                            "SELECT id, seat, holds_seat, close_requested_at "
                                            "FROM sessions WHERE id = ?",
                                            (sender,),
                                        ).fetchone()
                                        if isinstance(sender, str) and sender
                                        else None
                                    )
                                    if (
                                        sender_row is not None
                                        and sender_row["close_requested_at"] is None
                                        and sender_row["holds_seat"] == 1
                                        and sender_row["seat"] == target
                                        and sender_row["id"] != target
                                    ):
                                        ring_addresses.append(str(sender_row["id"]))
                                    wake_ph = ", ".join("?" for _ in ring_wakes)
                                    ring_rows: list[Any] = []
                                    for ring_addr in ring_addresses:
                                        ring_rows.extend(
                                            cur_tx.execute(
                                                f'SELECT id, carry_of FROM messages '
                                                f'WHERE "to" = ? AND state = \'waiting\' '
                                                f"AND kind = 'ring' AND wake IN ({wake_ph}) "
                                                f"ORDER BY id ASC",
                                                (ring_addr, *ring_wakes),
                                            ).fetchall()
                                        )
                                    already_ringing = any(
                                        not state_messages.is_superseded(
                                            cur_tx,
                                            int(r["carry_of"]) if r["carry_of"] is not None else int(r["id"]),
                                        )
                                        for r in ring_rows
                                    )
                                    if not already_ringing:
                                        state_messages.notice(
                                            cur_tx,
                                            key=f"session-closed:{_mid}:{target}",
                                            sender="engine",
                                            to=target,
                                            body=(
                                                f"Message M-{_mid} ({fresh['kind']}) to closed session {fresh['to']} "
                                                f"was not delivered (returned: session_closed)"
                                            ),
                                            now=ts,
                                        )
                            return {"id": _mid, "returned_why": "session_closed"}
                return None

            res = _run_tx(f"return-waiting:M-{mid}", _return_one)
            if res is not None:
                returned.append(res)

        for mid in blocked_candidates:
            def _notify_program_blocked(cur_tx: Tx, *, _mid: int = mid) -> dict[str, Any] | None:
                fresh = cur_tx.execute(
                    'SELECT id, "to", kind, sender, delivery, wake, carry_of, created_at, state '
                    "FROM messages WHERE id = ?",
                    (_mid,),
                ).fetchone()
                if fresh is None:
                    return None
                blocked = _evaluate_program_blocked_notice(
                    cur_tx,
                    dict(fresh),
                    now=ts,
                    read_proc=read_proc,
                    boot_id_path=boot_id_path,
                )
                if blocked is None:
                    return None
                notice_row, created = state_messages.notice(
                    cur_tx,
                    key=blocked["notice_key"],
                    sender="engine",
                    to=blocked["target"],
                    body=blocked["body"],
                    now=ts,
                )
                if not created:
                    return None
                return {"id": int(notice_row["id"]), "key": blocked["notice_key"], "to": blocked["target"]}

            _run_tx(f"program-blocked:M-{mid}", _notify_program_blocked)

        # Step 3 & 4: Pick oldest due waiting per target session (zero engine calls) and launch transient units.
        if lock_state == "unreadable":
            msg = f"halt_lock_unreadable: {halt_lock_path} unreadable or malformed; failed closed picking 0 rows"
            print(msg, file=sys.stderr, flush=True)
            errors.append(msg)
        else:
            active_halt_incident = lock_incident if lock_state == "active" else None
            loaded_exts = identity.load_extension_fillers() if exts is None else exts
            gate_ok = True
            if active_halt_incident is not None:
                try:
                    require_executable_filler("F8", "X21", registry=loaded_exts)
                except StateRefused as err:
                    traceback.print_exc(file=sys.stderr)
                    errors.append(f"{err.code}: {err.message}")
                    gate_ok = False

            if gate_ok:
                picked_sessions: set[str] = set()
                try:
                    with self.store.read_snapshot() as snap:
                        view = _ReadOnlyTxView(snap)
                        wrows = snap.read("SELECT * FROM messages WHERE state = 'waiting' ORDER BY id ASC")
                        for raw in wrows:
                            row = dict(raw)
                            admitted, _why, sess, rang_on, gone_detail = check_claim_predicates(
                                view,
                                row,
                                now=ts,
                                active_halt_incident=active_halt_incident,
                                exts=loaded_exts,
                                read_proc=read_proc,
                                boot_id_path=boot_id_path,
                                catalog=eff_catalog,
                            )
                            if admitted and sess is not None and sess["id"] not in picked_sessions:
                                picked_sessions.add(sess["id"])
                                picked.append(
                                    {
                                        "id": int(row["id"]),
                                        "to": row["to"],
                                        "target_session": sess["id"],
                                        "claims": int(row["claims"]),
                                        "rang_on": rang_on,
                                        "gone_detail": gone_detail,
                                    }
                                )
                except StaleBuildError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    traceback.print_exc(file=sys.stderr)
                    errors.append(f"pick: {type(exc).__name__}: {exc}")
                    picked.clear()

                for item in picked:
                    mid = item["id"]
                    next_claims = item["claims"] + 1
                    cmd = build_pass_unit_cmd(
                        mid,
                        next_claims,
                        halt_incident=active_halt_incident,
                        halt_lock_path=halt_lock_path,
                        oc_sh=oc_sh_path,
                    )
                    unit_name = (
                        f"oc-pass-{mid}-{next_claims}"
                        if active_halt_incident is None
                        else f"oc-pass-recovery-{mid}-{next_claims}"
                    )
                    try:
                        res = launcher(cmd)
                        fail_detail = _launch_failure_detail(res)
                        if fail_detail is not None:
                            err_msg = f"launch-pass:M-{mid}: {fail_detail}"
                            print(err_msg, file=sys.stderr, flush=True)
                            errors.append(err_msg)
                        else:
                            launched.append(
                                {
                                    "id": mid,
                                    "unit": unit_name,
                                    "cmd": cmd,
                                    "halt_incident": active_halt_incident,
                                    "rang_on": item["rang_on"],
                                    "gone_detail": item["gone_detail"],
                                }
                            )
                    except StaleBuildError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        traceback.print_exc(file=sys.stderr)
                        errors.append(f"launch-pass:M-{mid}: {type(exc).__name__}: {exc}")

        return {
            "now": ts,
            "halt_lock": lock_state,
            "halt_incident": lock_incident,
            "settled": settled,
            "returned": returned,
            "picked": picked,
            "launched": launched,
            "settlers_launched": settlers_launched,
            "errors": errors,
        }
