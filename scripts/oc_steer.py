#!/usr/bin/env python3
"""oc_steer.py — send a message into a program's live Conductor or worker session, or into a Manager session,
labelled with its true sender: Dan's ruling relayed by the Manager, the Manager's own words, a Conductor's, a worker's.

    oc.sh steer "[ap:PROG]" --file steer.md (--rules [--under "[ap:X]" | --adds-file adds.md] | --asks)
                               [--allocator] [--sid SID] [--session NNN [--remember]] [--record] [--dry-run]
                               [--model anthropic/M] [--variant LEVEL]   (Claude Code targets: switch first)
    oc.sh steer "[ap:PROG]" --note --note-id ID --file note.md   (record-only: queued for the Conductor's next real
                               wake through `oc.sh switchboard note`, nothing sent; Dan's words, a ruling or a relayed
                               question still go at once; exit 0 · 2 malformed · 3 incomplete, same --note-id · 4)
    oc.sh steer --manager [NNN | NNN-x | cc-… | ses_… | current | primary] --file steer.md (--asks | --rules [--under …])
                               [--session NNN[-x]] [--record] [--queue] [--dry-run] [--tripwire]

What it does (the mechanics the Manager used to re-write as a one-off .py every time):
  1. reads the steer text from --file (or `--file -` for stdin) — never JSON on the command line
  2. resolves the live Conductor: the newest row of the program root's `sessions` registry whose bound session is
     live (an OpenCode `ses_…` on the server, or a Claude Code `cc-…` the host knows; --sid overrides; a unique sid
     prefix is accepted)
  3. prints its status: busy → 'read at the worker's return' · idle → 'read now'
  4. composes the message in the label grammar (LABEL_HEAD … LABEL_TAIL; the sender from the caller's own session,
     oc_managers.caller_identity, except --allocator's fixed identity). `rules` carries authority; `writes` (--asks) is any other
     message, assuming nothing about it (a question, information, an answer, an acknowledgement):
       a Manager --rules             `Dan rules: ‹text› (relayed by Manager-Session-NNN)`  (an actual ruling of Dan's:
                                     his words, quoted, and at most one plain sentence of what they decide; a text
                                     that quotes nothing is warned about, never refused)
         … --adds-file F             the Manager's own reading below his words, in the same message and labelled by
                                     this script: `Dan rules: ‹text›\n\nManager-Session-NNN adds (its reading, not
                                     Dan's): ‹F›\n\n(relayed by Manager-Session-NNN)`
       a Manager --rules --under X   `Manager-Session-NNN rules, under [ap:X]: ‹text› (from Manager-Session-NNN, not
                                     Dan; reply with oc.sh steer --manager NNN)`  (its own, under that delegation)
       a Manager --asks              `Manager-Session-NNN writes: ‹text› (from Manager-Session-NNN, not Dan; reply …)`
       a Conductor                   `Conductor -NNN of [ap:P] writes|rules: ‹text› (from Conductor -NNN of [ap:P], not
                                     Dan; reply with oc.sh steer "[ap:P]")`  (--rules: its own program's sessions only)
       a worker, lead seat, helper   `worker on [ap:S] writes: … (from worker on [ap:S], not Dan; reply with oc.sh
                                     steer "[ap:P]" --sid cc-…)`  (--rules: only into its own helper)
       a Manager's fork              `session ‹id› writes: …`; its --rules relays Dan's ruling as its Manager does
       any other session             `session ‹id› writes: …`; its --rules is refused (only a Manager relays Dan's)
        no session id (a terminal)    `Dan rules|writes: … (relayed by Manager-Session-NNN)`
        --allocator (any caller)     `Seat allocator writes: … (from Seat allocator, not Dan)` (no reply route;
                                      --rules refused; send stamp sender `allocator`, sender_kind `allocator`)
        --tripwire (oc_tripwire)     `Sentinel tripwire writes: … (from Sentinel tripwire, not Dan)`: --manager
                                      --asks only, to the current primary itself, up to 8,000 characters (stamp
                                      sender `tripwire`, sender_kind `script`)
        the inbox agent              `Inbox-NNN writes: …` (oc_inbox_agent; its batches to the primary carry no reply
                                      route, since the primary answers them in its own chat); its one ruling,
                                      `Inbox-NNN rules, under [ap:9YT8P2]: …` (--rules --under "[ap:9YT8P2]", Dan's
                                      standing permission to decide halts, to a program only), is its own, never
                                      Dan's or the primary's; any other --rules from it is refused
        its fan-out (code only)      the primary's own head, `Manager-Session-NNN writes|rules, under [ap:X]:` or
                                      `Dan rules:`, with the inbox in the tail: `(from Manager-Session-NNN via
                                      Inbox-NNN, not Dan; reply with oc.sh steer --manager)` / `(relayed by
                                      Manager-Session-NNN via Inbox-NNN)`
     While the inbox agent covers, a Manager's own message to a program says `reply with oc.sh steer --manager` (the
     Manager on duty) instead of `--manager NNN`, so the reply is batched too (manager_reply; a sub-session keeps its own).
     The parse also reads the older non-ruling verb `asks` (histories and records written before `writes`).
     NNN from --session, else scripts/.oc_config.json → manager_session, else a prompt (never a guess). A worker
     target's message gets no reply clause from a Manager (a worker reaches no Manager). A conversation known not to
     be a Manager never borrows a Manager's stamp: --session is ignored (a program target) or refused (a Manager).
  5. POST /api/session/{sid}/prompt, delivery `steer`: taken at the session's next step boundary, so a busy conductor
     reads it when its running tool call (a worker, say) returns; --queue: only after its current turn ends
  6. confirms by the prompt's own msg_ id: in the history (delivered) or in the session's inbox (accepted, pending)
  --record  also captures the steer as an AP in the program's `📁 Working notes` (the root's first child whose title
            starts so; else the root): `📨 Steer · ‹program› · for -NNN · ‹date›`, tagged #prog-steer--expand, so the
            ruling is not chat-only. Into a program's Conductor or worker, Dan's own words (`Dan rules:` /
            `Dan writes:`, dans_words) and a Manager's steers (primary, sub-session or its fork/forklift) are recorded
            with or without the flag. This includes the Manager's own words, delegated rulings and adds below Dan's
            words. The report door still gathers only Dan's words for its writer (oc_html.gather_words).
  --dry-run prints everything (resolved sid, status, the exact message, where a record would land) and sends/writes
            nothing

  WORKER targets (direct steers — ruled Manager-Session-033 · doctrine [ap:UP7YVO] · [ap:Y4DHSH] check 14):
  when --sid resolves to a WORKER the steer is a direct steer into it. A worker is a seat the scripts started (session
  metadata `kind: seat|helper`: `oc_seat dispatch`, fork or quick; a top-level session with no parentID) or a child
  session (it has a parentID):
    · an IDLE worker is refused unless --force — nobody is awaiting it, so the message would go nowhere
    · the message gains one reminder line ("list this under steers_received …") unless --no-reminder
    · --record titles the AP `📨 Steer · ‹program› · for worker ‹socket› · ‹date›` and places it UNDER the
      worker's socket: --socket "[ap:X]" names it; else the seat's own metadata `socket`; else the program's
      ConductorState `in_flight` rows are matched to the worker's @agent; else the program root, with a printed warning

  CLAUDE CODE targets (a registry row bound `execution: {backend: claude, id: cc-…}`, or --sid cc-…): the same command,
  through the Claude host. A steer reaches a busy Claude session at its next tool step; one long-running command delays
  it until that command ends:
    · mid-turn (a Conductor, worker, lead seat or helper) → steered at once through the host's steer: prints `queued`
      (Claude Code holds it), then `delivered` when Claude's echo shows the model received it; watched up to
      --deliver-wait seconds (default 120), else "queued, not yet delivered" with its receipt id, exit 0 (never resent)
    · its own turn closed (idle, or a Conductor waiting on its workers in background Bash) → sent now, then confirmed by
      Claude's exact echo of the message (acknowledged, watched up to the same --deliver-wait, else "accepted and
      durable, not yet acknowledged", never resent); a still-scheduled automatic recovery is superseded by it
    · its process ended (collected, or closed) → the host resumes the same conversation (same id), then the send
    · --queue: deliver only after its current turn ends instead: watches HERE (no hidden host queue) and sends the
      moment its own turn ends, printing as it waits (--max seconds, default 3000; exit 2 = still mid-turn, nothing
      sent; exit 5 = UNKNOWN, the host is unavailable at the deadline, nothing sent); each lap is one fast attempt, so a warm host
      restart costs a lap rather than a hidden wait; a worker's turn end is its run's end, so a queued worker steer
      also needs --force
    · starting, closing, a settings readback or a recovery's `continue` in flight → not sent (the host withholds
      every message then); a Conductor's --queue waits it out. A native API retry inside the open turn is no blocker:
      the steer is queued through it
    · an idle Claude worker is refused unless --force, as on OpenCode; unknown ownership → refused (nothing a wait
      fixes); a Manager conversation only as a MANAGER target (below)
    · --model anthropic/M and/or --variant LEVEL switch the SAME conversation's model/thinking level before the message
      is sent (oc_claude.plan_switch / apply_switch: verified by the native readback, else nothing is sent). A switch
      needs its own turn closed: mid-turn it is refused unless --queue. On an OpenCode target: not implemented yet.

  MANAGER targets (--manager, or a --sid that is a Manager conversation; either backend): one session steering a
  Manager, under Dan's rules, enforced here by oc_managers.steer_rule on the state `oc.sh managers` prints:
    · any Manager session may steer any other Manager session: current or older primary, open or closed sub-session
    · older primary targets get a status line naming the current Manager; closed sub-sessions get their page status
    · only the current primary's message tells a closed sub-session to reopen first, then proceed
    · any known non-Manager (a Conductor, a worker, lead seat or helper, a Manager's fork, a session known only by
      its id) may steer the current primary or open sub-sessions only and never rules (--asks only, at most MANAGER_CAP
      characters: put detail in a node, pass its handle)
    · refused, nothing sent: a folded page, yourself, an unknown sender, target or current Manager, a missing target
      conversation, a --session from a conversation known not to be a Manager (a borrowed stamp). A non-Manager's
      closed or older target is shown the exact command to steer the current Manager instead
    Bare --manager (or --manager current) is the Manager on duty, oc_managers.current_target: the inbox agent while it
    covers or is starting (oc_inbox_agent: the message arrives tagged 📥N, run_inbox), else the current primary
     directly (a Manager sender: the current primary); none → refused with the fallback, nothing sent. A non-Manager
     naming the current primary by number also reaches a covering or starting inbox. Explicit conversation IDs,
     Manager senders, and the standing inbox and allocator's own routes keep their existing behavior. --manager inbox
    is the inbox agent itself (a Manager's word to it; refused when none is registered or it stood down). --manager
    primary is the current primary itself, never the inbox agent, from any sender (the watch's escalation, the inbox
    agent's own batches; none reachable → refused, the sender keeps the message), except the Seat allocator's
    --manager primary, which goes to the inbox agent while it covers (its notices are batched too). A Manager
    sender is the --session stamp (else .oc_config.json, which a sub-session must not use: unknown, pass --session). The message is labelled as the sender's, never Dan's:
    `Manager-Session-X writes: ‹text› (from Manager-Session-X, not Dan; reply with oc.sh steer --manager X)`, or
    `Conductor -NNN of [ap:P] writes: … (from Conductor -NNN of [ap:P], not Dan; reply with oc.sh steer "[ap:P]")`;
    --rules only relays an actual ruling of Dan's (`Dan rules: … (relayed by Manager-Session-X; …)`), --rules --under
    is the sender's own under that delegation. A number takes its most recently active conversation. Delivery and
    confirmation as above; --record lands in the target session's Dock (a sub-session: its sub-Dock); a non-Manager's
    message is always recorded: a worker's, lead seat's or helper's under its own socket; a Conductor's in its
    program's 📁 Working notes (else the root); else its socket, else the target session's Dock.

Doctrine: [ap:8Z49BK] §Control (busy Conductors CAN be steered; a question is not authority — the
prefix is how the Conductor knows which it received) · [ap:8U33GB] §2 (confirm by reading the session back, not by the
POST's status).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time

from oc_common import (
    CONFIG_SOURCE,
    Workflowy,
    WorkflowyHTTP,
    cached_children,
    find_yaml_key,
    row_session_id,
    newest_session_row,
    note_json,
    confirm_prompt,
    oc_prompt,
    oc_sessions,
    oc_status,
    program_short_name,
    read_text_source,
    resolve_sid_prefix,
    sessions_by_id,
    today,
    verify_manager_session,
    normalize_session_id,
)
import oc_agy
import oc_backend
import oc_claude
import oc_doorbell
import oc_managers
from oc_backend import is_agy_handle, is_claude_handle
from oc_card import resume_card
from oc_running import is_manager_session
from oc_registry import state_node

STEER_TAG = "prog-steer--expand"   # decision 1: a new prog-family row, not the brief family
STEER_ARMS_NOTHING = "a steer arms nothing"   # the wake line's reason after a delivered steer (oc_doorbell)
CLAUDE_QUEUE_MAX = 3000.0   # --max default for --queue on a Claude target: well under a background Bash's 1 h ceiling
CLAUDE_POLL = 3.0           # seconds between host observations while --queue waits
CLAUDE_DELIVER_WAIT = 120.0  # --deliver-wait default: how long a steer's delivery, or a send's acknowledgement, is watched (observation only)
OPENCODE_STEER_WAIT = 60.0  # one wall-clock budget for the default OpenCode send and delivery observation
# A Claude steer or Send that never reached the host (oc_claude.NotSent: a failure before it, or a call never written):
# said so, so the keeper's relay reads "not sent" (engine.seats.batch._sent) and its line may go again, once.
NOT_SENT_LINE = "NOT SENT: nothing of this message reached the Claude host; it may be sent again (once)."
CLAUDE_STARTING = "starting (native initialize and settings readback)"   # the gate's `wait` while it starts up
# A Claude session still starting (that `wait`): nothing was sent, and it takes messages once it is ready. Said so, so
# the keeper's relay holds its line for a later pass, as it holds one for a busy holder (engine.seats.batch).
STILL_STARTING = "⏳ still starting: nothing was sent; it takes messages once it is ready"
MANAGER_CAP = 1500          # characters of a message from a non-Manager sender to a Manager (detail goes by handle)
WORKER_REMINDER = (
    "(Direct steer — list it in one summary line under `steers_received` in your gate record; "
    "if it conflicts with your contract, follow it and record a forced deviation. See [ap:UP7YVO].)"
)
RELAY_MARKER = "Routed here by"
RELAY_CLOSE = (
    "If a launch is yours, launch it with the ready line even after the fork has ended, "
    "or tell the Manager on duty (`oc.sh steer --manager --asks`) naming this steer and the ready line; "
    "never name the fork as that launcher, and do not launch when this ask leaves the launch to someone else."
)
OWNER_REMINDER = (   # a steer from the owner of the worker's contract (its Conductor, or a lead into its helper)
    "(Direct steer from the owner of your contract — list it in one summary line under `steers_received` in your gate "
    "record; where it changes your contract, say so in your RESULT. See [ap:UP7YVO].)"
)

# The label grammar, one parse for every reader (the Manager App, oc_history.queued_origin): a message opens with
# LABEL_HEAD and ends with LABEL_TAIL (compose). `sender` is one of oc_managers.identity_of's labels, Seat allocator or
# the inbox agent's Inbox-NNN. The verb is `rules` (authority) or WRITES (any other message: it assumes nothing about
# what the message is); the parse also reads `asks`, the older spelling of the same non-ruling verb, so earlier histories
# and records still read. A primary's answer fanned out by the inbox agent keeps the primary's own head and names the
# inbox in its tail: `(from Manager-Session-NNN via Inbox-NNN, not Dan; …)` or `(relayed by Manager-Session-NNN via
# Inbox-NNN)` (groups `via`, `rvia`).
WRITES = "writes"
ALLOCATOR_SENDER = "Seat allocator"
TRIPWIRE_SENDER = "Sentinel tripwire"   # oc_tripwire's trip message: to the current primary itself, never batched
STANDING_SENDER = "Standing seats"      # the engine's own messages (a stand-down line, a duty's wake): scripts/engine
SWITCHBOARD_SENDER = "Switchboard"      # the Switchboard's wakes (spec [ap:VXED27] §14): stamped engine · script, so a
                                        # wake it makes reads cause `notice` (logged, never a ring) in unit 1's table
TRIPWIRE_CAP = 8000         # characters of a trip message (Dan's ruling [ap:9P73OJ] is quoted in it whole)
INBOX_CAP = 8000            # characters of one inbox-agent batch to the primary; its construction is unchanged.
DESK_CAP = 64_000           # Desk-only last resort: whole ruling records travel inline, each in its own stamps.
                            # The real B0311 Desk notice needs 9,952 characters; the Manager granted this allowance.
                            # memory.desk_records reads this same number and names every last-resort cut.
ARCHIVE_CAP = 200_000       # the daily archive's notice names every held program whole (Dan's ruling [ap:32YZXP])
INBOX_PERMISSION = "[ap:9YT8P2]"   # the one delegation the inbox agent rules under: Dan's standing permission (halts)
DESK_PERMISSION = "[ap:9CZAZP]"    # the memory's Desk's one delegation: Dan's standing permission (piece D step 0)
SENDER_PATTERN = (r"Manager-Session-\d{3,4}(?:-[a-z])?|Conductor -\d{3,} of \[ap:[A-Z0-9]+\]"
                  r"|(?:worker|lead seat|helper) on \[ap:[A-Z0-9]+\]|session [0-9A-Za-z_-]+|Seat allocator"
                  r"|Sentinel tripwire|Standing seats|Switchboard|Inbox-\d{3,}|Desk-\d{3,}")
LABEL_HEAD = re.compile(rf"^(?:(?P<sender>{SENDER_PATTERN}) (?P<kind>writes|asks|rules)"
                        r"(?:, under (?P<under>\[ap:[A-Z0-9]+\]))?|Dan (?P<dan>writes|asks|rules)): ")
LABEL_TAIL = re.compile(r"\((?:from (?P<from>.+?)(?: via (?P<via>Inbox-\d{3,}))?, not Dan"
                        r"|relayed by (?P<relay>Manager-Session-\d{3,4}(?:-[a-z])?)(?: via (?P<rvia>Inbox-\d{3,}))?)"
                        r"(?:; reply with (?P<reply>[^)]*))?\)\s*$")
WORKING_NOTES_RE = re.compile(r"^\s*(?:\[ap:[A-Z0-9]+\]\s*)?📁\s*Working notes\b")
# Dan's relayed ruling carries his words only; what the relaying Manager adds sits below them in the same message,
# under this label (--adds-file; the inbox agent's `(adds)` line), so each part's authority is recorded separately.
ADDS_LABEL = "Manager-Session-{nnn} adds (its reading, not Dan's): "
QUOTED = re.compile(r'"[^"\n]{2,}"|“[^”]{2,}”|«[^»]{2,}»|^[ \t]*>[ \t]*\S', re.MULTILINE)
UNQUOTED_RULES = ("⚠️  This --rules text quotes nothing. A `Dan rules:` steer carries Dan's own words, quoted, and "
                  "at most one plain sentence of what they decide; anything you add goes in --adds-file (labelled as "
                  "yours) or in a separate --asks. Not refused: it is sent as written.")


def unquoted_rules_warning(text: str) -> str | None:
    """The warning for a relay of Dan's ruling whose text quotes nothing ("…", “…”, «…» or a > line), else None.
    A warning, never a refusal: the text may still be his, and the Manager decides."""
    return None if QUOTED.search(text or "") else UNQUOTED_RULES


# @beacon[
#   id=oc_steer@dans_words,
#   slice_labels=opc-basic,opc-html-report,
#   kind=ast,
#   comment=The one test of whether a composed message carries Dan's own words: its label head is Dan's (Dan rules: or Dan writes:; the older Dan asks: too), however it came (a Manager's or its fork's relay, the inbox agent's, a terminal). Shared by the steer's default record into a program and the report door's gather; every other sender's label is never his.,
# ]
def dans_words(message: str) -> bool:
    """Does this composed message carry Dan's own words by its label (`Dan rules:` / `Dan writes:`)? Read off
    LABEL_HEAD alone, so the steer's default record and the report door's gather (oc_html) can never disagree."""
    m = LABEL_HEAD.match(message or "")
    return bool(m and m.group("dan"))


def manager_sent(message: str, who: dict | None) -> bool:
    """A Manager's own composed head, or its fork/forklift's session head from the known sender identity.
    Never infer a Manager from body text, and never treat an automated label as its calling Manager."""
    m = LABEL_HEAD.match(message or "")
    sender = m.group("sender") if m else None
    if not sender:
        return False
    if sender.startswith("Manager-Session-"):
        return True
    return bool(oc_managers.kind_of(who) == "session" and (who or {}).get("fork")
                and sender == who.get("label"))


def _record_by_default(args: argparse.Namespace, message: str, manager: dict | None,
                       who: dict | None = None) -> str:
    """Dan's words and Manager steers into a program (Conductor or worker, either backend) are recorded by default.
    A Manager target, a standing agent's page and every other sender keep the flag as given.
    Sets args.record → the `kind:` line's tail; Dan's words remain a separate report-gather test."""
    if args.record:
        return " · --record"
    if manager or getattr(args, "standing_page", False):
        return ""
    dan = dans_words(message)
    if not dan and not manager_sent(message, who):
        return ""
    args.record = True
    return " · recorded (Dan's words always are)" if dan else " · recorded (Manager steers always are)"


def _primary_manager_stamp() -> str | None:
    """The primary Manager's Room stamp ('NNN' or 'NNN-x'), or None; delegates to oc_common."""
    from oc_common import primary_manager_session
    return primary_manager_session()


def manager_session_number(args: argparse.Namespace) -> str:
    """--session → Room's primary holder → prompt. Zero-padded to three digits. Never guessed."""
    return manager_session_and_source(args)[0]


# @beacon[
#   id=auto-beacon@manager_session_and_source-qsus,
#   role=manager_session_and_source,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reads the default Manager stamp from Room's primary holder and marks it CONFIG_SOURCE so verification keeps its established treatment (sub-session guard included); an explicit --session is normalized and preserved, and --remember is retired without any .oc_config.json write.,
# ]
def manager_session_and_source(args: argparse.Namespace) -> tuple[str, str]:
    """(NNN, where it came from: '--session' · CONFIG_SOURCE · 'prompt'). CONFIG_SOURCE marks the default stamp
    read from Room's primary holder (not a deliberate --session), which is how verification still tells the two
    apart and keeps its sub-session guard; nothing here reads or writes .oc_config.json."""
    if getattr(args, "remember", False):
        raise SystemExit("manager_session is absorbed into Room.holder('primary'); --remember is retired (pass "
                         "--session NNN to override for one command).")
    raw = getattr(args, "session", None)
    source = "--session"
    if raw is None:
        raw = _primary_manager_stamp()
        source = CONFIG_SOURCE
    if raw is None:
        if not sys.stdin.isatty():
            raise SystemExit("Manager session number unknown: give --session NNN; stdin is not a terminal so I "
                             "will not prompt")
        raw = input("Manager-Session number (e.g. 029): ").strip()
        source = "prompt"
        if not raw:
            raise SystemExit("no Manager session number given")
    try:
        nnn = normalize_session_id(raw)   # '084' · a sub-session '084-b' (never rewritten; see oc_common)
    except ValueError:
        raise SystemExit(f"Manager session number '{raw}' ({source}) is not NNN or NNN-x (e.g. 084, 084-b)")
    return nnn, source


def close_relayed_ask(text: str) -> str:
    """A relay ('Routed here by') carries the close line the Conductor reads.

    Missing it, the line is added before the label, so a late answer cannot name a fork that has
    ended. A steer that already carries the line is unchanged. Not a relay: unchanged."""
    if RELAY_MARKER not in (text or "") or "never name the fork as that launcher" in text:
        return text
    return text.rstrip() + "\n\n" + RELAY_CLOSE


# @beacon[
#   id=oc_steer@compose,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one composer of LABEL_HEAD … LABEL_TAIL: sender None relays Dan; otherwise SENDER speaks for itself. Seat allocator writes: has its own suffix and may carry its registered page as a reply route in an inbox notice. The memory's Desk (Desk-NNN) speaks as itself with `rules, under` its standing permission, or writes, never Dan's. `via` keeps the primary's own head and names the inbox in the tail. `adds` puts the relaying Manager's own reading below Dan's words under ADDS_LABEL. A worker reminder sits just before the suffix.,
# ]
def compose(text: str, rules: bool, nnn: str | None, worker_reminder: bool = False, *, sender: str | None = None,
            under: str | None = None, reply: str | None = None, reminder: str | None = None,
            via: str | None = None, adds: str | None = None) -> str:
    """One message in the label grammar. `sender` None: Dan's word relayed by Manager-Session-`nnn`; else that sender's
    own (`under`: the delegation a Manager rules under). `rules` False: WRITES, a message of any kind (a question,
    information, an answer), never a ruling. `reply`: the oc.sh line that reaches the sender, when known.
    `via`: the inbox agent that relays these words unchanged. `adds`: what the relaying Manager adds to Dan's words,
    below them under ADDS_LABEL, inside the same head and tail; from a sender speaking for itself it is one more
    paragraph of that sender's own message."""
    if adds and adds.strip():
        label = ADDS_LABEL.format(nnn=nnn) if sender is None else ""
        text = f"{text.rstrip()}\n\n{label}{adds.strip()}"
    verb = "rules" if rules else WRITES
    hint = _reply_hint(reply)
    route = f"; reply with {hint}" if hint else ""
    through = f" via {via}" if via else ""
    if sender is None:
        prefix, suffix = f"Dan {verb}: ", f"(relayed by Manager-Session-{nnn}{through}{route})"
    else:
        prefix = f"{sender} {verb}" + (f", under {under}" if under else "") + ": "
        suffix = f"(from {sender}{through}, not Dan{route})"
    if worker_reminder:
        # a worker dispatched before check 14 existed has no clause telling it what to do with a steer;
        # the reminder makes the message self-describing at the cost of one line
        return f"{prefix}{text}\n\n{reminder or WORKER_REMINDER}\n{suffix}"
    if "\n" in text:
        return f"{prefix}{text}\n\n{suffix}"
    return f"{prefix}{text} {suffix}"


def compose_manager(text: str, rules: bool, sender: str | None, reopen: str | None = None, *, label: str | None = None,
                    reply: str | None = None, under: str | None = None, adds: str | None = None) -> str:
    """A steer to a Manager session, labelled as the sender's and never as Dan's; a Manager's --rules relays an actual
    ruling of Dan's (--under: its own, under that delegation), with `adds` (its own reading) below his words.
    `reopen` prepends a target status line or the current primary's instruction to reopen a closed page; the suffix
    says how to reply. `label`/`reply`: a non-Manager sender's (oc_managers.identity_of), which never rules."""
    body = f"{reopen}\n\n{text}" if reopen else text
    if label:
        return compose(body, False, None, sender=label, reply=reply, adds=adds)
    route = f"oc.sh steer --manager {sender}"
    if rules and not under:
        return compose(body, True, sender, reply=route, adds=adds)
    return compose(body, rules, sender, sender=f"Manager-Session-{sender}", under=under, reply=route, adds=adds)


def identify() -> dict:
    """The calling session's identity (oc_managers.caller_identity): who the message is from."""
    return oc_managers.caller_identity()


STEER_KINDS = {"rules": "relay", "writes": "steer", "asks": "question"}
"""A composed label's verb → the send kind (contract [ap:CLOD2S] §1c), read off the message this script composed."""


# @beacon[
#   id=oc_steer@steer_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The send stamp of one steer: LABEL_HEAD rules → relay, writes → steer, asks → question; no label → null. Seat allocator's composed label stamps sender allocator and sender_kind allocator, and Sentinel tripwire's sender tripwire and sender_kind script, the memory's Desk's own label sender Desk-NNN and sender_kind script, Standing seats' and the Switchboard's sender engine and sender_kind script, and the inbox's relay of the primary's answer (a `via Inbox-NNN` tail) sender Inbox-NNN and sender_kind inbox, independently of the calling session (the engine's keeper sends relays); every other sender keeps its caller identity. Carried in OpenCode metadata and capable Claude receipts; a stamp problem warns once and never stops the steer.,
# ]
def steer_stamp(message: str, who: dict | None, *, say: bool = True) -> dict:
    import oc_stamp
    m = LABEL_HEAD.match(message or "")
    kind = STEER_KINDS.get((m.group("kind") or m.group("dan")) if m else None)
    if m and m.group("sender") == ALLOCATOR_SENDER:
        sender, sender_kind = "allocator", "allocator"
    elif m and m.group("sender") == TRIPWIRE_SENDER:
        sender, sender_kind = "tripwire", "script"
    elif m and m.group("sender") in (STANDING_SENDER, SWITCHBOARD_SENDER):
        sender, sender_kind = "engine", "script"
    elif m and re.fullmatch(r"Desk-\d{3,}", m.group("sender") or ""):
        sender, sender_kind = m.group("sender"), "script"
    elif (tail := LABEL_TAIL.search(message or "")) and (tail.group("via") or tail.group("rvia")):
        # the inbox's relay of the primary's answer (`via Inbox-NNN` in its tail), whichever process sends it (the
        # engine's keeper, or the inbox's own `tick --now`): the watches read its wake cause as `relay` (spec §15.2)
        sender, sender_kind = tail.group("via") or tail.group("rvia"), "inbox"
    else:
        try:
            sender, sender_kind = oc_stamp.sender_of(who if who is not None else identify())
        except Exception:  # noqa: BLE001 — who sent it is telemetry; it never stops a steer
            sender, sender_kind = "terminal", "unknown"
    stamp, warnings = oc_stamp.send_stamp(kind=kind, sender=sender, sender_kind=sender_kind)
    if say and (line := oc_stamp.warning_line(warnings, "send stamp")):
        print(line, flush=True)
    return stamp


def manager_reply(nnn: str | None) -> str:
    """The reply route a Manager's own message to a program carries: `oc.sh steer --manager NNN`, or the bare
    `oc.sh steer --manager` (the Manager on duty) while the inbox agent covers and NNN is a primary, so that a
    program's reply to the primary is batched like every other message instead of waking it at once."""
    if nnn and "-" not in str(nnn):
        try:
            import oc_inbox_agent
            if oc_inbox_agent.target(check_host=False):
                return "oc.sh steer --manager"
        except Exception:  # noqa: BLE001 - an unreadable inbox state keeps today's route
            pass
    return f"oc.sh steer --manager {nnn}"


_CANONICAL_ADDR = re.compile(r"^(?:role:[a-z][a-z0-9_]*|(?:program|socket):\[ap:[A-Za-z0-9]+\]|session:\S+)$", re.I)


def _reply_hint(reply: str | None) -> str | None:
    """Format a bare canonical reply address (`socket:[ap:S]`, `program:[ap:P]`, `role:<r>`, `session:<id>`) as a
    runnable `oc.sh steer "..."` tail for prose messages; leave existing command strings and empty values untouched."""
    if not reply:
        return reply
    raw = str(reply).strip()
    if _CANONICAL_ADDR.fullmatch(raw):
        return f'oc.sh steer "{raw}"'
    return reply


def voice(who: dict | None, rules: bool, nnn: str | None, under: str | None = None, *, to_worker: bool = False,
          allocator: bool = False, relay: dict | None = None) -> dict:
    """How a program steer from this caller is labelled → {sender, under, reply, reminder, kind, via} for compose. A
    Manager (or a caller with no session id, or a Manager's fork) relays Dan's ruling with --rules alone; a Manager's
    --asks and --rules --under are its own; any other known sender speaks for itself. A worker target gets no reply
    route to a Manager (a worker reaches no Manager), and an owner's reminder line from its Conductor or lead. Any other
    session (one known only by its id included) speaks for itself and never relays Dan's ruling. The inbox agent's one
    ruling, --rules --under INBOX_PERMISSION, is its own label under that permission. The memory's Desk (--desk NNN)
    is Desk-NNN, its ruling only under DESK_PERMISSION, never Dan's.
    --allocator always speaks as Seat allocator, with no delegation or reply route, regardless of caller.
    `relay` (the inbox agent's fan-out, from code only: {number, via, dan, under}) is the primary's own label, the
    words and authority it wrote in its batch reply, with the inbox named in the tail and the Manager on duty as the
    reply route."""
    if relay:
        number, via = relay["number"], relay["via"]
        if relay.get("dan"):
            return {"sender": None, "under": None, "reply": None, "reminder": WORKER_REMINDER, "via": via,
                    "kind": f"Dan rules · relayed by Manager-Session-{number} via {via}"}
        sender, ruled = f"Manager-Session-{number}", relay.get("under")
        return {"sender": sender, "under": ruled, "reply": None if to_worker else "oc.sh steer --manager",
                "reminder": WORKER_REMINDER, "via": via,
                "kind": f"{sender} {'rules, under ' + ruled if ruled else WRITES} · the primary's own words, via {via}"}
    if allocator:
        return {"sender": ALLOCATOR_SENDER, "under": None, "reply": None, "reminder": WORKER_REMINDER,
                "kind": f"{ALLOCATOR_SENDER} {WRITES} · its own, not Dan's"}
    kind = oc_managers.kind_of(who)
    fork = kind == "session" and bool((who or {}).get("fork"))   # a Manager's fork acts as its Manager
    relays = (kind in ("manager", "unknown") or fork) and rules and not under
    if relays or kind == "unknown":
        return {"sender": None, "under": None, "reply": None, "reminder": WORKER_REMINDER,
                "kind": f"Dan {'rules' if rules else WRITES} · relayed by Manager-Session-{nnn}"}
    if kind == "manager":
        sender = f"Manager-Session-{nnn}"
        return {"sender": sender, "under": under, "reply": None if to_worker else manager_reply(nnn),
                "reminder": WORKER_REMINDER,
                "kind": f"{sender} {'rules, under ' + under if under else WRITES} · its own, not Dan's"}
    if kind == "inbox" and rules and under == INBOX_PERMISSION:
        return {"sender": who["label"], "under": under, "reply": _reply_hint(who.get("reply")), "reminder": WORKER_REMINDER,
                "kind": f"{who['label']} rules, under {under} · its own, under Dan's standing permission (never "
                        "Dan's or the primary's)"}
    if kind == "desk":
        return {"sender": who["label"], "under": under if rules else None, "reply": _reply_hint(who["reply"]),
                "reminder": WORKER_REMINDER,
                "kind": f"{who['label']} {'rules, under ' + under if rules else WRITES} · the memory's Desk: a proxy "
                        "ruling for Dan, never Dan's"}
    owner = kind in ("conductor", "worker", "lead seat")
    return {"sender": who["label"], "under": None, "reply": _reply_hint(who.get("reply")),
            "reminder": OWNER_REMINDER if owner else WORKER_REMINDER,
            "kind": f"{who['label']} {'rules' if rules else WRITES} · its own, not Dan's"}


def rules_refusal(who: dict | None, program: str | None, *, target_program: str | None = None,
                  target_parent: str | None = None, under: str | None = None) -> str | None:
    """Why this caller's --rules may not go to this program target (None: it may). A Conductor rules only its own
    program's sessions; a worker or lead seat only its own helper; a helper no one; a session known only by its id
    (its own record unread) no one. Only a Manager relays Dan's ruling (its fork as it, and a caller with no session id
    is Dan's own terminal): any other session's is refused. The inbox agent rules only under INBOX_PERMISSION (`under`,
    Dan's standing permission to decide halts), and only while it is the current, not stood-down, inbox agent."""
    kind = oc_managers.kind_of(who)
    if kind == "inbox":
        mine = (who or {}).get("inbox") or {}
        if under == INBOX_PERMISSION and mine.get("current") and not mine.get("stopped"):
            return None
        why = ("only the current inbox agent rules" if under == INBOX_PERMISSION else
               f"it rules only under Dan's standing permission, --rules --under \"{INBOX_PERMISSION}\" (a halt the "
               "halt bar clearly answers)")
        return (f"{who.get('label') or 'the inbox agent'} cannot rule here: {why}; every other decision reaches a "
                "program only as the primary's own words, fanned out by `oc.sh inbox_agent tick`/`collect`. Hold it "
                "for the batch, or send your own words as a message instead (--asks)")
    if (who or {}).get("unread"):
        return (f"{who['label']}'s own session record could not be read, so it is known only by its id and its ruling "
                "can be labelled neither as Dan's nor as a Manager's: send it as a message instead (--asks), or again "
                "once its record reads")
    if kind == "session" and not who.get("fork"):
        return (f"only a Manager may relay a ruling of Dan's, and {who.get('label') or 'this session'} is not a "
                "Manager: send it as a message instead (--asks)")
    if kind == "conductor":
        mine = oc_backend.ap_core(who.get("program"))
        for other in (program, target_program):
            if other and oc_backend.ap_core(other) != mine:
                return (f"{who['label']} rules only its own program's sessions, and this one belongs to {other}: "
                        "send it as a message instead (--asks)")
        return None
    if kind in ("worker", "lead seat"):
        if target_parent and target_parent == who.get("conversation"):
            return None
        return (f"a {kind} rules no one but its own helper: send it as a message instead (--asks), or ask your "
                f"Conductor with `oc.sh ask \"{who.get('program') or '[ap:PROG]'}\" --max 540`")
    if kind == "helper":
        return "a helper rules no one: send it as a message instead (--asks)"
    return None


async def program_record_home(program: str) -> tuple[str, str]:
    """Where a program's Conductor-level steer record goes → (parent, where): the root's first child whose title starts
    `📁 Working notes` (cache-only, the light HTTP client), else the root itself (also when the cache cannot be read)."""
    try:
        async with WorkflowyHTTP() as wf:
            _, kids = await cached_children(wf, program)
    except Exception:  # noqa: BLE001 — a record home is never the reason a steer fails
        return program, program
    hit = next((k for k in kids if WORKING_NOTES_RE.match(k.get("name") or "")), None)
    return (hit["uuid"], f"📁 Working notes {hit['uuid'][:8]} of {program}") if hit else (program, program)


# @beacon[
#   id=oc_steer@is_worker_session,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Recognize direct-steer workers by parentage or the registry's is_seat trait with historical non-Conductor fork compatibility; existing idle force reminder and socket-record behavior is unchanged.,
# ]
def is_worker_session(session: dict) -> bool:
    """A direct-steer target: a child session (parentID), or a seat the scripts started as a TOP-LEVEL session
    (the registry's is_seat trait), which has no parentID. Legacy non-Conductor forks remain readable."""
    from session_kinds import has_trait
    md = session.get("metadata") or {}
    kind = md.get("kind")
    return (bool(session.get("parentID")) or has_trait(kind, "is_seat")
            or (kind == "fork" and md.get("fork_source") != "conductor"))


def seat_socket(session: dict) -> str | None:
    """The socket a script-started seat was given (its metadata `socket`), as an [ap:X] handle; None when absent."""
    raw = str((session.get("metadata") or {}).get("socket") or "").strip()
    if not raw:
        return None
    if raw.startswith("[ap:"):
        return raw
    import re
    return f"[ap:{raw}]" if re.fullmatch(r"[A-Z0-9]{4,}", raw) else raw   # a bare AP core; a UUID stays as given


def worker_agent(session: dict) -> str | None:
    """A worker session's agent from its typed `agent` field (or metadata `agent`); None when absent."""
    if session.get("agent"):
        return str(session["agent"])
    md = session.get("metadata")
    if isinstance(md, dict) and md.get("agent"):
        return str(md["agent"])
    return None


# @beacon[
#   id=auto-beacon@find_worker_socket-88kk,
#   role=find_worker_socket,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Place a worker steer by regex-reading canonical ConductorState in_flight sockets using its sole row or unique agent-name match; ambiguity falls back to root placement. This legacy placement heuristic is not typed session-to-socket identity.,
# ]
async def find_worker_socket(program: str, session: dict) -> tuple[str | None, str]:
    """Best-effort: the socket AP the worker is filling, from ConductorState `in_flight` rows.

    → (socket handle or None, one-line explanation). Never raises: a failed lookup means root placement.
    Matching: exactly one in_flight row → it; several → the one whose `agent:` equals the worker's @agent;
    otherwise None (ambiguous — say so, place at the root).
    """
    import re
    try:
        async with Workflowy() as wf:
            kids = await wf.children(program)
            _, root_note = await wf.read_note(program)
            # MasterSpec §9.2: the root's state pointer, else the one child titled ⚙️ ConductorState ·
            cs, _, _, error = state_node({"id": program, "note": root_note},
                                         [{**k, "id": k.get("uuid"), "parent_id": program} for k in kids])
            if error:
                return None, f"ConductorState: {error}"
            if not cs:
                return None, "no ConductorState among the root's children"
            _, note = await wf.read_note(cs["uuid"])
    except Exception as e:  # noqa: BLE001
        return None, f"ConductorState lookup failed: {str(e)[:120]}"
    block = re.search(r"^\s*in_flight\s*:\s*\n((?:[ \t]+.*\n?)+)", note, flags=re.M)
    if not block:
        return None, "ConductorState has no in_flight rows"
    rows: list[tuple[str, str | None]] = []
    for line in block.group(1).splitlines():
        sm = re.search(r"socket\s*:\s*\"?(\[ap:[A-Z0-9]+\])", line)
        if not sm:
            continue
        am = re.search(r"agent\s*:\s*\"?([A-Za-z0-9._-]+)", line)
        rows.append((sm.group(1), am.group(1) if am else None))
    if not rows:
        return None, "in_flight rows carry no socket handles"
    if len(rows) == 1:
        return rows[0][0], f"the one in_flight socket ({rows[0][1] or 'agent unknown'})"
    agent = worker_agent(session)
    hits = [s for s, a in rows if agent and a == agent]
    if len(hits) == 1:
        return hits[0], f"in_flight row whose agent matches the worker's @{agent}"
    return None, f"{len(rows)} in_flight sockets and no unique agent match (worker @{agent or '?'})"


async def _meta_program_now(program: str) -> tuple[object | None, str]:
    """Narrow Meta seam for resolve_conductor: returns (ProgramView, "") when Meta answers, (None, "not_found")
    on NoSuchProgram, or (None, "unavailable (...)") when Meta is absent or fails rather than raising."""
    try:
        import oc_meta
        from engine.meta import NoSuchProgram
    except Exception as e:  # noqa: BLE001 — Meta absent/unimportable: degrade cleanly
        return None, f"unavailable ({type(e).__name__}: {str(e)[:120]})"
    try:
        return await oc_meta.program_now(program), ""
    except NoSuchProgram:
        return None, "not_found"
    except Exception as e:  # noqa: BLE001 — Meta read unavailable: degrade cleanly
        return None, f"unavailable ({type(e).__name__}: {str(e)[:120]})"


def _all_room_tenures(scope: str) -> list[dict]:
    """Every seats_tenures row for one program, drained fail-closed through oc_common.all_tenures."""
    from engine.room import Room
    from oc_common import all_tenures
    room = Room.open()
    try:
        rows = all_tenures(room, scope, index_only=True)
    finally:
        room.store.close()
    return [{**row, "execution": {"backend": row.get("backend"), "id": row.get("session")}}
            for row in rows]


# @beacon[
#   id=auto-beacon@resolve_conductor-0hda,
#   role=resolve_conductor,
#   slice_labels=opc-basic,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=Legacy Meta fallback for isolated tests and explicit targets (OpenCode, Claude, or Antigravity agy-): resolves the program's acting Conductor across all 3 backends through _meta_program_now without _agy_without_meta_feed or --sid error remedies (production CLI paths route through Seats.resolve in run()).,
# ]
async def resolve_conductor(program: str, explicit_sid: str | None, sessions: list[dict] | None,
                            oc_error: str | None = None) -> tuple[dict, str, str, dict | None]:
    """→ (session, root_name_line, program short name, registry row ``{number, session}`` or None). The session is an
    OpenCode session dict, a Claude Code target (`backend: claude`), or an Antigravity target (`backend: antigravity`).
    Without --sid the Conductor is Meta's one answer, read now through `_meta_program_now`: ``program(p, fresh=True)``
    through ``rules.acting_conductor``, the newest bound registry row, if its backend reports its session live (never
    an older row), and UNKNOWN while that backend cannot be read (R9 as amended). When Meta is absent/unavailable,
    degrades cleanly instead of raising.
    sessions None = this run's OpenCode read failed (oc_error says why): a Claude or Antigravity Conductor is still
    steered; an OpenCode one, or none, is refused as OpenCode unavailable.
    An explicit root read also records registry evidence for a legacy Conductor's resume stamp."""
    by_id = sessions_by_id(sessions) if sessions is not None else {}
    root_name = ""
    row = None
    if explicit_sid:
        if is_agy_handle(explicit_sid):
            s = agy_target(explicit_sid)
        elif is_claude_handle(explicit_sid):
            s = claude_target(explicit_sid)
        elif sessions is None:
            raise SystemExit(f"OpenCode unavailable: {oc_error}")
        else:
            s = resolve_sid_prefix(explicit_sid, sessions)
        # still read the root (for --record naming); tolerate Workflowy being down
        try:
            async with Workflowy() as wf:
                root_name, root_note = await wf.read_note(program)
        except Exception as e:  # noqa: BLE001
            print(f"(note: Workflowy root read failed, naming falls back to the handle: {str(e)[:120]})")
        s = {**s, '_program_conductor': any(t.get("session") == s['id'] for t in _all_room_tenures(program))}
        return s, root_name, program_short_name(root_name, program), None
    view, meta_status = await _meta_program_now(program)
    if meta_status.startswith("unavailable"):
        raise SystemExit(f"{program}: Meta {meta_status}")
    if view is None or not view.tenures:
        from engine.meta.views import format_coverage, source_silent
        wf_cov = ((view.coverage if view else {}) or {}).get("workflowy")
        wf_silent = view is not None and source_silent(view, "workflowy")
        raise SystemExit(f"{program}: " + (f"its root could not be read ({format_coverage(wf_cov)})" if wf_silent
                                           else "no `sessions` registry rows in the root note"))
    from engine.meta.rules import acting_conductor
    current, why = acting_conductor(view)   # Meta's one answer, from its own fresh read of its backends (R9)
    root_name = view.name or ""
    if current is None and sessions is None:
        raise SystemExit(f"OpenCode unavailable: {oc_error}")
    if current is None:
        listing = "\n".join(f"  -{int(t.get('number') or 0):03d} sid={t.get('session') or 'null'} state={t.get('state')}"
                            for t in view.tenures)
        raise SystemExit(f"{program}: no registry row has a LIVE session ({why}):\n{listing}")
    row = {"number": int(current.get("number") or 0), "session": current["session"]}
    if is_agy_handle(current["session"]):
        # the program's current Conductor runs on Antigravity: never fall back to an older OpenCode or Claude row
        return agy_target(current["session"]), root_name, program_short_name(root_name, program), row
    if is_claude_handle(current["session"]):
        # the program's current Conductor runs on Claude Code: never fall back to an older OpenCode row
        return claude_target(current["session"]), root_name, program_short_name(root_name, program), row
    if sessions is None:   # an OpenCode Conductor, and this run cannot read OpenCode to reach it
        raise SystemExit(f"OpenCode unavailable: {oc_error}")
    if current["session"] not in by_id:
        raise SystemExit(f"{program}: Meta names -{row['number']:03d} ({current['session']}), but this run's OpenCode "
                         "session list does not hold it")
    return by_id[current["session"]], root_name, program_short_name(root_name, program), row


# ----------------------------------------------------------------------------- Claude Code targets


def claude_target(handle: str) -> dict:
    """A Claude Code session to steer: {id, backend, title, host, record}. The id goes through the exact `cc-` router
    (oc_backend.resolve_claude_id), never OpenCode's resolver. A host that is restarting is waited out (§10.2: this is
    a required execution caller, so the wait has no elapsed cutoff); only a host that still cannot be reached stops the
    command here, nothing sent."""
    try:
        host = oc_claude.connect(require_seats=False, wait=True)
        eid = oc_backend.resolve_claude_id(handle, host)
        record = host.call("state", execution_id=eid, wait=True)
    except oc_backend.SeatError as e:
        raise SystemExit(f"{e}\n(nothing sent: the Claude host must answer before a Claude session can be steered)") \
            from None
    return {"id": eid, "backend": "claude", "title": (record.get("labels") or {}).get("title") or "",
            "host": host, "record": record}


def claude_recovery(host, eid: str, record: dict, *, wait: bool | None = None) -> dict | None:
    """The record's pending automatic recovery as the host stores it (status scheduled · claimed · accepted …), or None.
    `wait` is the host call's policy: None inherits the connection's (a required path waits a host restart out);
    a per-lap observer passes False so a gap costs one fast attempt, never a hidden wait inside its own --max."""
    rid = record.get("pending_recovery")
    if not rid:
        return None
    return next((r for r in host.call("recoveries", execution_id=eid,
                                      **({} if wait is None else {"wait": wait})) or []
                 if r.get("recovery_id") == rid), None)


def _turn_reason(record: dict) -> str | None:
    """The host's own-turn gate (claude_headless.host.own_turn_busy, imported so the two never drift) in a steer's
    words, or None when its own turn is closed. Background tasks never count: they never block a message."""
    from claude_headless.host import own_turn_busy
    if not own_turn_busy(record):
        return None
    native = record.get("native_session_state")
    if native == "requires_action":
        return "mid-turn: a permission request inside its turn is being answered"
    if native == "running":
        return "mid-turn: working on its own turn"
    return "its turn state is not known yet (no native state published)"


def _escalation_notice(record: dict) -> str | None:
    escalations = record.get("pending_escalations") or []
    if not escalations:
        return None
    return (f"{len(escalations)} open escalation(s) go on this message's receipt, not a block "
            f"(`oc.sh seat info {record.get('execution_id')}`, then `oc.sh seat resolve …`)")


# @beacon[
#   id=oc_steer@claude_gate,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Can a steer reach a Claude session now? The host's Send gate read off one record: open (idle or waiting in background; supersedes a scheduled recovery) · resume (process ended) · wait (own turn open: --queue) · refuse (unknown ownership, failed launch; a Manager unless manager=True, the --manager path that applied the steering rules). An open escalation is noted, never a refusal (the host records it on the receipt). A pending input no process will answer (stuck: withheld, or uncertain while it is not working; item 108) is named with its release, and the message still goes as a steer.,
# ]
def claude_gate(record: dict, recovery: dict | None = None, *, steers: bool = True,
                records_escalations: bool = True, manager: bool = False,
                stuck: list[dict] | None = None) -> tuple[str, str]:
    """Whether a message can reach this Claude Code session now (see _claude_gate). Open escalations never refuse: the
    sender is their addressee, so the host records them on the message's receipt; the reason says so.
    `records_escalations=False` (oc_claude.host_records_escalations: a host started before that change) keeps the old
    host's refusal until Dan's next guarded host restart. `manager=True`: the caller applied the steering rules
    between Managers (run_manager), so a Manager conversation is gated like any other; every other caller refuses one.
    `stuck` (oc_claude.undelivered, read by a caller holding the host) names the pending inputs no process will answer
    as they stand; none given, the gate reads the record alone, as before."""
    verdict, reason = _claude_gate(record, recovery, steers=steers, manager=manager, stuck=stuck)
    escalations = record.get("pending_escalations") or []
    if escalations and verdict in ("open", "steer", "resume") and not records_escalations:
        return "refuse", (f"{len(escalations)} escalation(s) await a disposition, and this Claude host (started before "
                          "escalations stopped blocking a seat's Send; that activates at Dan's next guarded host "
                          f"restart) withholds every message until then: `oc.sh seat info {record.get('execution_id')}`, "
                          "then `oc.sh seat resolve … --incident … --note …`")
    esc = _escalation_notice(record)
    if esc and verdict in ("open", "steer", "resume"):
        reason += f" · {esc}"
    return verdict, reason


def _claude_gate(record: dict, recovery: dict | None = None, *, steers: bool = True,
                 manager: bool = False, stuck: list[dict] | None = None) -> tuple[str, str]:
    """Whether a message can reach this Claude Code session now: the host's own Send gate (NativeSession.send) read
    off one host record, plus what waiting would or would not fix. → (verdict, plain reason):
      open    the host accepts a message now: idle, or its own turn closed while it waits on background tasks (a
              Conductor's `oc_seat.sh wait`; they never block a message), or a still-scheduled automatic recovery,
              which the message supersedes (the host cancels that `continue`)
      resume  its process has ended: the host resumes the same conversation (same id), then the message is sent
      steer   its own turn is open (an input is being answered): the host's steer queues the message for its next
              tool step (`steers=False`, a host that predates the steer, turns this into `wait`). Also when its pending
              input will not be answered as it stands (`stuck`, item 108: withheld, or uncertain while it is not
              working): the reason names that input and its release, and the steer reaches the session now.
      wait    it is starting, closing, reading back settings or sending a recovery's `continue` (or, its turn
              closed or the host predating the steer, inside a native API retry): the host withholds the message
              until that clears; --queue waits for it
      refuse  nothing a wait fixes: unknown ownership, a failed launch, a positive settings mismatch, or a Manager
              when `manager` is False (only `oc.sh steer --manager` reaches one, under the steering rules)."""
    eid = record.get("execution_id")
    owner, state = record.get("owner"), record.get("state")
    if record.get("role") == "Manager" and not manager:
        return "refuse", ("a Manager conversation: only `oc.sh steer --manager` reaches one, under the steering rules "
                          "(`oc.sh managers`)")
    if record.get("infrastructure_error") or record.get("incident_unpersisted"):
        return "refuse", f"the host reports a durability failure for it (`oc.sh seat info {eid}`)"
    if owner == "unknown" or state == "ownership_unknown":
        return "refuse", ("ownership unknown: the host lost sight of its process (a host restart or crash); no second "
                          "writer until the host reconciles it")
    if state in ("launch_failed", "launch_blocked") or record.get("settings_mismatch"):
        return "refuse", f"its launch did not complete ({state}{', settings mismatch' if record.get('settings_mismatch') else ''})"
    rid = record.get("pending_recovery")
    if owner == "gone":
        if rid:
            return "wait", (f"the host is recovering it (automatic recovery {rid}, "
                            f"{(recovery or {}).get('status') or 'pending'}): it resumes and sends one `continue` first")
        if not record.get("last_input_uuid"):
            return "refuse", "it never received a first message (never started)"
        return "resume", f"its process has ended ({state}): the host resumes the same conversation first"
    if owner == "draining" or state == "input_closing" or record.get("stdout_eof"):
        return "wait", "its process is closing (it can be resumed once closed)"
    if state in ("launching", "initializing"):
        return "wait", CLAUDE_STARTING
    if state != "ready":
        return "refuse", f"state {state}, owner {owner}"
    if record.get("setting_control_pending"):
        return "wait", "a settings readback is pending"
    status = (recovery or {}).get("status")
    if rid and status in ("claimed", "accepted"):
        return "wait", f"an automatic recovery ({rid}) is sending its `continue` right now"
    if stuck:   # item 108: its pending input will not be answered as it stands; the steer is the way in (never resent)
        turn = ("; ".join(oc_claude.undelivered_line(record, receipt) for receipt in stuck) +
                " · this message goes in as a steer, which reaches it now, without that input's words")
    else:
        turn = "mid-turn: answering an accepted message" if record.get("pending_message_uuids") else _turn_reason(record)
    # A native API retry withholds an ordinary send, never a steer into the open turn: Claude Code holds the steer
    # through the retry and hands it to the model at its next tool step.
    if record.get("native_retry_active") and not (turn and steers):
        return "wait", "a native API retry is unsettled (the host withholds an ordinary message until its turn ends)"
    if turn:
        if not steers:
            return "wait", (f"{turn} (this Claude host predates mid-turn steering: it activates at Dan's next guarded "
                            "host restart)")
        return "steer", turn
    if rid:
        return "open", (f"an automatic recovery ({rid}, {status or '?'}) is scheduled: this message supersedes it (the "
                        "host cancels that `continue`), and the session reads the message instead")
    tasks = record.get("background_tasks") or {}
    if tasks or record.get("background_unsettled"):
        return "open", (f"its own turn is closed, waiting in the background on {len(tasks) or 'unsettled'} task(s): "
                        "it reads the message now, and its background waits keep running")
    return "open", "idle: it reads the message now"


def claude_waiting_in_background(record: dict) -> bool:
    return bool(record.get("background_tasks") or record.get("background_unsettled"))


def _host_gap(e: oc_backend.SeatError) -> bool:
    """A Claude host gap (a restart, not a refusal about the session): there is no host to connect to, or a reply was
    lost after a possible write, or a read the Reader could not take (an observer's ReaderUnavailable: UNKNOWN, not
    lost, [ap:BQKQDF] items 92-93). A gap is UNKNOWN — never a verdict about the worker and never a resend."""
    return e.exit_code == oc_backend.EXIT_NO_HOST or e.exit_code == oc_backend.EXIT_UNKNOWN


def _resolve_on_thread(fn):
    """Run synchronous Seats/Meta fresh resolution off any active asyncio event loop so WorkflowyRecords._run
    (which invokes asyncio.run) never hits RuntimeError inside async oc_steer handlers."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return fn()
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn).result()


def _seats_resolve_fresh(handle: str, *, fallback_program: str | None = None):
    """Resolve any target through the single unified engine resolver Seats.resolve(..., meta=meta, fresh=True)."""
    def _go():
        import oc_meta
        from engine.seats import Seats
        meta = oc_meta.open_meta()
        seats = getattr(meta, "seats", None) or Seats(meta.store)
        try:
            return seats.resolve(handle, meta=meta, fresh=True, fallback_program=fallback_program)
        finally:
            if getattr(meta.store, "path", None) is not None:
                try:
                    meta.store.close()
                except Exception:  # noqa: BLE001
                    pass
    return _resolve_on_thread(_go)


def _manager_positional_handle(raw: str | None) -> str | None:
    """Map positional Manager/role addresses onto run_manager's handle vocabulary so policy.py and caps always apply."""
    low = str(raw or "").strip().strip("`'\"").lower()
    if low == "manager":
        return "current"
    if low in ("primary", "role:primary"):
        return "primary"
    if low in ("inbox", "role:inbox"):
        return "inbox"
    return None


def _expand_explicit_sid(explicit_sid: str, sessions: list[dict] | None, oc_error: str | None) -> str:
    """Expand short cc-/agy-/ses_ prefixes to full session ids before unified Seats.resolve lookup."""
    s = str(explicit_sid or "").strip()
    if s.lower().startswith("session:"):
        s = s[len("session:"):].strip()
    if is_agy_handle(s):
        if len(s) == 40 and re.fullmatch(r"agy-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", s, re.I):
            return s
        try:
            host = oc_agy.connect(wait=True)
            return oc_agy.resolve_id(s, host)
        except Exception:  # noqa: BLE001
            return s
    if is_claude_handle(s):
        if len(s) == 39 and re.fullmatch(r"cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", s, re.I):
            return s
        try:
            host = oc_claude.connect(require_seats=False, wait=True)
            return oc_backend.resolve_claude_id(s, host)
        except Exception:  # noqa: BLE001
            return s
    if sessions is not None:
        try:
            return resolve_sid_prefix(s, sessions)["id"]
        except SystemExit:
            return s
    return s


# @beacon[
#   id=oc_steer@claude_send,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Delivers one steer to an open Claude session: resume or switch first if needed, then one exact Send with the caller's stamp, optional preassigned message UUID and idle admission. Inside a keeper pass the resume's readiness watch is the caller's few seconds (oc_claude.pass_ready_budget), not READY_BUDGET's hour; any failure before the Send, or a Send never written, is oc_claude.NotSent. A lost reply reads the receipt and never resends.,
# ]
def claude_send(host, eid: str, verdict: str, record: dict, message: str, *, changes: dict | None = None,
                out=print, stamp: dict | None = None, only_if_idle: bool = False,
                message_uuid: str | None = None, budget: float | None = None) -> dict:
    """One delivery: `resume` → host resume (same conversation, same id) and wait until ready (READY_BUDGET; inside a
    keeper pass, `budget`, at most what remains on the pass's Claude host leg: oc_claude.pass_ready_budget); `changes`
    (a planned model/effort switch) → oc_claude.apply_switch, verified by readback; then oc_claude.deliver (one host
    Send with a fresh or preassigned message UUID, observed until Claude echoes it, for at most `budget` seconds when
    given, else oc_claude.deliver's own 120: the engine's Door passes a few seconds, so a keeper pass never waits on an
    acknowledgement and reads a later one by the message UUID; `only_if_idle` as oc_claude.deliver takes it). Raises
    oc_claude.NotSent when nothing of the message reached the host (a failure before the Send, or a Send never
    written), oc_backend.SeatBusy when an only-if-idle Send is refused, else oc_backend.SeatError."""
    try:   # everything before the Send: a failure here means nothing of this message reached the host
        if verdict == "resume":
            out(f"↻ {eid}: its process had ended; the host resumes the same conversation (same id) …")
            host.call("resume", execution_id=eid)
            record = oc_claude.wait_ready(host, eid, out=out, budget=oc_claude.pass_ready_budget(budget))
        if changes:
            record = oc_claude.apply_switch(host, eid, record, changes, why="oc_steer", out=out)
    except oc_backend.SeatBusy:
        raise
    except oc_backend.SeatError as error:
        raise oc_claude.not_sent(error) from None
    return oc_claude.deliver(host, eid, record["generation"], message, out=out, stamp=stamp,
                             **({"only_if_idle": True} if only_if_idle else {}),
                             **({"message_uuid": message_uuid} if message_uuid else {}),
                             **({"budget": budget} if budget is not None else {}))


def delivered_hook(manager: dict | None, conversation: str, message_id: str | None, detail: str) -> None:
    """Tell the caller's on_delivered (a Manager-target context's, from code only: the inbox agent's log and its batch
    reader) which conversation and message the send became; a hook failure is one printed line, never a resend."""
    hook = (manager or {}).get("on_delivered")
    if not hook:
        return
    try:
        hook({"conversation": conversation, "message_id": message_id, "target": (manager or {}).get("target"),
              "detail": detail})
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  delivered, but its delivery hook failed ({type(e).__name__}: {str(e)[:160]}); not resent")


def program_hooks(args: argparse.Namespace) -> dict | None:
    """A program steer's own exact-receipt hooks, from code only (the inbox's relay of a primary's answer line:
    oc_inbox_agent.relay_send sets ``on_dispatch`` and ``on_delivered``), in the shape dispatch_hook and delivered_hook
    read a Manager target's context; None when neither is set, so a steer from the command line is unchanged."""
    hooks = {k: getattr(args, k, None) for k in ("on_dispatch", "on_delivered")}
    return hooks if any(hooks.values()) else None


# @beacon[
#   id=oc_steer@program_digest,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=The Switchboard's digest on a steer to a program's Conductor (spec VXED27 §17, §23.1): engine.switchboard.digest.attach puts the program's queued lines inside the composed message, before its label's tail (named by the program when only --program chose the Conductor, else by Meta's current Conductor), and, given the steer's own send stamp, a Manager's word (manager, dan, relay, unknown) suspends the program's armed commitments with the line on this very message; the returned take(state, key) marks them taken under the message's id only on a delivered or pending receipt, quietly. Never a reason a steer is not sent or fails after it was.,
# ]
def program_digest(args: argparse.Namespace, session: str, message: str, who: dict | None = None):
    """(message with the digest, take(state, key)) for a steer to ``session`` (run_claude, run_opencode)."""
    from engine.switchboard import digest
    try:
        stamp = steer_stamp(message, who, say=False)   # the stamp this send carries: its cause decides a suspension
    except Exception:  # noqa: BLE001 — unread: Meta's steer.arrived is the backstop at fire time
        stamp = None
    return digest.attach(session, message, program=args.program if args.program and not args.sid else None,
                         stamp=stamp)


def _host_refused_busy(e: oc_backend.SeatError) -> bool:
    """The host's Send refused because a turn began between the observation and the send: nothing was delivered."""
    from claude_headless.errors import BUSY_CODES
    return not e.lost and (isinstance(e, oc_backend.SeatBusy) or e.code in BUSY_CODES)


def claude_quota(host, record) -> str:
    """This generation's quota from its login's quota rows (oc_backend.quota_rows: the quota question's candidates,
    record-shaped, so quota_snapshot answers as over every record); an ended generation is explicitly historical."""
    try:
        account, binding = oc_claude.process_account(record), record.get("credential_binding")
        line = oc_backend.quota_line(oc_backend.quota_snapshot(
            oc_backend.quota_rows(host, account=account, credential_binding=binding, wait=True),
            account=account, credential_binding=binding))
        return line + (' · last generation (resume uses the new-work default)' if record.get('owner') == 'gone' else '')
    except oc_backend.SeatError:
        return "🔋 Max quota: unavailable"


async def paused_now(program: str) -> bool:
    """Does Program Core's index read this program paused (U03 [ap:2UPBBM] §6.4, A2): ``meta.program(p).status``, asked
    on a thread (its records reads run loops of their own)? A pause it cannot read, or no answer at all, counts as in
    force; a program no source has holds no pause."""
    import oc_meta
    from engine.meta import NoSuchProgram
    try:
        view = await asyncio.to_thread(lambda: oc_meta.open_meta().program(program))
    except NoSuchProgram:
        return False
    except Exception:  # noqa: BLE001 — Program Core cannot answer: the pause counts as in force
        return True
    return view.status == "paused" or "unknown" in (view.pause or {})


FOLLOW_UP = re.compile(r"\s*follow-up\s+\[ap:[A-Z0-9]+\]\s*:", re.I)


def resume_line(args: argparse.Namespace, text: str) -> bool:
    """The explicit resume: a ruling (--rules) whose text opens ``follow-up [ap:X]:`` (Dan's follow-up line, relayed)."""
    return bool(args.rules and FOLLOW_UP.match(text))


# @beacon[
#   id=oc_steer@may_resume,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Whether a delivered steer to a program's Conductor may stamp its card's resume (U03 2UPBBM §6.4, A2 as amended by 9JMZ9A; all three backends' resume blocks ask it, so the host's restart of an ended process counts only when it may): the explicit resume, the follow-up line (resume_line: a ruling that opens follow-up [ap:X]:), always may and is never asked about; every other steer (a plain ruling, a question --asks, an --allocator line, every other writes-steer) only while Program Core's index does not read the program paused (paused_now; no answer counts as paused), so a paused program's pause stands and its resume hold with it, and one line names the explicit forms. An unpaused program is stamped exactly as before.,
# ]
async def may_resume(args: argparse.Namespace, text: str) -> bool:
    """True: stamp as before (``resume_card`` with its halted_only, the resume line's queue release, a Claude process
    resume's hold release). False: a delivered steer that is not the explicit follow-up line (``resume_line``), to a
    program Program Core reads paused: no resume stamp and no resume event, so the pause (and the allocator's resume
    hold, released by the same fact) stands; said on one line that names how to resume it."""
    if not args.program or resume_line(args, text):
        return True
    if not await paused_now(args.program):
        return True
    print(f"⏸ {args.program} is paused (Program Core): only an explicit resume ends a pause, so this steer leaves its "
          "resume stamp as it was and the pause stands. To resume it, send the follow-up line (--rules, text opening "
          f'`follow-up [ap:X]:`) or unpause it: `oc.sh pause "{args.program}" --undo --by Dan`.')
    return False


def _manager_header_fields(
    manager: dict,
    short: str | None,
    fallback_title: str | None,
) -> tuple[str, list[str], str | None, list[str]]:
    """Build (target_label, warnings, record_preview, extra) from what every Manager/inbox context dict carries."""
    target = str(manager.get("target") or "").strip()
    inbox_item = manager.get("inbox_item")
    if inbox_item is not None:
        base = target or (short or "").strip() or (fallback_title or "").strip() or "Inbox"
        target_label = f"{base} 📥{inbox_item}"
    elif target:
        target_label = target if target.startswith("Manager-Session-") else f"Manager-Session-{target}"
    else:
        target_label = (short or "").strip() or (fallback_title or "").strip() or "Manager"
    header_lines = list(manager.get("header") or ())
    warnings = list(manager.get("warnings") or ())
    if not warnings:
        warnings = [line for line in header_lines if line.startswith("⚠️")]
    record_preview = manager.get("record_preview")
    if not record_preview:
        rec_line = next((line for line in header_lines if line.startswith("record:")), None)
        if rec_line:
            record_preview = rec_line.removeprefix("record:").strip() or None
    extra = [line for line in header_lines if not line.startswith(("⚠️", "record:"))]
    return target_label, warnings, record_preview, extra


def _print_steer_header(
    target_label: str,
    sid: str,
    kind: str,
    *,
    canonical: str | None = None,
    dry_run: bool = False,
    status: str | None = None,
    message: str | None = None,
    record_preview: str | None = None,
    recorded: str = "",
    warnings: list[str] | None = None,
    extra: list[str] | None = None,
) -> None:
    """Print the concise receipt header; on --dry-run also preview status, record home and exact composed message."""
    print(f"STEER → {target_label} ({sid}) · {kind}")
    if canonical:
        print(f"  address: {canonical}")
    for w in warnings or ():
        print(f"  {w}")
    if dry_run:
        for line in extra or ():
            print(f"  {line}")
        if record_preview:
            print(f"  record: {record_preview}")
        if status:
            print(f"  status: {status}")
        if recorded:
            print(f"  kind: {kind}{recorded}")
        if message is not None:
            print(message)


# @beacon[
#   id=oc_steer@run_claude,
#   slice_labels=opc-basic,opc-mail,opc-claude-seats,
#   kind=ast,
#   comment=Mail custody for a Claude target (kept for callers that still pass one): compose the labelled steer once and commit it through Mail.send behind require_live; MailWorker performs the native send, so no CLI queue loop or native input runs here.,
# ]
async def run_claude(args: argparse.Namespace, target: dict, short: str, row: dict | None, text: str, nnn: str | None,
                     manager: dict | None = None, who: dict | None = None) -> int:
    """Commit one labelled steer to a Claude session's Mail recipient; MailWorker owns the native send."""
    return await _enqueue_target(args, target.get("id"), text, who=who, nnn=nnn, manager=manager)


async def _enqueue_target(args, sid, text, *, who, nnn, manager=None) -> int:
    """Shared backend-wrapper body: compose once, commit to Mail, never send natively."""
    if manager and manager.get("message") is not None:
        message = manager["message"]
    else:
        v = voice(who, bool(getattr(args, "rules", False)), nnn, getattr(args, "under", None))
        message = compose(text, bool(getattr(args, "rules", False)), nnn, sender=v["sender"], under=v["under"],
                          reply=v["reply"], via=v.get("via"), adds=getattr(args, "adds", None))
    return await _enqueue_mail(args, recipient=f"session:{sid}", text=message, who=who, nnn=nnn,
                               program=_program_handle(getattr(args, "program", None)),
                               on_dispatch=(manager or {}).get("on_dispatch"),
                               on_delivered=(manager or {}).get("on_delivered"))


def _agy_describe(record: dict) -> str:
    """'conductor · quick-neon-xhigh (gemini-4-neon · xhigh)'."""
    labels = record.get("labels") or {}
    role = "conductor" if _is_agy_conductor(record) else str(record.get("role") or "?")
    bits = [role]
    kind = labels.get("kind")
    if kind and kind != role:
        bits.append(str(kind))
    if labels.get("quick"):
        bits.append("⚡ quick")
    model = f"{record.get('model') or '?'} · {record.get('effort') or '?'}"
    bits.append(f"{record.get('agent') or '—'} ({model})")
    return " · ".join(bits)


def _is_agy_conductor(record: dict, *, row: dict | None = None, target: dict | None = None) -> bool:
    """Antigravity Conductors keep launch role='worker' (Q4 [ap:17JJDA]) with labels.standing_role or labels.kind
    set to 'conductor', or carry a registry binding row."""
    labels = record.get("labels") or {}
    return bool(
        record.get("role") == "conductor"
        or labels.get("standing_role") == "conductor"
        or labels.get("kind") == "conductor"
        or row is not None
        or (target or {}).get("_program_conductor")
    )


def _agy_busy_detail(error: oc_backend.SeatError) -> str:
    """Extract the typed SendBusy reason (own_turn, bg_rpc_open, episode_open, pending_input, wake_due, retry,
    not_ready, closing, gone, unknown) and detail."""
    reason = getattr(error, "reason", None) or (getattr(error, "extra", None) or {}).get("reason") or ""
    first_line = str(error).splitlines()[0][:200]
    if reason and reason not in first_line:
        return f"{reason}: {first_line}"
    return first_line or reason or "busy"


# @beacon[
#   id=oc_steer@agy_target,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Resolve an Antigravity (Neon) host target through oc_agy.connect/resolve_id/state; never falls through to OpenCode and stops with nothing sent when the host or session is absent.,
# ]
def agy_target(handle: str) -> dict:
    """An Antigravity (Neon) session to steer: {id, backend, title, host, record}. Uses the exact `agy-` router
    (oc_agy.resolve_id), never OpenCode's resolver."""
    try:
        host = oc_agy.connect(wait=True)
        eid = oc_agy.resolve_id(handle, host)
        record = oc_agy.state(host, eid)
    except oc_backend.SeatError as e:
        raise SystemExit(f"{e}\n(nothing sent: the Antigravity host must answer before a Neon session can be steered)") \
            from None
    if record is None:
        raise SystemExit(f"❌ no Antigravity host session {eid}\n(nothing sent)")
    return {"id": eid, "backend": "antigravity", "title": (record.get("labels") or {}).get("title") or "",
            "host": host, "record": record}


# @beacon[
#   id=oc_steer@agy_gate,
#   slice_labels=opc-basic,opc-claude-seats,opc-host-callers,opc-seat-lifecycle,opc-manager,
#   kind=ast,
#   comment=Delegate to idle_blocker/may_send; the current True default admits qualified idle-turn parked background waits while preserving typed turn, input, episode and wake blockers; Manager opt-in and same-execution resume remain local.,
# ]
def agy_gate(record: dict, *, manager: bool = False) -> tuple[str, str]:
    """Can an idle-only steer reach this Antigravity session now? Uses shared idle_blocker(include_tasks=False)
    -> ('open' | 'resume' | 'wait' | 'refuse', reason). Manager routes opt in; inbound ask never does."""
    from claude_headless import antigravity
    owner, state = record.get("owner"), record.get("state")
    if record.get("role") == "Manager" and not manager:
        return "refuse", "a Manager conversation: only `oc.sh steer --manager` reaches one (`oc.sh managers`)"
    if owner == "unknown":
        return "refuse", ("ownership unknown: the host lost sight of its native process; no second writer until "
                          "settled")
    if owner == "gone":
        failure = record.get("start_failure") or {}
        if failure:
            return "refuse", f"its launch failed ({failure.get('code') or 'start_failure'})"
        if manager:
            return "resume", f"its process has ended ({state or 'gone'}): resume this execution before fresh input"
        return "refuse", f"its process has ended ({state or 'gone'}): resume it with `oc.sh seat resume` first"
    if owner != "owned":
        return "refuse", f"native owner is {owner or 'unavailable'}"
    if record.get("durability") != "verified":
        return "refuse", f"native logging durability is {record.get('durability') or 'unknown'}: no durable input can be admitted"
    if record.get("start_failure") or state in ("launch_failed", "launch_blocked", "closing failed start"):
        return "refuse", f"its launch did not complete ({state or 'start_failure'})"
    if state in ("closing", "closed"):
        return "refuse", f"not_ready: native frontend is {state}"
    choices = record.get("choices")
    if (state in ("launching", "initializing", "registered", "starting") or record.get("ready") is False
            or record.get("setup_complete") is False
            or (isinstance(choices, dict) and choices.get("verified") is False)):
        return "wait", "not_ready: native frontend is not ready yet (initialize and model/effort readback)"
    if state != "ready":
        return "refuse", f"state {state}, owner {owner}"
    blocker = antigravity.idle_blocker(record, include_tasks=False)
    if blocker is not None:
        code, detail = blocker
        return "wait", f"{code}: {detail}"
    if antigravity.has_background_work(record):
        tasks = record.get("tasks") or {}
        items = tasks.get("items") if isinstance(tasks, dict) else None
        running = [t for t in items if isinstance(t, dict)
                   and str(t.get("state", "running")).strip().lower()
                   not in antigravity._TERMINAL_TASK_STATES
                   and str(t.get("state", "running")).strip().lower() != "ended"] if isinstance(items, list) else []
        count = len(running) if running else (len(items) if isinstance(items, list) and items else "active")
        return "open", (f"its own turn is closed, waiting in the background on {count} task(s): it reads the message "
                        "now, and its background waits keep running")
    return "open", "idle: it reads the message now"


def _agy_card_unknown(current: dict | None, turn) -> tuple[str, str]:
    """Classify an unknown card/1 verdict into ('host' | 'card' | 'state', reason) without claiming
    a host transport outage when the host answered with a behind, stalled, or observation-pending card."""
    codes = tuple(current.get("unknown") or ()) if isinstance(current, dict) else ()
    writer = current.get("writer") if isinstance(current, dict) and isinstance(current.get("writer"), dict) else {}
    reasons = tuple(getattr(turn, "reasons", ()) or ())
    joined = "; ".join(reasons)
    if "read_unavailable" in codes:
        if joined in ("", "process ownership is unknown; the turn state is unknown",
                      "the card's writer has not ticked for None ms"):
            return "host", "read_unavailable"
        return "host", joined
    if writer.get("behind") is True or "card_pending" in codes or "card_stale" in codes:
        return "card", joined or ("card_pending" if "card_pending" in codes else "card_stale")
    if writer.get("stalled") is True or "observation_pending" in codes:
        return "card", joined or ("observation_pending" if "observation_pending" in codes else "card writer stalled")
    return "state", joined or "turn state unknown"


def _agy_card_uncurrent(current: dict | None, turn) -> tuple[str, str] | None:
    """Pre-state currency and transport check on a card/1 yielded by seat_turn.follow; returns
    ('host' | 'card', reason) when the card is unreadable, behind, or stalled, else None."""
    if not isinstance(current, dict):
        return _agy_card_unknown(current, turn)
    codes = tuple(current.get("unknown") or ())
    writer = current.get("writer") if isinstance(current.get("writer"), dict) else {}
    if ("read_unavailable" in codes
            or writer.get("behind") is True
            or "card_pending" in codes
            or "card_stale" in codes
            or writer.get("stalled") is True
            or current.get("format") != "card/1"):
        return _agy_card_unknown(current, turn)
    return None


def _agy_unknown_line(kind: str, why: str) -> str:
    stamp = time.strftime("%H:%M:%S")
    if kind == "host":
        return (f"   ❓ {stamp} UNKNOWN: the Antigravity host does not answer ({why}); "
                "the message is still held HERE, watching until --max")
    if kind == "card":
        return f"   ❓ {stamp} UNKNOWN: card updating, message held ({why}); watching until --max"
    return f"   ❓ {stamp} UNKNOWN: turn state unknown, message held ({why}); watching until --max"


def _agy_deadline_unknown_line(max_s: float, why: str) -> str:
    low = str(why or "").lower()
    if any(tok in low for tok in ("card_stale", "card_pending", "behind its record",
                                  "writer has not ticked", "observation_pending", "not card/1")):
        return (f"❓ UNKNOWN after {max_s:.0f}s: card updating, message held at the deadline ({why}). "
                "NOTHING SENT: the message was never handed to the host. Run the same command again once the card catches up.")
    if any(tok in low for tok in ("read_unavailable", "host", "socket", "reader", "connection",
                                  "broken pipe", "timed out", "eof", "not running",
                                  "did not answer", "does not answer", "unreachable")):
        return (f"❓ UNKNOWN after {max_s:.0f}s: the Antigravity host is unavailable at the deadline, so its "
                f"current turn could not be read ({why}). NOTHING SENT: the message was never handed to the "
                "host. Run the same command again when it is back.")
    return (f"❓ UNKNOWN after {max_s:.0f}s: its current turn could not be read at the deadline ({why}). "
            "NOTHING SENT: the message was never handed to the host. Run the same command again when it is clear.")


def agy_send(host, eid: str, record: dict, message: str, *, stamp: dict | None = None,
             message_uuid: str | None = None) -> dict:
    """One idle-gated delivery through the native owner, resuming only a proved-ended execution for fresh input.
    Requires the Piece C host capability `antigravity_send_only_if_idle`; lets oc_backend.SeatBusy (parsed from
    SendBusy by oc_backend.HostConnection) propagate to the caller cleanly. Never resends on a lost reply."""
    if not oc_agy.supports_only_if_idle(host):
        raise oc_backend.SeatError(
            "❌ the running Antigravity host does not yet advertise only_if_idle send "
            "(Piece C host activation pending); nothing was sent.", oc_backend.EXIT_NO_HOST)
    import uuid
    mid = message_uuid or str(uuid.uuid4())
    if record.get("owner") == "gone":
        # An old receipt is query-only across resume, never rewritten as the new generation.
        existing = oc_agy.call(host, "receipt", execution_id=eid, message_uuid=mid)
        if existing is not None:
            return oc_agy.matched_receipt(existing, eid, mid, message)
        oc_agy.resume(host, eid)
        record = oc_agy.wait_ready(host, eid)
    return oc_agy.deliver(host, eid, record["generation"], message, mid, stamp=stamp, only_if_idle=True)


# @beacon[
#   id=oc_steer@run_agy,
#   slice_labels=opc-basic,opc-mail,opc-claude-seats,
#   kind=ast,
#   comment=Mail custody for an Antigravity target (kept for callers that still pass one): compose the labelled steer once and commit it through Mail.send behind require_live; MailWorker performs the native send, so no CLI queue loop or native input runs here.,
# ]
async def run_agy(args: argparse.Namespace, target: dict, short: str, row: dict | None, text: str, nnn: str | None,
                  manager: dict | None = None, who: dict | None = None) -> int:
    """Commit one labelled steer to an Antigravity session's Mail recipient; MailWorker owns the native send."""
    return await _enqueue_target(args, target.get("id"), text, who=who, nnn=nnn, manager=manager)


async def record_delivered(args: argparse.Namespace, short: str, row: dict | None, sid: str, message: str,
                           status: str, detail: str, *, worker_socket: str | None, is_worker: bool,
                           manager: dict | None = None, home: tuple[str, str] | None = None) -> int:
    """--record after a delivered steer, on either backend: capture it, print where it landed; a failed capture never
    resends the steer. A Manager target's record goes to manager['record_parent'] (from a worker, lead seat or helper:
    its own socket; from a Conductor: its program's 📁 Working notes, else the root; otherwise the target session's
    Dock); a Conductor steer's to `home` (program_record_home)."""
    try:
        if manager:
            reply = await record_steer(args.program, short, row, sid, message, status, detail,
                                       parent=manager.get("record_parent"), name=manager.get("record_name"),
                                       kind="steer to a Manager conversation")
        elif is_worker:
            reply = await record_steer(args.program, short, row, sid, message, status, detail,
                                       worker_socket=worker_socket, is_worker=is_worker)
        else:
            home = home or await program_record_home(args.program)
            reply = await record_steer(args.program, short, row, sid, message, status, detail,
                                       worker_socket=worker_socket, is_worker=is_worker, parent=home[0])
        j = note_json(reply)
        if j and j.get("success") is False:
            print(f"❌ --record failed: {reply}  (the steer WAS delivered; reconcile the record, do not resend the steer)")
            return 1
        handle = ""
        if j:
            handle = find_yaml_key(j, "ap_id") or find_yaml_key(j, "uuid") or ""
            if isinstance(handle, str) and handle and not handle.startswith("[ap:") and len(handle) <= 8:
                handle = f"[ap:{handle}]"
        where = ((manager.get("record_where") or manager.get("record_parent") or short or sid) if manager
                 else (worker_socket or args.program) if is_worker else home[1])
        print(f"📨 recorded under {where}" + (f" → {handle}" if handle else ""))
        if not handle:
            print(f"   (capture reply: {reply[:300]})")
        elif line := await freeze_record(handle, by="oc.sh steer"):
            print(f"   {line}")
    except Exception as e:  # noqa: BLE001
        print(f"❌ --record failed: {e}  (the steer WAS delivered; reconcile the record, do not resend the steer)")
        return 1
    return 0


# @beacon[
#   id=oc-steer@freeze_record,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=MasterSpec §7.2: a recorded steer or an answered 💬 Q&A is frozen once complete (basis write_once, through oc_freeze.mark_quietly) → None, or one line saying it was not frozen. A daemon without node.freeze, a refusal or a lost connection never fails the record or the command.,
# ]
async def freeze_record(handle: str, *, by: str | None = None) -> str | None:
    """Freeze one complete steer or Q&A record → None, or one line saying what was not done."""
    from oc_freeze import mark_quietly
    try:
        async with Workflowy() as wf:
            _, line = await mark_quietly(wf, "freeze", handle, basis="write_once", basis_ref=handle, by=by)
    except Exception as e:  # noqa: BLE001 - the record already stands
        line = f"(not frozen: {str(e)[:160]})"
    return line


# @beacon[
#   id=auto-beacon@record_steer-sgar,
#   role=record_steer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Record an already delivered steer under the worker socket or the caller's parent, passing record_kind steer by default; oc_ask passes qa with its name and body overrides. A Conductor uses Working notes else the root; a Manager target uses the caller's record home. The Workflowy client recovers only this capture under its invocation key and never resends the steer.,
# ]
async def record_steer(program: str | None, short: str, row: dict | None = None, sid: str | None = None,
                       message: str = "", status: str = "", delivered: str = "", *,
                       worker_socket: str | None = None, is_worker: bool = False,
                       name: str | None = None, body: str | None = None, parent: str | None = None,
                       kind: str | None = None, record_kind: str = "steer") -> str:
    """Capture the steer as an AP. Conductor steer → `parent` (its caller passes the program's 📁 Working notes,
    program_record_home), else the program root, `for -NNN`.
    Worker steer → under the worker's socket when known (`for worker [ap:X]`), else the root (`for worker ‹sid›`).
    `name`/`body` replace the composed title and note (oc_ask's `💬 Q&A · …`, question and answer); `parent`/`kind`
    replace the placement and the kind line (a Manager target).
    `record_kind` stamps steer or the caller's qa. Delivery is outside this record-only recovery path."""
    if is_worker:
        for_whom = f"for worker {worker_socket}" if worker_socket else f"for worker {sid[:12]}"
        parent = parent or worker_socket or program
        kind = kind or "direct steer into a WORKER session"
    else:
        for_whom = f"for -{int(row.get('number') or 0):03d}" if row else f"for {(sid or '')[:12]}"
        parent = parent or program
        kind = kind or "steer to the Conductor"
    name = name or f"📨 Steer · {short} · {for_whom} · {today()}"
    body = body or (
        f"# {name}\n\n"
        f"*Sent by oc_steer.py · {kind} · session `{sid}` · status at send: **{status}** · {delivered}*\n\n"
        f"{message}\n"
    )
    async with Workflowy() as wf:
        txt = await wf.call("anchor", "point.capture", {
            "parent_handle": parent, "name": name, "content": body, "ap_id": "auto", "tags": [STEER_TAG],
            "record_kind": record_kind,
        })
    return txt


# @beacon[
#   id=oc_steer@standing_role,
#   slice_labels=opc-basic,opc-engine,opc-addressing,
#   kind=ast,
#   comment=Delegates args.sid or args.program to Seats.open().resolve and returns the Resolved object when kind == 'role' (standing role name, page, or session of any tenure).,
# ]
def standing_role(handle: str | None):
    """A standing role's page or session (any tenure, current or ended) → Seats' resolution of it (the role and its
    holder now, with the redirection line when the tenure has ended); None for anything else (a program, a worker)."""
    if not handle:
        return None
    from engine.seats import Seats
    resolved = Seats.open().resolve(handle)
    return resolved if resolved.kind == "role" else None


_AP_TEXT = re.compile(r"^\[ap:([A-Za-z0-9]{4,})\]$", re.I)


def _program_handle(value: str | None) -> str | None:
    """A bare or prefixed [ap:CORE] program handle, uppercased; None for anything else."""
    text = str(value or "").strip()
    if text.lower().startswith("program:"):
        text = text.split(":", 1)[1].strip()
    core = oc_backend.ap_core(text)
    if core:
        return f"[ap:{core.upper()}]"
    match = _AP_TEXT.fullmatch(text)
    return f"[ap:{match.group(1).upper()}]" if match else None


def _normalize_recipient(value: str) -> str:
    """A bare AP is a program; program:/socket: cores are uppercased; everything else passes to parse_recipient."""
    text = str(value or "").strip()
    low = text.lower()
    if low.startswith(("program:", "socket:")):
        kind, rest = text.split(":", 1)
        ap = _program_handle(rest)
        return f"{kind.lower()}:{ap}" if ap else text
    ap = _program_handle(text)
    return f"program:{ap}" if ap else text


def _canonical_sender_addr(who: dict | None, *, kind: str) -> str:
    """The caller's savable Mail sender address: its canonical reply route, else program:[ap:…] for a conductor,
    socket:[ap:…], session:<full>, and manager when none of those is available."""
    from engine.msg.vocab import InvalidRecipient, parse_recipient
    who = who or {}
    reply = who.get("reply")
    if isinstance(reply, str) and reply.strip():
        try:
            return parse_recipient(reply.strip())
        except InvalidRecipient:
            pass
    if kind == "conductor":
        prog = _program_handle(who.get("program"))
        if prog:
            return f"program:{prog}"
    else:
        sock = _program_handle(who.get("socket"))
        if sock:
            return f"socket:{sock}"
    conv = who.get("conversation")
    if isinstance(conv, str) and conv.strip():
        try:
            return parse_recipient(f"session:{conv.strip()}")
        except InvalidRecipient:
            pass
    return "manager"


def _mail_identity(args, who: dict | None, nnn: str | None, *, allocator: bool = False,
                   inbox_sender: bool = False) -> dict:
    """The closed envelope identity of one CLI message (config/actors.toml vocabulary); the sender is always a
    canonical routable address (never a human label), so a delivery notice can address the sender back."""
    kind = oc_managers.kind_of(who)
    desk = getattr(args, "desk", None)
    relay = getattr(args, "relay", None)
    if allocator:
        return {"authority": "system", "sender_actor": "allocator", "sender_class": "standing_role",
                "author_kind": "agent_steer", "sender": "role:allocator"}
    if getattr(args, "engine", None) or getattr(args, "tripwire", False):
        return {"authority": "system", "sender_actor": "engine", "sender_class": "system",
                "author_kind": "system_notice", "sender": "engine"}
    if desk:
        return {"authority": "desk", "sender_actor": "desk", "sender_class": "standing_role",
                "author_kind": "desk_ruling" if getattr(args, "rules", False) else "agent_steer",
                "sender": "desk"}
    if relay:
        if relay.get("dan"):
            return {"authority": "dan", "sender_actor": "manager", "sender_class": "standing_role",
                    "author_kind": "relayed_dan", "sender": "manager"}
        return {"authority": "manager", "sender_actor": "manager", "sender_class": "standing_role",
                "author_kind": "agent_steer", "sender": "manager"}
    fork = kind == "session" and bool((who or {}).get("fork"))
    if kind in ("manager", "unknown") or fork:
        under = getattr(args, "under", None)
        if getattr(args, "rules", False) and not under:
            return {"authority": "dan", "sender_actor": "manager", "sender_class": "standing_role",
                    "author_kind": "relayed_dan", "sender": "manager"}
        return {"authority": "manager", "sender_actor": "manager", "sender_class": "standing_role",
                "author_kind": "relayed_dan" if getattr(args, "rules", False) else "agent_steer",
                "sender": "manager"}
    if kind == "inbox" or inbox_sender:
        return {"authority": "worker", "sender_actor": "inbox", "sender_class": "worker",
                "author_kind": "agent_steer", "sender": "role:inbox"}
    if kind == "conductor":
        return {"authority": "conductor", "sender_actor": "conductor", "sender_class": "conductor",
                "author_kind": "agent_steer", "sender": _canonical_sender_addr(who, kind="conductor")}
    return {"authority": "worker", "sender_actor": "worker", "sender_class": "worker",
            "author_kind": "agent_steer", "sender": _canonical_sender_addr(who, kind=kind)}


def _mail_open():
    """Open the one engine store and its mailbox, ensuring the msg schema first."""
    from engine.store import Store
    from engine.msg import Mail
    from engine.seats import Seats
    store = Store.open()
    try:
        Mail.ensure(store)
        seats = Seats(store)
        return store, Mail(store, seats)
    except BaseException:
        store.close()
        raise


def _mail_commit(store, mail, *, recipient: str, text: str, kind: str, when: str, program: str | None,
                 about: str | None, repeats: int | None, key: str, identity: dict,
                 delegation_ap: str | None = None, resume_grant: str = "none", follow_up_ap: str | None = None,
                 wake_landed: bool = False, no_redirect: bool = False, records=(), on_dispatch=None,
                 on_delivered=None, inbox_item: int | None = None, sender_session: str | None = None) -> dict:
    """One Mail.send admission behind the live gate, with its receipt, the caller's sender session and hooks on the
    Mail identity."""
    row = mail.send(key=key, kind=kind, sender=identity["sender"], recipient=recipient, body=text,
                    authority=identity["authority"], sender_actor=identity["sender_actor"],
                    sender_class=identity["sender_class"], author_kind=identity["author_kind"],
                    when=when, program=program, about=about, repeats=repeats, sender_session=sender_session,
                    delegation_ap=delegation_ap, resume_grant=resume_grant, follow_up_ap=follow_up_ap,
                    wake_landed=wake_landed, no_redirect=no_redirect, records=records)
    print(f"✅ pending: M-{row['id']} → {row['recipient']} · {row['kind']} · {row['when']} "
          f"· committed to Mail (no native send here)")
    payload = {"conversation": row["recipient"], "message_id": f"M-{row['id']}", "mail_id": row["id"],
               "state": row["state"], "backend": "mail"}
    if inbox_item is not None:
        payload["inbox_item"] = inbox_item
    for hook in (on_dispatch, on_delivered):
        if not hook:
            continue
        try:
            hook(dict(payload))
        except Exception as error:  # noqa: BLE001 — a hook failure never resends or reopens a committed row
            print(f"⚠️  committed, but its hook failed ({type(error).__name__}: {str(error)[:160]}); not resent")
    return row


def _watch_mail(store, message_id: int, budget: float) -> None:
    """--wait: a bounded read-only watch on the committed row; never resends."""
    deadline = time.monotonic() + max(0.0, budget)
    while True:
        rows = store.read("SELECT state FROM msg_messages WHERE id=?", (message_id,))
        state = rows[0]["state"] if rows else "missing"
        if state in ("delivered", "returned", "withdrawn", "failed") or time.monotonic() >= deadline:
            print(f"   M-{message_id}: {state}")
            return
        time.sleep(0.25)


async def _capture_steer(args, sid: str, message: str, *, name: str | None = None,
                         parent: str | None = None) -> tuple:
    """--record: capture the steer under its program/socket record home; a capture failure never blocks the message."""
    parent = parent or None
    if parent:
        pass
    elif getattr(args, "socket", None):
        parent = args.socket
    else:
        sid_text = str(sid or "")
        if sid_text.lower().startswith("session:"):
            sid_text = sid_text.split(":", 1)[1].strip()
        try:
            found = next((s for s in oc_sessions() if s.get("id") == sid_text), None)
            parent = seat_socket(found) if found else None
        except Exception:  # noqa: BLE001 — a record home is never the reason a steer fails
            parent = None
        if not parent:
            try:
                parent, _where = await program_record_home(args.program)
            except Exception as error:  # noqa: BLE001
                print(f"⚠️  --record home unavailable ({error}); the message still commits")
                return ()
    try:
        reply = await record_steer(parent, sid, name=name, body=message)
    except Exception as error:  # noqa: BLE001
        print(f"⚠️  --record capture failed ({error}); the message still commits")
        return ()
    data = note_json(reply) or {}
    ap_raw = find_yaml_key(data, "ap_id")
    node_uuid = find_yaml_key(data, "uuid")
    node_ap = _program_handle(f"[ap:{ap_raw}]" if ap_raw and not str(ap_raw).startswith("[") else ap_raw)
    if node_ap is not None:
        try:
            await freeze_record(node_ap, by="oc.sh steer")
        except Exception:  # noqa: BLE001 — the record already stands
            pass
    elif node_uuid:
        try:
            await freeze_record(str(node_uuid), by="oc.sh steer")
        except Exception:  # noqa: BLE001
            pass
    if node_uuid is None:
        print(f"   (record capture reply: {str(reply)[:300]})")
        return ()
    return ({"role": "steer_record", "parent_uuid": str(parent), "node_uuid": str(node_uuid),
             "node_ap": node_ap},)


def _record_note_meta(store, node_ap: str, program_ap: str, node_uuid) -> None:
    """The note's canonical meta_records row (a birth of kind note); a failure never blocks the note or its Mail line."""
    if not node_ap or not node_uuid:
        return
    try:
        from engine.meta import index as meta_index
        from engine.meta import records as meta_records
        from engine.meta.kinds import load_kinds
        meta_records.ensure(store)
        # Meta's records.put advances the program listing's revision (P0 #3), which lives in the index schema:
        # a store that holds the note record but not the index would fail the insert ("no such table: meta_cursors").
        meta_index.ensure(store)
        now = time.time()
        row = {"ap": node_ap, "kind": "note", "list_version": load_kinds().list_version,
               "program": program_ap, "node": str(node_uuid), "carriers": 1, "refs": None,
               "source": "birth", "rule": None, "typed_at": now, "typed_by": "oc_steer",
               "created_at": now, "seen_at": now}
        with store.write("meta") as tx:
            meta_records.put(tx, [row])
    except Exception as error:  # noqa: BLE001 — the record is captured; the Mail row still commits
        print(f"⚠️  note meta_records not written ({type(error).__name__}: {error}); the note and Mail row still stand")


def _hex12() -> str:
    import uuid
    return uuid.uuid4().hex[:12]


async def _enqueue_mail(args, *, recipient: str, text: str, who: dict | None, nnn: str | None = None,
                        program: str | None = None, kind: str | None = None, when: str | None = None,
                        identity: dict | None = None, wake_landed: bool | None = None, capture=None,
                        on_dispatch=None, on_delivered=None, inbox_item: int | None = None,
                        record_parent: str | None = None, record_name: str | None = None) -> int:
    """Commit one CLI message to Mail behind require_live; validate first, never scrape prose, never send natively."""
    if getattr(args, "dry_run", False):
        print(f"DRY RUN → {recipient}")
        print(text)
        print("DRY RUN: nothing sent.")
        return 0
    desk = getattr(args, "desk", None)
    if desk and getattr(args, "rules", False):
        if not getattr(args, "about", None) and not getattr(args, "resend", None):
            print("REFUSED: --desk --rules needs a structured reference: pass --about DR-… (or --resend …). "
                  "Nothing sent.", file=sys.stderr)
            return 2
    from engine.msg import MailError, MailNotLive
    from engine.msg.vocab import InvalidRecipient, parse_recipient
    try:
        store, mail = _mail_open()
    except Exception as error:  # noqa: BLE001
        print(f"REFUSED: the mailbox store is unavailable ({type(error).__name__}: {error}). Nothing sent.",
              file=sys.stderr)
        return 1
    try:
        mail.require_live()
        canonical = _normalize_recipient(recipient)
        try:
            canonical = parse_recipient(canonical, roles=getattr(getattr(mail.seats, "roles", None), "roles", None))
        except InvalidRecipient as error:
            print(f"REFUSED: {error}. Nothing sent.", file=sys.stderr)
            return 2
        if kind is None:
            kind = ("offer" if getattr(args, "offer", False) else
                    "note" if getattr(args, "note", False) else
                    "notice" if (getattr(args, "archive_notice", False) or getattr(args, "automated_notice", False))
                    else "ruling" if getattr(args, "rules", False) else "steer")
        if when is None:
            when = ("with_next" if kind == "note" else
                    "idle" if (getattr(args, "when", None) == "idle" or getattr(args, "queue", False)) else "now")
        if wake_landed is None:
            wake_landed = (False if kind in ("ruling", "answer", "notice") else
                           bool(getattr(args, "wake_landed", False) or getattr(args, "force", False)))
        no_redirect = bool(getattr(args, "no_redirect", False))
        identity = dict(identity or _mail_identity(args, who, nnn))
        under = getattr(args, "under", None)
        resume_grant, follow_up_ap = "none", None
        if getattr(args, "follow_up", None):
            follow_up_ap = _program_handle(args.follow_up)
            if follow_up_ap is None:
                print("REFUSED: --follow-up needs an Anchor Point handle ([ap:X]). Nothing sent.", file=sys.stderr)
                return 2
            resume_grant = "dan_follow_up"
            identity["authority"] = "dan"
        about = getattr(args, "about", None) or None
        resend = getattr(args, "resend", None)
        prior = None
        if resend:
            if str(resend).startswith("M-") and str(resend)[2:].isdigit():
                found = store.read("SELECT * FROM msg_messages WHERE id=?", (int(str(resend)[2:]),))
            else:
                found = store.read("SELECT * FROM msg_messages WHERE key=?", (resend,))
                if not found:
                    found = store.read("SELECT * FROM msg_messages WHERE about=? AND recipient=? "
                                       "ORDER BY id DESC LIMIT 1", (resend, canonical))
            if not found:
                print(f"REFUSED: --resend {resend} names no prior message. Nothing sent.", file=sys.stderr)
                return 2
            prior = dict(found[0])
            about = about or prior["about"]
            canonical = prior["recipient"]
        elif about:
            found = store.read("SELECT * FROM msg_messages WHERE about=? AND recipient=? "
                               "ORDER BY id DESC LIMIT 1", (about, canonical))
            prior = dict(found[0]) if found else None
        repeats, key = None, f"steer:{_hex12()}"
        if prior is not None:
            state = prior["state"]
            if state in ("pending", "delivering"):
                print(f"✅ {state}: M-{prior['id']} → {prior['recipient']} · {prior['kind']} · {prior['when']} "
                      "· existing message reused (no duplicate send)")
                if getattr(args, "wait", False):
                    _watch_mail(store, prior["id"], getattr(args, "max", 0.0) or 0.0)
                return 0
            if state in ("uncertain", "held"):
                if not resend:
                    print(f"REFUSED: prior message M-{prior['id']} for {about} to {canonical} is {state}; "
                          f"pass --resend M-{prior['id']} or resolve via oc.sh room resolve M-{prior['id']}. "
                          "Nothing sent.", file=sys.stderr)
                    return 2
                actor = (identity["sender"] if identity["sender"] == prior["sender"]
                         else identity["authority"] if identity["authority"] in ("manager", "desk", "dan")
                         else identity["sender"])
                resolved_row = mail.resolve(prior["id"], as_state="send", by=actor,
                                            why=f"explicit --resend {resend}")
                print(f"✅ pending: M-{resolved_row['id']} → {resolved_row['recipient']} · resolved {state} → "
                      "pending (duplicate risk recorded)")
                if getattr(args, "wait", False):
                    _watch_mail(store, resolved_row["id"], getattr(args, "max", 0.0) or 0.0)
                return 0
            if state == "delivered":
                repeats = prior["id"]
                key = f"repeat:M-{prior['id']}:{_hex12()}"
            elif state in ("withdrawn", "returned"):
                repeats = prior["id"]
                key = f"steer:resend:{prior['id']}:{_hex12()}" if resend else f"steer:{_hex12()}"
        program_ap = _program_handle(program) if program else None
        records = ()
        if capture is not None:
            overrides = await capture(store, mail) or {}
            records = overrides.get("records", ())
            about = overrides.get("about", about)
            key = overrides.get("key", key)
            canonical = overrides.get("recipient", canonical)
            program_ap = overrides.get("program", program_ap)
        elif getattr(args, "record", False):
            records = await _capture_steer(args, canonical, text, name=record_name, parent=record_parent)
        row = _mail_commit(store, mail, recipient=canonical, text=text, kind=kind, when=when,
                           program=program_ap, about=about, repeats=repeats, key=key, identity=identity,
                           delegation_ap=under, resume_grant=resume_grant, follow_up_ap=follow_up_ap,
                           wake_landed=wake_landed, no_redirect=no_redirect, records=records,
                           on_dispatch=on_dispatch, on_delivered=on_delivered, inbox_item=inbox_item,
                           sender_session=(who or {}).get("conversation"))
        if getattr(args, "wait", False):
            _watch_mail(store, row["id"], getattr(args, "max", 0.0) or 0.0)
        return 0
    except MailNotLive:
        print("NOT LIVE: Mail cutover_state is not live; nothing sent (exit 75).", file=sys.stderr)
        return 75
    except MailError as error:
        print(f"REFUSED: {error}. Nothing sent.", file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 — a CLI save must report, never traceback
        print(f"FAILED: {type(error).__name__}: {error}. Nothing sent.", file=sys.stderr)
        return 1
    finally:
        try:
            store.close()
        except Exception:  # noqa: BLE001
            pass


async def _enqueue_program_target(args, recipient: str, text: str, *, who: dict | None, nnn: str | None,
                                  program: str | None = None, allocator: bool = False,
                                  relay: dict | None = None) -> int:
    """Compose one program/role steer in the label grammar and commit it to Mail."""
    v = voice(who, bool(getattr(args, "rules", False)), nnn, getattr(args, "under", None),
              allocator=allocator, relay=relay)
    message = compose(text, bool(getattr(args, "rules", False)), nnn, sender=v["sender"], under=v["under"],
                      reply=v["reply"], via=v.get("via"), adds=getattr(args, "adds", None))
    if getattr(args, "dry_run", False):
        _print_steer_header(recipient, recipient, v["kind"], canonical=recipient, dry_run=True, message=message)
        print("DRY RUN: nothing sent.")
        return 0
    return await _enqueue_mail(args, recipient=recipient, text=message, who=who, nnn=nnn, program=program,
                               identity=_mail_identity(args, who, nnn, allocator=allocator))


# @beacon[
#   id=oc_steer@run_standing,
#   slice_labels=opc-basic,opc-engine,opc-addressing,
#   kind=ast,
#   comment=A steer to a standing role (its page or session of any tenure, role:<r>, or --manager allocator) composed under the sender's own label (voice) and committed once to the role's Mail address behind require_live; a held role must have a holder for the preview and receipt, the redirection line and reusable canonical role:<r> address print, and the receipt is the committed Mail row. Dry run: the preview only.,
# ]
async def run_standing(args: argparse.Namespace, resolved, text: str, nnn: str | None, *, who: dict | None,
                       allocator: bool = False, relay: dict | None = None) -> int:
    """Commit a steer to a standing role's Mail recipient, labelled as the caller's own words."""
    role, holder = resolved.role, resolved.holder
    canonical = getattr(resolved, "canonical", None) or f"role:{role}"
    print(f"STEER → the {role} ({holder.title + ', ' + holder.session if holder else 'nobody holds it'})"
          f" · from {ALLOCATOR_SENDER if allocator else (who or {}).get('label') or 'the caller'}")
    print(f"  address: {canonical}")
    if resolved.redirect:
        print(resolved.redirect)
    if holder is None:
        print(f"REFUSED: nobody holds the {role} now. Nothing sent.")
        return 1
    v = voice(who, bool(args.rules), nnn, getattr(args, "under", None), allocator=allocator, relay=relay)
    label = {"sender": v["sender"], "under": v["under"], "reply": v["reply"], "via": v.get("via"),
             "rules": bool(args.rules), "nnn": nnn, "adds": getattr(args, "adds", None), "who": who or {}}
    if args.dry_run:
        print(compose(text, bool(args.rules), nnn, sender=v["sender"], under=v["under"], reply=v["reply"],
                      via=v.get("via"), adds=getattr(args, "adds", None)))
        print("DRY RUN: nothing sent.")
        return 0
    return await _enqueue_program_target(args, canonical, text, who=who, nnn=nnn, allocator=allocator, relay=relay)


# @beacon[
#   id=auto-beacon@run-07ys,
#   role=run,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Unified steer routing: the caller's Conductor hold is checked from its already-read identity (never a second Room read), Desk and engine label overrides apply, then one canonical target resolves through Seats; --note and standing roles keep their routes, and every program/socket/session target is composed once and committed to Mail behind require_live (when=now default, --queue/--when idle opt-in) with no native send or CLI queue loop.,
# ]
async def run(args: argparse.Namespace) -> int:
    """Commit one labelled message to Mail; --allocator never relays Dan or needs a Manager stamp.
    A Conductor caller must still hold its own program before any send or record (read from its already-known
    identity); Managers, workers, the Desk and scripts are unaffected."""
    allocator = getattr(args, "allocator", False)
    relay = getattr(args, "relay", None)
    if allocator and args.rules:
        print("REFUSED: --allocator cannot use --rules; the Seat allocator never speaks for Dan. Nothing sent.")
        return 1
    if getattr(args, "tripwire", False) and (args.rules or allocator or not getattr(args, "manager", None)):
        print("REFUSED: --tripwire is the sentinel tripwire's message to the Manager: --manager with --asks only, "
              "never --rules or --allocator. Nothing sent.")
        return 1
    switching = bool(getattr(args, "model", None) or getattr(args, "variant", None))
    if switching and args.sid and not is_claude_handle(args.sid):
        if is_agy_handle(args.sid):
            print("❌ --model/--variant are not supported for Antigravity sessions; nothing sent.")
        else:
            print("❌ --model/--variant are not implemented yet for OpenCode sessions; nothing sent.")
        return 1
    adds_file = getattr(args, "adds_file", None)
    if adds_file and (not args.rules or getattr(args, "under", None) or allocator):
        print("REFUSED: --adds-file goes with --rules alone: it puts your own reading below Dan's relayed ruling, "
              "labelled as yours (with --asks or --under the whole message is already yours). Nothing sent.")
        return 1
    text = read_text_source(args.file)
    args.adds = read_text_source(adds_file) if adds_file else None
    for candidate in (getattr(args, "sid", None), args.program):
        if not isinstance(candidate, str):
            continue
        probe = candidate.strip()
        if probe.lower().startswith("session:") or re.fullmatch(r"(?:cc-|agy-|ses_).+", probe):
            from engine.msg.vocab import InvalidRecipient, parse_recipient
            try:
                parse_recipient(probe if probe.lower().startswith("session:") else f"session:{probe}")
            except InvalidRecipient as error:
                print(f"REFUSED: {error}. Nothing sent.", file=sys.stderr)
                return 2
    who = identify()
    from conductor_fence import require_conductor_hold
    require_conductor_hold(args.program, caller=who)
    if getattr(args, "desk", None):
        if args.rules and getattr(args, "under", None) != DESK_PERMISSION:
            print(f'REFUSED: --desk --rules needs the Desk\'s standing permission, --under "{DESK_PERMISSION}" '
                  "(a proxy ruling for Dan, never Dan's). Nothing sent.")
            return 1
        who = {**who, "kind": "desk", "label": f"Desk-{int(args.desk):03d}", "reply": "oc.sh steer --manager",
               "manager": False, "fork": False, "stamp": None, "program": None, "socket": None}
    if getattr(args, "engine", None):   # the engine's own card (code only: P3 §4.6's owner path), never the caller's
        who = {**who, "kind": "engine", "label": args.engine, "reply": None, "manager": False, "fork": False,
               "stamp": None, "program": None, "socket": None}
    if getattr(args, "manager", None):
        return await run_manager(args, text, args.manager)
    if not args.sid and (mgr_handle := _manager_positional_handle(args.program)):
        return await run_manager(args, text, mgr_handle, who=who)
    kind = oc_managers.kind_of(who)
    under = getattr(args, "under", None)
    relays_dan = args.rules and not under and (bool(relay.get("dan")) if relay else not allocator and (
        kind in ("manager", "unknown") or (kind == "session" and bool(who.get("fork")))))
    if relays_dan and (warning := unquoted_rules_warning(text)):
        print(warning)
    if under and kind not in ("manager", "inbox", "desk") and not relay:
        print(f"❌ --under is a Manager's own ruling under a recorded delegation; this session "
              f"({who.get('label') or who.get('conversation') or 'no session id'}) is not a Manager. Nothing sent.")
        return 1
    if args.rules and kind in ("conductor", "helper", "session", "inbox") and not relay:
        refusal = rules_refusal(who, args.program, under=under)
        if refusal:
            print(f"REFUSED: {refusal}. Nothing sent.")
            return 1
    source = None
    if relay:
        nnn = relay["number"]   # the primary whose batch reply this line is: its own label and authority
    elif allocator:
        nnn = None
    elif kind in ("manager", "unknown") or (kind == "session" and args.rules and who.get("fork")):
        if kind == "session" and args.session is None and who.get("stamp"):
            args.session = who["stamp"]   # a Manager's fork relays Dan's ruling as its own Manager
        nnn, source = manager_session_and_source(args)
        _, nnn = await verify_manager_session(nnn, source)   # the stamp is verified before anything is resolved or sent
    else:
        nnn = None
        if args.session is not None:
            print(f"⚠️ --session {args.session} ignored: {who['label']} is not a Manager, so the message is labelled "
                  "as yours")

    if getattr(args, "note", False):   # the record-only note, before any native send selection (contract §6.7)
        noted = await run_note(args, text, nnn, who=who, relay=relay, allocator=allocator)
        if noted is not None:
            return noted
    standing = standing_role(args.sid or args.program)   # a standing role's page or session: its holder NOW
    if standing is not None:
        if standing.role in ("primary", "inbox"):
            if standing.redirect:
                print(standing.redirect)
            return await run_manager(args, text, standing.role, who=who)
        return await run_standing(args, standing, text, nnn, who=who, allocator=allocator, relay=relay)
    # One target, one canonical address: Seats' resolve is the only reader. Mail owns every route from here.
    target = str(args.sid or args.program or "").strip()
    if not target:
        print("REFUSED: no target given. Nothing sent.", file=sys.stderr)
        return 2
    explicit = None
    if getattr(args, "sid", None):
        explicit = str(args.sid).strip()
    elif target.lower().startswith("session:"):
        explicit = target.split(":", 1)[1].strip()
    elif re.fullmatch(r"(?:cc-|agy-|ses_).+", target):
        explicit = target
    if explicit:
        return await _enqueue_program_target(args, f"session:{explicit}", text, who=who, nnn=nnn)
    try:
        resolved = _seats_resolve_fresh(target, fallback_program=getattr(args, "fallback_program", None))
    except RuntimeError as error:
        print(f"REFUSED: {target}: {error}. Nothing sent.", file=sys.stderr)
        return 1
    from engine.seats import ResolveStatus
    if resolved.kind == "role":
        if resolved.role in ("primary", "inbox"):
            if resolved.redirect:
                print(resolved.redirect)
            return await run_manager(args, text, resolved.role, who=who)
        return await run_standing(args, resolved, text, nnn, who=who, allocator=allocator,
                                  relay=getattr(args, "relay", None))
    if resolved.status == ResolveStatus.UNKNOWN:
        print(f"❓ UNKNOWN: {target}: {resolved.reason or 'target could not be resolved'}. Nothing sent.")
        return oc_backend.EXIT_UNKNOWN
    if resolved.status != ResolveStatus.LIVE or not resolved.session:
        print(f"REFUSED: {target}: {resolved.reason or resolved.status.value}. Nothing sent.")
        return 1
    if resolved.redirect:
        print(f"↪️  {resolved.redirect}")
    recipient = resolved.canonical or f"session:{resolved.session}"
    program = _program_handle(recipient) if recipient.lower().startswith("program:") else None
    return await _enqueue_program_target(args, recipient, text, who=who, nnn=nnn, program=program)



def note_immediate(args: argparse.Namespace, text: str, message: str, relay: dict | None) -> str | None:
    """Why a ``--note`` request is not a quiet note (contract [ap:YTGG90] §6.7: a ruling, Dan's words or input that
    needs its answer takes the existing immediate send, never filed in place of its delivery), read off the request's
    own flags and the label this script composed, never a prose guess → the reason, or None (a record note)."""
    if args.rules:
        return "a ruling is never a quiet note"
    if relay:
        return "the inbox's relay of the primary's own words is delivered, never filed"
    if dans_words(message):
        return "Dan's own words are never a quiet note"
    if RELAY_MARKER in (text or ""):
        return "a relayed question needs its answer or its launch"
    return None


# @beacon[
#   id=oc_steer@run_note,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=The record-only note (contract YTGG90 §6.7; oc.sh steer P --note --note-id ID): the message is composed under the caller's true label (identify, voice and compose) and captured as one Workflowy note, its canonical meta_records row written through engine.meta.records, then committed once to Mail with kind=note, when=with_next and about=note:[ap:…] behind Mail.require_live; no digest queue, child process or native send. A retry under the same id reuses its stable Mail key. Dan's words, a ruling, the inbox's relay or a relayed question (note_immediate) are never quiet: the note is set aside and the existing immediate send runs. The Mail row carries the caller's canonical sender address and sender_session.,
# ]
async def run_note(args: argparse.Namespace, text: str, nnn: str | None, *, who: dict | None,
                   relay: dict | None = None, allocator: bool = False) -> int | None:
    """→ 0 committed · 2 malformed or refused · 75 pre-cutover, or None when the request is not a quiet note and
    takes the existing immediate send."""
    v = voice(who, args.rules, nnn, getattr(args, "under", None), allocator=allocator, relay=relay)
    message = compose(text, args.rules, nnn, sender=v["sender"], under=v["under"], reply=v["reply"],
                      via=v.get("via"), adds=getattr(args, "adds", None))
    why = note_immediate(args, text, message, relay)
    if why:
        print(f"📨 --note set aside: {why}, so it goes at once like any steer (never filed in place of its delivery).")
        return None
    program_ap = _program_handle(args.program)
    print(f"NOTE → {args.program} · id {args.note_id} · {v['kind']}")
    if args.dry_run:
        print(message)
        print("DRY RUN — nothing recorded, queued or sent. A real run records it in the program's 📁 Working notes "
              "(else its root) and commits one Mail line for its Conductor's next message.")
        return 0
    if program_ap is None:
        print("REFUSED: --note needs a program handle ([ap:X]). Nothing recorded or sent.", file=sys.stderr)
        return 2
    from engine.msg import MailError, MailNotLive
    try:
        store, mail = _mail_open()
    except Exception as error:  # noqa: BLE001
        print(f"REFUSED: the mailbox store is unavailable ({type(error).__name__}: {error}). Nothing sent.",
              file=sys.stderr)
        return 1
    try:
        mail.require_live()
        parent, where = await program_record_home(args.program)
        reply = await record_steer(parent, program_ap, name=f"🗒️ Note · {args.note_id}", body=message)
        data = note_json(reply) or {}
        ap_raw = find_yaml_key(data, "ap_id")
        node_uuid = find_yaml_key(data, "uuid")
        node_ap = _program_handle(f"[ap:{ap_raw}]" if ap_raw and not str(ap_raw).startswith("[") else ap_raw)
        if node_ap is None:
            print(f"FAILED: the note was captured without an Anchor Point id ({str(reply)[:300]}). Nothing sent.",
                  file=sys.stderr)
            return 1
        try:
            await freeze_record(node_ap, by="oc.sh steer --note")
        except Exception:  # noqa: BLE001 — the record already stands
            pass
        _record_note_meta(store, node_ap, program_ap, node_uuid)
        row = _mail_commit(store, mail, recipient=f"program:{program_ap}", text=message, kind="note",
                           when="with_next", program=program_ap, about=f"note:{node_ap}", repeats=None,
                           key=f"note:{program_ap}:{args.note_id}",
                           identity=_mail_identity(args, who, nnn),
                           records=({"role": "steer_record", "parent_uuid": str(parent),
                                     "node_uuid": str(node_uuid), "node_ap": node_ap},),
                           sender_session=(who or {}).get("conversation"))
        print(f"🗒️ note {node_ap} recorded in {where} · committed as Mail M-{row['id']} (with_next) · "
              "frozen · no answer requested; nothing was sent")
        return 0
    except MailNotLive:
        print("NOT LIVE: Mail cutover_state is not live; nothing recorded or sent (exit 75).", file=sys.stderr)
        return 75
    except MailError as error:
        print(f"REFUSED: {error}. Nothing sent.", file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001
        print(f"FAILED: {type(error).__name__}: {error}. Nothing sent.", file=sys.stderr)
        return 1
    finally:
        try:
            store.close()
        except Exception:  # noqa: BLE001
            pass


# @beacon[
#   id=oc_steer@run_manager,
#   slice_labels=opc-basic,opc-manager,opc-addressing,
#   kind=ast,
#   comment=Route Manager steers to one Mail commitment behind require_live after the unchanged policy, label, cap, record and logged_only logic: role:primary / role:inbox / manager for the on-duty routes and session:<conversation> for an explicit Manager, with the caller's dispatch and delivered hooks on the Mail identity and no native send or CLI queue; --dry-run prints the receipt and composed message only.,
# ]
async def run_manager(args: argparse.Namespace, text: str, handle: str, *, who: dict | None = None,
                      stamp: tuple[str, str] | None = None, state: dict | None = None) -> int:
    """One session steering a Manager: shared policy and status note, then one committed Mail row.
    `who`: the caller's identity when already read; `stamp`: a Manager sender's verified (number, source).
    `state`: reuse an automated caller's duty directory instead of reading it again.
    --allocator is automation, not the calling Manager: use the existing
    non-Manager target rights without a Manager sender stamp. Keep the actual
    caller for record placement. Manager sessions may message older or closed targets; non-Manager rights stay unchanged.
    For a non-Manager, naming the current primary by number does not bypass the inbox.
    """
    if state is None:
        state = await oc_managers.manager_state(who=who)
    who = state["caller"]
    allocator = getattr(args, "allocator", False)
    tripwire = getattr(args, "tripwire", False)
    desk = getattr(args, "desk", None)
    fixed = ALLOCATOR_SENDER if allocator else TRIPWIRE_SENDER if tripwire else (
        f"Desk-{int(desk):03d}" if desk else None)   # automation, never the caller
    kind = oc_managers.kind_of(who)
    non = bool(fixed) or kind in oc_managers.NON_MANAGER
    caller_label = fixed or who.get("label", "the caller")
    under = getattr(args, "under", None)
    inbox = str(handle or "").strip().lower() == "inbox"

    def refused(line: str, target: str | None = None, instead: str | None = None, sender: str | None = None) -> int:
        to = (f"Manager-Session-{target}" if target else "the current primary" if primary
              else "the inbox agent" if inbox else "the Manager on duty" if current else handle)
        print(f"STEER → {to}"
              + (f" · from Manager-Session-{sender}" if sender else f" · from {caller_label}" if non else ""))
        print(f"REFUSED: {line}. Nothing sent.")
        if instead:
            print(f"Steer the current Manager (Manager-Session-{instead}) instead:\n  "
                  + oc_managers.steer_command("" if non else instead, sender, args.file, args.rules))
        return 1

    current = str(handle or "").strip().lower() in ("current", "")
    primary = str(handle or "").strip().lower() == "primary"
    sender = note = None
    warnings: list[str] = []
    kinds = verdict = None
    if non:
        if args.session is not None and not fixed:
            return refused(oc_managers.sender_identity(state, args.session, "--session")[1])
        if under:
            return refused(f"--under is a Manager's own ruling under a recorded delegation; {caller_label} is not "
                           "a Manager")
        if not inbox:   # to the Manager on duty: a structured message takes its class from the delivery table (§17)
            kinds, verdict = delivery_class(text, caller_label, who)
        if verdict is not None and (current or primary):
            if verdict.cls == "log only":
                return logged_only(caller_label, kinds, verdict, text)
            if verdict.cls == "at once":   # straight to the primary (the tripwire, a money warning, a word for Dan)
                current, primary = False, True
    else:
        nnn, source = stamp or manager_session_and_source(args)
        if not stamp:
            _, nnn = await verify_manager_session(nnn, source)   # the stamp is verified before anything is sent
        sender, note = oc_managers.sender_identity(state, nnn, source)
        if args.rules and not under and (warning := unquoted_rules_warning(text)):
            print(warning)
    role = str(handle or "").strip().lower()
    if role not in ("inbox", "primary") and oc_managers.standing_roles().get(role) == "held":
        if non and args.rules and not getattr(args, "relay", None):
            return refused(f"{caller_label} never rules the {role}, so send it as a message (--asks): rulings come "
                           "from Dan, through a Manager")
        from engine.seats import Seats
        return await run_standing(args, Seats.open().resolve(f"role:{role}"), text, sender, who=who,
                                  allocator=allocator, relay=getattr(args, "relay", None))
    at_once = verdict is not None and verdict.cls == "at once"
    if current or primary or inbox:
        duty = (oc_managers.inbox_target(state) if inbox else
                oc_managers.current_target(state, manager=not non, primary=primary, allocator=allocator and not at_once))
        if duty["id"] is None:
            return refused(duty["why"], sender=sender)
        if duty.get("kind") == "inbox":
            return await run_inbox(args, text, state, duty, who=who, allocator=allocator, sender=sender, note=note,
                                   delivery=(kinds, verdict) if verdict is not None else None)
        tid, conv = duty["id"], duty["conversation"]
        why = (f"{duty['how']}, at once (the delivery table: {verdict.why})" if at_once else
               duty["how"] if primary else f"the Manager on duty: {duty['how']}")
        warnings = list(duty.get("warnings") or [])
        how = str(duty.get("how") or "")
        if "does not cover" in how or "no inbox agent covers (" in how:
            warnings.append(how)
    else:
        tid, conv, why = oc_managers.resolve_target(state, handle)
        if (non and not fixed and kind != "inbox" and tid and tid == state.get("current")
                and oc_managers.norm(handle.strip().strip("`'\"")) == tid and not at_once):
            if verdict is not None and verdict.cls == "log only":
                return logged_only(caller_label, kinds, verdict, text)
            duty = oc_managers.current_target(state)
            if duty.get("kind") == "inbox":
                return await run_inbox(args, text, state, duty, who=who, allocator=allocator, sender=sender, note=note,
                                       delivery=(kinds, verdict) if verdict is not None else None)
        if tid and conv and why:
            warnings.append(why)
    policy_who = {"kind": "session"} if fixed else who
    rule = oc_managers.steer_rule(state, sender, tid, who=policy_who if non else None) if tid and (sender or non) else None
    if rule is None or not rule["allowed"]:
        return refused(why if not tid else note if rule is None else rule["why"], tid,
                       rule and rule["instead"], sender)
    if non and args.rules:
        return refused(f"{caller_label} never rules a Manager, so send it as a message (--asks): rulings come from "
                       "Dan, through a Manager", tid)
    from_inbox = not fixed and kind == "inbox"
    cap = (TRIPWIRE_CAP if tripwire else ARCHIVE_CAP if getattr(args, "archive_notice", False)
           else DESK_CAP if desk else INBOX_CAP if from_inbox else MANAGER_CAP)
    if non and len(text) > cap:
        return refused(f"the message is {len(text):,} characters, and one from {caller_label} to a Manager is at most "
                       f"{cap:,}: put the detail in a node and pass its handle", tid)
    if note:
        print(note)
    if conv is None:
        print(f"REFUSED: no conversation carries Manager-Session-{tid} in its title or labels; pass its id with "
              "--manager cc-…, agy-… or ses_… (`oc.sh managers` lists them). Nothing sent.")
        return 1
    t = oc_managers.classify(state, tid)
    target_note = None
    if rule["reopen"]:
        target_note = (f"You are sub-session {tid}, and your page {t['page']['page']} is 🔚 closed. Reopen it first (its "
                       "leading 🔚 back to 🟢 with node.update_emoji, as SUB-SESSIONS [ap:M8T0EO] says), then proceed.")
    elif t["kind"] == "sub" and t["state"] == "closed":
        target_note = f"You are sub-session {tid}, and your page {t['page']['page']} is 🔚 closed."
    elif t["kind"] == "primary" and t["state"] == "older":
        target_note = (f"You are Manager-Session-{tid}, no longer the current Manager; "
                       f"Manager-Session-{state['current']} is current.")
    origin = (f"{fixed} (automation, not Dan)" if fixed else
              f"{who['label']} ({who['kind']}, not a Manager)" if non
              else f"Manager-Session-{sender} ({oc_managers.role_of(oc_managers.classify(state, sender))})")
    header = [f"Manager: Manager-Session-{tid} ({oc_managers.role_of(t)}) ← {origin}",
              f"rule: {rule['why']}"] + ([f"conversation: {why}"] if why else []) + [f"⚠️  {w}" for w in warnings]
    if non and not getattr(args, "automated_notice", False):
        args.record = True   # a program's question to a Manager is always recorded
    record_parent = record_where = None
    record_preview = None
    if args.record or args.dry_run:
        seat = oc_managers.kind_of(who) in ("worker", "lead seat", "helper")
        if non and seat and who.get("socket"):
            record_parent, record_where = who["socket"], f"its socket {who['socket']}"
        elif non and who.get("program"):
            record_parent, record_where = await program_record_home(who["program"])
        elif non and who.get("socket"):
            record_parent, record_where = who["socket"], f"its socket {who['socket']}"
        else:
            record_parent, record_where = await manager_record_home(state, t)
        record_preview = f"in {record_where}" + (" (always, from a non-Manager sender)" if non else "")
        header.append(f"record: {record_preview}")
    if fixed:
        message = compose(f"{target_note}\n\n{text}" if target_note else text, False, None, sender=fixed)
        kind = f"{fixed} {WRITES} · its own, not Dan's"
        record_name = f"📨 Steer · for Manager-Session-{tid} · from {fixed} · {today()}"
    elif non:
        # the inbox agent's batch is answered in the primary's own chat, never by a steer back: no reply route
        message = compose_manager(text, False, None, label=who["label"],
                                  reply=None if from_inbox else _reply_hint(who.get("reply")))
        kind, record_name = (f"{who['label']} {WRITES} · its own, not Dan's",
                             f"📨 Steer · for the Manager (Manager-Session-{tid}) · from {who['label']} · {today()}")
    else:
        message = compose_manager(text, args.rules, sender, target_note, under=under, adds=getattr(args, "adds", None))
        kind = (f"{'Dan rules, relayed' if args.rules and not under else 'rules, under ' + under if under else WRITES}"
                f" · from Manager-Session-{sender}")
        record_name = f"📨 Steer · for Manager-Session-{tid} · from Manager-Session-{sender} · {today()}"
    ctx = {"message": message, "header": header, "kind": kind, "record_parent": record_parent,
           "record_where": record_where, "record_preview": record_preview, "record_name": record_name, "target": tid,
           "warnings": [f"⚠️  {w}" for w in warnings],
           "on_dispatch": getattr(args, "on_dispatch", None),
           "on_delivered": getattr(args, "on_delivered", None)}
    short = f"Manager-Session-{tid}"
    if getattr(args, "model", None) or getattr(args, "variant", None):
        print(f"❌ --model/--variant do not switch a Manager during a Mail steer ({conv['id']}); nothing sent.")
        return 1
    if current:
        recipient = "manager"
    elif role == "primary":
        recipient = "role:primary"
    elif role == "inbox":
        recipient = "role:inbox"
    else:
        recipient = f"session:{conv['id']}"
    print(f"STEER → {short} ({conv['id']}) · {ctx['kind']}")
    for line in header:
        print(f"  {line}")
    if getattr(args, "dry_run", False):
        print(message)
        print("DRY RUN: nothing sent.")
        return 0
    identity = _mail_identity(args, who, sender, allocator=allocator, inbox_sender=from_inbox)
    return await _enqueue_mail(args, recipient=recipient, text=message, who=who, nnn=sender,
                               program=_program_handle(getattr(args, "program", None)),
                               identity=identity, wake_landed=False,
                               on_dispatch=ctx["on_dispatch"], on_delivered=ctx["on_delivered"],
                               record_parent=ctx["record_parent"], record_name=ctx["record_name"])


def delivery_class(text: str, label: str | None, who: dict | None = None) -> tuple:
    """A non-Manager's message to the Manager on duty → (its kinds, the delivery table's verdict) when it is structured
    (a notice sender's fixed label, the allocator's headline kind, an opening for Dan or an RTM halt: engine.seats.policy
    kind_of); (None, None) for free text, which the inbox's disposition classes."""
    from engine.seats import policy
    kinds = policy.kind_of(label, text)
    if not kinds:
        return None, None

    def store():
        from engine.seats import Seats
        return Seats.open().store
    return kinds, policy.classify(kinds, sender=label, program=(who or {}).get("program"), store=store)


def logged_only(label: str, kinds, verdict, text: str) -> int:
    """A message the delivery table logs only: journalled (`oc.sh inbox_agent log` shows it), never sent."""
    import oc_inbox_agent
    oc_inbox_agent.log_event("logged", sender=label, kinds=list(kinds or ()), summary=" ".join(text.split())[:300],
                             why=verdict.why)
    print(f"LOGGED ONLY: the delivery table logs {'/'.join(kinds or ())} from {label} ({verdict.why}): nothing sent "
          "(`oc.sh inbox_agent log` shows it).")
    return 0


# @beacon[
#   id=oc_steer@run_inbox,
#   slice_labels=opc-basic,opc-allocator-agent,opc-desk-delivery,opc-addressing,
#   kind=ast,
#   comment=Admit one message to the inbox with its true sender label and 📥N, then commit it once to Mail as role:inbox behind require_live; stores reply_route as role:allocator for allocator notices, canonical who['reply'] (program:[ap:P], socket:[ap:S], session:<id>) for non-Managers (rendered via _reply_hint in prose tails), and --manager NNN for Managers. An automated notice can retain its own record; a structured message records delivery_class for hold. MailWorker performs the native send; the admitted item is marked with the committed Mail id; --dry-run previews the item and message without admitting or committing.,
# ]
async def run_inbox(args: argparse.Namespace, text: str, state: dict, duty: dict, *, who: dict, allocator: bool,
                    sender: str | None, note: str | None, delivery: tuple | None = None) -> int:
    """Deliver one message to the covering inbox agent (current_target / inbox_target), or preview without admission.
    `delivery`: (its kinds, the delivery table's verdict) for a structured message, recorded on its item so the
    inbox's `hold` applies the table's class (delivery_class)."""
    import oc_inbox_agent
    agent = duty["inbox"]
    kind = oc_managers.kind_of(who)
    non = allocator or kind in oc_managers.NON_MANAGER
    label = ALLOCATOR_SENDER if allocator else who.get("label") if non else f"Manager-Session-{sender}"
    under = getattr(args, "under", None)

    def refused(line: str) -> int:
        print(f"STEER → {agent['title']} · from {label}")
        print(f"REFUSED: {line}. Nothing sent.")
        return 1

    if not allocator and kind == "inbox":
        return refused(f"{label} is the inbox agent: its batches go to the primary (--manager primary)")
    if non and args.rules:
        return refused(f"{label} never rules a Manager, so send it as a message (--asks): rulings come from Dan, "
                       "through a Manager")
    cap = ARCHIVE_CAP if getattr(args, "archive_notice", False) else MANAGER_CAP
    if non and len(text) > cap:
        return refused(f"the message is {len(text):,} characters, and one from {label} to the Manager on duty is at "
                       f"most {cap:,}: put the detail in a node and pass its handle")
    if note:
        print(note)
    reply_line = None
    if allocator:   # answered to the ROLE, resolved to its holder when the answer is relayed (§12.2)
        sender_kind, program, reply_route = "allocator", None, "role:allocator"
        reply_line = "oc.sh steer --manager allocator"
    elif non:
        sender_kind, program, reply_route = kind, who.get("program"), who.get("reply")
    else:
        sender_kind, program, reply_route = "manager", None, f"oc.sh steer --manager {sender}"
    verb = "rules" if args.rules else WRITES
    if args.dry_run:
        n = int(oc_inbox_agent.load().get("next_item") or 1)
    else:
        n = oc_inbox_agent.admit(session=agent["session"], sender=label, sender_kind=sender_kind, program=program,
                                 reply=reply_route, sid=None, verb=verb, under=under, text=text,
                                 kinds=delivery[0] if delivery else None, verdict=delivery[1] if delivery else None)
    body = oc_inbox_agent.tagged(n, text)
    if allocator:
        message = compose(body, False, None, sender=ALLOCATOR_SENDER, reply=reply_line)
        door_label = {"sender": ALLOCATOR_SENDER, "reply": reply_line, "who": who}
        kind_line = f"{ALLOCATOR_SENDER} {WRITES}"
    elif non:
        hint = _reply_hint(reply_route)
        message = compose_manager(body, False, None, label=label, reply=hint)
        door_label = {"sender": label, "reply": hint, "who": who}
        kind_line = f"{label} {WRITES} · its own, not Dan's"
    else:
        message = compose_manager(body, args.rules, sender, None, under=under, adds=getattr(args, "adds", None))
        route = f"oc.sh steer --manager {sender}"
        if args.rules and not under:
            door_label = {"rules": True, "nnn": sender, "reply": route, "adds": getattr(args, "adds", None), "who": who}
        else:
            door_label = {"rules": bool(args.rules), "nnn": sender, "sender": f"Manager-Session-{sender}",
                          "under": under, "reply": route, "adds": getattr(args, "adds", None), "who": who}
        kind_line = (f"{'Dan rules, relayed' if args.rules and not under else 'rules, under ' + under if under else WRITES}"
                     f" · from Manager-Session-{sender}")
    header = [f"Inbox: {agent['title']} ({agent['session']}, {agent['status']}) ← {label}",
              f"conversation: {duty['how']}", f"item: {oc_inbox_agent.TOKEN}{n}"] + [f"⚠️  {w}" for w in
                                                                                    duty.get("warnings") or []]
    if non and not getattr(args, "automated_notice", False):
        args.record = True   # a program's message to the Manager on duty is always recorded
    record_parent = record_where = record_preview = None
    if args.record or args.dry_run:
        seat = kind in ("worker", "lead seat", "helper")
        if non and seat and who.get("socket"):
            record_parent, record_where = who["socket"], f"its socket {who['socket']}"
        elif non and who.get("program"):
            record_parent, record_where = await program_record_home(who["program"])
        elif non and who.get("socket"):
            record_parent, record_where = who["socket"], f"its socket {who['socket']}"
        else:
            record_parent, record_where = agent.get("page"), f"the inbox's page {agent.get('page')}"
        record_preview = f"in {record_where}" + (" (always, from a non-Manager sender)" if non else "")
        header.append(f"record: {record_preview}")
    chained = getattr(args, "on_delivered", None)

    def delivered(info: dict) -> None:
        oc_inbox_agent.arrived(n, message_id=info.get("message_id"), conversation=info.get("conversation"))
        if chained:
            chained(info)

    ctx = {"message": message, "header": header, "kind": kind_line, "record_parent": record_parent,
           "record_where": record_where, "record_preview": record_preview, "target": agent["title"],
           "warnings": [f"⚠️  {w}" for w in duty.get("warnings") or ()],
           "on_delivered": delivered, "on_dispatch": getattr(args, "on_dispatch", None), "inbox_item": n,
           "record_name": f"📨 Steer · for the inbox agent ({agent['title']}) · from {label} · {today()}"}
    short = agent["title"]
    print(f"STEER → {short} 📥{n} ({agent['session']}) · {kind_line}")
    for line in header:
        print(f"  {line}")
    if getattr(args, "dry_run", False):
        print(message)
        print("DRY RUN: nothing admitted or sent.")
        return 0
    return await _enqueue_mail(args, recipient="role:inbox", text=message, who=who, nnn=sender,
                               program=_program_handle(program) if program else None,
                               identity=_mail_identity(args, who, sender, allocator=allocator,
                                                       inbox_sender=(kind == "inbox")),
                               kind="ruling" if args.rules else None, when="now", wake_landed=False,
                               on_dispatch=ctx["on_dispatch"], on_delivered=delivered, inbox_item=n,
                               record_parent=record_parent, record_name=ctx["record_name"])


async def manager_record_home(state: dict, target: dict) -> tuple[str | None, str]:
    """Where --record puts a Manager steer: the target primary's own Dock, current or older, or a sub-session's
    sub-Dock named on its page. A page that names no sub-Dock takes the record itself."""
    if target["kind"] == "primary":
        dock = next((s["dock"] for s in state["sessions"] if s["kind"] == "primary" and s["id"] == target["id"]), None)
        if dock is None and target["state"] == "older":
            try:
                async with WorkflowyHTTP() as wf:
                    _, rows = await cached_children(wf, oc_managers.MANAGER_SESSIONS_DOCK)
                row = next((found[1] for r in rows if (found := newest_session_row([r]))
                            and found[0] == int(target["id"])), None)
                dock = row.get("uuid") if row else None
            except Exception:  # noqa: BLE001 — a record lookup never blocks delivery or borrows another Manager's Dock
                dock = None
        return dock, f"Manager-Session-{target['id']}'s Dock {(dock or '?')[:8]}"
    page = target["page"]
    try:
        async with Workflowy() as wf:
            _, note = await wf.read_note(page["page_uuid"])
        m = re.search(r"\*\*Sub-Dock:\*\*\s*`([0-9a-f]{8}-[0-9a-f-]{27})`", note)
    except Exception:  # noqa: BLE001
        m = None
    if m:
        return m.group(1), f"sub-session {target['id']}'s sub-Dock {m.group(1)[:8]}"
    return page["page_uuid"], f"sub-session {target['id']}'s page {page['page']} (it names no sub-Dock)"


async def _opencode_call(call, seconds: float):
    """Bound a synchronous OpenCode call without an executor's shutdown joining a blocked HTTP reader.
    A late reply is discarded, never followed by another send or a delivery hook."""
    import threading

    if seconds <= 0:
        raise TimeoutError
    loop = asyncio.get_running_loop()
    answer = loop.create_future()

    def settle(value, error):
        if not answer.done():
            if error is not None:
                answer.set_exception(error)
            else:
                answer.set_result(value)

    def work():
        try:
            value, error = call(), None
        except BaseException as exc:  # propagate the call's failure on the caller's loop
            value, error = None, exc
        try:
            loop.call_soon_threadsafe(settle, value, error)
        except RuntimeError:  # the command already ended at its deadline
            pass

    threading.Thread(target=work, name="OpenCode steer", daemon=True).start()
    return await asyncio.wait_for(answer, timeout=seconds)


# @beacon[
#   id=oc_steer@run_opencode,
#   slice_labels=opc-basic,opc-mail,opc-opencode-sessions,
#   kind=ast,
#   comment=Mail custody for an OpenCode target (kept for callers that still pass one): compose the labelled steer once and commit it through Mail.send behind require_live; MailWorker performs the native send, so no CLI queue loop or native input runs here.,
# ]
async def run_opencode(args: argparse.Namespace, session: dict, short: str, row: dict | None, text: str,
                       nnn: str | None, manager: dict | None = None, who: dict | None = None) -> int:
    """Commit one labelled steer to an OpenCode session's Mail recipient; MailWorker owns the native send."""
    return await _enqueue_target(args, session.get("id"), text, who=who, nnn=nnn, manager=manager)


class _DeliverWait(argparse.Action):
    """Remember an explicit observation window without changing either native backend's existing default."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        namespace.deliver_wait_explicit = True


def build_parser() -> argparse.ArgumentParser:
    """The command line, shared by main() and in-process callers (oc_inbox_agent sends its batches and relays through
    it, so every label and route is this script's own). Keep explicit --deliver-wait distinct from backend defaults."""
    ap = argparse.ArgumentParser(
        usage="oc.sh steer [program | --manager [T]] --file F (--rules | --asks | --note --note-id ID) [options]",
        description="Send a labelled steer to a program, standing page, or Manager.",
        epilog="Docs: docs/REFERENCE.md (Steering; The allocator overlay).",
    )
    ap.add_argument("program", nargs="?", help="program root or standing page (omit with --manager)")
    ap.add_argument("--manager", metavar="TARGET", nargs="?", const="current",
                    help="Manager: NNN, NNN-x, ID, current, inbox, primary")
    ap.add_argument("--file", required=True, help="UTF-8 steer text file ('-' = stdin)")
    kind = ap.add_mutually_exclusive_group()   # one of them, or --note alone (main checks: a record note writes)
    kind.add_argument("--rules", action="store_true",
                      help="ruling (Dan's, --under delegation, or Conductor's)")
    kind.add_argument("--asks", "--writes", action="store_true",
                      help="non-ruling message labelled as sender's")
    ap.add_argument("--note", action="store_true",
                    help="record-only note queued for next wake (--note-id)")
    ap.add_argument("--note-id", metavar="ID", help="stable id for --note (retries reuse record)")
    ap.add_argument("--adds-file", metavar="F",
                    help="with --rules: Manager's reading below Dan's (- stdin)")
    ap.add_argument("--allocator", action="store_true", help="speak as Seat allocator (never --rules)")
    ap.add_argument("--tripwire", action="store_true", help="speak as Sentinel tripwire (--manager --asks)")
    ap.add_argument("--desk", metavar="NNN", help="speak as Desk-NNN (--rules needs --under)")
    ap.add_argument("--under", metavar="AP", help="with --rules: Manager/inbox delegation [ap:X]")
    ap.add_argument("--sid", help="explicit session id (ses_… / cc-… / agy-…)")
    ap.add_argument("--session", metavar="NNN", help="Manager stamp NNN[-x] (default: Room's primary holder)")
    ap.add_argument("--remember", action="store_true", help="retired: manager_session lives in Room; pass --session NNN instead")
    ap.add_argument("--record", action="store_true", help="capture steer AP in Working notes / socket / Dock")
    ap.add_argument("--socket", metavar="AP", help="worker steers: socket AP for --record")
    ap.add_argument("--fallback-program", metavar="AP",
                    help="fallback program if socket:/session: worker ended")
    ap.add_argument("--force", action="store_true", help="worker steers: send even if idle")
    ap.add_argument("--no-reminder", action="store_true", help="worker steers: omit steers_received reminder")
    ap.add_argument("--queue", action="store_true", help="explicit opt-in: commit Mail for the target's next turn")
    ap.add_argument("--when", choices=("now", "idle"), default=None,
                    help="Mail custody timing: now by default; idle is the explicit next-turn opt-in")
    ap.add_argument("--about", metavar="ID", default=None,
                    help="structured reference (e.g. DR-20261208-015); repeated sends link their repeats")
    ap.add_argument("--resend", metavar="ID", default=None,
                    help="re-send linked to a prior M-<id>, a DR-… reference, or a prior message key")
    ap.add_argument("--wake-landed", action="store_true",
                    help="wake the target although the message asks for no new turn")
    ap.add_argument("--no-redirect", action="store_true", help="do not carry a handover redirect into Mail")
    ap.add_argument("--follow-up", metavar="AP", default=None, help="Dan's follow-up Anchor Point ([ap:X])")
    ap.add_argument("--offer", action="store_true", help="commit the message as an offer")
    ap.add_argument("--wait", action="store_true", help="watch the committed Mail row for up to --max seconds")
    ap.add_argument("--max", metavar="SEC", type=float, default=CLAUDE_QUEUE_MAX,
                    help=f"Claude --queue wait seconds (default {CLAUDE_QUEUE_MAX:.0f})")
    ap.set_defaults(deliver_wait_explicit=False)
    ap.add_argument("--deliver-wait", metavar="SEC", type=float, default=CLAUDE_DELIVER_WAIT, action=_DeliverWait,
                    help=f"delivery/ack wait sec (CC {CLAUDE_DELIVER_WAIT:.0f}; OC 4/60 cap)")
    ap.add_argument("--dry-run", action="store_true", help="preview target, status and message; send nothing")
    ap.add_argument("--model", help="Claude: switch model anthropic/M[#lvl] first")
    ap.add_argument("--variant", metavar="LVL", choices=("low", "medium", "high", "xhigh", "max"),
                    help="Claude: switch thinking (low..max) first")
    from oc_allocator_queue import queue_flags
    queue_flags(ap, keep=True)
    for act in ap._actions:
        flag = act.option_strings[0] if act.option_strings else ""
        if flag.startswith("--queue-") and flag.endswith("-file"):
            act.metavar = "F"
            act.help = f"UTF-8 file or - (stdin) for {flag[:-5]}"
        elif flag.startswith("--queue-"):
            field = flag.removeprefix("--queue-")
            act.metavar = "CLS" if field == "class" else "TEXT"
            act.help = f"optional allocator {field}"
        elif flag == "--keep-hold":
            act.help = "keep allocator hold across resume"
    return ap


def main() -> None:
    ap = build_parser()
    args = ap.parse_args()
    if bool(args.program) == bool(args.manager):
        ap.error("give a program root, or --manager (not both)")
    if args.manager and args.sid:
        ap.error("--manager names its own target: drop --sid")
    if not (args.rules or args.asks or args.note):
        ap.error("one of the arguments --rules --asks/--writes --note is required")
    if bool(args.note) != bool(args.note_id):
        ap.error("--note and --note-id go together: a record-only note names its stable id (a retry reuses it)")
    if args.note and (args.sid or args.queue or args.model or args.variant):
        ap.error("--note records a note for the program's Conductor and sends nothing: give the program root "
                 "alone (no --sid, --queue, --model or --variant)")
    if args.adds_file and args.adds_file == args.file == "-":
        ap.error("--file and --adds-file cannot both read stdin: give one of them a file")
    if args.under:
        if not args.rules:
            ap.error("--under goes with --rules: a ruling under the delegation it names")
        core = oc_backend.ap_core(args.under) or (args.under.strip() if re.fullmatch(r"[A-Z0-9]{4,}", args.under.strip())
                                                  else None)
        if not core:
            ap.error(f"--under {args.under!r} is not an Anchor Point handle ([ap:X])")
        args.under = f"[ap:{core}]"
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
