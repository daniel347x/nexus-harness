"""U1 P4's optional startup-facts appendix, offline: one typed JSON file from the hand-over becomes one pointer-only
`Handoff facts` header after the fixed ignition in the same first message, and no file leaves the ignition's bytes
unchanged. A fake Workflowy holds the program root, so the dry run exercises oc_launch's real ignition path and
nothing reaches a live service."""
import asyncio
import copy
import io
import json
import sys
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

import conductor_handoff_facts as facts
import oc_common
import oc_launch

PROG = "[ap:PROG01]"
AUTH = "[ap:AUTH01]"
MODEL = "openai/gpt-6.1-sol"
VARIANT = "high"
QUALIFICATION = "Read state live; this is not a reading set."
OLD_ROW = (
    "    - number: 1\n"
    "      opencode_session_id: \"ses_old1\"   # bound by oc_launch.py 2026-10-01 · title and model verified by GET · "
    "ignition delivered · model openai/gpt-6.1-sol variant high\n"
    "      entry_action: seeded\n"
    "      human_present: false\n"
    f"      authority: \"{AUTH}\"\n"
    "      state: stopped\n"
    "      report: null\n"
    "      briefs: []\n")

# The slim pointer payload the header carries: no next step, scopes, unresolved rows, carried hashes or arrivals.
FACTS = {
    "schema_version": 1,
    "program": "[ap:FEJ9TL]",
    "state": {"handle": "[ap:STATE01]", "version": 12, "updated": "2026-12-01T05:55:00Z"},
    "predecessor": {"number": 3, "session_id": "cc-8673cd5c"},
    "successor_number": 4,
}

EXPECTED_BLOCK = (
    "Handoff facts\n"
    "Read state live; this is not a reading set.\n"
    "program: [ap:FEJ9TL]\n"
    "state: [ap:STATE01] · version 12 · updated 2026-12-01T05:55:00Z\n"
    "predecessor: -003 · cc-8673cd5c\n"
    "successor: -004\n"
    'baton: oc.sh room program "[ap:FEJ9TL]" --baton')

# A pre-P5 schema_version 1 payload: it must still parse, and none of its verbose fields may render.
LEGACY = {
    **FACTS,
    "next_step": "Read [ap:PAGE] §For the next seat; the test author corrects the named tests.",
    "active_scopes": ["[ap:SCOPE1]", "Scope B"],
    "unresolved": [{"socket": "[ap:UNRES1]", "session_id": "ses_unres1", "status": "running",
                    "report": "[ap:REPORT1]"}],
    "return_observations": {"path": "/home/daniel347x/.local/state/opencode-companion/conductor-bookkeeping/PROG/"
                                    "returns.jsonl",
                            "carried_ids": ["ret-1", "ret-2"]},
    "unreviewed_arrivals": ["rules:new"],
}
LEGACY_LABELS = ("next step:", "active scopes:", "unresolved rows:", "carried:", "unreviewed arrivals:")


def root_note(rows: str = OLD_ROW) -> str:
    return ("A program root.\n\n```yaml\nprogram_interface:\n  schema_version: 1\n  seeded_by: human\n  seed: null\n"
            "  seal: null\n  sessions:\n" + rows + "```\n")


class FakeWorkflowy:
    """The program root only; any write is a test failure, so the dry run's read-only promise is asserted."""

    def __init__(self, note: str):
        self.name = f"[name: not editable] {PROG} 🧪 PROGRAM: hand-over facts test"
        self.note = note
        self.writes = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        assert str(handle).upper() == PROG.upper(), f"unexpected read of {handle}"
        return self.name, self.note

    async def children(self, handle):
        return []

    async def call(self, family, verb, params):
        self.writes.append((family, verb, params))
        raise AssertionError(f"a dry run wrote to Workflowy: {family}.{verb}")


@pytest.fixture
def launched(tmp_path, monkeypatch):
    """The real `oc_launch.run` dry-run path over a fake root: OpenCode up with no sessions, nothing creatable."""
    wf = FakeWorkflowy(root_note())
    monkeypatch.setattr(oc_launch, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_common, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_launch, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_launch, "oc_status", lambda: (True, {}))

    def refuse(*_a, **_k):
        raise AssertionError("an OpenCode session call was made")

    for name in ("oc_create_session", "oc_prompt", "confirm_prompt", "oc_update_session", "oc_request"):
        monkeypatch.setattr(oc_launch, name, refuse)
    return wf


def ignition() -> str:
    return oc_launch.compose_ignition(PROG, True, 2, False, [], MODEL, VARIANT)


def launch_args(**kw) -> SimpleNamespace:
    base = dict(program=PROG, seeded=False, resume=True, brief=[], authority=AUTH, model=MODEL, self_resume=False,
                variant=VARIANT, target=None, quick=False, human_present=False, name=None, force=False, dry_run=True,
                purpose=None, owed=None, handoff_facts_file=None)
    base.update(kw)
    return SimpleNamespace(**base)


def dry_run(**kw) -> str:
    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_launch.run(launch_args(**kw)))
    assert code == 0
    return out.getvalue()


def printed_ignition(out: str) -> str:
    start = out.index("  ignition: ") + len("  ignition: ")
    return out[start:out.index("\nDRY RUN — ", start)]


def write_facts(tmp_path, payload: dict) -> str:
    path = tmp_path / "handoff-facts.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return str(path)


def test_existing_state_shapes_are_observations_not_a_new_launch_gate(tmp_path):
    value = copy.deepcopy(LEGACY)
    value["state"]["handle"] = "25a49a99-1dbc-4f66-9cd3-d8a9f60ec976"
    value["unresolved"] = [{"socket": "[ap:UNRES1]", "session_id": None, "status": "starting"}]
    value["active_scopes"] = [{"primary": "[ap:SCOPE1]", "supports": ["[ap:SCOPE2]"], "label": "Current unit"}]
    text = facts.attach_handoff_facts("The existing ignition.", write_facts(tmp_path, value))
    header = text.split("\n\n", 1)[1]
    assert "25a49a99-1dbc-4f66-9cd3-d8a9f60ec976" in header          # an existing UUID state handle is the pointer
    assert "not recorded · starting" not in header and '"label": "Current unit"' not in header
    assert 'baton: oc.sh room program "[ap:FEJ9TL]" --baton' in header
    assert len(header.encode("utf-8")) <= facts.HANDOFF_FACTS_MAX_BYTES


def test_startup_facts_appendix_is_optional_and_factual(tmp_path, launched):
    """Omitted, the ignition's bytes are untouched; supplied, one pointer header follows it in the same message."""
    plain = ignition()
    assert facts.attach_handoff_facts(plain, None) == plain
    assert "Handoff facts" not in facts.attach_handoff_facts(plain, None)

    attached = facts.attach_handoff_facts(plain, write_facts(tmp_path, FACTS))
    assert attached == plain + "\n\n" + EXPECTED_BLOCK
    assert attached.split("\n\n", 1) == [plain, EXPECTED_BLOCK]        # one message, not a second prompt
    assert attached.count("You are the CONDUCTOR") == 1                # the universal sentence is not replaced
    assert attached.count(QUALIFICATION) == 1
    assert "· version 12 · updated 2026-12-01T05:55:00Z" in attached    # a recorded version, not a live claim
    assert all(label not in attached for label in LEGACY_LABELS)


def test_handoff_facts_legacy_payloads_parse_but_render_pointers_only():
    minimal = {"schema_version": 1, "program": PROG, "state": {"handle": "[ap:STATE01]", "version": 1},
               "predecessor": {"number": 1, "session_id": "cc-old"}, "successor_number": 2}
    block = facts.render_handoff_facts(facts.parse_handoff_facts(json.dumps(minimal)))
    assert "state: [ap:STATE01] · version 1 · updated not recorded" in block
    assert f'baton: oc.sh room program "{PROG}" --baton' in block

    legacy = facts.render_handoff_facts(facts.parse_handoff_facts(json.dumps({**LEGACY, "successor_number": 2})))
    assert 'baton: oc.sh room program "[ap:FEJ9TL]" --baton' in legacy
    assert all(label not in legacy for label in LEGACY_LABELS)
    assert len(legacy.encode("utf-8")) <= facts.HANDOFF_FACTS_MAX_BYTES


@pytest.mark.parametrize("broken", [
    {"schema_version": 2},
    {"state": {"handle": "[ap:STATE01]", "version": "12"}},
    {"program": "PROG01"},
    {"predecessor": {"number": 3}},
    {"return_observations": {"path": "relative/returns.jsonl"}},
    {"unresolved": [{"socket": "[ap:UNRES1]", "session_id": "ses_x"}]},
    {"active_scopes": [""]},
    {"unknown_key": True},
])
def test_handoff_facts_typed_data_fails_before_a_launch(tmp_path, launched, broken):
    """Malformed typed facts stop the launch before any ignition is composed; nothing is sent or written."""
    path = write_facts(tmp_path, {**FACTS, **broken})
    with pytest.raises(facts.HandoffFactsError):
        facts.attach_handoff_facts(ignition(), path)
    out = io.StringIO()
    with redirect_stdout(out), pytest.raises(facts.HandoffFactsError):
        asyncio.run(oc_launch.run(launch_args(dry_run=False, handoff_facts_file=path)))
    assert "You are the CONDUCTOR" not in out.getvalue()
    assert not launched.writes


def test_launch_appends_the_block_to_the_same_ignition(tmp_path, launched):
    """The real launch path: no option prints the plain ignition; the option prints the one two-part message."""
    plain_out = dry_run()
    assert printed_ignition(plain_out) == ignition()
    assert "Handoff facts" not in plain_out

    path = write_facts(tmp_path, FACTS)
    facts_out = dry_run(handoff_facts_file=path)
    assert printed_ignition(facts_out) == ignition() + "\n\n" + EXPECTED_BLOCK
    assert not launched.writes


def test_cli_parses_the_facts_option(tmp_path, launched, monkeypatch):
    """`--handoff-facts-file` is the parser's option (a self-resume's flags stay unchanged when it is omitted)."""
    path = write_facts(tmp_path, FACTS)
    monkeypatch.setattr(sys, "argv", ["oc_launch.py", PROG, "--resume", "--authority", AUTH, "--model", MODEL,
                                      "--variant", VARIANT, "--dry-run", "--handoff-facts-file", path])
    out = io.StringIO()
    with redirect_stdout(out), pytest.raises(SystemExit) as stopped:
        oc_launch.main()
    assert stopped.value.code == 0
    assert printed_ignition(out.getvalue()) == ignition() + "\n\n" + EXPECTED_BLOCK
