"""Memory seat launches strictly through U2-P5 (oc_seat.dispatch_two_tx) and background_seat_policy."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
import uuid

KIND_ROWS: dict[str, str] = {
    "claim-writer": "MGR_TOOL",
    "desk": "MGR_TOOL",
    "proxy": "MGR_TOOL",
    "engine-daily": "MGR_TOOL",
    "desk_report": "MGR_TOOL.desk_report",
    "finder": "MGR_TOOL.finder",
}


# @beacon[
#   id=memory-seats@start_seat,
#   slice_labels=opc-memory,opc-runtime-code,
#   kind=ast,
#   comment=Starts registered memory seats strictly through U2-P5 (oc_seat.dispatch_two_tx) with RB-3 oc_backend.backend_for, explicit declared --row, and background_seat_policy.check_launch(backend=..., own=Classification(row=..., launcher=f'memory.{kind}')), enforcing Dan's Neon background ban and no-GPT Desk/proxy ruling with zero direct host calls or first-input files.,
# ]
def start_seat(
    kind: str,
    run_dir: Path,
    first_message: str | Callable[[str], str],
    *,
    model: str | None = None,
    effort: str | None = None,
    context_target: float = 0.65,
    agent: str | None = None,
    row: str | None = None,
    role: str = "worker",
    title: str | None = None,
    m1_key: str | None = None,
    attested_job_start: bool = False,
    close_on_done: int = 1,
    system_prompt: str | None = None,
    repo_root: Path | None = None,
    store: Any = None,
    room: Any = None,
    host: Any = None,
    env: Mapping[str, Any] | None = None,
    dispatch: Callable[..., dict[str, Any]] | None = None,
    check_policy: Callable[..., None] | None = None,
    resolve_backend: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Start one memory seat synchronously through U2-P5 and return its execution receipt.

    All settings are explicit arguments; this module never loads memory.config.
    """
    from oc_backend import SeatError, agent_front_matter, backend_for

    target_ref = agent if agent else model
    if not target_ref:
        raise SeatError("❌ start_seat requires agent or model")

    backend = (resolve_backend or backend_for)(target_ref)
    resolved_row = row or KIND_ROWS.get(kind)
    if not resolved_row:
        raise SeatError(f"❌ unknown memory seat kind {kind!r}: supply explicit row")
    launcher = f"memory.{kind}"

    try:
        if check_policy is not None:
            check_policy(backend=backend, row=resolved_row, launcher=launcher)
        else:
            from background_seat_policy import Classification, check_launch

            check_launch(backend=backend, own=Classification(row=resolved_row, launcher=launcher))
    except ValueError as error:
        raise SeatError(f"❌ {error}") from None

    selected = agent_front_matter(agent).get("model") if agent else model
    if kind in ("desk", "proxy") and selected:
        from oc_client import parse_model_ref

        ref = parse_model_ref(selected)
        if ref["providerID"] == "openai" or ref["id"].startswith(("openai/", "gpt-")):
            raise SeatError("❌ Dan forbids GPT for the Desk and its proxy; choose Grok or Kimi.")

    if system_prompt is not None:
        system = system_prompt
    else:
        if repo_root is not None:
            root = Path(repo_root)
        else:
            from published_source import latest_published_root

            root = latest_published_root(__file__)
        system = (root / "agents" / "memory" / f"{kind}.md").read_text(encoding="utf-8")
        if backend == "opencode":
            system = (
                "This is a memory seat, not an ordinary quick worker. The following doctrine is your role and "
                "your first message is your assignment; no Workflowy reporting socket is required.\n\n"
                + system
                + "\n\nUse your native context_status tool with no arguments. Run oc_* commands through "
                "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh. "
                "Your run folder is the working directory. Preserve normal word spacing in prose."
            )
        elif backend == "claude":
            from claude_headless.context import RUNTIME

            system += "\n\n---\n\n" + RUNTIME

    def prompt(sid: str) -> str:
        body = first_message(sid) if callable(first_message) else first_message
        return f"You are the {kind} (session {sid}).\n\n" + body

    key = m1_key or f"memory:{kind}:{uuid.uuid4().hex}"
    owned_store = None
    target_store = store
    target_room = room
    if dispatch is None and target_store is None:
        from engine.room import Room
        from engine.store import Store

        owned_store = Store.open()
        target_store = owned_store
        target_room = Room(target_store)
    elif dispatch is None and target_room is None and target_store is not None:
        from engine.room import Room

        target_room = Room(target_store)

    try:
        if dispatch is not None:
            dispatcher = dispatch
        else:
            import oc_seat

            dispatcher = oc_seat.dispatch_two_tx

        receipt = dispatcher(
            store=target_store,
            room=target_room,
            engine=backend,
            role=role,
            program=None,
            socket=None,
            parent=None,
            body=prompt,
            m1_key=key,
            model=model,
            variant=effort,
            agent=agent,
            row=resolved_row,
            target=context_target,
            title=title or f"Memory {kind}",
            cwd=str(run_dir),
            system_prompt=system,
            close_on_done=close_on_done,
            no_wait=True,
            attested_job_start=attested_job_start,
            host=host,
            env=env,
        )
    finally:
        if owned_store is not None:
            owned_store.close()

    sid = receipt.get("session") or receipt.get("execution_id")
    if not sid:
        raise SeatError(f"❌ memory seat launch for {kind!r} returned no session id")
    return {
        "execution_id": sid,
        "session": sid,
        "message_id": receipt.get("message_id"),
        "key": receipt.get("key") or key,
        "deduped": bool(receipt.get("deduped", False)),
        "engine": receipt.get("engine") or backend,
    }
