#!/usr/bin/env python3
"""Read-only run-on candidates, not an English oracle or an automatic repair.

The legacy view keeps Leg 1's thresholds: ASCII spaces / ASCII letters,
unknown lowercase runs of >=10 letters, 2..6 common-word segments, and H1/H2/H3.
Two-letter segments must also be common English words, not vocabulary scraps.
The prose view masks code, YAML syntax/keys and opaque tokens at original offsets.
A caller supplies a FROZEN vocabulary; no session history or network is read here.
See docs/runon-safeguard.md for the optional fail-open plugin and measured limits.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import sys
from typing import Iterable, Mapping

import yaml
from yaml.tokens import ScalarToken, ValueToken


RECIPE = "leg1-thresholds-yaml-value-density-v4-english2"
LOWER_RUN = re.compile(r"[A-Za-z]{10,}")
TWO_LETTER_WORDS = frozenset("am an as at be by do go he if in is it me my no of on or so to up us we".split())
HANDLE_JOIN = re.compile(r"[A-Za-z0-9)\]](?=\[ap:[A-Za-z0-9]+\])")
HANDLE = re.compile(r"\[ap:[A-Za-z0-9]+\]", re.IGNORECASE)
FENCE = re.compile(r"(?m)^ {0,3}(`{3,}|~{3,})[^\n]*(?:\n|$)")
BACKTICKS = re.compile(r"`+")
# Entire tokens, never a lowercase substring of a camelCase name or a path.
OPAQUE = re.compile(
    r"(?:https?://|www\.)[^\s<>`]+"
    r"|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"
    r"|\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
    r"|(?:[A-Za-z]:[\\/]|[~./]*[\\/])[^\s<>`]+"
    r"|\b[A-Za-z0-9_.@+-]+(?:[/\\][A-Za-z0-9_.@+-]+)+"
    r"|\b[A-Za-z0-9_-]+\.[A-Za-z][A-Za-z0-9.]*\b"
    r"|\b\w*[_]\w*\b"
    r"|\b[A-Za-z]*[a-z][A-Z][A-Za-z0-9]*\b"
    r"|\b[A-Z]{2,}[A-Za-z0-9]*\b"
    r"|\b[0-9a-fA-F]{7,64}\b"
    r"|(?<!\w)[#@][\w-]+"
)
# These are *boundary candidates*, not arbitrary letter/digit identifiers (sha256,
# IPv6, H264, U55, etc.). Even 'at20' can be an unmarked identifier: see the docs.
NUMBER_JOIN = re.compile(r"\b(?:at|from|to|is)(?=\d)|\bmain(?=[0-9a-f]{7,40}\b)")
YAML_START = re.compile(r'''^(?:[ \t]*- )?[ \t]*(?:[A-Za-z_][\w -]*|'[^'\r\n]*(?:''[^'\r\n]*)*'|"(?:[^"\\\r\n]|\\.)*"):[ \t]*.*$''')


def yaml_value_mask(text: str) -> bytearray:
    """Scan scalar source spans, never construct YAML objects or reserialize text.

    Keys are scalars followed by a ValueToken, including quoted and flow keys.
    A malformed YAML region stays protected: it is not executable English syntax.
    """
    mask = bytearray(b"\1" * len(text))
    try:
        tokens = list(yaml.scan(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError:
        return mask
    for index, token in enumerate(tokens):
        if not isinstance(token, ScalarToken) or (index + 1 < len(tokens) and isinstance(tokens[index + 1], ValueToken)):
            continue
        start, end = token.start_mark.index, token.end_mark.index
        if token.style in ("'", '"'):
            start, end = start + 1, end - 1
        elif token.style in ("|", ">"):
            # The block header, indentation and every existing newline stay exact.
            newline = text.find("\n", start, end)
            start = end if newline < 0 else newline + 1
        mask[start:end] = b"\0" * (end - start)
        if token.style == '"':
            for escape in re.finditer(r"\\(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2}|.)", text[start:end]):
                a, b = start + escape.start(), start + escape.end()
                mask[a:b] = b"\1" * (b - a)
    for indentation in re.finditer(r"(?m)^[ \t]+", text):
        mask[indentation.start():indentation.end()] = b"\1" * len(indentation.group())
    return mask


@dataclass(frozen=True)
class Candidate:
    start: int
    end: int
    text: str
    kind: str
    segments: tuple[str, ...] = ()


@dataclass(frozen=True)
class Score:
    letters: int
    spaces: int
    space_per_letter: float | None
    runs: tuple[Candidate, ...]
    h1: bool
    h2: bool
    h3: bool


@dataclass(frozen=True)
class Detection:
    recipe: str
    legacy: Score
    prose: Score
    joins: tuple[Candidate, ...]
    masked_characters: int
    legacy_handle_adjacencies: int

    @property
    def glue(self) -> bool:
        # The dense-prose trigger path: low space-per-letter density with at
        # least two segmented runs. A field that triggers without it fired on a
        # join alone (one word glued to a number or handle): the small category.
        return (self.legacy.h1 or self.prose.h1) and len(self.prose.runs) >= 2

    @property
    def triggered(self) -> bool:
        # Retain the raw-density trigger, and also score the eligible value text:
        # YAML indentation must not hide dense damaged prose in scalar values.
        return self.glue or bool(self.joins)


# @beacon[
#   id=opc-runon@protected_mask,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Protects code and opaque tokens at original offsets while exposing only YAML scalar values; YAML keys syntax and non-YAML fences remain exact.,
# ]
def protected_mask(text: str, *, opaque: bool = True) -> bytearray:
    """One byte per Python character; 1 means do not classify or repair there.

    Conservative Markdown subset, not a CommonMark parser. An unclosed fence
    protects the rest; an unmatched single inline backtick is literal Markdown.
    """
    mask = bytearray(len(text))

    def cover(start: int, end: int) -> None:
        mask[start:end] = b"\1" * (end - start)

    cursor = 0
    fences = []
    while opening := FENCE.search(text, cursor):
        marker = opening.group(1)
        closing = re.compile(r"(?m)^ {0,3}" + re.escape(marker[0]) + "{" + str(len(marker)) + r",}[ \t]*(?:\n|$)")
        end = closing.search(text, opening.end())
        cursor = end.end() if end else len(text)
        cover(opening.start(), cursor)
        fences.append((opening.start(), cursor))
        language = text[opening.start():opening.end()].strip()[len(marker):].strip().lower()
        if language in ("yaml", "yml"):
            body_end = end.start() if end else len(text)
            mask[opening.end():body_end] = yaml_value_mask(text[opening.end():body_end])

    # Unfenced state is common in append/replacement writes. Only a YAML-looking
    # mapping and its indented/continuation lines enter the scanner, not a whole
    # Markdown document. Blank lines are legal within blocks and quoted scalars.
    lines = text.splitlines(keepends=True)
    offsets, offset = [], 0
    for line in lines:
        offsets.append(offset)
        offset += len(line)
    index = 0
    while index < len(lines):
        start = offsets[index]
        if any(a <= start < b for a, b in fences) or not YAML_START.match(lines[index].rstrip("\r\n")):
            index += 1
            continue
        stop = index + 1
        while stop < len(lines):
            line = lines[stop]
            if any(a <= offsets[stop] < b for a, b in fences):
                break
            if line.strip() and not (line[0].isspace() or YAML_START.match(line.rstrip("\r\n")) or line.startswith(("- ", "---", "..."))):
                break
            stop += 1
        end_offset = offsets[stop] if stop < len(lines) else len(text)
        mask[start:end_offset] = yaml_value_mask(text[start:end_offset])
        index = stop

    ticks = list(BACKTICKS.finditer(text))
    following: dict[int, int] = {}
    successors: dict[int, int] = {}
    for index in range(len(ticks) - 1, -1, -1):
        tick = ticks[index]
        if mask[tick.start()] or (tick.start() and text[tick.start() - 1] == "\\"):
            continue
        width = len(tick.group())
        if width in following:
            successors[index] = following[width]
        following[width] = index
    cursor = 0
    while cursor < len(ticks):
        if cursor not in successors:
            cursor += 1
            continue
        closing = successors[cursor]
        cover(ticks[cursor].start(), ticks[closing].end())
        cursor = closing + 1

    for pattern in ((HANDLE, OPAQUE) if opaque else ()):
        for match in pattern.finditer(text):
            cover(*match.span())
    for match in re.finditer(r"[*_~]+|\\.", text):
        cover(*match.span())
    return mask


def _opaque_gaps(text: str) -> bytearray:
    gaps = bytearray(len(text) + 1)
    for pattern in (HANDLE, OPAQUE):
        for match in pattern.finditer(text):
            start, end = match.start() + 1, match.end()
            gaps[start:end] = b"\1" * (end - start)
    return gaps


# @beacon[
#   id=opc-runon@space_insertion_mask,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared cleanup eligibility for prose plus narrow external introducer/number hash version or unit boundaries; syntax paths and intact technical atoms remain protected without changing detector coverage.,
# ]
def space_insertion_mask(text: str) -> bytearray:
    """Prose gaps plus external word/atom boundaries, never opaque interiors.

    A small closed set of prose introducers and record labels may precede an
    intact number, version, hash or digit-bearing unit/AP name, including a
    slash-separated count/unit list or commit/tree pair. This is eligibility,
    not a repair rule: the model must still judge whether a space belongs.
    Arbitrary path segments and camelCase names are not opened up.
    """
    mask = protected_mask(text)
    allowed = bytearray(len(text) + 1)
    syntax = inside = None
    for gap in range(1, len(text)):
        if text[gap - 1].isspace() or text[gap].isspace():
            continue
        if mask[gap - 1] and mask[gap]:
            if syntax is None:
                syntax = protected_mask(text, opaque=False)
                inside = _opaque_gaps(text)
            # Unchanged opaque tokens may supply context around an eligible
            # boundary, but no space may enter their interiors or code/syntax.
            if syntax[gap - 1] or syntax[gap] or inside[gap]:
                continue
        allowed[gap] = 1
    # Only this cleanup mask changes; protected_mask and detector scoring stay
    # unchanged. Matching the whole atom prevents a filename/path prefix from
    # masquerading as an external boundary. No dictionary or English classifier.
    introducer = r"(?i:at|from|to|is|on|by|in|of|for|with|after|before|then|main|HEAD|tree|commit|version|unit|contract|decision|result|rev|revision)"
    atom = (r"[0-9a-fA-F]{7,64}(?:/tree[0-9a-fA-F]{7,64})?"
            r"|[0-9]+(?:[.:][0-9]+)*(?:[/–-][0-9]+(?:[.:][0-9]+)*)*"
            r"|v[0-9]+(?:\.[0-9]+)*"
            r"|[A-Z]{1,8}[0-9][A-Z0-9]*(?:/[A-Z]{1,8}[0-9][A-Z0-9]*)*")
    boundary = re.compile(r"(?<![\w./\\@+-])(" + introducer + r")(" + atom
                          + r")(?=$|[\s,;:!?)\]}'\"]|\.(?=$|\s))")
    for match in boundary.finditer(text):
        if syntax is None:
            syntax = protected_mask(text, opaque=False)
        # A YAML key, inline/fenced code, URL or actual path cannot authorize
        # an exception just because its contents contain one of these labels.
        if any(syntax[match.start():match.end()]):
            continue
        if any(item.start() < match.start() < item.end() for item in OPAQUE.finditer(text)):
            continue
        allowed[match.end(1) + 1:match.end()] = b"\0" * (match.end() - match.end(1) - 1)
        allowed[match.end(1)] = 1
        if "/tree" in match.group(2):
            allowed[match.start(2) + match.group(2).index("/tree") + len("/tree")] = 1
    # Numeric atoms and standard joined technical forms remain indivisible,
    # including where the older prose mask did not recognize them as opaque.
    for match in re.finditer(r"\b(?i:sha[0-9]+|utf[0-9]+|ipv[0-9]+|v[0-9]+|H[0-9]+)\b|[0-9]+(?:[.:][0-9]+)*", text):
        allowed[match.start() + 1:match.end()] = b"\0" * (match.end() - match.start() - 1)
    # An atom can be embedded after a label/count, e.g. F1WorkOrder. Keep the
    # camel/Pascal name intact even when the whole run evades OPAQUE's \b.
    for match in re.finditer(r"[A-Z][a-z]+(?:[A-Z][a-z]+)+", text):
        allowed[match.start() + 1:match.end()] = b"\0" * (match.end() - match.start() - 1)
    # Prose inside emphasis is editable; its opening/closing flanks are not.
    # Inserting after ** in **2903** would break Markdown rather than fix a join.
    for match in re.finditer(r"(?<!\\)(\*{1,3}|_{1,3}|~~)(?=\S)(.+?)(?<=\S)\1", text):
        allowed[match.start() + len(match.group(1))] = 0
        allowed[match.end() - len(match.group(1))] = 0
    return allowed


# @beacon[
#   id=opc-runon@validate_spaces,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Final ASCII-space-only subsequence check over shared prose and external word/atom gaps; original characters whitespace syntax and intact technical atoms stay exact.,
# ]
def validate_spaces(original: str, repaired: str) -> bool:
    """Check original characters and shared eligible gaps, not stripped equality."""
    allowed = space_insertion_mask(original)
    i = j = 0
    while j < len(repaired):
        if i < len(original) and original[i] == repaired[j]:
            i, j = i + 1, j + 1
            continue
        if repaired[j] != " " or not allowed[i]:
            return False
        j += 1
    return i == len(original)


HARD_ATOMS = re.compile(
    r"\[ap:[A-Za-z0-9]+\]"
    r"|(?:https?://|www\.)[^\s<>`]+"
    r"|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"
    r"|\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
    r"|(?:[A-Za-z]:[\\/]|~/|\.{1,2}/|(?<![\w.])/(?=[\w.-]+/))[^\s<>`]+"
    r"|\b(?=[0-9a-fA-F]*[0-9])(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{7,64}\b"
    r"|\b\w*_\w*\b"
    r"|\b[A-Z][A-Z0-9]*[0-9][A-Z0-9]*\b"
    r"|[0-9]+(?:[.:][0-9]+)*"
)
CODE_SPAN = re.compile(r"(`+)[^`\n]+?\1")
YAML_KEY = re.compile(r"(?m)^[ \t]*(?:- )?([A-Za-z_][\w.-]*)(?=:(?:[ \t]|$))")


def _key_like(name: str) -> bool:
    """A real mapping key: snake_case, lower camelCase, or one short lowercase word."""
    return "_" in name or bool(re.fullmatch(r"[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+", name)) \
        or bool(re.fullmatch(r"[a-z][a-z0-9.-]{0,15}", name))


def full_field_mask(text: str) -> bytearray:
    """Gaps a whole-field repair may fill: anywhere in prose, never inside hard atoms.

    Unlike space_insertion_mask, identifier-shaped runs (camelCase, slash lists,
    dotted joins, prose before a colon) stay open, because a long glued prose run
    looks exactly like them; the repair model judges. Non-YAML code fences, inline
    code, handles, URLs, emails, UUIDs, real paths, mixed hex hashes, snake_case
    and session ids, uppercase-digit unit names, numbers, YAML keys that look like
    keys (snake_case, camelCase or one short word before ': ') and Markdown markers
    stay exact, and no space may touch whitespace.
    """
    allowed = bytearray(len(text) + 1)
    for gap in range(1, len(text)):
        before, after = text[gap - 1], text[gap]
        if before.isspace() or after.isspace() or before in "*_~`\\" or after in "*_~`\\":
            continue
        allowed[gap] = 1

    def close(start: int, end: int) -> None:
        allowed[start + 1:end] = b"\0" * max(0, end - start - 1)

    cursor = 0
    while opening := FENCE.search(text, cursor):
        marker = opening.group(1)
        closing = re.compile(r"(?m)^ {0,3}" + re.escape(marker[0]) + "{" + str(len(marker)) + r",}[ \t]*(?:\n|$)")
        end = closing.search(text, opening.end())
        cursor = end.end() if end else len(text)
        language = text[opening.start():opening.end()].strip()[len(marker):].strip().lower()
        close(opening.start(), opening.end())
        if language in ("yaml", "yml"):
            close(end.start() if end else len(text), cursor)  # YAML values are prose; keys are atoms below.
        else:
            close(opening.start(), cursor)
    for pattern in (CODE_SPAN, HARD_ATOMS):
        for match in pattern.finditer(text):
            close(match.start(), match.end())
    for match in YAML_KEY.finditer(text):
        if _key_like(match.group(1)):
            close(match.start(1), match.end(1))
    return allowed


# @beacon[
#   id=opc-runon@merge_full_field,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Takes a whole-field model repair only as ASCII-space insertions into the original: any other change returns None (the original lands); insertions inside hard atoms or beside existing whitespace are dropped, the rest kept.,
# ]
def merge_full_field(original: str, repaired: object) -> dict | None:
    """The whole-field repair's one gate, by construction rather than trust.

    The repaired text must be the original with ASCII spaces inserted and
    nothing else changed; otherwise the whole repair is refused (None). The
    result is rebuilt from the ORIGINAL plus only those inserted spaces that
    fall on full_field_mask gaps, one per gap: a space proposed inside a
    handle, path, hash, number or code is dropped without losing the others.
    """
    if not isinstance(repaired, str):
        return None
    allowed = full_field_mask(original)
    proposed: set[int] = set()
    i = j = 0
    while j < len(repaired):
        if i < len(original) and original[i] == repaired[j]:
            i, j = i + 1, j + 1
            continue
        if repaired[j] != " ":
            return None
        proposed.add(i)
        j += 1
    if i != len(original):
        return None
    kept = sorted(gap for gap in proposed if 0 < gap < len(original) and allowed[gap])
    gaps = set(kept)
    text = "".join((" " if offset in gaps else "") + character for offset, character in enumerate(original))
    return {"text": text, "inserted": len(kept), "dropped": len(proposed) - len(kept)}


# @beacon[
#   id=opc-runon@apply_replacements,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Independently checks sparse proposals and drops bad entries while applying valid spaces at original offsets; records applied/dropped entries and runs the final shared validator.,
# ]
def apply_replacements(texts: list[str], replacements: object) -> dict:
    """Insert spaces ourselves; a model never supplies a rewritten field.

    Each proposal is {field: zero-based index, run: exact text, spaced: text}.
    Each valid proposal survives independently of invalid siblings. Repeated
    eligible occurrences share the same repair. All matching and masks use the
    original fields, never a previous replacement's output.
    """
    def rejected(reason: str) -> dict:
        return {"valid": False, "texts": texts, "reason": reason}

    if not isinstance(replacements, list):
        return rejected("The answer is not a replacement list")
    allowed: dict[int, bytearray] = {}
    insertions: dict[int, set[int]] = {}
    applied, dropped, unchanged = [], [], []
    for index, replacement in enumerate(replacements):
        try:
            if not isinstance(replacement, dict) or set(replacement) != {"field", "run", "spaced"}:
                raise ValueError("Invalid shape")
            field, run, spaced = (replacement[key] for key in ("field", "run", "spaced"))
            if type(field) is not int or not 0 <= field < len(texts):
                raise ValueError("Invalid field index")
            if not isinstance(run, str) or not isinstance(spaced, str):
                raise ValueError("Not a string pair")
            if not run or any(character.isspace() for character in run):
                raise ValueError("Not a whitespace-free glued run")
            if spaced == run:
                unchanged.append(index)
                continue
            if spaced.replace(" ", "") != run:
                raise ValueError("Not a spaces-only glued-run repair")
            gaps, offset = set(), 0
            for character in spaced:
                if character == " ":
                    gaps.add(offset)
                else:
                    offset += 1
            if field not in allowed:
                allowed[field] = space_insertion_mask(texts[field])
            positions = set()
            for match in re.finditer(re.escape(run), texts[field]):
                proposed = {match.start() + gap for gap in gaps}
                if all(allowed[field][position] for position in proposed):
                    positions.update(proposed)
            if not positions:
                raise ValueError("No exact occurrence with eligible insertion gaps")
            insertions.setdefault(field, set()).update(positions)
            applied.append(index)
        except ValueError as error:
            dropped.append({"index": index, "reason": str(error)})
    repaired = ["".join((" " if offset in insertions.get(field, ()) else "") + character
                        for offset, character in enumerate(text))
                for field, text in enumerate(texts)]
    if not all(validate_spaces(original, result) for original, result in zip(texts, repaired)):
        return rejected("The final spaces-only validator rejected the repair")
    return {"valid": True, "texts": repaired, "applied": applied, "dropped": dropped, "unchanged": unchanged}


# @beacon[
#   id=opc-runon@RunOnDetector,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Frozen-vocabulary Leg 1 thresholds with English-only two-letter segments plus protected-prose and indentation-free YAML-value density or citation/number boundaries, each detection classified as glue or a short join by its own trigger path; never rewrites or blocks a write.,
# ]
class RunOnDetector:
    """A cheap candidate gate with explicit vocabulary and measurable blind spots.

    `known_words` protects ordinary compounds too, including rare ones.
    `common_words` supplies segmentation words (Leg 1 used count >=20).
    Two-letter pieces also need membership in the fixed English-word list.
    Two vocabularies and the recipe must match before comparing historical H totals.
    """

    def __init__(self, known_words: Iterable[str], common_words: Iterable[str] | None = None):
        self.known = frozenset(known_words)
        self.common = self.known if common_words is None else frozenset(common_words)
        if any(not re.fullmatch(r"[a-z]+", word) for word in self.known | self.common):
            raise ValueError("vocabulary entries must be nonempty lowercase ASCII words")
        if not self.common <= self.known:
            raise ValueError("common words must also be known words")
        # Cache belongs to this frozen vocabulary, not a global history-derived dictionary.
        self._segment = lru_cache(maxsize=4096)(self._segment_run)

    @classmethod
    def from_counts(cls, counts: Mapping[str, int], minimum_count: int = 20) -> RunOnDetector:
        if type(minimum_count) is not int or minimum_count < 1 or any(type(count) is not int or count < 1 for count in counts.values()):
            raise ValueError("word counts and minimum_count must be positive integers")
        return cls(counts, (word for word, count in counts.items() if count >= minimum_count))

    @classmethod
    def from_snapshot(cls, snapshot: Mapping) -> RunOnDetector:
        """Accept Leg 2's saved same-scheme vocabulary without rebuilding private history."""
        counts = snapshot["common_word_counts"]
        if any(type(count) is not int or count < 20 for count in counts.values()):
            raise ValueError("snapshot common words must have integer counts >=20")
        return cls(snapshot["known_tokens"], counts)

    def _segment_run(self, token: str) -> tuple[str, ...]:
        if token in self.known:
            return ()
        # Keep the minimum-piece-count DP and tie order. Pieces are 2..24
        # characters, at most six per run; two-letter scraps are not words.
        best: list[tuple[str, ...] | None] = [None] * (len(token) + 1)
        best[0] = ()
        for end in range(2, len(token) + 1):
            for start in range(max(0, end - 24), end - 1):
                parts = best[start]
                piece = token[start:end]
                if (parts is None or len(parts) >= 6 or piece not in self.common
                        or (len(piece) == 2 and piece not in TWO_LETTER_WORDS)):
                    continue
                proposed = parts + (piece,)
                if best[end] is None or len(proposed) < len(best[end]):
                    best[end] = proposed
        return best[-1] if best[-1] is not None and 2 <= len(best[-1]) <= 6 else ()

    def score(self, text: str) -> Score:
        """The raw Leg 1 recipe, deliberately including code/identifiers in this view."""
        letters = sum("A" <= character <= "Z" or "a" <= character <= "z" for character in text)
        spaces = text.count(" ")
        ratio = spaces / letters if letters else None
        runs = []
        for match in LOWER_RUN.finditer(text):
            if parts := self._segment(match.group().lower()):
                runs.append(Candidate(*match.span(), match.group(), "segmented-run", parts))
        eligible = letters >= 250
        return Score(letters, spaces, ratio, tuple(runs),
                     eligible and ratio < 0.14 and len(runs) >= 2,
                     eligible and ratio < 0.09 and len(runs) >= 2,
                     eligible and ratio < 0.07 and len(runs) >= 4)

    def detect(self, text: str) -> Detection:
        """Return candidates; protected spans are NEVER candidates in the prose view.

        Masked characters become NUL, not spaces: masking code must not invent
        spaces that dilute the space/letter ratio. Original offsets are retained.
        """
        mask = protected_mask(text)
        prose = "".join("\0" if hidden else character for character, hidden in zip(text, mask))
        joins = []
        syntax = inside = None
        handle_ends = set()
        for pattern, kind in ((HANDLE_JOIN, "handle-adjacency"), (NUMBER_JOIN, "number-adjacency")):
            for match in pattern.finditer(text):
                eligible = not any(mask[match.start():match.end()])
                if not eligible and kind == "handle-adjacency":
                    if syntax is None:
                        syntax = protected_mask(text, opaque=False)
                        inside = _opaque_gaps(text)
                        handle_ends = {item.end() for item in HANDLE.finditer(text)}
                    gap = match.end()
                    eligible = (not any(syntax[match.start():gap])
                                and gap not in handle_ends and not inside[gap])
                if eligible:
                    joins.append(Candidate(*match.span(), match.group(), kind))
        return Detection(RECIPE, self.score(text), self.score(prose),
                         tuple(sorted(joins, key=lambda item: item.start)), sum(mask),
                         len(re.findall(r"[A-Za-z0-9)\]]\[ap:", text)))


# @beacon[
#   id=opc-runon@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only file CLI and one-shot JSON bridge over the same detector, sparse replacement application, the final space validator, the whole-field repair gate, and the per-result glue/short-join class from the detector's own trigger paths; no second classifier or persistent process.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--vocabulary", type=Path, required=True, help="frozen Leg 2 vocabulary snapshot or JSON word -> count object")
    parser.add_argument("--json", action="store_true", help="emit the complete score, including a clean result")
    parser.add_argument("--bridge", action="store_true", help="one JSON request on stdin: texts to detect, texts plus replacements to apply, pairs to validate, or full [original, repaired] pairs to gate")
    args = parser.parse_args(argv)
    if args.bridge:
        request = json.load(sys.stdin)
        if "replacements" in request:
            print(json.dumps(apply_replacements(request["texts"], request["replacements"]), ensure_ascii=False))
            return 0
        if "pairs" in request:
            print(json.dumps({"valid": all(validate_spaces(a, b) for a, b in request["pairs"])}))
            return 0
        if "full" in request:
            # Whole-field repairs: each pair stands alone; a refused one keeps its original.
            results = []
            for original, repaired in request["full"]:
                merged = merge_full_field(original, repaired)
                results.append({"valid": merged is not None, "text": merged["text"] if merged else original,
                                "inserted": merged["inserted"] if merged else 0,
                                "dropped": merged["dropped"] if merged else 0})
            print(json.dumps({"results": results}, ensure_ascii=False))
            return 0
    elif args.file is None:
        parser.error("a file or --bridge is required")
    vocabulary = json.loads(args.vocabulary.read_text(encoding="utf-8"))
    detector = (RunOnDetector.from_snapshot(vocabulary) if "known_tokens" in vocabulary
                else RunOnDetector.from_counts(vocabulary))
    if args.bridge:
        results = []
        for text in request["texts"]:
            result = detector.detect(text)
            candidates = sorted((*result.prose.runs, *result.joins), key=lambda item: item.start)
            first = candidates[0].start if candidates else 0
            results.append({"triggered": result.triggered,
                            "glue": result.glue,
                            "excerpt": text[max(0, first - 60):first + 220] if result.triggered else "",
                            "candidates": [asdict(item) for item in candidates[:6]]})
        print(json.dumps({"results": results}, ensure_ascii=False))
        return 0
    result = detector.detect(args.file.read_text(encoding="utf-8"))
    if args.json or result.triggered:
        print(json.dumps({**asdict(result), "triggered": result.triggered, "glue": result.glue}, ensure_ascii=False))
    return 0  # This observes; it is never a refusal or a failed write.


if __name__ == "__main__":
    raise SystemExit(main())
