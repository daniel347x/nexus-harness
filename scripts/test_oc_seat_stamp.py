"""The launch stamp (contract [ap:CLOD2S] §1b, §2.1) through every oc_seat start path, both backends, offline: the
row each launcher can know (--row · the launcher's own default · the declared role through ROLE_ROWS), leg 1, the
socket, the launcher and the program, in OpenCode metadata (every key, so a fork overwrites its base's) and in Claude
launch labels (the known keys). A stamp problem warns once and never refuses; a normal launch prints nothing new."""
import argparse
from types import SimpleNamespace

import pytest

import oc_launch
import oc_seat
import oc_stamp
from engine.meta import vocab


@pytest.fixture
def runtime(monkeypatch):
    """Record what every starter would create, fork or launch; no daemon, host or OpenCode is touched."""
    seen = {"stamps": [], "name": "⚡ QUICK · IMPLEMENTER · stamp", "note": "dispatch:\n  role: IMPLEMENTER\n",
            "ancestors": "", "parent": None, "sent": []}

    def create(**kw):
        seen["stamps"].append(("opencode", kw["metadata"]))
        return 200, {"id": "ses_test"}

    def fork(source, title, metadata=None, **kw):
        seen["stamps"].append(("opencode", metadata))
        return "ses_test"

    def claude(**kw):
        seen["stamps"].append(("claude", kw["labels"]))
        seen["sent"].append(kw.get("stamp"))
        seen["claude"] = kw
        return {"message_uuid": "m123456789", "acknowledged": True}

    monkeypatch.setattr(oc_seat, "program_title_source", lambda s: (seen["name"], seen["note"], seen["ancestors"]))
    monkeypatch.setattr(oc_seat, "socket_name", lambda s: seen["name"])
    monkeypatch.setattr(oc_seat, "manual_role", lambda note: None)
    class SocketNotes:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def read_note(self, socket):
            return seen["name"], seen["note"]

    monkeypatch.setattr(oc_seat, "Workflowy", SocketNotes)
    monkeypatch.setattr(oc_seat, "agent_model", lambda a: "openai/gpt-6.1-sol")
    monkeypatch.setattr(oc_seat, "agent_variant", lambda a: "xhigh")
    monkeypatch.setattr(oc_seat, "cast_agent", lambda a: None)
    monkeypatch.setattr(oc_seat.oc_backend, "claude_launch_choice", lambda **k: {
        "model": "claude-opus-5-5", "effort": "high", "model_ref": "anthropic/claude-opus-5-5#high"})
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket", lambda *a: (True, []))
    monkeypatch.setattr(oc_seat, "SocketRunNumber", lambda socket: None)
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "validate_cast_runtime", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "wait_quick_mcp", lambda: None)
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "190")
    monkeypatch.setattr(oc_seat, "conductor_of", lambda p: ("ses_cond", 8) if p else None)
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda p: p)
    monkeypatch.setattr(oc_seat, "session_of", lambda p: {"agent": "sol61-xhigh", "metadata": seen["parent"] or {},
                                                          "model": {"providerID": "openai", "id": "gpt-6.1-sol"}})
    monkeypatch.setattr(oc_seat, "oc_messages", lambda p: [{"id": "msg_before"}])
    monkeypatch.setattr(oc_seat, "oc_create_session", create)
    monkeypatch.setattr(oc_seat, "fork_session", fork)
    monkeypatch.setattr(oc_seat, "send", lambda sid, text, stamp=None, **k: seen["sent"].append(stamp))
    monkeypatch.setattr(oc_seat.oc_claude, "new_execution_id", lambda: "cc-00000000-0000-0000-0000-000000000008")
    monkeypatch.setattr(oc_seat, "new_session_id", lambda: "ses_test")   # the id create() answers with
    monkeypatch.setattr(oc_seat.oc_claude, "start", claude)
    composed = {"kind": "test", "text": "offline prompt", "prompt_sha256": "a" * 64}
    monkeypatch.setattr(oc_seat, "compose_quick_prompt", lambda a: composed)
    monkeypatch.setattr(oc_seat, "compose_cast_prompt", lambda a: composed)
    seen["monkeypatch"] = monkeypatch
    return seen


def start_path(runtime, path, *, program="[ap:PROG]", **extra):
    """Drive the actual starters (as test_oc_seat_titles does) → the one (backend, labels-or-metadata) they wrote."""
    kw = {"socket": "[ap:SOCKET]", "program": program, "title": None, **extra}
    runtime["monkeypatch"].setattr(oc_seat, "seat_backend", lambda *a: "claude" if "claude" in path else "opencode")
    if path.startswith("quick") and path != "quick-fork":
        oc_seat.start_quick(agent="quick-opus55-high" if "claude" in path else "quick-ds41-flash",
                            helper="helper" in path, **kw)
    elif path.startswith("dispatch"):
        oc_seat.start_dispatch(agent="opus55" if "claude" in path else "sol61-xhigh", lead="lead" in path,
                               pre_pass="pre-pass" in path, **kw)
    elif path == "quick-fork":
        oc_seat.start_quick_fork(source="ses_manager", before="msg_before", **kw)
    else:
        base = {"id": "ses_base", "time": {}, "metadata": {
            "role": "helper" if "helper" in path else "lead", "agent": "sol61-xhigh", "model": "openai/gpt-6.1-sol",
            "program": program, "stamp_v": 1, "row": "NO_NODE.warm", "row_by": "default", "leg": 1, "socket": None,
            "launcher": "oc_seat.warm"}}                                    # a parked base carries its own stamp
        runtime["monkeypatch"].setattr(oc_seat, "base_session", lambda b: base)
        oc_seat.cmd_fork(SimpleNamespace(base="sb-test", socket=kw["socket"], title=None, parent_seat=None,
                                         no_wait=True, timeout=1, row=extra.get("row"), line=extra.get("line")))
    (written,) = runtime["stamps"]
    return written


EXPECTED = [
    # path, launcher, row, row_by
    ("quick", "oc_seat.quick", "IMPL.primary", "role"),
    ("quick-claude", "oc_seat.quick", "IMPL.primary", "role"),
    ("quick-helper", "oc_seat.quick", "HELPER", "default"),        # --helper names no parent: the family
    ("quick-claude-helper", "oc_seat.quick", "HELPER", "default"),
    ("dispatch", "oc_seat.dispatch", "IMPL.primary", "role"),
    ("dispatch-lead", "oc_seat.dispatch", "IMPL.primary", "role"),
    ("dispatch-claude", "oc_seat.dispatch", "IMPL.primary", "role"),
    ("dispatch-lead-pre-pass", "oc_seat.dispatch", "PREPASS.base", "default"),
    ("dispatch-claude-lead-pre-pass", "oc_seat.dispatch", "PREPASS.base", "default"),
    ("fork", "oc_seat.fork", "IMPL.primary", "role"),
    ("fork-helper", "oc_seat.fork", "HELPER.seat", "default"),
    ("quick-fork", "oc_seat.fork_self", "IMPL.primary", "role"),
]


@pytest.mark.parametrize("row", ["IMPL.acceptance_tests", "AUDIT_SPEC.readiness", "AUDIT_IMPL.piece_check"])
def test_relay_front_end_rows_are_valid_explicit_seat_rows(row):
    assert oc_seat.checked_row(row) == row


@pytest.mark.parametrize("path,launcher,row,row_by", EXPECTED)
def test_every_start_path_stamps_its_launch(runtime, capsys, path, launcher, row, row_by):
    backend, written = start_path(runtime, path)
    got = oc_stamp.read_launch_stamp(written)
    assert got == {"v": 1, "row": row, "row_by": row_by, "leg": 1, "socket": "[ap:SOCKET]", "launcher": launcher,
                   "program": "[ap:PROG]", "warnings": []}
    if backend == "opencode":
        assert set(oc_stamp.LAUNCH_KEYS) <= set(written)                   # every key, a fork's base overwritten
        assert written["program"] == "[ap:PROG]" and written["socket"] == "[ap:SOCKET]"
    else:
        assert all(written.get(k) is not None for k in oc_stamp.LAUNCH_KEYS if k in written)
    assert "⚠️" not in capsys.readouterr().out                             # a normal launch prints nothing new


@pytest.mark.parametrize("path", ["quick", "quick-claude", "dispatch", "dispatch-claude", "fork", "quick-fork"])
def test_row_overrides_every_default_and_an_unknown_code_warns_once(runtime, capsys, path):
    _, written = start_path(runtime, path, row="ANALYST.test_runner")
    assert (written["row"], written["row_by"]) == ("ANALYST.test_runner", "override")
    capsys.readouterr()
    runtime["stamps"].clear()
    if path == "fork":   # a command refuses an unknown --row before anything starts (checked_row); a starter warns
        with pytest.raises(SystemExit) as refused:
            start_path(runtime, path, row="NOT.a_row")
        assert "--row 'NOT.a_row' refused" in str(refused.value) and not runtime["stamps"]
        return
    _, written = start_path(runtime, path, row="NOT.a_row")
    assert (written["row"], written["row_by"]) == ("NOT.a_row", "override")      # a starter stamps it as given
    warned = [line for line in capsys.readouterr().out.splitlines() if "⚠️" in line]
    assert len(warned) == 1 and "unknown row 'NOT.a_row'" in warned[0]


@pytest.mark.parametrize("path", ["quick", "quick-claude", "dispatch", "fork"])
def test_no_declared_role_means_no_row(runtime, capsys, path):
    runtime["name"], runtime["note"] = "Some task", "Just do the task.\n"
    backend, written = start_path(runtime, path)
    assert written.get("row") is None and written.get("row_by") is None
    if backend == "opencode":
        assert "row" in written and "row_by" in written                  # explicit None: no base's row survives
    out = capsys.readouterr().out
    assert "launch stamp" not in out


def test_an_auditor_or_recon_role_has_no_default_and_remediation_is_a_chain_repair(runtime):
    runtime["note"] = "dispatch:\n  role: FINDINGS_AUDITOR\n"
    assert start_path(runtime, "dispatch")[1]["row"] is None
    runtime["stamps"].clear()
    runtime["note"], runtime["ancestors"] = "dispatch:\n  role: IMPLEMENTER\n", "# Chain 3 · fixes\n"
    assert start_path(runtime, "dispatch")[1]["row"] == "IMPL.repair_chain"


CHAIN = "# Programs\n## [ap:PROG01] 📁 Program X\n### [ap:CHN001] 📁 Chain 3 · fixes\n• the socket\n"
IMPL_AUDIT = "# Programs\n## 📁 Program X\n### 📁 Implementation U4\n#### 📁 Audit 1 · general\n• the socket\n"
SPEC_AUDIT = "# Programs\n## 📁 Program X\n### 📁 Spec audit · U4\n• the socket\n"
WAYPOINT = "# Programs\n## 📁 Program X\n### 📁 Waypoint 2\n• the socket\n"
UNPLACED = "# Programs\n## 📁 Program X\n### 📁 Working notes\n• the socket\n"


@pytest.mark.parametrize("path", ["dispatch", "dispatch-claude", "fork", "quick"])
@pytest.mark.parametrize("role,ancestors,row", [
    ("FINDINGS_AUDITOR", IMPL_AUDIT, "AUDIT_IMPL.findings"),
    ("ADJUDICATOR", SPEC_AUDIT, "AUDIT_SPEC.adjudicator"),
    ("FINDINGS_AUDITOR", CHAIN, "AUDIT_REMED.findings"),
    ("FOCUSED_AUDITOR", CHAIN, "AUDIT_REMED.focused"),
    ("CLOSURE_AUDITOR", UNPLACED, "AUDIT_IMPL.closure"),          # the role word fixes the family
    ("GENERAL_AUDITOR", WAYPOINT, "AUDIT_WAVE"),                  # no .single in a wave: the family alone
    ("FINDINGS_AUDITOR", UNPLACED, None),                         # unknown family: no row, no warning
    ("SUPPORT", UNPLACED, "SURVEY.support"),
    ("RECON", UNPLACED, "RECON_FALLBACK"),
])
def test_auditors_support_and_recon_take_their_row_from_the_same_read(runtime, capsys, path, role, ancestors, row):
    runtime["note"], runtime["ancestors"] = f"dispatch:\n  role: {role}\n", ancestors
    _, written = start_path(runtime, path)
    assert written.get("row") == row and written.get("row_by") == ("role" if row else None)
    assert "launch stamp" not in capsys.readouterr().out
    runtime["stamps"].clear()
    _, written = start_path(runtime, path, row="MEASURE_HELPER")               # --row still overrides everything
    assert (written["row"], written["row_by"]) == ("MEASURE_HELPER", "override")


@pytest.mark.parametrize("path", ["quick", "quick-claude", "quick-fork"])
@pytest.mark.parametrize("role,ancestors,row", [
    ("IMPLEMENTER", UNPLACED, "IMPL.primary"),
    ("SPEC_AUTHOR", UNPLACED, "SPEC_AUTHOR.write"),
    ("FINDINGS_AUDITOR", IMPL_AUDIT, "AUDIT_IMPL.findings"),
    ("FOCUSED_AUDITOR", UNPLACED, "AUDIT_REMED.focused"),
    ("RECON", UNPLACED, "RECON_FALLBACK"),
    ("SUPPORT", UNPLACED, "SURVEY.support"),
    (None, UNPLACED, None),                                       # no declared role: no row, no warning
])
def test_a_program_less_quick_worker_stamps_its_declared_role(runtime, capsys, path, role, ancestors, row):
    """Amendment 2, item 1: a Manager-direct quick worker (no --program) reads its role from its one socket read."""
    runtime["note"] = f"session_role: {role}\n" if role else "Just do the task.\n"
    runtime["name"], runtime["ancestors"] = "Some task", ancestors
    _, written = start_path(runtime, path, program=None)
    assert written.get("row") == row and written.get("row_by") == ("role" if row else None)
    assert written.get("program") is None
    assert "⚠️" not in capsys.readouterr().out                     # a normal launch prints nothing new
    runtime["stamps"].clear()
    _, written = start_path(runtime, path, program=None, row="ANALYST.test_runner")
    assert (written["row"], written["row_by"]) == ("ANALYST.test_runner", "override")


def test_a_program_less_failed_read_keeps_todays_title_and_no_row(runtime, monkeypatch, capsys):
    monkeypatch.setattr(oc_seat, "program_title_source", lambda s: (_ for _ in ()).throw(TimeoutError("slow")))
    runtime["name"] = "Some task"
    _, written = start_path(runtime, "quick", program=None)
    assert written["row"] is None and written["launcher"] == "oc_seat.quick"
    assert capsys.readouterr().out.count("⚠️") == 0                # today's name-only read still titles it


def test_a_program_less_title_is_unchanged_by_the_role_read(runtime, monkeypatch):
    """The same tail as today's name-only read: socket · task phrase."""
    runtime["name"], runtime["note"] = "⚡ QUICK · IMPLEMENTER · fix the thing", "session_role: IMPLEMENTER\n"
    new = oc_seat.socket_title("[ap:SOCKET]", None, agent="a", quick=True, facts={}, role_read=True)
    old = oc_seat.socket_title("[ap:SOCKET]", None, agent="a", quick=True)
    assert new == old == "[ap:SOCKET] · implementer · fix the thing"


def test_a_failed_ancestry_read_gives_no_row_and_the_launch_goes_ahead(runtime, monkeypatch, capsys):
    monkeypatch.setattr(oc_seat, "program_title_source", lambda s: (_ for _ in ()).throw(TimeoutError("slow")))
    _, written = start_path(runtime, "dispatch")
    assert written["row"] is None and written["launcher"] == "oc_seat.dispatch"
    assert "launch stamp" not in capsys.readouterr().out          # only the title's own existing lookup line


LINE_TITLE = "⚖️ DISPATCHED · RESULT · One engine · M2 the write side · Leg 1 · contract [ap:VXED27] · IMPLEMENTER"


@pytest.mark.parametrize("path", [p for p, *_ in EXPECTED])
def test_every_start_stamps_the_line_its_socket_names_or_its_own(runtime, path):
    """M2 (spec [ap:VXED27] §25, Meta's choice 2): every start writes `line` through engine.meta.vocab, in its
    session's metadata or labels and on its first message's send stamp: --line when given, else the line its socket's
    title names at that moment (the read the start already makes)."""
    runtime["name"] = LINE_TITLE
    runtime["note"] = "```yaml\ndispatch:\n  role: IMPLEMENTER\n  line: M2 the write side\n```\n"
    backend, written = start_path(runtime, path)
    assert written["line"] == "M2 the write side" and runtime["sent"][-1]["line"] == "M2 the write side"
    runtime["stamps"].clear()
    backend, written = start_path(runtime, path, line="  my   line ")
    assert written["line"] == "my line" and runtime["sent"][-1]["line"] == "my line"


@pytest.mark.parametrize("path", [p for p, *_ in EXPECTED if "claude" not in p])
def test_an_opencode_start_writes_every_relationship_key(runtime, path):
    """The OpenCode spelling (vocab.opencode) carries every relationship key, None where unknown, and every other
    spelling of the Conductor's id cleared: a fork's merged base can leave none behind."""
    _, written = start_path(runtime, path)
    keys = {oc for oc, _label, _field in vocab.SPELLINGS.values()} | set(vocab.ALSO_CLEARED["conductor"])
    assert keys <= set(written) and written["conductor_sid"] == "ses_cond" and written["conductor_n"] == 8


def test_a_fork_inherits_no_relationship_key_of_its_base(runtime):
    """oc_pack.fork_session merges the fork's metadata over its base's ({**copied, **given}). The base here carries a
    value under every key the vocabulary knows; after the merge the fork holds none of them but its program (its base's
    by design): no list of keys to clear is kept beside the start (the old one missed line, launched_by and the
    fork lineage)."""
    names = {oc for oc, _label, _field in vocab.SPELLINGS.values()} | set(vocab.ALSO_CLEARED["conductor"])
    base_md = {name: f"base-{name}" for name in names} | {"program": "[ap:PROG]", "role": "lead",
                                                          "agent": "sol61-xhigh", "model": "openai/gpt-6.1-sol"}
    runtime["monkeypatch"].setattr(oc_seat, "base_session", lambda b: {"id": "ses_base", "time": {}, "metadata": base_md})
    runtime["name"] = "Some task"
    oc_seat.cmd_fork(SimpleNamespace(base="sb-test", socket="[ap:SOCKET]", title=None, parent_seat=None, no_wait=True,
                                     timeout=1, row=None))
    (_, written), = runtime["stamps"]
    merged = {**base_md, **written}
    assert [name for name in names - {"program"} if str(merged[name]).startswith("base-")] == []
    assert (merged["kind"], merged["socket"], merged["seat_base"]) == ("seat_fork", "[ap:SOCKET]", "sb-test")
    assert merged["lifetime_class"] == "job" and merged["accounting_owner"] == "[ap:PROG]"


def test_a_fork_overwrites_every_key_of_its_bases_stamp(runtime):
    runtime["name"], runtime["note"] = "Some task", ""
    _, written = start_path(runtime, "fork", program=None)
    assert {k: written[k] for k in oc_stamp.LAUNCH_KEYS} == {
        "stamp_v": 1, "row": None, "row_by": None, "leg": 1, "socket": "[ap:SOCKET]", "launcher": "oc_seat.fork",
        "program": None}


@pytest.mark.parametrize("fields,role,row", [
    ({"kind": "seat", "quick": True}, None, "HELPER.quick"),
    ({"kind": "seat", "fresh": True, "seat_role": "worker"}, None, "HELPER.seat"),
    ({"kind": "seat", "seat_base": "sb-x"}, None, "HELPER.seat"),
    ({"kind": "fork", "seat_base": "cc-base"}, None, "HELPER.seat"),             # a Claude seat fork
    ({"kind": "fork", "quick": True, "fork_source": "manager"}, None, "HELPER.fork"),
    ({"kind": "seat", "quick": True, "fork": True, "forked_from": "ses_m"}, None, "HELPER.fork"),
    ({"kind": "conductor"}, None, "HELPER.conductor"),
    ({}, "conductor", "HELPER.conductor"),
    ({}, "Manager", "HELPER"),
])
def test_helper_row_by_parent_kind(fields, role, row):
    assert oc_seat.helper_row(fields, role) == row


def test_a_helper_takes_its_parents_kind_from_the_same_read(runtime, monkeypatch):
    real_parent = oc_seat.quick_parent
    monkeypatch.setattr(oc_seat, "quick_parent", real_parent)
    runtime["parent"] = {"kind": "seat", "quick": True, "program": "[ap:PROG]"}
    _, written = start_path(runtime, "quick", parent_seat="ses_lead")
    assert (written["row"], written["row_by"], written["parent_seat"]) == ("HELPER.quick", "default", "ses_lead")
    runtime["stamps"].clear()
    status = {"execution_id": "cc-lead", "program": "[ap:PROG]", "labels": {"kind": "fork", "fork_source": "manager"},
              "record": {"role": "worker"}}
    monkeypatch.setattr(oc_seat, "claude_parent", lambda h: ("cc-lead", status))
    monkeypatch.setattr(oc_seat.oc_backend, "is_claude_handle", lambda h: str(h).startswith("cc-"))
    _, written = start_path(runtime, "quick-claude", parent_seat="cc-lead")
    assert (written["row"], written["row_by"]) == ("HELPER.fork", "default")


def stamped(row, **fields):
    """A parent's own labels or metadata carrying its launch stamp (oc_stamp.claude_labels drops the None keys)."""
    stamp, _ = oc_stamp.launch_stamp(launcher="oc_seat.dispatch", row=row, program="[ap:PROG]", socket="[ap:LEAD01]")
    return {**fields, **oc_stamp.claude_labels(stamp)}


UNREADABLE = {"kind": "seat", "quick": True, "stamp_v": 1, "row": {"not": "a row"}}


@pytest.mark.parametrize("fields,role,row", [
    # Amendment 3: a parent's stamped row → HELPER.<its t3 row name>, whatever its kind
    (stamped("IMPL.primary", kind="seat", quick=True), None, "HELPER.Implementer"),
    (stamped("RESEARCH.diagnosis", kind="seat", fresh=True), None, "HELPER.Research and analysis"),
    (stamped("AUDIT_IMPL.findings", kind="seat", fresh=True), None, "HELPER.Auditor of an implementation"),
    (stamped("AUDIT_REMED.focused", kind="fork", seat_base="sb-x"), None, "HELPER.Auditor of a remediation (chain round)"),
    (stamped("SURVEY.support", kind="seat", quick=True), None, "HELPER.Readers and planners"),
    (stamped("FORKLIFT.seed_launch", kind="fork", quick=True, fork_source="manager"), None, "HELPER.Forklift agent"),
    (stamped("CONDUCTOR", kind="conductor"), None, "HELPER.Conductor"),
    # no row, an unmapped family, an unreadable stamp: the launch form exactly as before
    (stamped(None, kind="seat", quick=True), None, "HELPER.quick"),
    (stamped(None, kind="fork", quick=True, fork_source="manager"), None, "HELPER.fork"),
    (stamped("MEASURE_HELPER", kind="seat", quick=True), None, "HELPER.quick"),
    (stamped("NO_NODE.warm", kind="seat", seat_base="sb-x"), None, "HELPER.seat"),
    (stamped("BOGUS.row", kind="conductor"), None, "HELPER.conductor"),
    (UNREADABLE, None, "HELPER.quick"),
    ({"kind": "seat", "quick": True, "row": "IMPL.primary"}, None, "HELPER.quick"),  # no stamp_v: not a launch stamp
])
def test_helper_row_by_the_parents_stamped_row(fields, role, row, capsys):
    assert oc_seat.helper_row(fields, role) == row
    assert oc_stamp.check_row(row) == (row, None)                      # every code it gives is known, no warning
    assert capsys.readouterr().out == ""


def test_helper_row_keeps_the_launch_form_when_the_stamp_read_raises(monkeypatch):
    monkeypatch.setattr(oc_seat.oc_stamp, "read_launch_stamp", lambda s: 1 / 0)
    assert oc_seat.helper_row(stamped("IMPL.primary", kind="seat", quick=True)) == "HELPER.quick"
    assert oc_seat.helper_row(stamped("IMPL.primary"), launch_form="HELPER.seat") == "HELPER.seat"


@pytest.mark.parametrize("parent_row,helper", [
    ("IMPL.primary", "HELPER.Implementer"),
    ("RESEARCH.measure", "HELPER.Research and analysis"),
    ("AUDIT_IMPL.single", "HELPER.Auditor of an implementation"),
    (None, "HELPER.quick"),                                          # an unstamped parent: the launch form
    ("MEASURE_HELPER", "HELPER.quick"),                              # an unmapped family
    ("unreadable", "HELPER.quick"),
])
@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_a_helper_stamps_its_parents_t3_row_from_the_same_read(runtime, monkeypatch, capsys, backend, parent_row,
                                                               helper):
    monkeypatch.setattr(oc_seat, "quick_parent", oc_seat.quick_parent)
    if parent_row == "unreadable":
        fields = dict(UNREADABLE)
    else:
        fields = stamped(parent_row, kind="seat", quick=True) if parent_row else {"kind": "seat", "quick": True}
    reads = []
    if backend == "opencode":
        runtime["parent"] = {**fields, "program": "[ap:PROG]"}
        real_session_of = oc_seat.session_of
        monkeypatch.setattr(oc_seat, "session_of", lambda p: reads.append(p) or real_session_of(p))
        path, parent = "quick", "ses_lead"
    else:
        status = {"execution_id": "cc-lead", "program": "[ap:PROG]", "labels": fields, "record": {"role": "worker"}}
        monkeypatch.setattr(oc_seat, "claude_parent", lambda h: reads.append(h) or ("cc-lead", status))
        monkeypatch.setattr(oc_seat.oc_backend, "is_claude_handle", lambda h: str(h).startswith("cc-"))
        path, parent = "quick-claude", "cc-lead"
    _, written = start_path(runtime, path, parent_seat=parent)
    assert (written["row"], written["row_by"], written["parent_seat"]) == (helper, "default", parent)
    assert len(reads) == 1                                           # the one parent read the helper start makes
    assert "⚠️" not in capsys.readouterr().out                       # a normal launch prints nothing new
    runtime["stamps"].clear()
    _, written = start_path(runtime, path, parent_seat=parent, row="MEASURE_HELPER")   # --row still overrides
    assert (written["row"], written["row_by"]) == ("MEASURE_HELPER", "override")


@pytest.mark.parametrize("parent,helper", [
    (stamped("AUDIT_IMPL.findings", kind="seat", fresh=True), "HELPER.Auditor of an implementation"),
    (stamped(None, kind="seat", fresh=True), "HELPER.seat"),
    (None, "HELPER.seat"),                                           # no --parent-seat: as before
])
def test_a_seat_fork_helper_takes_its_parents_t3_row_from_the_resolving_read(runtime, monkeypatch, capsys, parent,
                                                                              helper):
    base = {"id": "ses_base", "time": {}, "metadata": {
        "role": "helper", "agent": "sol61-xhigh", "model": "openai/gpt-6.1-sol", "program": "[ap:PROG]",
        "stamp_v": 1, "row": "NO_NODE.warm", "row_by": "default", "leg": 1, "socket": None, "launcher": "oc_seat.warm"}}
    monkeypatch.setattr(oc_seat, "base_session", lambda b: base)
    reads = []
    monkeypatch.setattr(oc_seat, "resolve_session_id",
                        lambda h: reads.append(h) or {"id": "ses_lead", "metadata": parent})
    for row, want, by in ((None, helper, "default"), ("ANALYST.test_runner", "ANALYST.test_runner", "override")):
        runtime["stamps"].clear()
        oc_seat.cmd_fork(SimpleNamespace(base="sb-test", socket="[ap:SOCKET]", title=None, no_wait=True, timeout=1,
                                         parent_seat="ses_le" if parent is not None else None, row=row))
        ((_, written),) = runtime["stamps"]
        assert (written["row"], written["row_by"]) == (want, by)
    assert len(reads) == (2 if parent is not None else 0)            # one resolving read per fork, nothing extra
    assert "⚠️" not in capsys.readouterr().out


def test_the_view_seats_pass_their_own_launcher_and_row(runtime):
    runtime["name"], runtime["note"] = "Boom research", ""
    _, written = start_path(runtime, "quick", program=None, launcher="oc_view.research", default_row="MGR_TOOL.boom")
    assert (written["launcher"], written["row"], written["row_by"]) == ("oc_view.research", "MGR_TOOL.boom", "default")


@pytest.mark.parametrize("path", ["quick", "quick-claude", "quick-helper", "quick-claude-helper"])
@pytest.mark.parametrize("program,boom", [
    ("[ap:PROG]", {}), (None, {}), (None, {"launcher": "oc_view.research", "default_row": "MGR_TOOL.boom"})])
def test_an_attachment_changes_no_label_no_launch_stamp_and_no_send_stamp(runtime, capsys, path, program, boom):
    """The boom's first-message attachment (tool mode, piece 2) only extends the first message: the labels or metadata,
    the launch stamp, the send stamp and the printed lines are the same with it, without it, and with None or ''."""
    monkeypatch, sent = runtime["monkeypatch"], []
    monkeypatch.setattr(oc_seat, "send", lambda sid, text, **k: sent.append((text, k.get("stamp"))))
    claude = oc_seat.oc_claude.start
    monkeypatch.setattr(oc_seat.oc_claude, "start", lambda **k: sent.append((k["prompt"], k.get("stamp"))) or claude(**k))
    attachment = "# The material\n" + "one long line of the packet " * 20_000 + "\n"
    runs = []
    for extra in ({}, {"attachment": None}, {"attachment": ""}, {"attachment": attachment}):
        runtime["stamps"].clear()
        runs.append((start_path(runtime, path, program=program, **boom, **extra), capsys.readouterr().out))
    assert all(run == runs[0] for run in runs)                           # labels/metadata, stamp, output: unchanged
    assert oc_stamp.read_launch_stamp(runs[0][0][1])["warnings"] == []
    # every start's input carries its own result boundary's attribution request (P3 [ap:Y1I5DT] E1.3), its own input
    # id inside it, once and before the attachment; apart from that request the four inputs are as before
    import re
    request = re.compile(r"\n\nWhen you land this assignment's ## Result or PARTIAL in your socket, put this exact "
                         r"attribution line immediately after its heading, before any title, gate record or human "
                         r"link:\nResult execution: \S+ · first input \S+\nAppend a new current result section and "
                         r"preserve earlier reports as history\. This line identifies this execution and first input; "
                         r"it adds no task or write permission\.")
    assert all(len(request.findall(t)) == 1 for t, _ in sent)
    (text, stamp), *rest = [(request.sub("", t), s) for t, s in sent]
    assert rest == [(text, stamp), (text, stamp), (text + "\n\n" + attachment, stamp)]
    assert stamp["kind"] == "launch" and stamp["socket"] == "[ap:SOCKET]" and "packet" not in runs[-1][1]


def test_the_parked_base_and_a_manager_fork():
    stamp = oc_seat.launch_stamp_for(launcher="oc_seat.warm", program="[ap:PROG]", default="NO_NODE.warm")
    assert (stamp["row"], stamp["socket"], stamp["launcher"]) == ("NO_NODE.warm", None, "oc_seat.warm")
    assert oc_seat.manager_fork_stamp(forklift=True)["row"] == "FORKLIFT.seed_launch"
    plain = oc_seat.manager_fork_stamp(forklift=False, row="RESEARCH.explain")
    assert (plain["launcher"], plain["row"], plain["row_by"]) == ("oc_seat.fork_self", "RESEARCH.explain", "override")


@pytest.mark.parametrize("flags,launcher", [
    ({}, "oc_launch"), ({"quick": True}, "oc_quick"), ({"resume": True}, "oc_launch.resume"),
    ({"resume": True, "quick": True}, "oc_launch.resume"), ({"self_resume": True, "resume": True}, "oc_launch.self_resume"),
])
def test_the_conductor_stamp(flags, launcher, monkeypatch, capsys):
    args = argparse.Namespace(**{"quick": False, "resume": False, "self_resume": False, **flags})
    assert oc_launch.conductor_launcher(args) == launcher
    monkeypatch.setattr(oc_launch, "launched_by", lambda *a: None)
    meta = oc_launch.opencode_conductor_metadata(program="[ap:PROG]", n=2, quick=False, target=None, launcher=launcher)
    assert {k: meta[k] for k in oc_stamp.LAUNCH_KEYS} == {"stamp_v": 1, "row": "CONDUCTOR", "row_by": "default", "leg": 1,
                                                           "socket": None, "launcher": launcher, "program": "[ap:PROG]"}
    labels = oc_launch.claude_conductor_labels(title="t", program="[ap:PROG]", n=2, entry_action="seeded", quick=False,
                                               choice={"model_ref": "anthropic/m", "effort": "high"},
                                               composed={"kind": "k", "prompt_sha256": "a" * 64}, launcher=launcher)
    assert oc_stamp.read_launch_stamp(labels)["row"] == "CONDUCTOR" and "socket" not in labels
    assert len(labels) <= 32
    assert "⚠️" not in capsys.readouterr().out


# ---- --row checked at the command line (checked_row): an unknown or reader-only code is refused on every command, a
# missing one on the Manager's own launch forms, before anything starts; program seats and helpers keep their default.

@pytest.fixture
def quick_cli(monkeypatch):
    """cmd_quick with every starter recorded and nothing reached: (run(**flags) → exit, the starts it made)."""
    calls = []
    monkeypatch.setattr(oc_seat, "start_quick", lambda **k: calls.append(("start_quick", k)) or "ses_x")
    monkeypatch.setattr(oc_seat, "start_quick_fork", lambda **k: calls.append(("start_quick_fork", k)) or "ses_x")
    monkeypatch.setattr(oc_seat, "start_manager_fork", lambda **k: calls.append(("start_manager_fork", k))
                        or SimpleNamespace(eid="cc-x", background=False))
    monkeypatch.setattr(oc_seat, "refuse_claude_fork", lambda s: None)
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda s: s)
    monkeypatch.setattr(oc_seat, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_seat, "oc_messages", lambda s: [])
    monkeypatch.setattr(oc_seat, "fork_before", lambda msgs, before, live: "msg_b")
    monkeypatch.setattr(oc_seat, "seal_warning", lambda p: None)
    monkeypatch.setattr(oc_seat, "no_doorbell", lambda sid: 0)
    monkeypatch.setattr(oc_seat.oc_doorbell, "seat_wake_line", lambda *a, **k: "")

    def run(**flags):
        return oc_seat.cmd_quick(SimpleNamespace(**{"agent": "quick-opus55-high", "socket": "[ap:JOB001]",
                                                    "no_map": True, "no_wait": True, **flags}))
    return run, calls


FORK_SELF = {"fork_self": True, "title": "x", "socket": None, "agent": None, "no_map": False, "no_wait": False}
MANAGER_FORMS = [  # (flags, the starter, the refusal's wording of the form)
    (FORK_SELF, "start_manager_fork", "`oc.sh seat quick --fork-self`, a Manager's fork (with the --forklift hint its "
                                      "row defaults to FORKLIFT.seed_launch)"),
    ({}, "start_quick", "with no --program, --parent-seat or --helper, a Manager-direct quick worker"),
    ({"fork_from": "ses_mgr", "agent": None}, "start_quick_fork", "`oc.sh seat quick --fork-from` with no --program"),
]


@pytest.mark.parametrize("flags,starter,where", MANAGER_FORMS)
def test_a_manager_launch_form_refuses_a_missing_row_before_anything_starts(quick_cli, flags, starter, where):
    run, calls = quick_cli
    with pytest.raises(SystemExit) as refused:
        run(**flags)
    text = str(refused.value)
    assert text.startswith("❌ --row is required here") and where in text and "Nothing started." in text
    assert "\nIMPL: .primary," in text and "\nRESEARCH: .measure," in text and "UNCLEAR" not in text   # the options
    assert calls == []


@pytest.mark.parametrize("flags,starter,where", MANAGER_FORMS)
def test_a_manager_launch_form_with_a_row_starts_with_its_canonical_code(quick_cli, flags, starter, where):
    run, calls = quick_cli
    assert run(**flags, row="research.measure") == 0
    assert [(name, k["row"]) for name, k in calls] == [(starter, "RESEARCH.measure")]


def test_the_forklift_hint_needs_no_row_its_stamp_defaults_to_seed_launch(quick_cli):
    run, calls = quick_cli
    assert run(**FORK_SELF, forklift=True) == 0
    assert [(name, k["row"]) for name, k in calls] == [("start_manager_fork", None)]
    assert oc_seat.manager_fork_stamp(forklift=True, row=None)["row"] == "FORKLIFT.seed_launch"
    assert run(**FORK_SELF, forklift=True, row="research.measure") == 0 and calls[-1][1]["row"] == "RESEARCH.measure"


@pytest.mark.parametrize("flags", [{"program": "[ap:PROG]"}, {"parent_seat": "ses_lead"}, {"helper": True},
                                   {"fork_from": "ses_mgr", "agent": None, "program": "[ap:PROG]"}])
def test_a_program_seat_or_a_helper_without_a_row_starts_as_before(quick_cli, flags):
    run, calls = quick_cli
    assert run(**flags) == 0 and len(calls) == 1 and calls[0][1]["row"] is None


@pytest.mark.parametrize("flags", [{"program": "[ap:PROG]"}, {"helper": True}, FORK_SELF])
@pytest.mark.parametrize("row,why", [("NOT.a_row", "--row 'NOT.a_row' refused: it is not a codebook row"),
                                     ("UNCLEAR", "--row 'UNCLEAR' refused: a reader-only row")])
def test_an_unknown_or_reader_only_row_is_refused_on_every_quick_form(quick_cli, flags, row, why):
    run, calls = quick_cli
    with pytest.raises(SystemExit) as refused:
        run(**flags, row=row)
    assert why in str(refused.value) and calls == []


def test_dispatch_and_resume_refuse_only_an_unknown_row(monkeypatch):
    started = []
    monkeypatch.setattr(oc_seat, "seal_warning", lambda p: started.append("seal"))
    monkeypatch.setattr(oc_seat, "start_dispatch", lambda **k: started.append(k["row"]) or "ses_x")
    monkeypatch.setattr(oc_seat, "no_doorbell", lambda sid: 0)
    base = dict(agent="sol61-xhigh", socket="[ap:S]", program="[ap:PROG]", lead=False, title=None, model=None,
                variant=None, target=None, force=False, no_wait=True)
    with pytest.raises(SystemExit) as refused:
        oc_seat.cmd_dispatch(SimpleNamespace(**base, row="NOT.a_row"))
    assert "--row 'NOT.a_row' refused" in str(refused.value) and started == []
    assert oc_seat.cmd_dispatch(SimpleNamespace(**base)) == 0 and started == ["seal", None]     # no row: as before
    started.clear()
    assert oc_seat.cmd_dispatch(SimpleNamespace(**base, row="impl.repair")) == 0 and started == ["seal", "IMPL.repair"]
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda s: pytest.fail("resume read the session before refusing"))
    with pytest.raises(SystemExit) as refused:
        oc_seat.cmd_resume(SimpleNamespace(sid="ses_x", socket="[ap:S]", row="UNCLEAR"))
    assert "reader-only" in str(refused.value) and "Nothing sent." in str(refused.value)
