#!/usr/bin/env python3
"""The launch-time posture check for quick seats: belt and braces beside the forklift's allocator seed step.

`oc.sh quick` (its Conductor and its fresh worker) and `oc.sh seat quick` (a fresh quick worker that is not a helper)
read the allocator's posture (`oc_posture.py --json --no-view --no-queue`, about two seconds) before they start a
seat. Every check prints one stamp line, so the launch receipt shows the reading was seen. A seat whose subscription
family reads hot or wall gets one loud line naming the next seat on its role's ladder whose family is open (the
seat ladders page [ap:UM3CSW], read live; the allocator's cached statements when the read fails).

It warns and never refuses (Dan's headless rule): an unreadable posture or ladder is one line, and the launch goes on.
Pool bands come from the posture's stored meter readings, including ledger estimates; OpenRouter cash has no band and
is NOT open for warnings or step-downs unless the allocator's data names that cash route (with standing cash budget
open) or the program's line in force names that seat.

Standing agents use the same readings to pick, rather than merely suggest, a seat when no override was given.
DeepSeek helpers use the four subscription pools on their ladder by room left: cold, on line, then hot, with ladder
order breaking ties. A wall or a program closure skips that pool; the remaining ladder is the refusal fallback.

A program's closed families bind (🎛️ Allocator lines [ap:1Z061L] §4 `closed:`): `closed_families` reads what the
program's allocator line closes, and `step_down` gives the next open rung of a named ladder (`helpers` by default),
enforcing `RULES['no_chinese']` for company-facing programs, skipping unnamed OpenRouter cash, and skipping Neon on
standing/background ladders (`background_seat_policy`) even when a cached ladder still names it. The same `step_down`
owns the by-room choice for DeepSeek subscription pools when given posture bands. A worker start (`oc.sh seat quick`,
oc_seat.worker_seat) reads the same closed set once: its posture lines name a closed family and never suggest a closed,
unnamed-cash, or forbidden standing/background Neon seat; a closed DeepSeek pool takes that by-room choice (including
relay step-down implementers), and an explicit non-DeepSeek worker on a closed family steps down its role's ladder from
the allocator's `roles:` map.

Each live read of a program's line and of the ladders page is kept as its last live reading (`last-read/` beside the
allocator's state). A helper start whose read fails in time binds those copies, named with when they were read, so a
slow Workflowy never lets a recorded closure lapse; a worker start's unreadable line still closes nothing (Desk-213).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
AGENTS = HERE.parent / "agents" / "agent"
POSTURE = HERE / "oc_posture.py"
LADDERS_PAGE = "[ap:UM3CSW]"
SHORT = ("hot", "wall")
OPEN = ("cold", "on line")
TIERS = ("preferred", "acceptable", "last_resort")
POSTURE_TIMEOUT_S = 25
LADDERS_READ_S = 8
ROLE_WORDS = {"conductor": "Conductor", "implementers": "worker"}
HELPERS = "helpers"        # the seat ladders page's ladder for quick helpers and helper bases
DEEPSEEK_POOLS = frozenset(("go", "ollama", "cmdcode", "opendesign"))
CLOSED_READ_S = 10         # a helper start's one bounded read of its program's line in force (root note, then state)
FAMILY_WORDS = {"gpt": "chatgpt", "z.ai": "glm", "opencode go": "go", "command code": "cmdcode",
                "open design": "opendesign"}   # spoken names a line may use, beside the family and provider names
CLOSED_FIELD = re.compile(r"·\s*closed:\s*([^·]*?)\s*(?=·|$)")

sys.path.insert(0, str(HERE))


def disabled() -> bool:
    """OC_SEAT_POSTURE=off skips the live check (the test suite sets it: no test reads the live usage database)."""
    return os.environ.get("OC_SEAT_POSTURE", "").strip().lower() in ("off", "0", "no", "false")


def statements_path() -> Path:
    """The allocator's cached compile of the ladders and queue pages (oc_allocator_compile.state_dir)."""
    root = os.environ.get("OC_ALLOCATOR_STATE", "~/.local/state/opencode-companion/allocator")
    return Path(root).expanduser() / "statements.json"


def call_families() -> dict[str, str]:
    """Provider id → subscription family, from the posture itself (one source of truth)."""
    from oc_posture import CALL_FAMILIES
    return dict(CALL_FAMILIES)


def seat_model(seat: str, agents: Path = AGENTS) -> str | None:
    """A file-backed seat or its quick twin, including a registered host-only quick alias."""
    for name in (seat, f"quick-{seat}"):
        model = model_of_agent(name, agents)
        if model:
            return model
    return None


def family_of(model: str | None, families: dict[str, str]) -> str | None:
    if not model or "/" not in model:
        return None
    return families.get(model.split("/", 1)[0])


def read_bands(timeout: float = POSTURE_TIMEOUT_S) -> tuple[dict[str, str | None] | None, str | None, str | None]:
    """(family → band, the reading's UTC time, None) from one posture run, or (None, None, why it failed)."""
    try:
        done = subprocess.run([sys.executable, "-X", "utf8", str(POSTURE), "--json", "--no-view", "--no-queue"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        if done.returncode != 0:
            detail = (done.stderr.strip() or done.stdout.strip() or f"exit {done.returncode}")
            return None, None, detail.splitlines()[-1][:160]
        report = json.loads(done.stdout)
        bands = {row["family"]: row.get("band") for row in report.get("families") or [] if row.get("family")}
        at = str(report.get("at") or "")
    except subprocess.TimeoutExpired:
        return None, None, f"no reading within {timeout:.0f} s"
    except (OSError, ValueError, AttributeError, TypeError) as e:
        return None, None, " ".join(str(e).split())[:160] or type(e).__name__
    return bands, (at[11:16] + " UTC" if len(at) >= 16 else at or None), None


def _read_ladders_block() -> tuple[dict | None, str]:
    """(the full seat-ladders/1 YAML block, where it came from): the page live (kept as its last live reading), else the
    allocator's cached statements, else the page as last read live here (`_last_read`)."""
    try:
        from oc_common import WorkflowyHTTP, extract_yaml_block, run_bounded

        async def read() -> str:
            async with WorkflowyHTTP() as wf:
                return (await wf.read_note(LADDERS_PAGE))[1]
        block = extract_yaml_block(run_bounded(read, LADDERS_READ_S) or "", "seat_ladders")
        if isinstance(block, dict) and isinstance(block.get("seat_ladders"), dict):
            _remember("ladders", block)
            return block, LADDERS_PAGE
    except Exception:  # noqa: BLE001 — the cached compile below is the fallback
        pass
    try:
        data = json.loads(statements_path().read_text(encoding="utf-8"))
        block = (data.get("ladders") or {}).get("block")
        if isinstance(block, dict) and isinstance(block.get("seat_ladders"), dict):
            return block, f"{LADDERS_PAGE} (the allocator's cached copy)"
    except (OSError, ValueError, AttributeError):
        pass
    block, at = _last_read("ladders")
    if isinstance(block, dict) and isinstance(block.get("seat_ladders"), dict):
        return block, f"{LADDERS_PAGE} (as last read live {at})"
    return None, LADDERS_PAGE


def _last_read_path(name: str) -> Path:
    from oc_allocator_compile import state_dir
    return state_dir() / "last-read" / f"{re.sub(r'[^A-Za-z0-9_-]+', '', name)}.json"


def _remember(name: str, value) -> None:
    """Keep `value` as the last live reading of `name` (the ladders page, a program's line), one file each beside the
    allocator's state, replaced atomically. A failed write never fails the read that made it."""
    path = _last_read_path(name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        spare = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        spare.write_text(json.dumps({"at": time.time(), "value": value}, ensure_ascii=False, default=str),
                         encoding="utf-8")
        os.replace(spare, path)
    except (OSError, TypeError, ValueError):
        pass


def _last_read(name: str) -> tuple[object, str | None]:
    """(the last live reading of `name`, when it was read, UTC) or (None, None) when none is kept or it cannot be read."""
    try:
        kept = json.loads(_last_read_path(name).read_text(encoding="utf-8"))
        at = datetime.fromtimestamp(float(kept["at"]), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return kept["value"], at
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None, None


def read_ladders() -> tuple[dict | None, str]:
    """(the seat_ladders mapping, where it came from): the page live, else the allocator's cached statements."""
    block, source = _read_ladders_block()
    ladders = (block or {}).get("seat_ladders")
    return (ladders if isinstance(ladders, dict) else None), source


_DEFAULT_READ_LADDERS = read_ladders


def read_ladder_policy(agents: Path = AGENTS) -> tuple[dict | None, str]:
    """(allocator ladder_policy dict, source): one read of [ap:UM3CSW] (or cached statements), respecting test mocks
    of read_ladders() so offline callers never hit Workflowy."""
    from oc_allocator_compile import ladder_policy
    if read_ladders is _DEFAULT_READ_LADDERS:
        block, source = _read_ladders_block()
    else:
        block, source = read_ladders()
    if not isinstance(block, dict):
        return None, source
    return ladder_policy(block, agents_dir=agents), source


def _normalize_cash(routes) -> frozenset[str]:
    if not routes:
        return frozenset()
    out = set()
    for entry in routes:
        token = str(entry or "").strip()
        if token:
            out.add(token)
            out.add(token.removeprefix("quick-"))
    return frozenset(out)


def _cash_allowed(seat: str, allowed_cash: frozenset[str]) -> bool:
    return bool(allowed_cash) and (seat in allowed_cash or seat.removeprefix("quick-") in allowed_cash)


def _neon_forbidden_ladder(ladder_name: str | None) -> bool:
    """Whether `ladder_name` names a standing or background role forbidden from Neon by background_seat_policy."""
    from background_seat_policy import background_role
    name = str(ladder_name or "").strip()
    if not name:
        return False
    return bool(background_role(role=name, row=name)
                or (name.lower().endswith("s") and background_role(role=name[:-1])))


def next_open(role: str, ladders: dict, bands: dict[str, str], families: dict[str, str], *,
              short_family: str, agents: Path = AGENTS, closed=frozenset(),
              cash_routes=frozenset(), company_facing: bool = False) -> tuple[str, str] | None:
    """The first seat on `role`'s ladder, in tier order, whose family is open: not the short family, not hot or wall,
    not closed for the program (`closed`: closed_families' set), not excluded by company-facing RULES['no_chinese'],
    never OpenRouter cash unless named in `cash_routes`, and never Neon on a standing or background ladder even if a
    cached ladder still names it. Quick Conductors never suggest Kimi or a quick-only native alias: their launch needs
    a Conductor backend. A seat without a registered model or known family is skipped.
    → (seat, its provider/model#level)."""
    from background_seat_policy import is_neon
    from oc_allocator_compile import is_chinese_model
    from oc_backend import native_quick_worker
    allowed_cash = _normalize_cash(cash_routes)
    skip_neon = _neon_forbidden_ladder(role)
    for seat in helper_rungs(ladders, company_facing=company_facing, ladder_name=role):
        quick = str(seat) if str(seat).startswith("quick-") else f"quick-{seat}"
        if role == "conductor" and native_quick_worker(quick):
            continue
        model = seat_model(str(seat), agents)
        if skip_neon and is_neon(agent=quick, model=model):
            continue
        family = family_of(model, families)
        if family is None or family == short_family or family in closed or bands.get(family) in SHORT:
            continue
        if company_facing and is_chinese_model(model):
            continue
        if family == "openrouter" and not _cash_allowed(str(seat), allowed_cash):
            continue
        if role == "conductor" and family == "kimi":
            continue
        return str(seat), model
    return None


@dataclass(frozen=True)
class StandingSeat:
    agent: str
    detail: str


# @beacon[
#   id=oc-seat-posture@pick_standing,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Pick a standing role's launchable quick file by tier and room while always excluding Neon aliases and models even in edited or cached ladders. Name skipped rungs; unknown families are not guessed and Kimi and all other non-Neon routes remain allowed.,
# ]
def pick_standing(role: str, ladders: dict, bands: dict[str, str | None], families: dict[str, str], *,
                  agents: Path = AGENTS, native_standing=None) -> StandingSeat | None:
    """Choose a standing holder; Neon is forbidden independently of host capability and posture."""
    from background_seat_policy import is_neon
    ladder = ladders.get(role)
    if not isinstance(ladder, dict):
        return None
    checked = []
    for tier in TIERS:
        seats = ladder.get(tier) or []
        # The compiler also accepts a single seat as a scalar.
        if isinstance(seats, str):
            seats = [seats]
        if not isinstance(seats, list):
            raise ValueError(f"the {tier} tier is not a seat list")
        for seat in seats:
            if not isinstance(seat, str):
                raise ValueError(f"the {tier} tier has an unreadable seat name")
            agent = seat if seat.startswith("quick-") else f"quick-{seat}"
            try:
                model = model_of_agent(agent, agents) if re.fullmatch(r"quick-[A-Za-z0-9-]+", agent) else None
            except (OSError, UnicodeError):
                model = None
            if is_neon(agent=agent, model=model):
                checked.append((seat, agent, None, "unknown", "Neon forbidden for standing or background work"))
                continue
            family = family_of(model, families)
            band = bands.get(family)
            if band not in OPEN + SHORT:
                band = "unknown"
            detail = f"{family} {band}" if family else "family unknown" if model else "no readable quick agent file"
            checked.append((seat, agent, family, band, detail))
            if family and band not in SHORT:
                break
        else:
            continue
        break

    # Stable across equal bands. Unknown for a known family is not evidence that it is hot or at its wall.
    usable = [i for i, row in enumerate(checked) if row[2]]
    if not usable:
        return None
    order = {"cold": 0, "on line": 0, "unknown": 0, "hot": 1, "wall": 2}
    index = min(usable, key=lambda i: order[checked[i][3]])
    _, agent, _, band, detail = checked[index]
    reason = {"hot": "; no cooler rung", "wall": "; every usable rung is at its wall, taking the first anyway",
              "unknown": "; no band reading for this family, continuing"}.get(band, "")
    skipped = ", ".join(f"{seat} ({why})" for i, (seat, _, _, _, why) in enumerate(checked) if i != index)
    return StandingSeat(agent, f"{detail}{reason} · skipped: {skipped or 'none'}")


def standing_seat(role: str, default: str, *, reading=None, ladder_read=None) -> StandingSeat:
    """The standing choice; an unreadable reading keeps only a non-Neon fallback."""
    from background_seat_policy import check_launch
    check_launch(agent=default, model=model_of_agent(default), standing_role=role)
    if disabled():
        return StandingSeat(default, "posture check off")
    try:
        bands, at, error = read_bands() if reading is None else reading
        if not bands:
            raise ValueError(f"posture unreadable ({error or 'no family bands'})")
        ladders, source = read_ladders() if ladder_read is None else ladder_read
        pick = pick_standing(role, ladders or {}, bands, call_families())
        if not pick:
            raise ValueError(f"ladder {source} unreadable or has no usable rungs")
        return StandingSeat(pick.agent, f"{pick.detail} · {source}, {at or 'now'}")
    except Exception as exc:  # noqa: BLE001 — the selection is never an admission gate
        detail = " ".join(str(exc).split())[:200] or type(exc).__name__
        return StandingSeat(default, f"⚠️ {detail}; using the default")


def suggestion(role: str, seat: str, model: str, *, flag: str, agents: Path = AGENTS) -> str:
    """How to ask for that seat on the command at hand: a worker by its quick agent, a Conductor by model and level."""
    if role == "conductor":
        ref, _, level = model.partition("#")
        return f"--model {ref}" + (f" --variant {level}" if level else "")
    quick = seat if seat.startswith("quick-") else f"quick-{seat}"
    return f"{flag} {quick}" if model_of_agent(quick, agents) else seat


# @beacon[
#   id=oc-seat-posture@posture_lines,
#   slice_labels=opc-basic,opc-allocator-agent,
#   kind=ast,
#   comment=Launch-time posture check for quick seats: stamp the family and measured band or unmetered state, and name the next open rung on hot or wall. Given the program's closures (closed_families), a closed seat family is named with where it was read whatever its band (even unread), and no alternative is ever a closed family, company-facing excluded model, unnamed OpenRouter cash seat, or Neon on a standing/background ladder (even from a cached ladder); none open says so. Quick Conductors skip Kimi and quick-only native aliases. Explicit selections remain unchanged; unreadable posture only warns.,
# ]
def posture_lines(seats: list[tuple[str, str, str | None]], *, flag: str = "--agent", bands=None, at=None,
                  ladders=None, families=None, agents: Path = AGENTS, closure: Closure | None = None,
                  cash_routes=None, company_facing: bool = False, ladders_source: str | None = None) -> list[str]:
    """`seats` = [(role, label, provider/model[#level] or None)]. Returns the lines to print: one stamp line, then one
    ⚠️ line per seat whose family reads hot or wall, or is closed for the program (`closure`: its closed_families, each
    named with where it was read, whatever its band); nothing when disabled(). An alternative is never a family the
    closure closes, never a Chinese model on a company-facing program, never OpenRouter cash unless named in the
    allocator's cash_routes (with standing cash open) or on the program's line in force, and never Neon on a standing
    or background ladder even if a cached ladder still names it; with none open, the line says no open seat was found.
    Quick Conductor alternatives exclude Kimi and quick-only native aliases. An unreadable posture is one line, plus each
    closed seat's. Never raises."""
    if bands is None and disabled():
        return []
    try:
        families = families if families is not None else call_families()
        closure = closure or Closure()
        why = None
        if bands is None:
            bands, at, why = read_bands()
        parts, flagged = [], []
        for role, label, model in seats:
            family = family_of(model, families)
            band = bands.get(family) if family and bands else None
            parts.append(f"{label} {family or 'unmetered'} {band or ('unmetered' if family else 'unknown')}"
                         if family else f"{label} family unknown")
            if band in SHORT or family in closure.families:
                flagged.append((role, label, family, band))
        lines = ([f"🎛️ posture {at or 'now'} · " + " · ".join(parts)] if bands is not None else
                 [f"🎛️ posture unreadable ({why}): seats not checked against the allocator's bands. "
                  "Read `oc.sh posture` yourself if Claude or ChatGPT may be short."])
        base_cash = frozenset()
        if flagged and ladders is None:
            policy, source = read_ladder_policy(agents=agents)
            ladders = policy["ladders"] if policy else None
            base_cash = policy["cash_routes"] if policy else frozenset()
        else:
            source = ladders_source or LADDERS_PAGE
            if isinstance(ladders, dict) and ("seat_ladders" in ladders or "rules" in ladders or "pools" in ladders):
                from oc_allocator_compile import ladder_policy
                policy = ladder_policy(ladders, agents_dir=agents)
                ladders = policy["ladders"]
                base_cash = policy["cash_routes"]
        allowed_cash = (_normalize_cash(cash_routes) if cash_routes is not None else base_cash) | closure.cash_seats()
        for role, label, family, band in flagged:
            pick = (next_open(role, ladders, bands or {}, families, short_family=family, agents=agents,
                              closed=closure.families, cash_routes=allowed_cash,
                              company_facing=company_facing) if ladders else None)
            where = f"the {role} ladder {source}"
            shut = f" (closed for this program: {', '.join(sorted(closure.families))})" if closure.families else ""
            alt = (f"the next open seat on {where} is {pick[0]} ({suggestion(role, pick[0], pick[1], flag=flag, agents=agents)})"
                   if pick else (f"no open seat found on {where}{shut}" if ladders else f"{where} is unreadable"))
            state = (f"is CLOSED for this program ({', '.join(closure.where[family])})"
                     + (f" and reads {band.upper()}" if band in SHORT else "")
                     if family in closure.families else f"reads {band.upper()} on the allocator's posture")
            lines.append(f"⚠️🎛️ the {label}'s subscription family {family} {state}: {alt}. Starting as asked (this "
                         "warns, never refuses); relaunch with that seat unless this one is deliberate.")
        return lines
    except Exception as e:  # noqa: BLE001 — a launch is never stopped by its courtesy check
        return [f"🎛️ posture check failed ({str(e)[:160] or type(e).__name__}): seats not checked."]


def model_of_agent(agent: str | None, agents: Path = AGENTS) -> str | None:
    """A quick agent's file or native registry model identity, never an invented installed agent."""
    if not agent:
        return None
    from oc_backend import native_quick_worker
    native = native_quick_worker(agent)
    if native:
        return f"{native['backend']}/{native['model']}#{native['effort']}"
    f = agents / f"{agent}.md"
    if not f.exists():
        return None
    m = re.search(r"^model:\s*(\S+)\s*$", f.read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------------------------- closed families

def family_words(value) -> set[str]:
    """The families a `closed:` value names (`go`, `Go, Claude`, `[go, glm]`, `none`): each word lower-cased and read as
    its family (a family name, a provider or meter account name, or one of FAMILY_WORDS); `none` names none."""
    from oc_posture import CALL_FAMILIES, METER_FAMILIES
    names = {**CALL_FAMILIES, **METER_FAMILIES, **FAMILY_WORDS,
             **{f: f for f in (*CALL_FAMILIES.values(), *METER_FAMILIES.values())}}
    words = value if isinstance(value, (list, tuple, set)) else re.split(r",|;|&|\band\b", str(value or ""))
    found = set()
    for word in words:
        word = " ".join(str(word or "").strip().strip("[]'\"").lower().split())
        if word and word != "none":
            found.add(names.get(word, word))
    return found


def line_closed(block) -> set[str]:
    """The families one recorded allocator block closes (a ConductorState's `allocator:`, a quick program's
    `quick_state.allocator`): its `closed:` list, else the `closed:` field of its `last_line` (the newest line applied,
    verbatim); `set_aside` never counts. No block, or neither field: none."""
    if not isinstance(block, dict):
        return set()
    if block.get("closed") is not None:
        return family_words(block["closed"])
    found = CLOSED_FIELD.search(str(block.get("last_line") or "").split(" · why: ", 1)[0])
    return family_words(found.group(1)) if found else set()


def look_closed(program: str | None) -> set[str]:
    """The families the allocator's last look closes for `program`: its rule's `hard` and `closed_routes` accounts in
    state.json (admission.read's own source), each read as its meter family. No look (no state.json): none."""
    from oc_allocator_compile import state_dir
    from oc_posture import METER_FAMILIES
    try:
        state = json.loads((state_dir() / "state.json").read_text(encoding="utf-8"))
        rule = ((state.get("programs") or {}).get(program) or {}).get("rule") or {}
        accounts = set(rule.get("hard") or ()) | set(rule.get("closed_routes") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        return set()
    return {f for f in (METER_FAMILIES.get(str(a).split(":", 1)[0]) for a in accounts) if f}


async def _recorded_blocks(program: str) -> list[tuple[str, dict | None]]:
    """[(where, allocator block)] from the program's own records: the root note's `quick_state` (a quick program), then
    the ConductorState its `program_interface.state` names. Raises when the root names neither, or a state is unreadable."""
    import html
    from oc_common import WorkflowyHTTP, extract_yaml_block
    found = []
    async with WorkflowyHTTP() as wf:
        note = html.unescape((await wf.read_note(program))[1] or "")
        quick = (extract_yaml_block(note, "quick_state") or {}).get("quick_state")
        if isinstance(quick, dict):
            found.append((f"{program} quick_state", quick.get("allocator")))
        interface = (extract_yaml_block(note, "program_interface", history=False) or {}).get("program_interface")
        pointer = interface.get("state") if isinstance(interface, dict) else None
        if pointer:
            state = html.unescape((await wf.read_note(str(pointer)))[1] or "")
            record = (extract_yaml_block(state, "conductor_state") or {}).get("conductor_state")
            if not isinstance(record, dict):
                raise ValueError(f"its ConductorState {pointer} does not parse")
            found.append((f"ConductorState {pointer}", record.get("allocator")))
    if not found:
        raise ValueError(f"{program}'s root names no quick_state and no ConductorState")
    return found


def recorded_blocks(program: str) -> list[tuple[str, dict | None]]:
    """_recorded_blocks, bounded by CLOSED_READ_S (a helper start never hangs on it). What it reads is kept as the
    program's line as last read live (`_remember`), which a helper start binds when a later read fails."""
    from oc_common import run_bounded
    blocks = run_bounded(lambda: _recorded_blocks(program), CLOSED_READ_S)
    _remember(_line_name(program), [[where, block] for where, block in blocks])
    return blocks


def _line_name(program: str) -> str:
    return f"line-{program}"


@dataclass(frozen=True)
class Closure:
    """One program overlay: each closed family → its source, the recorded role seat defaults, why the recorded
    line could not be read (`warning`, None when it was), and any extra seat names named in multi-seat `seats:` lines."""
    where: dict = field(default_factory=dict)
    warning: str | None = None
    seats: dict = field(default_factory=dict)
    extra_seats: frozenset = field(default_factory=frozenset)

    @property
    def families(self) -> frozenset:
        return frozenset(self.where)

    def cash_seats(self) -> frozenset[str]:
        """Seat names explicitly named on this program's allocator line in force (bare and quick- forms)."""
        raw = list(self.extra_seats)
        for value in (self.seats or {}).values():
            if isinstance(value, str):
                raw.append(value)
            elif isinstance(value, (list, tuple, set, frozenset)):
                raw.extend(str(item) for item in value if isinstance(item, str))
        return _normalize_cash(raw)


def neon_validation_closed() -> str | None:
    """Return a URL-free closure source when the signed-in Neon account carries validation_required."""
    try:
        import oc_usage_neon
        info = oc_usage_neon.signed_in_validation_required()
    except Exception:  # noqa: BLE001 — an unreadable meter closes nothing beyond what is known
        return None
    if not info:
        return None
    label = info.get("label") or "neon"
    return f"Neon quota meter: {label} validation_required"


# @beacon[
#   id=oc-seat-posture@closed_families,
#   slice_labels=opc-allocator,opc-session-lifecycle,
#   kind=ast,
#   comment=Read a program's allocator overlay once per start: closed families are the union of the deterministic loop's last look (state.json), the allocator line recorded in the program (quick_state.allocator, else ConductorState allocator block), and Neon automatically closed while the signed-in Neon account carries validation_required in the quota meter (lifted at once when switched to another account or cleared on the next successful read). Keeps role seat defaults and named routes; bounded Workflowy read with last-read fallback for helpers.,
# ]
def closed_families(program: str | None, *, recorded=None, last_known: bool = False) -> Closure:
    """The allocator's look, recorded line in force, and Neon validation_required closure as one Closure.
    A read that fails or times out is named in `warning`; it adds no recorded restrictions, except that `last_known`
    (a helper start) binds the program's line as last read live (recorded_blocks keeps each reading), its sources
    marked with when it was read."""
    where: dict = {}
    for family in sorted(look_closed(program)):
        where.setdefault(family, []).append("the allocator's look")
    neon_closed = neon_validation_closed()
    if neon_closed:
        where.setdefault("neon", []).append(neon_closed)
    warning = None
    try:
        blocks = (recorded or recorded_blocks)(program) if program else []
    except Exception as error:  # noqa: BLE001 — an unreadable line closes nothing: the start goes on as asked
        warning = (f"{program}'s allocator line in force could not be read "
                   f"({' '.join(str(error).split())[:160] or type(error).__name__})")
        blocks = []
        kept, at = _last_read(_line_name(program)) if last_known else (None, None)
        if isinstance(kept, list):
            blocks = [(f"{row[0]}, as last read {at}", row[1]) for row in kept
                      if isinstance(row, list) and len(row) == 2 and isinstance(row[0], str)]
            warning += f"; its line as last read live, {at}, binds"
    seats = {}
    extra: set[str] = set()
    for source, block in blocks:
        for family in sorted(line_closed(block)):
            where.setdefault(family, []).append(source)
        if isinstance(block, dict):
            defaults = block.get("seats")
            if not isinstance(defaults, dict):
                line = str(block.get("last_line") or "").split(" · why: ", 1)[0]
                found = re.search(r"·\s*seats:\s*([^·]*)", line)
                defaults = {}
                for entry in found[1].split(";") if found else ():
                    match = re.fullmatch(r"\s*(.+?)\s+([A-Za-z0-9]+(?:-[A-Za-z0-9]+)+)\s*", entry)
                    if match:
                        defaults.update((role.strip(), match[2]) for role in match[1].split(","))
                    else:
                        extra.update(re.findall(r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b", entry))
            seats.update((" ".join(str(role).lower().split()), value) for role, value in defaults.items())
    return Closure(where, warning, seats, frozenset(extra))


@dataclass(frozen=True)
class Rung:
    agent: str               # the quick agent started there
    seat: str                # the ladder's own name for it
    family: str
    passed: tuple = ()       # each rung passed over: "seat (why)"


def helper_rungs(ladders: dict, *, company_facing: bool = False, ladder_name: str = HELPERS) -> list[str]:
    """The named ladder's seats in order (preferred, acceptable, last_resort); a company-facing program's from the
    ladder's company_facing order, as the allocator's compile reads it. A tier may be a single seat."""
    ladder = (ladders or {}).get(ladder_name)
    if not isinstance(ladder, dict):
        return []
    if company_facing and isinstance(ladder.get("company_facing"), dict):
        ladder = ladder["company_facing"]
    seats: list[str] = []
    for tier in TIERS:
        listed = ladder.get(tier) or []
        listed = [listed] if isinstance(listed, str) else listed if isinstance(listed, (list, tuple)) else []
        seats += [s.strip() for s in listed if isinstance(s, str) and s.strip()]
    return seats


# @beacon[
#   id=oc-seat-posture@step_down,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Choose on a named ladder (helpers by default): with bands a DeepSeek subscription request takes the coldest open subscription pool with ladder order breaking ties; wall and program-closed families are skipped. Otherwise walk the named ladder in refusal order, enforcing company-facing RULES['no_chinese'] exclusions (even without a company_facing sub-block), skipping OpenRouter cash unless named in cash_routes, and skipping Neon on standing/background ladders (background_seat_policy) or when forbid_neon is set (e.g. a background parent's helper) even from a cached ladder. Unknown bands never become walls; no usable rung returns None.,
# ]
def step_down(agent: str, closed, ladders: dict, families: dict[str, str], *, company_facing: bool = False,
              model: str | None = None, agents: Path = AGENTS, bands=None, ladder_name: str = HELPERS,
              cash_routes=frozenset(), forbid_neon: bool = False) -> Rung | None:
    """A named ladder's Rung, or None: by room among DeepSeek subscription pools when bands are supplied, otherwise the
    existing refusal order. Program closures always bind; company-facing programs use their company_facing order when
    present and always exclude RULES['no_chinese'] models; OpenRouter cash is skipped unless named in `cash_routes`;
    standing and background ladders (`background_seat_policy`) and callers passing `forbid_neon=True` always skip Neon
    even when an old cached ladder names it. A missing band is unknown, after measured room but before a wall, not an
    invented cold reading."""
    from background_seat_policy import is_neon
    from oc_allocator_compile import is_chinese_model

    def quick(seat: str) -> str:
        return seat if seat.startswith("quick-") else f"quick-{seat}"

    def family(seat: str) -> tuple[str | None, str | None]:
        name = quick(seat)
        try:
            found = model_of_agent(name, agents) if re.fullmatch(r"quick-[A-Za-z0-9-]+", name) else None
        except (OSError, UnicodeError):
            found = None
        return found, family_of(found, families)

    seats = helper_rungs(ladders, company_facing=company_facing, ladder_name=ladder_name)
    own = family_of(model or model_of_agent(agent, agents), families)
    checked = [(seat, *family(seat)) for seat in seats]
    program_closed = set(closed)
    blocked = set(program_closed)
    allowed_cash = _normalize_cash(cash_routes)
    skip_neon = forbid_neon or _neon_forbidden_ladder(ladder_name)
    if bands is not None:
        blocked.update(fam for _, _, fam in checked if bands.get(fam) == "wall")
        if own in DEEPSEEK_POOLS and not company_facing:
            pools = [(seat, fam) for seat, _, fam in checked if fam in DEEPSEEK_POOLS and fam not in blocked]
            if pools:
                order = {"cold": 0, "on line": 1, "hot": 2}
                seat, fam = min(pools, key=lambda row: order.get(bands.get(row[1]), 3))
                passed = tuple(f"{other} ({other_fam} "
                               f"{'wall' if bands.get(other_fam) == 'wall' else 'closed' if other_fam in blocked else bands.get(other_fam) or 'unknown'})"
                               for other, _, other_fam in checked
                               if other != seat and other_fam in DEEPSEEK_POOLS)
                return Rung(quick(seat), seat, fam, passed)
    at = next((i for i, s in enumerate(seats) if agent in (s, quick(s))), None)
    if at is None and own:
        at = next((i for i, (_, _, fam) in enumerate(checked) if fam == own), None)
    passed = []
    for seat, found, fam in (checked[at + 1:] + checked[:at] if at is not None else checked):
        if skip_neon and is_neon(agent=quick(seat), model=found):
            passed.append(f"{seat} (Neon forbidden for standing or background work)")
            continue
        if not found:
            passed.append(f"{seat} (no quick agent file)")
            continue
        if not fam:
            passed.append(f"{seat} (family unknown)")
            continue
        if company_facing and is_chinese_model(found):
            passed.append(f"{seat} ({fam} company-facing)")
            continue
        if fam in program_closed:
            passed.append(f"{seat} ({fam} closed)")
            continue
        if fam in blocked:
            passed.append(f"{seat} ({fam} wall)")
            continue
        if fam == "openrouter" and not _cash_allowed(seat, allowed_cash):
            passed.append(f"{seat} (openrouter cash not named)")
            continue
        return Rung(quick(seat), seat, fam, tuple(passed))
    return None
