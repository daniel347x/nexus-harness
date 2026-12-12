"""A return-triggered Conductor fork's doors, the half both native backends share (U3 P2, spec [ap:1AJIEE] §§5.2,
6.3–6.4): the engine's armed return-fork action, resolved read-only from the engine's store, the proof facts its
fork carries at the doors, the one common packet prompt, and the Claude door's retained candidate/first-send
receipts. The doors themselves live in oc_seat (the Claude door and the split) and oc_manager_fork (the OpenCode
transaction); this module holds what both need, so the two backends land behind one interface.

The arm is the engine's record ([ap:1AJIEE] §5.2 puts it in ``sb_watches.body``). The engine's return loop
(P3, [ap:YTGG90]'s lane 3) writes it at acknowledged wait arming and its ``switchboard return-fork-proof`` verb
will hand the bound proof to outside callers; until that chain lands, the doors resolve the arm read-only here —
the same read-only pattern oc_seat.armed_commitment uses for the Switchboard's commitments — and the door
interface (a resolved record, proof facts passed to the native launch) is the seam the engine keeps. Nothing in
this module writes the engine's store, and no second registry, queue or loop is created: the door's receipts are
the native owners' own candidate/first-send receipts the spec assigns to P2 (OpenCode keeps its claims in the
existing manager-forks lock; the Claude door's receipts below are its retained ids).

No fabricated proof of any other kind: the doors never set a base's CC_CONTEXT_BINDING, never invent a shell or
tool-call id, and never save a base generation binding (spec [ap:1AJIEE] §2 invariant 8).
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import fcntl
import json
import os
import re
from pathlib import Path

PROOF_SCHEMA_VERSION = 1
"""The return proof's version (spec [ap:1AJIEE] §6.3): identity facts only, no TTL, invalidated by identity."""

ARMED = "armed"
"""The one phase a door may launch from; every other phase is a refusal naming it (cancelled, superseded, settled)."""


class Pending(RuntimeError):
    """The base's turn is open or an input won the idle race (spec [ap:1AJIEE] §6.3/§7): the action stays pending
    with the engine until that turn settles; nothing was started and no attempt was spent."""


class BoundaryMoved(Pending):
    """The base's turn has settled, but its completed history moved past the arm's boundary before any fork was made
    (spec [ap:1AJIEE] §6.3, §7; WorkOrder W10): the engine re-arms the same attempt on the base's current completed
    boundary and launches again. Nothing was started and no attempt was spent."""

    def __init__(self, message: str, *, boundary=None, newest=None):
        super().__init__(message)
        self.boundary, self.newest = boundary, newest


def refuse(why: str, action: str | None = None) -> SystemExit:
    """The doors' one refusal shape: plain words, Nothing started, the action left with the engine."""
    whom = f"fork --return-action {action}" if action else "fork --return-action"
    return SystemExit(f"❌ {whom}: {why}. Nothing started.")


def state_dir() -> Path:
    """The Claude door's retained candidate/first-send receipts (one file per return-fork action; OpenCode's door
    keeps its receipts in the existing manager-forks claims, so this folder is the Claude door's alone)."""
    return Path(os.environ.get("OC_CONDUCTOR_FORK_RETURN_DIR") or
                Path.home() / ".local/state/opencode-companion/conductor-fork-returns")


# @beacon[
#   id=oc-seat@action_receipts,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The Claude door's retained candidate and first-send receipts for one return-fork action, oc_manager_fork.start_lock's pattern (flock, atomic replace): a lost launch reply keeps the allocated id, so a replay queries that exact id and never creates a second fork. OpenCode's door keeps its receipts in the existing manager-forks claims; this file is the Claude door's alone.,
# ]
@contextmanager
def action_receipts(action_id: str):
    """The retained candidate and first-send receipts for one return-fork action, oc_manager_fork.start_lock's
    pattern (flock across CLI checkouts, atomic replace; no history, no job text, no token). A lost launch reply
    keeps the allocated id here, so a replay queries that exact id and never creates a second fork."""
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", str(action_id))[:120] or "action"
    with (folder / (stem + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = folder / (stem + ".json")
        claims = json.loads(path.read_text()) if path.exists() else {}

        def save():
            tmp = path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(claims, sort_keys=True) + "\n")
            os.replace(tmp, path)
        yield claims, save


def _manual_action_arm(store, action_id: str) -> dict | None:
    """Read-only arm lookup on ``sb_actions`` for a manual fork action's automatic retry (spec [ap:1AJIEE] §§6.3, 6.5):
    the lane-2 watch was closed at delivery, so the engine writes the retry arm (``entry: manual``, attempt >= 2) into
    the action's own evidence. Never admits an automatic action whose watch closed, never admits manual attempt 1 (which
    launches through the manual door), and never treats a non-intended action as armed."""
    if not str(action_id).isdigit():
        return None
    if not store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sb_actions'"):
        return None
    rows = store.read("SELECT id, kind, state, evidence FROM sb_actions WHERE id=? AND kind='fork_return'",
                      (int(action_id),))
    if not rows:
        return None
    row = rows[0]
    try:
        ev = json.loads(row["evidence"] or "{}")
    except ValueError:
        return None
    if not isinstance(ev, dict) or ev.get("entry") != "manual":
        return None
    arm = ev.get("return_fork")
    if not isinstance(arm, dict) or arm.get("action") != str(action_id):
        return None
    if not (isinstance(arm.get("attempt"), int) and not isinstance(arm.get("attempt"), bool) and arm["attempt"] >= 2):
        return None
    if row["state"] != "intended" and arm.get("phase") == ARMED:
        return {**arm, "phase": "settled" if row["state"] == "done" else "cancelled"}
    return arm


def _engine_arm(action_id: str) -> dict | None:
    """The live ``sb_watches`` row whose body carries this return-fork action — or, for a manual fork action's
    automatic retry whose lane-2 watch closed at delivery, the arm on its ``sb_actions`` row — read-only from the
    engine's store (OC_ENGINE_DIR names another folder, for tests and tools, exactly as the engine's own Store does).
    None when no live arm names it; a loud refusal when the store or its watch table cannot be read."""
    from engine.store import Store, StoreError
    try:
        store = Store.reader()
        rows = store.read("SELECT id, key, state, body FROM sb_watches WHERE state <> 'closed'")
    except StoreError as e:
        raise refuse(f"the engine store could not be read ({str(e).splitlines()[0][:160]})", action_id) from None
    except Exception as e:  # noqa: BLE001 — an unreadable store proves nothing about the arm
        raise refuse(f"the engine's watches could not be read ({type(e).__name__}: {str(e)[:160]})", action_id) from None
    found = []
    try:
        for row in rows:
            try:
                body = json.loads(row["body"] or "{}")
            except ValueError:
                continue
            arm = body.get("return_fork") if isinstance(body, dict) else None
            if isinstance(arm, dict) and arm.get("action") == action_id:
                found.append(arm)
        if not found:
            return _manual_action_arm(store, action_id)
    finally:
        store.close()
    if len(found) > 1:
        raise refuse(f"{len(found)} live arms name this action: the engine's arm is ambiguous", action_id)
    return found[0]


# @beacon[
#   id=oc-seat@resolve_return_action,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The armed return-fork action's validated record, read read-only from the engine's store: live sb_watches.body first ([ap:1AJIEE] §5.2), then sb_actions.evidence for a manual fork action's automatic retry (entry manual, attempt >= 2, whose lane-2 watch closed at delivery; never automatic closed watches or manual attempt 1). A cancelled, superseded or settled arm, an ambiguous or malformed record and an unreadable store all refuse with Nothing started; nothing here writes the engine's store (one state writer: engine writes, door reads).,
# ]
def resolve_return_action(action_id: str) -> dict:
    """The armed return-fork action's record, validated: the identity facts the doors and the native launches
    check (program, base id/number and the backend history boundary, ordered return ids, attempt, candidate
    creation key, Claude's reserved native id when already made, the stored variant choice and the stored packet
    text). A cancelled, superseded or settled arm refuses; a malformed record refuses loudly rather than
    guessing. → the record dict (the arm's ``return_fork`` block, normalized)."""
    action_id = str(action_id or "").strip()
    if not action_id:
        raise refuse("the engine's action id is required", action_id)
    arm = _engine_arm(action_id)
    if arm is None:
        raise refuse("the engine holds no live arm for this action; it was never armed, or its watch is closed",
                     action_id)
    if arm.get("schema_version") != PROOF_SCHEMA_VERSION:
        raise refuse(f"the arm's schema version {arm.get('schema_version')!r} is not {PROOF_SCHEMA_VERSION}",
                     action_id)
    phase = arm.get("phase")
    if phase not in (ARMED, "cancelled", "superseded", "settled"):
        raise refuse(f"the arm's phase {phase!r} is not a known phase", action_id)
    if phase != ARMED:
        raise refuse(f"the arm is {phase}", action_id)

    def bad(field: str, why: str) -> SystemExit:
        return refuse(f"the arm's {field} {why}", action_id)

    base = arm.get("base")
    if not isinstance(base, dict):
        raise bad("base", "is not an object")
    base_id, number, generation = base.get("id"), base.get("number"), base.get("generation")
    message = base.get("message")
    if not isinstance(base_id, str) or not base_id:
        raise bad("base id", "is missing")
    if not (isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= 999):
        raise bad("base number", "is not a Conductor number")
    # The backend history boundary: a Claude arm carries the base's host generation, an OpenCode arm the id of the
    # base's last message at arming (its completed-history boundary). Each door demands its own and ignores the other.
    if generation is not None and not (isinstance(generation, int) and not isinstance(generation, bool)
                                       and generation >= 1):
        raise bad("base generation", "is not a generation")
    if message is not None and not (isinstance(message, str) and message):
        raise bad("base boundary", "is not a completed-history message id")
    if not re.fullmatch(r"\[ap:[A-Z0-9]{3,8}\]", str(arm.get("program") or "")):
        raise bad("program", "is not a program handle")
    returns = arm.get("returns")
    if not isinstance(returns, list) or not returns or not all(isinstance(r, str) and r for r in returns):
        raise bad("returns", "is not an ordered nonempty list of completion episode ids")
    if not (isinstance(arm.get("attempt"), int) and not isinstance(arm.get("attempt"), bool)
            and arm["attempt"] >= 1):
        raise bad("attempt", "is not an attempt number (1 or 2)")
    if not isinstance(arm.get("candidate"), str) or not arm["candidate"]:
        raise bad("candidate", "names no creation key")
    if arm.get("native_id") is not None and not (isinstance(arm.get("native_id"), str) and arm["native_id"]):
        raise bad("native_id", "is neither a reserved id nor null")
    if arm.get("variant") is not None and not (isinstance(arm.get("variant"), str) and arm["variant"]):
        raise bad("variant", "is neither a thinking level nor null")
    if arm.get("nonce_hash") is not None and not (isinstance(arm.get("nonce_hash"), str) and arm["nonce_hash"]):
        raise bad("nonce_hash", "is neither a hash nor null")
    if not isinstance(arm.get("packet"), str) or not arm["packet"].strip():
        raise bad("packet", "carries no stored packet text")
    return arm


def check_nonce(record: dict, nonce: str | None) -> None:
    """The proof's one-use nonce against the arm's recorded hash, when the caller holds the nonce (the engine's
    ``return-fork-proof`` verb hands it out; a door that resolved the arm read-only has none to check, and the
    engine's verb remains the authority). A mismatch refuses; a nonce without a recorded hash refuses too."""
    recorded = record.get("nonce_hash")
    if nonce is None:
        return
    if not isinstance(nonce, str) or not nonce:
        raise refuse("the proof's nonce is empty", record.get("action"))
    if not recorded:
        raise refuse("the arm records no nonce hash, so this nonce proves nothing", record.get("action"))
    if sha256(nonce.encode()).hexdigest() != recorded:
        raise refuse("the proof's nonce does not match the arm's recorded hash", record.get("action"))


def proof_facts(record: dict) -> dict:
    """The identity facts a native launch validates against its own base record (spec [ap:1AJIEE] §6.3's proof
    facts, minus what stays engine-side: the nonce never crosses a native boundary, and no plaintext base-generation
    binding is ever persisted or logged). The host re-checks source, role, number and generation under its lock."""
    base = record["base"]
    return {"schema_version": PROOF_SCHEMA_VERSION, "action": record["action"], "attempt": record["attempt"],
            "candidate": record["candidate"], "program": record["program"], "returns": list(record["returns"]),
            "base": {"id": base["id"], "number": base["number"], "generation": base["generation"]}}


def return_labels(*, program: str, core: str, n: int, base_id: str, record: dict, choice: dict) -> dict:
    """The fork's launch labels (spec [ap:1AJIEE] §6.3): the return identity rides as ``fork_point: return`` with
    ``fork_action``, ``fork_attempt`` (an integer), ``fork_creation_key`` and ``fork_return_ids`` (the JSON-encoded
    ordered episode-id list). No fabricated ``fork_call`` or ``fork_entry`` — those are the manual door's call
    identity — and the old ``returns`` label (the manual door's output handles) stays separate and unset here."""
    from engine.meta import vocab
    labels, _ = vocab.claude(
        vocab.Start("conductor_fork", program=program, conductor=(base_id, n),
                    fork_source="conductor", forked_from=base_id, fork_point="return"),
        fork_action=record["action"], fork_attempt=record["attempt"],
        fork_creation_key=record["candidate"], fork_return_ids=json.dumps(record["returns"]),
        program_core=core, variant=choice["effort"], model_ref=choice["model_ref"])
    return labels


def fork_title(*, program: str, n: int, record: dict) -> str:
    """The fork's title: the Conductor-fork family, naming the return point and its episode count."""
    return f"{program}-{n:03d} ▸ 🍴 Conductor fork · return ×{len(record['returns'])} (attempt {record['attempt']})"


# @beacon[
#   id=oc-seat@conductor_fork_return_prompt,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The return-triggered Conductor fork's one first message, common to every backend (spec [ap:1AJIEE] §6.4 items 1 and 7 around the action's stored packet, sent verbatim; §10.1 supersedes the manual door's separate-account message on the adopted path): identity and source boundary, the packet as stored, then read, judge, write U1's one return page, register it through oc.sh switchboard fork-register-page, stop — no separate account, no successor starts or waits. Runtime-neutral: the Claude, Antigravity and OpenCode doors, return and adopted manual alike, send the same text.,
# ]
def conductor_fork_return_prompt(*, sid: str, base: str, n: int, program: str, record: dict,
                                 runtime: str = "claude") -> str:
    """The return-triggered Conductor fork's one first message (spec [ap:1AJIEE] §6.4, common to every backend;
    §10.1 supersedes the manual door's separate-account message on the adopted path): identity and source boundary
    (item 1), the action's stored packet exactly as the engine stored it (items 2–6, already assembled), and the one
    work instruction (item 7) — read and judge the return, preserve the authority/DECISION/Ledger duties, write U1's
    one return page and stop, registering it with ``oc.sh switchboard fork-register-page`` so the engine reads the
    page from the action row. ``runtime`` spells nothing here: the instruction names no runtime's tool, so every
    backend reads the same text (as the manual prompt's ruling R12)."""
    what = ", ".join(record["returns"])
    return (
        f"You are a CONDUCTOR FORK (session {sid}) of {base}, Conductor -{n:03d} of {program}, forked at a worker's "
        f"return: the engine's proved return action {record['action']} (attempt {record['attempt']}) for {what}. You "
        f"are the current Conductor for those returns, not another registered Conductor. Everything above this "
        f"message is that Conductor's conversation, and you hold it as your own: its Toolkit reading, its program, "
        f"its accounts of earlier returns and everything said to it. The older manual-fork instruction to end with a "
        f"separate account to the base is superseded on this path: the engine settles the page you write.\n\n"
        "--- the return packet, exactly as the engine stored it for this action ---\n"
        f"{record['packet']}\n"
        "--- end of the return packet ---\n\n"
        "The work: read and judge the return the packet carries, preserve the existing authority, DECISION and "
        "Ledger duties, write U1's one return page — the six sections inside the unchanged run envelope; the packet "
        "names its form — and stop. Use no separate account, and start or wait on no successor work: short legwork "
        "already within the Conductor's authority remains yours and is collected before you finish. No nested "
        "Conductor fork, no registry rewrite, no map refresh, no self-resume, no direct Manager question.\n\n"
        f"Register the return page you wrote before stopping by running:\n\n"
        f"bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh switchboard "
        f"fork-register-page --action-id {record['action']} --page \"[ap:PAGE]\" "
        f"--attempt {record['attempt']} --session {sid}\n\n"
        f"with [ap:PAGE] the page you wrote: it points to the page and never repeats its account.")
