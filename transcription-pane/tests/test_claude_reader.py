"""Shared Claude transcript fixture record builders imported by test_claude_api.py and test_claude_subagents.py.

Pre-D2 scanning ClaudeReader([root]) unit tests (70) retired per [ap:S864VJ] §6 row 1; live coverage lives in
scripts/test_claude_records.py, test_claude_records_tail.py, test_claude_facade_reader_api.py, test_claude_api.py,
and test_claude_live.py.
"""
import unittest
import uuid

SESSION = "00000000-0000-4000-8000-000000000001"


def uid(n):
    return str(uuid.UUID(int=n))


def record(n, parent=None, kind="user", content="hello", **extra):
    return {"sessionId": SESSION, "uuid": uid(n), "parentUuid": uid(parent) if parent else None,
            "type": kind, "version": "synthetic-v1", "isSidechain": False, "cwd": "/fixture",
            "origin": {"kind": "human"}, "message": {"role": kind, "content": content}, **extra}


def saturation_records(count=400):
    """Audit2's unscaled ~5.7MiB / 400-call descriptor-heavy history."""
    return [record(n, n-1 if n > 1 else None, "assistant", [{"type": "tool_use", "id": "call-"+str(n),
        "name": "mcp__workflowy__anchor", "input": {"verb": "point.capture",
        "params": {"field"+str(k): "x"*129 for k in range(100)}}}]) for n in range(1, count+1)]


class FixtureBuilderTests(unittest.TestCase):
    def test_shared_record_and_saturation_fixture_builders_are_well_formed(self):
        first = record(1)
        self.assertEqual(first["sessionId"], SESSION)
        self.assertEqual(first["uuid"], uid(1))
        self.assertIsNone(first["parentUuid"])
        batch = saturation_records(count=2)
        self.assertEqual(len(batch), 2)
        self.assertEqual(batch[1]["parentUuid"], uid(1))


if __name__ == "__main__":
    unittest.main()
