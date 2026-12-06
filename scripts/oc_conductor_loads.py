"""`oc.sh conductor_loads` — the read-only material projections of contract [ap:1AJIEE] §5.2.

    oc.sh conductor_loads summary PROGRAM [--json] [--init-model-page HANDLE] [--running-relay] [--record [--base ID]]
    oc.sh conductor_loads chunk PROGRAM --context-file ABSOLUTE_JSON_PATH [--json]

``summary`` prints an adopted fresh base's §6.7 startup material: the selected profile's bodies, the generated card,
INIT's substitution and peeks, and (``--json``) the base inventory of exact witnesses. ``chunk`` prints §6.8's one
act chunk for the act context in the file — the same command for off, lane 2 and an unknown act (the generic page
form, decision mechanics and focused backstop). Both only read Workflowy and the checkout; neither starts work,
writes a program record, adopts a program, or loads the named resident-set addition. ``summary --record`` is the one
write: run by an adopted fresh base, it records the inventory it printed into that base (its own native session, or
``--base``) as U3's startup record in the engine store, where the fork lane reads it (contract §6.7). Exit 2 on
malformed use or a --record with no session to record for.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

import conductor_loads as loads

ROOT = Path(__file__).resolve().parents[1]
CLIENT = None   # () → an async Workflowy client (tests); default: oc_seal.SealClient
STORE = None    # () → the engine store for --record (tests); default: the engine's own Store.open()


def _client():
    if CLIENT is not None:
        return CLIENT()
    from oc_seal import SealClient
    return SealClient()


async def _material(program: str, extra: dict) -> dict:
    """The program's recorded pointers merged under ``extra``, with every selected source read whole."""
    manifest = loads.load_manifest()
    async with _client() as wf:
        context = {**await loads.program_pointers(program, wf), **extra}
        documents = await loads.read_documents(loads.material_handles(context, manifest), wf)
    return {**context, "sources": {**documents, **loads.read_files(context, manifest, ROOT)}}


# @beacon[
#   id=oc-conductor-loads@main,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The lane-2 material command (contract 1AJIEE §5.2): summary prints an adopted fresh base's §6.7 startup (profile bodies, generated card, INIT substitution and peeks; --json adds the base inventory; --record records it as that base's startup inventory, the one write) and chunk prints §6.8's one act chunk for an act-context file — the same command for off, lane 2 and an unknown act. Otherwise read-only: no start, program-record write, adoption or resident-set load; exit 2 on malformed use.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh conductor_loads", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="verb", required=True)
    summary = sub.add_parser("summary", help="An adopted fresh base's §6.7 startup material and inventory.")
    summary.add_argument("program")
    summary.add_argument("--json", action="store_true")
    summary.add_argument("--init-model-page", help="INIT's Your model rule's page for this base ([ap:P7G3HA] or "
                                                   "[ap:LBFTUM]); absent, the gap is named.")
    summary.add_argument("--running-relay", action="store_true",
                         help="A live relay target or an unresolved stopped series is present (§6.7's second profile).")
    summary.add_argument("--record", action="store_true", help="Record the printed inventory as this base's startup "
                                                                "inventory, where the fork lane reads it.")
    summary.add_argument("--base", help="The base's native session for --record (default: this process's own).")
    chunk = sub.add_parser("chunk", help="§6.8's act chunk for an act context (off, lane 2 and unknown alike).")
    chunk.add_argument("program")
    chunk.add_argument("--context-file", required=True, help="An absolute JSON path: act, wake, seats, facts, "
                                                             "on_return, original_job, current, retained witnesses.")
    chunk.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    manifest = loads.load_manifest()
    if args.verb == "summary":
        extra = {"live_relay": True} if args.running_relay else {}
        if args.init_model_page:
            extra["init_model_page"] = args.init_model_page
        context = asyncio.run(_material(args.program, extra))
        result = loads.startup_material(context, manifest)
        if args.record:
            base = args.base
            if not base:
                import oc_seat
                base = oc_seat.own_session_id()
            if not base:
                parser.error("--record needs the base's native session: run it in the Conductor's own turn, or --base")
            from engine.store import Store
            from engine.switchboard import conductor_forks
            store = STORE() if STORE is not None else Store.open()
            result["recorded"] = {"base": base, "record": conductor_forks.record_base_inventory(
                store, args.program, base, result["inventory"])}
        if args.json:
            print(json.dumps({key: result[key] for key in ("profile", "inventory", "peeks", "decisions", "unavailable",
                                                           "resolution", "text", "recorded") if key in result},
                             ensure_ascii=False, indent=2))
        else:
            print(result["text"])
            if "recorded" in result:
                print(f"Recorded as {result['recorded']['base']}'s startup inventory "
                      f"(engine record {result['recorded']['record']}).")
        return 0
    path = Path(args.context_file)
    if not path.is_absolute():
        parser.error("--context-file must be an absolute path")
    try:
        act = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.error(f"--context-file could not be read as JSON: {error}")
    if not isinstance(act, dict):
        parser.error("--context-file must hold one JSON object")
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
