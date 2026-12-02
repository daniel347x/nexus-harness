"""Paragraph chunking for every level, spec rev 1 §4.

paragraphs(text, classify=None, default_class='program') returns the chunks the
index stores, in source order: {"text", "heading", "class", "retrievable"}.

- A blank line ends a paragraph; a fenced code block (``` or ~~~ to its close)
  is kept whole, blank lines and heading-shaped lines inside it included.
- A Markdown heading line is never a chunk: it becomes the heading of every
  chunk after it, until the next heading.
- A paragraph shorter than 200 characters joins the next paragraph of the same
  class and heading, never across a class change, a heading, or a fenced block.
- A paragraph longer than 1,200 characters is cut at sentence ends into parts of
  at most 1,200 characters, with a hard cut when no sentence end fits. A fenced
  block is never cut here: the embedder applies its own 4,000-character limit.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

SHORT = 200
LONG = 1200

HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*#*[ \t]*$")
FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\n]*)$")
FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
SENTENCE_END = re.compile(r"""[.!?]["')\]]*\s""")


def _blocks(text: str) -> list[tuple[str, list[str]]]:
    """Split a page into ("plain"|"fence", lines) blocks in source order."""
    lines = text.splitlines()
    blocks: list[tuple[str, list[str]]] = []
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf
        if buf:
            blocks.append(("plain", buf))
            buf = []

    i = 0
    while i < len(lines):
        line = lines[i]
        opening = FENCE_OPEN.match(line)
        if opening:
            flush()
            fence = opening.group(1)
            body = [line]
            i += 1
            while i < len(lines):
                body.append(lines[i])
                closing = FENCE_CLOSE.match(lines[i])
                if (closing and closing.group(1)[0] == fence[0]
                        and len(closing.group(1)) >= len(fence)):
                    i += 1
                    break
                i += 1
            blocks.append(("fence", body))
            continue
        if not line.strip():
            flush()
        else:
            buf.append(line)
        i += 1
    flush()
    return blocks


def _raw(text: str) -> list[tuple[str, str | None, bool]]:
    """Raw paragraphs as (text, heading, fenced), before class or merging."""
    paragraphs: list[tuple[str, str | None, bool]] = []
    heading: str | None = None
    for kind, lines in _blocks(text):
        if kind == "fence":
            body = "\n".join(lines).strip()
            if body:
                paragraphs.append((body, heading, True))
            continue
        buf: list[str] = []

        def flush() -> None:
            nonlocal buf
            if buf:
                body = "\n".join(buf).strip()
                if body:
                    paragraphs.append((body, heading, False))
                buf = []

        for line in lines:
            found = HEADING.match(line)
            if found:
                flush()
                heading = (found.group(2) or "").strip() or None
            else:
                buf.append(line)
        flush()
    return paragraphs


def _merge(items: list[dict]) -> list[dict]:
    """A short plain paragraph joins the next of its class and heading."""
    merged: list[dict] = []
    for item in items:
        previous = merged[-1] if merged else None
        if (previous is not None
                and not previous["fenced"] and not item["fenced"]
                and previous["class"] == item["class"]
                and previous["heading"] == item["heading"]
                and len(previous["text"]) < SHORT):
            previous["text"] = previous["text"] + "\n\n" + item["text"]
        else:
            merged.append(item)
    return merged


def _cut(text: str) -> list[str]:
    """Cut one long paragraph at sentence ends, or hard at LONG, never past it."""
    if len(text) <= LONG:
        return [text]
    parts: list[str] = []
    start = 0
    while len(text) - start > LONG:
        window = text[start:start + LONG]
        cut = 0
        for match in SENTENCE_END.finditer(window):
            cut = match.end()
        if not cut:
            cut = LONG
        parts.append(text[start:start + cut])
        start += cut
    parts.append(text[start:])
    return [part for part in parts if part.strip()]


def paragraphs(text: str, classify=None, default_class: str = "program") -> list[dict]:
    """Split one page into labelled chunks; the caller adds seq and context rows."""
    if not text or not text.strip():
        return []
    classify = classify or (lambda _: default_class)
    items: list[dict] = []
    for body, heading, fenced in _raw(text):
        cls = classify(body) or default_class
        items.append({"text": body, "heading": heading, "class": cls, "fenced": fenced})
    chunks: list[dict] = []
    for item in _merge(items):
        pieces = [item["text"]] if item["fenced"] else _cut(item["text"])
        for piece in pieces:
            body = piece.strip()
            if body:
                chunks.append({"text": body, "heading": item["heading"],
                               "class": item["class"], "retrievable": 1})
    return chunks
