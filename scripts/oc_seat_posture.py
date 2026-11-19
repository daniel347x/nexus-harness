#!/usr/bin/env python3
"""The launch-time posture check for quick seats: belt and braces beside the forklift's allocator seed step.

`oc.sh quick` (its Conductor and its fresh worker) and `oc.sh seat quick` (a fresh quick worker that is not a helper)
read the allocator's posture (`oc_posture.py --json --no-view --no-queue`, about two seconds) before they start a
seat. Every check prints one stamp line, so the launch receipt shows the reading was seen. A seat whose subscription
family reads hot or wall gets one loud line naming the next seat on its role's ladder whose family is open (the
seat ladders page [ap:UM3CSW], read live; the allocator's cached statements when the read fails).

It warns and never refuses (Dan's headless rule): an unreadable posture or ladder is one line, and the launch goes on.
Go, Command Code and Open Design use the posture's stored ledger estimates; a pool without a stored reading
(including OpenRouter cash) has no band and counts as open.

Standing agents use the same readings to pick, rather than merely suggest, a seat when no override was given.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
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
    """`provider/model#level` from a seat's agent file: the cast agent, else its quick twin (`quick-‹seat›`)."""
    for name in (seat, f"quick-{seat}"):
        f = agents / f"{name}.md"
        if f.exists():
            m = re.search(r"^model:\s*(\S+)\s*$", f.read_text(encoding="utf-8"), re.M)
            return m.group(1) if m else None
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


def read_ladders() -> tuple[dict | None, str]:
    """(the seat_ladders mapping, where it came from): the page live, else the allocator's cached statements."""
    try:
        from oc_common import WorkflowyHTTP, extract_yaml_block, run_bounded

        async def read() -> str:
            async with WorkflowyHTTP() as wf:
                return (await wf.read_note(LADDERS_PAGE))[1]
        block = extract_yaml_block(run_bounded(read, LADDERS_READ_S) or "", "seat_ladders")
        ladders = (block or {}).get("seat_ladders")
        if isinstance(ladders, dict):
            return ladders, LADDERS_PAGE
    except Exception:  # noqa: BLE001 — the cached compile below is the fallback
        pass
    try:
        data = json.loads(statements_path().read_text(encoding="utf-8"))
        ladders = (((data.get("ladders") or {}).get("block") or {}).get("seat_ladders"))
        if isinstance(ladders, dict):
            return ladders, f"{LADDERS_PAGE} (the allocator's cached copy)"
    except (OSError, ValueError, AttributeError):
        pass
    return None, LADDERS_PAGE


def next_open(role: str, ladders: dict, bands: dict[str, str], families: dict[str, str], *,
              short_family: str, agents: Path = AGENTS) -> tuple[str, str] | None:
    """The first seat on `role`'s ladder, in tier order, whose family is open: not the short family and not hot or
    wall. Quick Conductors never suggest Kimi: its four seats are kept for full programs. A seat with no agent file
    or no known family is skipped. → (seat, its provider/model#level)."""
    ladder = ladders.get(role) or {}
    for tier in TIERS:
        for seat in ladder.get(tier) or []:
            model = seat_model(str(seat), agents)
            family = family_of(model, families)
            if family is None or family == short_family or bands.get(family) in SHORT:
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
#   comment=Picks a standing role's first launchable quick seat in tier order outside hot and wall, otherwise its first hot seat, otherwise its first wall seat. Uses the quick file's actual provider, skips missing files and unknown families, and names the band and every rung passed over. Kimi is allowed on the allocator's ladder.,
# ]
def pick_standing(role: str, ladders: dict, bands: dict[str, str | None], families: dict[str, str], *,
                  agents: Path = AGENTS) -> StandingSeat | None:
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
    """The standing launch decision and its one printable explanation. A read failure keeps the old default."""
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
    return f"{flag} {quick}" if (agents / f"{quick}.md").exists() else seat


# @beacon[
#   id=oc-seat-posture@posture_lines,
#   slice_labels=opc-basic,opc-allocator-agent,
#   kind=ast,
#   comment=Launch-time posture check for quick seats: one family-band stamp and a warning naming the next open ladder seat on hot or wall; quick Conductors skip Kimi and keep Opus first. Explicit selections remain unchanged; an unreadable posture warns and never refuses.,
# ]
def posture_lines(seats: list[tuple[str, str, str | None]], *, flag: str = "--agent", bands=None, at=None,
                  ladders=None, families=None, agents: Path = AGENTS) -> list[str]:
    """`seats` = [(role, label, provider/model[#level] or None)], role `conductor` or `implementers`. Returns the lines
    to print: one stamp line, then one ⚠️ line per seat whose family reads hot or wall; nothing when disabled().
    Quick Conductor alternatives exclude Kimi; an explicit Kimi selection is still only warned about. Never raises."""
    if bands is None and disabled():
        return []
    try:
        families = families if families is not None else call_families()
        if bands is None:
            bands, at, why = read_bands()
            if bands is None:
                return [f"🎛️ posture unreadable ({why}): seats not checked against the allocator's bands. "
                        "Read `oc.sh posture` yourself if Claude or ChatGPT may be short."]
        parts, short = [], []
        for role, label, model in seats:
            family = family_of(model, families)
            band = bands.get(family) if family else None
            parts.append(f"{label} {family or 'unmetered'} {band or ('unmetered' if family else 'unknown')}"
                         if family else f"{label} family unknown")
            if band in SHORT:
                short.append((role, label, family, band))
        lines = [f"🎛️ posture {at or 'now'} · " + " · ".join(parts)]
        if short and ladders is None:
            ladders, source = read_ladders()
        else:
            source = LADDERS_PAGE
        for role, label, family, band in short:
            pick = next_open(role, ladders, bands, families, short_family=family, agents=agents) if ladders else None
            where = f"the {role} ladder {source}"
            alt = (f"the next open seat on {where} is {pick[0]} ({suggestion(role, pick[0], pick[1], flag=flag, agents=agents)})"
                   if pick else (f"no open seat found on {where}" if ladders else f"{where} is unreadable"))
            lines.append(f"⚠️🎛️ the {label}'s subscription family {family} reads {band.upper()} on the allocator's "
                         f"posture: {alt}. Starting as asked (this warns, never refuses); relaunch with that seat "
                         "unless this one is deliberate.")
        return lines
    except Exception as e:  # noqa: BLE001 — a launch is never stopped by its courtesy check
        return [f"🎛️ posture check failed ({str(e)[:160] or type(e).__name__}): seats not checked."]


def model_of_agent(agent: str | None, agents: Path = AGENTS) -> str | None:
    """A quick agent's own `provider/model#level` (its file), or None."""
    if not agent:
        return None
    f = agents / f"{agent}.md"
    if not f.exists():
        return None
    m = re.search(r"^model:\s*(\S+)\s*$", f.read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else None
