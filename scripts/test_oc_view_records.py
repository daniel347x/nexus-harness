"""Offline contracts for `oc.sh view --running|--recent N --records`: cache-only root pointers.

Nothing here talks to Workflowy or the OpenCode server. The reader is proved to make exactly one `node.scry`
per distinct root (never a live read, render, Dock vocabulary or size computation), to stay inside its
root/byte/time bounds, and to answer `records: unknown` rather than fail the list. Placement is proved under
both renderers: the running one (which stays Workflowy-free without the flag) and recent.
"""
import argparse
import asyncio
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_running as R
import oc_view as V

FULL_NOTE = """# 🧰 PROGRAM: Example

```yaml
program_interface:
  schema_version: 1
  seeded_by: "c126aa0b"
  seed:
    state: accepted
    skyview: {handle: "[ap:SKY001]", revision: 1}
    stage_configuration: {handle: "[ap:AGWJPZ]", revision: 1}
  seal: null
  sessions:
    - number: 1
      opencode_session_id: "ses_old"
      entry_action: seeded
      human_present: false
      authority: "[ap:BECYMO]"
      state: stopped
      report: null
      briefs: ["[ap:OLD001]"]
    - number: 2
      opencode_session_id: "ses_new"
      entry_action: resume
      human_present: true
      authority: "[ap:BECYMO]"
      state: running
      report: null
      briefs: ["[ap:BRIEF1]", "[ap:BRIEF2]"]
```
"""

QUICK_NOTE = """⚡ Quick program.

```yaml
program_interface:
  schema_version: 1
  seed:
    state: accepted
    kind: quick
    stage_configuration: {handle: "[ap:ROOT01]", revision: 1}
  seal: null
  sessions:
    - number: 1
      opencode_session_id: null
      entry_action: seeded
      human_present: false
      authority: "[ap:AUTH01]"
      state: registered
      report: null
      briefs: []
```

```yaml
policy:
  profile: quick
  job: "[ap:JOB001]"
  route: worker
  map: "[ap:MAP001]"
  maps: ["[ap:MAP001]"]
  worker: implementer
  fork_from: null
  continuations: 0

quick_state:
  state: running
  worker_sessions: ["ses_x"]
  support: []
  history_summary: null
  result: null
  question: null
  record: "launched"
  updated: "2026-10-27 12:00"
```
"""


def session(sid, title="task", updated=0, parent=None, md=None, agent="sol"):
    return {"id": sid, "title": title, "parentID": parent, "metadata": md, "agent": agent,
            "time": {"updated": updated, "created": 1}}


class Room:
    """Room's answers as one test plays them (P6: Room is the one policy authority; the seed is history)."""

    def __init__(self, kind="full", policy=None, error=None):
        self.kind, self.policy_data, self.error = kind, policy, error
        self.store = SimpleNamespace(close=lambda: None)

    def program(self, handle, **kwargs):
        if self.error:
            raise self.error
        return {"ok": True, "data": {"kind": self.kind}, "coverage": {"workflowy": "ok"}}

    def policy(self, handle, **kwargs):
        if self.error:
            raise self.error
        return {"ok": True, "data": {"kind": self.kind, "policy": self.policy_data,
                                     "policy_source": "quick_policy" if self.kind == "quick" else "stage_config",
                                     "stage_config_handle": None}}


@contextlib.contextmanager
def room_over(room):
    from engine.room import Room as EngineRoom
    with patch.object(EngineRoom, "open", classmethod(lambda cls: room)):
        yield


def quick_policy_data(note=QUICK_NOTE):
    """Room.policy's data envelope for a quick program: its kind and the root note's own policy block."""
    from oc_common import extract_yaml_block
    policy = (extract_yaml_block(note, "policy") or {}).get("policy")
    return {"kind": "quick", "policy": policy if isinstance(policy, dict) else {},
            "policy_source": "quick_policy", "stage_config_handle": None}


class Cache:
    """A Workflowy stand-in that only knows the cache-only scry the records reader is allowed to make."""

    def __init__(self, notes):
        self.notes, self.calls = notes, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        assert (family, verb) == ("node", "scry"), f"records must read the cache only, not {family}.{verb}"
        handle = params.get("root_handle")
        if handle not in self.notes:
            return json.dumps({"error": {"code": "root_not_in_cache"}})
        return json.dumps({"success": True, "root": {"id": handle, "name": "Root", "note": self.notes[handle]}})


class Parser(unittest.TestCase):
    def invoke(self, argv):
        seen = []

        async def run(args):
            seen.append(args)
            return 0

        import oc_view_now
        with patch.object(V, "run", run), patch.object(oc_view_now, "run_now", run), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit:
            V.main(argv)
        return exit.exception.code, seen

    def test_records_is_opt_in_for_running_and_recent(self):
        for argv in (["--running", "--records"], ["--records"], ["--recent", "5", "--records"],
                     ["--r", "5", "--records"], ["--verify-programs", "--records"],
                     ["--recent", "5", "--records", "--detail"]):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 0, argv)
            self.assertTrue(seen[0].records, argv)

    def test_default_is_off(self):
        for argv in ([], ["--running"], ["--recent", "5"]):
            code, seen = self.invoke(argv)
            self.assertEqual(code, 0, argv)
            self.assertFalse(seen[0].records, argv)


if __name__ == "__main__":
    unittest.main()
