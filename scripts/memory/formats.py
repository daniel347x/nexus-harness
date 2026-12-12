"""Pure Markdown/YAML formats for claims, rulings, horizon and Desk input (§2).

Python times in these file records are ISO strings, not datetime objects. A claim
dict has its YAML fields plus ``heading``. A topic is ``{title, header, claims}``,
where header is the exact blockquote text. A ruling has its YAML fields plus
``title`` and ``notes``. The notes are structured versions of their printed lines;
quoted notes keep the parenthesized date/session/turn as ``date_text``.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
import re
from typing import Any
import unicodedata

import yaml

from memory import ids, ids as memory_ids  # the one Desk/Memory id codec (stdlib-only)


class FormatError(ValueError):
    """A file's record or a desk-batch/1 required field cannot be read."""


_YAML_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _StringTimesLoader(_YAML_SAFE_LOADER):
    pass


_StringTimesLoader.yaml_implicit_resolvers = {
    key: [(tag, regex) for tag, regex in entries if tag != "tag:yaml.org,2002:timestamp"]
    for key, entries in _YAML_SAFE_LOADER.yaml_implicit_resolvers.items()
}


def _load(text: str):
    return yaml.load(text, Loader=_StringTimesLoader)


def _dump(value) -> str:
    return yaml.safe_dump(value, allow_unicode=True, sort_keys=False, width=1000)


def _record(value) -> dict:
    if not isinstance(value, dict):
        raise FormatError("a YAML record must be a mapping")
    return value


_FENCE_YAML_RE = re.compile(r"^```(?:yaml|yml|json)?[ \t]*\r?\n(.*?)^```[ \t]*\r?$", re.M | re.S)


def _fences(text: str):
    """Yield each yaml fence with its preceding text and its ending offset."""
    pattern = re.compile(r"^```yaml[ \t]*\r?\n(.*?)^```[ \t]*\r?$", re.M | re.S)
    for match in pattern.finditer(text):
        yield text[:match.start()], match.group(1), match.end()


def parse_proxy_answers(reply: str) -> dict:
    """One shared reader for proxy reply answer blocks: accepts a bare JSON/YAML mapping with an ``answers`` list
    or the last fenced YAML/JSON block carrying an ``answers`` list."""
    raw = (reply or "").strip()
    if raw and not raw.startswith("```"):
        try:
            bare = _load(raw)
        except yaml.YAMLError:
            bare = None
        if isinstance(bare, dict) and isinstance(bare.get("answers"), list):
            return bare
    fences = [m.group(1) for m in _FENCE_YAML_RE.finditer(reply or "")]
    if not fences:
        raise ValueError("proxy reply has no fenced YAML answer block")
    data = _load(fences[-1])
    if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
        raise ValueError("proxy answer block requires an answers list")
    return data


def _instant(value: str | int | float | datetime) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


# @beacon[
#   id=memory-formats@render_claim,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Renders a claim heading and its authoritative YAML record preserving optional fields and never storing computed stale state.,
# ]
def render_claim(claim: Mapping[str, Any], heading: str | None = None) -> str:
    """Render one §2.4 claim; heading is metadata, not Dan's quotation."""
    record = {key: value for key, value in claim.items()
              if key not in {"heading", "stale", "_line"}}
    sentence = claim.get("heading", "") if heading is None else heading
    return f"## {record['id']} · {sentence}\n\n```yaml\n{_dump(record)}```\n"


def render_topic_file(topic: Mapping[str, Any]) -> str:
    """Render {title, header, claims}; header is literal blockquote Markdown."""
    preamble = f"# {topic['title']}\n"
    if topic.get("header"):
        preamble += "\n" + topic["header"].rstrip("\n") + "\n"
    claims = [render_claim(claim) for claim in topic.get("claims", [])]
    return preamble + ("\n" + "\n".join(claims) if claims else "")


# @beacon[
#   id=memory-formats@parse_topic_file,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Identifies claims from parsed YAML id (CLM-YYYYMMDD-NNN) rather than Markdown heading format, treating any preceding heading as optional display metadata while preserving the topic title, blockquote header, and every claim field; optional strict=True raises FormatError naming source and 1-based line for one-time legacy import instead of skipping a bad block.,
# ]
def parse_topic_file(text: str, *, strict: bool = False, source: str = "") -> dict:
    """Return {title, header, claims}, recognizing claim blocks from their YAML ``id`` rather than heading text.

    ``strict=True`` is the one-time legacy importer's mode: an unreadable YAML block, a
    non-mapping block or an invalid claim id raises ``FormatError`` naming ``source`` and
    the block's 1-based line, and every kept claim carries its ``_line``. The default
    stays lenient for every reader that tolerates stray fences.
    """
    title = re.search(r"^# (.*)$", text, re.M)
    pattern = re.compile(r"^```yaml[ \t]*\r?\n(.*?)^```[ \t]*\r?$", re.M | re.S)
    claims = []
    first_claim_pos = None
    cursor = 0
    for match in pattern.finditer(text):
        segment = text[cursor:match.start()]
        body = match.group(1)
        fence_line = text[:match.start()].count("\n") + 1
        cursor = match.end()
        try:
            loaded = _load(body)
        except yaml.YAMLError as err:
            if not strict:
                continue
            mark = getattr(err, "problem_mark", None)
            err_line = fence_line + 1 + (mark.line if mark is not None else 0)
            raise FormatError(
                f"{source or '<topic>'}:{err_line}: invalid YAML in claim block: {err}") from err
        if not isinstance(loaded, dict):
            if strict:
                raise FormatError(
                    f"{source or '<topic>'}:{fence_line + 1}: claim YAML block must be a mapping")
            continue
        cid = loaded.get("id")
        if not isinstance(cid, str) or not ids.is_valid(cid, expected_kind="CLM"):
            if strict:
                raise FormatError(
                    f"{source or '<topic>'}:{fence_line + 1}: invalid claim id: {cid!r}")
            continue
        if strict:
            try:
                ids.parse_id(cid, expected_kind="CLM")
            except ValueError as err:
                raise FormatError(
                    f"{source or '<topic>'}:{fence_line + 1}: invalid claim id: {cid!r}") from err
        record = _record(loaded)
        headings = list(re.finditer(r"^#{2,6}\s+(.*)$", segment, re.M))
        heading_text = ""
        claim_start = match.start()
        if headings:
            last_h = headings[-1]
            claim_start = (match.start() - len(segment)) + last_h.start()
            raw_h = last_h.group(1).strip()
            prefix = f"{cid} · "
            heading_text = raw_h[len(prefix):] if raw_h.startswith(prefix) else raw_h
        if first_claim_pos is None:
            first_claim_pos = claim_start
        if "heading" not in record:
            record = {**record, "heading": heading_text}
        if strict:
            record = {**record, "_line": fence_line + 1}
        claims.append(record)
    prefix_text = text[:first_claim_pos] if first_claim_pos is not None else text
    header = "\n".join(line for line in prefix_text.splitlines() if line.startswith(">"))
    return {"title": title.group(1) if title else "", "header": header, "claims": claims}


def _checked_text(value: str) -> str:
    stamp = _instant(value)
    # The sample has minute precision; retain seconds and fractions when present.
    clock = stamp.strftime("%H:%M")
    if stamp.second or stamp.microsecond:
        clock += stamp.strftime(":%S")
        if stamp.microsecond:
            clock += f".{stamp.microsecond:06d}".rstrip("0")
    return stamp.strftime("%Y-%m-%d ") + clock + " UTC"


def _checked_iso(value: str) -> str:
    stamp = datetime.fromisoformat(value.removesuffix(" UTC")).replace(tzinfo=timezone.utc)
    return stamp.isoformat().replace("+00:00", "Z")


def render_grill_note(note: Mapping[str, Any]) -> str:
    """Render §2.5's one-line note, including its pointer/date and quoted ref."""
    basis = note["basis"]
    tags = [basis]
    if basis == "quoted" and note.get("level") is not None:
        tags.append(f"L{note['level']}")
    if note.get("load_bearing"):
        tags.append("load-bearing")
    answer = note["a"]
    if note.get("quote") is not None:
        answer += f' "{note["quote"]}"'
    line = f"{note['n']}. [{' · '.join(tags)}] {note['q']} — {answer}"
    if basis == "fact" and note.get("pointer") is not None:
        pointer = note["pointer"]
        if note.get("checked_at"):
            pointer += ", read " + _checked_text(note["checked_at"])
        line += f" (pointer: {pointer})"
    elif note.get("date_text") is not None:
        line += f" ({note['date_text']})"
    if note.get("ref") is not None:
        line += f" ref {note['ref']}"
    return line


def parse_grill_note(line: str) -> dict:
    """Read one §2.5 note from a historical ruling document; date_text is kept verbatim rather than guessed.

    Historical-archive import only: no live Desk path parses Grill Me Markdown any more (the typed
    ``desk_proxy_rounds``/``desk_proxy_answers`` rows are the record), and this reader is reached solely from
    ``parse_ruling_file`` and historical archive tools. ``render_grill_note`` remains the one-way display writer."""
    match = re.fullmatch(r"(\d+)\. \[([^\]]+)\] (.*?) — (.*)", line)
    if not match:
        raise FormatError(f"cannot read grill note: {line}")
    number, tags, question, answer = match.groups()
    labels = tags.split(" · ")
    note = {"n": int(number), "basis": labels[0], "load_bearing": "load-bearing" in labels,
            "q": question}
    for label in labels[1:]:
        if re.fullmatch(r"L\d+", label):
            note["level"] = int(label[1:])
    if " ref " in answer and note["basis"] == "quoted":
        answer, note["ref"] = answer.rsplit(" ref ", 1)
    if note["basis"] == "fact":
        annotation = re.fullmatch(r"(.*) \(pointer: (.*)\)", answer)
        if annotation:
            answer, pointer = annotation.groups()
            if ", read " in pointer:
                pointer, checked = pointer.rsplit(", read ", 1)
                note["checked_at"] = _checked_iso(checked)
            note["pointer"] = pointer
    elif note["basis"] == "quoted":
        annotation = re.fullmatch(r"(.*) \(([^()]*)\)", answer)
        if annotation:
            answer, note["date_text"] = annotation.groups()
    if note["basis"] == "quoted":
        quote = re.fullmatch(r'(.*?) "(.*)"', answer)
        if quote:
            answer, note["quote"] = quote.groups()
    note["a"] = answer
    return note


# @beacon[
#   id=memory-formats@render_ruling,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Renders all ruling YAML fields and structured grill notes in the locked level-five Markdown format.,
# ]
def render_ruling(ruling: Mapping[str, Any]) -> str:
    """Render YAML fields plus title and notes; notes exist only as lines."""
    record = {key: value for key, value in ruling.items() if key not in {"title", "notes"}}
    notes = "\n".join(render_grill_note(note) for note in ruling.get("notes", []))
    return (f"# {record['id']} · {ruling['title']}\n\n```yaml\n{_dump(record)}```\n\n"
            f"## Grill notes\n{notes}\n")


# @beacon[
#   id=memory-formats@parse_ruling_file,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Reads every ruling YAML field plus line-based grill notes preserving their basis question answer quotation pointer and date text. This is the only live caller of the historical-archive grill-note reader; no live Desk command parses Grill Me Markdown any more.,
# ]
def parse_ruling_file(text: str) -> dict:
    """Return YAML fields plus title and structured notes from §2.5."""
    # The heading split is generic; the one Desk/Memory codec validates (and names) the id it carries.
    heading = re.search(r"^# (\S+) · (.*)$", text, re.M)
    if heading is None:
        raise FormatError("ruling title is missing")
    try:
        ids.parse_id(heading.group(1), expected_kind="DR")
    except ValueError as error:
        raise FormatError(f"ruling title is not a valid DR id: {heading.group(1)}") from error
    fence = next(_fences(text), None)
    if fence is None:
        raise FormatError("ruling YAML is missing")
    record = _record(_load(fence[1]))
    notes = []
    section = re.search(r"^## Grill notes[ \t]*$", text[fence[2]:], re.M)
    if section:
        tail = text[fence[2] + section.end():]
        tail = re.split(r"^## ", tail, maxsplit=1, flags=re.M)[0]
        for line in tail.splitlines():
            if re.match(r"^\d+\. \[", line):
                notes.append(parse_grill_note(line))
    return {**record, "title": heading.group(2), "notes": notes}


HORIZON_SECTIONS = (
    "Right now", "Decided, do not ask again", "Standing rules",
    "Time-bounded (each with the day it lapses)", "Plans across programs",
)
HORIZON_CAP = 15_360


# @beacon[
#   id=memory-formats@render_horizon,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Purely compiles active nonstale claims into ordered horizon sections and drops oldest lines from the longest section to meet the byte cap.,
# ]
def render_horizon(claims: Iterable[Mapping[str, Any]], now: str | int | float | datetime) -> str:
    """Compile §2.4's horizon, with explicit now and a 15,360-byte UTF-8 cap."""
    instant = _instant(now)
    active = [claim for claim in claims if claim.get("state") == "active"]
    stale = [claim for claim in active if claim.get("holds_until") and _instant(claim["holds_until"]) < instant]
    sections = [[] for _ in HORIZON_SECTIONS]
    for claim in sorted(active, key=lambda row: _instant(row["said_at"]), reverse=True):
        if claim.get("holds_until") and _instant(claim["holds_until"]) < instant:
            continue
        kind = claim.get("kind")
        if kind in {"circumstance", "priority"}:
            section = 0
        elif kind == "decision":
            section = 1
        elif kind == "rule" and claim.get("scope") == "standing":
            section = 2
        elif claim.get("holds_until"):
            section = 3
        elif kind == "plan":
            section = 4
        else:
            continue
        line = f"- {claim['heading']} · said {_instant(claim['said_at']):%Y-%m-%d}"
        if claim.get("holds_until"):
            line += f" · until {_instant(claim['holds_until']):%Y-%m-%d}"
        sections[section].append(line + f" · {claim['id']}")

    omitted = 0

    def document():
        header = (
            "# Horizon · what Dan currently cares about, compiled from his claims\n\n"
            f"*Compiled {instant:%Y-%m-%d %H:%M UTC} from {len(active)} active claims "
            f"({len(stale)} stale not shown; {omitted} left out by cap). "
            "Orientation only, never evidence: cite the claim's quotation, never this page. "
            "Every line ends in its claim id.*\n"
        )
        for title, lines in zip(HORIZON_SECTIONS, sections):
            header += f"\n## {title}\n" + "".join(line + "\n" for line in lines)
        return header

    text = document()
    while len(text.encode("utf-8")) > HORIZON_CAP:
        longest = max(range(len(sections)), key=lambda index: len(sections[index]))
        sections[longest].pop()
        omitted += 1
        text = document()
    return text


def read_modes(text: str) -> dict:
    """Read desk-modes YAML, preserving default and all optional fields."""
    return _record(_load(text))


def write_modes(modes: Mapping[str, Any]) -> str:
    """Render desk-modes YAML without disk IO."""
    return ("# The level bar and the Grill Me mode per program. A program not listed takes `default`.\n"
            + _dump(dict(modes)))


def validate_desk_batch(batch: dict) -> dict:
    """Return the original batch; require only desk-batch/1's named fields."""
    missing = []
    if batch.get("format") != "desk-batch/1":
        missing.append("format (desk-batch/1)")
    if "items" not in batch:
        missing.append("items")
    for index, item in enumerate(batch.get("items", [])):
        for key in ("ref", "text"):
            if key not in item:
                missing.append(f"items[{index}].{key}")
        if not item.get("program") and not item.get("reply"):
            missing.append(f"items[{index}].program or reply")
    if missing:
        raise FormatError("missing required fields: " + ", ".join(missing))
    return batch


def ruling_slug(title: str) -> str:
    """The title's first six words in kebab case, at most forty characters."""
    words = title.split()[:6]
    ascii_title = unicodedata.normalize("NFKD", " ".join(words)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")[:40].rstrip("-")


def ruling_path(ruling_id: str, program: str | None, title: str) -> str:
    """Return the §2.5 repository-relative path using the ruling's UTC id day."""
    day = ruling_id.split("-")[1]
    core = program.removeprefix("[ap:").removesuffix("]") if program else "none"
    return f"memory/rulings/{day[:4]}/{day[4:6]}/{day[6:8]}/{ruling_id}--{core}--{ruling_slug(title)}.md"
