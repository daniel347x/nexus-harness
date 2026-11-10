"""Provisional startup load from the shadow notes as measured.

Prints the table and nothing else on success (the table is the report).

    python3 -I scripts/preload_rewrite/measure_shadow_load.py
    python3 -I scripts/preload_rewrite/measure_shadow_load.py --out /path/to/shadow_load_provisional.md

Sizes are the live shadow notes read 2026-11-10 (node.read size_only). They
match s3/drafts where a draft exists. Tokens are bytes/4, a character share,
not S1's calibrated tokenizer. GPT = that figure / 1.5. Base prompts are
Astra's figures from s3/load_estimate.py and are added, named as such.
Program state is not in the notes and is reported as a separate line, not added.
"""
import argparse

# code, bytes, lines. Live shadow notes, 2026-11-10.
CORE = [
    ("A1", 15733, 80), ("A2", 12194, 91), ("A3", 3384, 29), ("A4a", 8219, 54),
    ("A4b", 2681, 18), ("A5", 17501, 79), ("A6", 15039, 47), ("A7", 13423, 50),
    ("A8", 15753, 52), ("A9", 3862, 33), ("A10", 11300, 54), ("A11", 4475, 30),
    ("A12", 10147, 104), ("A13", 35360, 138), ("A14a", 4912, 21), ("A14b", 5084, 21),
]
# Act-time extras from drafts (not re-read live). Seed set and the HALT page.
EXTRA = {
    "HALT": [("C-DECISION", 20604)],
    "seed": [
        ("C-SEED", 5664), ("C-BOOT", 27756), ("C-PROGRAM", 12415),
        ("C-SCMAN", 44944), ("C-ORG", 18047), ("C-PIDETAIL", 18550),
    ],
}
BASE = {"Claude Code Opus": 14220, "OpenCode GPT": 11026}
TODAY = {"self-resume": 218400, "HALT resume": 228600, "seed": 234400}


def tokens(nbytes):
    return round(nbytes / 4)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", help="also write the report here")
    args = ap.parse_args()
    core_bytes = sum(b for _, b, _ in CORE)
    core_tok = tokens(core_bytes)
    lines = [
        "# Provisional shadow load · notes as they stand",
        "",
        "Basis: live shadow note bytes, 2026-11-10, bytes/4 as a character-share token estimate. "
        "GPT = that figure / 1.5. Base prompts (Astra) are added. Program state is not included. "
        "Provisional: rerun after the integration pass.",
        "",
        f"Core notes: {core_bytes:,} bytes, about {core_tok:,} Opus tokens, about {round(core_tok / 1.5):,} GPT.",
        "Program state (root, ConductorState, StageConfiguration, Briefs, SkyView, maps) is separate and not in this table.",
        "",
        "| situation | backend | toolkit notes | base | provisional total | today's toolkit+base |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for sit, extra_key in (("self-resume", None), ("HALT resume", "HALT"), ("seed", "seed")):
        extra = sum(b for _, b in EXTRA.get(extra_key, [])) if extra_key else 0
        note_tok = tokens(core_bytes + extra)
        for be, base in BASE.items():
            div = 1.5 if be.startswith("OpenCode") else 1.0
            notes = round(note_tok / div)
            old = round((TODAY[sit] + base) / div)
            lines.append(
                f"| {sit} | {be} | {notes:,} | {round(base / div):,} | {notes + round(base / div):,} | {old:,} |"
            )
    text = "\n".join(lines) + "\n"
    print(text, end="")
    if args.out:
        open(args.out, "w", encoding="utf-8").write(text)


if __name__ == "__main__":
    main()
