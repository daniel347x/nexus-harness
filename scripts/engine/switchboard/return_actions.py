"""U2's detached return actions (contract [ap:YTGG90] §§5.1, 6.11): the one engine's own action children.

What a caller learns:

- ``spawn(store, row)`` — the pass's spawn: one detached ``bash oc.sh switchboard return-action --id ID`` child in its
  own session, its output to a per-action log beside the store, its PID and process-start witness recorded on the row
  after the process exists (never over a claim).
- ``main(argv)`` / ``run(action_id)`` — the child. It reads only its already-intended action row (no command text, job
  or authority from argv) and claims it in one compare-and-set — its own PID and process-start witness — before any
  effect; a claim that fails exits with no effect. A row whose recorded claimant is provably dead is **settled, never
  re-run**: the settlement judges from the action row and the receipts.
- ``owned(store, key)`` / ``settle(store, key, ...)`` — the one settler's narrow U2 skip (contract §6.11): a claimed
  action whose claimant (or, before any claim, whose spawned child) is alive is pending; a dead claimant's settlement
  is dispatched to a fresh child outside the pass's blocking section; a row with neither a claim nor a live spawn
  witness is simply spawned again — the compare-and-set keeps it to one claimant.
- The registered action kinds ``route_return``, ``run_page``, ``run_return_start`` and ``prepare_message`` — appended
  to ``actions.ACTIONS`` additively at import, before the rules file loads. Their bodies land with U2's routing, PAGE,
  COMMITMENT and message pieces; until then an intended row of a not-yet-built kind settles closed-unresolved, never
  re-run and never left pending forever.

The ordering leaves no window for an unowned effect (contract §6.11): the pass makes the action durable first (its
``sb_actions`` row and once key, the requested operation or commitment, a process intent), then spawns, then records
the spawn witness; the child claims that same action before any effect. Effects happen only after the claim.

No file outside ``engine/`` reaches the store; outside scripts use ``oc.sh switchboard``.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ..store import Store
from . import actions, commitments

ACTION_KINDS = ("route_return", "run_page", "run_return_start", "prepare_message",
                "fork_return")       # U3 P3's handling action (contract [ap:1AJIEE] §5.1), registered additively
LOG_DIR = "return-actions"           # beside the store, on the WSL disk (store.py's own rule)
LAUNCHER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "oc.sh")


def extend() -> None:
    """Register U2's action kinds additively, before the rules file loads (the package imports this first)."""
    missing = tuple(k for k in ACTION_KINDS if k not in actions.ACTIONS)
    if missing:
        actions.ACTIONS = tuple(actions.ACTIONS) + missing


extend()


def _view(row) -> dict:
    out = dict(row)
    for k in ("receipt", "evidence"):
        out[k] = json.loads(out[k]) if out.get(k) else None
    return out


def _row(store: Store, key_or_id, *, by_id: bool = False) -> dict | None:
    sql = "SELECT * FROM sb_actions WHERE id=?" if by_id else "SELECT * FROM sb_actions WHERE key=?"
    rows = store.read(sql, (int(key_or_id) if by_id else key_or_id,))
    return _view(rows[0]) if rows else None


# --------------------------------------------------------------------------- the process witness

def _proc_start(pid: int) -> int | None:
    """A process's start time in clock ticks (``/proc/<pid>/stat`` field 22): the witness that a PID is the same
    process, not a reused one. A process in state ``Z`` (zombie) or ``X`` (dead) has exited — its start ticks may
    still be readable, but nothing alive answers there, so it reads as no such process. ``None``: no such process,
    or an exited one."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            text = fh.read().decode("utf-8", "replace")
        fields = text[text.rfind(")") + 2:].split()
        if fields and fields[0] in ("Z", "X"):      # exited but not yet reaped: not a live claimant
            return None
        return int(fields[19])
    except Exception:  # noqa: BLE001 — no /proc entry (or not Linux): the process is not running
        return None


def _witness(pid: int | None) -> dict | None:
    if not pid:
        return None
    start = _proc_start(int(pid))
    return {"pid": int(pid), "start": start} if start is not None else None


def claimant_alive(claim: dict | None, *, alive=None) -> bool | None:
    """→ True (alive), False (provably dead: no such process, or the PID now names another), None (no claim).
    ``alive(claim)`` (tests) replaces the read."""
    if not claim:
        return None
    if alive is not None:
        return bool(alive(claim))
    start = _proc_start(int(claim.get("pid") or 0))
    if start is None:
        return False
    return start == int(claim.get("start") or -1)


# --------------------------------------------------------------------------- the pass's records

def annotate(store: Store, row_id: int, **fields) -> dict | None:
    """Merge fields into one intended action row's evidence (its process intent, its spawn witness). A row a child
    has claimed is the child's: any pass-side annotation is refused, so a late witness write never lands over a
    claim, and nothing is written after the row left ``intended``."""
    with store.write("sb") as tx:
        row = tx.execute("SELECT * FROM sb_actions WHERE id=?", (int(row_id),)).fetchone()
        if row is None or row["state"] != "intended":
            return None
        evidence = json.loads(row["evidence"]) if row["evidence"] else {}
        if evidence.get("claim"):
            return _view(row)                       # claimed: the child's own claim is the record, nothing over it
        evidence.update(fields)
        tx.execute("UPDATE sb_actions SET evidence=? WHERE id=?", (json.dumps(evidence, sort_keys=True), row["id"]))
        return _view(tx.execute("SELECT * FROM sb_actions WHERE id=?", (row["id"],)).fetchone())


def claim(store: Store, row: dict, *, now: float | None = None) -> dict | None:
    """The child's one compare-and-set (contract §6.11): records its own PID and process-start witness on the row.
    Succeeds only while the action is still ``intended`` and unclaimed, or already claimed by this same process —
    a claim by another process (live or not) refuses: two children racing cannot both claim it. → the claimed row,
    or None (nothing claimed, nothing done)."""
    mine = _witness(os.getpid()) or {"pid": os.getpid(), "start": -1}
    mine["at"] = time.time() if now is None else now
    with store.write("sb") as tx:
        current = tx.execute("SELECT * FROM sb_actions WHERE id=?", (row["id"],)).fetchone()
        if current is None or current["state"] != "intended":
            return None
        evidence = json.loads(current["evidence"]) if current["evidence"] else {}
        held = evidence.get("claim")
        if held is not None:
            if held.get("pid") == mine["pid"] and held.get("start") == mine.get("start"):
                return _view(current)               # already claimed by this same process
            return None
        evidence["claim"] = mine
        tx.execute("UPDATE sb_actions SET evidence=? WHERE id=? AND state='intended'",
                   (json.dumps(evidence, sort_keys=True), row["id"]))
        return _view(tx.execute("SELECT * FROM sb_actions WHERE id=?", (row["id"],)).fetchone())


def spawn(store: Store, row: dict, *, launcher: str | None = None, log_dir: str | None = None,
          now: float | None = None) -> dict:
    """The pass's spawn (contract §6.11): one detached child for an already-intended action, output to its per-action
    log beside the store; its PID plus process-start witness recorded after the process exists, preserving the
    original claim. A settlement spawn has its own liveness witness without replacing that original identity.
    → the row as it stands after the witness write, with ``pid`` of the child."""
    launcher = launcher or LAUNCHER
    folder = Path(log_dir) if log_dir else (
        Path(store.path).parent / LOG_DIR if store.path else Path(tempfile.gettempdir()) / LOG_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"action-{row['id']}.log").open("ab", buffering=0) as log:
        child = subprocess.Popen(["bash", launcher, "switchboard", "return-action", "--id", str(row["id"])],
                                 stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    witness = _witness(child.pid) or {"pid": child.pid}
    witness["at"] = time.time() if now is None else now
    with store.write("sb") as tx:
        current = tx.execute("SELECT * FROM sb_actions WHERE id=?", (row["id"],)).fetchone()
        if current is not None and current["state"] == "intended":
            evidence = json.loads(current["evidence"]) if current["evidence"] else {}
            evidence["spawn"] = witness            # the claim, once written, remains the original owner's record
            tx.execute("UPDATE sb_actions SET evidence=? WHERE id=?",
                       (json.dumps(evidence, sort_keys=True), row["id"]))
    fresh = _row(store, row["id"], by_id=True) or row
    return {**fresh, "pid": child.pid}


# --------------------------------------------------------------------------- the narrow U2 skip

def _parent(store: Store, row: dict) -> dict | None:
    """The action child that owns ``row``'s effect: the row itself for a U2 kind; for a U2 commitment's start, its
    ``run_return_start``; for a PAGE's per-job start (``rule = page:OP:JOB``), the ``run_page`` row of the same
    operation — the one ``_fire_action`` wrote under ``page:OP``, which ``clock`` writes as ``clock:KEY``."""
    if row["kind"] in ACTION_KINDS:
        return row
    if row.get("commitment"):
        rows = store.read("SELECT * FROM sb_actions WHERE kind='run_return_start' AND commitment=? "
                          "ORDER BY id DESC LIMIT 1", (int(row["commitment"]),))
        return _view(rows[0]) if rows else None
    tag = str(row.get("rule") or "")
    if tag.startswith(("page:", "clock:")):
        parent_tag = tag.rsplit(":", 1)[0] if tag.count(":") > 1 else tag
        rows = store.read("SELECT * FROM sb_actions WHERE kind='run_page' AND rule=? ORDER BY id DESC LIMIT 1",
                          (parent_tag,))   # the run_page row's own tag: page:OP for a matched row, clock:KEY scheduled
        return _view(rows[0]) if rows else None
    return None


def owned(store: Store, key: str) -> dict | None:
    """Whether a pending ``sb:`` once key is a U2-owned action (the settler's narrow skip reads this): a registered
    U2 kind, a start armed by a U2 return rule, or a PAGE's per-job start. → the action row, or None."""
    row = _row(store, key)
    if row is None or row.get("would"):
        return None
    if row["kind"] in ACTION_KINDS:
        return row
    if row["kind"] == "start_seat":
        if str(row.get("rule") or "").startswith(("page:", "clock:")):
            return row
        if row.get("commitment"):
            c = commitments.get(store, row["commitment"])
            if c and c.get("rule") in RETURN_COMMITMENT_RULES:
                return row
    return None


def settle(store: Store, key: str, *, alive=None, spawner=None, now: float | None = None) -> str:
    """The narrow U2 settlement (contract §6.11), read in the pass and dispatched outside it: a claimant (or spawned
    child) still alive is pending. A delivered escalation waits on its Conductor without a respawn; otherwise a
    dead child's settlement is dispatched under the same identity, never a replacement effect."""
    row = _row(store, key)
    if row is None:
        return f"{key}: no action row"
    if row["state"] != "intended":
        return f"{key}: {row['state']}"
    parent = _parent(store, row)
    if parent is None:
        return f"{key}: no owning action child"
    evidence = parent.get("evidence") or {}
    if (evidence.get("continuation") or {}).get("owner") == "conductor":
        return f"{key}: pending judgment with its Conductor; its escalation was delivered"
    if parent["kind"] == "fork_return":   # U3 P3's program serialization: a queued action waits, never spawned
        from . import conductor_forks
        behind = conductor_forks.waiting_behind(store, parent)
        if behind:
            return f"{key}: queued behind fork action {behind}; no child until it settles"
    held = evidence.get("claim")
    if claimant_alive(held, alive=alive) is True:
        return f"{key}: its child pid {held['pid']} is alive; pending"
    spawned = evidence.get("spawn")
    if claimant_alive(spawned, alive=alive) is True:
        return f"{key}: its spawned child pid {spawned['pid']} is alive; pending"
    fresh = (spawner or spawn)(store, parent, now=now)
    tail = ("; its dead claimant's settlement runs there, never a re-run" if held
            else "; no claim yet: the claim keeps it to one claimant")
    return f"{key}: its action child spawned again (pid {fresh.get('pid')}{tail})"


# --------------------------------------------------------------------------- the child

def intend_once(store: Store, row: dict) -> dict:
    """The pass's durable once intent for the action's own key, recorded before the spawn (contract §6.11: the pass
    makes the action durable first — its row, its once key, its process intent): from the moment of dispatch the
    settler sees the key, whatever becomes of the child. A start's intent carries its socket, the way
    ``actions.start_seat`` records it, so the settler's own reconciliation reads the same facts."""
    with store.once(row["key"]) as act:
        if act.intent is None and act.outcome is None:
            intent = {"kind": row["kind"], "event": row.get("event"), "commitment": row.get("commitment"),
                      "rule": row.get("rule"), "program": row.get("program"), "target": row.get("target")}
            if row["kind"] == "start_seat" and row.get("target"):
                intent["socket"] = row["target"]
            act.intend(intent)
    return row


def unbuilt(kind: str):
    """A registered action kind whose body lands with a later U2 piece: its handler closes the row and its once key
    unresolved — never re-run, never left pending forever, and never a stand-in effect."""
    def handler(store: Store, row: dict, act, *, now: float | None = None, settle: bool = False) -> str:
        """A registered kind whose body lands with a later U2 piece: closed unresolved, never re-run, never pending."""
        why = f"{kind}'s body lands with a later U2 piece; nothing was done"
        if act.outcome is None:
            if act.intent is None:
                try:
                    act.intend({"kind": kind, "unbuilt": True})
                except Exception:  # noqa: BLE001 — the once key already holds the dead child's intent
                    pass
            act.done("failed", {"why": why})
        actions.finish(store, row, "failed", evidence={"why": why}, now=now)
        return why
    return handler


def _route_return(store: Store, row: dict, act, *, now=None, settle: bool = False) -> str:
    from . import return_lanes
    return return_lanes.route_action(store, row, act, now=now, settle=settle)


def _run_page(store: Store, row: dict, act, *, now=None, settle: bool = False) -> str:
    from . import return_lanes
    return return_lanes.page_action(store, row, act, now=now, settle=settle)


def _run_return_start(store: Store, row: dict, act, *, now=None, settle: bool = False) -> str:
    from . import return_lanes
    return return_lanes.start_action(store, row, act, now=now, settle=settle)


def _prepare_message(store: Store, row: dict, act, *, now=None, settle: bool = False) -> str:
    return unbuilt("prepare_message")(store, row, act, now=now, settle=settle)


def _fork_return(store: Store, row: dict, act, *, now=None, settle: bool = False) -> str:
    from . import conductor_forks          # U3 P3's handling action: its chain, run and settled the same way
    return conductor_forks.action(store, row, act, now=now, settle=settle)


DISPATCH = {"route_return": _route_return, "run_page": _run_page, "run_return_start": _run_return_start,
            "prepare_message": _prepare_message, "fork_return": _fork_return}
SETTLE = dict(DISPATCH)


def run(action_id, *, store: Store | None = None, dispatch=None, settle_dispatch=None, alive=None,
        now: float | None = None) -> dict:
    """The child for one already-intended action (``oc.sh switchboard return-action --id ID``): claim before any
    effect; a row claimed by a provably dead process is settled, never re-run. ``store`` (tests) supplies the store it
    reads instead of the live one; ``dispatch`` / ``settle_dispatch`` (tests) replace the handler maps; ``alive``
    (tests) replaces the claimant liveness read. A delivered attention escalation waits on its Conductor and does
    not re-read, adopt or replay the unresolved native effect."""
    action_id = int(action_id)
    opened = store is None
    store = store if store is not None else Store.open()
    try:
        actions.ensure(store)                         # the child may arrive before any pass created the tables
        row = _row(store, action_id, by_id=True)
        if row is None:
            return {"action": action_id, "did": "no such action row: nothing claimed, nothing done"}
        if row["kind"] not in ACTION_KINDS:
            return {"action": action_id, "did": f"{row['kind']!r} is not a return action: nothing done"}
        if row["state"] != "intended":
            return {"action": action_id, "did": f"its state is {row['state']}: nothing done"}
        if ((row.get("evidence") or {}).get("continuation") or {}).get("owner") == "conductor":
            return {"action": action_id, "did": "pending judgment with its Conductor; no automatic replay"}
        held = (row.get("evidence") or {}).get("claim")
        settling = bool(held) and claimant_alive(held, alive=alive) is False
        if settling and held.get("pid") == os.getpid() and held.get("start") == (_witness(os.getpid()) or {}).get("start"):
            settling = False                          # this same process already claims it: run, not settle
        handlers = (settle_dispatch if settling else None) or (SETTLE if settling else (dispatch or DISPATCH))
        handler = handlers.get(row["kind"])
        if handler is None:
            return {"action": action_id, "did": f"{row['kind']!r} has no handler: nothing done"}
        if not settling:
            claimed = claim(store, row, now=now)
            if claimed is None:
                return {"action": action_id, "did": "another process holds or finished it: nothing claimed, "
                                                    "nothing done"}
            row = claimed
        try:              # the one observation repair (contract §6.12): after the claim, before this child's own
            from . import return_lanes                   # effect; a failed append never gates the child's work
            return_lanes.publish_observations(store, row.get("program"))
        except Exception:  # noqa: BLE001 — projection publication is not this child's judgment
            pass
        said = f"{'settled' if settling else 'ran'}: "
        with store.once(row["key"]) as act:
            if act.outcome is not None:
                return {"action": action_id, "did": f"its once key already holds an outcome ({act.outcome})"}
            if act.intent is None:
                act.intend({"kind": row["kind"], "event": row.get("event"), "commitment": row.get("commitment"),
                            "rule": row.get("rule"), "program": row.get("program"), "target": row.get("target")})
            try:
                said += handler(store, row, act, now=now, settle=settling) or "nothing said"
            except Exception as error:  # noqa: BLE001 — the intent stays pending; the settler reconciles it
                said += f"failed: {type(error).__name__}: {' '.join(str(error).split())[:200]}"
        return {"action": action_id, "did": said}
    finally:
        if opened:
            store.close()


def main(argv: list[str] | None = None) -> int:
    """The detached child's entry: ``--id ID`` names its already-intended action; nothing else is read from argv."""
    import argparse
    ap = argparse.ArgumentParser(prog="oc.sh switchboard return-action")
    ap.add_argument("--id", required=True, help="the already-intended action row's id")
    args = ap.parse_args(argv)
    try:
        got = run(args.id)
    except Exception as error:  # noqa: BLE001 — the child says why and exits; the settler reconciles
        print(f"return-action {args.id}: {type(error).__name__}: {error}", file=sys.stderr)
        return 3
    print(json.dumps(got, ensure_ascii=False, default=str))
    return 0


RETURN_COMMITMENT_RULES = ("return_start",)   # U2's commitment rules (contract §6.11); imported late by return_lanes
