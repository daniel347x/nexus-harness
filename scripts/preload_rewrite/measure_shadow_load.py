"""Startup load of the pinned shadow candidate. Sizes come from the export.

Prints the table and nothing else on success (the table is the report).

    python3 -I scripts/preload_rewrite/measure_shadow_load.py
    python3 -I scripts/preload_rewrite/measure_shadow_load.py --out /path/to/report.md

Run from the worktree. The default export is ../s4/candidate_export.json
(the pinned rev, not a copy of sizes in this file). A missing code is an error.

Opus tokens = note UTF-8 bytes × 212867/588591, S1's every-start
page-calibrated Opus tokens over snapshot bytes of files 01–22.
GPT = Opus / 1.5 (that set's measured ratio is 1.500). bytes/4 is printed
and is not the comparison basis. Base and today's Toolkit load are Astra's
and S1's figures, the same on both sides. Program state is not included.
Peeks and the live Brief Template are snapshot bytes when ../snapshot is present.
"""
import argparse
import json
import sys
from pathlib import Path

# S1 every-start (files 01–22): 212,867 Opus tokens / 588,591 snapshot bytes.
OPUS_PER_BYTE = 212867 / 588591
BASE = {"Claude Code Opus": 14220, "OpenCode GPT": 11026}  # Astra, Opus-equivalent
TODAY = {"self-resume": 218400, "HALT resume": 228600, "seed": 234400}  # S1, Opus

# Outline code → 8-hex id in the pinned export. Verified against the handle map at run.
CORE = [
    ("A1", "0a0f22de"), ("A2", "adbf9256"), ("A3", "1e945bea"), ("A4a", "67096fee"),
    ("A4b", "2792ae3d"), ("A5", "1fff0aaf"), ("A6", "c75c5054"), ("A7", "e0cd0716"),
    ("A8", "a2b210b8"), ("A9", "828cb0ba"), ("A10", "5a20f7f7"), ("A11", "9a84fa8a"),
    ("A12", "675f43ce"), ("A13", "d8696d68"), ("A14a", "5023539b"), ("A14b", "ccafc0c5"),
]
HALT = [("C-DECISION", "cea2b532")]
SEED = [
    ("C-SEED", "020518c9"), ("C-BOOT", "b9ecd56b"), ("C-PROGRAM", "731cd7ab"),
    ("C-SCMAN", "a66bed08"), ("C-ORG", "cf9ceba5"), ("C-PIDETAIL", "ce85119f"),
]
ASIDE = [("A5d", "ac8b25ec")]  # DeepSeek reads this instead of A5; not in the Claude/GPT table
# Live pages the export does not hold. Snapshot filenames, included when the snapshot is there.
LIVE = {
    "peek-18": "18_f382b87e_peek-toolkit-dock.txt",
    "peek-19": "19_5f9031b7_peek-blocks-dock.txt",
    "C-UBT": "33_ap-CDRDBM_universal-brief-template.md",
}


def opus(nbytes):
    return round(nbytes * OPUS_PER_BYTE)


def load_export(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    by_prefix = {}
    for node in data["nodes"]:
        by_prefix[node["id"][:8]] = node
    return data, by_prefix


def note_bytes(by_prefix, code, prefix):
    node = by_prefix.get(prefix)
    if node is None:
        sys.exit(f"measure_shadow_load: {code} {prefix} is not in the export")
    return len((node.get("note") or "").encode("utf-8"))


def snapshot_bytes(snapshot, name):
    path = snapshot / LIVE[name]
    if not path.is_file():
        return None
    return path.stat().st_size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", type=Path, default=Path("../s4/candidate_export.json"))
    ap.add_argument("--snapshot", type=Path, default=Path("../snapshot"))
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    if not args.export.is_file():
        sys.exit(f"measure_shadow_load: export not found: {args.export}")
    data, by_prefix = load_export(args.export)
    digest = (data.get("archive") or {}).get("nodes_sha256", "")

    rows = []
    for code, prefix in CORE + HALT + SEED + ASIDE:
        rows.append((code, note_bytes(by_prefix, code, prefix), "export"))

    snap = args.snapshot if args.snapshot.is_dir() else None
    live = {}
    if snap:
        for name in LIVE:
            live[name] = snapshot_bytes(snap, name)

    core_b = sum(b for code, b, _ in rows if code in {c for c, _ in CORE})
    halt_b = sum(b for code, b, _ in rows if code in {c for c, _ in HALT})
    seed_b = sum(b for code, b, _ in rows if code in {c for c, _ in SEED})
    peek_b = (live.get("peek-18") or 0) + (live.get("peek-19") or 0)
    ubt_b = live.get("C-UBT") or 0
    peek_ok = live.get("peek-18") is not None and live.get("peek-19") is not None
    ubt_ok = live.get("C-UBT") is not None

    lines = [
        "# Shadow load · pinned export",
        "",
        "Basis: note UTF-8 bytes from the pinned export "
        f"({args.export}, {len(data['nodes'])} nodes, nodes_sha256 {digest[:12]}). "
        f"Opus = bytes × {OPUS_PER_BYTE:.6f} (S1 every-start: 212,867 Opus / 588,591 snapshot bytes, files 01–22). "
        "GPT = Opus / 1.5. bytes/4 is a character share and is not the comparison basis. "
        "Base is Astra's (Claude Code 14,220 Opus; OpenCode 11,026 Opus-equivalent). "
        "Today is S1's per-situation Toolkit load plus that base. Program state is not included. "
        "CP-01 is not in these figures: as applied, the INDEX names live AP-IDs, so listed clause bodies are not read at start.",
        "",
        "| code | bytes | Opus | bytes/4 | source |",
        "|---|---:|---:|---:|---|",
    ]
    for code, nbytes, source in rows:
        if code == "A5d":
            continue
        lines.append(f"| {code} | {nbytes:,} | {opus(nbytes):,} | {round(nbytes / 4):,} | {source} |")
    if peek_ok:
        lines.append(f"| peeks 18+19 | {peek_b:,} | {opus(peek_b):,} | {round(peek_b / 4):,} | snapshot |")
    if ubt_ok:
        lines.append(f"| C-UBT | {ubt_b:,} | {opus(ubt_b):,} | {round(ubt_b / 4):,} | snapshot, live page |")
    a5 = next(b for code, b, _ in rows if code == "A5")
    a5d = next(b for code, b, _ in rows if code == "A5d")
    lines += [
        "",
        f"Core notes (A1–A14): {core_b:,} bytes, {opus(core_b):,} Opus, {round(opus(core_b) / 1.5):,} GPT.",
        f"A DeepSeek-stamped Conductor reads A5d ({a5d:,} bytes, {opus(a5d):,} Opus) instead of A5 ({a5:,} bytes, {opus(a5):,} Opus).",
        "Program state (root, ConductorState, StageConfiguration instance, Briefs, SkyView, maps) is separate and not in this table.",
        "",
        "| situation | backend | toolkit notes | base | total | today toolkit+base | cut |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    situations = {
        "self-resume": core_b + (peek_b if peek_ok else 0),
        "HALT resume": core_b + halt_b + (peek_b if peek_ok else 0),
        "seed": core_b + seed_b + (peek_b if peek_ok else 0) + (ubt_b if ubt_ok else 0),
    }
    notes = []
    if not peek_ok:
        notes.append("peeks omitted (snapshot not found); every situation is short by the two title peeks")
    if not ubt_ok:
        notes.append("seed omits C-UBT (live Brief Template, not in the export)")
    for sit, nbytes in situations.items():
        note_opus = opus(nbytes)
        for be, base in BASE.items():
            div = 1.5 if be.startswith("OpenCode") else 1.0
            notes_t = round(note_opus / div)
            base_t = round(base / div)
            old = round((TODAY[sit] + base) / div)
            new = notes_t + base_t
            cut = 1 - new / old
            lines.append(
                f"| {sit} | {be} | {notes_t:,} | {base_t:,} | {new:,} | {old:,} | {cut:.0%} |"
            )
    if notes:
        lines += ["", "Missing pieces: " + "; ".join(notes) + "."]
    text = "\n".join(lines) + "\n"
    print(text, end="")
    if args.out:
        args.out.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
