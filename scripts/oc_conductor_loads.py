"""`oc.sh conductor_loads` — the read-only material projections of contract [ap:1AJIEE] §5.2.

    oc.sh conductor_loads summary PROGRAM [--context-file ABSOLUTE_JSON_PATH]
                                          [--part N --material-sha256 DIGEST] [--json]
                                          [--init-model-page HANDLE] [--running-relay]
    oc.sh conductor_loads chunk PROGRAM --context-file ABSOLUTE_JSON_PATH [--json]

``summary`` prints a Conductor's §6.7 startup material from explicit CLI/file inputs: the selected profile's bodies,
the generated card, INIT's substitution and peeks, and (``--json``) the base inventory of exact witnesses. It prints
the material in parts that each arrive whole in one inline tool result (``conductor_loads.startup_parts``: Claude
Code's 30,000 characters, the OpenCode guard's 51,200 bytes): ``--part N`` (default 1) prints part N, and every part
but the last ends with the exact command for the next, carrying the full digest of part 1's disk snapshot. Later parts
read that snapshot, not Workflowy; a missing snapshot exits 2 and names --part 1. The total is never capped.
``chunk`` prints §6.8's one act chunk for the act context in the file — the same command for off, lane 2 and an unknown
act (the generic page form, decision mechanics and focused backstop). Apart from the local startup snapshot under
``CACHE_DIR``, both commands only read Workflowy and the checkout from explicit arguments; neither starts work, scrapes
baton/policy/tenure state, writes an engine store or program record, adopts a program, or loads the resident-set
addition. Exit 2 on malformed use (including a part this material does not have).
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import shlex
import sys
import tempfile

import conductor_loads as loads

ROOT = Path(__file__).resolve().parents[1]
OC_SH = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
"""The launcher a part's next command names (INIT's own spelling), never a checkout this process happens to run from."""
CLIENT = None   # () → an async Workflowy client (tests); default: oc_seal.SealClient
CACHE_DIR = Path.home() / ".local" / "state" / "opencode-companion" / "conductor-loads"
"""Part 1's assembled startup snapshots, keyed by their full material_sha256; never repository files."""


def _client():
    if CLIENT is not None:
        return CLIENT()
    from oc_seal import SealClient
    return SealClient()


def _load_context_file(parser: argparse.ArgumentParser, raw_path: str) -> dict:
    path = Path(raw_path)
    if not path.is_absolute():
        parser.error("--context-file must be an absolute path")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.error(f"--context-file could not be read as JSON: {error}")
    if not isinstance(data, dict):
        parser.error("--context-file must hold one JSON object")
    return data


async def _material(program: str, extra: dict) -> dict:
    """Build context strictly from explicit arguments and read every selected source whole."""
    manifest = loads.load_manifest()
    context = {"program": program, "program_root": program, **extra}
    async with _client() as wf:
        documents = await loads.read_documents(loads.material_handles(context, manifest), wf)
    return {**context, "sources": {**documents, **loads.read_files(context, manifest, ROOT)}}


def _next_command(args, number: int, digest: str) -> str:
    """The exact command for part ``number`` of part 1's snapshot, with its full digest and this call's selections."""
    words = [OC_SH, "conductor_loads", "summary", shlex.quote(args.program)]
    if args.init_model_page:
        words += ["--init-model-page", shlex.quote(args.init_model_page)]
    if args.running_relay:
        words.append("--running-relay")
    if args.json:
        words.append("--json")
    return " ".join(words + ["--material-sha256", digest, "--part", str(number)])


# @beacon[
#   id=oc-conductor-loads@main,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read-only material CLI (contract 1AJIEE §5.2): summary snapshots part 1's assembled §6.7 startup from explicit CLI/file context to disk under its full material digest; each next-part command carries that key so later parts read the snapshot without Workflowy, or exit 2 naming --part 1 if missing. Chunk reads live §6.8 act material from --context-file. Prints parts cleanly and records nothing (zero Switchboard/engine writes, zero baton/policy/tenure scrapes); malformed use exits 2.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh conductor_loads", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="verb", required=True)
    summary = sub.add_parser("summary", help="Print §6.7 startup material and inventory from explicit inputs.")
    summary.add_argument("program")
    summary.add_argument("--context-file", help="Optional absolute JSON path with explicit program pointers "
                                                "(policy_source, state_source, policy, purpose_sources, "
                                                "registry_row, decision_inputs, bindings).")
    summary.add_argument("--json", action="store_true")
    summary.add_argument("--init-model-page", help="INIT's Your model rule's page for this base ([ap:P7G3HA] or "
                                                   "[ap:LBFTUM]); absent, the gap is named.")
    summary.add_argument("--running-relay", action="store_true",
                         help="A live relay target or an unresolved stopped series is present (§6.7's second profile).")
    summary.add_argument("--part", type=int, default=1, help="Which part of the startup material to print (default 1); "
                                                             "each part arrives whole in one inline tool result and "
                                                             "every part but the last names the next.")
    summary.add_argument("--material-sha256", help="Part 1's snapshot key, carried by its next-part command.")
    chunk = sub.add_parser("chunk", help="§6.8's act chunk for an act context (off, lane 2 and unknown alike).")
    chunk.add_argument("program")
    chunk.add_argument("--context-file", required=True, help="An absolute JSON path: act, wake, seats, facts, "
                                                             "on_return, original_job, current, retained witnesses.")
    chunk.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    manifest = loads.load_manifest()
    if args.verb == "summary":
        extra = _load_context_file(parser, args.context_file) if args.context_file else {}
        if args.running_relay:
            extra["live_relay"] = True
        if args.init_model_page:
            extra["init_model_page"] = args.init_model_page
        if args.part == 1:
            context = asyncio.run(_material(args.program, extra))
            result = loads.startup_material(context, manifest)
        else:
            if not args.material_sha256:
                parser.error("a later part needs part 1's snapshot key; start at --part 1")
            try:
                result = json.loads((CACHE_DIR / f"{args.material_sha256}.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                parser.error(f"startup snapshot is unavailable: {error}; start at --part 1")
            # JSON arrays become the original hashable source-line owners again for printed_inventory's coverage.
            result["segments"] = [(text, (tuple(owner[0]), owner[1]) if owner is not None else None)
                                  for text, owner in result["segments"]]
        layout = loads.startup_parts(result)
        count, number = layout["count"], args.part
        if not 1 <= number <= count:
            parser.error(f"--part {number}: this startup material has {count} part(s) now; start at --part 1")
        if number == 1:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=CACHE_DIR) as staging:
                snapshot = Path(staging) / "material.json"
                snapshot.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
                snapshot.replace(CACHE_DIR / f"{layout['material_sha256']}.json")
        part = layout["parts"][number - 1]
        follow = _next_command(args, number + 1, layout["material_sha256"]) if number < count else None
        footer = (f"➡️ Part {number} of {count} ends here; the startup material continues. Run next: `{follow}`"
                  if follow else f"✅ Part {number} of {count}: the startup material is complete.")
        text = f"{part['header']}\n{part['body']}" + ("" if part["body"].endswith("\n") else "\n") + footer
        if args.json:
            print(json.dumps({**{key: result[key] for key in ("profile", "inventory", "peeks", "decisions",
                                                              "unavailable", "resolution") if key in result},
                              "text": text, "part": {"number": number, "of": count, "next": follow,
                                                     "material_sha256": layout["material_sha256"]}},
                             ensure_ascii=False, indent=2))
        else:
            print(text, flush=True)
        return 0
    act = _load_context_file(parser, args.context_file)
    retained = [w for w in act.pop("retained", []) or [] if isinstance(w, str)]
    context = asyncio.run(_material(args.program, act))
    result = loads.select_chunk(context, manifest, retained)
    text = loads.chunk_text(result, manifest, retained)
    if args.json:
        print(json.dumps({"matched_rules": result["matched_rules"], "missing_specialization":
                          result["missing_specialization"], "delivery": result["delivery"],
                          "unavailable": result["unavailable"], "focused_backstop": result["focused_backstop"],
                          "resolution": result["resolution"], "text": text}, ensure_ascii=False, indent=2))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
