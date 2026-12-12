"""The Claude Code Conductor (overnight build U2a), offline: the backend-neutral registry binding (decision D4) and every
reader of it, oc_launch's Claude path end to end (reserve or adopt → launch with labels → verify before the ignition →
acknowledged → bind `execution:`), self-resume (a new id under a new number) against crash resume (the host resumes the
same id and the row stays bound), the one-active rule across both backends, the closed rows leaving the live root for
its writable sessions archive, and the old OpenCode rows and launches unchanged. A fake Workflowy holds the root note
and that archive, a scripted fake host stands in for the Claude host, and OpenCode is patched: nothing reaches a live
service."""
import asyncio
import functools
import io
import json
import re
import shlex
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

import oc_backend
import oc_card
import oc_binding
import oc_claude
import oc_common
import oc_doorbell
import oc_launch
import oc_kimi_seats
import oc_meta
import oc_quick
import oc_registry
from oc_pins import SessionPins
import oc_seal
import oc_steer
from claude_headless import seat_prompt as sp
from test_oc_claude import FakeHost, eid_of, live

PROG = "[ap:PROG01]"
AUTH = "[ap:AUTH01]"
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


def root_note(rows: str = OLD_ROW) -> str:
    return ("A program root.\n\n```yaml\nprogram_interface:\n  schema_version: 1\n  seeded_by: human\n  seed: {kind: job}\n"
            "  seal: null\n  sessions:\n" + rows + "```\n")


RESERVED_ROW = (
    "    - number: 2\n"
    "      opencode_session_id: null   # reserved by hand at seeding\n"
    "      entry_action: resume\n"
    "      human_present: false\n"
    f"      authority: \"{AUTH}\"\n"
    "      state: registered\n"
    "      report: null\n"
    "      briefs: []\n")


class FakeWorkflowy:
    """The program root and its writable Conductor sessions archive.

    `note` is always the ROOT note (tests read and assign it directly); `notes` holds every other node the registry
    move touches, and `read_note` serves any handle. Edits are exact single-hit search/replace, like node.edit; the
    archive is created by `point.capture` and grown with `node.append_note`, as the real registry does.
    """

    _archive_ids = 0

    def __init__(self, note: str):
        self.name = f"[name: not editable] {PROG} 🧪 PROGRAM: Claude Conductor test — scratch"
        self.note = note
        self.notes = {}
        self.edits = []
        self.writes = []
        self.archive_handle = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        if self._is_root(handle):
            return self.name, self.note
        return f"{handle} {self.notes[handle]['name']}", self.notes[handle]['note']

    @staticmethod
    def _is_root(handle):
        """The program root however its handle is cased ([ap:prog01] is the same node as [ap:PROG01])."""
        return str(handle).upper() == PROG.upper()

    async def children(self, handle):
        if self._is_root(handle) and self.archive_handle:
            return [{"uuid": self.archive_handle, "name": self.notes[self.archive_handle]["name"]}]
        return []

    async def call(self, family, verb, params):
        if (family, verb) == ("anchor", "point.capture"):
            assert self._is_root(params["parent_handle"])
            FakeWorkflowy._archive_ids += 1
            handle = f"[ap:ARCV{FakeWorkflowy._archive_ids:02d}]"
            self.notes[handle] = {"name": params["name"], "note": params["content"]}
            self.archive_handle = handle
            self.writes.append(("capture", handle))
            return json.dumps({"success": True, "ap_id": handle, "detail": {"ap_id": handle}})
        if (family, verb) == ("node", "append_note"):
            self.notes[params["node_handle"]]["note"] += params.get("separator", "\n") + params["text"]
            self.writes.append(("append_note", params["node_handle"]))
            return json.dumps({"success": True})
        assert (family, verb) == ("node", "edit")
        handle = params["node_handle"]
        current = self.note if self._is_root(handle) else self.notes[handle]["note"]
        assert current.count(params["note_search"]) == 1
        updated = current.replace(params["note_search"], params["note_replace"], 1)
        if self._is_root(handle):
            self.note = updated
        else:
            self.notes[handle]["note"] = updated
        self.edits.append(params)
        self.writes.append(("edit", handle))
        return json.dumps({"success": True})


def seed_engine(note: str, *, live=(), program: str = PROG) -> None:
    """W4-A: seed the test's engine store the way production reads it.

    The program's `program_interface.sessions` rows land in ``seats_tenures`` (the one authority), and each name in
    ``live`` is indexed as a running Conductor card so Meta's holder evidence reads it as live; the closed backends'
    cursors keep the index's coverage readable (a never-read source would make every holder UNKNOWN).
    """
    from fixtures.w1_fixtures import make_card1, prepare_file_store, seed_tenures_from_note
    from engine.meta import _lifecycle, index
    store = prepare_file_store()
    with store.write("seats") as tx:
        tx.execute("DELETE FROM seats_tenures")
        seed_tenures_from_note(tx, note, program)
    with store.write("meta") as tx:
        rows = []
        for sid in live:
            card = make_card1(sid, phase="running", program=program, role="conductor")
            rows.append(_lifecycle({"id": sid, "facts": {"card1": card}, "program": program, "role": "conductor",
                                    "backend": "opencode" if sid.startswith("ses_") else "claude", "created": 1.0,
                                    "recency": 1.0, "updated_at": 1.0, "busy": 0, "tracked": 1, "archived": 0,
                                    "place": "UNPLACED"}, now=1.0))
        if rows:
            index.put_sessions(tx, rows)
        for backend in ("claude", "opencode", "antigravity", "workflowy"):
            index.set_cursor(tx, backend, "0", now=1.0)
        index.set_cursor(tx, "opencode.history", "0", now=1.0)
    store.close()


def index_live(sid: str, program: str = PROG) -> None:
    """Index one live Conductor session the way the keeper's Meta step would (a launched session's holder evidence)."""
    from fixtures.w1_fixtures import make_card1, prepare_file_store
    from engine.meta import _lifecycle, index
    store = prepare_file_store()
    with store.write("meta") as tx:
        card = make_card1(sid, phase="running", program=program, role="conductor")
        index.put_sessions(tx, [_lifecycle({"id": sid, "facts": {"card1": card}, "program": program,
                                            "role": "conductor",
                                            "backend": "opencode" if sid.startswith("ses_") else "claude",
                                            "created": 1.0, "recency": 1.0, "updated_at": 1.0, "busy": 0,
                                            "tracked": 1, "archived": 0, "place": "UNPLACED"}, now=1.0)])
        for backend in ("claude", "opencode", "antigravity", "workflowy"):
            index.set_cursor(tx, backend, "0", now=1.0)
        index.set_cursor(tx, "opencode.history", "0", now=1.0)
    store.close()


def index_gone(sid: str, program: str = PROG) -> None:
    """Index a session every backend has proved gone (the keeper's own gone card): ended, never unknown."""
    from fixtures.w1_fixtures import make_card1, prepare_file_store
    from engine.meta import _lifecycle, index
    store = prepare_file_store()
    with store.write("meta") as tx:
        card = make_card1(sid, phase="gone", program=program, role="conductor", owner_gone=True)
        index.put_sessions(tx, [_lifecycle({"id": sid, "facts": {"card1": card}, "program": program,
                                            "role": "conductor",
                                            "backend": "opencode" if sid.startswith("ses_") else "claude",
                                            "created": 1.0, "recency": 1.0, "updated_at": 1.0, "busy": 0,
                                            "tracked": 1, "archived": 0, "place": "UNPLACED"}, now=1.0)])
        for backend in ("claude", "opencode", "antigravity", "workflowy"):
            index.set_cursor(tx, backend, "0", now=1.0)
        index.set_cursor(tx, "opencode.history", "0", now=1.0)
    store.close()


def reseed(env, note: str | None = None, *, live=()) -> None:
    """A test that reshapes the root note reshapes the tenure authority with it (the note is the fixture's source)."""
    seed_engine(env.wf.note if note is None else note, live=live)


class ConductorHost(FakeHost):
    """FakeHost whose launch record also carries what a real host's does for a Conductor."""

    def m_launch(self, native_uuid, **p):
        super().m_launch(native_uuid, **p)
        eid = "cc-" + native_uuid
        index_live(eid, p.get("program") or PROG)
        self.records[eid].update(program=p.get("program"), context_target=p.get("context_target"), cwd=p.get("cwd"),
                                 agent=p.get("agent"))
        self.system_prompt = p.get("system_prompt")
        return dict(self.records[eid])


@pytest.fixture(autouse=True)
def _clear_registry_cache():
    """W4-A retired the archive reader and its process cache; there is nothing to clear between tests."""
    yield


@pytest.fixture
def env(tmp_path, monkeypatch):
    """One fake Workflowy (root + its sessions archive), one fake Claude host, OpenCode with no sessions; the creation
    calls refuse unless a test installs them (a Claude launch must never create an OpenCode session)."""
    host = ConductorHost(tmp_path)
    wf = FakeWorkflowy(root_note())
    # W4-A: the root's pre-cutover registry lands in the one tenure authority, so the launch reads history from it.
    seed_engine(wf.note)
    star_path = tmp_path / 'library' / 'app-marks' / 'session-pins.json'
    config = tmp_path / 'history-settings.json'
    config.write_text(json.dumps({'library_dir': str(tmp_path / 'library'), 'lock_dir': str(tmp_path / 'locks')}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    ns = SimpleNamespace(host=host, wf=wf, sessions=[], status={}, created=[], cards=[], pins=SessionPins(star_path))
    async def card(wf, root, **kwargs):
        ns.cards.append((root, kwargs))
    monkeypatch.setattr(oc_card, 'write_birth', card)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_claude, "start", functools.partial(oc_claude.start, sleep=lambda s: None))
    monkeypatch.setattr(oc_launch, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_common, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: wf)   # the sync full reader stays offline too
    monkeypatch.setattr(oc_launch, "oc_sessions", lambda: ns.sessions)
    monkeypatch.setattr(oc_launch, "oc_status", lambda: (True, dict(ns.status)))
    monkeypatch.setattr(oc_common, "oc_sessions", lambda **k: ns.sessions)
    monkeypatch.setattr(oc_launch, "CONDUCTOR_CWD", str(tmp_path))
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: env_meta(ns))   # the real Meta over this env's facts
    from engine.room import Room

    def opened(cls, path=None):
        """W1-F3: the launch/preflight path asks Room.policy/program/blocker; serve that Room over this env's Meta."""
        meta = oc_meta.open_meta()
        return Room.over(meta.store, meta=meta, seats=meta.seats, clock=meta.clock)
    monkeypatch.setattr(Room, "open", classmethod(opened))

    def refuse(*a, **k):
        raise AssertionError("an OpenCode session call was made")
    for name in ("oc_create_session", "oc_prompt", "confirm_prompt", "oc_update_session", "oc_request"):
        monkeypatch.setattr(oc_launch, name, refuse)
    return ns


def env_meta(env, *, silent=()):
    """The real Meta over this environment, with constructor-valid card/1 Catalog evidence for LG-18."""
    from test_engine_meta import meta_over
    from fixtures.w1_fixtures import make_card1
    cards = [{"id": eid, "labels": rec.get("labels") or {}, "role": rec.get("role"), "socket": rec.get("socket"),
              "archived": bool(rec.get("archived")), "created": rec.get("first_launched_at"), "state": rec.get("state"),
              "busy": bool(rec.get("primary_turn_open")),
              "waiting": bool(rec.get("background_tasks")) and not rec.get("primary_turn_open"),
              "card1": make_card1(eid, runtime="claude", labels=rec.get("labels"), role=rec.get("role"),
                                  program=rec.get("program"), socket=rec.get("socket"),
                                  owner_gone=rec.get("owner") == "gone", archived=bool(rec.get("archived")),
                                  phase=("unknown" if rec.get("owner") == "unknown" else
                                         "starting" if rec.get("state") in ("launching", "initializing") else
                                         "recovering" if rec.get("pending_recovery") else
                                         "running" if rec.get("primary_turn_open") else
                                         "waiting" if rec.get("background_tasks") else "done"))}
             for eid, rec in env.host.records.items()]
    from fixtures.w1_fixtures import prepare_file_store, registry_rows
    root = {"name": f"{PROG} 🧰 PROGRAM: Claude program", "note": env.wf.note,
            "registry": registry_rows(env.wf.note)}
    meta = meta_over(roots={PROG: root}, opencode=list(env.sessions or []), claude=cards, silent=silent,
                     store=prepare_file_store())      # the same store the CLI reads: tenures are the authority
    meta.feeds["opencode"].busy = {sid for sid, state in (env.status or {}).items() if state == "busy"}
    return meta


def live_predecessor(env, sid="ses_old1", n=1):
    """A self-resume runs inside its live predecessor: row -00n's OpenCode session is on the server, stamped with its
    program as oc_launch stamps every Conductor (opencode_conductor_metadata), and its row is open, as a live
    Conductor's row is until its successor is bound, so Meta reads it as the program's Conductor (R9 as amended,
    [ap:S0QDQS]: the newest bound row, if live)."""
    env.sessions.append({"id": sid, "title": f"{PROG}-{n:03d} · x", "agent": "conductor",
                         "metadata": {"kind": "conductor", "program": PROG, "conductor_n": n}})
    head = f"    - number: {n}\n"
    at = env.wf.note.find(head)
    if at >= 0:
        end = env.wf.note.find("    - number:", at + len(head))
        block = env.wf.note[at:end if end >= 0 else len(env.wf.note)]
        env.wf.note = env.wf.note.replace(block, block.replace("      state: stopped\n", "      state: running\n"), 1)
    reseed(env, live=[sid])


def args(**kw):
    base = dict(program=PROG, seeded=False, resume=True, brief=[], authority=AUTH, model="anthropic/claude-opus-5-5",
                self_resume=False, variant="xhigh", target=None, quick=False, human_present=False, name=None,
                force=False, dry_run=False)
    base.update(kw)
    return SimpleNamespace(**base)


def launch(**kw) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_launch.run(args(**kw)))
    return code, out.getvalue()


def refused(**kw) -> tuple[object, str]:
    out = io.StringIO()
    with redirect_stdout(out), pytest.raises(SystemExit) as e:
        asyncio.run(oc_launch.run(args(**kw)))
    return e.value.code, out.getvalue()


@pytest.mark.parametrize("inherit", [False, True])
def test_model_ruling_precedes_registry_writes_for_explicit_and_inherited_conductors(env, monkeypatch, inherit):
    import gpt62_launch_guard as guard
    monkeypatch.setattr(guard, "WARNING_ONLY", False)
    monkeypatch.delenv("OC_ALLOW_GPT62", raising=False)
    env.wf.note = root_note(OLD_ROW.replace("gpt-6.1-sol", "gpt-6.2-sol"))
    live_predecessor(env)
    code, _ = refused(model=None if inherit else "openai/gpt-6.2-sol", self_resume=inherit, target=0.7)
    assert "openai/gpt-6.1-sol#xhigh" in code
    assert not env.wf.writes and not env.created


def kimi_count(n=4, predecessor=None):
    return {"known": True, "seats": [
        {"id": predecessor if predecessor and i == 0 else f"ses_kimi_{i}",
         "program": PROG if predecessor and i == 0 else f"[ap:OTHER{i}]", "role": "Conductor"}
        for i in range(n)]}


def fake_opencode_launch(env, monkeypatch):
    def create(**kw):
        record = {**kw, "id": "ses_new_kimi"}
        env.created.append(record)
        env.sessions.append(record)
        index_live("ses_new_kimi", PROG)
        return 200, record
    def get(method, path, *_a, **_kw):
        assert method == "GET"
        return 200, next(s for s in env.sessions if path.endswith("/" + s["id"]))
    monkeypatch.setattr(oc_launch, "oc_create_session", create)
    monkeypatch.setattr(oc_launch, "oc_request", get)
    monkeypatch.setattr(oc_launch, "oc_prompt", lambda *_a, **_kw: (200, {"id": "msg_kimi"}))
    monkeypatch.setattr(oc_launch, "confirm_prompt", lambda *_: ("delivered", "fixture input delivered"))


@pytest.mark.parametrize("mode", ["seeded", "resume"])
def test_kimi_conductor_refuses_before_registry_writes_even_with_force(env, tmp_path, monkeypatch, mode):
    monkeypatch.setattr(oc_kimi_seats, "LOCK_PATH", tmp_path / "kimi.lock")
    calls = []
    monkeypatch.setattr(oc_kimi_seats, "read_count", lambda: calls.append(1) or kimi_count())
    code, out = refused(model="kimi-code-plan-global/k3.1-pro", variant="max", force=True,
                        seeded=mode == "seeded", resume=mode == "resume")
    assert code == 10 and calls == [1]
    assert "4 open seats, limit 4" in out and "sol61-max (--model openai/gpt-6.1-sol --variant max)" in out
    assert not env.wf.writes and not env.created


@pytest.mark.parametrize("self_resume", [False, True])
def test_kimi_conductor_handoff_excludes_the_same_program_predecessor(env, tmp_path, monkeypatch, self_resume):
    model = "kimi-code-plan-global/k3.1-pro"
    env.wf.note = root_note(OLD_ROW.replace("openai/gpt-6.1-sol variant high", model + " variant max"))
    if self_resume:
        env.wf.note = env.wf.note.replace("state: stopped", "state: running")
    reseed(env, live=["ses_old1"])
    env.sessions.append({"id": "ses_old1", "agent": "conductor",
                         "model": {"providerID": "kimi-code-plan-global", "id": "k3.1-pro", "variant": "max"},
                         "metadata": {"kind": "conductor", "program": PROG}})
    env.status["ses_old1"] = "busy"
    fake_opencode_launch(env, monkeypatch)
    monkeypatch.setattr(oc_kimi_seats, "LOCK_PATH", tmp_path / "kimi.lock")
    calls = []
    monkeypatch.setattr(oc_kimi_seats, "read_count", lambda: calls.append(1) or kimi_count(predecessor="ses_old1"))
    code, out = launch(model=None if self_resume else model, variant=None if self_resume else "max",
                       self_resume=self_resume, target=.7, force=not self_resume)
    assert code == 0, out
    assert calls == [1] and len(env.created) == 1
    assert env.created[0]["model"] == {"providerID": "kimi-code-plan-global", "id": "k3.1-pro", "variant": "max"}


def test_unknown_kimi_count_admits_and_dry_run_full_count_writes_nothing(env, tmp_path, monkeypatch):
    monkeypatch.setattr(oc_kimi_seats, "LOCK_PATH", tmp_path / "kimi.lock")
    monkeypatch.setattr(oc_kimi_seats, "read_count", kimi_count)
    code, out = launch(model="kimi-code-plan-global/k3.1-pro", variant="high", dry_run=True)
    assert code == 0 and "A real launch would refuse" in out and not env.wf.writes
    fake_opencode_launch(env, monkeypatch)
    monkeypatch.setattr(oc_kimi_seats, "read_count", lambda: {"known": False})
    code, out = launch(model="kimi-code-plan-global/k3.1-pro", variant="max")
    assert code == 0, out
    assert out.count("Kimi Code open count unknown") == 1 and len(env.created) == 1


def tenures(program: str = PROG) -> dict:
    """W4-A: the authoritative Conductor rows (``seats_tenures``) in the registry-row spelling the cases assert on."""
    out = {}
    for row in oc_launch.tenures_for_launch(program):
        row = dict(row)
        row.setdefault("report", row.get("report_ap"))
        row["opencode_session_id"] = (row.get("session")
                                      if str(row.get("session") or "").startswith("ses_") else None)
        out[int(row["number"])] = row
    return out


def rows_of(note: str) -> dict:
    """The root note's bounded mirror rows (at most two), in the registry-row spelling."""
    return {int(r["number"]): r for r in oc_common.extract_yaml_block(note, "program_interface").get(
        "program_interface", {}).get("sessions", [])}


# ------------------------------------------------------------------------------------ the binding (D4)

def test_row_binding_reads_both_kinds_and_old_rows_are_unchanged():
    B = oc_binding.row_binding
    assert B({"opencode_session_id": "ses_a", "state": "stopped"}) == ("opencode", "ses_a")
    assert B({"opencode_session_id": None, "state": "registered"}) is None
    assert B({"execution": {"backend": "claude", "id": eid_of(3)}}) == ("claude", eid_of(3))
    assert B({"opencode_session_id": None, "execution": {"backend": "claude", "id": eid_of(3)}}) == ("claude", eid_of(3))
    assert B({"execution": {"backend": "opencode", "id": "ses_b"}}) == ("opencode", "ses_b")
    assert B({"opencode_session_id": eid_of(4)}) == ("claude", eid_of(4))           # a cc- id hand-written there
    for bad in ({"execution": {"backend": "claude", "id": "ses_x"}}, {"execution": {"backend": "claude"}},
                {"execution": "cc-123"}, {"execution": {"backend": "claude", "id": eid_of(1)},
                                           "opencode_session_id": "ses_other"}):
        assert B(bad)[0] == "invalid" and oc_binding.row_session_id(bad) is None
        assert not oc_binding.is_reservation({**bad, "state": "registered"})          # bound to something: never free
    assert oc_binding.is_reservation({"opencode_session_id": None, "state": "registered"})
    assert oc_binding.is_reservation({"number": 3})                                   # state defaults to registered
    assert not oc_binding.is_reservation({"opencode_session_id": None, "state": "stopped"})   # legacy unknown id
    assert not oc_binding.is_reservation({"execution": {"backend": "claude", "id": eid_of(2)}, "state": "registered"})


def test_the_one_rule_reads_both_backends_and_never_past_a_row_it_cannot_read():
    from engine.meta import rules
    rows = rules.tenures([{"number": 1, "opencode_session_id": "ses_a"},
                          {"number": 2, "execution": {"backend": "claude", "id": eid_of(2)}},
                          {"number": 3, "opencode_session_id": None}])

    def live(claude):
        return lambda sid: claude if sid.startswith("cc-") else sid == "ses_a"
    assert rules.conductor_now(rows, live(True))[0]["number"] == 2
    assert rules.conductor_now(rows, live(False))[0] is None                         # never the older -001
    found, why = rules.conductor_now(rows, live(None))                                # the host silent: UNKNOWN
    assert found is None and why.startswith("UNKNOWN: row -002")                     # never the older -001


def test_claude_live_checker_never_calls_a_silent_host_gone(tmp_path, monkeypatch):
    host = FakeHost(tmp_path, live(2))
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    check = oc_common.claude_live_checker()
    assert check(eid_of(2)) and not check(eid_of(9))
    def down(*a, **k):
        raise oc_backend.SeatError("❌ no Claude host", oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "connect", down)
    sock = tmp_path / "host.sock"
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(sock))
    assert oc_common.claude_live_checker()(eid_of(9)) is None                          # no socket file: UNKNOWN
    sock.write_text("")
    assert oc_common.claude_live_checker()(eid_of(9)) is None                          # a silent host: UNKNOWN (R9)


# ------------------------------------------------------------------------------------ the Claude path end to end

def test_claude_conductor_launch_reserves_launches_verifies_ignites_and_binds(env):
    before_old_row = env.wf.note[env.wf.note.index("    - number: 1"):env.wf.note.index("    - number: 1") + len(OLD_ROW)]
    code, out = launch(target=0.4, name="scratch", json=True)
    assert code == 0, out
    rec = next(iter(env.host.records.values()))
    eid = rec["execution_id"]
    p = env.host.launched
    assert (p["role"], p["cwd"], p["model"], p["effort"], p["agent"], p["program"], p["context_target"]) == (
        "conductor", oc_launch.CONDUCTOR_CWD, "claude-opus-5-5", "xhigh", "conductor", PROG, 0.4)
    assert p["socket_handle"] is None and p["parent"] is None
    labels = p["labels"]
    assert labels["title"] == f"{PROG}-002 · scratch" and labels["kind"] == "conductor" and labels["registry_n"] == 2
    assert labels["model_ref"] == "anthropic/claude-opus-5-5#xhigh" and labels["quick_program"] is False
    assert env.host.system_prompt == sp.compose_conductor_prompt()["text"]            # the composed replace-mode prompt
    assert env.host.sent == [oc_launch.compose_ignition(
        PROG, True, 2, False, [], "anthropic/claude-opus-5-5", "xhigh")]     # the same ignition, stamp included
    rows = tenures()
    assert oc_binding.row_binding(rows[2]) == ("claude", eid)
    assert rows[2]["tenure_state"] == "open"
    mirror = rows_of(env.wf.note)                                   # W4-A: the root carries the two-row human mirror
    assert oc_binding.row_binding(mirror[2]) == ("claude", eid) and mirror[1]["state"] == "stopped"
    assert oc_quick.launch_result(out)[0] == eid and f"sid: {eid}" in out
    assert "LAUNCHED ·" in out and "ignition acknowledged" in out and "Claude Code on Max" in out
    assert "=" * 40 not in out and "system prompt:" not in out and "authority:" not in out
    writes = env.wf.writes
    assert writes == [("edit", PROG)]                                # the bind is SQLite; the root gets the mirror only
    assert "program_interface" in env.wf.edits[0]["note_replace"]


@pytest.mark.parametrize("explicit", [False, True])
def test_claude_conductor_title_keeps_the_complete_program_label(env, explicit):
    label = "Millions of events: keep the Claude host and the Manager App fast as the stores grow"
    env.wf.name = f"[name: not editable] {PROG} 📦 PROGRAM: {label} — implementation details #prog-root"
    code, out = launch(name=label if explicit else None)
    assert code == 0, out
    assert env.host.launched["labels"]["title"] == f"{PROG}-002 · {label}"


def test_launched_by_names_whoever_runs_the_launch(env, monkeypatch):
    """A forklift (its oc.sh quick runs oc_launch with the inherited env) is found by this label (UnitSpec P8)."""
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: "claude")
    L, cc = oc_launch.launched_by, eid_of(5)
    assert L({"CC_CONTEXT_EXECUTION_ID": cc, "OPENCODE_SESSION_ID": "ses_x"}) == cc
    assert L({"CC_CONTEXT_EXECUTION_ID": "cc-1234", "OPENCODE_SESSION_ID": "ses_x"}) == "ses_x"
    assert L({"OPENCODE_SESSION_ID": "msg_x"}) is None and L({}) is None
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", cc)
    assert launch()[0] == 0
    assert env.host.launched["labels"]["launched_by"] == cc
    assert oc_launch.opencode_conductor_metadata(program=PROG, n=2, quick=True, target=None)["launched_by"] == cc
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID")
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_sol")
    assert oc_launch.opencode_conductor_metadata(program=PROG, n=2, quick=True, target=None)["launched_by"] == "ses_sol"
    monkeypatch.delenv("OPENCODE_SESSION_ID")
    assert oc_launch.claude_conductor_labels(title="t", program=PROG, n=3, entry_action="resume", quick=False,
                                             choice={"model_ref": "m", "effort": "high"},
                                              composed={"kind": "k", "prompt_sha256": "0" * 64}).get("launched_by") is None


@pytest.mark.parametrize("runtime", ["opencode", "claude"])
def test_forklift_launch_provenance_uses_its_own_runtime_when_both_ids_were_inherited(env, monkeypatch, runtime):
    cc, sid = eid_of(5), "ses_native_forklift"
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", cc)
    monkeypatch.setenv("OPENCODE_SESSION_ID", sid)
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: runtime)
    expected = sid if runtime == "opencode" else cc
    assert oc_launch.launched_by() == expected
    assert oc_launch.opencode_conductor_metadata(program=PROG, n=2, quick=True, target=None)["launched_by"] == expected
    assert oc_launch.claude_conductor_labels(title="t", program=PROG, n=3, entry_action="seeded", quick=True,
                choice={"model_ref": "m", "effort": "high"},
                composed={"kind": "k", "prompt_sha256": "0" * 64})["launched_by"] == expected


def test_quick_program_reservation_is_adopted_and_bound_by_a_claude_conductor(env):
    env.wf.note = oc_quick.root_note_text(
        root=PROG, job="[ap:JOB001]", parent="ad469515", route="fresh", map_handles=[], worker="quick-opus55-high",
        fork_from=None, before=None, authority=AUTH, state="running", worker_sid=eid_of(7),
        record=None, now="2026-10-15 12:00", day="2026-10-15")
    reseed(env)
    code, out = launch(seeded=True, resume=False, quick=True, variant="high")
    assert code == 0, out
    assert "row -001 (seeded · adopted reservation" in out
    assert len(env.wf.edits) == 2               # the adopted legacy row filled, then the canonical mirror rewrite
    assert env.host.sent[0].startswith("You are the CONDUCTOR. Read [ap:XUWU84] and follow it. Quick program at")
    rows = tenures()
    assert list(rows) == [1] and oc_binding.row_backend(rows[1]) == "claude"
    assert env.host.launched["labels"]["quick_program"] is True


@pytest.mark.parametrize("target", [None, 0.4, 0.6, 0.7])
def test_self_resume_seats_a_new_claude_id_under_a_new_number_crash_resume_keeps_the_same(env, monkeypatch, target):
    assert launch(target=target)[0] == 0
    first = tenures()[2]
    eid2 = oc_binding.row_session_id(first)
    # crash resume: the HOST resumes the same conversation (same id, next generation); the registry is untouched
    note_before = env.wf.note
    env.host.call("resume", execution_id=eid2)
    assert env.host.records[eid2]["generation"] == 2 and env.wf.note == note_before
    assert asyncio.run(oc_common.current_conductor(PROG)) == (eid2, 2)
    # the caller is busy in its own turn (it runs the command); self-resume reads model, level and target from its row
    env.host.records[eid2].update(state="ready", setting_control_pending=False, native_session_state="running")
    code, out = launch(self_resume=True, model=None, variant=None, authority=None)
    assert code == 0, out
    rows = tenures()
    eid3 = oc_binding.row_session_id(rows[3])
    assert eid3.startswith("cc-") and eid3 != eid2 and oc_binding.row_backend(rows[3]) == "claude"
    assert rows[2]["state"] == "stopped" and rows[2]["tenure_state"] == "ended"
    assert oc_binding.row_session_id(rows[2]) == eid2                                 # the predecessor stays bound
    p = env.host.launched
    assert (p["model"], p["effort"], p["context_target"]) == ("claude-opus-5-5", "xhigh", target)
    assert rows[3]["authority"] == AUTH
    assert asyncio.run(oc_common.current_conductor(PROG)) == (eid3, 3)


def test_self_resume_falls_back_to_the_host_record_when_the_comment_is_gone(env):
    assert launch()[0] == 0
    eid2 = oc_binding.row_session_id(tenures()[2])
    env.wf.note = re.sub(r"(execution: \{[^}]*\})[^\n]*", r"\1", env.wf.note)       # a hand-trimmed comment
    code, out = launch(self_resume=True, model=None, variant=None, authority=None)
    assert code == 0, out
    assert (env.host.launched["model"], env.host.launched["effort"]) == ("claude-opus-5-5", "xhigh")
    assert oc_binding.row_session_id(tenures()[3]) != eid2


def test_self_resume_never_hands_over_from_an_older_row_past_a_newer_bound_row_whose_session_is_gone(env):
    """R9 as amended ([ap:S0QDQS]): the predecessor is the program's Conductor as Meta answers it, the newest bound
    row if its session is live, never an older row. -001, open, runs the command; -002 is bound to a Claude session
    the host no longer has (a successor that died before -001's row was closed): nobody is home, so the self-resume
    refuses with nothing written (the walk-on rule handed over from -001). -001 closed or not, the same: a row's
    closed state never enters the rule."""
    eid2 = eid_of(2)
    gone = ("    - number: 2\n"
            f"      execution: {{backend: claude, id: \"{eid2}\", model: \"anthropic/claude-opus-5-5\", "
            "variant: \"xhigh\"}\n"
            "      entry_action: resume\n      human_present: false\n"
            f"      authority: \"{AUTH}\"\n      state: registered\n      report: null\n      briefs: []\n")
    env.wf.note = root_note(OLD_ROW + gone)
    live_predecessor(env)                                          # -001, open, runs the self-resume
    index_gone(eid2)                                               # -002's session is proved gone, not unknown
    assert eid2 not in env.host.records                            # -002's session is gone: the host does not have it
    for note in (env.wf.note, root_note(OLD_ROW + gone)):          # -001 open, then closed (its session still live)
        env.wf.note = note
        reseed(env, live=["ses_old1"])
        env.wf.writes.clear()
        code, out = refused(self_resume=True, authority=None, target=0.4)
        assert f"no live predecessor to resume from (the newest bound row -002 ({eid2}) has no live session)" in str(code)
        assert not env.wf.writes


# ------------------------------------------------------------------------------------ one active Conductor

@pytest.mark.parametrize("native", ["idle", "running", "requires_action"])
def test_self_resume_warns_for_a_stopped_predecessors_background_waits(env, native):
    """Successive handoffs keep the old waits and name the current successor, not an intervening stopped row."""
    code, out = launch()
    assert code == 0 and "owns its workers" not in out
    eid2 = oc_binding.row_session_id(tenures()[2])
    tasks = {"wait-a": {"description": "oc_seat.sh wait worker-a"},
             "wait-b": {"description": "oc_seat.sh wait worker-b"}}
    env.host.records[eid2].update(state="ready", setting_control_pending=False, pending_message_uuids=[],
                                 native_state_required=True, native_session_state=native, primary_turn_open=False,
                                 background_tasks=tasks)
    code, out = launch(self_resume=True)
    assert code == 0 and "owns its workers" not in out       # the caller is not an older row yet
    eid3 = oc_binding.row_session_id(tenures()[3])
    env.host.records[eid3].update(state="ready", setting_control_pending=False, native_session_state="running",
                                 primary_turn_open=True)

    code, out = launch(self_resume=True)
    assert code == 0, out
    warnings = [line for line in out.splitlines() if "owns its workers" in line]
    assert len(warnings) == 1
    assert warnings[0] == (f"⚠️ registry row -002 Claude Conductor {eid2} has only "
                           f"2 background task(s) (wait-a, wait-b); its own turn is closed; "
                           f"successor -003 ({eid3}) owns its workers")
    rows = tenures()

    assert rows[2]["state"] == rows[3]["state"] == "stopped" and oc_binding.row_session_id(rows[4])
    assert env.host.records[eid2]["background_tasks"] == tasks
    assert len(env.host.records) == 3 and len(env.host.sent) == 3 and not env.host.steered

    env.host.records[eid3].update(pending_message_uuids=[], native_session_state="idle", primary_turn_open=False)
    eid4 = oc_binding.row_session_id(rows[4])
    code, out = launch(self_resume=True)
    assert code == 0, out


@pytest.mark.parametrize("native", ["running", "requires_action"])
def test_self_resume_ignores_a_stopped_predecessors_open_native_turn(env, native):
    assert launch()[0] == 0
    eid2 = oc_binding.row_session_id(tenures()[2])
    env.host.records[eid2].update(state="ready", setting_control_pending=False, pending_message_uuids=[],
                                 native_state_required=True, native_session_state=native, primary_turn_open=True,
                                 background_tasks={"wait-a": {}})
    assert launch(self_resume=True)[0] == 0
    assert tenures()[2]["state"] == "stopped"
    note, edits, sent = env.wf.note, len(env.wf.edits), len(env.host.sent)

    code, out = refused(self_resume=True)
    assert "no second active conductor" in str(code)
    assert f"registry row -002 Claude Conductor {eid2} is still BUSY" in out
    assert "owns its workers" not in out and env.wf.note == note
    assert len(env.wf.edits) == edits and len(env.host.sent) == sent and len(env.host.records) == 2



def test_a_busy_or_recovering_claude_conductor_refuses_a_second_on_either_backend(env, monkeypatch):
    assert launch()[0] == 0
    eid2 = oc_binding.row_session_id(tenures()[2])
    rec = env.host.records[eid2]
    rec.update(state="ready", setting_control_pending=False, pending_message_uuids=[], native_session_state="running",
               primary_turn_open=True)                                            # the holder is mid-turn
    note = env.wf.note
    launched_before = len(env.host.records)
    code, out = refused(model="openai/gpt-6.1-sol", variant="high")
    assert "holder_turn_live" in out and env.wf.note == note
    from engine.room import Room
    monkeypatch.setattr(Room, "active_conductor_blocker", lambda self, *a, **k: {
        "ok": False, "data": {"blocked": None, "code": "unknown_coverage", "reason": "holder coverage unknown"}})
    code, out = refused()
    assert ("unknown" in out or "no second active conductor" in str(code)) and env.wf.note == note
    assert len(env.host.records) == launched_before


def test_a_busy_opencode_conductor_refuses_a_claude_launch_and_nothing_is_written(env):
    env.wf.note = root_note(OLD_ROW.replace("state: stopped", "state: running"))
    reseed(env)
    env.sessions = [{"id": "ses_old1", "title": f"{PROG}-001 · x"}]
    env.status = {"ses_old1": "busy"}
    note = env.wf.note
    code, out = refused()
    assert "holder_turn_live" in out and "ses_old1" in out and env.wf.note == note and not env.host.records


def test_a_silent_host_makes_a_claude_row_unknown_and_refuses_an_opencode_launch(env, monkeypatch, tmp_path):
    assert launch()[0] == 0
    note = env.wf.note
    def down(*a, **k):
        raise oc_backend.SeatError("❌ no answer", oc_backend.EXIT_UNKNOWN)
    monkeypatch.setattr(oc_claude, "connect", down)
    # W1-F3: the room's Claude feed is the one read; silence there is unknown coverage, never idle.
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: env_meta(env, silent=("claude",)))
    sock = tmp_path / "live.sock"
    sock.write_text("")
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(sock))
    code, out = refused(model="openai/gpt-6.1-sol", variant="high")
    assert "unknown" in out.lower() and env.wf.note == note


def test_a_typed_conductor_already_on_the_host_is_out_of_sync(env):
    env.host.records[eid_of(5)] = live(
        5, program=PROG, labels={"title": "Retitled stray", "kind": "conductor", "program_core": "PROG01", "registry_n": 2},
        role="conductor")
    code, _ = refused()
    assert "Claude host are OUT OF SYNC" in str(code) and not env.wf.edits
    # A title-only stray without typed program/registry_n does not match.
    stray = live(5, program=None, labels={"title": f"{PROG}-002 · stray", "kind": "conductor"}, role="conductor")
    assert not oc_launch.conductor_matches_row(stray, program=PROG, n=2, claude=True)


def quick_root(env):
    env.wf.note = oc_quick.root_note_text(
        root=PROG, job="[ap:JOB001]", parent="ad469515", route="fresh", map_handles=[], worker="quick-opus55-high",
        fork_from=None, before=None, authority=AUTH, state="running", worker_sid=eid_of(7),
        record=None, now="2026-10-15 12:00", day="2026-10-15")
    reseed(env)


def test_oc_quicks_worker_carrying_001_before_its_conductor_is_never_a_clash(env):
    """oc_quick starts its worker (titled `[ap:CORE]-001 ▸ ⚡ quick worker · …`, conductor_n=1) BEFORE the Conductor:
    on either backend that worker is not a second Conductor for row 001."""
    quick_root(env)
    env.host.records[eid_of(7)] = live(7, labels={"title": f"{PROG}-001 ▸ ⚡ quick worker · [ap:JOB001]", "kind": "seat",
                                                  "quick": True, "conductor_n": 1})
    code, out = launch(seeded=True, resume=False, quick=True, variant="high")
    assert code == 0, out
    assert "adopted reservation" in out and oc_binding.row_backend(tenures()[1]) == "claude"
    quick_root(env)                                                                    # the same with an OpenCode worker
    env.host.records.clear()
    env.host.sent.clear()
    env.sessions = [{"id": "ses_qw1", "title": f"{PROG}-001 ▸ ⚡ quick worker · [ap:JOB001]",
                     "metadata": {"kind": "seat", "quick": True, "program": PROG, "conductor_n": 1}}]
    code, out = launch(seeded=True, resume=False, quick=True, variant="high")
    assert code == 0, out
    assert "adopted reservation" in out and "already carries" not in out


@pytest.mark.parametrize("where", ["claude", "opencode", "claude-retitled"])
def test_a_real_conductor_carrying_the_typed_row_still_refuses(env, where):
    quick_root(env)
    if where in ("claude", "claude-retitled"):
        title = "Completely renamed" if where == "claude-retitled" else f"{PROG}-001 · stray"
        env.host.records[eid_of(5)] = live(
            5, program=PROG, labels={"title": title, "kind": "conductor", "program_core": "PROG01", "registry_n": 1},
            role="conductor")
    else:
        env.sessions = [{"id": "ses_c1", "title": "Renamed conductor",
                         "metadata": {"kind": "conductor", "program": PROG, "conductor_n": 1}}]
    note = env.wf.note
    code, out = refused(seeded=True, resume=False, quick=True, variant="high")
    want = "already carries" if where == "opencode" else "labelled as row -001's Conductor"
    assert "OUT OF SYNC" in str(code) and want in out and env.wf.note == note and not env.wf.edits
    # Title-only OpenCode session without typed metadata does not falsely clash.
    assert not oc_launch.conductor_matches_row({"id": "ses_old", "title": f"{PROG}-001 · stray", "metadata": {}},
                                               program=PROG, n=1, claude=False)


def test_conductor_like_counts_conductors_and_unlabelled_sessions_only():
    assert oc_launch.conductor_like("conductor") and oc_launch.conductor_like(None)
    assert oc_launch.conductor_like(None, "conductor")
    assert not oc_launch.conductor_like("seat", "conductor")  # registered non-Conductor identity wins
    assert not oc_launch.conductor_like("conductor_fork", "conductor")
    assert oc_launch.conductor_like("seat", "worker", "conductor")  # native Neon standing-role branch
    assert not any(oc_launch.conductor_like(k, "worker") for k in ("seat", "worker", "helper", "warm"))


def test_two_reservations_or_an_unreadable_binding_refuse(env):
    env.wf.note = root_note(OLD_ROW.replace("ses_old1", "null").replace("state: stopped", "state: registered")
                            + RESERVED_ROW)
    reseed(env)
    code, out = refused()
    assert "more than one reservation" in str(code) and "no session bound" in out
    env.wf.note = root_note(OLD_ROW + RESERVED_ROW.replace("opencode_session_id: null   # reserved by hand at seeding",
                                                           "execution: {backend: claude}"))
    reseed(env)
    code, out = refused()
    assert "OUT OF SYNC" in str(code) and "unreadable binding" in out and not env.wf.edits


# ------------------------------------------------------------------------------------ before anything is written

def test_dry_run_and_the_admission_checks_write_nothing(env, monkeypatch, tmp_path):
    code, out = launch(dry_run=True)
    assert code == 0 and "DRY RUN" in out and not env.wf.edits and not env.host.records
    assert "backend: CLAUDE CODE on Max" in out and "conductor composer" in out and '"kind": "conductor"' in out
    code, out = refused(variant=None)                                                   # a Claude effort is required
    assert code == oc_backend.EXIT_ERROR and "no thinking level" in out and not env.wf.edits
    frame = {"status": "allowed", "unifiedWindows": {"seven_day": {"utilization": .98, "resetsAt": 4_000_000_000}}}
    env.host.records[eid_of(8)] = live(8, last_rate_limit_info=frame, last_rate_limit_cursor="id:9")
    code, _ = refused()
    assert code == oc_backend.EXIT_QUOTA and not env.wf.edits
    code, out = launch(dry_run=True)                                                    # a dry run reports it instead
    assert code == 0 and "a real launch would refuse now" in out
    # Doctrine drift (finding #2) never refuses: the dry run goes ahead, and the label carries the planted slot faults.
    drifted_agent = tmp_path / "conductor.md"
    drifted_agent.write_text("---\ndescription: test\n---\nReworded body with no matching anchors.\n",
                             encoding="utf-8")
    real_compose = sp.compose_conductor_prompt
    monkeypatch.setattr(sp, "compose_conductor_prompt", lambda **kw: real_compose(agent_source=drifted_agent, **kw))
    env.host.records.pop(eid_of(8))
    code, out = launch(dry_run=True)
    assert code == 0 and "DRY RUN" in out and not env.wf.edits
    assert '"prompt_drift": "slot_missing:native_context, slot_missing:native_conductor_wait"' in out


def test_a_claude_conductor_launches_while_opencode_is_down_unless_an_opencode_row_may_still_run(env, monkeypatch):
    """Finding #5: a Claude Conductor does not need OpenCode. With OpenCode down it launches with a warning, unless an
    OpenCode-bound registry row not marked stopped might still be running (the one-active rule needs OpenCode)."""
    def down(**_):
        raise OSError("connection refused")
    monkeypatch.setattr(oc_launch, "oc_sessions", down)
    code, out = launch(dry_run=True)
    assert code == 0 and "OpenCode is unavailable" in out and "DRY RUN" in out
    env.wf.note = env.wf.note.replace("state: stopped", "state: running", 1)     # the old OpenCode row may still run
    # W1-F3: the Room blocker owns the one-active verdict; an unreadable guard fails closed.
    reseed(env)
    from engine.room import Room
    monkeypatch.setattr(Room, "active_conductor_blocker", lambda self, *a, **k: {
        "ok": False, "data": {"blocked": None, "code": "unknown_coverage",
                              "reason": "OpenCode is unavailable; the old row cannot say it stopped"}})
    code, out = refused()
    assert "unknown" in out.lower() and not env.wf.edits


def test_a_launch_record_that_does_not_verify_is_never_ignited(env, monkeypatch):
    real = env.host.m_launch

    def wrong_title(native_uuid, **p):
        rec = real(native_uuid, **p)
        env.host.records[rec["execution_id"]]["labels"] = {**p["labels"], "title": "something else"}
        return dict(env.host.records[rec["execution_id"]])
    monkeypatch.setattr(env.host, "m_launch", wrong_title)
    code, out = launch()
    assert code == 2 and "NOT VERIFIED" in out and env.host.sent == []
    assert 2 not in tenures()                                               # the bind never ran: no tenure, no row


def test_the_switch_sends_an_anthropic_conductor_to_opencode_deliberately(env, monkeypatch):
    monkeypatch.setenv("OC_CLAUDE_BACKEND", "opencode")
    code, out = launch(dry_run=True)
    assert code == 0 and "POST /api/session body" in out and "CLAUDE CODE" not in out


# ------------------------------------------------------------------------------------ the OpenCode path, unchanged

@pytest.mark.parametrize("label", ["Claude Conductor test", "Keep every meaningful word in this long program label, including the last word"])
def test_the_opencode_launch_still_binds_opencode_session_id(env, monkeypatch, label):
    env.wf.name = f"[name: not editable] {PROG} 🧪 PROGRAM: {label} — scratch #prog-root"
    calls = []
    monkeypatch.setattr(oc_launch, "oc_create_session",
                        lambda **k: (calls.append(k), (200, {"id": "ses_new2", "title": k["title"]}))[1])
    monkeypatch.setattr(oc_launch, "oc_request", lambda m, path: (200, {
        "id": "ses_new2", "title": calls[0]["title"], "agent": "conductor",
        "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"}}))
    monkeypatch.setattr(oc_launch, "oc_prompt", lambda sid, text, **k: (200, {"id": "msg_1"}))
    monkeypatch.setattr(oc_launch, "confirm_prompt", lambda sid, mid: ("delivered", "in the history"))
    code, out = launch(model="openai/gpt-6.1-sol", variant="high", json=True)
    assert code == 0, out
    assert calls[0]["title"] == f"{PROG}-002 · {label}"
    assert oc_binding.row_binding(tenures()[2]) == ("opencode", "ses_new2")
    assert oc_binding.row_binding(rows_of(env.wf.note)[2]) == ("opencode", "ses_new2")   # the bounded mirror carries it
    assert not env.host.records
    assert oc_quick.launch_result(out)[0] == "ses_new2"
    md = calls[0]["metadata"]                       # labelled like a Claude Conductor (the pane places it by label)
    assert (md["kind"], md["program"], md["conductor_n"], md["quick_program"]) == ("conductor", PROG, 2, False)
    assert isinstance(md["manager_session"], str) and md["context_target"] is None   # every key (engine.meta.vocab)


# ------------------------------------------------------------------------------------ only launcher-created seeds

def launch_backend(env, monkeypatch, backend, before_start=lambda: None):
    """Fake either session boundary, retaining the real reservation and binding owners."""
    if backend == 'claude':
        start = oc_claude.start

        def checked_start(**kwargs):
            before_start()
            return start(**kwargs)
        monkeypatch.setattr(oc_claude, 'start', checked_start)
        return {}

    def create(**kwargs):
        before_start()
        sid = f'ses_birth{len(env.created) + 1}'
        record = {'id': sid, **kwargs}
        env.created.append(record)
        index_live(sid, PROG)
        return 200, record

    monkeypatch.setattr(oc_launch, 'oc_create_session', create)
    monkeypatch.setattr(oc_launch, 'oc_request', lambda method, path: (200, next(
        (r for r in env.created if r['id'] == path.rsplit('/', 1)[-1]), {'id': 'ses_old1', 'metadata': {}})))
    monkeypatch.setattr(oc_launch, 'oc_prompt', lambda *a, **k: (200, {'id': 'msg_birth'}))
    monkeypatch.setattr(oc_launch, 'confirm_prompt', lambda *a: ('delivered', 'in history'))
    return {'model': 'openai/gpt-6.1-sol', 'variant': 'high'}


@pytest.mark.parametrize('backend', ['claude', 'opencode'])
@pytest.mark.parametrize('dry', [False, True])
def test_job_seed_adopts_the_brief_reservation_and_never_stars_or_cards(env, monkeypatch, backend, dry):
    env.wf.note = oc_quick.root_note_text(
        root=PROG, job="[ap:JOB001]", parent="parent-uuid", route=None, map_handles=[], worker=None,
        fork_from=None, before=None, authority=AUTH, state="seeded", worker_sid=None, record=None,
        now="2026-12-04 04:00", day="2026-12-04", row="IMPL.primary", full=True, brief="[ap:BRIEF1]",
        launcher={"conversation": "ses_fork", "kind": "session", "fork": True})
    reseed(env)
    before = env.wf.note
    kw = launch_backend(env, monkeypatch, backend)
    code, out = launch(seeded=True, resume=False, brief=["[ap:BRIEF1]"], dry_run=dry, **kw)
    assert code == 0
    assert not env.cards and not env.pins.path.exists() and "★" not in out and "📇 Card" not in out
    if dry:
        assert "ADOPTING reserved row -001" in out
        assert oc_launch.compose_ignition(PROG, False, 1, False, ["[ap:BRIEF1]"],
                                          kw.get("model", "anthropic/claude-opus-5-5"),
                                          kw.get("variant", "xhigh")) in out
        assert env.wf.note == before and not env.wf.edits and not env.host.records and not env.created
    else:
        assert "row -001 (seeded · adopted reservation" in out
        assert oc_binding.row_backend(tenures()[1]) == backend
        rec = next(iter(env.host.records.values())) if backend == "claude" else env.created[0]
        labels = rec["labels"] if backend == "claude" else rec["metadata"]
        assert labels["quick_program"] is False


@pytest.mark.parametrize('backend', ['claude', 'opencode'])
@pytest.mark.parametrize('mode', ['resume', 'self-resume', 'second-seeded', 'quick', 'promoted', 'promoted-unbound', 'sealed'])
def test_launches_do_not_restar_manual_unstar(env, monkeypatch, backend, mode):
    if mode in ('quick', 'promoted', 'promoted-unbound'):
        quick_root(env)
    if mode in ('promoted', 'promoted-unbound'):
        env.wf.note = env.wf.note.replace('profile: quick', 'profile: minimal').replace('quick_state:', 'quick_history:')
    if mode == 'promoted':
        env.wf.note = env.wf.note.replace('opencode_session_id: null', 'opencode_session_id: "ses_old1"')
    if mode == 'sealed':
        env.wf.note = root_note('').replace('seal: null', 'seal: "[ap:SEAL01]"')
    reseed(env)
    env.pins.set('program:PROG01')
    env.pins.set('program:PROG01', False)  # Dan removed it: never infer birth from pin absence.
    before = env.pins.path.read_bytes()
    kw = launch_backend(env, monkeypatch, backend)
    if mode == 'self-resume':
        live_predecessor(env)
    code, out = launch(seeded=mode not in ('resume', 'self-resume'), resume=mode == 'resume',
                       self_resume=mode == 'self-resume', target=0.4, **kw)
    assert code == 0, out
    assert '★' not in out and 'was not starred' not in out
    assert env.pins.all() == {} and env.pins.path.read_bytes() == before
    assert not env.cards


@pytest.mark.parametrize('mode', ['resume', 'seeded-with-self-resume'])
def test_even_an_empty_registry_resume_is_not_a_birth(env, monkeypatch, mode):
    env.wf.note = root_note('') if mode == 'resume' else root_note()
    reseed(env)
    kw = launch_backend(env, monkeypatch, 'opencode')
    if mode != 'resume':
        live_predecessor(env)
    code, out = launch(seeded=mode != 'resume', resume=mode == 'resume', self_resume=mode != 'resume', target=0.4, **kw)
    assert code == 0 and '★' not in out and not env.pins.path.exists()


@pytest.mark.parametrize("seed", ["null", "{}", "{kind: manual}", "{state: ready}", "legacy"])
@pytest.mark.parametrize("dry", [False, True])
def test_seeded_refuses_hand_seed_before_quota_or_any_write(env, monkeypatch, seed, dry):
    env.wf.note = root_note("").replace("seed: {kind: job}", f"seed: {seed}")
    reseed(env)
    before = env.wf.note
    monkeypatch.setattr(oc_backend, "quota_guard", lambda *a, **k: pytest.fail("admission must precede quota writes"))
    code, out = refused(seeded=True, resume=False, dry_run=dry)
    assert code == (f"{PROG}: --seeded starts a program oc.sh quick created; a full program starts with "
                    "oc.sh quick --full; nothing written")
    assert not env.wf.edits and not env.cards and not env.host.records and not env.created
    assert env.wf.note == before and not env.pins.path.exists()


@pytest.mark.parametrize("flag", ["--purpose", "--owed", "--purpose-file", "--owed-file"])
def test_launch_no_longer_accepts_birth_flags(monkeypatch, capsys, flag):
    monkeypatch.setattr("sys.argv", ["oc_launch.py", PROG, "--seeded", flag, "unused"])
    with pytest.raises(SystemExit) as e:
        oc_launch.main()
    assert e.value.code == 2 and flag in capsys.readouterr().err


@pytest.mark.parametrize("self_resume", [True, False])
def test_self_resume_keeps_hold_and_card_stamp_while_real_resume_releases_both(env, tmp_path, monkeypatch, self_resume):
    import oc_allocator_queue as queue
    import oc_card
    import oc_posture as posture
    import program_cards as pc
    from test_oc_allocator_queue import Page

    assert launch()[0] == 0
    current = oc_binding.row_session_id(tenures()[2])
    env.host.records[current].update(state="ready", setting_control_pending=False, pending_message_uuids=[],
                                     native_state_required=True, native_session_state="idle", primary_turn_open=False)
    now = 1_800_000_000.0
    cards = pc.ProgramCards(tmp_path / "cards", tmp_path / "card-locks", clock=lambda: now)
    parts = pc.replace_parts({}, by="Scratch fixture", at=now - 7200, purpose="Scratch purpose",
                             result="Completed scratch work", state="done", owed=[], no_report="a scratch fixture")
    original = cards._save({"schemaVersion": pc.SCHEMA_VERSION, "core": "PROG01", "root": PROG,
                            "card": "scratch-card", "title": "Scratch program", "kind": "full", **parts,
                            "resumed_at": now - 86400, "written_at": now - 7200})
    page = Page('```yaml\nallocator_queue:\n  - program: "[ap:PROG01]"\n    words: Scratch program\n'
                '    hold: Scratch hold\n    release: resume\n    note: Scratch note\n'
                f'    held_at: "{posture.iso(now - 3600)}"\n```\n')
    held = posture.parse_queue(page.note)["entries"][0]
    monkeypatch.setattr(oc_card, "ProgramCards", lambda: cards)

    async def event(program, args, **kwargs):
        await queue.lifecycle(page, program, args, page="[ap:SCRTCH]", **kwargs)

    monkeypatch.setattr(queue, "event", event)
    assert launch(self_resume=self_resume)[0] == 0
    card = cards.load(PROG)
    assert posture.parse_queue(page.note)["entries"][0]["held"] is self_resume
    assert posture.hold_release(held, card, set(), now)[0] is not self_resume
    if self_resume:
        assert card == original  # No new quiet-drift grace or Result supersession, even for a done card.
        assert not page.edits
    else:
        assert card["resumed_at"] == now > card["result"]["at"]
        assert page.edits  # The real lifecycle writer lifted the hold, not just a mocked hook.


def test_keep_hold_resume_keeps_the_hold_and_the_backstop_agrees(env, tmp_path, monkeypatch):
    import time
    import oc_allocator_queue as queue
    import oc_card
    import oc_posture as posture
    import program_cards as pc
    from test_oc_allocator_queue import Page

    assert launch()[0] == 0
    current = oc_binding.row_session_id(tenures()[2])
    env.host.records[current].update(state="ready", setting_control_pending=False, pending_message_uuids=[],
                                     native_state_required=True, native_session_state="idle", primary_turn_open=False)
    now = time.time()  # the card's clock; the writer re-dates the hold after this stamp
    cards = pc.ProgramCards(tmp_path / "cards", tmp_path / "card-locks", clock=lambda: now)
    parts = pc.replace_parts({}, by="Scratch fixture", at=now - 7200, purpose="Scratch purpose",
                             result="Completed scratch work", state="done", owed=[], no_report="a scratch fixture")
    cards._save({"schemaVersion": pc.SCHEMA_VERSION, "core": "PROG01", "root": PROG, "card": "scratch-card",
                 "title": "Scratch program", "kind": "full", **parts, "resumed_at": now - 86400,
                 "written_at": now - 7200})
    page = Page('```yaml\nallocator_queue:\n  - program: "[ap:PROG01]"\n    words: Scratch program\n'
                '    hold: Scratch hold\n    release: resume\n'
                f'    held_at: "{posture.iso(now - 3600)}"\n```\n')
    monkeypatch.setattr(oc_card, "ProgramCards", lambda: cards)

    async def event(program, args, **kwargs):
        await queue.lifecycle(page, program, args, page="[ap:SCRTCH]", **kwargs)

    monkeypatch.setattr(queue, "event", event)
    assert launch(keep_hold=True)[0] == 0
    kept, card = posture.parse_queue(page.note)["entries"][0], cards.load(PROG)
    assert kept["held"] and card["resumed_at"] == now
    assert posture.parse_moment(kept["held_at"]) >= now
    assert posture.hold_release(kept, card, set(), now + 60)[0] is False


def test_bound_full_launch_ensures_queue_and_carries_resume_flags(env, monkeypatch):
    import oc_allocator_queue
    events = []
    async def event(program, args, **kw):
        events.append((program, args, kw))
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    assert launch(dry_run=True)[0] == 0 and not events
    assert launch(queue_note="Dan, 334: speed", keep_hold=True)[0] == 0
    assert events[0][0] == PROG and events[0][1].keep_hold
    assert events[0][1].queue_note == "Dan, 334: speed"
    assert events[0][2]["ensure"] and events[0][2]["resume"]
    events.clear()
    assert launch(self_resume=True, model=None, variant=None, authority=None)[0] == 0
    assert events and not events[0][2]["resume"]


def test_failed_bind_does_not_stamp_resume(env, monkeypatch):
    stamps = []
    monkeypatch.setattr(oc_launch, 'resume_card', stamps.append)
    from engine.seats import tenures as seated

    def refuse(*a, **k):
        raise seated.TenureError("bind failed")
    monkeypatch.setattr(seated, 'bind', refuse)      # W4-A: the SQLite bind is the reservation; its failure is the failed bind
    assert launch()[0] == 1 and not stamps


def u04_card(state="halted"):
    """A full program's card record for PROG in the Library the history settings name (this env's own temporary one),
    its Result in `state` written ten minutes ago, so a stamp now supersedes it. Callers stamp it through the real
    resume_card (U04 [ap:U0JGAN]: how a stamp came, resumed_how); returns the store to read it back."""
    import time
    from program_cards import ProgramCards
    at = time.time() - 600
    cards = ProgramCards()
    cards._save({"schemaVersion": 1, "core": PROG[4:-1], "root": PROG, "card": "11111111-89ab-cdef-0123-456789abcdef",
                 "title": "Claude program", "kind": "full", "purpose": {"text": "Why.", "at": at - 60, "by": "M", "rev": 1},
                 "progress": None, "result": {"text": "Waiting on Dan.", "at": at, "by": "Conductor -001", "state": state},
                 "seal_request": None, "reports": None, "owed": None, "state_seen": None, "resumed_at": None,
                 "workflowy_modified": at, "written_at": at, "source": "write"})
    return cards


def test_u04_a_launch_resume_stamps_the_card_accepted_and_a_self_resume_never_stamps(env, monkeypatch):
    """[ap:U0JGAN]'s accepted path: `oc.sh launch --resume` stamps the program's card through the real resume_card as an
    accepted resume (resumed_how accepted: it ends a card wait), whatever its Result; a --self-resume handoff stamps
    nothing. oc_launch itself is unchanged by U04."""
    import oc_allocator_queue
    async def event(program, args=None, **kw):
        pass
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    cards = u04_card("halted")
    assert launch()[0] == 0
    card = cards.load(PROG, strict=True)
    assert card["resumed_how"] == "accepted" and card["resumed_at"] > card["result"]["at"]
    stamped = (card["resumed_at"], card["resumed_how"])
    assert launch(self_resume=True, model=None, variant=None, authority=None)[0] == 0
    card = cards.load(PROG, strict=True)
    assert (card["resumed_at"], card["resumed_how"]) == stamped


# ------------------------------------------------------------------------------------ the seal state on resume

SEAL = "[ap:SEAL01]"


def seal_reading(monkeypatch, state, *, why="daemon unreachable"):
    """W4-A: the seal state is Room's answer (``sealed_now`` → ``program_core``), not a note a fake Workflowy serves."""
    import oc_seal_status
    from types import SimpleNamespace
    if state == "unknown":
        async def core(handle, *, fresh):
            raise RuntimeError(why)
    else:
        async def core(handle, *, fresh):
            sealed = "2026-12-10 10:00 UTC" if state == "sealed" else None
            return SimpleNamespace(lifecycle={"sealed": sealed, "seal": SEAL if sealed else None, "problems": []},
                                   pause={})
    monkeypatch.setattr(oc_seal_status, "program_core", core)


def seal_pointer(env, monkeypatch, state):
    """The root points at SEAL, whose own note says `state: <state>`."""
    env.wf.note = env.wf.note.replace("seal: null", f'seal: "{SEAL}"')
    root_read = env.wf.read_note
    async def read_note(handle):
        if handle == SEAL:
            return "🔒 Program Seal", f"```yaml\nprogram_seal:\n  state: {state}\n```\n"
        return await root_read(handle)
    monkeypatch.setattr(env.wf, "read_note", read_note)


@pytest.mark.parametrize("pointer", [True, False])   # pointer set, or Dock-sealed (index line, no pointer)
@pytest.mark.parametrize("mode", ["resume", "self-resume"])
def test_a_resume_of_a_program_sealed_now_refuses_and_sends_nothing(env, monkeypatch, pointer, mode):
    import oc_seal_ledger
    if pointer:
        seal_pointer(env, monkeypatch, "sealed")
    seal_reading(monkeypatch, "sealed")
    oc_seal_ledger.append("PROG01", 1, SEAL if pointer else None, "oc_seal")
    kw = dict(self_resume=True, model=None, variant=None, authority=None) if mode == "self-resume" else {}
    code, out = refused(**kw)
    assert "the program is sealed" in str(code) and "Unseal it first" in str(code)
    assert "oc.sh seal [ap:PROG01] --reopen" in str(code) and "Unseal it first" in str(code)

    assert not env.wf.edits and not env.host.records and not getattr(env.host, "sent", [])


def test_a_reopened_program_keeps_its_pointer_and_resumes(env, monkeypatch):
    import oc_seal_ledger
    seal_pointer(env, monkeypatch, "reopened")
    seal_reading(monkeypatch, "open")
    oc_seal_ledger.append("PROG01", 1, SEAL, "oc_seal")
    oc_seal_ledger.append("PROG01", 1, SEAL, "oc_seal", state="reopened")
    code, out = launch()
    assert code == 0, out
    assert oc_binding.row_binding(tenures()[2])[0] == "claude"


def test_an_unreadable_seal_note_warns_and_resumes(env, monkeypatch):
    env.wf.note = env.wf.note.replace("seal: null", f'seal: "{SEAL}"')
    root_read = env.wf.read_note
    async def read_note(handle):
        if handle == SEAL:
            raise RuntimeError("daemon unreachable")
        return await root_read(handle)
    monkeypatch.setattr(env.wf, "read_note", read_note)
    seal_reading(monkeypatch, "unknown", why="daemon unreachable")

    code, out = launch()
    assert code == 0 and "seal state unknown" in out and "daemon unreachable" in out


# ------------------------------------------------------------------------------------ the other readers

def test_oc_steer_targets_a_claude_current_conductor_and_never_falls_back(env, monkeypatch):
    assert launch()[0] == 0
    eid2 = oc_binding.row_session_id(tenures()[2])
    monkeypatch.setattr(oc_steer, "Workflowy", lambda: env.wf)
    env.sessions = [{"id": "ses_old1", "title": f"{PROG}-001 · x", "metadata": {"program": PROG}}]   # -001 is live
    target, _, _, row = asyncio.run(oc_steer.resolve_conductor(PROG, None, env.sessions))
    assert (target["backend"], target["id"], int(row["number"])) == ("claude", eid2, 2)   # U2b: steered, never -001
    with pytest.raises(SystemExit) as e:                                                # an id the host does not know
        asyncio.run(oc_steer.resolve_conductor(PROG, eid_of(1), env.sessions))
    assert "no Claude session" in str(e.value.code) and "nothing sent" in str(e.value.code)


def test_wait_shows_a_conductors_last_word_from_its_background_wake_up(tmp_path):
    """A Claude Conductor ends its first turn waiting in the background; its doorbell turn has no input of its own, so
    its result is a host `synthetic_result`. `wait` shows the ignition's result and then that last word, labelled."""
    from test_oc_claude import done_receipt
    host = FakeHost(tmp_path, live(6, role="conductor"))
    eid = eid_of(6)
    done_receipt(host, eid, text="I'm ending my turn until the waiter wakes me.")
    host.records[eid].update(last_result_cursor="g1:900",
                             synthetic_results=[{"cursor": "g1:500", "result": "an older wake-up"},
                                                {"cursor": "g1:900", "result": "The worker's Result is in; done."}])
    out = []
    assert oc_claude.wait(eid, host=host, out=out.append, sleep=lambda s: None) == oc_backend.EXIT_DONE
    text = "\n".join(out)
    assert text.index("I'm ending my turn") < text.index("after a background-task wake-up") < text.index(
        "The worker's Result is in; done.") and "an older wake-up" not in text
    host.records[eid]["last_result_cursor"] = "g1:950"                                # a newer input-tied result
    out.clear()
    oc_claude.wait(eid, host=host, out=out.append, sleep=lambda s: None)
    assert "background-task wake-up" not in "\n".join(out)


# ------------------------------------------------------------------------------------ the bind survives a dropped connection

class ReadError(Exception):
    """Stands in for httpx2.ReadError: the MCP client's POST lost its connection (2026-11-01, the seal build's bind)."""


class DroppingWorkflowy(FakeWorkflowy):
    """Counts sessions; once a call drops the connection, every later call in that session raises, as the real client's
    dead session task does, until a new session opens. `drop` = the planned failures of binding edits, in order:
    'before' (never reaches the daemon) or 'after' (the edit lands, its reply is lost)."""

    def __init__(self, source, drop=()):
        super().__init__(source.note)
        self.name = source.name
        self.notes = source.notes
        self.writes = source.writes
        self.archive_handle = source.archive_handle
        self.drop, self.sessions, self.dead, self.log = list(drop), 0, False, []

    async def __aenter__(self):
        self.sessions += 1
        self.dead = False
        return self

    async def read_note(self, handle):
        if self.dead:
            raise ReadError("the session's connection is gone")
        return await super().read_note(handle)

    async def call(self, family, verb, params):
        if self.dead:
            raise ReadError("the session's connection is gone")
        binding = "execution:" in params.get("note_replace", "") or 'opencode_session_id: "' in params.get("note_replace", "")
        self.log.append((self.sessions, "bind" if binding else "edit"))
        if binding and self.drop:
            when = self.drop.pop(0)
            if when == "after":
                await super().call(family, verb, params)
            self.dead = True
            raise ReadError("")
        return await super().call(family, verb, params)


def dropping(env, monkeypatch, *drop):
    wf = DroppingWorkflowy(env.wf, drop)
    env.wf = wf
    monkeypatch.setattr(oc_launch, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_common, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: wf)
    return wf


def bind_edits(wf) -> int:
    """Bind edits that reached the note (the fake applies an edit before an 'after' drop loses its reply)."""
    return sum(1 for p in wf.edits if "execution:" in p["note_replace"])


def test_a_connection_dropped_after_ignition_binds_on_a_fresh_session(env, monkeypatch):
    """The 2026-11-01 incident: the Conductor is created and ignited, then the bind's POST loses its connection. The
    reading session closed before the launch; the bind retries once on a fresh session and binds; nothing twice."""
    quick_root(env)
    wf = dropping(env, monkeypatch, "before")
    code, out = launch(seeded=True, resume=False, quick=True, variant="high")
    assert code == 0, out
    eid = next(iter(env.host.records))
    assert oc_binding.row_binding(tenures()[1]) == ("claude", eid)
    assert bind_edits(wf) >= 1                    # the adopted row's fill and/or the mirror rewrite, never a second Conductor
    assert len(env.host.records) == 1 and len(env.host.sent) == 1        # one Conductor, one ignition


def test_a_lost_bind_reply_is_read_back_and_never_written_twice(env, monkeypatch):
    quick_root(env)
    wf = dropping(env, monkeypatch, "after")
    code, out = launch(seeded=True, resume=False, quick=True, variant="high")
    assert code == 0, out
    assert bind_edits(wf) == 2 and len(env.host.records) == 1   # the adopted row's fill + the mirror rewrite; one Conductor
    assert oc_binding.row_backend(tenures()[1]) == "claude"


def test_a_bind_that_keeps_failing_names_the_one_way_to_finish_and_the_rerun_binds_without_a_second_conductor(
        env, monkeypatch):
    quick_root(env)
    wf = env.wf
    from engine.seats import tenures as seated
    real_bind = seated.bind
    failures = {"left": 1}

    def refuse(*a, **k):
        if failures["left"]:
            failures["left"] -= 1
            raise seated.TenureError("the store refused the compare-and-set")
        return real_bind(*a, **k)
    monkeypatch.setattr(seated, 'bind', refuse)      # W4-A: the SQLite bind is the bind the recovery re-run completes
    code, out = launch(seeded=True, resume=False, quick=True, variant="high")
    eid = next(iter(env.host.records))
    assert code == 1 and "bind FAILED" in out and f"{eid} is created and ignited" in out
    rerun = next(line.strip() for line in out.splitlines() if "oc.sh launch" in line)
    assert shlex.split(rerun)[2:5] == ["launch", PROG, "--seeded"] and "--quick" in rerun and "LAUNCHED" not in out
    assert oc_binding.is_reservation(rows_of(env.wf.note)[1])   # no SQLite tenure: the failed bind left the mirror row
    # the re-run: binds the earlier attempt's Conductor; no launch, no second ignition, no quota needed
    def no_quota(*a, **k):
        raise oc_backend.SeatError("❌ quota", oc_backend.EXIT_QUOTA)
    monkeypatch.setattr(oc_backend, "quota_guard", no_quota)
    env.host.calls.clear()
    code, out = launch(seeded=True, resume=False, quick=True, variant="high")
    assert code == 0, out
    assert "adopted session" in out and f"sid: {eid}" in out and "LAUNCHED ·" in out
    assert "launch" not in env.host.methods() and "send" not in env.host.methods()
    assert len(env.host.records) == 1 and len(env.host.sent) == 1
    assert oc_binding.row_binding(tenures()[1]) == ("claude", eid)
    assert oc_binding.row_binding(tenures()[1]) == ("claude", eid)   # the canonical mirror row carries the bind


def labelled(**kw):
    rec = live(5, role="conductor", program=PROG, requested_effort="high", last_input_uuid="msg-1",
               labels={"title": f"{PROG}-001 · ⚡ earlier", "kind": "conductor", "registry_n": 1, "program_core": "PROG01"})
    rec.update(kw)
    return rec


def test_a_lowercase_rerun_adopts_the_labelled_conductor_instead_of_starting_a_second(env):
    """The title glance compares case-sensitively; the label match does not, so `[ap:prog01]` cannot start a second."""
    quick_root(env)
    env.host.records[eid_of(5)] = labelled()
    code, out = launch(program="[ap:prog01]", seeded=True, resume=False, quick=True, variant="high")
    assert code == 0, out
    assert "launch" not in env.host.methods() and len(env.host.records) == 1
    assert oc_binding.row_binding(tenures()[1]) == ("claude", eid_of(5))


@pytest.mark.parametrize("change,why", [
    ({"last_input_uuid": None}, "no ignition was ever accepted"),
    ({"requested_effort": "max"}, "its level is 'max'"),
    ({"requested_model": "claude-fable-5-1"}, "its model is 'claude-fable-5-1'"),
    ({"program": "[ap:OTHER1]"}, "it was launched for"),
    (None, "2 Claude sessions are labelled"),
])
def test_a_labelled_conductor_a_rerun_cannot_bind_stays_out_of_sync(env, change, why):
    quick_root(env)
    env.host.records[eid_of(5)] = labelled(**(change or {}))
    if change is None:
        env.host.records[eid_of(6)] = labelled(execution_id=eid_of(6))
    note, before = env.wf.note, len(env.host.records)
    code, out = refused(seeded=True, resume=False, quick=True, variant="high")
    assert "OUT OF SYNC" in str(code) and why in out and "a re-run cannot bind it" in out
    assert env.wf.note == note and not env.wf.edits and len(env.host.records) == before
    assert "launch" not in env.host.methods()


def test_a_self_resume_whose_predecessor_mark_drops_still_lands_the_bound_successor(env, monkeypatch):
    assert launch()[0] == 0
    eid2 = oc_binding.row_session_id(tenures()[2])
    env.host.records[eid2].update(state="ready", setting_control_pending=False, native_session_state="running")
    wf = dropping(env, monkeypatch)
    real = wf.call
    async def drop_mark(family, verb, params):
        payload = params.get("note_replace", "") + params.get("text", "")
        if "handed off to" in payload:
            raise ReadError("")
        return await real(family, verb, params)
    monkeypatch.setattr(wf, "call", drop_mark)
    code, out = launch(self_resume=True, model=None, variant=None, authority=None)
    assert code == 0, out                                   # W4-A: the handoff is the SQLite tenure end, not a note move
    assert oc_binding.row_backend(tenures()[3]) == "claude"
    assert tenures()[2]["tenure_state"] == "ended" and "predecessor tenure -002 ended" in out
    assert "handed off to -003" in out


def test_oc_quick_names_the_created_conductor_and_the_one_command_that_finishes_it():
    import oc_receipt
    eid = eid_of(9)
    r_cc = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "failed", session=eid, allocation="created", ignited=False, bound=False))
    r_oc = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "failed", session="ses_abc", allocation="created", ignited=False, bound=False))
    assert oc_quick.launch_result(f"x\nCREATED {eid}\n{r_cc}\n")[:2] == (None, eid)
    assert oc_quick.launch_result(f"CREATED ses_abc\n{r_oc}\n")[:2] == (None, "ses_abc")
    assert oc_quick.launch_result("CREATED ses_abc  title: 't'")[:2] == (None, None)
    cmd = shlex.split(oc_quick.relaunch_command(PROG, "anthropic/claude-opus-5-5", "xhigh", "Dan, 244 — 'go'", "Seal"))
    assert cmd[1].endswith("scripts/oc.sh") and cmd[2:] == [
        "launch", PROG, "--seeded", "--quick", "--model", "anthropic/claude-opus-5-5", "--variant", "xhigh",
        "--authority", "Dan, 244 — 'go'", "--name", "⚡ Seal"]


def test_a_launch_writes_the_state_pointer_and_never_fails_on_it(env, monkeypatch):
    """MasterSpec §9.2 (C4): oc_launch points the root at its one ConductorState; a refusal is one line."""
    calls = []

    async def pointer(wf, program):
        calls.append(program)
        return "(no state pointer written: refused: no direct root child is titled ⚙️ ConductorState ·)"
    monkeypatch.setattr(oc_launch, "write_state_pointer", pointer)
    code, out = launch(target=0.4, name="scratch", json=True)
    assert code == 0, out
    assert calls == [PROG]
    assert "(no state pointer written: refused: no direct root child is titled ⚙️ ConductorState ·)" in out


def test_a_new_conductors_ignition_carries_the_landing_held_while_nobody_was_here_taken_on_its_receipt(env):
    """Spec [ap:VXED27] §17, §22 item 3: conductor_gone's held landing rides the next Conductor's ignition, under `While
    nobody was here:`, through oc_launch.run's real send path (the scripted host), and is taken under the ignition's
    message id once the host holds it; nothing queued leaves the ignition the fixed sentence it was."""
    from engine.store import Store
    from engine.switchboard import digest
    with Store.open() as store:
        digest.add(store, PROG, "[ap:WORK01] landed (Result) while no Conductor was live.", held=True)
    assert launch()[0] == 0
    ignition = env.host.sent[0]
    assert ignition.startswith("You are the CONDUCTOR. Read ") and digest.HELD in ignition
    assert "[ap:WORK01] landed (Result)" in ignition and ignition.index("Registry session number") < ignition.index(
        digest.HELD)
    mid = next(m for m, r in env.host.receipts.items() if r["submitted"] == ignition)
    with Store.open() as store:
        assert digest.queued(store, PROG) == []
        assert [r["taken_key"] for r in store.read("SELECT taken_key FROM sb_digest")] == [mid]


def dead_start(**kw):
    """A labelled Conductor start that died before any input (FEJ9TL -048, 2026-12-06): exited, owner gone, no input."""
    facts = dict(state="exited", owner="gone", last_input_uuid=None, last_input_at=None, pending_message_uuids=[],
                 pending_recovery=None, exit_code=0)
    return labelled(**{**facts, **kw})


def test_a_claude_start_dead_before_input_never_wedges_the_row_and_the_rerun_seats_a_fresh_conductor(env):
    """Before this, the dead start matched row 001 by its labels and every re-run, --force included, refused as
    OUT OF SYNC until a human edited the host. Now it is no earlier Conductor and no title clash: one fresh Conductor
    is created, ignited and bound to the reserved row; the dead record is left untouched."""
    quick_root(env)
    dead = eid_of(5)
    env.host.records[dead] = dead_start()
    rec, problems = oc_launch.earlier_conductor(env.host.records, program=PROG, n=1,
                                                model_id="claude-opus-5-5", variant="high")
    assert rec is None and problems == []
    code, out = launch(seeded=True, resume=False, quick=True, variant="high")
    assert code == 0, out
    assert "OUT OF SYNC" not in out and "launch" in env.host.methods()
    fresh = oc_binding.row_session_id(tenures()[1])
    assert fresh.startswith("cc-") and fresh != dead
    assert env.host.records[dead]["state"] == "exited" and not env.host.records[dead].get("last_input_uuid")


@pytest.mark.parametrize("change,why", [
    ({"owner": "host"}, "no ignition was ever accepted"),                       # its owner could still ignite it
    ({"state": "ready", "owner": "host"}, "no ignition was ever accepted"),
    ({"pending_message_uuids": ["msg-9"]}, "no ignition was ever accepted"),     # an input is queued
    ({"pending_recovery": {"at": 1}}, "no ignition was ever accepted"),          # a recovery may still wake it
])
def test_a_claude_start_that_is_not_proved_dead_before_input_still_stays_out_of_sync(env, change, why):
    """The exclusion is narrow: a never-ignited start whose process or owner may still take input is still a row a
    human must settle."""
    quick_root(env)
    env.host.records[eid_of(5)] = dead_start(**change)
    note, before = env.wf.note, len(env.host.records)
    code, out = refused(seeded=True, resume=False, quick=True, variant="high")
    assert "OUT OF SYNC" in str(code) and why in out
    assert env.wf.note == note and not env.wf.edits and len(env.host.records) == before


@pytest.mark.parametrize("close_fails", [False, True])
@pytest.mark.parametrize("as_json", [False, True])
def test_w1_g_post_bind_retirement_deletes_waits_excludes_self_and_keeps_the_successor(
        env, monkeypatch, close_fails, as_json):
    """Exercise the real post-bind branch and native DELETE owner with local per-test fixtures only."""
    import oc_client
    import engine.door as door_module
    from engine.room import Room
    from engine.store import Store
    live_predecessor(env)
    async def predecessor(program, rows):
        return next(r for r in rows if oc_binding.row_session_id(r) == "ses_old1")
    monkeypatch.setattr(oc_launch, "self_resume_predecessor", predecessor)
    monkeypatch.delenv("OC_ENGINE_SENDS", raising=False)
    monkeypatch.setattr(door_module, "calling_ancestry", lambda pid=None: (400, 500) if pid is None else (pid,))
    shells = [{"id": "sh_wait", "pid": 200, "status": "running", "metadata": {"sessionID": "ses_old1"}},
              {"id": "sh_self", "pid": 400, "status": "running", "metadata": {"sessionID": "ses_old1"}}]
    deleted, closes = [], []
    def get(path, timeout=20):
        if path == "/api/debug/location":
            return [{"directory": "/test launch"}]
        if path.startswith("/api/shell?"):
            return list(shells)
        if path == "/api/session/active":
            return {"ses_old1": {}}
        if path.endswith("/inbox"):
            return []
        raise AssertionError(path)
    def request(method, path, **kwargs):
        assert method == "DELETE" and path.startswith("/api/shell/sh_wait?")
        # A failure to place retirement after bind makes this test fail, not just its mock ledger.
        assert oc_binding.row_session_id(tenures()[2]).startswith("cc-")
        deleted.append(path)
        shells[:] = [s for s in shells if s["id"] != "sh_wait"]
        return 204, None
    monkeypatch.setattr(oc_client, "oc_get", get)
    monkeypatch.setattr(oc_client, "oc_request", request)
    real_commands = Room.open_commands.__func__
    def commands(cls, path=None):
        room = real_commands(cls, path)
        def close(sid, **params):
            closes.append((sid, params))
            if close_fails:
                raise OSError("fixture admission unavailable")
            return {"ok": True, "data": {"state": "admitted"}}
        room.close = close            # only the retirement's Room.close is the fixture; the bind runs on the real Room
        return room
    monkeypatch.setattr(Room, "open_commands", classmethod(commands))
    code, out = launch(self_resume=True, model="anthropic/claude-opus-5-5", variant="xhigh", target=0.7, json=as_json)
    assert code == 0, out
    assert deleted == ["/api/shell/sh_wait?location%5Bdirectory%5D=%2Ftest+launch"]
    assert [s["id"] for s in shells] == ["sh_self"]
    assert closes[0][0] == "ses_old1" and closes[0][1]["mode"] == "handover"
    assert oc_binding.row_session_id(tenures()[2]).startswith("cc-")
    assert env.host.methods().count("launch") == 1
    if as_json:
        receipt = json.loads(out.strip().splitlines()[-1])
        assert receipt["outcome"] == "ok" and receipt["bound"] is True
        record = next(t for t in receipt["tools"] if t.get("operation") == "predecessor_retirement")
        assert record["state"] == ("error" if close_fails else "admitted")
