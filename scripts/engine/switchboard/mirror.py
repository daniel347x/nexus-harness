"""The mirror node (spec [ap:VXED27] §17, P6): one ``📟 Switchboard · ‹CORE›`` node per program, a child of its root,
created at the program's first live commitment or delivered watch, and written only when its armed set changes or an
action is done. Two parts: *Armed now* (rewritten from ``sb_commitments`` and the program's delivered watches) and
*Done* (one line per ``action.done``, never a would-have record). One writer, so it never contends with the root
note's writers (the registry, ``quick_state``).

What a caller learns: ``write(store, program, door=, now=) → what it wrote or None``. ``door`` is the capture door:
``create(parent, name, note) → node id`` and ``rewrite(node, note)``; production: ``WorkflowyDoor`` (the daemon's
capture and exact-note edit, the doors the relay already uses).
"""
from __future__ import annotations

import hashlib
import json
import time

from ..store import Store
from . import commitments

SCHEMA_NAME = "sb.mirror"
SCHEMA = (
    ("CREATE TABLE sb_mirror(program TEXT PRIMARY KEY, node TEXT, armed_fingerprint TEXT, "
     "done_through INTEGER NOT NULL DEFAULT 0)",),
)
TITLE = "📟 Switchboard · {core}"


def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def _hhmm(at) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(at)) + " UTC"


def armed_lines(store: Store, program: str, watches: list[dict]) -> list[str]:
    lines = [f"- {c['label']} · {c['state']} · {c['rule']}: start [ap:{c['socket']}] on {c.get('agent') or '?'} when "
             f"{c.get('after') or 'its watch'} lands clear · made by {c.get('made_by') or '?'} at {_hhmm(c['made_at'])}"
             for c in commitments.live(store, program)]
    lines += [f"- watch {w['id']} · {w.get('target')} for {w.get('owner')} · opened {_hhmm(w['opened_at'])}"
              for w in watches]
    return lines


def done_lines(store: Store, program: str) -> tuple[list[str], int]:
    rows = [e for e in store.events(kinds=["action.done"], program=program) if not e.get("would")]
    return ([f"- {_hhmm(e['at'])} {e.get('action')} {e.get('state')}: {e.get('subject')}"
             + (f" ({(e.get('evidence') or {}).get('why') or ''})" if (e.get('evidence') or {}).get('why') else "")
             for e in rows], max((e["id"] for e in rows), default=0))


def render(armed: list[str], done: list[str]) -> str:
    return ("## Armed now\n\n" + ("\n".join(armed) or "- nothing armed") + "\n\n## Done\n\n"
            + ("\n".join(done) or "- nothing done yet") + "\n")


# @beacon[
#   id=engine-sb@mirror_write,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The mirror node's one writer (spec VXED27 §17, P6): for one program, creates its 📟 Switchboard · CORE node at the first live commitment or delivered watch and rewrites its two parts (Armed now from sb_commitments and the delivered watches; Done from the journal's action.done, never a would-have) only when the armed set's fingerprint changed or a new action is done; the capture door is injected (a fake in tests).,
# ]
def write(store: Store, program: str, *, door, watches: list[dict] = (), now: float | None = None) -> str | None:
    ensure(store)
    armed = armed_lines(store, program, list(watches))
    done, through = done_lines(store, program)
    fingerprint = hashlib.sha256(json.dumps(armed).encode("utf-8")).hexdigest()
    row = store.read("SELECT * FROM sb_mirror WHERE program=?", (program,))
    row = dict(row[0]) if row else {}
    if not row.get("node") and not armed:
        return None                                   # created only at the first armed commitment or watch
    if row.get("armed_fingerprint") == fingerprint and int(row.get("done_through") or 0) >= through:
        return None
    note = render(armed, done)
    node = row.get("node")
    if node:
        door.rewrite(node, note)
    else:
        node = door.create(program, TITLE.format(core=commitments.core(program)), note)
    with store.write("sb") as tx:
        tx.execute("INSERT INTO sb_mirror(program, node, armed_fingerprint, done_through) VALUES (?,?,?,?) "
                   "ON CONFLICT(program) DO UPDATE SET node=excluded.node, armed_fingerprint=excluded.armed_fingerprint,"
                   " done_through=excluded.done_through", (program, node, fingerprint, through))
    return f"{program}: 📟 mirror written ({len(armed)} armed, {len(done)} done)"


class WorkflowyDoor:
    """The production capture door: the daemon's ``anchor point.capture`` under the program root, then exact
    note rewrites (``node.edit``), through the inbox's Workflowy client."""

    def _call(self, family: str, verb: str, params: dict):
        import asyncio
        from oc_common import WorkflowyHTTP

        async def go():
            async with WorkflowyHTTP() as wf:
                return await wf.call(family, verb, params)
        return asyncio.run(asyncio.wait_for(go(), 90))

    def create(self, parent: str, name: str, note: str) -> str:
        reply = json.loads(self._call("anchor", "point.capture", {"parent_handle": parent, "name": name,
                                                                    "content": note, "ap_id": "auto",
                                                                    "record_kind": "log"}))
        ids = ((reply.get("detail") or reply).get("root_node_ids") or [None])
        if not ids[0]:
            raise RuntimeError(f"the mirror node was not created under {parent}: {str(reply)[:200]}")
        return ids[0]

    def rewrite(self, node: str, note: str) -> None:
        self._call("node", "edit", {"node_handle": node, "note": note, "diff": "none"})
