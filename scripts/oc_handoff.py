#!/usr/bin/env python3
"""oc_handoff.py — Destination 2 cutover Conductor handoff (Design §10.2, Core X11, Desk D-648 point 2).

    oc.sh handoff "[ap:P]" --covers M-<n> --model <provider/model> --variant <level> [--note-file F]

Exact 6-step act:
  1. Pre-effect refusals (nothing written): caller is one I-3 session holding `program:[ap:P]`
     (refuses none or several identities), `--model` and `--variant` both given and `--model` has
     an exact entry in the provider model catalog, `lifecycle == 'open'`, `excluded_families` is
     recorded, and Core X11 (`sessions.x11_admit_request`) admits `--model` across all three
     engines (claude, opencode, antigravity — zero engine-name refusal, zero baton check, reads NO
     program `kind`).
  2. Outgoing stop: `sessions.stop(store, caller=outgoing, covers=M, kind="handoff")`.
  3. Start successor with NO input (`role='conductor'`, `parent=outgoing`, `seat=program:[ap:P]`,
     `holds_seat=0`): on protected Claude awaits host first-generation confirmation + supported
     route readback + alive process + admitted stored model (zero timeout); on protected Neon
     verifies immutable setup receipt `sessions.model == requested_model` + alive process; on
     protected OpenCode verifies `requested_model` via Core X11. Any failure closes successor via
     Core I-8 and refuses, leaving outgoing seated.
  4. ONE `sessions.seat(case 1, handoff_close_outgoing=True, first_input=M1[key=f"handoff:{succ}"],
     protected_proof=...)` transaction running `x11_prove_protected_seating` CAS, carries, and
     outgoing act-stop mark. A losing concurrent act or CAS failure stops its successor via
     I-8 and refuses.
  5. Desk D-648 point 2 delivery watch: `oc_seat.await_first_input_delivery` on successor's `M1`
     (read-only, zero timer/poll) and receipt output.
  6. Outgoing engine stop via I-8 (`wait_for_no_passing` + stop using `Room.session(outgoing)["engine"]`).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import gpt62_launch_guard  # noqa: E402
import oc_backend  # noqa: E402
import oc_client  # noqa: E402
import oc_launch  # noqa: E402
import oc_receipt  # noqa: E402
import oc_seat  # noqa: E402
from engine import identity, state as engine_state  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.operations import fillers as ops_fillers  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, sessions as state_sessions  # noqa: E402
from engine.store import Store, StoreError  # noqa: E402


def _parse_covers(value: int | str) -> int:
    """Parse `M-<n>` or positive integer `<n>` strictly."""
    if isinstance(value, bool):
        raise oc_backend.SeatError("❌ invalid_argument: --covers must be M-<n> or a positive integer", oc_backend.EXIT_ERROR, code="invalid_argument")
    if isinstance(value, int):
        mid = value
    else:
        text = str(value or "").strip()
        if text[:2].lower() == "m-" and text[2:].isdigit():
            mid = int(text[2:])
        elif text.isdigit():
            mid = int(text)
        else:
            raise oc_backend.SeatError(
                f"❌ invalid_argument: --covers must be M-<n> or a positive integer, got {value!r}",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )
    if mid < 1:
        raise oc_backend.SeatError(
            f"❌ invalid_argument: --covers must be positive, got {value!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    return mid


def _require_model_in_catalog(model: str, catalog: Mapping[str, Any] | None) -> None:
    """Design §10.2 step 1: `--model` must have an exact entry in the provider model catalog."""
    if not isinstance(catalog, Mapping) or not isinstance(catalog.get("models"), Mapping):
        raise oc_backend.SeatError(
            f"❌ not_proved: provider model catalog is absent; cannot verify {model!r}",
            oc_backend.EXIT_ERROR,
            code="not_proved",
        )
    entry = catalog["models"].get(model)
    if not isinstance(entry, Mapping) or not isinstance(entry.get("family"), str) or not entry["family"].strip():
        raise oc_backend.SeatError(
            f"❌ model_not_in_catalog: model {model!r} is absent from provider model catalog",
            oc_backend.EXIT_ERROR,
            code="model_not_in_catalog",
        )


def _stop_engine_process(
    session_id: str,
    engine: str,
    *,
    generation: int | None = None,
    host: Any = None,
    store: Store | None = None,
    stop_receipt: Mapping[str, Any] | None = None,
    entry_point: str = "oc_handoff._stop_engine_process",
) -> Any:
    """Carry the original handoff stop receipt to the shared engine actuator (Core I-8 engine step)."""
    if engine not in ("opencode", "claude", "antigravity"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: unsupported engine for close stop: {engine!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if engine in ("claude", "antigravity") and (isinstance(generation, bool) or generation is None):
        raise oc_backend.SeatError(
            f"❌ generation_not_recorded: {engine} session {session_id!r} has no closed generation to stop",
            oc_backend.EXIT_ERROR,
            code="generation_not_recorded",
        )
    if store is not None:
        return oc_seat._stop_session_engine(
            engine,
            session_id,
            generation,
            host=host,
            store=store,
            stop_receipt=stop_receipt,
            entry_point=entry_point,
        )
    if engine == "opencode":
        if stop_receipt is not None and stop_receipt.get("finish_mode") == "after_turn":
            return {"status": "no_abort", "engine": engine}
        return oc_client.oc_interrupt(session_id)
    conn = host if host is not None else oc_backend.connect(require_seats=False, wait=True)
    extra = {"stop_id": stop_receipt["stop_id"]} if stop_receipt is not None else {}
    if engine == "claude":
        return conn.call("close_session", session_id=session_id, generation=generation, **extra)
    return conn.call("antigravity", operation="close", session_id=session_id, generation=generation, **extra)


def _close_successor_on_failure(
    store: Store,
    *,
    successor_id: str,
    successor_engine: str,
    caller_id: str,
    env: Mapping[str, Any] | None,
    host: Any = None,
) -> dict[str, Any]:
    """Stop an unseated or losing successor through the same admitted stop door with its oc_handoff.close_successor_on_failure origin."""
    import oc_seat
    try:
        oc_seat.stop_session(
            successor_id, store=store, host=host, by=caller_id, env=env,
            entry_point="oc_handoff.close_successor_on_failure",
        )
    except (StateRefused, StoreError, oc_backend.SeatError, RuntimeError) as exc:
        return {"closed_row": False, "close_error": f"{getattr(exc, 'code', type(exc).__name__)}: {exc}"}
    return {"closed_row": True, "close_error": None}


def _handoff_m1_body(program: str, seat_number: int, note_text: str | None) -> str:
    """Compose Design §10.2 step 4's INIT/root-authority-first M1 opening plus optional verbatim note text."""
    opening = (
        f"You are Conductor -{int(seat_number):03d} of {program}. "
        "Read [ap:QE4RXD] (INIT) and follow it: check the program root and its governing authority "
        "before any default memory read or fixture creation "
        "(a root with profile: quick routes to [ap:XUWU84], and an expressly appointed sole plan governs under its own contract). "
        "What is in flight, what you wait on and what reached you are in Room: "
        f'oc.sh room program "{program}".'
    )
    if note_text:
        return f"{opening}\n\n{note_text}"
    return opening


def execute_handoff(
    *,
    program: str,
    covers: int | str,
    model: str | None,
    variant: str | None,
    note_file: str | None = None,
    note_text: str | None = None,
    allow_gpt62: bool = False,
    no_wait: bool = False,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Execute Design §10.2's exact 6-step C7 Conductor handoff with Core X11 and Desk D-648 point 2."""
    # ---- Step 1: Pre-effect refusals (nothing written)
    prog_id = oc_launch.canonical_program(program)
    covers_id = _parse_covers(covers)

    # I-3 single-session caller identity (refuses none or several identities before any effect).
    try:
        caller_id = identity.session_identity(env)
    except IdentityRefused as err:
        raise oc_backend.SeatError(f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code) from None

    # Required --model and --variant; ONE backend_for call; exact catalog entry required.
    succ_engine, choice, canonical_model, variant_str = oc_launch._resolve_model_and_engine(
        model, variant, allow_gpt62=allow_gpt62
    )
    eff_catalog = oc_seat.load_provider_catalog() if catalog is None else catalog
    _require_model_in_catalog(canonical_model, eff_catalog)

    # Read optional --note-file verbatim before any effect.
    effective_note = note_text
    if note_file is not None:
        effective_note = oc_seat.read_text_source(note_file, strip=False, allow_empty=True)

    target_store, target_room, owned = oc_launch._open_store_and_room(store=store, room=room)
    try:
        # Verify caller holds program:[ap:P] and read outgoing session's engine from its row.
        seat_name = f"program:{prog_id}"
        seat_ans = target_room.seat(seat_name)
        if not isinstance(seat_ans, dict) or seat_ans.get("ok") is not True:
            err = (seat_ans or {}).get("error") if isinstance(seat_ans, dict) else {}
            code = (err or {}).get("code") or "room_error"
            raise oc_backend.SeatError(
                f"❌ {code}: {(err or {}).get('message') or f'could not read {seat_name}'}",
                oc_backend.EXIT_ERROR,
                code=code,
            )
        seat_data = seat_ans["data"]
        if seat_data.get("status") != "held" or seat_data.get("holder") != caller_id:
            raise oc_backend.SeatError(
                f"❌ no_authority: caller {caller_id!r} does not hold {seat_name} (holder: {seat_data.get('holder')!r})",
                oc_backend.EXIT_ERROR,
                code="no_authority",
            )
        if seat_data.get("purge_state") == "purged":
            raise oc_backend.SeatError(
                f"❌ session_deleted: caller {caller_id!r} is deleted",
                oc_backend.EXIT_ERROR,
                code="session_deleted",
            )
        outgoing_row = oc_seat._require_room_session(target_room, caller_id, live=False)
        outgoing_engine = outgoing_row["engine"]

        # Read program lifecycle & excluded_families ONLY (NEVER calls Room.program_kind or reads kind!).
        prog_ans = target_room.program(prog_id, live=False)
        if not isinstance(prog_ans, dict) or prog_ans.get("ok") is not True:
            err = (prog_ans or {}).get("error") if isinstance(prog_ans, dict) else {}
            code = (err or {}).get("code") or "no_program"
            if code == "not_found":
                code = "no_program"
            raise oc_backend.SeatError(
                f"❌ {code}: {(err or {}).get('message') or f'program {prog_id} has no row'}",
                oc_backend.EXIT_ERROR,
                code=code,
            )
        prog_row = prog_ans["data"]
        lifecycle = prog_row.get("lifecycle")
        if lifecycle == "sealed":
            raise oc_backend.SeatError(
                f"❌ sealed: program {prog_id} is sealed; handoff refused before any effect",
                oc_backend.EXIT_ERROR,
                code="sealed",
            )
        if lifecycle != "open":
            raise oc_backend.SeatError(
                f"❌ program_not_open: program {prog_id} lifecycle is {lifecycle!r}, not 'open'",
                oc_backend.EXIT_ERROR,
                code="program_not_open",
            )
        excluded_families = prog_row.get("excluded_families")
        if excluded_families is None:
            raise oc_backend.SeatError(
                f"❌ not_recorded: exclusions for program {prog_id} are not recorded",
                oc_backend.EXIT_ERROR,
                code="not_recorded",
            )
        if excluded_families:
            admit = state_sessions.x11_admit_request(
                excluded_families,
                requested_model=canonical_model,
                catalog=eff_catalog,
            )
            if not admit["proved"]:
                raise oc_backend.SeatError(
                    f"❌ {admit['code']}: {admit['reason']}",
                    oc_backend.EXIT_ERROR,
                    code=admit["code"],
                )

        # ---- Step 2: Outgoing stop (kind="handoff", covers=M)
        try:
            stop_res = state_sessions.stop(
                target_store,
                caller=caller_id,
                covers=covers_id,
                kind="handoff",
                env=env,
                now=now,
            )
        except StateRefused as exc:
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

        # ---- Step 3: Start successor with NO input (role='conductor', parent=outgoing, seat=program:P, holds_seat=0)
        prior_num = int(seat_data.get("seat_number") or 0)
        succ_title = f"{prog_id}-{prior_num + 1:03d} · {prog_row.get('title') or prog_id}"
        caller_check = oc_seat._ipc_caller_check(caller_id, env)
        succ_id, host_reply = oc_launch._start_conductor_no_input(
            engine=succ_engine,
            choice=choice,
            canonical_model=canonical_model,
            variant=variant_str,
            program=prog_id,
            title=succ_title,
            parent=caller_id,
            target=None,
            excluded_families=excluded_families,
            caller_check=caller_check,
            host=host,
        )

        # For OpenCode, commit the successor's `sessions` row now (with holds_seat=0, no input).
        if succ_engine == "opencode":
            halt_pf = ops_fillers.read_halt_recovery_preflight()
            try:
                with target_store.write(engine_state.start_write_modules()) as tx:
                    start_res = state_sessions.start(
                        tx,
                        core_row={
                            "id": succ_id,
                            "engine": "opencode",
                            "program": prog_id,
                            "program_kind": "program",
                            "parent": caller_id,
                            "role": oc_launch.CONDUCTOR_AGENT,
                            "requested_model": canonical_model,
                            "effort": variant_str,
                            "seat": seat_name,
                            "close_on_done": 0,
                        },
                        caller_check={"caller": caller_id, "env": env},
                        preflight={"halt_lock": halt_pf},
                        start_args={
                            "role": oc_launch.CONDUCTOR_AGENT,
                            "row": "CONDUCTOR",
                            "program": prog_id,
                            "seat": seat_name,
                            "parent": caller_id,
                            "requested_model": canonical_model,
                            "variant": variant_str,
                            "auto_resume_on_mail": 0,
                        },
                        post_create_refusal_mode=True,
                        catalog=eff_catalog,
                        env=env,
                        now=now,
                    )
                if start_res.get("refused"):
                    try:
                        oc_seat._stop_session_engine(
                            "opencode",
                            succ_id,
                            None,
                            store=target_store,
                            entry_point="oc_handoff.successor_start_refused",
                            requester={"kind": "verified_actor", "actor": caller_id},
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    raise oc_backend.SeatError(
                        f"❌ {start_res['code']}: {start_res['message']}",
                        oc_backend.EXIT_ERROR,
                        code=start_res["code"],
                    )
            except StateRefused as exc:
                try:
                    oc_seat._stop_session_engine(
                        "opencode",
                        succ_id,
                        None,
                        store=target_store,
                        entry_point="oc_handoff.successor_start_refused",
                        requester={"kind": "verified_actor", "actor": caller_id},
                    )
                except Exception:  # noqa: BLE001
                    pass
                raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

        # Protected-program step-3 verification across all three engines (zero timeout).
        # When exclusions == [], protected_proof stays None so if exclusions turn non-empty before step 4,
        # step 4's x11_prove_protected_seating refuses cleanly and closes the successor.
        protected_proof: dict[str, Any] | None = None
        if excluded_families:
            try:
                if succ_engine == "opencode":
                    succ_row = oc_seat._require_room_session(target_room, succ_id, live=False)
                    if succ_row.get("purge_state") == "purged":
                        raise oc_backend.SeatError(
                            f"❌ session_deleted: successor {succ_id} is deleted",
                            oc_backend.EXIT_ERROR,
                            code="session_deleted",
                        )
                    req_m = succ_row.get("requested_model")
                    admit = state_sessions.x11_admit_request(
                        excluded_families, requested_model=req_m, catalog=eff_catalog
                    )
                    if not admit["proved"]:
                        raise oc_backend.SeatError(
                            f"❌ {admit['code']}: {admit['reason']}",
                            oc_backend.EXIT_ERROR,
                            code=admit["code"],
                        )
                    protected_proof = {"requested_model": req_m}
                else:
                    protected_proof = oc_launch._build_protected_proof(
                        engine=succ_engine,
                        session_id=succ_id,
                        canonical_model=canonical_model,
                        excluded_families=excluded_families,
                        host_reply=host_reply,
                        room=target_room,
                        catalog=eff_catalog,
                    )
            except oc_backend.SeatError:
                _close_successor_on_failure(
                    target_store,
                    successor_id=succ_id,
                    successor_engine=succ_engine,
                    caller_id=caller_id,
                    env=env,
                    host=host,
                )
                raise

        # ---- Step 4: ONE sessions.seat(case 1, handoff_close_outgoing=True, M1, protected_proof) transaction
        m1_key = f"handoff:{succ_id}"
        outgoing_closed_generation: int | None = None
        try:
            with target_store.write(engine_state.seat_write_modules()) as tx:
                prior_row = tx.execute(
                    "SELECT seat_number FROM sessions WHERE seat = ? AND seat IS NOT NULL ORDER BY seat_number DESC LIMIT 1",
                    (seat_name,),
                ).fetchone()
                next_num = (int(prior_row["seat_number"]) + 1) if prior_row is not None else 1
                m1_body = _handoff_m1_body(prog_id, next_num, effective_note)
                seat_res = state_sessions.seat(
                    tx,
                    seat=seat_name,
                    session=succ_id,
                    expect_holder=caller_id,
                    first_input={
                        "key": m1_key,
                        "kind": "steer",
                        "sender": caller_id,
                        "body": m1_body,
                        "delivery": "steer",
                    },
                    caller=caller_id,
                    env=env,
                    handoff_close_outgoing=True,
                    protected_proof=protected_proof,
                    catalog=eff_catalog,
                    entry_point="oc_handoff.execute_handoff",
                    now=now,
                )
                closed_out_ans = target_room.session(caller_id, tx=tx, live=False)
                if isinstance(closed_out_ans, dict) and closed_out_ans.get("ok") is True:
                    outgoing_closed_generation = closed_out_ans["data"]["generation"]
        except StateRefused as exc:
            _close_successor_on_failure(
                target_store,
                successor_id=succ_id,
                successor_engine=succ_engine,
                caller_id=caller_id,
                env=env,
                host=host,
            )
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

        # ---- Step 5: Desk D-648 point 2 delivery confirmation on successor's M1 (read-only, zero timer/poll)
        delivery_res = (
            None
            if no_wait
            else oc_seat.await_first_input_delivery(target_room, seat_res["seat_input"], succ_id)
        )

        # ---- Step 6: Stop outgoing engine via Core I-8 carrying seat's original stop receipt
        outgoing_receipt = seat_res.get("stop_receipt")
        if outgoing_receipt is None or outgoing_receipt["finish_mode"] == "immediate":
            state_sessions.wait_for_no_passing(target_store, session=caller_id)
        _stop_engine_process(
            caller_id,
            outgoing_engine,
            generation=outgoing_closed_generation,
            host=host,
            store=target_store,
            stop_receipt=outgoing_receipt,
            entry_point="oc_handoff.execute_handoff",
        )

        return {
            "ok": True,
            "program": prog_id,
            "outgoing": caller_id,
            "outgoing_engine": outgoing_engine,
            "covered_seq": stop_res["covered_seq"],
            "successor": succ_id,
            "successor_engine": succ_engine,
            "model": canonical_model,
            "variant": variant_str,
            "seat": seat_name,
            "seat_number": seat_res["seat_number"],
            "message_id": seat_res["seat_input"],
            "m1_key": m1_key,
            "carries": seat_res["carries"],
            "delivery": delivery_res,
        }
    finally:
        oc_launch._close_if_owned(target_store, owned)


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        prog="oc.sh handoff",
        description="Execute Design §10.2's cutover Conductor handoff: stop → start → seat(case 1) → confirm M1 → stop outgoing.",
    )
    command.add_argument("program", help="The open program root handle, e.g. [ap:T9Z3NQ]")
    command.add_argument("--covers", required=True, help="Input message ID covered by the outgoing stop (M-<n> or <n>)")
    command.add_argument("--model", required=True, help="REQUIRED successor provider/model")
    command.add_argument("--variant", required=True, choices=oc_seat.VARIANTS, help="REQUIRED successor thinking level")
    command.add_argument("--note-file", help="Optional UTF-8 file (or - for stdin) appended verbatim to successor M1")
    command.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    command.add_argument("--no-wait", action="store_true", help="Skip Desk D-648 point 2 M1 delivery watch")
    command.add_argument("--json", action="store_true", help="Print the handoff receipt as JSON")
    return command


# @beacon[
#   id=oc-handoff@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=CLI entry point for Design §10.2's cutover Conductor handoff: pre-effect I-3/lifecycle/X11 refusals (reading no program kind), outgoing handoff stop, no-input successor start forwarding caller_check on Claude/Neon and reading halt.lock outside SQLite for OpenCode (recording row='CONDUCTOR' and OpenCode canonical effort=variant with per-engine protected confirmation), atomic sessions.seat(case 1, handoff_close_outgoing=True, M1), Desk D-648 point 2 M1 delivery watch, and I-8 outgoing engine stop.,
# ]
def main(
    argv: list[str] | None = None,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
) -> int:
    """Parse arguments, run the 6-step §10.2 handoff, and emit a concise or JSON receipt."""
    args = parser().parse_args(argv)
    try:
        receipt = execute_handoff(
            program=args.program,
            covers=args.covers,
            model=args.model,
            variant=args.variant,
            note_file=args.note_file,
            allow_gpt62=args.allow_gpt62,
            no_wait=args.no_wait,
            store=store,
            room=room,
            host=host,
            catalog=catalog,
            env=env,
        )
    except oc_backend.SeatError as err:
        if args.json:
            oc_receipt.emit_receipt(
                "unknown" if (err.lost or err.exit_code == oc_backend.EXIT_UNKNOWN) else "failed",
                error=oc_receipt.make_error(err),
                agent="conductor",
            )
        else:
            oc_backend.report(err, sys.stderr)
        return err.exit_code

    if args.json:
        print(json.dumps(receipt, ensure_ascii=False))
    else:
        print(
            f"HANDOFF · {receipt['program']} · -{int(receipt['seat_number']):03d} ({receipt['successor']}) "
            f"· M-{receipt['message_id']} ({receipt['m1_key']}) · {len(receipt['carries'])} carries"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
