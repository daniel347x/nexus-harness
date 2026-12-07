"""U1 · the receipt capture readback goes through the real note reader.

The stand-in runtimes return a note directly, so no test ever crossed the
boundary where oc_view.Workflowy.read_note partitions node.read's text on
the first newline and keeps the presentation separator: the framed
read-back of a note N is "\\n" + N. A receipt starts with a code fence, so
the exact capture comparison rejected a good capture (the 2026-12-01
hand-over stopped on that false mismatch). This file runs the real reader
over a fake transport that answers node.read the way the daemon does, and
requires the capture comparison to see the bytes that were written.
"""
import asyncio
import importlib
import json

import oc_view
from test_conductor_bookkeeping_effects import journal_for, prepare
from test_conductor_bookkeeping_forms import ReadRuntime


def engine():
    return importlib.import_module("conductor_bookkeeping")


class DaemonReaderWorkflowy(oc_view.Workflowy):
    """The real read_note/read_note_text machinery over daemon-shaped replies.

    Only the generic tool call is faked; read_note itself -- the partition on
    the first newline that keeps the presentation separator -- runs for real.
    No bearer token and no connection: nothing but the reader path executes.
    """

    def __init__(self):
        self._lightweight = True
        self._client = None
        self._session_task = None
        self._invocation_capable = True
        self._call_lock = asyncio.Lock()
        self._reconnect_lock = asyncio.Lock()
        self._session_generation = 1
        self.calls = 0
        self._deadline = None
        self._abandoned = False
        self.parents = {}
        self.notes = {}

    async def call(self, family, verb, params=None, *, invocation_id=None):
        if invocation_id is not None:
            from workflowy_invocation import validate_invocation_id
            validate_invocation_id(invocation_id)
        self.calls += 1
        if (family, verb) == ("node", "read"):
            name, note = self.notes[params["node_handle"]]
            # node.read's text: the name line, one blank presentation line,
            # then the note's exact bytes.
            return f"{name}\n\n{note}"
        if (family, verb) == ("anchor", "point.capture"):
            target = f"[ap:NEW{len(self.notes) + 1}]"
            self.parents[target] = params["parent_handle"]
            self.notes[target] = (f"{target} {params['name']}", params["content"])
            return json.dumps({"success": True, "ap_id": target, "uuid": target})
        raise AssertionError(f"Unexpected tool call: {family}.{verb}")


def test_receipt_capture_through_the_real_note_reader(tmp_path):
    B = engine()
    journal = journal_for(prepare(ReadRuntime()), tmp_path)
    runtime = B.BookkeepingRuntime(DaemonReaderWorkflowy())
    wf = runtime.wf
    receipt = asyncio.run(B.publish_receipt(journal, runtime=runtime, create_only=True))
    content = journal.data["effects"]["receipt capture"]["params"]["content"]
    assert content.startswith("```"), "the receipt must start with a code fence"
    assert receipt in wf.notes
    # The real reader's framed read-back: the presentation separator stays.
    name, framed = asyncio.run(wf.read_note(receipt))
    assert name == f"{receipt} Conductor run · {journal.operation}"
    assert framed == "\n" + content
    # The comparison saw the bytes that were written, not the framed text.
    effect = journal.data["effects"]["receipt capture"]
    assert effect["status"] == "completed" and not effect.get("error")
    assert effect["readback"]["note_sha256"] == B._digest(content)
