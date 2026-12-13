"""The runtime mail worker CLI (W2-A §6.6 item 3): ``oc.sh mail_worker --runtime ‹runtime›``.

One bounded MailWorker pass over the engine store: the mailbox and docket schemas are ensured, the Door, Seats, Meta,
Docket and Mail are wired through their existing constructors — with the Desk delivery-validity predicate, the Desk
mirror and the Seats return mirror through runtime ``getattr`` (A1), so either companion may land first, and Mail's
fence is ``Docket.instruction_valid`` — and the worker drains due looks then eligible takes for one runtime. ``--json``
prints the pass summary as one object; otherwise one human-readable line.
"""
from __future__ import annotations

import argparse
import json
import sys

from engine import desk as engine_desk
from engine import meta as engine_meta
from engine.dk import Docket
from engine.door import Door
from engine.msg import Mail, MailWorker
from engine.msg.store import adapt_desk_valid
from engine.seats import Seats
from engine.seats import batch as seats_batch
from engine.seats import queue as seats_queue
from engine.store import Store


# @beacon[
#   id=oc-mail-worker@main,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=One-shot runtime Mail worker with the real Door, Seats, Meta, Docket and Desk mirrors, one bounded run_once pass and a JSON or one-line summary. The CLI boundary reports stale breaking-epoch builds with structured stale_build and exit 75; it never changes imported hosts' exception hooks.,
# ]
def main(argv=None) -> int:
    """Run one worker command behind the CLI-only stale-build boundary."""
    from engine.store import StaleBuildError
    try:
        return _main(argv)
    except StaleBuildError as error:
        if "--json" in (sys.argv[1:] if argv is None else argv):
            print(json.dumps({"ok": False, "error": {"code": "stale_build", "message": str(error)}}))
        else:
            print(str(error), file=sys.stderr)
        return 75


def _main(argv=None) -> int:
    """Wire Desk, outgoing return and ingress mirrors, then run one bounded runtime worker pass."""
    parser = argparse.ArgumentParser(prog="oc_mail_worker", description="Run one Engine Room mail worker pass.")
    parser.add_argument("--runtime", choices=("claude", "opencode", "antigravity"), required=True)
    parser.add_argument("--json", action="store_true", help="print the pass summary as JSON")
    args = parser.parse_args(argv)
    with Store.open() as store:
        Mail.ensure(store)
        Docket.ensure(store)
        door = Door(store)
        seats = Seats(store, door=door)
        meta_reader = engine_meta.Meta(store)
        docket = Docket(store, meta=meta_reader, seats=seats)
        mail = Mail(store, seats, meta=meta_reader, door=door,
                    desk_valid=adapt_desk_valid(store, getattr(engine_desk, "delivery_valid", None)),
                    instruction_valid=docket.instruction_valid,
                    desk_mirror=getattr(engine_desk, "mirror_mail", None),
                    return_mirror=getattr(seats_batch, "on_mail_returned", None),
                    seats_mirror=seats_queue.on_mail_settled)
        docket.mail = mail
        worker = MailWorker(store, args.runtime, door=door, mail=mail, clock=mail.clock)
        summary = worker.run_once()
    if args.json:
        print(json.dumps(summary, sort_keys=True))
    else:
        print(f"mail_worker {summary['runtime']}: looked {summary['looked']}, taken {summary['taken']}, "
              f"delivered {summary['delivered']}, refused {summary['refused']}, "
              f"uncertain {summary['uncertain']}, abandoned {summary['abandoned']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
