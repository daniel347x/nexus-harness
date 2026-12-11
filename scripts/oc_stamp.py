#!/usr/bin/env python3
"""oc_stamp.py — the launch stamp and the send stamp: what a session is for and what woke it, written at the source.

The shared contract of the launch-stamp program ([ap:CLOD2S]): the launchers and senders write these values (Piece A),
the usage ledger and History read them back (Piece B). Pure: standard library only, no I/O, never raises on bad input
(`oc.sh stamp --rows`, main, is the one printer).

  · The LAUNCH STAMP is seven flat keys (LAUNCH_KEYS) in a Claude seat's launch `labels` and in an OpenCode session's
    `metadata`: `stamp_v` (1), `row` (the codebook row · sub-row code the launcher intends, ROWS), `row_by` (`default` ·
    `role` · `override`), `leg` (1 at a launch), `socket`, `launcher` (LAUNCHERS) and `program`.
  · The SEND STAMP is one object (SEND_KEYS) on a message sent into a session: Claude `receipt["stamp"]`, OpenCode
    `metadata.stamp` on the prompt. `kind` is one of KINDS; `sender` is the caller's session id (or `terminal`, `host`,
    a script's name), `sender_kind` one of SENDER_KINDS; a launch or follow-up names its `socket` and `line` (the line
    of work it serves, engine.meta.vocab's: the session's own launch metadata or labels carry it too).

ROWS is the one list of row codes: the scripts validate `--row` against it, the usage ledger normalizes read rows to
it, and every other place that needs the codes points here (`oc.sh stamp --rows`, or `beacon.snippet ROWS`).

Warn, never refuse: a writer returns its stamp with a list of warnings (an unknown row, kind or launcher is kept as
given; a handle that is not an AP is kept as given); the caller prints at most one ⚠️ line and launches or sends anyway.
The one exception is a launcher's own `--row`, refused before anything is created (row_refusal).
"""
from __future__ import annotations

import math
import re

import anchor_ids  # the one AP codec

STAMP_VERSION = 1
LAUNCH_KEYS = ("stamp_v", "row", "row_by", "leg", "socket", "launcher", "program")
SEND_KEYS = ("v", "kind", "sender", "sender_kind", "leg", "socket", "row", "line")   # 8: the host's cap on a stamp

# Contract Amendment 3: a helper's row is `HELPER.‹its parent's t3 row name›`, verbatim as the taxonomy writes it
# (`session_rows_t3.sub_code`), so stamped and read rows compare by string. Stamped family → t3 row name.
T3_ROW_NAMES: dict[str, str] = {
    "IMPL": "Implementer",
    "RESEARCH": "Research and analysis",
    "PROSE": "Prose",
    "PREPASS": "Pre-pass base",
    "SPEC_AUTHOR": "Spec author",
    "PROMPT_AUTHOR": "Prompt author",
    "CONSOLIDATOR": "Consolidator",
    "CONDUCTOR": "Conductor",
    "MGR_TOOL": "Manager tools and relays",
    "READER": "Readers and planners",
    "SURVEY": "Readers and planners",
    "AUDIT_IMPL": "Auditor of an implementation",
    "AUDIT_SPEC": "Auditor of a specification",
    "AUDIT_REMED": "Auditor of a remediation (chain round)",
    "AUDIT_WAVE": "Auditor of a wave's whole result",
    "AUDIT_CONSOL": "Auditor of a consolidation",
    "AUDIT_OTHER": "Auditor, other judgments",
    "ANALYST": "Analysts",
    "EXPERIMENT_SUBJECT": "Experiment subjects",
    "HOUSEKEEPING": "Operations housekeeping",
    "FORKLIFT": "Forklift agent",
    "MANAGER": "Manager",
    "RECON_FALLBACK": "Reconnaissance",
}

# The one list of row codes (code → label): codebook t3's rows and sub-rows (area 3 with the Manager's lock [ap:AU19N4]
# applied, plus t3 §1's rows that area 3 lacks). FAMILY alone is the code a launcher stamps when it cannot know the
# sub-row. Kept in families, each family's own code first: row_options prints it in this order.
ROWS: dict[str, str] = {
    "FORKLIFT": "Forklift",
    "FORKLIFT.seed_launch": "seeds and launches a program",
    "MGR_TOOL": "Manager tool",
    "MGR_TOOL.boom": "boom (a program summary for the Manager)",
    "MGR_TOOL.finder": "finder",
    "MGR_TOOL.desk_report": "automatic Desk report writer",
    "MGR_TOOL.watch": "watch",
    "MGR_TOOL.allocator": "allocator agent (Allocator-NNN)",
    "MGR_TOOL.inbox": "inbox agent (Inbox-NNN)",
    "MGR_TOOL.status": "story-so-far and status checks",
    "MGR_TOOL.steer_relay": "steer and relay",
    "PREPASS": "Pre-pass",
    "PREPASS.base": "pre-pass base",
    "PROMPT_AUTHOR": "prompt author",
    "CONSOLIDATOR": "Consolidator",
    "CONSOLIDATOR.report": "consolidation report",
    "CONSOLIDATOR.fan_in": "fan-in of parallel candidates",
    "SPEC_AUTHOR": "Spec author",
    "SPEC_AUTHOR.write": "writes a specification",
    "SPEC_AUTHOR.revise": "revises a specification",
    "SPEC_AUTHOR.experiment_design": "experiment design",
    "AUDIT_SPEC": "Specification audit",
    "AUDIT_SPEC.single": "single auditor",
    "AUDIT_SPEC.findings": "findings auditor",
    "AUDIT_SPEC.adjudicator": "adjudicator",
    "AUDIT_SPEC.strictness": "strictness pass",
    "AUDIT_SPEC.readiness": "reads a plan as its implementer would, before the build (a relay series or an ordinary leg)",
    "AUDIT_IMPL": "Implementation audit",
    "AUDIT_IMPL.single": "single auditor",
    "AUDIT_IMPL.findings": "findings auditor",
    "AUDIT_IMPL.adjudicator": "adjudicator",
    "AUDIT_IMPL.closure": "closure audit",
    "AUDIT_IMPL.piece_check": "checks one finished relay piece before its dependants start",
    "AUDIT_REMED": "Remediation audit",
    "AUDIT_REMED.focused": "focused auditor",
    "AUDIT_REMED.findings": "findings auditor",
    "AUDIT_REMED.adjudicator": "adjudicator",
    "AUDIT_WAVE": "Wave audit",
    "AUDIT_WAVE.integration": "integration audit",
    "AUDIT_WAVE.generator": "Waypoint generator",
    "AUDIT_WAVE.fill_shard": "Waypoint fill shard",
    "AUDIT_WAVE.verdict_writer": "Waypoint verdict writer",
    "AUDIT_CONSOL": "Consolidation audit",
    "AUDIT_CONSOL.single": "single auditor",
    "AUDIT_OTHER": "Other audit",
    "AUDIT_OTHER.census": "census",
    "AUDIT_OTHER.ledger_review": "Ledger review",
    "AUDIT_OTHER.plan_review": "plan and program reviews",
    "AUDIT_OTHER.sealed_set": "sealed-set custody",
    "AUDIT_OTHER.other": "other audit",
    "IMPL": "Implementer",
    "IMPL.primary": "builds something new",
    "IMPL.repair": "fixes a defect, outside a chain",
    "IMPL.repair_chain": "fixes one chain round's work order",
    "IMPL.merge": "merges or lands branches",
    "IMPL.deploy": "deploys, restarts, installs",
    "IMPL.revise": "revises its own Result",
    "IMPL.step_up": "takes a piece a cheaper implementer handed up",
    "IMPL.acceptance_tests": "writes a relay series' acceptance tests before its legs",
    "RESEARCH": "Research",
    "RESEARCH.measure": "measures or counts",
    "RESEARCH.design": "design survey",
    "RESEARCH.evaluate": "evaluates options",
    "RESEARCH.experiment": "runs a pre-registered experiment",
    "RESEARCH.ideation": "ideation",
    "RESEARCH.diagnosis": "diagnosis",
    "RESEARCH.explain": "explanation for Dan",
    "RESEARCH.scouting": "outside scouting",
    "EXPERIMENT_SUBJECT": "Experiment subject",
    "EXPERIMENT_SUBJECT.replay": "replay run",
    "EXPERIMENT_SUBJECT.trial": "trial",
    "EXPERIMENT_SUBJECT.model_check": "model check",
    "ANALYST": "Analyst",
    "ANALYST.test_analyst": "test analyst",
    "ANALYST.wallclock": "wall-clock optimizer",
    "ANALYST.tower": "Tower architecture clearance",
    "ANALYST.test_runner": "test runner and evidence collector",
    "READER": "Readers and planners",
    "READER.navigator": "navigator",
    "READER.planner": "planner",
    "PROSE": "Prose",
    "PROSE.prose": "prose for the human",
    "PROSE.docs": "documentation",
    "PROSE.presentation": "presentation",
    "HOUSEKEEPING": "Housekeeping",
    "HOUSEKEEPING.operations": "machines",
    "HOUSEKEEPING.curation": "Workflowy and program curation",
    "SURVEY": "Survey",
    "SURVEY.support": "support survey (one-off reconnaissance for another seat)",
    "RECON_FALLBACK": "fallback row",
    "UNCLEAR": "unclear (reader-only)",
    # Codebook t3 §1's rows that area 3 lacks.
    "CONDUCTOR": "Conductor",
    "CONDUCTOR.fork": "Conductor fork",
    "MANAGER": "Manager",
    "MANAGER.native_subagent": "Manager's native subagent (reader-only)",
    "HELPER": "Helper",
    "HELPER.quick": "helper of a quick worker",
    "HELPER.seat": "helper of a program seat, dispatched worker or lead",
    "HELPER.fork": "helper of a Manager's fork",
    "HELPER.conductor": "helper of a Conductor",
    # Amendment 3: by the parent's row (`HELPER.Conductor` differs from the launch form `HELPER.conductor` by case).
    **{f"HELPER.{name}": f"helpers of: {name}" for name in dict.fromkeys(T3_ROW_NAMES.values())},
    "MEASURE_HELPER": "measurement helper",
    "NO_NODE": "No node by design",
    "NO_NODE.tap": "tap",
    "NO_NODE.probe": "probe",
    "NO_NODE.warm": "parked warm base",
}
READER_ONLY_ROWS = {"UNCLEAR", "MANAGER.native_subagent"}
AUTO_HELPER_ROWS = frozenset(f"HELPER.{name}" for name in dict.fromkeys(T3_ROW_NAMES.values()))

# The role words a launch already computes for its title (oc_seat.title_role, lower case, spaces) → the default row.
# Auditors take their family from their container (AUDIT_ROLES, audit_family; Amendment 1), never from this table.
ROLE_ROWS: dict[str, str] = {
    "implementer": "IMPL.primary",
    "step down implementer": "IMPL.primary",
    "step up implementer": "IMPL.step_up",
    "spec author": "SPEC_AUTHOR.write",
    "series author": "SPEC_AUTHOR.write",
    "test author": "IMPL.acceptance_tests",
    "prompt author": "PROMPT_AUTHOR",
    "consolidator": "CONSOLIDATOR.report",
    "consolidation auditor": "AUDIT_CONSOL.single",
    "test analyst": "ANALYST.test_analyst",
    "wall-clock optimizer": "ANALYST.wallclock",
    "wall clock optimizer": "ANALYST.wallclock",   # role_row's normalized key (hyphens read as spaces)
    "wallclock optimizer": "ANALYST.wallclock",    # its socket's session_role: WALLCLOCK_OPTIMIZER
    "navigator": "READER.navigator",
    "planner": "READER.planner",
    "prose worker": "PROSE.prose",
    "documentation maintainer": "PROSE.docs",
    "pre pass": "PREPASS.base",
    "support": "SURVEY.support",          # Amendment 1, item 3
    "recon": "RECON_FALLBACK",            # the launch's intent; a later reading may place it in its real row
}

# Amendment 1, item 1: an auditor's family from its socket's container (any ancestor, in this priority order), its
# position from its role word. A role that names its family itself wins over the container.
AUDIT_CONTAINERS = (
    (re.compile(r"^chain\b", re.I), "AUDIT_REMED"),
    (re.compile(r"^waypoint\b|\bintegration\s+audit\b", re.I), "AUDIT_WAVE"),
    (re.compile(r"^spec(?:-set)?\s+audit\b", re.I), "AUDIT_SPEC"),
    (re.compile(r"\b(?:fidelity|consolidation)\s+audit\b", re.I), "AUDIT_CONSOL"),
    (re.compile(r"^audit\b", re.I), "AUDIT_IMPL"),
)
AUDIT_ROLES: dict[str, tuple[str | None, str]] = {
    "general auditor": (None, "single"),
    "findings auditor": (None, "findings"),
    "adjudicator": (None, "adjudicator"),
    "focused auditor": ("AUDIT_REMED", "focused"),
    "closure auditor": ("AUDIT_IMPL", "closure"),
    "whole unit auditor": ("AUDIT_IMPL", "single"),
    "spec auditor": ("AUDIT_SPEC", "single"),
    "strictness": ("AUDIT_SPEC", "strictness"),
    "readiness reader": ("AUDIT_SPEC", "readiness"),
    "piece checker": ("AUDIT_IMPL", "piece_check"),
    "consolidation auditor": ("AUDIT_CONSOL", "single"),
}

LAUNCHERS: tuple[str, ...] = (
    "oc_seat.quick", "oc_seat.dispatch", "oc_seat.fork", "oc_seat.fork_self", "oc_seat.forklift", "oc_seat.warm",
    "oc_launch", "oc_launch.resume", "oc_launch.self_resume", "oc_quick", "oc_view.research", "oc_view.find",
    "oc_view.answer", "oc_relay", "oc_seat.fork_self_conductor", "oc_seat.fork_return_conductor",
)
KINDS: tuple[str, ...] = (
    "launch", "follow-up", "steer", "relay", "question", "recovery", "restart", "quota", "human", "notice",
)
SENDER_KINDS: tuple[str, ...] = (
    "manager", "conductor", "worker", "lead seat", "helper", "fork", "session", "unknown",
    "host", "script", "human", "runtime", "allocator", "inbox",
)
ROW_BY = ("default", "role", "override")

_BARE_HANDLE_LEN = 6   # the legacy bare core: six upper-case ASCII alphanumerics (a bare word is never an AP)
_ROWS_FOLDED: dict[str, str] = {}
for _code in ROWS:  # the first code wins a case-folded tie, so `helper.CONDUCTOR` still reads as the launch form
    _ROWS_FOLDED.setdefault(_code.casefold(), _code)
_KIND_ALIASES = {"followup": "follow-up", "follow_up": "follow-up", "follow up": "follow-up"}


def _scalar(value):
    """A label- and metadata-safe scalar: strings, finite numbers, booleans and None pass; anything else is its str()."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    try:
        return str(value)[:2000]
    except Exception:  # noqa: BLE001 — never raise on bad input
        return "<unprintable>"


# @beacon[
#   id=oc-stamp@ap_handle,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The canonical `[ap:CORE]` form (core upper case) of a program or socket handle through anchor_ids.canonical_ap, admitting a bare handle only as the legacy six-character ASCII-alphanumeric core with no lowercase letters (an all-digit core is valid), or None for no handle or one that is not an AP; callers keep a non-AP as given, with a warning.,
# ]
def ap_handle(value) -> str | None:
    """`[ap:k7m2qf]`, `ap:K7M2QF`, `123456` or a bare six-character core with no lowercase letter → `[ap:K7M2QF]`;
    anything else (a UUID, a title, a bare word) → None. The one AP codec decides the spelling; the bare-core rule is
    this caller's own legacy gate."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    lowered = text.lower()
    if lowered.startswith("[ap:") or lowered.startswith("ap:"):
        return anchor_ids.canonical_ap(text)
    if len(text) == _BARE_HANDLE_LEN and text.isascii() and text.isalnum() and text == text.upper():
        return anchor_ids.canonical_ap(text)
    return None


def check_row(code):
    """(the canonical code, None) for a known row; (the value as given, a warning) for an unknown one; (None, None)
    for no row. Case is normalised only to a known code; reader-only rows are known (a writer warns on them itself)."""
    if code is None:
        return None, None
    if not isinstance(code, str):
        return _scalar(code), f"row {code!r} is not a string"
    text = code.strip()
    if not text:
        return None, None
    if text in ROWS:  # exact first: `HELPER.Conductor` and `HELPER.conductor` are both codes
        return text, None
    known = _ROWS_FOLDED.get(text.casefold())
    if known:
        return known, None
    return text, f"unknown row {text!r}"


# @beacon[
#   id=oc-stamp@row_options,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=List the one ROWS vocabulary, including separate ANALYST.wallclock clock work and ANALYST.tower architecture clearance; callers choose existing reader and verbosity projections without inventing row codes.,
# ]
def row_options(*, reader_only: bool = False, verbose: bool = False, include_all: bool = False,
                cap_flag: str = "--all") -> str:
    """ROWS for people, grouped by family.

    Default is compact one line per family (`FAMILY: .sub1, .sub2, ...`), omitting auto-computed
    `HELPER.<parent>` rows (and reader-only rows unless `include_all` or `reader_only`) with one
    `oc_common.cap_line` footer. `verbose=True` prints one code per line with its label;
    `include_all=True` includes auto `HELPER.<parent>` and reader-only rows.
    """
    show_reader_only = include_all or reader_only
    show_auto_helpers = include_all
    families: dict[str, list[str]] = {}
    omitted = 0
    for code in ROWS:
        if code in READER_ONLY_ROWS and not show_reader_only:
            omitted += 1
            continue
        if code in AUTO_HELPER_ROWS and not show_auto_helpers:
            omitted += 1
            continue
        families.setdefault(code.split(".", 1)[0], []).append(code)
    lines = []
    if verbose:
        shown_codes = [c for codes in families.values() for c in codes]
        non_space = [len(c) for c in shown_codes if " " not in c]
        width = (max(non_space) if non_space else 16) + 2
        for codes in families.values():
            for code in codes:
                indent = "  " if "." in code else ""
                label = ROWS[code] + ("  (reader-only: never passed)" if code in READER_ONLY_ROWS else "")
                lines.append(f"{indent}{code:<{max(width - len(indent), len(code) + 2)}}{label}")
    else:
        for family, codes in families.items():
            subs = []
            for code in codes:
                if "." in code:
                    sub = "." + code.split(".", 1)[1]
                    if code in READER_ONLY_ROWS:
                        sub += " (reader-only)"
                    subs.append(sub)
            head = family + (" (reader-only)" if family in READER_ONLY_ROWS else "")
            lines.append(f"{head}: {', '.join(subs)}" if subs else head)
    if omitted:
        from oc_common import cap_line
        noun = "auto helper" if show_reader_only else "auto/reader-only"
        if tail := cap_line(omitted, flag=cap_flag, noun=noun):
            lines.append(tail)
    return "\n".join(lines)


# Refusing, not warning. The Field Notes' headless rule is that an unknown value warns, never refuses, unless refusing
# protects a property you can name; the property here is that every session the Manager starts carries a valid row,
# which the usage telemetry needs. So a launcher refuses an unknown or reader-only --row wherever it takes one, and a
# missing one on the Manager's own launch forms (`required`), before anything is created; elsewhere a missing row keeps
# its default, as before.
# @beacon[
#   id=oc-stamp@row_refusal,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The one check of a launcher's --row: (the canonical code, None) when it may be stamped (case folded to a known code; none when not required); (None, the whole refusal) for an unknown or reader-only code, or a missing one where `required` (the Manager's launch forms): what was passed, why it is refused and compact options by family (row_options). The caller prints it and starts nothing.,
# ]
def row_refusal(row, *, required: bool = False, where: str = "",
                nothing: str = "Nothing started.") -> tuple[str | None, str | None]:
    """(code, None) to stamp, or (None, message) to refuse with. `where` names the launch form in a missing-row refusal;
    `nothing` is the caller's own ending (`Nothing started.`, `Nothing written.`, `Nothing sent.`)."""
    code, why = check_row(row)
    if why:
        reason = f"--row {row!r} refused: it is not a codebook row (oc_stamp.ROWS)."
    elif code in READER_ONLY_ROWS:
        reason = f"--row {code!r} refused: a reader-only row, the readers' own label, never stamped at a launch."
    elif code is None and required:
        reason = (f"--row is required here{f' ({where})' if where else ''}: every session the Manager starts carries "
                  "a valid codebook row, which the usage telemetry needs.")
    else:
        return code, None
    return None, (f"❌ {reason} {nothing}\n   Pass --row CODE, the row of this session's own work (FAMILY, or "
                  "FAMILY.sub when you know it). The options, by family (also `oc.sh stamp --rows`):\n"
                  + row_options(cap_flag="oc.sh stamp --rows --all"))


def check_kind(kind):
    """(the canonical kind, None) for one of KINDS or the reader-only `unknown`; (the value as given, a warning)
    otherwise; (None, None) for no kind."""
    if kind is None:
        return None, None
    if not isinstance(kind, str):
        return _scalar(kind), f"kind {kind!r} is not a string"
    text = kind.strip()
    if not text:
        return None, None
    folded = _KIND_ALIASES.get(text.casefold(), text.casefold())
    if folded in KINDS or folded == "unknown":
        return folded, None
    return text, f"unknown kind {text!r}"


def _check_handle(name, value, warnings):
    if value is None or value == "":
        return None
    canonical = ap_handle(value)
    if canonical:
        return canonical
    warnings.append(f"{name} {value!r} is not an [ap:…] handle")
    return _scalar(value)


def _check_leg(value, warnings, *, default=None):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        try:
            leg = int(value) if not isinstance(value, bool) else None
        except (TypeError, ValueError, OverflowError):
            leg = None
        if leg is not None and leg >= 1 and str(value).strip() == str(leg):
            return leg
        warnings.append(f"leg {value!r} is not an integer ≥ 1")
        return _scalar(value)
    return value


def audit_family(containers) -> str | None:
    """The audit family of a socket's ancestor containers (their names, decoration stripped; Amendment 1): the first
    AUDIT_CONTAINERS pattern any of them matches, in that priority order (a Chain's audits are remediation audits), or
    None when no container places it."""
    names = [re.sub(r"^\W+", "", str(name)).strip() for name in (containers or ()) if isinstance(name, str)]
    for pattern, family in AUDIT_CONTAINERS:
        if any(pattern.search(name) for name in names):
            return family
    return None


# @beacon[
#   id=oc-stamp@role_row,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The default row for a seat's declared role code: a direct valid codebook row code first, then exact AUDIT_ROLES (with container family from audit_family) or ROLE_ROWS (implementer, spec author, … SUPPORT → SURVEY.support, RECON → RECON_FALLBACK; a remediation implementer IMPL.repair_chain); unknown role words return None rather than substring-guessing.,
# ]
def role_row(role, *, remediation: bool = False, family: str | None = None) -> str | None:
    """The default row for a seat's declared role code (`IMPLEMENTER`, `spec_author`, `PRE-PASS`, `FINDINGS_AUDITOR`,
    or a direct codebook row code like `IMPL.primary`), or None. `family` is the audit family of the socket's
    container (audit_family), for auditors. Unknown role words stay None (never guessed by substring)."""
    if not isinstance(role, str):
        return None
    key = re.sub(r"[\s_-]+", " ", role).strip().casefold()
    if key in AUDIT_ROLES:
        fixed, position = AUDIT_ROLES[key]
        family = fixed or family
        if not family:
            return None
        return f"{family}.{position}" if f"{family}.{position}" in ROWS else family
    row = ROLE_ROWS.get(key)
    if row is not None:
        return "IMPL.repair_chain" if row == "IMPL.primary" and remediation else row
    direct, why = check_row(role)
    if direct and not why and direct not in READER_ONLY_ROWS:
        if direct == "IMPL.primary" and remediation:
            return "IMPL.repair_chain"
        return direct
    return None


# @beacon[
#   id=oc-stamp@t3_helper_row,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Amendment 3: a helper's row from its parent's stamped row, `HELPER.‹the t3 row name›` through T3_ROW_NAMES (IMPL.primary → HELPER.Implementer, AUDIT_REMED.focused → HELPER.Auditor of a remediation (chain round)); None for no row or an unmapped family, where the caller keeps the launch form (HELPER.quick …).,
# ]
def t3_helper_row(parent_row) -> str | None:
    """`HELPER.‹name›` for a parent's row (`FAMILY` or `FAMILY.sub`), or None when there is no row or T3_ROW_NAMES
    does not map its family. Never raises."""
    row, _ = check_row(parent_row)
    if not isinstance(row, str):
        return None
    name = T3_ROW_NAMES.get(row.split(".", 1)[0].strip().upper())
    return f"HELPER.{name}" if name else None


# @beacon[
#   id=oc-stamp@launch_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The launch stamp a launcher writes into Claude launch labels or OpenCode session metadata: all seven LAUNCH_KEYS, None where unknown (an OpenCode fork must overwrite its base's), plus the warnings to print as one ⚠️ line. ROWS stays the sole row-code catalog and LAUNCHERS stays launcher identifiers; non-program lane attribution comes from config/session_kinds.toml and birth-stamped accounting_owner rather than per-kind ROWS codes. An unknown row or launcher, a reader-only row, a non-AP handle: kept as given, warned, never refused.,
# ]
def launch_stamp(*, launcher, row=None, row_by=None, program=None, socket=None, leg=1) -> tuple[dict, list[str]]:
    """Every LAUNCH_KEY, explicit None where unknown, and the warnings. `row_by` defaults to `default` when a row is
    given without it, and is None when there is no row."""
    warnings: list[str] = []
    try:
        launcher_v = _scalar(launcher.strip() if isinstance(launcher, str) else launcher)
        if launcher_v not in LAUNCHERS:
            warnings.append(f"unknown launcher {launcher!r}")
        row_v, why = check_row(row)
        if why:
            warnings.append(why)
        elif row_v in READER_ONLY_ROWS:
            warnings.append(f"row {row_v} is reader-only")
        row_by_v = None
        if row_v is not None:
            row_by_v = _scalar(row_by) if row_by is not None else "default"
            if row_by_v not in ROW_BY:
                warnings.append(f"unknown row_by {row_by!r}")
        stamp = {
            "stamp_v": STAMP_VERSION,
            "row": row_v,
            "row_by": row_by_v,
            "leg": _check_leg(leg, warnings, default=1),
            "socket": _check_handle("socket", socket, warnings),
            "launcher": launcher_v,
            "program": _check_handle("program", program, warnings),
        }
        return stamp, warnings
    except Exception as e:  # noqa: BLE001 — a stamp problem never refuses a launch
        return ({key: None for key in LAUNCH_KEYS} | {"stamp_v": STAMP_VERSION, "launcher": _scalar(launcher)},
                warnings + [f"launch stamp failed ({type(e).__name__})"])


# @beacon[
#   id=oc-stamp@send_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The send stamp a script or the host puts on one message into a session ({v, kind, sender, sender_kind} plus leg, socket, row and line when known; Claude receipt["stamp"], OpenCode metadata.stamp), with its warnings. kind None is a site that cannot classify (readers fall back to wording); an unknown value is kept as given and warned, never refused. The line arrives cleaned by engine.meta.vocab.,
# ]
def send_stamp(*, kind, sender=None, sender_kind=None, leg=None, socket=None, row=None,
               line=None) -> tuple[dict, list[str]]:
    """`v`, `kind`, `sender`, `sender_kind` always; `leg`, `socket`, `row`, `line` only when given. At most 8 scalar
    keys (the host's cap on a stamp)."""
    warnings: list[str] = []
    try:
        kind_v, why = check_kind(kind)
        if why:
            warnings.append(why)
        elif kind_v == "unknown":
            warnings.append("kind 'unknown' is reader-only")
        sender_kind_v = _scalar(sender_kind.strip() if isinstance(sender_kind, str) else sender_kind)
        if sender_kind_v is not None and sender_kind_v not in SENDER_KINDS:
            warnings.append(f"unknown sender_kind {sender_kind!r}")
        stamp = {"v": STAMP_VERSION, "kind": kind_v, "sender": _scalar(sender), "sender_kind": sender_kind_v}
        if leg is not None:
            stamp["leg"] = _check_leg(leg, warnings)
        if socket is not None and socket != "":
            stamp["socket"] = _check_handle("socket", socket, warnings)
        row_v, why = check_row(row)
        if why:
            warnings.append(why)
        if row_v is not None:
            stamp["row"] = row_v
        if line is not None and line != "":
            stamp["line"] = _scalar(line)
        return stamp, warnings
    except Exception as e:  # noqa: BLE001 — a stamp problem never refuses a send
        return {"v": STAMP_VERSION, "kind": None, "sender": None, "sender_kind": None}, \
            warnings + [f"send stamp failed ({type(e).__name__})"]


def sender_of(who) -> tuple[str, str]:
    """(sender, sender_kind) of a send stamp from oc_managers.caller_identity's answer: the caller's own session id,
    else `terminal`; its kind, written `fork` for a Manager's fork (`fork` true)."""
    who = who if isinstance(who, dict) else {}
    sender = who.get("conversation") or "terminal"
    if who.get("fork"):
        return sender, "fork"
    return sender, who.get("kind") or ("manager" if who.get("manager") else "unknown")


def claude_labels(stamp: dict) -> dict:
    """A launch stamp in Claude launch-label form: the keys whose value is known. A host record's labels are its own
    (immutable, never inherited from a fork's base), so an absent key reads as None and saves one of the 32 slots;
    OpenCode metadata keeps every key, because a fork merges its base's."""
    return {key: value for key, value in (stamp or {}).items() if value is not None}


def _flat(source) -> dict | None:
    """The dict holding the launch keys: a host record's `labels`, an OpenCode session's `metadata`, or itself."""
    if not isinstance(source, dict):
        return None
    if "stamp_v" in source:
        return source
    for key in ("labels", "metadata"):
        inner = source.get(key)
        if isinstance(inner, dict) and "stamp_v" in inner:
            return inner
    return None


# @beacon[
#   id=oc-stamp@read_launch_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Reads a launch stamp back from a host record (labels), a labels dict, an OpenCode session (metadata) or a metadata dict: {v, row, row_by, leg, socket, launcher, program, warnings}, or None when unstamped (no stamp_v). Unknown values come back as given, each with a warning.,
# ]
def read_launch_stamp(source) -> dict | None:
    """The stamp as stored, its values checked (never dropped), or None for an unstamped source."""
    try:
        flat = _flat(source)
        if flat is None:
            return None
        warnings: list[str] = []
        v = flat.get("stamp_v")
        if v != STAMP_VERSION:
            warnings.append(f"stamp_v {v!r} is not {STAMP_VERSION}")
        row, why = check_row(flat.get("row"))
        if why:
            warnings.append(why)
        launcher = flat.get("launcher")
        if launcher is not None and launcher not in LAUNCHERS:
            warnings.append(f"unknown launcher {launcher!r}")
        row_by = flat.get("row_by")
        if row_by is not None and row_by not in ROW_BY:
            warnings.append(f"unknown row_by {row_by!r}")
        out = {
            "v": _scalar(v),
            "row": row,
            "row_by": _scalar(row_by),
            "leg": _check_leg(flat.get("leg"), warnings),
            "socket": _check_handle("socket", flat.get("socket"), warnings),
            "launcher": _scalar(launcher),
            "program": _check_handle("program", flat.get("program"), warnings),
        }
        out["warnings"] = warnings
        return out
    except Exception as e:  # noqa: BLE001 — a reader never raises on bad input
        return {key: None for key in ("v", "row", "row_by", "leg", "socket", "launcher", "program")} | {
            "warnings": [f"launch stamp unreadable ({type(e).__name__})"]}


def _send_source(source) -> dict | None:
    """The stamp object inside a host receipt, an OpenCode message (also under `info`), an inbox item
    (`payload.metadata.stamp`) or the stamp itself."""
    if not isinstance(source, dict):
        return None
    if "v" in source and "kind" in source:
        return source
    stamp = source.get("stamp")
    if isinstance(stamp, dict):
        return stamp
    for holder in (source, source.get("info"), source.get("payload")):
        if isinstance(holder, dict):
            meta = holder.get("metadata")
            if isinstance(meta, dict) and isinstance(meta.get("stamp"), dict):
                return meta["stamp"]
    return None


# @beacon[
#   id=oc-stamp@read_send_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Reads a send stamp back from a host receipt (stamp), an OpenCode message (metadata.stamp, also under info), an inbox item (payload.metadata.stamp) or the stamp itself: {v, kind, sender, sender_kind, leg, socket, row, line, warnings}, or None when unstamped. The host's {"invalid": reason} comes back with that reason as a warning.,
# ]
def read_send_stamp(source) -> dict | None:
    """The send stamp as stored, its values checked (never dropped), or None for an unstamped message."""
    try:
        stamp = _send_source(source)
        if stamp is None:
            return None
        warnings: list[str] = []
        if "invalid" in stamp and "v" not in stamp:
            warnings.append(f"stamp invalid at send: {_scalar(stamp.get('invalid'))}")
        v = stamp.get("v")
        if v != STAMP_VERSION and "invalid" not in stamp:
            warnings.append(f"v {v!r} is not {STAMP_VERSION}")
        kind, why = check_kind(stamp.get("kind"))
        if why:
            warnings.append(why)
        sender_kind = stamp.get("sender_kind")
        if sender_kind is not None and sender_kind not in SENDER_KINDS:
            warnings.append(f"unknown sender_kind {sender_kind!r}")
        row, why = check_row(stamp.get("row"))
        if why:
            warnings.append(why)
        return {
            "v": _scalar(v),
            "kind": kind,
            "sender": _scalar(stamp.get("sender")),
            "sender_kind": _scalar(sender_kind),
            "leg": _check_leg(stamp.get("leg"), warnings),
            "socket": _check_handle("socket", stamp.get("socket"), warnings),
            "row": row,
            "line": _scalar(stamp.get("line")) or None,
            "warnings": warnings,
        }
    except Exception as e:  # noqa: BLE001 — a reader never raises on bad input
        return {key: None for key in SEND_KEYS} | {"warnings": [f"send stamp unreadable ({type(e).__name__})"]}


def warning_line(warnings, what: str = "stamp") -> str | None:
    """The one ⚠️ line a script prints for a stamp's warnings, or None when there are none."""
    if not warnings:
        return None
    return f"⚠️  {what}: " + "; ".join(str(w) for w in warnings) + " (stamped as given)"


# @beacon[
#   id=oc-stamp@main,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`oc.sh stamp --rows`: prints ROWS concisely (one line per family, auto HELPER.<parent> and reader-only rows behind --all, full labels behind -v/--verbose), so the row-code catalog is read in one screen without opening this file; non-program session lanes are owned by config/session_kinds.toml and birth-stamped accounting_owner, not per-kind ROWS entries.,
# ]
def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="oc.sh stamp", description="The launch stamp's vocabulary. --rows prints the "
                                 "codebook rows a session can be stamped with (oc_stamp.ROWS): pass one as --row CODE "
                                 "on oc.sh quick and oc.sh seat quick | dispatch | fork | resume.")
    ap.add_argument("--rows", action="store_true", help="row codes by family (one line per family by default)")
    ap.add_argument("-v", "--verbose", action="store_true", help="one code per line with each row's description")
    ap.add_argument("--all", action="store_true", help="include auto-computed HELPER.<parent> and reader-only rows")
    args = ap.parse_args(argv)
    if not args.rows:
        ap.print_help()
        return 2
    hint = "" if args.verbose else "; --verbose for labels"
    print(f"Codebook rows (oc_stamp.ROWS): pass --row FAMILY or FAMILY.sub (e.g. IMPL.primary){hint}.")
    print(row_options(verbose=args.verbose, include_all=args.all))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
