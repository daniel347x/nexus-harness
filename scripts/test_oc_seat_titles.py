"""U8: real socket names through every start path, with both backends and Workflowy fully offline."""
import asyncio
import json
from types import SimpleNamespace

import pytest

import oc_seat


CORPUS = [
    ("⚡ QUICK · IMPLEMENTER · U8 · seat session names · quick-sol61-fast-xhigh #prog-result",
     "quick-sol61-fast-xhigh", "quick", "implementer · U8 · seat session names"),
    ("⚡ QUICK · IMPLEMENTER · U7 · sidebar add-ons · quick-sol61-fast-xhigh",
     "quick-sol61-fast-xhigh", "quick", "implementer · U7 · sidebar add-ons"),
    ("✍️ Prompt · for the U8 implementer (seat session names) · recon C · Pane Usability Round #prog-recon",
     "sol61-xhigh", "fork", "implementer · U8 seat session names · recon C · Pane Usability Round"),
    ("✍️ Prompt · for findings auditor + adjudicator · general audit 1 · resident B · Pane Usability Round #prog-recon",
     "sol61-xhigh", "fork", "findings auditor + adjudicator · general audit 1 · resident B · Pane Usability Round"),
    ("🔧 Helper · U4 pre-fix evidence · for ses_eb7a5ff80ffeUV1n3NH9LANpDm",
     "quick-ds41-flash", "quick-helper", "helper · U4 pre-fix evidence"),
    ("🔧 Helper · title consumers sweep (boom/CLI/pane) · for cc-ca4dc56e-6e73-48d1-b521-268593ed642b",
     "quick-ds41-flash", "quick-helper", "helper · title consumers sweep boom/CLI/pane"),
    ("📁 Audit 1 · general · wave @62a475b · split #wfy-ns--local",
     "quick-sol61-fast-xhigh", "quick", "Audit 1 · general · wave 62a475b · split"),
    ("⚡ QUICK · FINDINGS_AUDITOR · 🔎 Findings · wave @62a475b · quick-sol61-fast-xhigh",
     "quick-sol61-fast-xhigh", "quick", "findings auditor · Findings · wave 62a475b"),
    ("⚖️ DISPATCHED · RESULT · stage 0 · contract [ap:W8HN1F] · opus55",
     "opus55", "dispatch-claude", "stage 0"),
]

PATHS = [
    ("quick", "⚡ quick worker"), ("quick-helper", "⚡ quick helper"),
    ("quick-claude", "⚡ quick worker"), ("quick-claude-helper", "⚡ quick helper"),
    ("dispatch", "worker"), ("dispatch-lead", "seat"),
    ("dispatch-claude", "worker"), ("dispatch-claude-lead", "seat"),
    ("fork", "seat"), ("fork-helper", "helper"), ("quick-fork", "⚡ quick fork worker"),
]


@pytest.fixture
def runtime(monkeypatch):
    """Record starts without touching a daemon, a host store or an OpenCode session."""
    seen = {"titles": [], "reads": [], "sent": [], "name": "⚡ QUICK · IMPLEMENTER · U8 · seat session names"}

    def name(socket):
        seen["reads"].append(socket)
        if isinstance(seen["name"], Exception):
            raise seen["name"]
        return seen["name"]

    def no_workflowy(*a, **k):
        raise AssertionError("a test reached the live Workflowy adapter")

    def create(**kw):
        seen["titles"].append(kw["title"])
        return 200, {"id": "ses_test"}

    def fork(source, title, **kw):
        seen["titles"].append(title)
        return "ses_test"

    def claude(**kw):
        seen["titles"].append(kw["labels"]["title"])
        return {"message_uuid": "m123456789", "acknowledged": True}

    monkeypatch.setattr(oc_seat, "socket_name", name, raising=False)  # also runs against the pre-U8 archive
    monkeypatch.setattr(oc_seat, "Workflowy", no_workflowy)
    monkeypatch.setattr(oc_seat, "agent_model", lambda a: "openai/gpt-6.1-sol")
    monkeypatch.setattr(oc_seat, "agent_variant", lambda a: "xhigh")
    monkeypatch.setattr(oc_seat, "cast_agent", lambda a: None)
    monkeypatch.setattr(oc_seat.oc_backend, "claude_launch_choice", lambda **k: {
        "model": "claude-opus-5-5", "effort": "high", "model_ref": "anthropic/claude-opus-5-5#high"})
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket", lambda *a: (True, []))
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "validate_cast_runtime", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "wait_quick_mcp", lambda: None)
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "190")
    monkeypatch.setattr(oc_seat, "conductor_of", lambda p: ("ses_cond", 8) if p else None)
    monkeypatch.setattr(oc_seat, "quick_parent", lambda p: (p, "[ap:PROG]"))
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda p: p)
    monkeypatch.setattr(oc_seat, "session_of", lambda p: {"agent": "sol61-xhigh", "model": {"providerID": "openai", "id": "gpt-6.1-sol"}})
    monkeypatch.setattr(oc_seat, "oc_messages", lambda p: [{"id": "msg_before"}])
    monkeypatch.setattr(oc_seat, "oc_create_session", create)
    monkeypatch.setattr(oc_seat, "fork_session", fork)
    monkeypatch.setattr(oc_seat, "send", lambda *a: seen["sent"].append(a))
    monkeypatch.setattr(oc_seat.oc_claude, "new_execution_id", lambda: "cc-00000000-0000-0000-0000-000000000008")
    monkeypatch.setattr(oc_seat.oc_claude, "start", claude)
    composed = {"kind": "test", "text": "offline prompt", "prompt_sha256": "a" * 64}
    monkeypatch.setattr(oc_seat, "compose_quick_prompt", lambda a: composed)
    monkeypatch.setattr(oc_seat, "compose_cast_prompt", lambda a: composed)
    seen["monkeypatch"] = monkeypatch
    return seen


def start_path(runtime, path, *, title=None, agent=None, program="[ap:PROG]"):
    """Drive the actual starters, not a second implementation of their title construction."""
    kw = {"socket": "[ap:SOCKET]", "program": program, "title": title}
    runtime["monkeypatch"].setattr(oc_seat, "seat_backend", lambda *a: "claude" if "claude" in path else "opencode")
    if path.startswith("quick") and path != "quick-fork":
        return oc_seat.start_quick(agent=agent or ("quick-opus55-high" if "claude" in path else "quick-ds41-flash"),
                                   helper="helper" in path, **kw)
    if path.startswith("dispatch"):
        return oc_seat.start_dispatch(agent=agent or ("opus55" if "claude" in path else "sol61-xhigh"),
                                      lead="lead" in path, **kw)
    if path == "quick-fork":
        return oc_seat.start_quick_fork(source="ses_manager", before="msg_before", **kw)
    base = {"id": "ses_base", "time": {}, "metadata": {"role": "helper" if "helper" in path else "lead",
            "agent": agent or "sol61-xhigh", "model": "openai/gpt-6.1-sol", "program": program}}
    runtime["monkeypatch"].setattr(oc_seat, "base_session", lambda b: base)
    return oc_seat.cmd_fork(SimpleNamespace(base="sb-test", socket=kw["socket"], title=title, parent_seat=None,
                                           no_wait=True, timeout=1))


@pytest.mark.parametrize("name,agent,path,hint", CORPUS)
def test_real_socket_names_say_what_the_seat_is_doing(runtime, name, agent, path, hint):
    runtime["name"] = "[ap:SOCKET] " + name
    start_path(runtime, path, agent=agent)
    marker = dict(PATHS)[path]
    assert runtime["titles"] == [f"[ap:PROG]-008 ▸ {marker} · [ap:SOCKET] · {hint}"]
    assert runtime["reads"] == ["[ap:SOCKET]"]
    tail = runtime["titles"][0].split("[ap:SOCKET]", 1)[1]
    for forbidden in ("@", "▸", "#", "[ap:", "ses_", "cc-", agent):
        assert forbidden not in tail


@pytest.mark.parametrize("path,marker", PATHS)
def test_every_start_path_uses_one_derivation_without_changing_its_prefix(runtime, path, marker):
    start_path(runtime, path)
    assert runtime["titles"] == [f"[ap:PROG]-008 ▸ {marker} · [ap:SOCKET] · implementer · U8 · seat session names"]
    assert runtime["reads"] == ["[ap:SOCKET]"]


@pytest.mark.parametrize("path,marker", PATHS)
@pytest.mark.parametrize("title", ["my explicit title @unchanged", ""])
def test_explicit_titles_are_byte_identical_and_do_not_read_the_socket(runtime, path, marker, title):
    runtime["name"] = AssertionError("explicit titles must not look up the socket")
    start_path(runtime, path, title=title)
    assert runtime["titles"] == [f"[ap:PROG]-008 ▸ {marker} · {title or '[ap:SOCKET]'}"]
    assert runtime["reads"] == []


@pytest.mark.parametrize("path,marker", PATHS)
@pytest.mark.parametrize("name", [RuntimeError("offline\nwith a second line"), None, "", "⚡ QUICK · HELPER · #prog-result"])
def test_failed_or_empty_socket_names_warn_once_and_still_start_with_the_old_title(runtime, capsys, path, marker, name):
    runtime["name"] = name
    start_path(runtime, path)
    assert runtime["titles"] == [f"[ap:PROG]-008 ▸ {marker} · [ap:SOCKET]"]
    assert runtime["reads"] == ["[ap:SOCKET]"]
    warnings = [line for line in capsys.readouterr().out.splitlines() if "socket title lookup" in line]
    assert len(warnings) == 1 and "keeping the socket-only title" in warnings[0]


@pytest.mark.parametrize("path,marker", [("quick", "⚡ quick worker"), ("quick-claude", "⚡ quick worker"),
                                         ("fork", "seat"), ("quick-fork", "⚡ quick fork worker")])
def test_unnumbered_and_manager_fork_prefixes_stay_as_before(runtime, path, marker):
    start_path(runtime, path, program=None)
    prefix = "Manager-Session-190 " if path == "quick-fork" else ""
    assert runtime["titles"] == [f"{prefix}▸ {marker} · [ap:SOCKET] · implementer · U8 · seat session names"]


@pytest.mark.parametrize("role", ["SPEC_AUTHOR", "strictness-pass", "RESIDENT_RECON", "PROMPT_RECON", "lead seat"])
def test_role_words_become_plain_words_without_inventing_roles(runtime, role):
    runtime["name"] = f"⚡ QUICK · {role} · U5 · writing requirements"
    start_path(runtime, "quick")
    plain = role.lower().replace("_", " ").replace("-", " ")
    assert runtime["titles"][0].endswith(f"[ap:SOCKET] · {plain} · U5 · writing requirements")


def test_phrase_is_twelve_words_and_a_single_huge_word_cannot_block_host_launch(runtime):
    runtime["name"] = "Helper · " + " ".join(f"word{i}" for i in range(30))
    start_path(runtime, "quick-claude")
    assert runtime["titles"][0].endswith("helper · " + " ".join(f"word{i}" for i in range(12)))
    runtime["name"] = "Helper · " + "x" * 5000
    start_path(runtime, "quick-claude")
    assert runtime["titles"][-1].endswith("helper · " + "x" * 119 + "…")
    assert len(runtime["titles"][-1]) < 300


@pytest.mark.parametrize("reply", ["not json", "{}", '{"match_count":0}', '{"match_count":2,"name":"wrong"}',
                                   '{"match_count":1,"name":null}', '{"success":false,"error":{}}'])
def test_unusable_resolve_responses_warn_and_do_not_prevent_a_start(monkeypatch, capsys, reply):
    # Use the real adapter here; fake only its transport, so bad JSON cannot accidentally look like a task name.
    calls = []

    class FakeWorkflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            return reply

    monkeypatch.setattr(oc_seat, "Workflowy", FakeWorkflowy)
    assert oc_seat.socket_title("[ap:SOCKET]", None, agent="a") == "[ap:SOCKET]"
    assert calls == [("node", "resolve", {"node_handle": "[ap:SOCKET]"})]
    assert capsys.readouterr().out.count("socket title lookup") == 1


def test_socket_lookup_reads_only_the_name_once_and_passes_the_handle_directly(monkeypatch):
    calls = []

    class FakeWorkflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            return json.dumps({"match_count": 1, "uuid": "test", "name": "[ap:SOCKET] Helper · title consumers sweep"})

    monkeypatch.setattr(oc_seat, "Workflowy", FakeWorkflowy)
    assert oc_seat.socket_title("[ap:SOCKET]", None, agent="agent") == "[ap:SOCKET] · helper · title consumers sweep"
    assert calls == [("node", "resolve", {"node_handle": "[ap:SOCKET]"})]


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_boom_worker_roster_keeps_the_task_phrase_readable_on_both_backends(monkeypatch, capsys, backend):
    """The old 70-character roster crop left only 'Fi…' of this real findings-auditor task phrase."""
    import oc_claude_view
    import oc_view
    parent = "ses_parent0001" if backend == "opencode" else "cc-00000000-0000-0000-0000-000000000001"
    child = "ses_helper0002" if backend == "opencode" else "cc-00000000-0000-0000-0000-000000000002"
    title = "[ap:Q2M7XJ]-003 ▸ ⚡ quick helper · [ap:SOCKET] · findings auditor · Findings · wave 62a475b"
    records = [{"id": parent, "title": "[ap:Q2M7XJ]-003 ▸ seat · [ap:PARENT]", "agent": "sol61-xhigh",
                "time": {}, "metadata": {"kind": "seat", "program": "[ap:Q2M7XJ]"}},
               {"id": child, "title": title, "agent": "quick-sol61-fast-xhigh", "time": {},
                "metadata": {"kind": "helper", "quick": True, "parent_seat": parent,
                             "program": "[ap:Q2M7XJ]", "socket": "[ap:SOCKET]"}}]
    if backend == "claude":
        for record in records:
            record.update(backend="claude", claude={"phase": "done", "reasons": []})
    monkeypatch.setattr(oc_view, "oc_sessions", lambda: records if backend == "opencode" else [])
    monkeypatch.setattr(oc_view, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_view, "history", lambda sid: [])
    monkeypatch.setattr(oc_claude_view, "inventory", lambda: {
        "ok": True, "sessions": records if backend == "claude" else [], "status": {}, "note": "offline host"})
    args = SimpleNamespace(program=[], title=[], sid=[parent], recent=0, bytes=5000, full=False, detail=False,
                           conductors=3, finished=5, lines=10, lines_explicit=False, tab="BOOM", modal="navigator",
                           tags=None, workers="all", no_modal=True, no_workflowy=True, show_tools=False)
    assert asyncio.run(oc_view.run_selected(args)) == 0
    roster = next(line for line in capsys.readouterr().out.splitlines() if f"· {child} ·" in line)
    assert title in roster
