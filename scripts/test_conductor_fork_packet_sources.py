"""U2U3-L9 (Ledger [ap:YCL6KX], bundle [ap:9R766X]; contract [ap:1AJIEE] §6.4 items 2–3 and its required-source rule):
a fork packet carries each return's current Result or Continuation — never the preserved authoring prompt — with the
output's report-detail children in source order under their own handles and source witnesses, and a required return
or baton that cannot be obtained hands the owned return back to the base instead of launching an apparently complete
packet with a gap inside it.

The fixture is test_switchboard_conductor_forks' (real store, U2 dispatcher, action child, U1 parser and Door). A
Workflowy client here is a fake ``anchor.point.read``/``children`` boundary, so the packet's own source readers are
exercised: ``conductor_loads.point_document`` with its ``modified`` revision witness, ``oc_view.Workflowy.children``'
direct-children inventory, and ``oc_landing.read_landing``'s current boundary.
"""
from __future__ import annotations

import hashlib

from engine.switchboard import return_actions
from test_switchboard_conductor_forks import P, env, fork_rows, qualify, run_child  # noqa: F401

MODIFIED = 1765000123
PROMPT = ("CONDUCTOR DISPATCH · the preserved authoring prompt\n"
          "Read this whole prompt before you act; it is the instruction, not the result.\n")


def point_read(handle: str, note: str) -> str:
    """One ``anchor.point.read`` reply: its metadata header, a blank line, then the exact note."""
    return (f"[name: not editable] {handle} · a fixture node\n"
            f"▸0 children · desc:0 · self:1B · tree:1B\n"
            f"created 1765000000 · modified {MODIFIED}\n"
            f"path: [ap:PROG] · the fixture\n"
            f"\n{note}")


class PacketWorkflowy:
    """The packet's Workflowy boundary: whole notes by ``anchor.point.read`` and direct children in source order."""

    def __init__(self, notes: dict, children: dict):
        self.notes, self.children_of, self.calls = notes, children, []

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        assert (family, verb) == ("anchor", "point.read")
        handle = params["node_handle"]
        return point_read(handle, self.notes.get(handle, ""))

    async def children(self, handle):
        self.calls.append(("children", handle))
        return [{"uuid": child["uuid"], "name": f"{child['handle']} {child['title']}"}
                for child in self.children_of.get(handle, [])]


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- §6.4 item 2: the current output and its details

def test_packet_carries_the_current_report_and_its_report_details(env, monkeypatch):
    F = env.F
    _, rid = qualify(env, "ses_l9")
    row, = fork_rows(env)
    socket = row["evidence"]["context"]["target"]["socket"]
    note = PROMPT + "## Result\nThe leg of ses_l9 landed.\nA second report line.\n"
    env.notes[socket] = note
    env.children[socket] = [{"uuid": "11111111-2222-4333-8444-555555555555", "handle": "[ap:DET01]",
                             "title": "Report details"},
                            {"uuid": "22222222-3333-4444-8555-666666666666", "handle": "[ap:DET02]",
                             "title": "The second detail"}]
    env.notes["[ap:DET01]"] = "first detail 漢字\nsecond line of it\n"
    env.notes["[ap:DET02]"] = "second detail\n"
    monkeypatch.setattr(F, "CHILDREN", None, raising=False)          # the client's own children reader
    monkeypatch.setattr(F, "WORKFLOWY", PacketWorkflowy(env.notes, env.children))

    run_child(env, row["id"])
    packet = env.native.launched[-1]["packet"]

    # the preserved instruction is never passed off as new output; the current Result is
    assert "CONDUCTOR DISPATCH" not in packet and "preserved authoring prompt" not in packet
    assert "## Result\nThe leg of ses_l9 landed.\nA second report line." in packet

    # its report-detail children, in source order, each under its own handle and witness line
    s1, s2 = packet.index("[ap:DET01]"), packet.index("[ap:DET02]")
    assert "first detail 漢字" in packet and "second detail" in packet and s1 < s2
    assert f"### [ap:DET01] · report detail · Report details · lines 1–2 · sha256 {sha('first detail 漢字\nsecond line of it\n')} · revision {MODIFIED}" in packet
    assert f"### [ap:DET02] · report detail · The second detail · lines 1–1 · sha256 {sha('second detail\n')} · revision {MODIFIED}" in packet

    # the output's own boundary and witnesses: handle, current Result, its lines, digest and revision
    assert f"### {socket} · return 1 · current Result · lines 3–5 · sha256 {sha(note)} · revision {MODIFIED}" in packet
    witness = return_actions._row(env.store, row["id"], by_id=True)["evidence"]["packet_witness"]
    assert [w["source"] for w in witness["returns"]] == [socket]
    assert witness["returns"][0]["start_line"] == 3 and witness["returns"][0]["end_line"] == 5
    assert witness["returns"][0]["source_digest"] == sha(note)
    assert [w["source"] for w in witness["report_details"]] == ["[ap:DET01]", "[ap:DET02]"]
    assert [w["start_line"] for w in witness["report_details"]] == [1, 1]
    assert [w["revision_or_modified"] for w in witness["report_details"]] == [MODIFIED, MODIFIED]


def test_a_continuation_is_the_current_report(env, monkeypatch):
    """The boundary reader's other current report: work resumed after an earlier Result is the Continuation."""
    F = env.F
    _, _ = qualify(env, "ses_cont")
    row, = fork_rows(env)
    socket = row["evidence"]["context"]["target"]["socket"]
    env.notes[socket] = (PROMPT + "## Result\nThe first leg landed.\n## Continuation\nResumed for the follow-up leg.\n")
    monkeypatch.setattr(F, "CHILDREN", lambda handle: [])
    run_child(env, row["id"])
    packet = env.native.launched[-1]["packet"]
    assert "## Continuation\nResumed for the follow-up leg." in packet
    assert "The first leg landed." not in packet                 # an earlier report is history, not the return
    assert "CONDUCTOR DISPATCH" not in packet


def test_every_contexts_output_travels_in_order_and_once(env, monkeypatch):
    """An action carrying one context per return (a transferred manual self-call, U2U3-L8) reads each output in
    that order, deduplicating an output node two returns share; the first context still supplies the material."""
    F = env.F
    _, rid = qualify(env, "ses_two")
    row, = fork_rows(env)
    first = row["evidence"]["context"]
    env.notes[first["target"]["socket"]] = "## Result\nThe first return's leg landed.\n"
    env.notes["[ap:OUTSECOND]"] = "## Result\nThe second return's leg landed.\n"
    second = {"target": {"socket": "[ap:OUTSECOND]"}, "page": first.get("page")}
    third = {"target": {"socket": "[ap:OUTSECOND]"}, "page": first.get("page")}     # the same output again
    row = return_actions._row(env.store, row["id"], by_id=True)
    F._merge(env.store, row["id"], contexts=[first, second, third],
             returns=[*row["evidence"]["returns"], {"watch": row["evidence"]["returns"][0]["watch"],
                                                    "return_id": "ret-second"},
                      {"watch": row["evidence"]["returns"][0]["watch"], "return_id": "ret-third"}])
    monkeypatch.setattr(F, "CHILDREN", lambda handle: [])
    run_child(env, row["id"])
    packet = env.native.launched[-1]["packet"]
    assert packet.index("The first return's leg landed.") < packet.index("The second return's leg landed.")
    assert packet.count("The second return's leg landed.") == 1
    assert "### [ap:OUTSECOND] · return 2+3 · current Result" in packet
    assert "Build the parser, then stop." in packet             # the previous job read from the context's page
    assert packet.count("Build the parser, then stop.") == 1    # one page read once


# ---------------------------------------------------------------- the required-source rule

def test_an_output_without_a_current_report_hands_the_return_back(env, monkeypatch):
    """A note that is only its preserved prompt has no current Result/Continuation: the packet cannot carry it, so
    the owned action hands the return to the base — it never launches with the prompt passed off as output."""
    F = env.F
    _, rid = qualify(env, "ses_gap")
    row, = fork_rows(env)
    env.notes[row["evidence"]["context"]["target"]["socket"]] = PROMPT
    monkeypatch.setattr(F, "CHILDREN", lambda handle: [])
    run_child(env, row["id"])

    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and done["evidence"]["phase"] == "handed_back"
    assert env.native.launched == []                                  # no packet, no fork
    assert "no current Result" in done["evidence"]["transfer"]["why"]
    assert [s for s, _ in env.adapter.sent] == ["cc-conductor"]       # the base has it back, once
    assert "no current Result" in env.adapter.sent[0][1]
    value = _episode(env, rid)["observation"]["value"]
    assert value["handler"] == "Conductor" and value["return_id"] == rid


def test_an_unreadable_output_hands_the_return_back(env, monkeypatch):
    F = env.F
    qualify(env, "ses_blank")
    row, = fork_rows(env)
    env.notes[row["evidence"]["context"]["target"]["socket"]] = ""
    monkeypatch.setattr(F, "CHILDREN", lambda handle: [])
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and env.native.launched == []
    assert "could not be read" in done["evidence"]["transfer"]["why"]


def test_an_unobtainable_baton_hands_the_return_back(env, monkeypatch):
    """The baton is a required source too: with no recorded state note the action goes back to the base."""
    F = env.F

    def no_state(program):
        raise RuntimeError("the state note is unreadable")
    monkeypatch.setattr(F, "STATE_READER", no_state)
    qualify(env, "ses_baton")
    row, = fork_rows(env)
    monkeypatch.setattr(F, "CHILDREN", lambda handle: [])
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and env.native.launched == []
    assert "baton" in done["evidence"]["transfer"]["why"] and "state note is unreadable" in \
        done["evidence"]["transfer"]["why"]
    assert [s for s, _ in env.adapter.sent] == ["cc-conductor"]


def test_a_material_whose_baton_was_not_read_hands_the_return_back(env, monkeypatch):
    """The material path's own baton rule: packet_material naming no baton is a required source missing."""
    F = env.F
    qualify(env, "ses_material")
    row, = fork_rows(env)
    monkeypatch.setattr(F, "CHILDREN", lambda handle: [])
    monkeypatch.setattr(F, "MATERIAL", lambda program, act: {**act, "sources": {}})
    monkeypatch.setattr(F, "STATE_READER", lambda program: None)
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and env.native.launched == []
    assert "baton" in done["evidence"]["transfer"]["why"]
    assert [s for s, _ in env.adapter.sent] == ["cc-conductor"]


def test_missing_material_baton_uses_the_existing_whole_state_reader_when_obtainable(env, monkeypatch):
    """A missing material projection is not a new launch refusal when U1 can supply the full required baton."""
    qualify(env, "ses_baton_fallback")
    row, = fork_rows(env)
    monkeypatch.setattr(env.F, "MATERIAL", lambda program, act: {**act, "sources": {}})
    run_child(env, row["id"])
    assert env.native.launched
    assert env.notes["[ap:STATE]"] in env.native.launched[-1]["packet"]


def test_an_unreadable_report_detail_child_is_not_silently_rendered_as_empty(env, monkeypatch):
    qualify(env, "ses_missing_detail")
    row, = fork_rows(env)
    socket = row["evidence"]["context"]["target"]["socket"]
    env.children[socket] = [{"handle": "[ap:UNREAD]", "title": "Unobtainable report detail"}]

    def read(handle):
        if handle == "[ap:UNREAD]":
            raise OSError("the report detail cannot be read")
        return env.notes.get(handle, "")

    monkeypatch.setattr("engine.switchboard.return_lanes.NOTE_READER", read)
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert not env.native.launched and done["state"] == "failed"
    assert "[ap:UNREAD]" in done["evidence"]["transfer"]["why"]


def test_an_unlistable_report_detail_inventory_hands_the_return_back(env, monkeypatch):
    """A node whose children cannot be listed has report detail the packet cannot obtain: no silent empty list."""
    F = env.F
    qualify(env, "ses_children")
    row, = fork_rows(env)

    def no_children(handle):
        raise RuntimeError("the child inventory is unreadable")
    monkeypatch.setattr(F, "CHILDREN", no_children, raising=False)
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and env.native.launched == []
    assert "report-detail" in done["evidence"]["transfer"]["why"]
    assert [s for s, _ in env.adapter.sent] == ["cc-conductor"]


def _episode(env, return_id):
    from engine.switchboard import return_lanes, watches
    for r in env.store.read("SELECT * FROM sb_watches WHERE rule='return_route'"):
        for e in return_lanes._episode_records(watches.view(r)).values():
            if e.get("return_id") == return_id:
                return e
    return None
