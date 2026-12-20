#!/usr/bin/env python3
"""oc_launch.py — Destination 2 program birth, seeded launch, and --resume over locked Core I-1..I-16 & RB-3.

Three exact launch acts:
  1. Birth (default / --birth, requiring --full or --quick, --exclusions, --model, --variant):
     writes `programs.birth` + Conductor `sessions.seat(case 3, seat_number=1, first_input=M1)` in ONE
     `Store.write("state")` (or `("alloc", "state")` when a queue act is passed) transaction, then
     confirms M1 delivery via `oc_seat.await_first_input_delivery` (Desk D-648 point 2, zero timer/poll).
  2. Seeded launch (--seeded, requiring --full or --quick, --model, --variant):
     writes NO kind; admits ONLY when `Room.program(P)` exists (`lifecycle='open'`, `excluded_families`
     recorded) and `Room.program_kind(P)` equals the launch's `--quick`/`--full`, then seats via I-6 case 3
     and confirms M1 via `await_first_input_delivery`.
  3. Resume (--resume, requiring --model and --variant):
     reads `Room.program(P)` and `Room.program_kind(P)`, refusing `sealed`, null `lifecycle` (naming
     `oc.sh room reopen`), null `excluded_families`, and `no_program`/`not_recorded` kind (naming
     `oc.sh room program-meta set`), then seats via I-6 case 2 with `first_input=M1` and confirms M1
     via `await_first_input_delivery`.

Zero side channels, zero swallowed failures, zero timers or polls, and one `oc_backend.backend_for` call per start.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import gpt62_launch_guard  # noqa: E402
import oc_backend  # noqa: E402
import oc_client  # noqa: E402
import oc_receipt  # noqa: E402
import oc_seat  # noqa: E402
from conductor_fence import require_conductor_hold  # noqa: E402
from engine import identity  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, birth_write_modules, programs as state_programs, sessions as state_sessions  # noqa: E402
from engine.store import Store, StoreError  # noqa: E402

IGNITION_ROOT = "[ap:QE4RXD]"
QUICK_PAGE = "[ap:XUWU84]"
CONDUCTOR_AGENT = "conductor"
CONDUCTOR_CWD: Path = Path.home()
VARIANTS = oc_seat.VARIANTS


# ------------------------------------------------------------------------------------ argument & exclusions parsing


def canonical_program(handle: str) -> str:
    """Validate and canonicalize a bracketed `[ap:CORE]` program handle."""
    core = oc_backend.ap_core(handle)
    if not core:
        raise oc_backend.SeatError(
            f"❌ invalid_argument: program handle must carry an AP-ID like [ap:XXXXXX], got {handle!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    return f"[ap:{core.upper()}]"


def parse_exclusions(raw: str | Sequence[str] | None) -> list[str]:
    """Parse required `--exclusions none|<entry,...>|no-chinese`; `no-chinese` stores literal `rule:no_chinese`."""
    if raw is None:
        raise oc_backend.SeatError(
            "❌ exclusions_required: --exclusions none|<entry,...>|no-chinese is required at program birth",
            oc_backend.EXIT_ERROR,
            code="exclusions_required",
        )
    if isinstance(raw, (list, tuple)):
        tokens = [str(item).strip() for item in raw]
        if not tokens:
            return []
        if len(tokens) == 1 and tokens[0].lower() == "none":
            return []
        out: list[str] = []
        for token in tokens:
            if not token:
                raise oc_backend.SeatError(
                    "❌ invalid_argument: empty entry in --exclusions",
                    oc_backend.EXIT_ERROR,
                    code="invalid_argument",
                )
            if token.lower() == "none":
                raise oc_backend.SeatError(
                    "❌ invalid_argument: 'none' cannot be combined with other entries in --exclusions",
                    oc_backend.EXIT_ERROR,
                    code="invalid_argument",
                )
            out.append("rule:no_chinese" if token.lower() == "no-chinese" else token)
        return out
    text = str(raw).strip()
    if not text:
        raise oc_backend.SeatError(
            "❌ exclusions_required: --exclusions none|<entry,...>|no-chinese must be non-empty",
            oc_backend.EXIT_ERROR,
            code="exclusions_required",
        )
    if text.lower() == "none":
        return []
    if text.lower() == "no-chinese":
        return ["rule:no_chinese"]
    parts = [part.strip() for part in text.split(",")]
    if any(not p for p in parts):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: malformed --exclusions value {raw!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if any(p.lower() == "none" for p in parts):
        raise oc_backend.SeatError(
            "❌ invalid_argument: 'none' cannot be combined with other entries in --exclusions",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    return ["rule:no_chinese" if p.lower() == "no-chinese" else p for p in parts]


def _resolve_model_and_engine(
    model: str | None,
    variant: str | None,
    *,
    allow_gpt62: bool = False,
    engine: str | None = None,
) -> tuple[str, dict[str, Any], str, str]:
    """Validate --model and --variant with ONE `oc_backend.backend_for` call (or reuse caller's single answer)."""
    if not model or not str(model).strip():
        raise oc_backend.SeatError(
            "❌ model_required: --model provider/model is required",
            oc_backend.EXIT_ERROR,
            code="model_required",
        )
    if not variant or not str(variant).strip():
        raise oc_backend.SeatError(
            "❌ variant_required: --variant is required",
            oc_backend.EXIT_ERROR,
            code="variant_required",
        )
    model_str = str(model).strip()
    variant_str = str(variant).strip()
    resolved_engine = engine if engine is not None else oc_backend.backend_for(model_str)
    if resolved_engine == "claude":
        choice = oc_backend.claude_launch_choice(model=model_str, variant=variant_str)
        parts = {"provider": "anthropic", "model": choice["model"], "variant": choice["effort"]}
    elif resolved_engine == "antigravity":
        choice = oc_backend.agy_launch_choice(model_str, variant_str)
        parts = {"provider": "antigravity", "model": choice["model"], "variant": choice["effort"]}
    else:
        parts = oc_backend.model_parts(model_str)
        if parts.get("variant") and parts["variant"] != variant_str:
            raise oc_backend.SeatError(
                "❌ --model #thinking conflicts with --variant; choose one thinking level",
                oc_backend.EXIT_ERROR,
                code="variant_conflict",
            )
        choice = {
            "model": parts["model"],
            "effort": variant_str,
            "model_ref": f"{parts['provider']}/{parts['model']}#{variant_str}",
        }
    gpt62_launch_guard.check_launch(
        {"providerID": parts["provider"], "id": parts["model"], "variant": variant_str},
        allow_gpt62=allow_gpt62,
    )
    canonical_model = f"{parts['provider']}/{parts['model']}"
    return resolved_engine, choice, canonical_model, variant_str


# ------------------------------------------------------------------------------------ pure ignition composition


# @beacon[
#   id=oc-launch@compose_ignition,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compose the fixed INIT Conductor first-input message naming program, seat number, human_present, and optional briefs with zero side-channel model stamps or handoff-facts appendices.,
# ]
def compose_ignition(
    program: str,
    resume: bool,
    n: int,
    human_present: bool,
    briefs: Sequence[str] = (),
) -> str:
    """Compose the fixed full-program Conductor ignition text from explicit arguments only."""
    verb = "Resuming from" if resume else "Seeded program at"
    text = (
        f"You are the CONDUCTOR. Read {IGNITION_ROOT} and follow it. "
        f"{verb} {program}. Registry session number {int(n):03d}. "
        f"human_present: {'true' if human_present else 'false'}."
    )
    cleaned = [b for b in briefs if b]
    if len(cleaned) == 1:
        text += f" Brief: {cleaned[0]}."
    elif cleaned:
        text += " Briefs: " + ", ".join(cleaned) + "."
    return text


# @beacon[
#   id=oc-launch@compose_quick_ignition,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compose the fixed QUICK PROGRAM Conductor first-input message from explicit program, job argument, seat number, and human_present without reading Room.policy or Workflowy pages.,
# ]
def compose_quick_ignition(
    program: str,
    job: str | None,
    resume: bool,
    n: int,
    human_present: bool,
) -> str:
    """Compose the fixed quick-program Conductor ignition; `job` comes strictly from the caller's argument."""
    verb = "Resuming quick program at" if resume else "Quick program at"
    job_part = f"; its job is {job}. Read all three in full, in one parallel batch" if job else ""
    return (
        f"You are the CONDUCTOR. Read {QUICK_PAGE} and follow it. {verb} {program}{job_part}. "
        f"Registry session number {int(n):03d}. human_present: {'true' if human_present else 'false'}."
    )


# ------------------------------------------------------------------------------------ core store helpers


def _attest_caller_id(env: Mapping[str, Any] | None) -> str:
    try:
        return identity.session_identity(env)
    except IdentityRefused as err:
        raise oc_backend.SeatError(f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code) from None


def _open_store_and_room(store: Store | None = None, room: Room | None = None) -> tuple[Store, Room, bool]:
    if room is not None:
        return room.store, room, False
    if store is not None:
        return store, Room.over(store), False
    opened = Store.open()
    return opened, Room.over(opened), True


def _close_if_owned(store: Store, owned: bool) -> None:
    if owned:
        store.close()


# @beacon[
#   id=oc-launch@_close_unseated_session,
#   slice_labels=opc-seat-lifecycle,opc-claude-seats,
#   kind=ast,
#   comment=Close a refused Conductor through the composed X6 transaction when its sessions row committed (row_committed=True: always on Claude and Neon, whose host commits the row at the native start), read its generation, wait for passing messages, and delegate engine stop to oc_seat; skips DB close only when an uncommitted OpenCode birth/seeded/resume tx rolled back (row_committed=False) while still stopping the live engine and surfacing any close or stop failure.,
# ]
def _close_unseated_session(
    store: Store,
    *,
    session_id: str,
    engine: str,
    caller_id: str,
    env: Mapping[str, Any] | None,
    host: Any = None,
    row_committed: bool = True,
) -> None:
    """Complete composed I-8 cleanup after refused seating, surfacing close or engine-stop errors.

    When ``row_committed=False`` (an OpenCode session whose single birth/seeded/resume transaction rolled
    back before committing any ``sessions`` row), skip DB close and still stop the live external engine.
    """
    from engine.state import close_write_modules

    generation: int | None = None
    if row_committed:
        try:
            room = Room.over(store)
            with store.write(close_write_modules()) as tx:
                state_sessions.request_close(tx, session=session_id, by=caller_id, env=env)
                closed_ans = room.session(session_id, tx=tx, live=False)
                if not closed_ans["ok"]:
                    raise StateRefused(closed_ans["code"], closed_ans["message"])
                generation = closed_ans["data"]["generation"]
            state_sessions.wait_for_no_passing(store, session=session_id)
        except (StateRefused, StoreError) as exc:
            code = getattr(exc, "code", "close_failed")
            raise oc_backend.SeatError(
                f"❌ {code}: close of unseated session {session_id} failed: {exc}",
                oc_backend.EXIT_ERROR, code=code,
            ) from exc
    try:
        oc_seat._stop_session_engine(engine, session_id, generation, host=host)
    except Exception as exc:  # noqa: BLE001 — the durable close does not imply the engine stopped
        raise oc_backend.SeatError(
            f"❌ engine_stop_failed: stop of unseated session {session_id} failed: {exc}",
            oc_backend.EXIT_ERROR, code="engine_stop_failed",
        ) from exc


# @beacon[
#   id=oc-launch@_start_conductor_no_input,
#   slice_labels=opc-seat-lifecycle,opc-opencode-sessions,
#   kind=ast,
#   comment=Create the native Conductor without input and return (session id, host reply or None). OpenCode: oc_create_session in the Conductor-owned CONDUCTOR_CWD (also supplied to quick-program preflight) with no native parentID, writing no managed row; the caller's transaction starts and seats it. Claude and Neon: the host launch or antigravity launch call, whose host commits sessions.start in its own transaction, and that start reads the program row (lifecycle, excluded_families), so the row must already exist.,
# ]
def _start_conductor_no_input(
    *,
    engine: str,
    choice: Mapping[str, Any],
    canonical_model: str,
    variant: str,
    program: str,
    title: str,
    parent: str,
    target: float | None,
    excluded_families: list[str],
    host: Any = None,
) -> tuple[str, dict[str, Any] | None]:
    """Create without input at the owned destination; return `(session_id, host_reply_or_none)`."""
    if engine == "opencode":
        parts = oc_backend.model_parts(canonical_model)
        model_ref = {"providerID": parts["provider"], "id": parts["model"], "variant": variant}
        try:
            created = oc_client.oc_create_session(
                title=title,
                agent=CONDUCTOR_AGENT,
                model=model_ref,
                directory=str(CONDUCTOR_CWD),
            )
        except Exception as exc:  # noqa: BLE001
            raise oc_backend.SeatError(
                f"❌ OpenCode create_session failed: {exc}",
                oc_backend.EXIT_ERROR,
                code="opencode_create_failed",
            ) from None
        # The one reader of oc_create_session's (status, body) answer: a non-2xx refuses by name.
        return oc_seat._extract_opencode_session_id(created, op="create"), None

    conn = host if host is not None else oc_backend.connect(require_seats=(engine == "claude"), wait=True)
    from claude_headless import seat_prompt

    canonical = oc_backend.canonical_model_id(engine, canonical_model)
    wire_start_args = {
        "role": CONDUCTOR_AGENT,
        "row": "CONDUCTOR",
        "title": title,
        "follow_up": False,
        "auto_resume_on_mail": oc_seat.auto_resume_default(CONDUCTOR_AGENT, engine=engine),
        "context_target": target,
    }
    import published_source

    _ident = published_source.identity_from_file(__file__)
    _raw_ps = _ident.get("commit") if isinstance(_ident, dict) else None
    prompt_source = _raw_ps if isinstance(_raw_ps, str) and _raw_ps.strip() else None
    ps_kwargs = {"prompt_source": prompt_source} if prompt_source is not None else {}

    if engine == "claude":
        system_prompt = seat_prompt.compose_conductor_prompt()["text"]
        reply = conn.call(
            "launch",
            role=CONDUCTOR_AGENT,
            parent=parent,
            program=program,
            program_kind="program",
            seat=f"program:{program}",
            model=canonical,
            effort=variant,
            cwd=str(Path.home()),
            system_prompt=system_prompt,
            close_on_done=0,
            await_confirmation=bool(excluded_families),
            start_args=wire_start_args,
            **ps_kwargs,
        )
        verb_name = "launch"
    elif engine == "antigravity":
        system_prompt = seat_prompt.compose_agy_conductor_prompt()["text"]
        reply = conn.call(
            "antigravity",
            operation="launch",
            role=CONDUCTOR_AGENT,
            parent=parent,
            program=program,
            program_kind="program",
            seat=f"program:{program}",
            model=canonical,
            effort=variant,
            system_prompt=system_prompt,
            close_on_done=0,
            start_args=wire_start_args,
            **ps_kwargs,
        )
        verb_name = "antigravity(launch)"
    else:
        raise oc_backend.SeatError(
            f"❌ invalid_engine: unsupported Conductor engine {engine!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_engine",
        )
    sid = str((reply or {}).get("session") or (reply or {}).get("execution_id") or (reply or {}).get("id") or "")
    if not sid:
        raise oc_backend.SeatError(
            f"❌ host {verb_name} returned no session id",
            oc_backend.EXIT_ERROR,
            code="host_missing_id",
        )
    return sid, dict(reply) if isinstance(reply, Mapping) else {}


def _build_protected_proof(
    *,
    engine: str,
    session_id: str,
    canonical_model: str,
    excluded_families: list[str],
    host_reply: Mapping[str, Any] | None,
    room: Room,
    catalog: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Build Core X11 `protected_proof` when `excluded_families` is non-empty; return None when empty."""
    if not excluded_families:
        return None
    if engine == "opencode":
        return {"requested_model": canonical_model}
    reply = host_reply or {}
    gen = reply.get("generation")
    if gen is None or isinstance(gen, bool) or not isinstance(gen, int):
        raise oc_backend.SeatError(
            "❌ not_proved: host start confirmation omitted generation",
            oc_backend.EXIT_ERROR,
            code="not_proved",
        )
    if engine == "claude" and reply.get("route_supported") is not True:
        raise oc_backend.SeatError(
            "❌ not_proved: Claude host confirmation did not report a supported route",
            oc_backend.EXIT_ERROR,
            code="not_proved",
        )
    sess_ans = room.session(session_id, live=True)
    if not isinstance(sess_ans, dict) or sess_ans.get("ok") is not True:
        raise oc_backend.SeatError(
            f"❌ not_proved: could not read started session {session_id}",
            oc_backend.EXIT_ERROR,
            code="not_proved",
        )
    row = sess_ans["data"]
    if row.get("close_requested_at") is not None:
        raise oc_backend.SeatError(
            f"❌ close_requested: started session {session_id} has close requested",
            oc_backend.EXIT_ERROR,
            code="close_requested",
        )
    if row.get("generation") != gen:
        raise oc_backend.SeatError(
            f"❌ not_proved: session {session_id} generation moved from {gen} to {row.get('generation')}",
            oc_backend.EXIT_ERROR,
            code="not_proved",
        )
    if row.get("process") != "alive":
        raise oc_backend.SeatError(
            f"❌ not_proved: session {session_id} process is {row.get('process')!r}, not 'alive'",
            oc_backend.EXIT_ERROR,
            code="not_proved",
        )
    confirmed_model = row.get("model")
    if not isinstance(confirmed_model, str) or not confirmed_model.strip():
        raise oc_backend.SeatError(
            f"❌ not_proved: session {session_id} has no confirmed model",
            oc_backend.EXIT_ERROR,
            code="not_proved",
        )
    admit = state_sessions.x11_admit_request(
        excluded_families,
        requested_model=confirmed_model,
        catalog=catalog,
    )
    if not admit["proved"]:
        raise oc_backend.SeatError(
            f"❌ {admit['code']}: {admit['reason']}",
            oc_backend.EXIT_ERROR,
            code=admit["code"],
        )
    if engine == "claude":
        return {"generation": gen, "model": confirmed_model, "route_supported": True}
    if confirmed_model != row.get("requested_model"):
        raise oc_backend.SeatError(
            f"❌ not_proved: Neon setup receipt {confirmed_model!r} does not match requested {row.get('requested_model')!r}",
            oc_backend.EXIT_ERROR,
            code="not_proved",
        )
    return {"generation": gen, "model": confirmed_model}


# ------------------------------------------------------------------------------------ public core birth / seeded / resume acts


# @beacon[
#   id=oc-launch@seed_program_birth,
#   slice_labels=opc-program-core,opc-room-api,
#   kind=ast,
#   comment=Write a new open programs row via Core programs.birth (I-11) with caller attestation and unexpanded excluded_families inside the caller's transaction or one Store.write('state') transaction; any failure raises loudly with zero swallow.,
# ]
def seed_program_birth(
    program: str,
    *,
    kind: str,
    excluded_families: str | Sequence[str],
    title: str | None = None,
    started_by: str | None = None,
    notes_ap: str | None = None,
    skyview: str | None = None,
    brief: str | None = None,
    project_map: str | None = None,
    tx: Any = None,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Write `programs.birth` directly inside `tx` or one `Store.write('state')` transaction; zero swallow."""
    prog_id = canonical_program(program)
    parsed_exclusions = parse_exclusions(excluded_families)

    def _do(active_tx: Any) -> dict[str, Any]:
        return state_programs.birth(
            active_tx,
            id=prog_id,
            kind=kind,
            title=title,
            started_by=started_by,
            excluded_families=parsed_exclusions,
            notes_ap=notes_ap,
            skyview=skyview,
            brief=brief,
            project_map=project_map,
            env=env,
            now=now,
        )

    try:
        if tx is not None:
            return _do(tx)
        owned = store is None
        target_store = Store.open() if owned else store
        try:
            with target_store.write("state") as active_tx:
                return _do(active_tx)
        finally:
            if owned:
                target_store.close()
    except StateRefused as exc:
        raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None


# @beacon[
#   id=oc-launch@birth_program,
#   slice_labels=opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Program birth for oc.sh quick and oc.sh launch --birth: X11 pre-admission and a Room duplicate pre-read, then the native Conductor start (_start_conductor_no_input), then one transaction of programs.birth, the OpenCode-only sessions.start and sessions.seat case 3 with M1 birth:P:S, then the M1 delivery watch. Claude and Neon hosts commit sessions.start in their own transaction during the native start and it reads the program row this transaction writes later, so a Claude or Neon Conductor birth refuses no_program before any row is born; OpenCode births complete.,
# ]
def birth_program(
    *,
    program: str,
    kind: str,
    exclusions: str | Sequence[str] | None,
    model: str,
    variant: str,
    title: str | None = None,
    briefs: Sequence[str] = (),
    job: str | None = None,
    notes_ap: str | None = None,
    skyview: str | None = None,
    brief_ap: str | None = None,
    project_map: str | None = None,
    human_present: bool = False,
    target: float | None = None,
    allow_gpt62: bool = False,
    no_wait: bool = False,
    engine: str | None = None,
    queue_act: Callable[[Any], Any] | None = None,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Start the first Conductor natively, then birth `programs` + seat it (I-6 case 3, seat_number=1, first_input=M1) in one transaction.

    The native start comes first: a Claude or Neon host commits `sessions.start` there, which reads the program
    row this function writes only later, so those engines refuse `no_program`; OpenCode writes no row until the
    transaction below.
    """
    prog_id = canonical_program(program)
    if kind not in ("quick", "full"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: birth requires --quick or --full, got {kind!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if target is not None and not 0 < target <= 1:
        raise oc_backend.SeatError(
            f"❌ invalid_argument: --target must be in (0, 1], got {target!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    excluded_families = parse_exclusions(exclusions)
    caller_id = _attest_caller_id(env)
    engine, choice, canonical_model, variant_str = _resolve_model_and_engine(
        model, variant, allow_gpt62=allow_gpt62, engine=engine
    )
    eff_catalog = oc_seat.load_provider_catalog() if catalog is None else catalog

    # Pre-effect Core X11 admission across all three engines before starting any session.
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

    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        # Refuse duplicate program before any native side effect.
        existing_prog = target_room.program(prog_id, live=False)
        if isinstance(existing_prog, dict) and existing_prog.get("ok") is True:
            raise oc_backend.SeatError(
                f"❌ already_exists: program {prog_id} already exists",
                oc_backend.EXIT_ERROR,
                code="already_exists",
            )

        short = title or prog_id
        session_title = f"{prog_id}-001 · {short}"
        if kind == "quick":
            ignition = compose_quick_ignition(prog_id, job, False, 1, human_present)
        else:
            ignition = compose_ignition(prog_id, False, 1, human_present, briefs)

        sid, host_reply = _start_conductor_no_input(
            engine=engine,
            choice=choice,
            canonical_model=canonical_model,
            variant=variant_str,
            program=prog_id,
            title=session_title,
            parent=caller_id,
            target=target,
            excluded_families=excluded_families,
            host=host,
        )

        try:
            protected_proof = (
                _build_protected_proof(
                    engine=engine,
                    session_id=sid,
                    canonical_model=canonical_model,
                    excluded_families=excluded_families,
                    host_reply=host_reply,
                    room=target_room,
                    catalog=eff_catalog,
                )
                if engine != "opencode"
                else ({"requested_model": canonical_model} if excluded_families else None)
            )
            write_scope = birth_write_modules(queue=queue_act is not None)
            with target_store.write(write_scope) as tx:
                prog_row = seed_program_birth(
                    prog_id,
                    kind=kind,
                    excluded_families=excluded_families,
                    title=title,
                    started_by=caller_id,
                    notes_ap=notes_ap,
                    skyview=skyview,
                    brief=brief_ap or (briefs[0] if briefs else None),
                    project_map=project_map,
                    tx=tx,
                    env=env,
                    now=now,
                )
                if engine == "opencode":
                    core_row: dict[str, Any] = {
                        "id": sid,
                        "engine": "opencode",
                        "program": prog_id,
                        "program_kind": "program",
                        "parent": caller_id,
                        "role": CONDUCTOR_AGENT,
                        "requested_model": canonical_model,
                        "effort": variant_str,
                        "seat": f"program:{prog_id}",
                        "close_on_done": 0,
                    }
                    start_res = state_sessions.start(
                        tx,
                        core_row=core_row,
                        caller_check={"caller": caller_id, "env": env},
                        start_args={
                            "role": CONDUCTOR_AGENT,
                            "row": "CONDUCTOR",
                            "program": prog_id,
                            "seat": f"program:{prog_id}",
                            "parent": caller_id,
                            "requested_model": canonical_model,
                            "variant": variant_str,
                            "auto_resume_on_mail": 0,
                            "context_target": target,
                        },
                        catalog=eff_catalog,
                        env=env,
                        now=now,
                    )
                    if start_res.get("refused"):
                        raise StateRefused(start_res["code"], start_res["message"])
                seat_res = state_sessions.seat(
                    tx,
                    seat=f"program:{prog_id}",
                    session=sid,
                    expect_holder=None,
                    first_input={
                        "key": f"birth:{prog_id}:{sid}",
                        "kind": "steer",
                        "sender": caller_id,
                        "body": ignition,
                        "delivery": "steer",
                    },
                    caller=caller_id,
                    env=env,
                    birth_program=prog_id,
                    protected_proof=protected_proof,
                    catalog=eff_catalog,
                    now=now,
                )
                if queue_act is not None:
                    queue_act(tx)
        except StateRefused as exc:
            _close_unseated_session(
                target_store,
                session_id=sid,
                engine=engine,
                caller_id=caller_id,
                env=env,
                host=host,
                row_committed=(engine != "opencode"),
            )
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
        except Exception:
            _close_unseated_session(
                target_store,
                session_id=sid,
                engine=engine,
                caller_id=caller_id,
                env=env,
                host=host,
                row_committed=(engine != "opencode"),
            )
            raise

        delivery_res = (
            None
            if no_wait
            else oc_seat.await_first_input_delivery(target_room, seat_res["seat_input"], sid)
        )
        return {
            "ok": True,
            "program": prog_id,
            "kind": prog_row["kind"],
            "engine": engine,
            "model": canonical_model,
            "variant": variant_str,
            "session": sid,
            "seat": f"program:{prog_id}",
            "seat_number": seat_res["seat_number"],
            "message_id": seat_res["seat_input"],
            "m1_key": f"birth:{prog_id}:{sid}",
            "delivery": delivery_res,
        }
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-launch@launch_seeded,
#   slice_labels=opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Seat the first Conductor of a program whose row already exists (oc.sh launch --seeded): admits only when Room.program_kind equals the requested kind, the lifecycle is open and exclusions are recorded (X11 checked), then the native Conductor start, then one transaction of the OpenCode-only sessions.start and sessions.seat case 3 with M1 seeded:P:S, then the M1 delivery watch. Writes no programs row; Claude and Neon starts succeed here because the row is present.,
# ]
def launch_seeded(
    *,
    program: str,
    kind: str,
    model: str,
    variant: str,
    title: str | None = None,
    briefs: Sequence[str] = (),
    job: str | None = None,
    human_present: bool = False,
    target: float | None = None,
    allow_gpt62: bool = False,
    no_wait: bool = False,
    queue_act: Callable[[Any], Any] | None = None,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Seat a pre-born program (`--seeded`): writes NO kind; admits ONLY when Room.program_kind equals `kind`."""
    prog_id = canonical_program(program)
    if kind not in ("quick", "full"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: --seeded requires explicit --quick or --full, got {kind!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if target is not None and not 0 < target <= 1:
        raise oc_backend.SeatError(
            f"❌ invalid_argument: --target must be in (0, 1], got {target!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    caller_id = _attest_caller_id(env)
    engine, choice, canonical_model, variant_str = _resolve_model_and_engine(
        model, variant, allow_gpt62=allow_gpt62
    )
    eff_catalog = oc_seat.load_provider_catalog() if catalog is None else catalog

    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        kind_ans = target_room.program_kind(prog_id)
        if not isinstance(kind_ans, dict) or kind_ans.get("ok") is not True:
            err = (kind_ans or {}).get("error") if isinstance(kind_ans, dict) else {}
            code = (err or {}).get("code") or "no_program"
            msg = (err or {}).get("message") or f"{prog_id} has no recorded kind"
            raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
        recorded_kind = kind_ans["data"]["kind"]
        if recorded_kind != kind:
            raise oc_backend.SeatError(
                f"❌ kind_mismatch: {prog_id} is recorded as {recorded_kind!r}, but --seeded asked for {kind!r}",
                oc_backend.EXIT_ERROR,
                code="kind_mismatch",
            )

        prog_ans = target_room.program(prog_id, live=False)
        if not isinstance(prog_ans, dict) or prog_ans.get("ok") is not True:
            err = (prog_ans or {}).get("error") if isinstance(prog_ans, dict) else {}
            code = (err or {}).get("code") or "no_program"
            msg = (err or {}).get("message") or f"program {prog_id} has no row"
            raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
        prog_row = prog_ans["data"]
        lifecycle = prog_row.get("lifecycle")
        if lifecycle == "sealed":
            raise oc_backend.SeatError(
                f"❌ sealed: program {prog_id} is sealed",
                oc_backend.EXIT_ERROR,
                code="sealed",
            )
        if lifecycle != "open":
            raise oc_backend.SeatError(
                f"❌ lifecycle_not_recorded: program {prog_id} lifecycle is {lifecycle!r}; run oc.sh room reopen {prog_id}",
                oc_backend.EXIT_ERROR,
                code="lifecycle_not_recorded",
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

        short = title or prog_row.get("title") or prog_id
        session_title = f"{prog_id}-001 · {short}"
        if kind == "quick":
            ignition = compose_quick_ignition(prog_id, job, False, 1, human_present)
        else:
            ignition = compose_ignition(prog_id, False, 1, human_present, briefs)

        sid, host_reply = _start_conductor_no_input(
            engine=engine,
            choice=choice,
            canonical_model=canonical_model,
            variant=variant_str,
            program=prog_id,
            title=session_title,
            parent=caller_id,
            target=target,
            excluded_families=excluded_families,
            host=host,
        )

        try:
            protected_proof = (
                _build_protected_proof(
                    engine=engine,
                    session_id=sid,
                    canonical_model=canonical_model,
                    excluded_families=excluded_families,
                    host_reply=host_reply,
                    room=target_room,
                    catalog=eff_catalog,
                )
                if engine != "opencode"
                else ({"requested_model": canonical_model} if excluded_families else None)
            )
            write_scope = birth_write_modules(queue=queue_act is not None)
            with target_store.write(write_scope) as tx:
                if engine == "opencode":
                    core_row: dict[str, Any] = {
                        "id": sid,
                        "engine": "opencode",
                        "program": prog_id,
                        "program_kind": "program",
                        "parent": caller_id,
                        "role": CONDUCTOR_AGENT,
                        "requested_model": canonical_model,
                        "effort": variant_str,
                        "seat": f"program:{prog_id}",
                        "close_on_done": 0,
                    }
                    start_res = state_sessions.start(
                        tx,
                        core_row=core_row,
                        caller_check={"caller": caller_id, "env": env},
                        start_args={
                            "role": CONDUCTOR_AGENT,
                            "row": "CONDUCTOR",
                            "program": prog_id,
                            "seat": f"program:{prog_id}",
                            "parent": caller_id,
                            "requested_model": canonical_model,
                            "variant": variant_str,
                            "auto_resume_on_mail": 0,
                            "context_target": target,
                        },
                        catalog=eff_catalog,
                        env=env,
                        now=now,
                    )
                    if start_res.get("refused"):
                        raise StateRefused(start_res["code"], start_res["message"])
                seat_res = state_sessions.seat(
                    tx,
                    seat=f"program:{prog_id}",
                    session=sid,
                    expect_holder=None,
                    first_input={
                        "key": f"seeded:{prog_id}:{sid}",
                        "kind": "steer",
                        "sender": caller_id,
                        "body": ignition,
                        "delivery": "steer",
                    },
                    caller=caller_id,
                    env=env,
                    birth_program=prog_id,
                    protected_proof=protected_proof,
                    catalog=eff_catalog,
                    now=now,
                )
                if queue_act is not None:
                    queue_act(tx)
        except StateRefused as exc:
            _close_unseated_session(
                target_store,
                session_id=sid,
                engine=engine,
                caller_id=caller_id,
                env=env,
                host=host,
                row_committed=(engine != "opencode"),
            )
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
        except Exception:
            _close_unseated_session(
                target_store,
                session_id=sid,
                engine=engine,
                caller_id=caller_id,
                env=env,
                host=host,
                row_committed=(engine != "opencode"),
            )
            raise

        delivery_res = (
            None
            if no_wait
            else oc_seat.await_first_input_delivery(target_room, seat_res["seat_input"], sid)
        )
        return {
            "ok": True,
            "program": prog_id,
            "kind": recorded_kind,
            "engine": engine,
            "model": canonical_model,
            "variant": variant_str,
            "session": sid,
            "seat": f"program:{prog_id}",
            "seat_number": seat_res["seat_number"],
            "message_id": seat_res["seat_input"],
            "m1_key": f"seeded:{prog_id}:{sid}",
            "delivery": delivery_res,
        }
    finally:
        _close_if_owned(target_store, owned)


def resume_program(
    *,
    program: str,
    model: str,
    variant: str,
    title: str | None = None,
    briefs: Sequence[str] = (),
    job: str | None = None,
    human_present: bool = False,
    target: float | None = None,
    seat_number: int | None = None,
    allow_gpt62: bool = False,
    no_wait: bool = False,
    queue_act: Callable[[Any], Any] | None = None,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Resume an open program (`--resume`): requires --model and --variant; seats via I-6 case 2 with M1."""
    prog_id = canonical_program(program)
    if target is not None and not 0 < target <= 1:
        raise oc_backend.SeatError(
            f"❌ invalid_argument: --target must be in (0, 1], got {target!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    caller_id = _attest_caller_id(env)
    engine, choice, canonical_model, variant_str = _resolve_model_and_engine(
        model, variant, allow_gpt62=allow_gpt62
    )
    eff_catalog = oc_seat.load_provider_catalog() if catalog is None else catalog

    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        prog_ans = target_room.program(prog_id, live=False)
        if not isinstance(prog_ans, dict) or prog_ans.get("ok") is not True:
            err = (prog_ans or {}).get("error") if isinstance(prog_ans, dict) else {}
            code = (err or {}).get("code") or "no_program"
            if code == "not_found":
                code = "no_program"
            msg = (err or {}).get("message") or f"{prog_id} has no program row"
            raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
        prog_row = prog_ans["data"]

        lifecycle = prog_row.get("lifecycle")
        if lifecycle == "sealed":
            raise oc_backend.SeatError(
                f"❌ sealed: program {prog_id} is sealed; reopen it first with oc.sh room reopen {prog_id}",
                oc_backend.EXIT_ERROR,
                code="sealed",
            )
        if lifecycle is None:
            raise oc_backend.SeatError(
                f"❌ lifecycle_not_recorded: lifecycle of {prog_id} is not recorded; run oc.sh room reopen {prog_id}",
                oc_backend.EXIT_ERROR,
                code="lifecycle_not_recorded",
            )

        kind_ans = target_room.program_kind(prog_id)
        if not isinstance(kind_ans, dict) or kind_ans.get("ok") is not True:
            err = (kind_ans or {}).get("error") if isinstance(kind_ans, dict) else {}
            code = (err or {}).get("code") or "not_recorded"
            msg = (err or {}).get("message") or (
                f"the kind of {prog_id} is not recorded; declare it with oc.sh room program-meta set {prog_id} --kind quick|full"
            )
            raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
        recorded_kind = kind_ans["data"]["kind"]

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

        seat_ans = target_room.seat(f"program:{prog_id}")
        if not isinstance(seat_ans, dict) or seat_ans.get("ok") is not True:
            err = (seat_ans or {}).get("error") if isinstance(seat_ans, dict) else {}
            raise oc_backend.SeatError(
                f"❌ {(err or {}).get('code') or 'room_error'}: {(err or {}).get('message') or 'could not read seat'}",
                oc_backend.EXIT_ERROR,
                code=(err or {}).get("code") or "room_error",
            )
        seat_data = seat_ans["data"]
        expect_holder = seat_data.get("holder") if seat_data.get("status") == "held" else None
        prior_num = int(seat_data.get("seat_number") or 0)
        preview_n = seat_number if seat_number is not None else (prior_num + 1 if prior_num else 1)

        # Pre-effect authority check via core caller_can_seat_program_case2 BEFORE native spawn.
        try:
            with target_store.read_snapshot() as snap:
                snap_tx = state_sessions._SnapshotTx(snap)
                caller_row = state_sessions.check_caller(snap_tx, caller_id, env)
                cur_holder_row = snap_tx.execute(
                    "SELECT * FROM sessions WHERE seat = ? AND holds_seat = 1",
                    (f"program:{prog_id}",),
                ).fetchone()
                if not state_sessions.caller_can_seat_program_case2(
                    snap_tx,
                    caller_row,
                    prog_id,
                    current_holder=cur_holder_row,
                ):
                    cur_holder_id = cur_holder_row["id"] if cur_holder_row is not None else None
                    raise StateRefused(
                        "no_authority",
                        f"caller is not authorized to seat 'program:{prog_id}' (current holder: {cur_holder_id!r})",
                    )
        except StateRefused as exc:
            raise oc_backend.SeatError(
                f"❌ {exc.code}: {exc.message}",
                oc_backend.EXIT_ERROR,
                code=exc.code,
            ) from None

        short = title or prog_row.get("title") or prog_id
        session_title = f"{prog_id}-{preview_n:03d} · {short}"
        sid, host_reply = _start_conductor_no_input(
            engine=engine,
            choice=choice,
            canonical_model=canonical_model,
            variant=variant_str,
            program=prog_id,
            title=session_title,
            parent=caller_id,
            target=target,
            excluded_families=excluded_families,
            host=host,
        )

        try:
            protected_proof = (
                _build_protected_proof(
                    engine=engine,
                    session_id=sid,
                    canonical_model=canonical_model,
                    excluded_families=excluded_families,
                    host_reply=host_reply,
                    room=target_room,
                    catalog=eff_catalog,
                )
                if engine != "opencode"
                else ({"requested_model": canonical_model} if excluded_families else None)
            )
            write_scope = birth_write_modules(queue=queue_act is not None)
            with target_store.write(write_scope) as tx:
                if engine == "opencode":
                    core_row: dict[str, Any] = {
                        "id": sid,
                        "engine": "opencode",
                        "program": prog_id,
                        "program_kind": "program",
                        "parent": caller_id,
                        "role": CONDUCTOR_AGENT,
                        "requested_model": canonical_model,
                        "effort": variant_str,
                        "seat": f"program:{prog_id}",
                        "close_on_done": 0,
                    }
                    start_res = state_sessions.start(
                        tx,
                        core_row=core_row,
                        caller_check={"caller": caller_id, "env": env},
                        start_args={
                            "role": CONDUCTOR_AGENT,
                            "row": "CONDUCTOR",
                            "program": prog_id,
                            "seat": f"program:{prog_id}",
                            "parent": caller_id,
                            "requested_model": canonical_model,
                            "variant": variant_str,
                            "auto_resume_on_mail": 0,
                            "context_target": target,
                        },
                        catalog=eff_catalog,
                        env=env,
                        now=now,
                    )
                    if start_res.get("refused"):
                        raise StateRefused(start_res["code"], start_res["message"])

                prior_row = tx.execute(
                    "SELECT seat_number FROM sessions WHERE seat = ? AND seat IS NOT NULL ORDER BY seat_number DESC LIMIT 1",
                    (f"program:{prog_id}",),
                ).fetchone()
                prior_max = prior_row["seat_number"] if prior_row is not None else None
                explicit_number = seat_number
                if prior_max is None:
                    actual_n = explicit_number if explicit_number is not None else 1
                    explicit_number = actual_n
                else:
                    actual_n = int(prior_max) + 1
                    explicit_number = None if seat_number is None else seat_number

                if recorded_kind == "quick":
                    ignition = compose_quick_ignition(prog_id, job, True, actual_n, human_present)
                else:
                    ignition = compose_ignition(prog_id, True, actual_n, human_present, briefs)

                seat_res = state_sessions.seat(
                    tx,
                    seat=f"program:{prog_id}",
                    session=sid,
                    expect_holder=expect_holder,
                    first_input={
                        "key": f"resume:{prog_id}:{sid}",
                        "kind": "steer",
                        "sender": caller_id,
                        "body": ignition,
                        "delivery": "steer",
                    },
                    caller=caller_id,
                    env=env,
                    number=explicit_number,
                    protected_proof=protected_proof,
                    catalog=eff_catalog,
                    now=now,
                )
                if queue_act is not None:
                    queue_act(tx)
        except StateRefused as exc:
            _close_unseated_session(
                target_store,
                session_id=sid,
                engine=engine,
                caller_id=caller_id,
                env=env,
                host=host,
                row_committed=(engine != "opencode"),
            )
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
        except Exception:
            _close_unseated_session(
                target_store,
                session_id=sid,
                engine=engine,
                caller_id=caller_id,
                env=env,
                host=host,
                row_committed=(engine != "opencode"),
            )
            raise

        delivery_res = (
            None
            if no_wait
            else oc_seat.await_first_input_delivery(target_room, seat_res["seat_input"], sid)
        )
        return {
            "ok": True,
            "program": prog_id,
            "kind": recorded_kind,
            "engine": engine,
            "model": canonical_model,
            "variant": variant_str,
            "session": sid,
            "seat": f"program:{prog_id}",
            "seat_number": seat_res["seat_number"],
            "previous": seat_res["previous"],
            "carries": seat_res["carries"],
            "message_id": seat_res["seat_input"],
            "m1_key": f"resume:{prog_id}:{sid}",
            "delivery": delivery_res,
        }
    finally:
        _close_if_owned(target_store, owned)


# ------------------------------------------------------------------------------------ CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="oc.sh launch",
        description="Birth a program, seat a seeded program (--seeded), or resume an open program (--resume).",
    )
    ap.add_argument("program", help="program root handle, e.g. [ap:Y3DWY2]")
    mode = ap.add_mutually_exclusive_group(required=False)
    mode.add_argument("--birth", action="store_true", help="write programs.birth + seat first Conductor in one tx")
    mode.add_argument("--seeded", action="store_true", help="seat a pre-born program (writes no kind; requires matching --quick or --full)")
    mode.add_argument("--resume", action="store_true", help="resume an open program via I-6 case 2")

    kind_group = ap.add_mutually_exclusive_group(required=False)
    kind_group.add_argument("--quick", action="store_true", help="program kind is quick")
    kind_group.add_argument("--full", action="store_true", help="program kind is full")

    ap.add_argument("--exclusions", help="REQUIRED on birth: none|<entry,...>|no-chinese (stores literal rule:no_chinese)")
    ap.add_argument("--model", required=True, help="REQUIRED provider/model")
    ap.add_argument("--variant", required=True, choices=VARIANTS, help="REQUIRED thinking level")
    ap.add_argument("--brief", action="append", default=[], help="brief AP the Conductor reads at start (repeatable)")
    ap.add_argument("--job", help="quick program job AP passed explicitly as own argument")
    ap.add_argument("--notes-ap", help="optional notes AP pointer stored at birth")
    ap.add_argument("--skyview", help="optional SkyView AP pointer stored at birth")
    ap.add_argument("--project-map", help="optional Project Map AP pointer stored at birth")
    ap.add_argument("--target", type=float, help="optional context target fraction in (0, 1]")
    ap.add_argument("--number", type=int, help="explicit first seat number on first --resume bind after cutover")
    ap.add_argument("--human-present", action="store_true", help="record human_present: true in first input")
    oc_seat.prose_flag(ap, "--name", help="short program title")
    ap.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    ap.add_argument("--no-wait", action="store_true", help="skip awaiting M1 delivery confirmation")
    ap.add_argument("--dry-run", action="store_true", help="validate inputs and print plan without writes")
    ap.add_argument("--json", action="store_true", help="emit JSON output")
    return ap


# @beacon[
#   id=oc-launch@main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=CLI entry point for Destination 2 program birth (birth_program: native Conductor start, then programs.birth + sessions.seat case 3 in one transaction; a Claude or Neon Conductor birth refuses no_program at the host start), --seeded launch (strict Room.program_kind equality, writes no kind), and --resume (required --model and --variant, I-6 case 2 seating, Desk D-648 point 2 M1 delivery watch); every Conductor birth records row='CONDUCTOR' and OpenCode canonical effort=variant with zero legacy handover or swallowed failures.,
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
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        prog_id = canonical_program(args.program)
        if not args.dry_run:
            require_conductor_hold(environ=env, room=room)
        if args.dry_run:
            engine, _choice, canonical_model, variant_str = _resolve_model_and_engine(
                args.model, args.variant, allow_gpt62=args.allow_gpt62
            )
            mode_name = "resume" if args.resume else ("seeded" if args.seeded else "birth")
            plan = {
                "ok": True,
                "dry_run": True,
                "mode": mode_name,
                "program": prog_id,
                "kind": "quick" if args.quick else ("full" if args.full else None),
                "engine": engine,
                "model": canonical_model,
                "variant": variant_str,
            }
            if mode_name == "birth":
                plan["excluded_families"] = parse_exclusions(args.exclusions)
            if args.json:
                print(json.dumps(plan, ensure_ascii=False))
            else:
                print(f"DRY RUN · LAUNCH ({mode_name}) · {prog_id} · {canonical_model}#{variant_str} ({engine})")
            return 0

        if args.resume:
            res = resume_program(
                program=prog_id,
                model=args.model,
                variant=args.variant,
                title=getattr(args, "name", None),
                briefs=args.brief or (),
                job=args.job,
                human_present=args.human_present,
                target=args.target,
                seat_number=args.number,
                allow_gpt62=args.allow_gpt62,
                no_wait=args.no_wait,
                store=store,
                room=room,
                host=host,
                catalog=catalog,
                env=env,
            )
        elif args.seeded:
            if not (args.quick or args.full):
                raise oc_backend.SeatError(
                    "❌ invalid_argument: --seeded requires explicit --quick or --full",
                    oc_backend.EXIT_ERROR,
                    code="invalid_argument",
                )
            res = launch_seeded(
                program=prog_id,
                kind="quick" if args.quick else "full",
                model=args.model,
                variant=args.variant,
                title=getattr(args, "name", None),
                briefs=args.brief or (),
                job=args.job,
                human_present=args.human_present,
                target=args.target,
                allow_gpt62=args.allow_gpt62,
                no_wait=args.no_wait,
                store=store,
                room=room,
                host=host,
                catalog=catalog,
                env=env,
            )
        else:
            if not (args.quick or args.full):
                raise oc_backend.SeatError(
                    "❌ invalid_argument: program birth requires explicit --quick or --full",
                    oc_backend.EXIT_ERROR,
                    code="invalid_argument",
                )
            res = birth_program(
                program=prog_id,
                kind="quick" if args.quick else "full",
                exclusions=args.exclusions,
                model=args.model,
                variant=args.variant,
                title=getattr(args, "name", None),
                briefs=args.brief or (),
                job=args.job,
                notes_ap=args.notes_ap,
                skyview=args.skyview,
                brief_ap=(args.brief[0] if args.brief else None),
                project_map=args.project_map,
                human_present=args.human_present,
                target=args.target,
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
                agent=CONDUCTOR_AGENT,
            )
        else:
            oc_backend.report(err, sys.stderr)
        return err.exit_code

    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(
            f"LAUNCHED · {res['program']} ({res['kind']}) · {res['session']} "
            f"· -{int(res['seat_number']):03d} · M-{res['message_id']} · {res['model']}#{res['variant']} ({res['engine']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
