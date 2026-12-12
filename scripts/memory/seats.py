"""Memory seats use the existing Claude or OpenCode quick-seat owner and native caller identity."""
from __future__ import annotations

from pathlib import Path
from typing import Callable
import uuid


# @beacon[
#   id=memory-seats@new_input_ids,
#   slice_labels=opc-memory,opc-desk-delivery,
#   kind=ast,
#   comment=Preallocate the memory seat and first-input identities in the selected backend before an engine offer claim; use the existing native id generators without creating or sending anything.,
# ]
def new_input_ids(agent: str | None = None) -> tuple[str, str]:
    """The offer owner and launcher use the same backend's native identity forms."""
    import uuid
    import time
    import oc_backend
    if agent and oc_backend.backend_for(agent) == "opencode":
        from oc_seat import new_session_id
        from oc_client import new_message_id
        return new_session_id(), new_message_id(time.time() * 1000)
    import oc_claude
    return oc_claude.new_execution_id(), str(uuid.uuid4())


# @beacon[
#   id=memory-seats@verify_persisted_first_input,
#   slice_labels=opc-memory,opc-runtime-code,
#   kind=ast,
#   comment=Read one started proxy seat's first-input recovery record back from disk before any host contact and refuse with SeatError unless its session backend message id prompt text and OpenCode system prompt and directory all match byte for byte; the exact gate that replaces the swallowed write error of record_first_input.,
# ]
def _verify_persisted_first_input(eid: str, *, backend: str, message_id: str, text: str,
                                  system_prompt: str | None = None, directory: str | None = None) -> dict:
    """Prove the durable first input reached its file before a proxy seat may touch its host.

    ``oc_seat.record_first_input`` prints a warning and starts anyway when its write fails, so the launch of a
    recording seat is gated on this concrete on-disk readback instead: any missing, unreadable or mismatched
    record raises ``SeatError`` with no session created and nothing sent."""
    import json
    import oc_seat
    from oc_backend import SeatError
    try:
        record = json.loads(oc_seat.first_input_path(eid).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SeatError(f"❌ {eid}: first-input recovery record failed on-disk readback; "
                        "no host contact made") from error
    matched = (isinstance(record, dict) and record.get("session") == eid
               and record.get("backend") == backend and record.get("message_id") == message_id
               and record.get("text") == text)
    if matched and backend == "opencode":
        matched = record.get("system_prompt") == system_prompt and record.get("directory") == directory
    if not matched:
        raise SeatError(f"❌ {eid}: first-input recovery record failed on-disk readback; no host contact made")
    return record


# @beacon[
#   id=memory-seats@start_seat,
#   slice_labels=opc-memory,opc-runtime-code,
#   kind=ast,
#   comment=Start registered memory or daily-engine seats through vocab on Claude and inline OpenCode with registry birth kind class owner and row; retain doctrine preallocated native ids caller attribution extra run labels and context target. A proxy seat writes its first-input recovery record and proves it on disk before any host create or launch (SeatError otherwise). Neon background exclusion and Dan's no-GPT Desk ruling precede launch effects.,
# ]
def start_seat(kind: str, run_dir: Path, first_message: str | Callable[[str], str], *,
               model: str | None = None, effort: str | None = None, context_target: float = 0.65,
               agent: str | None = None, extra_labels: dict | None = None,
               repo_root: Path | None = None, start: Callable | None = None,
               new_execution_id: Callable[[], str] | None = None,
               launch_choice: Callable | None = None,
               message_uuid: str | None = None, quick_start: Callable | None = None) -> dict:
    """Return the native launch identity with registry birth attribution on either backend.

    A string first_message gets an id preface. A callable also receives that id
    so its own text can name it wherever useful (for example --parent-seat).
    The existing starter owns admission and exact first input. Extra labels retain
    run facts but cannot replace the registered kind, class or accounting owner.
    All settings are arguments; this module never loads memory.config.
    """
    from background_seat_policy import check_launch
    from oc_backend import SeatError, agent_front_matter, backend_for
    try:
        check_launch(agent=agent, model=None if agent else model, launcher=f"memory.{kind}")
    except ValueError as error:
        raise SeatError(f"❌ {error}") from None
    selected = agent_front_matter(agent).get("model") if agent else model
    if kind in ("desk", "proxy") and selected:
        from oc_client import parse_model_ref
        ref = parse_model_ref(selected)
        if ref["providerID"] == "openai" or ref["id"].startswith(("openai/", "gpt-")):
            raise SeatError("❌ Dan forbids GPT for the Desk and its proxy; choose Grok or Kimi.")
    if repo_root is not None:
        root = Path(repo_root)
    else:
        from published_source import latest_published_root
        root = latest_published_root(__file__)
    system = (root / "agents" / "memory" / f"{kind}.md").read_text(encoding="utf-8")
    if agent and backend_for(agent) == "opencode":
        import oc_seat
        eid, mid = new_input_ids(agent)
        eid = new_execution_id() if new_execution_id is not None else eid
        mid = message_uuid or mid
        def prompt(sid):
            body = first_message(sid) if callable(first_message) else first_message
            return f"You are the {kind} (session {sid}).\n\n" + body
        # No quick-worker socket job is substituted for the memory doctrine.
        system = ("This is a memory seat, not an ordinary quick worker. The following doctrine is your role and "
                  "your first message is your assignment; no Workflowy reporting socket is required.\n\n" + system +
                  "\n\nUse your native context_status tool with no arguments. Run oc_* commands through "
                  "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh. "
                  "Your run folder is the working directory. Preserve normal word spacing in prose.")
        from engine.meta import vocab
        import oc_stamp
        sk = vocab.get_kind(kind)
        stamp, _ = oc_stamp.launch_stamp(launcher=f"memory.{kind}", row=sk.default_row, row_by="default")
        extras = {key: value for key, value in (extra_labels or {}).items()
                  if key not in ("kind", "lifetime_class", "accounting_owner")}
        oc_meta = vocab.opencode(vocab.Start(kind, stamp), memory_role=kind, **extras)
        full_prompt = prompt(eid)
        if kind == "proxy":
            oc_seat.record_first_input(eid, "opencode", full_prompt, None, socket=None, message_id=mid,
                                       system_prompt=system, directory=str(run_dir))
            _verify_persisted_first_input(eid, backend="opencode", message_id=mid, text=full_prompt,
                                          system_prompt=system, directory=str(run_dir))
        try:
            sid = (quick_start or oc_seat.start_quick)(
                agent=agent, socket=None, title=(extra_labels or {}).get("desk") or f"Memory {kind}",
                variant=effort, target=context_target, lookup_conductor=False, launcher=f"memory.{kind}",
                kind=kind, default_row=sk.default_row, first_message=prompt, system_prompt=system, directory=str(run_dir),
                session_id=eid, message_id=mid, socket_result=False,
                extra_metadata=oc_meta)
        except SystemExit as error:
            raise SeatError(str(error)) from error
        return {"execution_id": sid, "message_uuid": mid}
    if start is None or new_execution_id is None or launch_choice is None:
        import oc_claude
        start = oc_claude.start if start is None else start
        new_execution_id = oc_claude.new_execution_id if new_execution_id is None else new_execution_id
        launch_choice = oc_claude.claude_launch_choice if launch_choice is None else launch_choice
    from claude_headless.context import RUNTIME

    system += "\n\n---\n\n" + RUNTIME
    eid = new_execution_id()
    mid = message_uuid or str(uuid.uuid4())
    body = first_message(eid) if callable(first_message) else first_message
    prompt = f"You are the {kind} (session {eid}).\n\n" + body
    if kind == "proxy":
        import oc_seat
        oc_seat.record_first_input(eid, "claude", prompt, None, socket=None, message_id=mid,
                                   system_prompt=system, directory=str(run_dir))
        _verify_persisted_first_input(eid, backend="claude", message_id=mid, text=prompt)
    choice = launch_choice(model=selected, variant=effort)
    from engine.meta import vocab
    import oc_stamp
    sk = vocab.get_kind(kind)
    stamp, _ = oc_stamp.launch_stamp(launcher=f"memory.{kind}", row=sk.default_row, row_by="default")
    extras = {key: value for key, value in (extra_labels or {}).items()
              if key not in ("kind", "lifetime_class", "accounting_owner")}
    labels, _ = vocab.claude(vocab.Start(kind, stamp), memory_role=kind, **extras)
    return start(model=choice["model"], effort=choice["effort"], system_prompt=system,
                 prompt=prompt, role="worker", cwd=str(run_dir), execution_id=eid,
                 context_target=context_target,
                 labels=labels, message_uuid=mid)


# @beacon[
#   id=memory-seats@caller_details,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Read native memory-role and kind facts through the existing caller owner while ordinary OpenCode workers remain other; preserve Desk own-run authorization and never infer a memory role from title text.,
# ]
def caller_details(*, identity_reader: Callable | None = None,
                   record_reader: Callable | None = None) -> dict:
    """Return {category, run, labels, identity} with exactly §8.2's category rule.

    The run label is exposed for desk rule's own-run check (§8.5). This is not a
    second identity test: the existing caller reader and native launch facts decide.
    """
    if identity_reader is None:
        import oc_managers
        identity_reader = oc_managers.caller_identity
    who = identity_reader()
    labels = {}
    if not who.get("conversation"):
        category = "terminal"
    elif who.get("kind") == "manager":
        category = "manager"
    elif who.get("backend") in ("claude", "opencode"):
        if record_reader is None:
            import oc_managers
            record_reader = oc_managers.read_own
        backend = who["backend"]
        record = record_reader(backend, who["conversation"]) or {}
        labels = record.get("metadata" if backend == "opencode" else "labels") or {}
        # Ordinary OpenCode workers keep their existing "other" category.
        # A memory seat carries both its semantic kind and memory_role at birth.
        category = (labels.get("kind") or "other") if backend == "claude" or labels.get("memory_role") else "other"
    else:
        category = "other"
    return {"category": category, "run": labels.get("run"), "labels": labels, "identity": who}


# @beacon[
#   id=memory-seats@caller_category,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Return terminal manager or the native caller's launch kind through caller_details including OpenCode memory seats; retain other for missing role evidence.,
# ]
def caller_category(*, identity_reader: Callable | None = None,
                    record_reader: Callable | None = None) -> str:
    """Return terminal, manager, native launch kind, or other (§8.2)."""
    return caller_details(identity_reader=identity_reader, record_reader=record_reader)["category"]
