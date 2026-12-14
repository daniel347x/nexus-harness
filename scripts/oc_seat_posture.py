#!/usr/bin/env python3
"""The launch-time posture check for quick seats: belt and braces beside the forklift's allocator seed step.

`oc.sh quick` (its Conductor and its fresh worker) and `oc.sh seat quick` (a fresh quick worker that is not a helper)
read the allocator's posture (`oc_posture.py --json --no-view --no-queue`, about two seconds) before they start a
seat. Every check prints one stamp line, so the launch receipt shows the reading was seen. A seat whose subscription
family reads hot or wall gets one loud line naming the next seat on its role's ladder whose family is open
(engine.sqlite3 behind Room.allocator_ladders, read live; an unreadable store is one warning and no ladder).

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

Program closures and role defaults come only from Room.allocator. Unread authority refuses admission;
posture bands and the ordinary ladders stay advisory, and the ladders come only from engine.sqlite3.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
AGENTS = None
POSTURE = HERE / "oc_posture.py"
LADDERS_PAGE = "[ap:UM3CSW]"
LADDERS_SOURCE = "engine.sqlite3"   # the typed ladders' one source name
SHORT = ("hot", "wall")
OPEN = ("cold", "on line")
TIERS = ("preferred", "acceptable", "last_resort")
POSTURE_TIMEOUT_S = 25
ROLE_WORDS = {"conductor": "Conductor", "implementers": "worker"}
HELPERS = "helpers"        # the seat ladders page's ladder for quick helpers and helper bases

sys.path.insert(0, str(HERE))

from allocator_providers import (  # noqa: E402  the one typed provider registry
    call_families as _provider_call_families,
    deepseek_pools,
    family_aliases,
    meter_families,
)


# @beacon[
#   id=oc-seat-posture@disabled,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Return True when env OC_SEAT_POSTURE is off/0/no/false, bypassing live posture checks in standing_seat, posture_lines, oc_seat.helper_seat and worker_seat's prose-writer branch.,
# ]
def disabled() -> bool:
    """OC_SEAT_POSTURE=off skips the live check (the test suite sets it: no test reads the live usage database)."""
    return os.environ.get("OC_SEAT_POSTURE", "").strip().lower() in ("off", "0", "no", "false")


def call_families() -> dict[str, str]:
    """Provider id → subscription family, from the one typed provider registry (exact parity with it)."""
    return _provider_call_families()


def seat_model(seat: str, agents: Path | None = AGENTS) -> str | None:
    """A catalog seat or its quick twin, with an optional legacy fixture directory."""
    for name in (seat, f"quick-{seat}"):
        model = model_of_agent(name, agents)
        if model:
            return model
    return None


def family_of(model: str | None, families: dict[str, str]) -> str | None:
    if not model or "/" not in model:
        return None
    return families.get(model.split("/", 1)[0])


# @beacon[
#   id=oc-seat-posture@read_bands,
#   slice_labels=opc-allocator,opc-pool-choice,
#   kind=ast,
#   comment=Runs one posture reading as a subprocess (`--json --no-view --no-queue`) and returns {family: band} with the reading's UTC time; a failed, timed-out or unparseable run returns None with its reason, which a start treats as unknown rather than a wall.,
# ]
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


def _read_ladders_answer() -> dict | None:
    """One read-only Room.allocator_ladders(overlay_scope=None, resolved=True) answer, or None."""
    from engine.room import Room
    room = None
    try:
        room = Room.open()
        return room.allocator_ladders(overlay_scope=None, resolved=True)
    except Exception:  # noqa: BLE001 - an absent or unadmitted store is an unreadable ladder, never a refusal
        return None
    finally:
        if room is not None:
            try:
                room.store.close()
            except Exception:  # noqa: BLE001 - an already-closed reader closes nothing
                pass


# @beacon[
#   id=oc-seat-posture@read_ladders,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=One read-only Room.allocator_ladders(overlay_scope=None, resolved=True) call: the caller-scoped ordinary ladders, never the boom overlay and never a Workflowy page or a cached statements file, returned with the literal source engine.sqlite3; an unreadable or unadmitted store returns None so a start warns and goes on.,
# ]
def read_ladders() -> tuple[dict | None, str]:
    """(the ordinary resolved ladders, "engine.sqlite3"): engine.sqlite3 behind Room is the one authority."""
    answer = _read_ladders_answer()
    data = answer.get("data") if isinstance(answer, dict) else None
    ladders = data.get("ladders") if isinstance(data, dict) else None
    return (ladders if isinstance(ladders, dict) else None), LADDERS_SOURCE


_DEFAULT_READ_LADDERS = read_ladders


def _normalize_roles(roles) -> dict[str, str]:
    """The compiler's normalized role-to-ladder map from the typed rows, in the compiler's own role spelling."""
    from oc_allocator_compile import _role
    out: dict[str, str] = {}
    for name, ladder in (roles.items() if isinstance(roles, dict) else ()):
        if not isinstance(ladder, str) or not ladder.strip():
            continue
        target = ladder.strip()
        key = _role(name)
        if not key:
            continue
        out[key] = target
        folded = " ".join(key.replace("-", " ").split())
        if folded and folded != key:
            out.setdefault(folded, target)
    return out


# @beacon[
#   id=oc-seat-posture@read_ladder_policy,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads the ordinary caller-scoped ladders once from engine.sqlite3 behind Room (overlay_scope=None, resolved=True) and compresses them into the ladders, the normalized roles map, RULES' no_chinese exclusion and the effective openrouter cash routes a start uses; an unreadable store returns None with its source, a test mock of read_ladders() stays delegated to the compiler, and no program's cached closure or statements.json copy is consulted.,
# ]
def read_ladder_policy(agents: Path = AGENTS) -> tuple[dict | None, str]:
    """(allocator ladder_policy dict, source): one typed read of engine.sqlite3, respecting test mocks of
    read_ladders() so offline callers never need a store."""
    from oc_allocator_compile import RULES, ladder_policy
    if read_ladders is not _DEFAULT_READ_LADDERS:
        block, source = read_ladders()
        if not isinstance(block, dict):
            return None, source
        return ladder_policy(block, agents_dir=agents), source
    answer = _read_ladders_answer()
    data = answer.get("data") if isinstance(answer, dict) else None
    if (not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False
            or not isinstance(data, dict)):
        return None, LADDERS_SOURCE
    ladders = data.get("ladders") if isinstance(data.get("ladders"), dict) else {}
    return ({"ladders": ladders, "roles": _normalize_roles(data.get("roles")),
             "no_chinese": RULES["no_chinese"],
             "cash_routes": _normalize_cash(data.get("cash_routes") or ())}, LADDERS_SOURCE)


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
#   slice_labels=opc-allocator-agent,opc-allocator,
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


# @beacon[
#   id=oc-seat-posture@standing_seat,
#   slice_labels=opc-allocator,opc-allocator-agent,
#   kind=ast,
#   comment=Choose a standing role's launchable non-Neon quick agent from read_bands() and read_ladders() via pick_standing; enforces background_seat_policy.check_launch on default, honours disabled(), and swallows any exception into default.,
# ]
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
#   slice_labels=opc-basic,opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Launch-time courtesy posture check for quick seats (skipped when disabled(), swallowing any exception into one warning line): stamp each seat's family/band and name the next open rung on hot, wall or closed_families while enforcing company-facing RULES['no_chinese'], cash_routes and standing/background Neon exclusion; warns only, never refuses.,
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


# @beacon[
#   id=oc-seat-posture@model_of_agent,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Resolve an agent's provider/model#effort from the native quick projection or agent_catalog, preserving an explicit legacy fixture directory without scraping the live Markdown tree; reused by posture step_down and oc_view_research._registered_quick.,
# ]
def model_of_agent(agent: str | None, agents: Path | None = None) -> str | None:
    """A catalog or native model identity, with an explicit legacy fixture override."""
    if not agent:
        return None
    from oc_backend import native_quick_worker
    native = native_quick_worker(agent)
    if native:
        return f"{native['backend']}/{native['model']}#{native['effort']}"
    import agent_catalog
    if agents is None or Path(agents) == agent_catalog.DEFAULT_PATH:
        spec = agent_catalog.get_agent(agent)
        return spec.model_ref if spec is not None else None
    f = Path(agents) / f"{agent}.md"
    if not f.exists():
        return None
    text = f.read_text(encoding="utf-8")
    front = text.split("\n---", 1)[0] if text.startswith("---") else text
    return next((line.partition(":")[2].strip().strip("'\"") for line in front.splitlines()
                 if line.startswith("model:")), None)


# ---------------------------------------------------------------------------------------------- closed families

def family_words(value) -> set[str]:
    """The families a `closed:` value names (`go`, `Go, Claude`, `[go, glm]`, `none`): each word lower-cased and read as
    its family (a family name, a provider or meter account name, or a registry alias); `none` names none."""
    calls, meters, aliases = _provider_call_families(), meter_families(), family_aliases()
    names = {**calls, **meters, **aliases,
             **{f: f for f in (*calls.values(), *meters.values())}}
    words = value if isinstance(value, (list, tuple, set)) else re.split(r",|;|&|\band\b", str(value or ""))
    found = set()
    for word in words:
        word = " ".join(str(word or "").strip().strip("[]'\"").lower().split())
        if word and word != "none":
            found.add(names.get(word, word))
    return found


@dataclass(frozen=True)
class Closure:
    """One answered allocator overlay, including typed role defaults and line policy."""
    where: dict = field(default_factory=dict)
    warning: str | None = None
    seats: dict = field(default_factory=dict)
    extra_seats: frozenset = field(default_factory=frozenset)
    state: str = "active"
    lines_cap: int | None = None
    line_summary: str | None = None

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


# @beacon[
#   id=oc-seat-posture@neon_validation_closed,
#   slice_labels=opc-allocator,opc-neon-usage,
#   kind=ast,
#   comment=Return a closure reason when the signed-in Neon account carries validation_required by calling oc_usage_neon.signed_in_validation_required() (reads private api-key-usage/neon-native-quota.json and antigravity.login_account()); invoked inside Room.allocator().,
# ]
def neon_validation_closed() -> str | None:
    """Return a URL-free closure source when the signed-in Neon account carries validation_required."""
    import oc_usage_neon
    info = oc_usage_neon.signed_in_validation_required()
    if not info:
        return None
    label = info.get("label") or "neon"
    return f"Neon quota meter: {label} validation_required"


# @beacon[
#   id=oc-seat-posture@neon_gate_closed,
#   slice_labels=opc-allocator,opc-neon-host,
#   kind=ast,
#   comment=Query the local Claude host's health IPC (connect_wait=False, 2 s deadline, OC_CLAUDE_HOST_SOCKET override) and return a reason when lifecycle.neon.gate.state is closed; swallows any exception into None so unreachable hosts never block selection.,
# ]
def neon_gate_closed() -> str | None:
    """Return a short reason when the local host reports the H2 Neon start gate closed, else None.

    A fast non-blocking health read (`connect_wait=False`, 2 s deadline): an unreachable or older host
    leaves the gate unknown (None), never blocking or refusing non-Neon selection."""
    try:
        from claude_headless.client import Client, SOCKET_PATH
        socket_path = Path(os.environ.get("OC_CLAUDE_HOST_SOCKET") or SOCKET_PATH)
        health = Client(socket_path).request("health", connect_wait=False, deadline=time.monotonic() + 2.0)
        gate = ((health.get("lifecycle") or {}).get("neon") or {}).get("gate") if isinstance(health, dict) else None
        if isinstance(gate, dict) and gate.get("state") == "closed":
            reason = str(gate.get("reason") or "closed").strip()
            return f"Neon start gate closed ({reason})"
    except Exception:  # noqa: BLE001 — unreachable or older host does not block selection
        return None
    return None


# @beacon[
#   id=oc-seat-posture@closed_families,
#   slice_labels=opc-allocator,opc-session-lifecycle,opc-provider-billing,
#   kind=ast,
#   comment=Read Room.allocator(program) fail-closed (which combines SQLite policy/look closures with oc_seat_posture.neon_validation_closed() reading private neon-native-quota.json), returning Closure with source labels, role seats and line policy; raises RuntimeError on unreadable/unknown coverage with no Workflowy or last-known fallback.,
# ]
def closed_families(program: str | None) -> Closure:
    """An answered Room allocator policy, or explicit failure before a launch can use it."""
    from engine.room import Room
    try:
        room = Room.open()
        try:
            answer = room.allocator(program)
        finally:
            room.store.close()
    except Exception as error:
        raise RuntimeError(f"allocator authority unreadable: {error}") from error
    data = answer.get("data")
    if (not answer.get("ok") or answer.get("error") or answer.get("coverage", {}).get("allocator") != "ok"
            or not isinstance(data, dict)):
        raise RuntimeError("allocator authority unreadable: "
                           + str((answer.get("error") or {}).get("message") or answer.get("stale") or "unknown coverage"))
    return Closure(data["closed_sources"], None, data["role_seats"], frozenset(data["extra_seats"]),
                   data["state"], data["lines_cap"], data["line_summary"])


@dataclass(frozen=True)
class Rung:
    agent: str               # the quick agent started there
    seat: str                # the ladder's own name for it
    family: str
    passed: tuple = ()       # each rung passed over: "seat (why)"

    def __getitem__(self, index):
        """The ladder tuple's order (agent, seat, family, passed): a rung stays readable by index as well as by name."""
        return (self.agent, self.seat, self.family, self.passed)[index]


# @beacon[
#   id=oc-seat-posture@helper_rungs,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Flatten a named ladder's tiers (preferred, acceptable, last_resort) or its company_facing order into the ordered seat list scanned by next_open and step_down.,
# ]
def helper_rungs(ladders: dict, *, company_facing: bool = False, ladder_name: str = HELPERS) -> list[str]:
    """The named ladder's seats in order (preferred, acceptable, last_resort); a company-facing program's from the
    ladder's company_facing order, as the allocator's compile reads it. A tier may be a single seat, and a typed
    resolved ladder carries that order as a flat list rather than a nested mapping."""
    ladder = (ladders or {}).get(ladder_name)
    if not isinstance(ladder, dict):
        return []
    if company_facing:
        ordered = ladder.get("company_facing")
        if isinstance(ordered, dict):
            ladder = ordered
        elif isinstance(ordered, (list, tuple)) and ordered:
            return [seat.strip() for seat in ordered if isinstance(seat, str) and seat.strip()]
    seats: list[str] = []
    for tier in TIERS:
        listed = ladder.get(tier) or []
        listed = [listed] if isinstance(listed, str) else listed if isinstance(listed, (list, tuple)) else []
        seats += [s.strip() for s in listed if isinstance(s, str) and s.strip()]
    return seats


# @beacon[
#   id=oc-seat-posture@step_down,
#   slice_labels=opc-allocator,opc-provider-billing,opc-pool-choice,
#   kind=ast,
#   comment=Choose on a named ladder (helpers by default): with bands a DeepSeek subscription request takes the coldest open subscription pool, the pools named by allocator_providers.deepseek_pools() with ladder order breaking ties; wall and program-closed families are skipped. Otherwise walk the named ladder in refusal order, enforcing company-facing RULES['no_chinese'] exclusions (even without a company_facing sub-block), skipping OpenRouter cash unless named in cash_routes, and skipping Neon on standing/background ladders (background_seat_policy) or when forbid_neon is set (e.g. a background parent's helper) even from a cached ladder. Unknown bands never become walls; no usable rung returns None.,
# ]
def step_down(agent: str, closed, ladders: dict, families: dict[str, str] | None = None, *,
              company_facing: bool = False,
              model: str | None = None, agents: Path = AGENTS, bands=None, ladder_name: str = HELPERS,
              cash_routes=frozenset(), forbid_neon: bool = False) -> Rung | None:
    """A named ladder's Rung, or None: by room among DeepSeek subscription pools when bands are supplied, otherwise the
    existing refusal order. ``families`` defaults to allocator_providers.call_families(). Program closures always bind;
    company-facing programs use their company_facing order when present and always exclude RULES['no_chinese'] models;
    OpenRouter cash is skipped unless named in `cash_routes`; standing and background ladders
    (`background_seat_policy`) and callers passing `forbid_neon=True` always skip Neon even when an old cached ladder
    names it. A missing band is unknown, after measured room but before a wall, not an invented cold reading."""
    from background_seat_policy import is_neon
    from oc_allocator_compile import is_chinese_model

    families = call_families() if families is None else families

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
        ds_pools = deepseek_pools()
        blocked.update(fam for _, _, fam in checked if bands.get(fam) == "wall")
        if own in ds_pools and not company_facing:
            pools = [(seat, fam) for seat, _, fam in checked if fam in ds_pools and fam not in blocked]
            if pools:
                order = {"cold": 0, "on line": 1, "hot": 2}
                seat, fam = min(pools, key=lambda row: order.get(bands.get(row[1]), 3))
                passed = tuple(f"{other} ({other_fam} "
                               f"{'wall' if bands.get(other_fam) == 'wall' else 'closed' if other_fam in blocked else bands.get(other_fam) or 'unknown'})"
                               for other, _, other_fam in checked
                               if other != seat and other_fam in ds_pools)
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
