"""Launch the memory's three Claude seats without host or config changes (§8.2)."""
from __future__ import annotations

from pathlib import Path
from typing import Callable


# @beacon[
#   id=memory-seats@start_seat,
#   slice_labels=opc-memory,opc-runtime-code,
#   kind=ast,
#   comment=Start a memory or daily-engine background seat from agents/memory/<kind>.md (resolved via published_source.latest_published_root(__file__) when repo_root is omitted) and native context with explicit model effort target and preallocated identity (and optional first-input message_uuid); refuse Neon before reading doctrine minting an identity or calling the backend.,
# ]
def start_seat(kind: str, run_dir: Path, first_message: str | Callable[[str], str], *,
               model: str, effort: str, context_target: float, extra_labels: dict | None = None,
               repo_root: Path | None = None, start: Callable | None = None,
               new_execution_id: Callable[[], str] | None = None,
               launch_choice: Callable | None = None,
               message_uuid: str | None = None) -> dict:
    """Return oc_claude.start's receipt unchanged; SeatError propagates.

    A string first_message gets an id preface. A callable also receives that id
    so its own text can name it wherever useful (for example --parent-seat).
    All settings are arguments; this module never loads memory.config.
    """
    from background_seat_policy import check_launch
    from oc_backend import SeatError
    try:
        check_launch(model=model, launcher=f"memory.{kind}")
    except ValueError as error:
        raise SeatError(f"❌ {error}") from None
    if start is None or new_execution_id is None or launch_choice is None:
        import oc_claude
        start = oc_claude.start if start is None else start
        new_execution_id = oc_claude.new_execution_id if new_execution_id is None else new_execution_id
        launch_choice = oc_claude.claude_launch_choice if launch_choice is None else launch_choice
    from claude_headless.context import RUNTIME

    if repo_root is not None:
        root = Path(repo_root)
    else:
        from published_source import latest_published_root
        root = latest_published_root(__file__)
    system = (root / "agents" / "memory" / f"{kind}.md").read_text(encoding="utf-8")
    system += "\n\n---\n\n" + RUNTIME
    eid = new_execution_id()
    body = first_message(eid) if callable(first_message) else first_message
    prompt = f"You are the {kind} (session {eid}).\n\n" + body
    choice = launch_choice(model=model, variant=effort)
    return start(model=choice["model"], effort=choice["effort"], system_prompt=system,
                 prompt=prompt, role="worker", cwd=str(run_dir), execution_id=eid,
                 context_target=context_target,
                 # Every memory/engine seat is a job unless its caller says otherwise, so the reaper never sees it as unknown.
                 labels={"kind": kind, "memory_role": kind, "lifetime_class": "job", **(extra_labels or {})},
                 **({"message_uuid": message_uuid} if message_uuid is not None else {}))


def caller_details(*, identity_reader: Callable | None = None,
                   record_reader: Callable | None = None) -> dict:
    """Return {category, run, labels, identity} with exactly §8.2's category rule.

    The run label is exposed for desk rule's own-run check (§8.5). This is not a
    second identity test: the existing caller reader and Claude labels decide.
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
    elif who.get("backend") == "claude":
        if record_reader is None:
            import oc_managers
            record_reader = oc_managers.read_own
        record = record_reader("claude", who["conversation"]) or {}
        labels = record.get("labels") or {}
        category = labels.get("kind") or "other"
    else:
        category = "other"
    return {"category": category, "run": labels.get("run"), "labels": labels, "identity": who}


# @beacon[
#   id=memory-seats@caller_category,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Returns terminal manager or a Claude caller's kind label and otherwise other using only the spec's caller-category rule.,
# ]
def caller_category(*, identity_reader: Callable | None = None,
                    record_reader: Callable | None = None) -> str:
    """Return terminal, manager, Claude labels.kind, or other (§8.2)."""
    return caller_details(identity_reader=identity_reader, record_reader=record_reader)["category"]
