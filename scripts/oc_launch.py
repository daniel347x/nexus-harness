#!/usr/bin/env python3
"""oc_launch.py — seat a Conductor session end to end: registry reserve → fixed ignition → bind.

    oc.sh launch "[ap:PROG]" (--seeded | --resume) --model providerID/modelID [--variant high]
                                [--brief "[ap:X]" ...] [--authority-file FILE | --authority "[ap:Y]"]
                                [--human-present] [--name-file FILE] [--force] [--dry-run]

Each prose flag also has its direct form (--authority ‹an AP or Dan's words›, --name ‹short name›,
--queue-note ‹words›, --queue-care ‹word›, --queue-hold ‹words›):
give it directly, from a --X-file PATH, or from standard input with `-`. Use a file or a quoted
heredoc for long text, $ signs, backticks and quotes.

The four manual steps of fixed shape ([ap:V6ZL27] §6 · [ap:8Z49BK]):
  1. read the program root note LIVE. ONE-WRITER RULE ([ap:9R7T6U]): a row with no binding of either kind (no
     opencode_session_id, no execution) AND state registered is a RESERVATION (a legacy row with an unknown id is
     `stopped`, never a reservation) — if the
      newest row is one it is ADOPTED (same number, no new row; its
     briefs/authority/entry_action must agree with the flags); otherwise NNN = max(number)+1 (001 when empty).
     Two reservations, or a reservation that is not the newest → OUT OF SYNC, refuse. The registry is the ONE ground truth
     sanity-glance the OpenCode session list and the Claude host's labels: a title already carrying `[ap:PROG]-NNN` →
     stop, out of sync; refuse while a registry row's session is still busy, on either backend (no second active
     conductor) — --force overrides. A stopped Claude predecessor with only background tasks warns instead;
     its own turn is closed and its successor owns its workers.
  2. write the reserved row (canonical [ap:O2QNOF] §6 keys, sid null, state registered) via node.edit; read it back — skipped when adopting
  3. compose the FIXED ignition sentence (the orientation lives in the global system prompt since Manager-Session-069), then one determined model/harness stamp when both are known (an unknown model stamps nothing; see compose_ignition):
       You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. {Seeded program at|Resuming from} [ap:PROG].
       Registry session number NNN. human_present: false. Brief: [ap:X].
     A QUICK PROGRAM root (its `policy:` says `profile: quick`) gets the quick ignition instead, automatically:
       You are the CONDUCTOR. Read [ap:XUWU84] and follow it. {Quick program at|Resuming quick program at} [ap:ROOT];
       its job is [ap:JOB]. Read all three in full, in one parallel batch. Registry session number NNN. human_present: false.
  4. POST /api/session {title, agent: conductor, model} → GET verify the title, the agent AND the model (PATCH the title
     once if it differs, re-verify;
     no verify → no ignition) → prompt the ignition → confirm it by its msg_ id → bind the sid into the row with a
     dated comment
  Prints a LAUNCHED block ready to paste into the Manager's LAUNCHED AP.
  --dry-run prints every one of those (row YAML, note edit, title, ignition, model) and writes NOTHING.
  --seeded accepts only roots oc.sh quick created (seed.kind quick or job); a full program starts with oc.sh quick --full.
  Both kinds were carded at root creation and left unstarred; this command never adds a program star.

A session created without a model runs on the server's default (the config's `model`, else the first text model in
the catalog): its agent does not supply one. So --model is required, always, and the readback must show it.
The session runs as the `conductor` agent (agents/agent/conductor.md, Manager-Session-149): its body replaces
OpenCode's built-in coding prompt, and ~/AGENTS.md follows it as for every worker.
An uncertain create or send is inspected and reported, never blindly retried ([ap:V6ZL27] §6).
The session that reads and reserves is closed before the Conductor is created; the bind (bind_row) writes on a fresh
Workflowy session and reads it back, and a dropped connection or a lost reply gets ONE more fresh session that reads
first (a bound row is success, an edit that landed is never made twice). A bind that still fails prints the one way
to finish: a Claude Conductor's re-run of the same command binds it; an OpenCode one is bound by hand.

CLAUDE CONDUCTOR (overnight build U2a, plan [ap:0OP1FK]). An `anthropic/*` --model (decision D1; the switch
OC_CLAUDE_BACKEND=opencode sends it back to OpenCode) seats the Conductor on CLAUDE CODE, Dan's Max subscription, through
the local Claude host instead of creating an OpenCode session. Same reservation, title, ignition and one-active rule;
--variant is required (a Claude effort is fixed at launch). Before anything is written: the composed Conductor prompt
(claude_headless/seat_prompt.compose_conductor_prompt: the conductor body + ~/AGENTS.md adapted + the native Conductor
runtime, replace mode; doctrine drift warns loudly and is labelled, never refused), a usable host (exit 8) and the Max
quota guard (exit 6). Then the id is
preallocated (`cc-…`), the host launches role `conductor` in $HOME with immutable labels (title, program, registry
number); the launch record's title, role, model and level are verified before the ignition is sent; the host reads the
model and level back before the send; Claude's echo of the ignition is its acknowledgement. The row is then bound with
the backend-neutral form `execution: {backend: claude, id: "cc-…"}` written IN PLACE of the null sid line, with the
same dated comment naming the model and level, so --self-resume (oc_self_resume.sh, unchanged) reseats a Claude
Conductor as Claude, under a new number and a new id. A crash of a Claude Conductor is the host's own recovery: the
same id resumes, and the row stays bound to it. Every registry read goes through oc_binding.row_binding: a reservation
is a row with no binding of either kind; a busy or recovering Claude Conductor (or one whose host does not answer)
refuses a second launch exactly as a busy OpenCode one does (--force overrides); title clashes are checked against
the host's labels too. A reservation whose Conductor an earlier attempt created and ignited on the host (labels: this
program, this registry number; the same model and level; its ignition accepted) is ADOPTED by a re-run: nothing is
created, sent or quota-checked, only the binding is written (earlier_conductor). Any other labelled session for the
row stays OUT OF SYNC. A re-run never starts a second Conductor.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shlex
import sys
import uuid
from pathlib import Path
from typing import Callable

from oc_common import (
    IGNITION_ROOT,
    QUICK_PAGE,
    Workflowy,
    all_tenures,
    ap_core,
    confirm_prompt,
    extract_yaml_block,
    is_reservation,
    note_json,
    oc_create_session,
    oc_prompt,
    oc_request,
    oc_sessions,
    oc_status,
    oc_update_session,
    parse_model,
    primary_manager_session,
    program_short_name,
    prose_flag,
    row_backend,
    row_binding,
    row_session_id,
    sessions_by_id,
    today,
)
import oc_backend  # noqa: E402  — routing (anthropic/* → Claude Code on Max), the Claude host, exit codes
import session_ids  # noqa: E402  — the one runtime-session codec
import oc_claude  # noqa: E402  — start / status of a Claude Code Conductor
import oc_kimi_seats  # noqa: E402 — Kimi Code open-seat admission, separate from Claude quota
import conductor_handoff_facts  # noqa: E402 — the optional typed hand-over facts appendix (U1 P4, §6.10)
import gpt62_launch_guard  # noqa: E402 — Dan's resolved-model ruling for new Conductors
from conductor_fence import require_conductor_hold  # noqa: E402 — the one retired-Conductor CLI fence
from oc_card import resume_card
import oc_receipt
from oc_seal_status import sealed_now
from oc_registry import sessions_block, sync_root_mirror, write_state_pointer

RULE = "=" * 96
THIN = "-" * 96
CONDUCTOR_AGENT = "conductor"   # agents/agent/conductor.md: its body replaces OpenCode's coding prompt (Manager-Session-149)
CONDUCTOR_CWD = str(Path.home())   # a Claude Conductor's working directory: neutral, no repository (workers use absolute paths)


# ----------------------------------------------------------------------------- registry row composition


def _sessions_block(root_note: str) -> tuple[str, str, str]:
    """Locate the `sessions:` list inside the program_interface YAML fence.
    → (text_to_replace, row_indent, existing_rows_text). `text_to_replace` is the exact substring of the note
    that spans from the `sessions:` line to the end of its list (or the bare `sessions: []` line)."""
    text, indent, records = sessions_block(root_note)
    existing = "\n".join(raw for _, raw in records)
    row_indent = re.match(r"[ \t]*", records[0][1]).group() if records else indent + "  "
    return text, row_indent, existing + ("\n" if existing else "")


# @beacon[
#   id=auto-beacon@compose_row-x9r0,
#   role=compose_row,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def compose_row(n: int, entry_action: str, human_present: bool, authority: str, briefs: list[str], indent: str) -> str:
    """The canonical [ap:O2QNOF] §6 row: number · opencode_session_id · entry_action · human_present · authority · state · report · briefs."""
    inner = indent + "  "
    briefs_yaml = "[" + ", ".join(json.dumps(b) for b in briefs) + "]"
    return (
        f"{indent}- number: {n}\n"
        f"{inner}opencode_session_id: null   # reserved by oc_launch.py {today()}; bound after the title is verified\n"
        f"{inner}entry_action: {entry_action}\n"
        f"{inner}human_present: {'true' if human_present else 'false'}\n"
        f"{inner}authority: {json.dumps(authority)}\n"
        f"{inner}state: registered\n"
        f"{inner}report: null\n"
        f"{inner}briefs: {briefs_yaml}\n"
    )


_IGNITION_HARNESS = {"claude": "Claude Code", "opencode": "OpenCode", "antigravity": "Antigravity"}


def _ignition_family(model_id: str) -> str | None:
    """The one family named by the model id via the shared provider table, or None when zero or multiple match."""
    from allocator_providers import ignition_family
    return ignition_family(model_id)


def _ignition_stamp(model: str | None, variant: str | None) -> str:
    """The model/harness sentence, or '' when the id is unknown or the family is not recognized.

    A missing stamp keeps today's frontier authority: the caller must not refuse or demote.
    Harness is oc_backend.backend_for, not a second routing rule. announce=False: run() already
    announced the Claude-backend switch before this sentence is composed."""
    spec = (model or "").strip()
    if not spec:
        return ""
    try:
        parts = oc_backend.model_parts(spec)
        backend = oc_backend.backend_for(spec.split("#", 1)[0], announce=False)
    except oc_backend.SeatError:
        return ""
    family = _ignition_family(parts["model"])
    harness = _IGNITION_HARNESS.get(backend)
    if not family or not harness:
        return ""
    level = (variant or parts.get("variant") or "").strip() or None
    shown = spec.split("#", 1)[0]
    if level:
        return f" Your model: {family} ({shown}, {level}); harness: {harness}."
    return f" Your model: {family} ({shown}); harness: {harness}."


# @beacon[
#   id=auto-beacon@compose_ignition-ecq3,
#   role=compose_ignition,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The fixed Conductor ignition, plus model family, id, variant and harness when both are known; an unknown model stamps nothing.,
# ]
def compose_ignition(program: str, resume: bool, n: int, human_present: bool, briefs: list[str],
                     model: str | None = None, variant: str | None = None) -> str:
    verb = "Resuming from" if resume else "Seeded program at"
    s = (f"You are the CONDUCTOR. Read {IGNITION_ROOT} and follow it. "
         f"{verb} {program}. Registry session number {n:03d}. human_present: {'true' if human_present else 'false'}.")
    if len(briefs) == 1:
        s += f" Brief: {briefs[0]}."
    elif briefs:
        s += " Briefs: " + ", ".join(briefs) + "."
    return s + _ignition_stamp(model, variant)


# @beacon[
#   id=oc-launch@compose_quick_ignition,
#   role=compose_quick_ignition,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The ignition for a QUICK PROGRAM root (policy.profile quick): names QUICK PROGRAM [ap:XUWU84] instead of INIT, the root AND the job, so the Conductor reads all three in one parallel batch; ends with the model family/harness stamp when the model and level are known, as the INIT ignition does, so a quick DeepSeek or Grok Conductor reaches its block.,
# ]
def compose_quick_ignition(program: str, job: str | None, resume: bool, n: int, human_present: bool,
                           model: str | None = None, variant: str | None = None) -> str:
    """A quick program's Conductor follows QUICK PROGRAM, not INIT. The ignition names the page, the root and the job,
    so the Conductor's whole load is one parallel batch of three reads. The model stamp is the same sentence the INIT
    ignition ends with (`_ignition_stamp`): QUICK PROGRAM's *Your model* section routes a DeepSeek or Grok Conductor
    to its block from it, and a launch without a model keeps today's exact bytes."""
    verb = "Resuming quick program at" if resume else "Quick program at"
    job_part = (f"; its job is {job}. Read all three in full, in one parallel batch" if job else "")
    return (f"You are the CONDUCTOR. Read {QUICK_PAGE} and follow it. {verb} {program}{job_part}. "
            f"Registry session number {n:03d}. human_present: {'true' if human_present else 'false'}."
            + _ignition_stamp(model, variant))


# ----------------------------------------------------------------------------- the Claude Conductor (U2a)


def binding_line(root_note: str, n: int) -> str:
    """Row n's binding line (`opencode_session_id: …` or `execution: …`, with its dated comment), or ''."""
    m = re.search(rf"- number: {int(n)}\n[ \t]*(?:opencode_session_id|execution):[^\n]*", root_note)
    return m.group(0) if m else ""


def model_from_binding(line: str) -> tuple[str, str | None] | None:
    """(provider/model, variant or None) from a binding line's comment (`… · model P/M variant V`), else None."""
    m = re.search(r"model (\S+/\S+?)(?: variant (\S+))?(?:\s|$)", line or "")
    return (m.group(1), m.group(2)) if m else None


def _compat_row(row: dict) -> dict:
    """One Room tenure in the registry-row shape oc_launch's existing readers were written for."""
    value = dict(row)
    tenure_state = str(value.get("tenure_state") or "").strip().lower()
    if tenure_state:
        value["state"] = "running" if tenure_state == "open" else "stopped"
    value["execution"] = {"backend": value.get("backend"), "id": value.get("session"),
                          "model": value.get("model"), "variant": value.get("variant")}
    return value


def tenures_for_launch(program: str) -> list[dict]:
    """The program's seats_tenures rows in the registry-row shape; an unreadable store raises, never falls back."""
    from engine.room import Room
    from engine.store import StoreError
    try:
        room = Room.open()
    except (StoreError, OSError) as error:
        raise RuntimeError(f"the seats_tenures store is unreadable ({error})") from error
    try:
        rows = all_tenures(room, program)
    finally:
        room.store.close()
    return [_compat_row(row) for row in rows]


def _handover_notice(store, scope: str, program: str) -> str | None:
    """The open obligations a program handover inherits, or None; the one shared read-only snapshot (WO-6)."""
    from engine.msg.handover import handover_snapshot
    return handover_snapshot(store, scope, program)


# @beacon[
#   id=oc-launch@claude_binding,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Binds a Claude Conductor with backend, id, model and variant on its live row; retains the dated model comment for legacy self-resumes and leaves no model lookup dependent on closed rows.,
# ]
def claude_binding(n: int, row_indent: str, eid: str, delivery: str, model_ref: str, variant: str) -> str:
    """The Claude binding and its live model facts, replacing the null OpenCode sid line."""
    return (f"- number: {n}\n{row_indent}  execution: {{backend: claude, id: {json.dumps(eid)}, "
            f"model: {json.dumps(model_ref)}, variant: {json.dumps(variant)}}}   "
            f"# bound by oc_launch.py {today()} · Claude Code on Max · title label, model and level verified on the "
            f"host · ignition {delivery} · model {model_ref} variant {variant}")


# @beacon[
#   id=oc-launch@agy_binding,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Binds an Antigravity Conductor with backend, id, model and variant on its live row in place of the null opencode_session_id line; retains the dated model comment for self-resume and never writes an agy- id into opencode_session_id.,
# ]
def agy_binding(n: int, row_indent: str, eid: str, delivery: str, model_ref: str, variant: str) -> str:
    """The Antigravity binding and its live model facts, replacing the null OpenCode sid line."""
    return (f"- number: {n}\n{row_indent}  execution: {{backend: antigravity, id: {json.dumps(eid)}, "
            f"model: {json.dumps(model_ref)}, variant: {json.dumps(variant)}}}   "
            f"# bound by oc_launch.py {today()} · Antigravity · title label, model and level verified on the "
            f"host · ignition {delivery} · model {model_ref} variant {variant}")


# @beacon[
#   id=oc-launch@agy_records,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Read-only Antigravity host lookup for oc_launch and handoff reconciliation: selects program records via indexed select only (a host without select is refused; the unfiltered list fallback is retired) and reads each bound agy- registry row via oc_agy.state.,
# ]
def agy_records(host: "oc_backend.HostConnection | None", *, required: bool, ids=(),
                program: str | None = None) -> tuple:
    """(host, {agy-id: record} or None, problem or None) using read-only oc_agy calls.
    `required` (an Antigravity launch): failures raise SeatError and wait out a restarting host.
    Otherwise ONE fast attempt; any failure returns `(None, None, reason)` so callers treat it as UNKNOWN."""
    import oc_agy
    wait = bool(required)
    try:
        host = host or oc_agy.connect(wait=wait)
    except (oc_backend.SeatError, OSError) as e:
        if required:
            if isinstance(e, oc_backend.SeatError):
                raise
            raise oc_backend.SeatError(f"❓ Antigravity host unavailable: {e}", oc_backend.EXIT_UNKNOWN) from None
        return None, None, str(e).splitlines()[0][:200]
    try:
        found: dict[str, dict] = {}
        if program:
            core = (ap_core(program) or "").upper()
            canonical_prog = f"[ap:{core}]" if core else program
            for rec in oc_agy.select(host, "program", canonical_prog):  # never the unfiltered list
                if rec.get("execution_id"):
                    found[rec["execution_id"]] = rec
        for sid in dict.fromkeys(i for i in ids if isinstance(i, str) and i.startswith("agy-")):
            rec = oc_agy.state(host, sid)
            if rec is not None:
                found[sid] = rec
        return host, found, None
    except (oc_backend.SeatError, OSError) as e:
        if required:
            if isinstance(e, oc_backend.SeatError):
                raise
            raise oc_backend.SeatError(f"❓ Antigravity host unavailable: {e}", oc_backend.EXIT_UNKNOWN) from None
        return None, None, str(e).splitlines()[0][:200]


def claude_records(host: "oc_backend.HostConnection | None", *, required: bool, ids=(),
                   program: str | None = None) -> tuple:
    """(host, {cc-id: record} or None, problem or None). `required` (a Claude launch): any failure raises SeatError,
    and a host that is restarting is waited out (§10.2, no elapsed cutoff) — explicitly, on a supplied host too.
    Otherwise the read is ONE fast attempt and every failure, including a missing socket, is `(None, None, reason)`:
    an absent or unreachable host is UNKNOWN, never proof that no Claude record exists.
    On a host that answers the questions the dict holds what its consumers select, each by its own question: the
    registry rows' records (`ids`: inventory by ids) and the program's sessions (`program`: inventory by program, its
    core upper-cased), which hold this program's earlier Conductor and every title of its rows ([ap:BQKQDF] item 53).
    An older host keeps today's read of every record."""
    wait = bool(required)
    try:
        host = host or oc_claude.connect(require_seats=required, wait=wait)
    except oc_backend.SeatError as e:
        if required:
            raise
        return None, None, str(e).splitlines()[0][:200]
    try:
        from claude_headless.client import ask_inventory, list_all

        def call(method, **params):      # the caller's policy, explicit — a supplied host may carry the other one
            return host.call(method, wait=wait, **params)
        if not oc_backend.asks_questions(host):
            return host, {r.get("execution_id"): r for r in list_all(call, all=True)}, None  # every record: registry ids and title clashes
        wanted = list(dict.fromkeys(i for i in ids if isinstance(i, str) and i.startswith("cc-")))
        found = [r for start in range(0, len(wanted), 500) for r in oc_backend.question_pages(
            ask_inventory, call, "ids", wanted[start:start + 500], fields="record")]
        if core := (ap_core(program or "") or "").upper():
            found += oc_backend.question_pages(ask_inventory, call, "program", core, fields="record")
        return host, {r.get("execution_id"): r for r in found}, None
    except oc_backend.SeatError as e:
        if required:
            raise
        return None, None, str(e).splitlines()[0][:200]


def conductor_matches_row(session: dict, *, program: str, n: int, claude: bool = False,
                          antigravity: bool = False) -> bool:
    """Typed check: whether an OpenCode session, Claude host record, or Antigravity host record is labelled as Conductor row `n` of `program`."""
    core = (ap_core(program) or "").upper()
    if not core:
        return False
    if antigravity:
        if not str(session.get("execution_id") or "").startswith("agy-"):
            return False
        labels = session.get("labels") if isinstance(session.get("labels"), dict) else {}
        prog_core = str(labels.get("program_core") or "").upper() or (ap_core(str(session.get("program") or "")) or "").upper()
        return (prog_core == core and labels.get("registry_n") == int(n)
                and (labels.get("standing_role") == "conductor" or session.get("role") == "conductor"))
    if claude:
        labels = session.get("labels") if isinstance(session.get("labels"), dict) else {}
        prog_core = str(labels.get("program_core") or "").upper() or (ap_core(str(session.get("program") or "")) or "").upper()
        return (prog_core == core and labels.get("registry_n") == int(n)
                and conductor_like(labels.get("kind"), session.get("role")))
    if session.get("parentID"):
        return False
    md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    prog_core = (ap_core(str(md.get("program") or "")) or "").upper()
    return prog_core == core and md.get("conductor_n") == int(n) and conductor_like(md.get("kind"))


def dead_before_input(rec: dict) -> bool:
    """A Claude host record that can never have been a Conductor: its process exited, its owner is gone, no input was
    ever accepted (no last input id or time) and nothing is pending (no queued message, recovery or wake). Such a start
    is no reservation's Conductor and no title clash; a record missing any of these facts is not excused."""
    return (str(rec.get("state") or "") == "exited" and str(rec.get("owner") or "") == "gone"
            and not rec.get("last_input_uuid") and not rec.get("last_input_at")
            and not rec.get("pending_message_uuids") and not rec.get("pending_recovery")
            and not rec.get("native_wake_pending"))


def agy_dead_before_input(rec: dict) -> bool:
    """An Antigravity start that can never have been a Conductor: the native owner is gone, no input was ever
    accepted, and the host recorded a terminal error or a start failure. This is the excuse `earlier_conductor`
    already applies. Claude's `dead_before_input` does not: a Neon no-input death is state closed, not exited.
    A record missing any of these facts is not excused."""
    return (str(rec.get("owner") or "") == "gone" and not rec.get("last_input_uuid")
            and bool(rec.get("terminal_error") or rec.get("start_failure")))


# @beacon[
#   id=oc-launch@earlier_conductor,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The Claude or Antigravity Conductor an earlier attempt started for this reservation (host labels: program core, registry number, conductor identity), and why a re-run must not bind it: role/label contract, program, model, level, an accepted ignition. A no-input Antigravity death (agy_dead_before_input) is not an earlier Conductor; the clash check uses that same excuse. No problems = run() adopts it for candidate_n whether or not a legacy root reservation exists (binds, never a second Conductor); otherwise OUT OF SYNC.,
# ]
def earlier_conductor(records: dict | None, *, program: str, n: int, model_id: str,
                      variant: str, backend: str = "claude") -> tuple[dict | None, list[str]]:
    """(record, problems): the one host session labelled as this program's Conductor for row n, and why a re-run may not
    bind it (none = it may). An attempt that created and ignited it but could not write the binding left exactly this.
    Matched by typed launch labels, case-insensitively on the program core."""
    core = (ap_core(program) or "").upper()
    if backend == "antigravity":
        mine = [r for r in (records or {}).values() if conductor_matches_row(r, program=program, n=n, antigravity=True)]
        if len(mine) != 1:
            return None, ([f"{len(mine)} Antigravity sessions are labelled as row -{int(n):03d}'s Conductor"]
                          if mine else [])
        rec = mine[0]
        lab = rec.get("labels") or {}
        # A start that failed BEFORE any input was written is not a Conductor this row must settle with: the native
        # owner closed and proved the prompt was never written, so nothing of the launch exists to bind or reconcile.
        # Without this, one transient MCP preload timeout wedges the row: `earlier_conductor` matches the dead
        # session by its registry_n label and every relaunch refuses as "OUT OF SYNC" until a human edits the note.
        # agy_dead_before_input is that excuse; the title-clash check uses it too.
        if agy_dead_before_input(rec):
            return None, []
        problems = [what for what, ok in (
            (f"its role is {rec.get('role')!r}, not 'worker'", rec.get("role") == "worker"),
            (f"its standing_role label is {lab.get('standing_role')!r}", lab.get("standing_role") == "conductor"),
            (f"its result_required label is {lab.get('result_required')!r}",
             str(lab.get("result_required") or "").strip().lower() == "false"),
            (f"it carries disallowed kind label {lab.get('kind')!r}", "kind" not in lab),
            (f"it was launched for {rec.get('program')!r}",
             (ap_core(str(rec.get("program") or "")) or "").upper() == core),
            (f"its model is {rec.get('model')!r}, not {model_id!r}", rec.get("model") == model_id),
            (f"its level is {rec.get('effort')!r}, not {variant!r}", rec.get("effort") == variant),
            ("no ignition was ever accepted", bool(rec.get("last_input_uuid") or rec.get("last_input_at")))) if not ok]
        return rec, problems
    # A Claude start that died BEFORE any input is not a Conductor this row must settle with either (the Claude half of
    # the Neon rule above): its process exited, its owner is gone, no input was ever accepted and none is pending, so
    # nothing of the launch exists to bind or reconcile. Without this, one start lost to a host incident wedged the row
    # (FEJ9TL -048, 2026-12-06: every relaunch refused as OUT OF SYNC, --force included, until a human edited the host).
    mine = [r for r in (records or {}).values()
            if conductor_matches_row(r, program=program, n=n, claude=True) and not dead_before_input(r)]
    if len(mine) != 1:
        return None, ([f"{len(mine)} Claude sessions are labelled as row -{int(n):03d}'s Conductor"] if mine else [])
    rec = mine[0]
    problems = [what for what, ok in (
        (f"its role is {rec.get('role')!r}", rec.get("role") == "conductor"),
        (f"it was launched for {rec.get('program')!r}", (ap_core(str(rec.get("program") or "")) or "").upper() == core),
        (f"its model is {rec.get('requested_model')!r}, not {model_id!r}", rec.get("requested_model") == model_id),
        (f"its level is {rec.get('requested_effort')!r}, not {variant!r}", rec.get("requested_effort") == variant),
        ("no ignition was ever accepted", bool(rec.get("last_input_uuid") or rec.get("last_input_at")))) if not ok]
    return rec, problems


def row_bind_state(note: str, n: int, sid: str) -> tuple[str, object]:
    """Row n in a live root note: ("bound", None) to sid · ("other", why) bound elsewhere · ("reserved", (its exact
    null sid line, the row indent)) · ("missing", why) when the row or a unique null sid line is not there."""
    interface = (extract_yaml_block(note, "program_interface") or {}).get("program_interface")
    rows = interface.get("sessions") if isinstance(interface, dict) else None
    row = next((r for r in (rows or []) if isinstance(r, dict) and int(r.get("number") or 0) == int(n)), None)
    if row is None:
        return "missing", f"row -{int(n):03d} is not in the registry"
    if row_binding(row):
        if row_session_id(row) == sid:
            return "bound", None
        return "other", f"row -{int(n):03d} is already bound to {row_session_id(row)} — someone else wrote it"
    # the sid line may carry a trailing comment (a hand-reserved row does); match the whole line
    hits = list(re.finditer(rf"- number: {int(n)}\n([ \t]*)opencode_session_id:[ \t]*null[^\n]*", note))
    if len(hits) != 1:
        return "missing", f"row -{int(n):03d}'s null sid line was found {len(hits)} times"
    indent = hits[0].group(1)
    return "reserved", (hits[0].group(0), indent[:-2] if len(indent) >= 2 else indent)


def transport_problem(error: BaseException) -> str:
    """One line naming a failed Workflowy session's innermost exception (task groups wrap it)."""
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    detail = " ".join(str(error).split())[:200]
    return f"{type(error).__name__}: {detail}" if detail else type(error).__name__


BIND_ATTEMPTS = 2


# @beacon[
#   id=oc-launch@bind_row,
#   slice_labels=opc-basic,opc-claude-seats,opc-program-core,opc-data-map,
#   kind=ast,
#   comment=Fill one legacy Workflowy mirror reservation row (a row with a null session id) idempotently on a fresh Workflowy connection and verify its exact session ID by readback; used only when a pre-cutover mirror row for the number exists, because seats_tenures is the registry of record and the canonical two-row mirror is rewritten from it after the SQLite bind.,
# ]
async def bind_row(program: str, n: int, sid: str, compose: Callable[[str], str], *,
                   attempts: int = BIND_ATTEMPTS) -> tuple[bool, str, str]:
    """Bind sid into row n (compose(row_indent) is the replacement for the null sid line) → (bound, the last root
    note read, why not). No Workflowy session is held across the launch: the daemon may have dropped any connection
    kept open over the create-and-ignite wait (the 2026-11-01 seal build's bind died on httpx2.ReadError)."""
    why = ""
    for attempt in range(1, attempts + 1):
        try:
            async with Workflowy() as wf:
                _, note = await wf.read_note(program)
                state, found = row_bind_state(note, n, sid)
                if state == "bound":
                    return True, note, ""
                if state != "reserved":
                    return False, note, str(found)
                search, row_indent = found
                reply = await wf.call("node", "edit", {"node_handle": program, "note_search": search,
                                                       "note_replace": compose(row_indent)})
                j = note_json(reply)
                if j and j.get("success") is False:
                    why = f"the edit was refused: {json.dumps(j.get('error'))[:300]}"
                else:
                    _, note = await wf.read_note(program)
                    if row_bind_state(note, n, sid)[0] == "bound":
                        return True, note, ""
                    why = "the readback does not show the binding"
        except Exception as error:  # noqa: BLE001 — a dropped connection or a lost reply: read again, never resend blind
            why = f"Workflowy transport error ({transport_problem(error)})"
        if attempt < attempts:
            print(f"⚠️  binding row -{int(n):03d} failed: {why} — once more on a fresh Workflowy session (it reads "
                  "first, so an edit that landed is never made twice)", flush=True)
    return False, "", why


def rerun_command(args: argparse.Namespace) -> str:
    """The exact command that finishes a launch whose Claude Conductor exists unbound: run() adopts and binds it."""
    from published_source import stable_entry
    parts = ["bash", str(stable_entry("scripts/oc.sh", origin=__file__)), "launch", args.program]
    if args.self_resume:
        parts.append("--self-resume")
    else:
        parts += ["--resume" if args.resume else "--seeded", "--authority", args.authority, "--model", args.model]
    if args.variant:
        parts += ["--variant", args.variant]
    for brief in args.brief or []:
        parts += ["--brief", brief]
    for flag, value in (("--name", args.name), ("--target", args.target)):
        if value not in (None, ""):
            parts += [flag, str(value)]
    parts += [flag for flag, on in (("--quick", args.quick), ("--human-present", args.human_present),
                                    ("--force", args.force)) if on]
    return shlex.join(parts)


# @beacon[
#   id=oc-launch@launched_by,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The launching session across all three Conductor backends: CC_CONTEXT_EXECUTION_ID (cc-), AGY_CONTEXT_EXECUTION_ID (agy-) or OPENCODE_SESSION_ID (ses_); when more than one was inherited, the nearest runtime process chooses the real caller, preserving the Claude-first fallback when ancestry is unavailable.,
# ]
def launched_by(environ: dict | None = None) -> str | None:
    """The real launching session, not an inherited identity from another runtime.
    Multiple variables can be present in a shell started across runtimes; nearest-runtime ancestry then chooses.
    With no witness keep the existing Claude-first fallback, then Antigravity, then OpenCode.
    Resumes and self-resumes stamp whoever runs them; nothing follows it."""
    env = os.environ if environ is None else environ
    eid = str(env.get("CC_CONTEXT_EXECUTION_ID") or "")
    aid = str(env.get("AGY_CONTEXT_EXECUTION_ID") or "")
    sid = str(env.get("OPENCODE_SESSION_ID") or "")
    candidates: dict[str, str] = {}
    for iid in (eid, aid, sid):
        try:
            ref = session_ids.parse_session_id(iid, allow_subagent=False, min_opencode_len=1)
        except ValueError:
            continue
        candidates[ref.backend] = ref.canonical_id
    if not candidates:
        return None
    if len(candidates) > 1:
        from oc_doorbell import nearest_runtime
        rt = nearest_runtime(env)
        if rt in candidates:
            return candidates[rt]
    return candidates.get("claude") or candidates.get("antigravity") or candidates.get("opencode")


def conductor_launcher(args) -> str:
    """The launch stamp's `launcher` for this Conductor (contract [ap:CLOD2S] §1b): a self-resume, a resume, a quick
    program's first Conductor (oc_quick's `--seeded --quick` child), else a fresh oc_launch."""
    if getattr(args, "self_resume", False):
        return "oc_launch.self_resume"
    if getattr(args, "resume", False):
        return "oc_launch.resume"
    if getattr(args, "quick", False):
        return "oc_quick"
    return "oc_launch"


def conductor_stamp(program: str, launcher: str) -> dict:
    """A Conductor's launch stamp: row CONDUCTOR (default), leg 1, no socket; one ⚠️ line for a stamp problem."""
    import oc_stamp
    stamp, warnings = oc_stamp.launch_stamp(launcher=launcher, row="CONDUCTOR", row_by="default", program=program)
    if line := oc_stamp.warning_line(warnings, "launch stamp"):
        print(line, flush=True)
    return stamp


def ignition_stamp() -> dict:
    """The ignition's send stamp (contract §1c): kind launch, leg 1, sent by the caller's own session
    (Room.me, one index read; a terminal is `terminal`); one ⚠️ line for a stamp problem, never a refusal."""
    import oc_stamp
    try:
        from engine.room import Room
        room = Room.open()
        try:
            data = room.me(index_only=True).get("data") or {}
        finally:
            room.store.close()
        role = str(data.get("role") or "")
        manager = role in ("manager", "primary")
        sender, sender_kind = oc_stamp.sender_of({
            "conversation": data.get("session"),
            "kind": "manager" if manager else role,
            "manager": manager,
        })
    except Exception:  # noqa: BLE001 — who sent it is telemetry; it never stops an ignition
        sender, sender_kind = "terminal", "unknown"
    stamp, warnings = oc_stamp.send_stamp(kind="launch", sender=sender, sender_kind=sender_kind, leg=1)
    if line := oc_stamp.warning_line(warnings, "send stamp"):
        print(line, flush=True)
    return stamp


def claude_conductor_labels(*, title: str, program: str, n: int, entry_action: str, quick: bool, choice: dict,
                            composed: dict, launcher: str = "oc_launch") -> dict:
    """The immutable host labels of a Claude Conductor (the OpenCode session's title and metadata, in one place),
    `launched_by` and the launch stamp (row CONDUCTOR, `launcher`) included: its relationships in the host's spelling
    (engine.meta.vocab: its own number as registry_n beside program_core)."""
    from claude_headless.seat_prompt import drift_label
    from engine.meta import vocab
    labels, _ = vocab.claude(conductor_start(program, n, quick, launcher),
                             title=title, entry_action=entry_action, model_ref=choice["model_ref"],
                             variant=choice["effort"], composer=composed["kind"],
                             prompt_sha256=composed["prompt_sha256"][:16],
                             prompt_drift=drift_label(composed) or None)   # a doctrine drift's skipped overrides
    return labels


def agy_conductor_labels(*, title: str, program: str, n: int, entry_action: str, quick: bool, choice: dict,
                         composed: dict, launcher: str = "oc_launch") -> tuple[dict, dict]:
    """The immutable host labels and provenance of an Antigravity Conductor (MOU3W0 launch-label contract):
    keeps host role='worker', NEVER writes labels['kind'] (other readers key on seat/helper), and marks
    standing_role='conductor' + result_required='false' alongside program_core, registry_n and the launch stamp."""
    from claude_headless.seat_prompt import drift_label
    from engine.meta import vocab
    labels, provenance = vocab.antigravity(
        conductor_start(program, n, quick, launcher),
        title=title,
        standing_role="conductor",
        result_required="false",
        entry_action=entry_action,
        model_ref=choice["model_ref"],
        variant=choice["effort"],
        composer=composed["kind"],
        prompt_sha256=composed["prompt_sha256"][:16],
        prompt_drift=drift_label(composed) or None,
    )
    labels.pop("kind", None)   # MOU3W0 launch-label contract: never reuse `kind` for a Conductor
    return labels, provenance


def conductor_start(program: str, n: int, quick: bool, launcher: str):
    """Where a Conductor stands (engine.meta.vocab.Start): its program, its own registry number, its Manager Session,
    the session that launched it, whether its program was launched quick, and its launch stamp. No socket, no line: a
    Conductor serves the whole program."""
    from engine.meta import vocab
    return vocab.Start("conductor", conductor_stamp(program, launcher), program=program, conductor=(None, int(n)),
                       manager_session=primary_manager_session() or "?", launched_by=launched_by(),
                       quick_program=bool(quick))


def conductor_like(kind, role=None, standing_role=None) -> bool:
    """Whether a session carrying a Conductor's title prefix counts as that Conductor for the one-session-per-row check:
    labelled `conductor` (kind, host role, or Antigravity standing_role), or unlabelled (old Conductors carry no kind).
    A seat, worker, helper or warm fork never does: oc_quick's pre-Conductor worker carries `[ap:CORE]-001` before its
    Conductor launches."""
    from engine.meta.rules import is_conductor_session
    return is_conductor_session({"agent": "conductor", "role": role,
                                 "backend": "antigravity" if standing_role else "opencode",
                                 "metadata": {"kind": kind, "standing_role": standing_role}})


def opencode_conductor_metadata(*, program: str, n: int, quick: bool, target: float | None,
                                launcher: str = "oc_launch") -> dict:
    """An OpenCode Conductor's session metadata, mirroring a Claude Conductor's labels, so readers (the pane's program
    tree) place it by label rather than by its title prefix: kind, program, number, Manager Session, launched_by (+
    context target), and the launch stamp, in OpenCode's spelling (engine.meta.vocab: every relationship key)."""
    from engine.meta import vocab
    return vocab.opencode(conductor_start(program, n, quick, launcher), context_target=target)


# @beacon[
#   id=oc-launch@self_resume_predecessor,
#   slice_labels=opc-basic,opc-engine,opc-room-api,
#   kind=ast,
#   comment=Resolve the self-resume predecessor from the seats_tenures authority: the program's open tenure row matched through Meta's stored holder evidence, exactly by (session, number) in the tenures read. Refuses with nothing written when no open holder exists or its stored lifecycle is unknown; no live host read and no oc_agy.state liveness fallback.,
# ]
async def self_resume_predecessor(program: str, rows: list[dict]) -> dict:
    """The tenure row of the Conductor a self-resume replaces: the program's open holder matched by
    ``(session, number)`` in ``rows``. Refuses, nothing written, when there is no holder or its lifecycle is unknown."""
    import sqlite3
    import oc_meta
    from engine.meta.rules import ConductorUnknown, program_handle
    from engine.store import StoreError

    handle = program_handle(program) or str(program or "").strip()

    def _ask_holder():
        from engine.room import Room
        try:
            room = Room.open()
        except (StoreError, sqlite3.Error, OSError) as exc:
            raise ConductorUnknown(f"{program}: {exc}") from exc
        try:
            answer = room.holder(f"program:{handle}", index_only=True)
        except (StoreError, sqlite3.Error, OSError) as exc:
            raise ConductorUnknown(f"{program}: {exc}") from exc
        finally:
            room.store.close()
        return oc_meta._room_holder_verdict(answer, program), answer

    try:
        holder, answer = await asyncio.to_thread(_ask_holder)
    except ConductorUnknown as exc:
        raise SystemExit(
            f"--self-resume: no live predecessor to resume from ({exc}); nothing written"
        ) from None
    if holder is None:
        why = (
            (answer.get("data") or {}).get("reason")
            or (answer.get("error") or {}).get("message")
            or f"no live holder for {program}"
        )
        raise SystemExit(
            f"--self-resume: no live predecessor to resume from ({why}); nothing written"
        )
    sid, number = holder
    for row in rows:
        if row_session_id(row) != sid:
            continue
        if number and int(row.get("number") or 0) != number:
            continue
        return row
    raise SystemExit(
        f"--self-resume: no live predecessor to resume from (holder -{number:03d} {sid} is not in this read of the "
        f"registry); nothing written"
    )


# ----------------------------------------------------------------------------- main


# @beacon[
#   id=auto-beacon@run-jt7f,
#   role=run,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Seat any Conductor backend (OpenCode, Claude Code, or Antigravity) with registry recovery, verified binding and existing admission; --seeded accepts only quick or job roots created by oc.sh quick, which owns their star and card. After binding ensure the full overlay, carry queue words and retarget any live handoff baton at the new Conductor (never blocking the launch); only external resumes stamp the card and lift resume holds unless keep-hold. Print a concise launch receipt on live runs (and compact plan preview on --dry-run) without echoing authority prose, divider bars or YAML rows; preserve failure recovery, archived-row notices, inbox wakes, optional handoff facts and Switchboard digest; under --json emit one trailing Contract C receipt on every controlled return path.,
# ]
async def run(args: argparse.Namespace) -> int:
    """Reserve/adopt, verify, ignite and bind, then move the handed-off row.
    Full history preserves numbering and liveness. Old stopped rows leave before
    the successor starts reading; the predecessor leaves only after a verified
    bind. Kimi admission excludes the replaced predecessor, stays held through
    binding and never treats unknown count evidence as a refusal. Dan's model ruling checks the resolved successor
    before any registry write, never modifying its running predecessor.
    A bound launch ensures the full overlay entry and carries explicit queue words;
    only an external resume advances the card's resumed_at and lifts a resume-released
    hold. A self-resume handoff does neither, including for a halted or done card.
    A --handoff-facts-file appends one factual Handoff facts block after the fixed
    ignition in the same first message; omitted, the ignition's bytes are unchanged.
    A seeded launch accepts only oc.sh quick's quick or job seed, before any write; this command creates no birth card
    or star. Resume and self-resume retain their existing admission. A Conductor caller must still hold the program
    before the reserve (so a self-resume checks the old seat before its successor binds), and every bound launch seeds
    the program's allocator policy row once through the alloc module's sole writer, and points a live handoff baton
    at the new Conductor, a store failure never failing the bound launch."""
    want_json = bool(getattr(args, "json", False))
    rec: dict = {"agent": CONDUCTOR_AGENT}
    try:
        rc = await _run_launch(args, rec)
    except SystemExit as exc:
        if not want_json:
            raise
        code = exc.code
        if isinstance(code, str):
            print(code, file=sys.stderr, flush=True)
            rc, msg = 1, code
        elif isinstance(code, int):
            rc, msg = code, "" if code == 0 else f"exit {code}"
        else:
            rc, msg = (0, "") if code is None else (1, str(code))
        outcome = rec.pop("outcome", None) or (
            "ok" if rc == 0 else ("unknown" if rc == oc_backend.EXIT_UNKNOWN else "failed")
        )
        err = rec.pop("error", None)
        if rc != 0 and err is None:
            err = oc_receipt.make_error("operation_failed", msg)
        oc_receipt.emit_receipt(outcome, error=err, **rec)
        return rc
    if want_json:
        outcome = rec.pop("outcome", None) or (
            "ok" if rc == 0 else ("unknown" if rc == oc_backend.EXIT_UNKNOWN else "failed")
        )
        err = rec.pop("error", None)
        if rc != 0 and err is None:
            err = oc_receipt.make_error("operation_failed", f"exit {rc}")
        oc_receipt.emit_receipt(outcome, error=err, **rec)
    return rc


# @beacon[
#   id=oc-launch@seed_allocator_policy,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Create a launched program's initial alloc_program_policy row once through the alloc module's sole writer: state active, no closed family, source seed and the caller's own session (or operator) as updated_by. An existing policy is never overwritten, and an unreadable engine is one warning, never a failed or half-written launch.,
# ]
def seed_allocator_policy(program: str) -> None:
    """Seed `alloc_program_policy` once per program; an existing policy always wins, and a failure never unsets the bind."""
    try:
        from engine.alloc import Allocator, read_policy
        from engine.store import Store
        store = Store.open()
        try:
            if read_policy(store, program) is not None:
                return
            Allocator(store).set_policy(program, state="active", closed_families=[], source="seed",
                                        updated_by=launched_by() or "operator")
        finally:
            store.close()
    except Exception as error:  # noqa: BLE001 — the Conductor is already bound; the policy row is bookkeeping
        print(f"⚠️ {program}: the allocator policy row was not seeded "
              f"({' '.join(str(error).split())[:160]}); the launch stands", file=sys.stderr)


def _retarget_handoff(program: str, successor_n: int, *, store=None) -> dict | None:
    """Point a live handoff baton at the Conductor just bound; a pre-cutover, absent or unreadable engine never blocks
    the bound launch (the baton pointer is bookkeeping; the handed-over row, ignition and bind already stand)."""
    try:
        from engine.prog.bookkeeping import Bookkeeping
        from engine.store import Store
        opened = store is None
        store = Store.open() if opened else store
        try:
            return Bookkeeping(store).retarget_handoff(program, successor_n=successor_n)
        finally:
            if opened:
                store.close()
    except Exception as error:  # noqa: BLE001 — the Conductor is already bound; the baton pointer is bookkeeping
        print(f"⚠️ {program}: the handoff baton was not retargeted "
              f"({' '.join(str(error).split())[:160]}); the launch stands", file=sys.stderr)
        return None


def _birth_sensitivity() -> str:
    """company_restricted when the no-Chinese rule is requested; else standard (a birth with no parent program)."""
    try:
        import oc_view_research
        return "company_restricted" if oc_view_research.no_chinese_requested() else "standard"
    except Exception:  # noqa: BLE001 — an unreadable decision seeds standard; every reader stays fail-closed
        return "standard"


# @beacon[
#   id=oc-launch@seed_program_birth,
#   slice_labels=opc-program-core,opc-room-api,
#   kind=ast,
#   comment=W6-Engine-Typed synchronous birth seed for a launched or adopted root: durable meta_program_truth (kind, root_id and sensitivity, never downgrading an existing restriction) plus the typed policy authority prog_records(kind='program_config') resolved by policy.resolve_policy_docs; an unreadable engine is one warning on stderr, never a failed launch and never a bind unsaid.,
# ]
def seed_program_birth(program: str, *, kind: str | None = None, root_note: str | None = None,
                       sensitivity_class: str | None = None, root_id: str | None = None) -> None:
    """Seed this root's typed birth now (SQLite only; no Workflowy write); a failure never unsets the bind."""
    try:
        from engine.meta import Meta, policy as meta_policy
        from engine.prog import ProgRecords
        from engine.store import Store
        store = Store.open()
        try:
            ProgRecords.ensure(store)
            if kind is not None and root_note is not None:
                resolved = meta_policy.resolve_policy_docs(program_handle=program, root_note=root_note,
                                                           kind_hint=kind)
                if resolved.get("policy_coverage") == "ok" and isinstance(resolved.get("policy"), dict):
                    ProgRecords(store).set_program_config(
                        program, kind=resolved.get("kind") or kind,
                        stage_config_handle=resolved.get("stage_config_handle"),
                        policy_source=resolved.get("policy_source") or "quick_policy",
                        policy=resolved["policy"],
                        superseded_root_policy=int(bool(resolved.get("superseded_root_policy"))))
            fields = {key: value for key, value in (("kind", kind), ("sensitivity_class", sensitivity_class),
                                                    ("root_id", root_id)) if value is not None}
            Meta(store).set_program_meta(program, **fields)
        finally:
            store.close()
    except Exception as error:  # noqa: BLE001 — the Conductor is already bound; the typed birth is bookkeeping
        print(f"⚠️ {program}: the typed program birth was not seeded "
              f"({' '.join(str(error).split())[:160]}); the launch stands", file=sys.stderr)


# @beacon[
#   id=oc-launch@_run_launch,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Reserve or adopt a Conductor row and verify native identity before ignition and binding. Compute the number strictly as seats_tenures MAX+1 (a legacy mirror reservation is adopted only at that exact number) and read the program's kind and policy from Room (never a root-note quick_policy); a Conductor caller is fenced against its bound program before reserve or bind, and Room.active_conductor_blocker(fresh=True) refuses while retired tenures only drain. After ignition commit the successor tenure in SQLite at that explicit number with the shared four-list handover notice, rewrite the root's bounded two-row mirror, then seed allocator policy once and either strip a superseded root policy stub through oc_policy or seed a new root's policy. After successor bind retire predecessor OpenCode shells excluding calling ancestry and admit handover close for every backend, recording best-effort retirement evidence in receipt tools without invalidating the bound receipt.,
# ]
async def _run_launch(args: argparse.Namespace, rec: dict) -> int:
    program = args.program
    handoff_incomplete = False
    core = ap_core(program)
    if not core:
        raise SystemExit(f"program handle must carry an AP-ID like [ap:XXXXXX] (got '{program}')")
    if not getattr(args, "dry_run", False):
        require_conductor_hold()   # The caller's bound program, before any new-root reserve or successor bind.
    rec["root"] = f"[ap:{core.upper()}]"
    if args.self_resume:
        args.resume = True  # a self-resume is always a resume
    if not (args.seeded or args.resume):
        raise SystemExit("one of --seeded | --resume | --self-resume is required")
    if not args.self_resume and not args.authority:
        raise SystemExit("--authority is required (omit it only with --self-resume, which inherits the predecessor row's)")
    if not args.self_resume and not args.model:
        raise SystemExit("--model is required (omit it only with --self-resume, which reuses the predecessor's recorded model)")
    briefs: list[str] = args.brief or []
    entry_action = "resume" if args.resume else "seeded"

    # ---- OpenCode reachable first: an OpenCode launch that cannot create must not reserve a row. A Claude Conductor
    # does not need OpenCode: it goes ahead with a warning once the backend is known (below), unless an OpenCode-bound
    # registry row might still be running (the one-active rule cannot be checked without OpenCode).
    oc_down = None
    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001
        oc_down, sessions = str(e)[:200] or type(e).__name__, []
    by_id = sessions_by_id(sessions)
    status_ok, status = oc_status() if oc_down is None else (False, {})

    # ---- 1. read the root LIVE; NNN = max+1
    async with contextlib.AsyncExitStack() as lifetime, contextlib.AsyncExitStack() as reading:
        # The reading session: closed before the Conductor is created, so no Workflowy connection is held across the
        # create-and-ignite wait; the bind opens its own (bind_row).
        wf = await reading.enter_async_context(Workflowy())
        root_name, root_note = await wf.read_note(program)
        iface = (extract_yaml_block(root_note, "program_interface") or {}).get("program_interface")
        try:
            # seats_tenures is the one registry: read it through Room, never the root note or an archive.
            rows = await asyncio.to_thread(tenures_for_launch, program)
        except Exception as error:  # noqa: BLE001 — an unreadable tenure authority stops the launch, never falls back
            raise SystemExit(f"{program}: the seats_tenures registry is unreadable "
                             f"({transport_problem(error)}); nothing written") from None
        seed = (iface or {}).get("seed")
        if args.seeded and (not isinstance(seed, dict) or seed.get("kind") not in ("quick", "job")):
            raise SystemExit(f"{program}: --seeded starts a program oc.sh quick created; a full program starts with "
                             "oc.sh quick --full; nothing written")
        if iface is None:
            raise SystemExit(f"{program}: root note has no program_interface block — not a seeded program root")
        # A QUICK PROGRAM root ([ap:XUWU84]) gets the quick ignition whenever this script launches it: first session,
        # resume or self-resume alike. --quick only asserts that the root is one. Room is the one authority for the
        # program's kind and policy (W1-F3): no root-note `quick_policy` read remains.
        def read_program_policy() -> tuple[dict, dict]:
            from engine.room import Room
            room = Room.open()
            try:
                return room.policy(program), room.program(program)
            finally:
                room.store.close()
        try:
            pol_ans, prog_ans = await asyncio.to_thread(read_program_policy)
        except Exception as error:  # noqa: BLE001 — an unreadable Room leaves the kind unknown, never a guess
            pol_ans, prog_ans = {}, {"error": {"code": "unknown_coverage", "message": str(error)}}
        pdata = (pol_ans.get("data") or {}) if isinstance(pol_ans, dict) else {}
        prog_data = (prog_ans.get("data") or {}) if isinstance(prog_ans, dict) else {}
        # W6-Engine-Typed WO-6: the durable root id for this root's birth seed, best effort while this Workflowy
        # session is still open (a mock daemon without node.resolve leaves it None and never breaks the launch).
        root_uuid = prog_data.get("root_id") or None
        if not root_uuid and args.seeded:
            try:
                raw = await wf.call("node", "resolve", {"node_handle": program})
                reply = json.loads(raw) if isinstance(raw, str) else (raw or {})
                if isinstance(reply, dict):
                    found = reply.get("uuid") or next(
                        (row.get("uuid") for key in ("matches", "candidates", "results")
                         for row in (reply.get(key) or []) if isinstance(row, dict)), None)
                    root_uuid = str(found) if found else None
            except Exception:  # noqa: BLE001 — an identity read is bookkeeping, never a launch precondition
                root_uuid = None
        prog_kind = pdata.get("kind") or prog_data.get("kind")
        is_quick = (pdata.get("kind") == "quick") or (prog_data.get("kind") == "quick")
        pol_dict = pdata.get("policy") if isinstance(pdata.get("policy"), dict) else {}
        if args.quick and not is_quick:
            raise SystemExit(f"--quick: {program} is not a quick program (Room kind={prog_kind or 'unknown'})")
        quick_job = (str(pol_dict.get("job") or "").strip() or None) if is_quick else None
        # A resume of a program sealed NOW refuses before anything is written; the seal's state decides, never the
        # pointer's presence (a reopened program keeps its pointer and always resumes). Unknown warns and proceeds.
        if args.resume:
            try:
                seal_state, seal_why = await sealed_now(core.upper(), root_note, wf.read_note)
            except Exception as e:  # noqa: BLE001
                seal_state, seal_why = "unknown", f"the seal state could not be read ({str(e)[:120]})"
            if seal_state == "sealed":
                raise SystemExit(f"{program}: the program is sealed ({seal_why}); Unseal it first (the Manager App's "
                                 f"🔓 Unseal, or `oc.sh seal [ap:{core.upper()}] --reopen`); nothing written")
            if seal_state == "unknown":
                print(f"⚠️ seal state unknown: {seal_why}; resuming anyway")
        numbers = [int(r.get("number") or 0) for r in rows]
        expected_next = (max(numbers) + 1 if numbers else 1)
        # A legacy mirror reservation is the one kind a fresh launch may still adopt: the authority holds only bound
        # rows, so a reservation lives in the root's raw mirror, never in seats_tenures (W4-A: the SQLite bind is the
        # reservation). Read it here, before the backend pre-checks that ask whether an earlier attempt's Conductor
        # for that number exists.
        mirror_rows = [r for r in (((iface or {}).get("sessions") or [])) if isinstance(r, dict)]
        mirror_reservations = [r for r in mirror_rows if is_reservation(r)]
        reservations = [r for r in rows if is_reservation(r)] or mirror_reservations
        candidate_n = expected_next
        # The open tenure this launch hands over from (its number is the SQLite compare-and-set expectation);
        # None for a fresh program.
        current = next((r for r in rows if str(r.get("tenure_state") or "").strip().lower() == "open"), None)
        current_number = int(current.get("number") or 0) if current else 0
        current_session = current.get("session") if current else None
        # ---- SELF-RESUME ([ap:O3EZZY], Manager-Session-031): the caller IS the running conductor of this program,
        # seating its own successor at the context threshold. "Me" = the program's Conductor as Meta answers it now
        # (self_resume_predecessor: the newest bound registry row, if its session is live; never an older row, and
        # UNKNOWN while its backend cannot be read: R9 as amended, [ap:S0QDQS]). My own session is
        # allowed to be busy (I am running this command inside my turn); any OTHER busy row still refuses, except a
        # stopped Claude predecessor whose own turn is closed and whose only work is background tasks. Authority,
        # briefs and model default to my row's when omitted; my row is marked stopped/handed-off after the bind.
        # Every binding is read through oc_binding.row_binding (decision D4): `opencode_session_id` (OpenCode) or the
        # additive `execution: {backend: claude, id: cc-…}` (a Claude Code Conductor). An unreadable one is OUT OF SYNC.
        invalid = [r for r in (*rows, *mirror_rows) if row_backend(r) == "invalid"]
        if invalid:
            for r in invalid:
                print(f"❌ registry row -{int(r.get('number') or 0):03d} has an unreadable binding: "
                      f"execution={r.get('execution')!r} opencode_session_id={r.get('opencode_session_id')!r}")
            raise SystemExit("a registry binding no script can read — the registry is OUT OF SYNC; settle it by hand; "
                             "nothing written")
        me: dict | None = None
        me_record: dict | None = None   # a Claude or Antigravity predecessor's host record (model and target fall back to it)
        if args.self_resume:
            bound = [r for r in rows if row_binding(r)]
            if not bound:
                raise SystemExit("--self-resume: no registry row has a bound session id — there is no predecessor to resume from")
            me = await self_resume_predecessor(program, rows)
            rec["predecessor"] = {"row": int(me.get("number") or 0), "session": row_session_id(me)}
            if row_backend(me) == "claude":
                try:
                    me_record = oc_claude.status(row_session_id(me))["record"]
                except oc_backend.SeatError as e:
                    print(f"(note: the predecessor's Claude record is unreadable: {str(e).splitlines()[0][:160]})")
            elif row_backend(me) == "antigravity":
                try:
                    import oc_agy
                    me_record = oc_agy.state(oc_agy.connect(wait=False), row_session_id(me))
                except (oc_backend.SeatError, OSError) as e:
                    print(f"(note: the predecessor's Antigravity record is unreadable: {str(e).splitlines()[0][:160]})")
            if not args.authority:
                args.authority = (me.get("authority") or "").strip() or None
                if not args.authority:
                    raise SystemExit("--self-resume: predecessor row carries no authority — pass --authority")
            if not briefs:
                mb = me.get("briefs")
                briefs = [mb] if isinstance(mb, str) and mb else [b for b in (mb or []) if b]
            if not args.model:
                execution = me.get("execution") or {}
                found = ((execution["model"], execution.get("variant")) if execution.get("model") else
                         model_from_binding(binding_line(root_note, int(me.get("number") or 0))))
                if not found and me_record and me_record.get("requested_model"):
                    found = (f"anthropic/{me_record['requested_model']}", me_record.get("requested_effort"))
                if not found and row_backend(me) == "antigravity" and me_record and me_record.get("model"):
                    found = (f"antigravity/{me_record['model']}", me_record.get("effort"))
                if not found:
                    raise SystemExit("--self-resume: could not read the predecessor's model from its registry row comment — pass --model (and --variant)")
                args.model = found[0]
                if not args.variant and found[1]:
                    args.variant = found[1]
            if args.target is None:   # a target set for the predecessor travels to its successor
                if row_backend(me) in ("claude", "antigravity"):
                    t_me = (me_record or {}).get("context_target")
                else:
                    c_me, s_me = oc_request("GET", f"/api/session/{row_session_id(me)}")
                    t_me = ((s_me or {}).get("metadata") or {}).get("context_target") if c_me == 200 and isinstance(s_me, dict) else None
                try:
                    args.target = float(t_me) if t_me not in (None, "") else None
                except (TypeError, ValueError):
                    args.target = None
        if args.target is not None and not 0 < args.target <= 1:
            raise SystemExit(f"❌ --target {args.target}: a fraction of the window, above 0 and at most 1 (e.g. 0.40)")
        # ---- the backend (decision D1): anthropic/* → Claude Code on Max; antigravity/* → Antigravity; else → OpenCode
        try:
            backend = oc_backend.backend_for(args.model) if "/" in args.model else "opencode"
        except oc_backend.SeatError as e:
            code = oc_backend.report(e, sys.stdout)
            rec["outcome"] = "unknown" if (e.lost or code == oc_backend.EXIT_UNKNOWN) else "failed"
            rec["error"] = oc_receipt.make_error(e)
            raise SystemExit(code) from None
        choice = composed = host = agy_host = None
        records: dict | None = None
        agy_recs: dict | None = None
        earlier, earlier_problems = None, []   # this reservation's Conductor, started by an earlier attempt (adopted)
        if backend == "claude":
            # Everything a Claude launch needs is checked BEFORE a row is reserved: the level, the composed prompt
            # (doctrine drift warns loudly and goes ahead), a usable host and the Max quota guard (a dry run reports
            # a refusal instead).
            from claude_headless.seat_prompt import compose_conductor_prompt
            try:
                choice = oc_backend.claude_launch_choice(model=args.model, variant=args.variant)
                try:
                    composed = compose_conductor_prompt()
                except ValueError as e:
                    raise oc_backend.SeatError(f"❌ {e}") from None
                host, records, _ = claude_records(None, required=True, ids=[row_session_id(r) for r in rows if row_backend(r) == "claude"], program=program)
                earlier, earlier_problems = earlier_conductor(records, program=program, n=candidate_n,
                                                              model_id=choice["model"], variant=choice["effort"])
                try:
                    if earlier is None or earlier_problems:   # binding an earlier attempt's Conductor launches nothing
                        oc_backend.quota_guard(host, role="conductor",   # an older host reuses its one read of every record
                                              **({} if oc_backend.asks_questions(host) else {"records": list(records.values())}))
                except oc_backend.SeatError as e:
                    if not args.dry_run:
                        raise
                    print(f"⚠️  pending: a real launch would refuse now: {e}")
            except oc_backend.SeatError as e:
                code = oc_backend.report(e, sys.stdout)
                rec["outcome"] = "unknown" if (e.lost or code == oc_backend.EXIT_UNKNOWN) else "failed"
                rec["error"] = oc_receipt.make_error(e)
                raise SystemExit(code) from None
            oc_backend.composition_warnings(composed)
            provider, model_id = "anthropic", choice["model"]
            args.variant = choice["effort"]
        elif backend == "antigravity":
            # Everything an Antigravity Conductor launch needs is checked BEFORE a row is reserved: model/effort pair
            # via agy_launch_choice, the Antigravity Conductor prompt composer, and the Antigravity host capability.
            from claude_headless.seat_prompt import compose_agy_conductor_prompt
            try:
                choice = oc_backend.agy_launch_choice(args.model, args.variant)
                try:
                    composed = compose_agy_conductor_prompt()
                except ValueError as e:
                    raise oc_backend.SeatError(f"❌ {e}") from None
                agy_host, agy_recs, _ = agy_records(
                    None, required=True,
                    ids=[row_session_id(r) for r in rows if row_backend(r) == "antigravity"],
                    program=program,
                )
                earlier, earlier_problems = earlier_conductor(
                    agy_recs, program=program, n=candidate_n,
                    model_id=choice["model"], variant=choice["effort"], backend="antigravity",
                )
            except oc_backend.SeatError as e:
                code = oc_backend.report(e, sys.stdout)
                rec["outcome"] = "unknown" if (e.lost or code == oc_backend.EXIT_UNKNOWN) else "failed"
                rec["error"] = oc_receipt.make_error(e)
                raise SystemExit(code) from None
            oc_backend.composition_warnings(composed)
            provider, model_id = "antigravity", choice["model"]
            args.variant = choice["effort"]
        else:
            provider, model_id = parse_model(args.model)
        gpt62_launch_guard.check_launch(
            {"providerID": provider, "id": model_id, **({"variant": args.variant} if args.variant else {})},
            allow_gpt62=getattr(args, "allow_gpt62", False))
        if oc_down and backend not in ("claude", "antigravity"):
            raise SystemExit(f"OpenCode unavailable: {oc_down}")
        if oc_down:
            who_backend = "a Claude" if backend == "claude" else "an Antigravity"
            print(f"⚠️  OpenCode is unavailable ({oc_down}): {who_backend} Conductor does not need it, so the launch goes "
                  "ahead; OpenCode sessions are not glanced at (an OpenCode-bound registry row still refuses below)")
        if backend not in ("claude", "antigravity") and not args.variant:
            print("⚠️  no --variant: this conductor gets NO thinking level, so the provider's default applies (a silent "
                  "choice, like a default model). Name one (low|medium|high|xhigh|max) unless that is obviously fine.")
        # A Claude-bound or Antigravity-bound row needs its host to say whether its Conductor may still run.
        host_problem = None
        if records is None and any(row_backend(r) == "claude" for r in rows):
            host, records, host_problem = claude_records(None, required=False, ids=[row_session_id(r) for r in rows if row_backend(r) == "claude"], program=program)
        agy_host_problem = None
        if agy_recs is None and any(row_backend(r) == "antigravity" for r in rows):
            import oc_agy
            agy_hint = host if (host is not None and oc_agy.supported(host)) else None
            agy_host, agy_recs, agy_host_problem = agy_records(
                agy_hint, required=False,
                ids=[row_session_id(r) for r in rows if row_backend(r) == "antigravity"],
                program=program,
            )
        # ---- ONE-WRITER RULE ([ap:9R7T6U], Manager-Session-031): seats_tenures is the one registry, so a fresh
        # launch no longer reserves a Workflowy row: the SQLite bind below is the reservation. A legacy mirror row
        # with NO binding of either kind AND state `registered` is still adopted — same number, no second row — when
        # it carries the next number. Two reservations, or one off the allocated number, is OUT OF SYNC → refuse.
        unbound = [r for r in mirror_rows if is_reservation(r)]
        adopt: dict | None = None
        if len(unbound) > 1:
            for r in unbound:
                print(f"❌ registry row -{int(r.get('number') or 0):03d} is a reservation (no session bound, state: registered)")
            raise SystemExit("more than one reservation — the registry is OUT OF SYNC; settle it by hand; nothing written")
        if unbound:
            r = unbound[0]
            rn = int(r.get("number") or 0)
            if rn != candidate_n:
                raise SystemExit(f"row -{rn:03d} is a legacy mirror reservation but the seats_tenures authority "
                                 f"allocates -{candidate_n:03d} — settle it by hand; nothing written")
            row_action = (r.get("entry_action") or "").strip()
            if row_action and row_action != entry_action:
                raise SystemExit(f"row -{rn:03d} was reserved as entry_action: {row_action}, but you asked for --{entry_action} — "
                                 "fix the row or the flag; nothing written")
            row_briefs = r.get("briefs")
            if isinstance(row_briefs, str):
                row_briefs = [row_briefs]
            row_briefs = [b for b in (row_briefs or []) if b]
            if briefs and row_briefs and sorted(briefs) != sorted(row_briefs):
                raise SystemExit(f"row -{rn:03d} names briefs {row_briefs} but --brief gave {briefs} — they must agree; nothing written")
            if not briefs:
                briefs = row_briefs
            row_auth = (r.get("authority") or "").strip()
            if row_auth and row_auth != args.authority:
                raise SystemExit(f"row -{rn:03d} carries authority {row_auth!r} but --authority gave {args.authority!r} — they must agree; nothing written")
            adopt = r
        n = int(adopt.get("number") or 0) if adopt else candidate_n
        rec["row"] = int(n)
        title_prefix = f"[ap:{core}]-{n:03d}"
        short = args.name or program_short_name(root_name, program)
        title = f"{title_prefix} · {short}"

        clash = [s for s in sessions if conductor_matches_row(s, program=program, n=n, claude=False)]
        if clash:
            for s in clash:
                print(f"❌ a top-level OpenCode session already carries {title_prefix}: {s['id']}  '{s.get('title')}'")
            raise SystemExit("registry and server are OUT OF SYNC — settle it with Dan before launching; nothing written")
        if records is None and backend != "claude" and host_problem is None:
            host, records, host_problem = claude_records(host, required=False,   # the label check covers the host too
                                                             ids=[row_session_id(r) for r in rows if row_backend(r) == "claude"], program=program)
        if agy_recs is None and backend != "antigravity" and agy_host_problem is None and host is not None:
            import oc_agy
            if oc_agy.supported(host):
                agy_host, agy_recs, agy_host_problem = agy_records(host, required=False, ids=[], program=program)
        cc_clash = [r for r in (records or {}).values()   # a start dead before any input is no clash (dead_before_input)
                    if conductor_matches_row(r, program=program, n=n, claude=True) and not dead_before_input(r)]
        agy_clash = [r for r in (agy_recs or {}).values()   # a start dead before any input is no clash (agy_dead_before_input)
                     if conductor_matches_row(r, program=program, n=n, antigravity=True)
                     and not agy_dead_before_input(r)]
        # An earlier attempt created and ignited this reservation's Conductor but never bound it — with or without a
        # legacy root reservation — bind it (ADOPT), never a second one. One the re-run cannot bind (another model or
        # level, never ignited …) is OUT OF SYNC, whichever host session the clash check then names.
        adopting: dict | None = None
        if n == candidate_n and (earlier is not None or earlier_problems):
            host_label = "the Antigravity host" if backend == "antigravity" else "the Claude host"
            if earlier is not None and not earlier_problems:
                adopting = earlier
                if backend == "antigravity":
                    agy_clash = [r for r in agy_clash if r.get("execution_id") != earlier.get("execution_id")]
                else:
                    cc_clash = [r for r in cc_clash if r.get("execution_id") != earlier.get("execution_id")]
            elif adopt is not None:
                print(f"❌ {(earlier or {}).get('execution_id') or host_label}: labelled as row -{n:03d}'s "
                      f"Conductor, and a re-run cannot bind it: {'; '.join(earlier_problems)}")
                raise SystemExit(f"registry and {host_label} are OUT OF SYNC — settle it with Dan before launching; "
                                 "nothing written")
            else:
                print(f"❌ {(earlier or {}).get('execution_id') or host_label}: labelled as row -{n:03d}'s "
                      f"Conductor, and a re-run cannot bind it: {'; '.join(earlier_problems)}")
                if not (cc_clash or agy_clash):
                    raise SystemExit(f"registry and {host_label} are OUT OF SYNC — settle it with Dan before "
                                     "launching; nothing written")
        if cc_clash:
            for r in cc_clash:
                print(f"❌ a Claude Code session already carries {title_prefix}: {r.get('execution_id')}  "
                      f"'{(r.get('labels') or {}).get('title')}' (role {r.get('role')})")
            raise SystemExit("registry and the Claude host are OUT OF SYNC — settle it with Dan before launching; nothing written")
        if agy_clash:
            for r in agy_clash:
                print(f"❌ an Antigravity session already carries {title_prefix}: {r.get('execution_id')}  "
                      f"'{(r.get('labels') or {}).get('title')}' (role {r.get('role')})")
            raise SystemExit("registry and the Antigravity host are OUT OF SYNC — settle it with Dan before launching; nothing written")
        if records is None and host_problem and not any(row_backend(r) == "claude" for r in rows):
            print(f"(note: the Claude host did not answer, so its Conductor labels were not checked: {host_problem})")
        me_id = row_session_id(me) if me is not None else None
        # The one active-Conductor predicate (W1-F3 §6.2.2): retired tenures drain without blocking; an active or
        # unknown current holder refuses fail-closed. No backend-specific busy scan exists any more.
        def read_active_blocker() -> dict:
            # W4-A made seats_tenures the one tenure authority: the indexed answer decides whenever it is definitive,
            # and only an unknown index (no row, or silent coverage) falls back to the live registry read.
            from engine.room import Room
            room = Room.open()
            try:
                answer = room.active_conductor_blocker(program, caller_session=me_id, fresh=False, index_only=True)
                if (answer.get("data") or {}).get("blocked") is None:
                    answer = room.active_conductor_blocker(program, caller_session=me_id, fresh=True)
                return answer
            finally:
                room.store.close()
        try:
            blocker_ans = await asyncio.to_thread(read_active_blocker)
        except Exception as error:  # noqa: BLE001 — an unreadable guard refuses fail-closed, never guesses idle
            blocker_ans = {"ok": False, "data": {"blocked": None, "code": "unknown_coverage",
                                                 "reason": f"Room blocker could not be read: {error}",
                                                 "retired_draining": []}}
        bdata = (blocker_ans.get("data") or {}) if isinstance(blocker_ans, dict) else {}
        for draining in bdata.get("retired_draining") or ():
            print(f"ℹ️  retired conductor session {draining.get('session')} is still draining "
                  f"({draining.get('state')}/{draining.get('phase')}); retired tenure does not block")
        blocked = bdata.get("blocked")
        if blocked in (True, None) and not args.force:
            code = bdata.get("code") or "unknown_coverage"
            why = bdata.get("reason") or (blocker_ans.get("error") or {}).get("message") or code
            print(f"❌ active conductor blocker [{code}]: {why}")
            raise SystemExit("no second active conductor while the first may still be running ([ap:O2QNOF] §6) — "
                             "wait, or pass --force if you have confirmed it stopped; nothing written")

        predecessors = [r for r in rows if row_session_id(r)]
        replacing = (row_session_id(max(predecessors, key=lambda r: int(r.get("number") or 0)))
                     if args.resume and predecessors else None)
        lifetime.enter_context(oc_kimi_seats.launch_gate(
            args.model, variant=args.variant, exclude=[replacing] if replacing else [], dry_run=args.dry_run))

        _, row_indent, _existing = _sessions_block(root_note)

        if is_quick:
            if briefs:
                print(f"⚠️  a quick program's Conductor follows {QUICK_PAGE} and reads no brief: --brief {briefs} is not sent")
            ignition = compose_quick_ignition(program, quick_job, args.resume, n, args.human_present,
                                              args.model, args.variant)
        else:
            # Self-resume has already filled args.model / args.variant from the predecessor row
            # (model_from_binding) or the Claude host record; a normal launch already has --model / --variant.
            ignition = compose_ignition(program, args.resume, n, args.human_present, briefs,
                                        args.model, args.variant)
        ignition = conductor_handoff_facts.attach_handoff_facts(ignition, getattr(args, "handoff_facts_file", None))
        # The Switchboard's digest rides the new Conductor's first message (spec [ap:VXED27] §17, §22 item 3): a landing
        # held while nobody was here, under `While nobody was here:`; taken only once the send's receipt holds it.
        from engine.switchboard import digest
        ignition, take_digest = digest.attach("", ignition, program=program)
        model_ref: dict = {"providerID": provider, "id": model_id}
        if args.variant:
            model_ref["variant"] = args.variant
        create_body: dict = {"title": title, "agent": CONDUCTOR_AGENT, "model": model_ref}
        agy_provenance: dict | None = None
        if backend == "claude":
            labels = claude_conductor_labels(title=title, program=program, n=n, entry_action=entry_action,
                                             quick=is_quick, choice=choice, composed=composed,
                                             launcher=conductor_launcher(args))
        elif backend == "antigravity":
            labels, agy_provenance = agy_conductor_labels(title=title, program=program, n=n,
                                                          entry_action=entry_action, quick=is_quick,
                                                          choice=choice, composed=composed,
                                                          launcher=conductor_launcher(args))
        else:
            labels = None

        if args.dry_run:
            print(f"DRY RUN · LAUNCH · {title}")
            print(f"  program: {program} ({short}) · {entry_action} · "
                  + (f"ADOPTING reserved row -{n:03d} (unbound{'; hand-reserved at seeding' if is_quick else ''})"
                     if adopt else f"new row -{n:03d}")
                  + f" · model {provider}/{model_id}" + (f"#{args.variant}" if args.variant else "")
                  + f" · human_present={'true' if args.human_present else 'false'}")
            if backend == "claude":
                print(f"  backend: CLAUDE CODE on Max · role conductor"
                      + (f" · context target {args.target}" if args.target is not None else ""))
                print(f"  system prompt: {composed['kind']} composer · {composed['bytes']:,} bytes · sha256 "
                      f"{composed['prompt_sha256'][:16]} · sources " + ", ".join(Path(s['path']).name for s in composed['sources']))
                print(f"  labels: {json.dumps(labels, ensure_ascii=False)}")
            elif backend == "antigravity":
                print(f"  backend: ANTIGRAVITY · role worker (standing_role conductor, result_required false)"
                      + (f" · context target {args.target}" if args.target is not None else ""))
                print(f"  system prompt: {composed['kind']} composer · {composed['bytes']:,} bytes · sha256 "
                      f"{composed['prompt_sha256'][:16]} · sources " + ", ".join(Path(s['path']).name for s in composed['sources']))
                print(f"  labels: {json.dumps(labels, ensure_ascii=False)}")
            else:
                print(f"  POST /api/session body: {json.dumps(create_body)}")
            if me is not None:
                print(f"  SELF-RESUME: predecessor row -{int(me.get('number') or 0):03d} ({me_id}) will be closed after bind")
            if adopting is not None:
                print(f"  ADOPTING {adopting['execution_id']}: created and ignited earlier; this run only binds it")
            if not is_quick and not briefs:
                print("  briefs: [] (⚠️ none — the conductor will read no brief)")
            elif briefs:
                print(f"  briefs: {briefs}")
            print(f"  ignition: {ignition}")
            print("DRY RUN — nothing written to Workflowy, no session created, nothing sent.")
            rec["outcome"] = "dry_run"
            return 0

        # ---- 2. no Workflowy reservation: seats_tenures is the one registry, and the tenure is bound after the
        # session exists (the SQLite commit); the root mirror is rewritten from it immediately afterwards.
        if not is_quick:
            # MasterSpec §9.2: the root points at its one ConductorState; one line when changed or refused.
            state_line = await write_state_pointer(wf, program)
            if state_line and "(unchanged)" not in state_line:
                print(state_line)

        # The reading session closes here: nothing below holds a Workflowy connection across the create-and-ignite
        # wait, and the bind opens a fresh one (bind_row).
        try:
            await reading.aclose()
        except Exception:  # noqa: BLE001 — closing the read-only session never decides a launch
            pass

        if backend == "claude" and adopting is not None:
            # ---- 3–4 already done by an earlier attempt (earlier_conductor checked the labels, model, level and the
            # accepted ignition); only the binding is owed.
            sid = adopting["execution_id"]
            rec.update(session=sid, allocation="adopted", ignited=True)
            mid = f"message {adopting.get('last_input_uuid') or '(sent by the earlier attempt)'}"
            delivery, landed = "accepted by an earlier attempt", True
            try:
                st = oc_claude.status(sid, host=host)["phase"]
            except oc_backend.SeatError:
                st = "unknown"
        elif backend == "claude":
            # ---- 3–4 (Claude Code). The id is preallocated; the host launches role `conductor` with immutable labels;
            # the launch record is verified (title, role, model, level, program) BEFORE the ignition is sent, as the
            # OpenCode path verifies by GET before it prompts; the host reads the model and level back before its send;
            # Claude's exact echo of the ignition is the acknowledgement. An unready or unverified session is reported,
            # never killed, and its row stays a reservation (as an unverified OpenCode session's does).
            eid = oc_claude.new_execution_id()
            launched: dict = {}

            def verify_launch(execution_id: str, record: dict) -> None:
                launched["record"] = record
                rec.update(session=execution_id, allocation="created", ignited=False)
                lab = record.get("labels") or {}
                wrong = [what for what, ok in (
                    ("title", lab.get("title") == title), ("role", record.get("role") == "conductor"),
                    ("model", record.get("requested_model") == model_id),
                    ("level", record.get("requested_effort") == args.variant),
                    ("program", record.get("program") == program)) if not ok]
                if wrong:
                    raise oc_backend.SeatError(
                        f"❌ NOT VERIFIED for {execution_id} (the host's launch record differs in: {', '.join(wrong)}) — "
                        f"not igniting. Row -{n:03d} reserved with no session bound; the session exists, unignited: "
                        f"`oc.sh claude info {execution_id}`, then `oc.sh claude cancel {execution_id} --note …`.",
                        oc_backend.EXIT_ATTENTION)

            try:
                started = oc_claude.start(model=model_id, effort=args.variant, system_prompt=composed["text"],
                                          prompt=ignition, role="conductor", cwd=CONDUCTOR_CWD, program=program,
                                          agent=CONDUCTOR_AGENT, context_target=args.target, labels=labels,
                                          execution_id=eid, host=host, on_id=verify_launch, stamp=ignition_stamp())
            except oc_backend.SeatError as e:
                code = oc_backend.report(e, sys.stdout)
                rec["error"] = oc_receipt.make_error(e)
                rec["bound"] = False
                if "record" not in launched:
                    rec.update(outcome="unknown" if e.lost else "failed", session=None, allocation=None,
                               ignited=None if e.lost else False)
                    print(f"   row -{n:03d} stays reserved with no session bound ("
                          + (f"the launch outcome is UNKNOWN: inspect {eid} first" if e.lost else "nothing started")
                          + ") — reconcile by hand (do not re-run blindly)")
                    return code or 1
                rec.update(outcome="unknown" if e.lost else "failed", session=eid, allocation="created",
                           ignited=None if e.lost else False)
                print(f"   {eid} exists; row -{n:03d} stays reserved with no session bound — inspect it before anything "
                      "else (do not re-run blindly)")
                return 2
            sid = eid
            rec.update(session=sid, allocation="created", ignited=True)
            mid = f"message {started['message_uuid']}"
            delivery = "acknowledged" if started["acknowledged"] else "accepted"
            take_digest("delivered" if started["acknowledged"] else "pending", started["message_uuid"])
            landed = True
            try:
                st = oc_claude.status(eid, host=host)["phase"]
            except oc_backend.SeatError:
                st = "unknown"
        elif backend == "antigravity" and adopting is not None:
            # ---- 3–4 already done by an earlier attempt (earlier_conductor verified MOU3W0's launch-label contract,
            # model, level and accepted ignition); only the binding is owed.
            import oc_agy
            sid = adopting["execution_id"]
            rec.update(session=sid, allocation="adopted", ignited=True)
            mid = f"message {adopting.get('last_input_uuid') or '(sent by the earlier attempt)'}"
            delivery, landed = "accepted by an earlier attempt", True
            try:
                rec_now = oc_agy.state(agy_host, sid)
                st = (rec_now or {}).get("phase") or "unknown"
            except (oc_backend.SeatError, OSError):
                st = "unknown"
        elif backend == "antigravity":
            # ---- 3–4 (Antigravity). Preallocate agy- host id + ignition UUID; launch with role='worker' and MOU3W0's
            # immutable labels (standing_role='conductor', result_required='false', never labels.kind); verify the
            # host's launch record BEFORE waiting/igniting; wait_ready then deliver via oc_agy.deliver. Never falls
            # through to OpenCode POST /api/session.
            import oc_agy
            eid = oc_agy.new_execution_id()
            input_uuid = str(uuid.uuid4())
            launched_rec = None
            try:
                try:
                    launched_rec = oc_agy.call(
                        agy_host, "launch", host_uuid=eid[4:], model=model_id, effort=args.variant,
                        system_prompt=composed["text"], doctrine_source=composed["doctrine_source"],
                        agent=CONDUCTOR_AGENT, **agy_provenance, labels=labels,
                        **({"context_target": args.target} if args.target is not None else {}),
                    )
                except oc_backend.SeatError as e:
                    if not e.lost:
                        raise
                    launched_rec = oc_agy.state(agy_host, eid)
                    if launched_rec is None:
                        raise oc_backend.SeatError(
                            f"❓ {eid}: registration outcome unknown; inspect {eid} first. Nothing was launched again.",
                            oc_backend.EXIT_UNKNOWN, lost=True) from None
                if not isinstance(launched_rec, dict) or launched_rec.get("execution_id") != eid:
                    raise oc_backend.SeatError(
                        f"❓ {eid}: launch did not return its matched registration",
                        oc_backend.EXIT_UNKNOWN, lost=True)
                rec.update(session=eid, allocation="created", ignited=False)
                lab = launched_rec.get("labels") or {}
                wrong = [what for what, ok in (
                    ("title", lab.get("title") == title),
                    ("role", launched_rec.get("role") == "worker"),
                    ("standing_role", lab.get("standing_role") == "conductor"),
                    ("result_required", str(lab.get("result_required") or "").strip().lower() == "false"),
                    ("kind", "kind" not in lab),
                    ("model", launched_rec.get("model") == model_id),
                    ("level", launched_rec.get("effort") == args.variant),
                    ("program", (ap_core(str(launched_rec.get("program") or "")) or "").upper() == core.upper()),
                ) if not ok]
                if wrong:
                    raise oc_backend.SeatError(
                        f"❌ NOT VERIFIED for {eid} (the host's launch record differs in: {', '.join(wrong)}) — "
                        f"not igniting. Row -{n:03d} reserved with no session bound; the session exists, unignited: "
                        f"`oc.sh seat info {eid}`.",
                        oc_backend.EXIT_ATTENTION)
                try:
                    ready = oc_agy.wait_ready(agy_host, eid)
                except oc_agy.McpPreloadFailed as error:
                    # The native owner closed and positively recorded that this execution wrote NO prompt, so nothing
                    # is replayed and the row is clean: say so plainly, and name the one safe recovery. (oc_seat retries
                    # this once by starting a fresh execution; here the fresh start is the whole `oc.sh launch` re-run,
                    # which earlier_conductor now permits because a dead pre-input start no longer looks bindable.)
                    print(f"   {eid}: mcp_preload_failed · the prompt was never written · nothing to reconcile. "
                          f"Re-run the same launch: it starts a fresh session and is safe.", flush=True)
                    raise oc_backend.SeatError(
                        f"⚠️ {eid}: the Neon frontend failed its MCP preload before any input was written "
                        f"({(error.failure or {}).get('code') or 'mcp_preload_failed'}). No prompt was sent and "
                        f"no state was created. This is transient: re-run the same launch.",
                        oc_backend.EXIT_ATTENTION) from None
                receipt = oc_agy.deliver(agy_host, eid, ready["generation"], ignition, input_uuid, ignition_stamp())
            except oc_backend.SeatError as e:
                code = oc_backend.report(e, sys.stdout)
                rec["error"] = oc_receipt.make_error(e)
                rec["bound"] = False
                if launched_rec is None:
                    rec.update(outcome="unknown" if e.lost else "failed", session=None, allocation=None,
                               ignited=None if e.lost else False)
                    print(f"   row -{n:03d} stays reserved with no session bound ("
                          + (f"the launch outcome is UNKNOWN: inspect {eid} first" if e.lost else "nothing started")
                          + ") — reconcile by hand (do not re-run blindly)")
                    return code or 1
                rec.update(outcome="unknown" if e.lost else "failed", session=eid, allocation="created",
                           ignited=None if e.lost else False)
                print(f"   {eid} exists; row -{n:03d} stays reserved with no session bound — inspect it before anything "
                      "else (do not re-run blindly)")
                return 2
            sid = eid
            rec.update(session=sid, allocation="created", ignited=True)
            mid = f"message {receipt['message_uuid']}"
            rstate = oc_agy.receipt_state(receipt)
            delivery = "acknowledged" if rstate in ("consumed", "completed") else "accepted"
            take_digest("delivered" if rstate in ("consumed", "completed") else "pending", receipt["message_uuid"])
            landed = True
            try:
                rec_now = oc_agy.state(agy_host, eid)
                st = (rec_now or {}).get("phase") or "unknown"
            except (oc_backend.SeatError, OSError):
                st = "unknown"
        else:
            # ---- 3. create → verify title and model
            code, created = oc_create_session(title=title, agent=CONDUCTOR_AGENT, model=model_ref,
                                              metadata=opencode_conductor_metadata(program=program, n=n, quick=is_quick,
                                                                                   target=args.target,
                                                                                   launcher=conductor_launcher(args)))
            if code != 200 or not isinstance(created, dict) or not created.get("id"):
                msg = f"POST /api/session → {code}: {str(created)[:300]}"
                print(f"❌ {msg}")
                print(f"   row -{n:03d} stays reserved with sid null — reconcile by hand (do not re-run blindly)")
                rec.update(outcome="failed", allocation=None, ignited=False, bound=False,
                           error=oc_receipt.make_error("operation_failed", msg))
                return 1
            sid = created["id"]
            rec.update(session=sid, allocation="created", ignited=False)

            def readback() -> tuple[bool, bool, dict]:
                c, g = oc_request("GET", f"/api/session/{sid}")
                g = g if (c == 200 and isinstance(g, dict) and g.get("id") == sid) else {}
                m = g.get("model") or {}
                level = None if m.get("variant") in (None, "", "default") else m.get("variant")   # no level named → "default"
                model_ok = (m.get("providerID") == provider and m.get("id") == model_id
                            and level == (args.variant or None) and g.get("agent") == CONDUCTOR_AGENT)
                return g.get("title") == title, model_ok, g

            title_ok, model_ok, got = readback()
            if not title_ok and got:
                code, _p = oc_update_session(sid, title=title)
                title_ok, model_ok, got = readback()
            if not (title_ok and model_ok):
                msg = (f"NOT VERIFIED for {sid} (title {'ok' if title_ok else 'WRONG'}, agent {got.get('agent')!r}, "
                       f"model {got.get('model')!r})")
                print(f"❌ {msg} — not "
                      f"igniting. Row -{n:03d} reserved with sid null; the session exists, unignited.")
                rec.update(outcome="failed", bound=False, error=oc_receipt.make_error("operation_failed", msg))
                return 2

            # ---- 4. ignite → confirm → bind
            code, item = oc_prompt(sid, ignition, metadata={"stamp": ignition_stamp()})
            mid = item.get("id") if isinstance(item, dict) else None
            if code != 200 or not mid:
                msg = f"ignition not accepted (HTTP {code})"
                print(f"❌ ignition not accepted. Session {sid} exists with the verified title; row -{n:03d} has sid null. Inspect before retrying.")
                rec.update(outcome="failed", ignited=False, bound=False,
                           error=oc_receipt.make_error("operation_failed", msg))
                return 1
            delivery, detail = confirm_prompt(sid, mid)
            landed = delivery != "missing"
            rec["ignited"] = True if landed else None
            take_digest(delivery, mid)            # delivered or pending: taken; missing: still queued
            _ok, st_now = oc_status()
            st = st_now.get(sid, "idle")

        # ---- the bind: a fresh Workflowy session, read first, one more fresh attempt on a dropped connection (bind_row)
        def compose(row_indent: str) -> str:
            if backend == "claude":
                return claude_binding(n, row_indent, sid, delivery, f"{provider}/{model_id}", args.variant)
            if backend == "antigravity":
                return agy_binding(n, row_indent, sid, delivery, f"{provider}/{model_id}", args.variant)
            return (f"- number: {n}\n{row_indent}  opencode_session_id: {json.dumps(sid)}   "
                    f"# bound by oc_launch.py {today()} · title and model verified by GET · ignition {delivery}"
                    f" · model {provider}/{model_id}"
                    f"{(' variant ' + args.variant) if args.variant else ''}\n"
                    f"{row_indent}  execution: {{backend: opencode, id: {json.dumps(sid)}, "
                    f"model: {json.dumps(provider + '/' + model_id)}, variant: {json.dumps(args.variant)}}}")
        def bind_tenure():
            from engine.msg import Mail
            from engine.room import Room
            from engine.seats import tenures as tenure_crud
            room = Room.open_commands()
            try:
                canon = tenure_crud._canon_scope(f"program:{program}")
                notice = _handover_notice(room.store, canon, program)
                mail = Mail(room.store, room.seats, meta=room.meta, clock=room.clock)
                tenure = tenure_crud.bind(
                    room.store, room.seats.roles, scope=canon, role="conductor", to=sid,
                    number=n, expect=current_number, expect_session=current_session,
                    ending="handed_over", source="launch",
                    authority=args.authority, briefs=tuple(briefs or ()),
                    entry_action=entry_action, human_present=bool(args.human_present),
                    model=f"{provider}/{model_id}", variant=args.variant,
                    mail_send=mail.send, handover_notice=notice)
                return tenure, all_tenures(room, program)
            finally:
                room.store.close()

        # SQLite FIRST: seats_tenures commits the successor (and its handover notice) before any mirror write.
        try:
            _bound_tenure, sqlite_rows = await asyncio.to_thread(bind_tenure)
        except Exception as error:  # noqa: BLE001 — a refused or failed bind is reported, never papered over
            rec.update(outcome="failed", bound=False,
                       error=oc_receipt.make_error("operation_failed",
                                                   f"tenure bind failed: {transport_problem(error)}"))
            print(f"❌ bind FAILED: seats_tenures refused row -{n:03d} for {sid}: {transport_problem(error)}")
            print(f"   {sid} is created and ignited. The one way to finish, once the store answers: run this same "
                  "command again; it binds this Conductor (checked on the host) and never starts a second one:\n"
                  f"   {rerun_command(args)}")
            return 1
        bound = True
        rec["bound"] = True
        if adopt is not None:
            filled, _note_final, why = await bind_row(program, n, sid, compose)
            if not filled:
                print(f"⚠️ legacy mirror row -{n:03d} was not filled ({why}); the canonical rewrite below replaces it")
        try:
            async with Workflowy() as wf_mark:
                await sync_root_mirror(wf_mark, program, sqlite_rows)
        except Exception as error:  # noqa: BLE001 — the tenure is bound; a mirror rewrite waits for the keeper
            handoff_incomplete = True
            rec["error"] = oc_receipt.make_error(
                "operation_failed", f"root mirror rewrite is incomplete: {transport_problem(error)}")
            print(f"⚠️ successor {sid} is bound; the root mirror rewrite waits for the keeper: "
                  f"{transport_problem(error)}")
        # W4-D P5 (§5): a successor Conductor retargets the live baton at its own number; never blocks the launch.
        _retarget_handoff(f'[ap:{core.upper()}]', n)
        if args.resume and not args.self_resume:
            resume_card(f'[ap:{core.upper()}]')
        seed_allocator_policy(f'[ap:{core.upper()}]')   # once per program; an existing policy is never overwritten
        # W1-F3 §6.1.3–4: the StageConfiguration is the authority once it is live; the root's own stub is removed
        # only through the shared exact-edit effect, and a birth that Room cannot see yet is seeded here instead.
        sc_handle = pdata.get("stage_config_handle")
        sc_core = ap_core(str(sc_handle)) if sc_handle else None
        if (not is_quick and sc_core and sc_core != core.upper()
                and pdata.get("superseded_root_policy_present")):
            try:
                import oc_policy
                async with Workflowy() as wf_stub:
                    stripped = await oc_policy.cleanup_superseded_root_stub(
                        wf_stub, f'[ap:{core.upper()}]', str(sc_handle))
                if stripped.get("changed"):
                    print(f"✅ removed the superseded root policy stub; {sc_handle} is the authoritative "
                          "StageConfiguration")
            except Exception as error:  # noqa: BLE001 — the bind is committed; the keeper retries the stub
                print(f"⚠️ the superseded root policy stub waits for the keeper: {transport_problem(error)}")
        elif args.seeded and pdata.get("policy_source") != "stage_config":
            _sensitivity = _birth_sensitivity()
            seed_program_birth(f'[ap:{core.upper()}]', kind="quick" if is_quick else "full",
                               root_note=root_note,
                               sensitivity_class=(_sensitivity if _sensitivity == "company_restricted"
                                                  else None),
                               root_id=root_uuid)
        from oc_allocator_queue import event
        await event(f'[ap:{core.upper()}]', args, words=short, ensure=not is_quick,
                    resume=args.resume and not args.self_resume)

        # ---- 5. Retire only after the successor has bound. A failure cannot start another successor.
        predecessor = me
        if predecessor is None and args.resume:
            predecessor = max((r for r in rows if row_session_id(r) and int(r.get("number") or 0) < n),
                              key=lambda r: int(r.get("number") or 0), default=None)
        if predecessor is not None and bound:
            predecessor_sid = row_session_id(predecessor)
            try:
                def retire_bound_predecessor():
                    from engine.door import calling_ancestry
                    from engine.room import Room
                    room = Room.open_commands()
                    try:
                        result = {}
                        if predecessor_sid.startswith("ses_"):
                            result["shells"] = room.door.retire_session(
                                predecessor_sid, exclude_pids=calling_ancestry())
                        generation = (me_record or {}).get("generation") if predecessor is me else None
                        result["close"] = room.close(predecessor_sid, mode="handover", generation=generation,
                                                     why=f"handed off to -{n:03d}")
                        return result
                    finally:
                        room.store.close()
                retired = await asyncio.to_thread(retire_bound_predecessor)
                rec["tools"] = [*(rec.get("tools") or []), {
                    "state": "admitted" if (retired.get("close") or {}).get("ok") else "pending",
                    "operation": "predecessor_retirement", "session": predecessor_sid, **retired}]
                shells = retired.get("shells") or {}
                print(f"predecessor retirement · {predecessor_sid} · deleted {shells.get('deleted_shells', [])}"
                      f" · excluded {shells.get('excluded_shells', [])}")
            except Exception as error:
                rec["tools"] = [*(rec.get("tools") or []), {
                    "state": "error", "operation": "predecessor_retirement",
                    "session": predecessor_sid, "error": transport_problem(error)}]
                print(f"⚠️ successor {sid} is bound; predecessor retirement waits for the keeper: "
                      f"{transport_problem(error)}")

        # The successor's bind already ended the predecessor tenure (ending='handed_over'), and the mirror rewrite
        # above is its human row; nothing is moved into a retired archive.
        if me is not None:
            print(f"✅ predecessor tenure -{int(me.get('number') or 0):03d} ended · handed off to -{n:03d}")

    backend_label = ("Claude Code on Max" if backend == "claude" else
                     "Antigravity" if backend == "antigravity" else "OpenCode")
    row_tags = [entry_action]
    if adopting is not None:
        row_tags.append("adopted session")
    elif adopt is not None:
        row_tags.append("adopted reservation")
    row_tags += ["bound", f"ignition {delivery}" + ("" if landed else " ⚠️ NOT confirmed"), st]
    model_s = f"{provider}/{model_id}" + (f"#{args.variant}" if args.variant else "")
    print(f"LAUNCHED · {title}")
    print(f"  sid: {sid} · {model_s} ({backend_label}) · row -{n:03d} ({' · '.join(row_tags)})")
    if briefs:
        print(f"  briefs: {', '.join(briefs)}")
    if backend in ("claude", "antigravity"):
        print(f"  look: oc.sh seat info {sid}")
    from oc_doorbell import NO_NOTICE, handoff_line, seat_wake_line
    watched = inbox_watch(sid, program, args)   # while the inbox agent covers, its bell rings for this program
    print(handoff_line(f"-{n:03d} ({sid})") if args.self_resume else watched or seat_wake_line(sid, NO_NOTICE))
    rec["outcome"] = "failed" if handoff_incomplete else "ok"
    return 2 if handoff_incomplete else 0


# @beacon[
#   id=oc-launch@inbox_watch,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Every Conductor start (oc.sh launch, oc.sh quick's, a forklift's, a self-resume) registers its program's watch with the engine, owner the Manager on duty, whether or not the inbox covers (oc_inbox_agent.watch: the Conductor and its program, nothing read): a change of state reaches the Manager on duty at once or in the inbox's batch, as the delivery table says (engine.seats.policy); returns the line printed in place of the wake line. With the engine's keeper not running (or a failure), None: the wake line stands byte for byte. A failure warns and never fails the launch.,
# ]
def inbox_watch(sid: str, program: str, args) -> str | None:
    try:
        import oc_inbox_agent
        result = oc_inbox_agent.watch(sid, program=program, conductor=True,
                                      by="self-resume" if args.self_resume else
                                      "oc.sh quick" if getattr(args, "quick", False) else "oc.sh launch")
    except Exception as exc:  # noqa: BLE001 - the Manager's own doorbell stands
        print(f"⚠️ the engine did not register {program} ({' '.join(str(exc).split())[:160]}): the wake line "
              "below stands", file=sys.stderr)
        return None
    if result.get("keeper") is False:   # registered, but nothing looks at it until the keeper runs: ring as before too
        print(oc_inbox_agent.watch_line(result), file=sys.stderr)
        return None
    return oc_inbox_agent.watch_line(result) if result.get("registered") else None


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="seat a Conductor session: reserve registry row → create → verify → ignite → bind")
    ap.add_argument("program", help="program root handle, e.g. [ap:Y3DWY2]")
    mode = ap.add_mutually_exclusive_group(required=False)
    mode.add_argument("--seeded", action="store_true", help="first session of a seeded program: 'Seeded program at [ap:PROG]'")
    mode.add_argument("--resume", action="store_true", help="a successor session: 'Resuming from [ap:PROG]'")
    ap.add_argument("--brief", action="append", default=[], help="brief AP the session reads at start (repeatable)")
    prose_flag(ap, "--authority",
               help="launch/ruling reference for the registry row, e.g. [ap:BECYMO] (required unless --self-resume)")
    ap.add_argument("--model", help="providerID/modelID, e.g. openrouter/deepseek/deepseek-v4.1-flash — REQUIRED unless --self-resume (no default model, ever). "
                                    "anthropic/… (e.g. anthropic/claude-opus-5-5) seats a Claude Code Conductor on Dan's Max subscription")
    ap.add_argument("--self-resume", action="store_true",
                    help="the caller IS this program's running conductor seating its own successor at the context threshold: "
                         "implies --resume; the newest bound row is the caller and may be busy; authority/briefs/model default to that row's; "
                         "the caller's row is marked stopped · handed off after the bind ([ap:Q7LJJB])")
    ap.add_argument("--handoff-facts-file",
                    help="path to the typed hand-over facts JSON (U1 §6.10): its one 'Handoff facts' block follows the fixed "
                         "ignition in the same first message (used with --self-resume). Omitted: the ignition's bytes are unchanged")
    ap.add_argument("--variant", choices=("low", "medium", "high", "xhigh", "max"),
                    help="the conductor's THINKING LEVEL for every turn — name it on every launch, exactly as --model is named "
                         "(--self-resume carries the predecessor row's). Omitted: no level is sent, so the provider default "
                         "applies (the conductor runs with no agent file) and a warning is printed; a Claude Conductor refuses "
                         "without one")
    ap.add_argument("--target", type=float,
                    help="the conductor's context target as a fraction of its window (e.g. 0.40), stamped on the session; its "
                         "context_status (called with no arguments) uses it instead of the model's handoff. Omitted: the "
                         "model's profile (--self-resume carries the predecessor's, if it had one)")
    ap.add_argument("--quick", action="store_true",
                    help="assert the root is a QUICK PROGRAM (policy.profile quick); such a root gets the quick ignition "
                         f"(Read {QUICK_PAGE} …, root and job named) with or without this flag")
    ap.add_argument("--human-present", action="store_true", help="record human_present: true (default false)")
    prose_flag(ap, "--name",
               help="short program name for the title '[ap:PROG]-NNN · name' (default: derived from the root title)")
    ap.add_argument("--force", action="store_true", help="launch even though a registry row's session is still busy")
    ap.add_argument("--dry-run", action="store_true", help="print row, edit, title, ignition and model; write nothing")
    ap.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    ap.add_argument("--json", action="store_true",
                    help="emit one compact Contract C JSON receipt as the last line of stdout")
    from oc_allocator_queue import queue_flags
    queue_flags(ap, keep=True)
    args = ap.parse_args(argv)
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
