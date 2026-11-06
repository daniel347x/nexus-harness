#!/usr/bin/env python3
"""Read-only run-on candidates, not an English oracle or an automatic repair.

The legacy view keeps Leg 1's recipe: ASCII spaces / ASCII letters,
unknown lowercase runs of >=10 letters, 2..6 common-word segments, and H1/H2/H3.
The prose view first masks code and opaque tokens, at the same character offsets.
A caller supplies a FROZEN vocabulary; no session history or network is read here.
See docs/runon-safeguard.md for the deliberately unbuilt integration and limits.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Iterable, Mapping


RECIPE = "leg1-thresholds-leg2-segmentation-v1"
LOWER_RUN = re.compile(r"[A-Za-z]{10,}")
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
    def triggered(self) -> bool:
        # Keep Leg 1's whole-field density. Removing long identifiers can raise
        # that ratio and hide genuine prose runs; only their eligibility is masked.
        return (self.legacy.h1 and len(self.prose.runs) >= 2) or bool(self.joins)


# @beacon[
#   id=opc-runon@protected_mask,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Marks fenced and inline code plus handles and opaque technical tokens at original offsets with a linear inline-delimiter pass; intentionally leaves all fenced YAML untouched too.,
# ]
def protected_mask(text: str) -> bytearray:
    """One byte per Python character; 1 means do not classify or repair there.

    Conservative Markdown subset, not a CommonMark parser. An unclosed fence
    protects the rest; an unmatched single inline backtick is literal Markdown.
    """
    mask = bytearray(len(text))

    def cover(start: int, end: int) -> None:
        mask[start:end] = b"\1" * (end - start)

    cursor = 0
    while opening := FENCE.search(text, cursor):
        marker = opening.group(1)
        closing = re.compile(r"(?m)^ {0,3}" + re.escape(marker[0]) + "{" + str(len(marker)) + r",}[ \t]*(?:\n|$)")
        end = closing.search(text, opening.end())
        cursor = end.end() if end else len(text)
        cover(opening.start(), cursor)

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

    for pattern in (HANDLE, OPAQUE):
        for match in pattern.finditer(text):
            cover(*match.span())
    return mask


# @beacon[
#   id=opc-runon@RunOnDetector,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Pure frozen-vocabulary Leg 1 H1/H2/H3 scoring and a whole-field-density gate with protected-prose candidates plus citation/number boundaries; exposes misses separately and never rewrites or blocks a write.,
# ]
class RunOnDetector:
    """A cheap candidate gate with explicit vocabulary and measurable blind spots.

    `known_words` protects ordinary compounds too, including rare ones.
    `common_words` supplies segmentation words (Leg 1 used count >=20).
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
        # Same minimum-piece-count DP and tie order as Leg 2's reconstruction
        # of the Leg 1 method. Pieces are 2..24 characters, at most six per run.
        best: list[tuple[str, ...] | None] = [None] * (len(token) + 1)
        best[0] = ()
        for end in range(2, len(token) + 1):
            for start in range(max(0, end - 24), end - 1):
                parts = best[start]
                if parts is None or len(parts) >= 6 or token[start:end] not in self.common:
                    continue
                proposed = parts + (token[start:end],)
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
        for pattern, kind in ((HANDLE_JOIN, "handle-adjacency"), (NUMBER_JOIN, "number-adjacency")):
            for match in pattern.finditer(text):
                if not any(mask[match.start():match.end()]):
                    joins.append(Candidate(*match.span(), match.group(), kind))
        return Detection(RECIPE, self.score(text), self.score(prose),
                         tuple(sorted(joins, key=lambda item: item.start)), sum(mask),
                         len(re.findall(r"[A-Za-z0-9)\]]\[ap:", text)))


# @beacon[
#   id=opc-runon@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only detector CLI over one UTF-8 file and an explicit frozen word-count JSON; clean checks are silent unless JSON is requested and hits are informational rather than a write gate.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--vocabulary", type=Path, required=True, help="frozen Leg 2 vocabulary snapshot or JSON word -> count object")
    parser.add_argument("--json", action="store_true", help="emit the complete score, including a clean result")
    args = parser.parse_args(argv)
    vocabulary = json.loads(args.vocabulary.read_text(encoding="utf-8"))
    detector = (RunOnDetector.from_snapshot(vocabulary) if "known_tokens" in vocabulary
                else RunOnDetector.from_counts(vocabulary))
    result = detector.detect(args.file.read_text(encoding="utf-8"))
    if args.json or result.triggered:
        print(json.dumps({**asdict(result), "triggered": result.triggered}, ensure_ascii=False))
    return 0  # This observes; it is never a refusal or a failed write.


if __name__ == "__main__":
    raise SystemExit(main())
