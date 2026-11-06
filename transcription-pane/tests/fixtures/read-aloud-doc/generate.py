#!/usr/bin/env python3
"""Generate the stripped structural fixtures for the A4 document sectioner.

The fixtures are *recipes*: each JSON file lists the document's lines as a structural prefix plus a
body length and per-sentence word counts, never the document's prose. `reconstruct.cjs` (and the
reference decoder below) rebuild a Markdown document with the same line lengths, block structure and
long-list distribution as the View render it was made from.

Usage:
    python3 generate.py --raw RAW_DIR --out OUT_DIR
    python3 generate.py --raw RAW_DIR --out OUT_DIR --check      # verify only, write nothing

RAW_DIR holds the five View renders with these exact names:
    master-spec.md  manager-sessions-instructions.md  manager-app-dock.md
    categorization.md  skyview.md
README.md records the render calls that produce them.
"""
import argparse
import hashlib
import json
import os
import re
import sys

FORMAT = "opc-read-aloud-doc-fixture/1"
CAPTURED = "2026-11-06"

FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*$")
HEADING = re.compile(r"^( {0,3})(#{1,6})([ \t]+)(.*)$")
LIST = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+)")
RULE = re.compile(r"^ {0,3}(?:[-*_][ \t]*){3,}$")
SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
SEG_END = re.compile(r"[.!?\u2026]+[)\"'\]]*(?=\s|$)")
TOKEN = re.compile(r"\S+")
INDENT = re.compile(r"^[ \t]*")
QUOTE = re.compile(r"^(?:>[ \t]?)")
WORD = ["lorem", "ipsum", "dolor", "sit", "amet", "consectetur", "adipiscing", "elit", "sed",
        "eiusmod", "tempor", "incididunt", "labore", "dolore", "magna", "aliqua", "enim",
        "minim", "veniam", "quis", "nostrud", "exercitation", "ullamco", "laboris", "aliquip",
        "commodo", "consequat", "adipisci", "numquam", "eius", "modi", "tempora", "incidunt"]
ALPHA = "abcdefghijklmnopqrstuvwxyz"

DOCS = [
    {
        "doc": "master-spec-subtree",
        "file": "master-spec.json",
        "raw": "master-spec.md",
        "name": "MasterSpec subtree",
        "source": {
            "kind": "raw_root",
            "handle": "[ap:6CQWSR]",
            "node_uuid": "802efe30-5cd6-4bd5-af08-a6f97f1e0e64",
            "render": {"family": "glimpse", "verb": "run",
                       "params": {"root_handle": "[ap:6CQWSR]"}},
            "rendered_as": "View Markdown: glimpse.run raw subtree dump (as_markdown default, notes included, no headings_only)",
        },
        "historical": {"chars": 561147, "tokens": 140286, "headings": 790, "sections": 14, "target": 40800},
    },
    {
        "doc": "manager-sessions-instructions",
        "file": "manager-sessions-instructions.json",
        "raw": "manager-sessions-instructions.md",
        "name": "Manager Sessions Instructions (slice group)",
        "source": {
            "kind": "slice_group",
            "handle": "grp-1beea0e4-bdc5-4627-bf35-220a4b009927",
            "group_name": "OpenCode | Manager Sessions Instructions[-2002]",
            "root_uuid": "adee3c89-5cf4-4c77-8887-a7c08b28f5cf",
            "render": {"family": "glimpse", "verb": "run",
                       "params": {"group_handle": "Manager Sessions Instructions"}},
            "rendered_as": "View Markdown: glimpse.run persisted slice-group render (saved sort none, document order, notes included)",
        },
        "historical": {"chars": 825673, "tokens": 206418, "headings": 392, "sections": 21, "target": 40800},
    },
    {
        "doc": "manager-app-dock",
        "file": "manager-app-dock.json",
        "raw": "manager-app-dock.md",
        "name": "Manager App Dock",
        "source": {
            "kind": "dock",
            "handle": "[ap:3FAH7A]",
            "node_uuid": "146c03a6-c041-40a3-83e0-dd254122c43e",
            "render": {"family": "anchor", "verb": "dock.render",
                       "params": {"dock_handle": "[ap:3FAH7A]"}},
            "rendered_as": "View Markdown: anchor.dock.render, stop_at_child_anchors (default), notes included",
        },
        "historical": {"chars": 202544, "tokens": 50636, "headings": 22, "sections": 6, "target": 28464},
    },
    {
        "doc": "categorization",
        "file": "categorization.json",
        "raw": "categorization.md",
        "name": "Categorization",
        "source": {
            "kind": "raw_root",
            "handle": "[ap:ELPW98]",
            "node_uuid": "c4a52795-a6fe-4a31-94e4-0dfeca18e7ae",
            "render": {"family": "glimpse", "verb": "run",
                       "params": {"root_handle": "[ap:ELPW98]"}},
            "rendered_as": "View Markdown: glimpse.run raw subtree dump (one note plus its one child)",
        },
        "historical": {"chars": 47745, "tokens": 11936, "headings": 22, "sections": 3, "target": 13820},
    },
    {
        "doc": "skyview",
        "file": "skyview.json",
        "raw": "skyview.md",
        "name": "SkyView",
        "source": {
            "kind": "raw_root",
            "handle": "[ap:X28CJU]",
            "node_uuid": "fa7f2614-fb17-4f59-8edd-492a91d8aab4",
            "render": {"family": "glimpse", "verb": "run",
                       "params": {"root_handle": "[ap:X28CJU]"}},
            "rendered_as": "View Markdown: glimpse.run raw subtree dump (one note, no children)",
        },
        "historical": {"chars": 23289, "tokens": 5822, "headings": 19, "sections": 2, "target": 12000},
    },
]


# ---------------------------------------------------------------------------------------------
# filler

def filler_word(n, i):
    if n <= 0:
        return ""
    w = WORD[i % len(WORD)]
    return (w * (n // len(w) + 1))[:n]


def filler_letters(n, i):
    if n <= 0:
        return ""
    start = (i * 7) % len(ALPHA)
    return "".join(ALPHA[(start + k) % len(ALPHA)] for k in range(n))


def heading_text(num, n):
    base = f"Heading {num}"
    if len(base) > n:
        base = f"H{num}"
    if len(base) > n:
        base = base[:n]
    out = base
    k = 0
    while len(out) < n:
        room = n - len(out)
        if room == 1:
            out += "x"
            break
        out += " " + filler_word(min(room - 1, 12), k)
        k += 1
    return out


# ---------------------------------------------------------------------------------------------
# encode

def split_prefix(line, kind):
    indent = INDENT.match(line).group(0)
    rest = line[len(indent):]
    prefix = indent
    if kind != "heading":
        while True:
            m = QUOTE.match(rest)
            if not m:
                break
            prefix += m.group(0)
            rest = rest[m.end():]
    if kind == "heading":
        m = HEADING.match(line)
        return line[:m.start(4)], m.group(4)
    if kind == "list":
        m = LIST.match(line)
        return line[:m.end(3)], line[m.end(3):]
    return prefix, rest


def segments(body):
    segs = []
    start = 0
    for m in SEG_END.finditer(body):
        segs.append((len(TOKEN.findall(body[start:m.start()])), m.group(0)))
        start = m.end()
    segs.append((len(TOKEN.findall(body[start:])), ""))
    return segs


def seg_spec(segs):
    return "".join(f"{wc}{tail}" for wc, tail in segs)


def encode_text(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    raw_lines = text.split("\n")
    trailing_nl = raw_lines[-1] == ""
    if trailing_nl:
        raw_lines = raw_lines[:-1]
    prefixes, pidx, recs = [], {}, []
    fence = None

    def prefix_index(prefix):
        if prefix not in pidx:
            pidx[prefix] = len(prefixes)
            prefixes.append(prefix)
        return pidx[prefix]

    for line in raw_lines:
        if fence:
            m = FENCE_CLOSE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                recs.append([4, line])
                fence = None
            else:
                prefix, body = INDENT.match(line).group(0), line[len(INDENT.match(line).group(0)):]
                recs.append([1, prefix_index(prefix), len(body), seg_spec([(len(TOKEN.findall(body)), "")])])
            continue
        if line == "":
            recs.append(0)
            continue
        if line.strip() == "":
            recs.append([7, line])
            continue
        m = FENCE.match(line)
        if m:
            recs.append([4, line])
            fence = m.group(2)
            continue
        m = HEADING.match(line)
        if m:
            prefix, _body = split_prefix(line, "heading")
            recs.append([6, prefix_index(prefix), len(m.group(4))])
            continue
        if RULE.match(line):
            recs.append([3, line])
            continue
        if line.lstrip().startswith("|"):
            if SEP.match(line):
                recs.append([5, line])
                continue
            prefix = INDENT.match(line).group(0)
            part = line[len(prefix):]
            assert part.startswith("|") and part.endswith("|") and len(part) >= 2, repr(line)
            recs.append([2, prefix_index(prefix), [len(c) for c in part[1:-1].split("|")]])
            continue
        kind = "list" if LIST.match(line) else "text"
        prefix, body = split_prefix(line, kind)
        recs.append([1, prefix_index(prefix), len(body), seg_spec(segments(body))])
    return {"prefixes": prefixes, "lines": recs, "trailing_newline": trailing_nl}, text


# ---------------------------------------------------------------------------------------------
# decode (reference; reconstruct.cjs is the consumer the Node tests use)

def fingerprint(text):
    """Per-line structure: kind, heading level, prefix, body length, sentence segments."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines = lines[:-1]
    out, fence = [], None
    for line in lines:
        if fence:
            m = FENCE_CLOSE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
                out.append(("fence-close", 0, "", len(line)))
            else:
                out.append(("code", 0, "", len(line)))
            continue
        if line == "":
            out.append(("blank", 0, "", 0))
            continue
        if line.strip() == "":
            out.append(("ws", 0, "", len(line)))
            continue
        m = FENCE.match(line)
        if m:
            fence = m.group(2)
            out.append(("fence-open", 0, "", len(line)))
            continue
        m = HEADING.match(line)
        if m:
            out.append(("heading", len(m.group(2)), line[:m.start(4)], len(m.group(4))))
            continue
        if RULE.match(line):
            out.append(("rule", 0, line, len(line)))
            continue
        if line.lstrip().startswith("|"):
            prefix = INDENT.match(line).group(0)
            if SEP.match(line):
                out.append(("table-sep", 0, line, len(line)))
            else:
                out.append(("table-row", 0, prefix, (len(prefix), tuple(len(c) for c in line[len(prefix) + 1:-1].split("|")))))
            continue
        kind = "list" if LIST.match(line) else "text"
        prefix, body = split_prefix(line, kind)
        out.append((kind, 0, prefix, len(body), tuple(segments(body))))
    return out


def parse_spec(spec):
    return [(int(m.group(1)), m.group(2)) for m in re.finditer(r"(\d+)([^\d]*)", spec)]


def text_body(n, spec):
    segs = parse_spec(spec)
    wc = sum(w for w, _ in segs)
    if wc == 0:
        return "".join(t for _, t in segs)
    punct = sum(len(t) for _, t in segs)
    token_count = wc + sum(1 for w, t in segs if w == 0 and t)
    letters = max(0, n - punct - (token_count - 1))
    base, rem = divmod(letters, wc)
    lens = [base + 1] * rem + [base] * (wc - rem)
    out, idx = [], 0
    for w, tail in segs:
        if w == 0:
            if tail:
                out.append(tail)
            continue
        for k in range(w):
            word = filler_word(lens[idx], idx) + (tail if k == w - 1 else "")
            idx += 1
            out.append(word)
    return " ".join(out)


def decode(recipe):
    out, heads = [], 0
    for rec in recipe["lines"]:
        if rec == 0:
            out.append("")
            continue
        t = rec[0]
        if t == 1:
            out.append(recipe["prefixes"][rec[1]] + text_body(rec[2], rec[3]))
        elif t == 2:
            cells = "|".join(filler_letters(c, i) for i, c in enumerate(rec[2]))
            out.append(recipe["prefixes"][rec[1]] + "|" + cells + "|")
        elif t in (3, 4, 5, 7):
            out.append(rec[1])
        elif t == 6:
            heads += 1
            out.append(recipe["prefixes"][rec[1]] + heading_text(heads, rec[2]))
        else:
            raise ValueError(f"bad record {rec!r}")
    return "\n".join(out) + ("\n" if recipe["trailing_newline"] else "")


# ---------------------------------------------------------------------------------------------
# observed statistics (render-intrinsic only; no prose)

def observed_stats(text, recipe):
    lines = text.split("\n")
    if lines[-1] == "":
        lines = lines[:-1]
    stats = {"chars": len(text), "bytes": len(text.encode("utf-8")), "lines": len(lines),
             "headings": 0, "fences": 0, "table_rows": 0, "table_separators": 0, "rules": 0,
             "list_items": 0, "blank_lines": 0, "largest_line": 0}
    for rec in recipe["lines"]:
        if rec == 0 or (isinstance(rec, list) and rec[0] == 7):
            stats["blank_lines"] += 1
        elif rec[0] == 4:
            stats["fences"] += 1
        elif rec[0] == 6:
            stats["headings"] += 1
    fence, run = None, None
    for line in lines:
        stats["largest_line"] = max(stats["largest_line"], len(line))
        if fence:
            m = FENCE_CLOSE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            continue
        if FENCE.match(line):
            fence = FENCE.match(line).group(2)
            continue
        if HEADING.match(line):
            continue
        if RULE.match(line):
            stats["rules"] += 1
        elif line.lstrip().startswith("|"):
            if SEP.match(line):
                stats["table_separators"] += 1
            else:
                stats["table_rows"] += 1
        elif LIST.match(line):
            stats["list_items"] += 1
    # longest contiguous list block: non-blank lines, each a list item or its indented continuation
    i, blocks = 0, []
    while i < len(lines):
        if LIST.match(lines[i]):
            j, total = i, 0
            while j < len(lines) and lines[j].strip() and (LIST.match(lines[j]) or lines[j][:1] in (" ", "\t")):
                total += len(lines[j]) + 1
                j += 1
            blocks.append((total, i + 1, j - i))
            i = j
        else:
            i += 1
    if blocks:
        chars, first, count = max(blocks)
        block = lines[first - 1:first - 1 + count]
        top = min(len(LIST.match(x).group(1)) for x in block if LIST.match(x))
        items = sum(1 for x in block if LIST.match(x) and len(LIST.match(x).group(1)) == top)
        stats["longest_list_block"] = {"chars": chars, "items": items, "first_line": first}
    stats["recipe_chars"] = len(json.dumps(recipe, separators=(",", ":")))
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    total = 0
    for doc in DOCS:
        path = os.path.join(args.raw, doc["raw"])
        recipe, text = encode_text(path)
        back = decode(recipe)
        if fingerprint(back) != fingerprint(text):
            sys.exit(f"{doc['raw']}: reconstructed structure differs from the render")
        if len(back) != len(text):
            sys.exit(f"{doc['raw']}: reconstructed length differs from the render")
        if any(ord(ch) > 0xFFFF for ch in back):
            sys.exit(f"{doc['raw']}: reconstruction contains an astral character (JS/Python length mismatch)")
        observed = observed_stats(text, recipe)
        payload = {
            "format": FORMAT,
            "doc": doc["doc"],
            "name": doc["name"],
            "source": {
                **doc["source"],
                "captured": CAPTURED,
                "chars": len(text),
                "bytes": len(text.encode("utf-8")),
                "lines": observed["lines"],
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            },
            "historical": {
                "design": "[ap:NGKKL7]",
                "section": "§9 Measurements (2026-11-05)",
                **doc["historical"],
                "note": "the design's 2026-11-05 numbers; this fixture is a 2026-11-06 render and is not claimed to equal them",
            },
            "observed": observed,
            "prefixes": recipe["prefixes"],
            "trailing_newline": recipe["trailing_newline"],
            "lines": recipe["lines"],
        }
        out = os.path.join(args.out, doc["file"])
        if not args.check:
            with open(out, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, separators=(",", ":"))
                fh.write("\n")
        total += observed["recipe_chars"]
        print(f"{doc['file']}: {observed['chars']:,} chars · {observed['lines']:,} lines · "
              f"{observed['headings']} headings · recipe {observed['recipe_chars']:,} chars")
    print(f"total recipe chars: {total:,}")


if __name__ == "__main__":
    main()
