#!/usr/bin/env python3
"""The allocator CLI dispatcher and the retained ``job:oc-allocator-loop`` keep pass (U6-P9).

Routes ``keep`` (bounded hold release, spike schedule transitions, and 90-day retention under
OS-attested ``job:oc-allocator-loop``), ``actuate steer``, ``telemetry``, and ``pin``/``never``/
``hold``/``set`` (delegated to ``oc_allocator_statements.main``). The deterministic look, solver,
pricing, replay, and cockpit machinery are deleted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

from allocator_providers import load_provider_data

# Exclusion rules read from the admitted build's provider table (design §11.3, U6-P15).
RULES = {rule: frozenset(families) for rule, families in load_provider_data()["rules"].items()}

_STATEMENT_VERBS = frozenset({"pin", "never", "hold", "set"})


def _noop_options(_parser: argparse.ArgumentParser) -> None:
    """Placeholder read-options hook for subcommand add_verb signatures."""


# @beacon[
#   id=oc-allocator@keep,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Run the attested job:oc-allocator-loop keep pass: verify OS cgroup-v2 attestation in-process via engine.identity.attested_unit, run bounded Allocator.reconcile_step(limit=50) and prune_step(limit=50) strictly over alloc's own rows, and on failure commit one notice to role:primary via attested own_failure (mail.send when supplied, else core I-5 engine.state.messages.send_message) before re-raising.,
# ]
def keep(*, store=None, mail=None, env=None, now=None) -> dict:
    """Run one bounded ``job:oc-allocator-loop`` keep pass over ``alloc``'s own rows only."""
    from engine import identity as engine_identity
    from engine.alloc.store import Allocator
    from engine.state import messages as state_messages
    from engine.store import Store

    kind, bare_unit = engine_identity.attested_unit(environ=env)
    if (kind, bare_unit) != ("job", "oc-allocator-loop"):
        raise PermissionError(
            f"oc.sh allocator keep requires attested job:oc-allocator-loop, got {kind}:{bare_unit}"
        )

    owns_store = store is None
    active_store = Store.open() if owns_store else store
    try:
        alloc = Allocator(active_store)
        try:
            reconciled = alloc.reconcile_step(now=now, limit=50)
            pruned = alloc.prune_step(now=now, limit=50)
        except Exception as error:
            at = time.time() if now is None else float(now)
            body = f"oc-allocator-loop keep failed: {type(error).__name__}: {error}"
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
            notice_key = f"allocator-keep-failed:{int(at)}:{digest}"
            if mail is not None:
                mail.send(
                    kind="notice",
                    to="role:primary",
                    key=notice_key,
                    body=body,
                    attested_actor=True,
                    act="own_failure",
                    env=env,
                    now=at,
                )
            else:
                with active_store.write("state") as tx:
                    state_messages.send_message(
                        tx,
                        kind="notice",
                        to="role:primary",
                        key=notice_key,
                        body=body,
                        attested_actor=True,
                        act="own_failure",
                        env=env,
                        now=at,
                    )
            raise
        return {
            "ok": True,
            "reconciled": reconciled,
            "pruned": {
                "cursor": pruned.cursor,
                "deleted": pruned.deleted,
                "examined": pruned.examined,
                "exhausted": pruned.exhausted,
            },
        }
    finally:
        if owns_store:
            active_store.close()


def _keep_command(_args: argparse.Namespace) -> int:
    try:
        summary = keep()
    except Exception as error:  # noqa: BLE001 — failure already committed to role:primary when past attestation
        print(f"oc.sh allocator keep: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


# @beacon[
#   id=oc-allocator@main,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Clean allocator CLI dispatcher supporting only keep (job:oc-allocator-loop), actuate steer, lazy telemetry, and lazy delegation of pin/never/hold/set to oc_allocator_statements.main; all look, solver, pricing, replay, cockpit, and deleted programs verbs are removed.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Dispatch the surviving allocator CLI verbs."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in _STATEMENT_VERBS:
        import oc_allocator_statements

        return oc_allocator_statements.main(argv)

    parser = argparse.ArgumentParser(
        prog="oc.sh allocator",
        description="Allocator keep job, steer actuation, telemetry, and statement verbs.",
    )
    verbs = parser.add_subparsers(dest="verb", required=True)

    keep_parser = verbs.add_parser(
        "keep",
        help="run the attested job:oc-allocator-loop bounded hold release, spike transitions, and 90-day retention",
    )
    keep_parser.set_defaults(handler=_keep_command)

    import allocator_actuation
    allocator_actuation.add_verb(verbs, _noop_options)

    if argv and argv[0] == "telemetry":
        import allocator_telemetry
        allocator_telemetry.add_verb(verbs, _noop_options)
    else:
        verbs.add_parser("telemetry", add_help=False, help="read-only allocator telemetry figures")

    for verb, help_text in (
        ("pin", "keep one program ladder or role on its cast"),
        ("never", "remove a seat from a ladder, group, or role"),
        ("hold", "fix one program's lines, or lift the hold with off"),
        ("set", "change one program's class or care"),
    ):
        verbs.add_parser(verb, add_help=False, help=help_text)

    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
