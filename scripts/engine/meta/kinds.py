"""The record vocabulary and the one ordered historical classifier.

Kinds are inferred only at first sight, never by a stored-kind read. Position is
the last resort: explicit evidence survives a cut out of a live program tree.
"""
from __future__ import annotations

from dataclasses import dataclass
import html
import re

import record_kinds

from anchor_ids import leading_ap, own_ap


LIST_PATH = record_kinds.DEFAULT_PATH
RULE_ORDER = ("tag", "title", "gate", "note_key", "position")


@dataclass(frozen=True)
class KindList:
    list_version: int
    records: dict
    entries: dict


# @beacon[
#   id=engine-meta-kinds@load_kinds,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Load the versioned AP record vocabulary and the disjoint Docket entry vocabulary through record_kinds.catalog's single stat-keyed source and return the KindList facade; artifact kind is separate from session kind program mode and completion state.,
# ]
def load_kinds(path=None) -> KindList:
    """Load the one record catalog and return the ``KindList`` facade; tests may supply their own list."""
    loaded = record_kinds.catalog(path=path)
    records = {}
    for name, spec in loaded.records.items():
        row = {"family": spec.family, "test": spec.test}
        if spec.tags:
            row["tags"] = tuple(spec.tags)
        records[name] = row
    entries = {name: {"test": spec.test} for name, spec in loaded.entries.items()}
    return KindList(loaded.list_version, records, entries)


# These are artifact titles, not icon-to-kind guesses. The broad note marks are
# last, and a socket tag makes those marks non-competing supporting decoration.
_TITLE_RULES = tuple((re.compile(pattern), kind) for pattern, kind in (
    (r"^(?:⚡\s*QUICK PROGRAM\b|PROGRAM\s*[·:])", "program"),
    (r"^⚖\s*DECISION\b", "decision"),
    (r"^⚖\s*CONSOLIDATION\b", "consolidation"),
    (r"^⚖\s*(?:GO|NO-GO|AMEND)\b", "verdict"),
    (r"^(?:⚖|⚡)\s*(?:DISPATCHED|RESULT|QUICK|HELPER)\b", "socket"),
    (r"^📇\s*Card\b", "card"),
    (r"^(?:⚙|🗄|🗃|📜|🗂)?\s*(?:ConductorState|State)\s+(?:history|archive)\b", "log"),
    (r"^⚙\s*ConductorState\b", "conductor_state"),
    (r"^📒\s*Ledger\b", "ledger"),
    (r"^🗃\s*Conductor sessions\b", "log"),
    (r"^(?:📨\s*Steer\b|↪\s*Follow-up\b)", "steer"),
    (r"^(?:\S+\s*)?Ruling receipt\b", "steer"),
    (r"^📨\s*Brief\b", "brief"),
    (r"^💬\s*Q&A\b", "qa"),
    (r"^🗣\s*For the human\b", "human"),
    (r"^🖼\s*HTML report\b", "human"),
    (r"^(?:\S+\s*)?Conductor Report\b", "report"),
    (r"^(?:\S+\s*)?Conductor (?:log|run|return)\b", "log"),
    (r"^(?:\S+\s*)?SkyView\b", "skyview"),
    (r"^(?:\S+\s*)?(?:MasterSpec|WaveSpec|UnitSpec|WorkOrder)\b", "spec"),
    (r"^📋\s*Job\b", "spec"),
    (r"^⚡\s*[Hh]elper\b", "socket"),
    (r"^✍\s*(?:Prompt|Series author)\b", "socket"),
    (r"^(?:\S+\s*)?SymbolRegister\b", "note"),
    (r"^⚙\s*StageConfiguration\b", "spec"),
    (r"^🗃\s*StageConfiguration revisions\b", "log"),
    (r"^📜\s*Standing prompt\b", "spec"),
    (r"^⚖\s*(?:Ruling|RULING|Adjudication)\b", "decision"),
    (r"^(?:\S+\s*)?Ruling\b", "decision"),
    (r"^(?:\S+\s*)?Conductor launch check\b", "log"),
    (r"^(?:📎\s*)?Ledger-bound items\b", "note"),
    (r"^(?:📎|📏|🔬|📚)", "note"),
    (r"^📋\s*(?:Release row|Candidates)\b", "note"),
    (r"^(?:Comparison and assertion account|Compatibility evidence index|Proposed changes|Coordination notice)\b",
     "note"),
    (r"^📁\s*Working notes\b", "note"),
    (r"^📁\s*(?:Implementation|Unit|Wave|Series|Line)\b", "scope"),
    (r"^📁\s*(?:(?:[\w-]+\s+)?[Aa]udit|Consensus)\b", "audit"),
    (r"^(?:🧹|🧾|📝|🔎|✍|📨\s*Merge note|📊)", "note"),
    (r"^(?:\S+\s*)?Author notes\b", "note"),
))
_GATE_KINDS = {"decision": "decision", "result": "socket", "partial": "socket",
               "consolidation": "consolidation", "verdict": "verdict", "audit verdict": "verdict"}
_KEY_KINDS = {"conductor_log": "log", "conductor_run": "log", "conductor_return": "log",
              "relay_record": "log", "conductor_report": "report", "dispatch": "socket",
              "resolved_dispatch": "socket", "stage_configuration": "spec"}
_TAGS = re.compile(r"(?:^|\s)#([\w-]+)(?=\s|$)")
_FENCE_LINE = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\r\n]*)$")


def title_of(node) -> str:
    """Ordinary title, leaving citations after the leading identity untouched."""
    text = html.unescape(str(node.get("name") or node.get("nm") or ""))
    match = leading_ap(text)
    return (text[match.end():] if match else text).strip().replace("\ufe0f", "")


def tags_of(node) -> list[str]:
    """Base tags in name order, then any separate cache tag values."""
    name = html.unescape(str(node.get("name") or node.get("nm") or ""))
    values = [*_TAGS.findall(name), *(node.get("tags") or ())]
    return list(dict.fromkeys(str(tag).lstrip("#").split("--", 1)[0] for tag in values))


def _note_blocks(note):
    """YAML fences and unfenced text in source order; other code is not a fact."""
    blocks, plain, body = [], [], []
    marker, language, offset, start = None, "", 0, 0
    for line in note.splitlines(keepends=True):
        fence = _FENCE_LINE.match(line.rstrip("\r\n"))
        blank = " " * (len(line) - 1) + "\n" if line.endswith("\n") else " " * len(line)
        if marker is None:
            if fence:
                marker, language = fence[1], fence[2].strip().lower()
                start, body = offset + len(line), []
                plain.append(blank)
            else:
                plain.append(line)
        else:
            if fence and not fence[2].strip() and fence[1][0] == marker[0] and len(fence[1]) >= len(marker):
                if language in ("", "yaml", "yml"):
                    blocks.append((start, "".join(body)))
                marker, body = None, []
            else:
                body.append(line)
            plain.append(blank)
        offset += len(line)
    return blocks, "".join(plain)


def _lexical_gates(text):
    """Exact artifact scalars in the gate namespace, independent of sibling YAML."""
    import yaml
    gate_indent = child_indent = None
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" \t"))
        gate = re.match(r"^[ \t]*gate_record:[ \t]*(.*)$", line.rstrip("\r\n"))
        if gate:
            gate_indent, child_indent = indent, None
            # Flow mappings are typed facts too, including after unfenced prose.
            if gate[1].startswith("{"):
                try:
                    value = yaml.safe_load(gate[1])
                except yaml.YAMLError:
                    value = None
                if isinstance(value, dict):
                    artifact = str(value.get("artifact") or "").strip().lower()
                    if artifact in _GATE_KINDS:
                        yield offset, _GATE_KINDS[artifact]
        elif stripped and not stripped.startswith("#") and gate_indent is not None:
            if indent <= gate_indent:
                gate_indent = child_indent = None
            else:
                child_indent = indent if child_indent is None else child_indent
                field = re.match(r"^[ \t]*artifact:[ \t]*(.*)$", line.rstrip("\r\n"))
                if field and indent == child_indent:
                    try:
                        value = yaml.safe_load(field[1])
                    except yaml.YAMLError:
                        value = None
                    artifact = str(value or "").strip().lower()
                    if artifact in _GATE_KINDS:
                        yield offset, _GATE_KINDS[artifact]
        offset += len(line)


def _note_votes(note) -> dict:
    """Gate artifact facts and the note's first YAML mapping key, never arbitrary prose."""
    import yaml
    note = str(note or "")
    votes = {}
    blocks, plain = _note_blocks(note)
    gates = list(_lexical_gates(plain))
    # Leading bare YAML is used by quick sockets and historical records too.
    if re.match(r"\s*[a-z_]+:", note):
        blocks.insert(0, (0, plain))
    first_key = None
    for start, block in blocks:
        gates.extend((start + at, kind) for at, kind in _lexical_gates(block))
        try:
            value = yaml.safe_load(block)
        except yaml.YAMLError:
            continue
        if not isinstance(value, dict):
            continue
        if first_key is None and value:
            first_key = next(iter(value))
        gate = value.get("gate_record")
        if not isinstance(gate, dict):
            # Some historical gate records are the whole YAML block.
            gate = value if "artifact" in value else {}
        artifact = str(gate.get("artifact") or "").strip().lower()
        if artifact in _GATE_KINDS:
            gates.append((start, _GATE_KINDS[artifact]))
    if gates:
        votes["gate"] = max(gates, key=lambda pair: pair[0])[1]
    if first_key in _KEY_KINDS:
        votes["note_key"] = _KEY_KINDS[first_key]
    return votes


def evidence(node, catalog=None) -> dict:
    """The same rule votes used by classification and the backfill's drift report."""
    catalog = catalog or load_kinds()
    tagged = {tag: kind for kind, value in catalog.records.items() for tag in value.get("tags", ())}
    votes = {}
    for tag in tags_of(node):
        if tag in tagged:
            votes.setdefault("tag", tagged[tag])
    title = title_of(node)
    for pattern, kind in _TITLE_RULES:
        if pattern.search(title):
            votes["title"] = kind
            break
    if votes.get("tag") == "steer" and votes.get("title") == "qa":
        votes["tag"] = "qa"  # prog-steer historically marks the entire message family
    if votes.get("tag") == "socket" and votes.get("title") == "note":
        votes.pop("title")  # recon and prompt-author icons do not contradict a socket tag
    if not votes:
        votes.update(_note_votes(node.get("note") or node.get("no")))
    return votes


# @beacon[
#   id=engine-meta-kinds@classify,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Infer one absent AP's record kind in fixed tag title gate first-key and position order, else unknown; historical text evidence stays distinguishable from birth provenance and does not decide socket landing.,
# ]
def classify(node, ancestors=(), *, catalog=None) -> dict:
    """Return ``{kind, family, program, rule}``; ``ancestors`` are nearest first.

    The root itself belongs to its own program. An AP-less root still bounds
    position rules, but cannot invent an AP for the ``program`` column.
    """
    catalog = catalog or load_kinds()
    ancestors = list(ancestors)
    root_tag = record_kinds.program_root_tag()
    root = next((row for row in (node, *ancestors) if root_tag in tags_of(row)), None)
    program = own_ap(root.get("name")) if root is not None else None
    votes = evidence(node, catalog)
    rule = next((key for key in RULE_ORDER if key in votes), None)
    kind = votes[rule] if rule else None
    if kind is None:
        if root is None:
            kind, rule = "page", "position"
        else:
            for parent in ancestors:
                if parent is root:
                    break
                if re.match(r"📁\s*Working notes\b", title_of(parent)):
                    kind, rule = "note", "position"
                    break
    kind = kind or "unknown"
    return {"kind": kind, "family": catalog.records[kind]["family"], "program": program, "rule": rule}
