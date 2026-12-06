#!/usr/bin/env python3
"""Regenerate the upgrade-check fixture (scripts/fixtures/upgrade_source/candidate/*.ts) from a real clone.

    python3 scripts/regen_upgrade_fixture.py ~/diagnostics/opencode-src/opencode-vX.Y.Z [--out DIR] [--only REL ...]

Runs this repository's oc_upgrade_checks against the clone's packages/ with SourceTree instrumented, records
every line range a check reads (blocks, windows, need_in and need_either patterns, plus EXTRA needles that
oc_upgrade.sh's own greps read), merges them per file and writes one verbatim excerpt per locus, each headed by its
upstream line range. protocol/openapi.json (a hand projection) is left alone. Run it once the checker is green on
the new clone, then scripts/test_oc_upgrade_checks.py: a mutation test whose string no longer exists names its
fixture drift. `--out` writes elsewhere and `--only` writes just the named files: an overlay of the loci a newer
release wrote another way (scripts/fixtures/upgrade_source/overlay-v*/), laid over the fixture by the tests.
"""
import argparse
import hashlib
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

worktree = Path(__file__).resolve().parents[1]
ap = argparse.ArgumentParser(description="regenerate the upgrade-check fixture from a real clone")
ap.add_argument("clone")
ap.add_argument("--out", default=str(worktree / "scripts/fixtures/upgrade_source/candidate"))
ap.add_argument("--only", nargs="*", default=None, help="write only these packages/-relative files")
args = ap.parse_args()
clone = Path(args.clone).expanduser()
packages = clone / "packages"
tag = subprocess.run(["git", "-C", str(clone), "describe", "--tags"], capture_output=True, text=True).stdout.strip()
commit = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
sys.path.insert(0, str(worktree / "scripts"))
import oc_upgrade_checks as M  # noqa: E402

FIXTURE = Path(args.out)
spans = defaultdict(list)  # rel -> [(first_line, last_line)]
# Strings outside the §9 regions that oc_upgrade.sh's pre-existing greps (or the tests) read in these files.
EXTRA = {
    "core/src/tool.ts": ['hooks.trigger("tool", "execute.after"', "afterEvent.result.output"],
    "core/src/mcp/client.ts": ['import("./oauth.js")'],
    "core/src/plugin/provider/chatgpt.ts": ['"chatgpt-token-sharing"', 'const resource = "https://api.openai.com/v1"',
                                            "baseURL: resource", "session-id"],
    "plugin/src/promise/session.ts": ['"model.request": SessionModelRequest', '"context"', '"get"', "  response: Response"],
    "core/src/session/affinity.ts": ["session.parentID ?? session.fork?.sessionID ?? session.id"],
    "plugin/src/promise/tool.ts": ["readonly transform"],
    # UP-04 matches the active list's promise over the whole file ("Sessions absent|missing from the result are …").
    "protocol/src/groups/session.ts": ["from the result are"],
}
# Only these version-sensitive H4 inputs get a committed provenance manifest; every other locus keeps the existing
# generator behavior and bytes. The manifest is new: no earlier candidate/manifest.json is assumed or validated.
H4_LOCI = (
    "protocol/src/groups/mcp.ts",
    "protocol/src/groups/location.ts",
    "protocol/src/api.ts",
    "server/src/handlers/mcp.ts",
)


def file_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def line_of(text, offset):
    return text.count("\n", 0, offset) + 1


def record(rel, text, start, stop):
    spans[rel].append((line_of(text, start), line_of(text, max(start, stop - 1))))


orig_block, orig_window, orig_need_in = M.SourceTree.block, M.SourceTree.window, M.SourceTree.need_in


def block(self, rel, marker, body_marker=None):
    chunk, locus = orig_block(self, rel, marker, body_marker)
    text = self.read(rel)
    if chunk is not None and text is not None:
        at, _ = M.find_first(text, marker)  # a marker may be a tuple of a locus's alternative shapes
        end = text.find(chunk, at) + len(chunk)
        record(rel, text, at, end)
    return chunk, locus


def window(self, rel, start, end=None):
    chunk, locus = orig_window(self, rel, start, end)
    text = self.read(rel)
    if chunk is not None and text is not None:
        at = text.find(chunk)
        record(rel, text, at, at + len(chunk))
    return chunk, locus


def need_in(self, check, rel, patterns, root="packages"):
    if root == "packages":
        text = self.read(rel)
        for pattern in patterns:
            for shape in (pattern if isinstance(pattern, tuple) else (pattern,)):
                at = text.find(shape) if text is not None else -1
                if at >= 0:
                    record(rel, text, at, at + len(shape))
    return orig_need_in(self, check, rel, patterns, root)


orig_need_either = M.SourceTree.need_either


def need_either(self, check, rel, shapes):
    text = self.read(rel)
    for shape in shapes:
        for pattern in shape:
            at = text.find(pattern) if text is not None else -1
            if at >= 0:
                record(rel, text, at, at + len(pattern))
    return orig_need_either(self, check, rel, shapes)


M.SourceTree.block, M.SourceTree.window, M.SourceTree.need_in = block, window, need_in
M.SourceTree.need_either = need_either
report = M.run(packages, worktree)
print(f"checker on the clone: {report.fails} failing group(s)")
for rel, needles in EXTRA.items():
    text = (packages / rel).read_text(encoding="utf-8")
    for needle in needles:
        at = text.find(needle)
        if at >= 0:
            record(rel, text, at, at + len(needle))
        else:
            print(f"  note: extra needle absent in {rel}: {needle!r}")

merged_by_file = {}
for rel in sorted(spans):
    if rel.endswith(".json"):
        continue  # the openapi projection is maintained separately
    if args.only is not None and rel not in args.only:
        continue
    lines = (packages / rel).read_text(encoding="utf-8").split("\n")
    merged = []
    for first, last in sorted(spans[rel]):
        if merged and first <= merged[-1][1] + 3:
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    merged_by_file[rel] = merged
    out = []
    for first, last in merged:
        out.append(f"// ── excerpt · packages/{rel} lines {first}–{last} · upstream {tag} {commit[:7]} ──")
        out.extend(lines[first - 1:last])
    dest = FIXTURE / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"  {rel}: {len(merged)} region(s), {sum(l - f + 1 for f, l in merged)} lines")

# H4's committed source bridge: tag/commit, exact selected inputs, excerpt ranges and hashes. Other fixture loci are
# intentionally outside this narrow manifest, which makes no claim that a pre-existing manifest was checked.
manifest = {
    "schema": "oc-upgrade-h4-source-fixture/v1",
    "upstream": {"tag": tag, "commit": commit, "clone": str(clone), "packages": "packages"},
    "selection": {
        "purpose": "H4 same-folder failed-connect route, registration, location query and handler",
        "command": f"python3 scripts/regen_upgrade_fixture.py {clone}",
        "generator": {"path": "scripts/regen_upgrade_fixture.py", "sha256": file_sha256(Path(__file__))},
        "checker": {"path": "scripts/oc_upgrade_checks.py", "sha256": file_sha256(worktree / "scripts/oc_upgrade_checks.py")},
    },
    "files": [],
}
for rel in H4_LOCI:
    source = packages / rel
    excerpt = FIXTURE / rel
    regions = merged_by_file.get(rel, [])
    manifest["files"].append({
        "path": rel,
        "source_sha256": file_sha256(source),
        "excerpt_path": str(excerpt.relative_to(worktree)),
        "excerpt_sha256": file_sha256(excerpt),
        "regions": [{"first_line": first, "last_line": last} for first, last in regions],
    })
(FIXTURE / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"  manifest.json: {len(H4_LOCI)} H4 source/excerpt hashes")
