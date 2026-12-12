"""oc.sh pause (U03 P2, spec [ap:2UPBBM] §5.3, §6.1, §6.3, §7, §9) against the seal tests' fakes.

Since `W6-Engine-Typed` (`[ap:L7WER9]` rev 6, `P3`) a pause is a **typed SQLite record**:
`prog_records(kind='pause', id='current')` holds the act and is the only authority, and the root's
`program_pause` block is a **one-way projection** of it through `engine.meta.islands` (`FM-3`: a mirror failure is a
warning, never a rollback and never a YAML read-back). This file drives the real writer against a private engine store
that is past the `engine_typed_migrated_at` gate, the seal's `FakeDaemon` (exact-text edits, archived refusals, lost
replies) for the mirror, the seal's own lock (`oc_seal.program_lock`, in the conftest's private lock folder), and the
real Program Core (`Meta` on `test_engine_meta`'s in-memory adapters) for the display answer only. No test touches live
Workflowy, the real Library or a live program.
"""
import asyncio
import fcntl
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_history_settings
import oc_meta
import oc_pause
import oc_records_check
import oc_seal
import oc_seal_ledger
import oc_seal_status
from engine.meta import rules
from test_engine_meta import C1, CARD_EDIT, T0, card, meta_indexed
from test_oc_seal import CORE, Down, FakeDaemon, Lost, root_note, with_archive

ROOT = f"[ap:{CORE}]"
NOW = T0 + 3600                 # the writer's clock: after every fixture time
QUIET = (True, ["Program Core: no session of the program on either backend"], [])


@pytest.fixture(autouse=True)
def _clear_registry_cache():
    """The registry's retired cache is gone (W4-A): the fixture stays as the tests' one isolation hook."""
    yield


def iso(seconds):
    return oc_pause._iso(seconds)


def engine_ready(*, migrated=True, verified=True, digests=None):
    """The test's own engine store, past W6's cutover gate: a pause is a typed ``prog_records`` row now."""
    from engine.prog.store import ProgRecords
    from engine.store import Store

    store = Store.open()
    try:
        ProgRecords.ensure(store)
        owner = ProgRecords(store, clock=lambda: NOW)
        owner.mark_migrated(at=T0)
        if migrated:
            owner.mark_engine_typed_migrated(at=T0, cutover_digests=digests)
        else:
            with store.write("prog") as tx:
                tx.execute("DELETE FROM prog_meta WHERE key IN ('engine_typed_migrated_at', "
                           "'engine_typed_verified_at')")
        if verified:
            owner.mark_engine_typed_verified(at=T0)
        else:                                  # a fresh cutover that has not been --verify'd yet (Tower B2)
            with store.write("prog") as tx:
                tx.execute("DELETE FROM prog_meta WHERE key='engine_typed_verified_at'")
    finally:
        store.close()


def typed(program: str = ROOT) -> dict | None:
    """The typed pause record as SQLite holds it, read on its own connection: the act's authority."""
    from engine.prog.store import ProgRecords
    from engine.store import Store

    with Store.open() as store:
        record = ProgRecords.pause(store, program)
    return None if record is None else dict(record.body)


class Daemon(FakeDaemon):
    """test_oc_seal's fake daemon, counting mirror writes, plus three outcomes a pause's mirror reads back through:
    ``lost_after`` (the write landed, its reply was lost), ``ignored`` (acknowledged, never applied) and ``skewed``
    (applied, then another writer changed the block before the read-back). Both mirror verbs count as one write."""

    def __init__(self):
        super().__init__()
        self.then, self.edits = [], 0

    async def call(self, family, verb, params):
        if (family, verb) not in (("node", "edit"), ("node", "append_note")):
            return await super().call(family, verb, params)
        self.edits += 1
        then = self.then.pop(0) if self.then else None
        if then == "ignored":
            return json.dumps({"success": True})
        answer = await super().call(family, verb, params)
        if then == "lost_after" and json.loads(answer).get("success"):
            raise Lost("the edit landed; its reply was lost")
        if then == "skewed":
            node = self.nodes[params["node_handle"]]
            node["note"] = node["note"].replace("  why: null", '  why: "a hand edit"', 1)
        return answer


def program_core(monkeypatch, wf, store, *, sessions=()):
    """The real Program Core (Meta, indexed as the keeper's step indexes it) whose records read the fake daemon's root
    as it is now, handed to oc_pause through oc_meta.open_meta (the conftest fence refuses the live one). ``store``: the
    fixture's one engine store, so Program Core, ``Room.over(store)`` and the writer all read the same SQLite file."""
    meta = meta_indexed(roots={ROOT: {"name": f"{ROOT} ⚡ QUICK PROGRAM · Test program", "note": wf.nodes[ROOT]["note"],
                                      "registry": []}}, claude=sessions, store=store)

    def root(handle):
        node = wf.nodes.get(rules.program_handle(handle) or handle)
        return None if node is None else {"name": f"{ROOT} {node['name']}", "note": node["note"], "id": "root-uuid"}
    meta.feeds["records"].root = root
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    return meta


@pytest.fixture
def env(monkeypatch):
    wf = Daemon()
    wf.add(ROOT, "⚡ QUICK PROGRAM · Test program", root_note())
    state = {"quiet": QUIET, "now": NOW, "sealed": False, "seal_unknown": None, "registry_unread": False}
    monkeypatch.setattr(oc_seal, "client", lambda: wf)
    real_quiescence = oc_seal.quiescence
    monkeypatch.setattr(oc_seal, "quiescence", lambda rows, program: state["quiet"])
    monkeypatch.setattr(oc_pause, "clock", lambda: state["now"])

    async def registry_history(wf_, program):
        if state["registry_unread"]:
            raise oc_seal.Refusal("transient", "The program's registry history could not be read. Nothing written.")
        return await real_registry_history(wf_, program)
    real_registry_history = oc_seal.registry_history
    monkeypatch.setattr(oc_seal, "registry_history", registry_history)

    async def sealed_now(core, root_note, read_note):
        """The seal reading this file's fakes set: a recorded seal, an unknown seal the root names, else open."""
        if state["seal_unknown"]:
            return "unknown", f"the root points at seal {state['seal_unknown']}, whose record no store holds"
        if state["sealed"]:
            return "sealed", "sealed [ap:SEAL01] (completion recorded)"
        return "open", "Room reads the program unsealed"
    monkeypatch.setattr(oc_seal_status, "sealed_now", sealed_now)
    engine_ready()
    from engine.store import Store
    store = Store.open()                               # the ONE store Program Core, Room and the writer share
    meta = program_core(monkeypatch, wf, store)

    def run(*argv):
        library = oc_history_settings.load().library_dir          # never the real Manager Library
        assert "ManagerLibrary" not in library
        return asyncio.run(oc_pause.run(oc_pause.parser().parse_args([ROOT, *argv])))
    env = SimpleNamespace(wf=wf, state=state, meta=meta, store=store, run=run, real_quiescence=real_quiescence)
    try:
        yield env
    finally:
        store.close()


def reply(capsys) -> dict:
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1, lines             # --json: exactly one JSON object on stdout
    return json.loads(lines[0])


def note(env) -> str:
    return env.wf.nodes[ROOT]["note"]


def record(**kw) -> dict:
    return {"paused_at": iso(NOW), "by": "Dan", "via": "cli", "why": None, "ref": None, "unpaused_at": None,
            "unpaused_by": None, "unpaused_via": None, **kw}


# ----------------------------------------------------------------------------- the acts


def test_a_pause_commits_the_typed_record_then_mirrors_it_and_reads_back(env, capsys):
    """§5.3, §9 P2 (W6): the SQLite record commits first and is the authority; the root's block is the one-way mirror of
    it; an unpause clears the record and mirrors the lifted act; each reply names the act and the mirror write."""
    before = note(env)
    assert env.run("--by", "Dan", "--via", "app:desktop", "--why", "coming back after the trial", "--ref",
                   "[ap:VTBBAP]", "--json") == 0
    r = reply(capsys)
    assert (r["action"], r["ok"], r["result"], r["writes"], r["via"]) == ("pause", True, "paused", ["note_edit"],
                                                                          "app:desktop")
    first = record(via="app:desktop", why="coming back after the trial", ref="[ap:VTBBAP]")
    assert typed() == first                                     # SQLite first, and authoritative
    assert rules.pause_record(note(env)) == first                  # the mirror projects exactly that record
    assert note(env).startswith(before.rstrip("\n")) and note(env).count("program_pause:") == 1
    assert note(env).endswith("```\n")
    assert not any(b["errors"] for b in oc_records_check.check_note(note(env), require_interface=True))
    assert r["pause"]["in_force"] is True and r["pause"]["since"] == NOW and r["pause"]["underlying"] == "done"
    assert r["message"] == f"⏸ Paused {ROOT} since {iso(NOW)} by Dan (via app:desktop) · underlying done"

    env.state["now"] = NOW + 60
    assert env.run("--undo", "--by", "Dan", "--via", "app:phone", "--json") == 0
    r = reply(capsys)
    assert (r["action"], r["result"], r["writes"]) == ("unpause", "unpaused", ["note_edit"])
    lifted = {**first, "unpaused_at": iso(NOW + 60), "unpaused_by": "Dan", "unpaused_via": "app:phone"}
    assert typed() == lifted and rules.pause_record(note(env)) == lifted
    assert note(env).count("program_pause:") == 1
    assert not any(b["errors"] for b in oc_records_check.check_note(note(env), require_interface=True))
    assert r["pause"]["in_force"] is False and r["pause"]["ended"] == {"by": "unpause", "at": NOW + 60}
    assert r["message"] == f"▶ Unpaused {ROOT}: it reads done"

    env.state["now"] = NOW + 120
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and r["pause"]["since"] == NOW + 120
    assert {k: v for k, v in typed().items() if not (k == "until" and v is None)} == record(paused_at=iso(NOW + 120))
    assert note(env).startswith(before.rstrip("\n")) and note(env).count("program_pause:") == 1   # one block, in place
    assert env.wf.edits == 3


def test_why_is_one_line_and_ref_one_handle_and_an_escaped_root_takes_the_block_at_its_end(env, capsys, tmp_path):
    """--why-file's lines join into one; a bare core is the handle; a root note whose quotes come back escaped (some
    cached roots store &quot;) is mirrored by its exact text all the same."""
    env.wf.nodes[ROOT]["note"] = root_note(escaped=True)
    why = tmp_path / "why.md"
    why.write_text("Coming back to it\nafter the trial,  with $5 and `ticks`.\n", encoding="utf-8")
    assert env.run("--by", "Dan", "--why-file", str(why), "--ref", "vtbbap", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused"
    expected = record(why="Coming back to it after the trial, with $5 and `ticks`.", ref="[ap:VTBBAP]")
    assert typed() == expected and rules.pause_record(note(env)) == expected
    assert note(env).startswith(root_note(escaped=True).rstrip("\n")) and "program_pause:" in note(env)


def test_pause_while_paused_and_unpause_while_not_paused_are_no_ops(env, capsys):
    """§6.1: a second identical press is a no-op (exit 0, nothing written) and says which."""
    assert env.run("--undo", "--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert (r["result"], r["pause"], r["writes"]) == ("not_paused", None, []) and env.wf.edits == 0
    assert r["message"] == "Not paused: nothing written."
    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"
    env.state["now"] = NOW + 5
    assert env.run("--by", "Dan", "--via", "app:phone", "--json") == 0
    r = reply(capsys)
    assert (r["result"], r["writes"]) == ("already_paused", []) and r["pause"]["in_force"] is True
    assert r["message"] == f"Already paused since {iso(NOW)}: nothing written."
    assert typed()["paused_at"] == iso(NOW) and env.wf.edits == 1
    assert env.run("--undo", "--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "unpaused"
    env.state["now"] = NOW + 10
    assert env.run("--undo", "--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "not_paused" and env.wf.edits == 2
    assert r["message"] == f"Not paused (its pause ended by unpause at {iso(NOW + 5)}): nothing written."


def index_program(env, *, resumed_at=None):
    """Give ROOT its index row the keeper's own way: a tracked session names it, and the first-sight read indexes it.
    ``resumed_at``: the 📇 card's resume the same pass reads (a later second than the pause ends it)."""
    from engine.meta import index

    env.meta.feeds["claude"].put(card(C1, program=ROOT, title=f"{ROOT}-001 · Test", created=T0))
    if resumed_at is not None:
        env.meta.feeds["records"].cards[ROOT] = {"resumed_at": resumed_at}
        env.meta.feeds["journal"].append(dict(CARD_EDIT))
    assert env.meta.step(NOW + 60)["errors"] == []          # the card's resume is read and indexed
    assert env.meta.step(NOW + 61)["errors"] == []          # its first-sight read gives the program its index row
    assert index.program(env.store, ROOT) is not None       # the index the writer's Room answer reads


def test_a_resume_ends_the_pause_for_program_core_the_status_and_the_writer(env, capsys):
    """§5.2, §6.4 (W6, WO-3): a 📇 card's resume in a later second ends Dan's pause for Program Core too. Room's own
    answer and `--status` both read ended by resume; an unpause is then a no-op; and Dan can pause again at once,
    without a synthetic unpause first."""
    from engine.room import Room

    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"
    index_program(env, resumed_at=NOW + 30)
    env.state["now"] = NOW + 60
    answer = Room.over(env.store, meta=env.meta).program(ROOT, index_only=True)
    assert answer["ok"] is True and answer["data"]["pause"]["in_force"] is False
    assert answer["data"]["pause"]["ended"] == {"by": "resume", "at": NOW + 30}
    assert env.run("--status", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "status" and r["pause"]["in_force"] is False
    assert r["pause"]["ended"] == {"by": "resume", "at": NOW + 30}
    assert env.run("--undo", "--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "not_paused" and r["writes"] == []
    assert r["message"] == f"Not paused (its pause ended by resume at {iso(NOW + 30)}): nothing written."
    assert typed()["unpaused_at"] is None and env.wf.edits == 1
    env.state["now"] = NOW + 120
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and r["pause"]["in_force"] is True and r["pause"]["since"] == NOW + 120
    assert typed()["paused_at"] == iso(NOW + 120) and env.wf.edits == 2


def test_a_worked_at_exit_ends_the_pause_for_the_status_and_the_no_op(env, capsys):
    """§5.2 (W6, WO-3): real work recorded after the pause — a leg dispatched under the program — ends it exactly as
    Program Core reads it: `--status` says ended by work, `--undo` writes nothing, and a re-pause writes a new act."""
    from engine.meta import index

    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"
    index_program(env)
    with env.store.write("meta") as tx:
        index.put_leg(tx, {"socket": "[ap:SOCK01]", "program": ROOT, "line": "001", "leg": 1,
                           "title": f"[ap:SOCK01] ⚖️ DISPATCHED · RESULT · Test · 001 · Leg 1",
                           "dispatched_at": NOW + 30, "read_at": NOW})
    env.state["now"] = NOW + 60
    assert env.run("--status", "--json") == 0
    r = reply(capsys)
    assert r["pause"]["in_force"] is False and r["pause"]["ended"] == {"by": "work", "at": NOW + 30}
    assert env.run("--undo", "--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "not_paused" and r["writes"] == [] and env.wf.edits == 1
    env.state["now"] = NOW + 120
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and r["pause"]["in_force"] is True and r["pause"]["since"] == NOW + 120
    assert env.wf.edits == 2


def test_room_pause_db_writes_only_that_store_and_never_the_default(env, capsys, tmp_path):
    """WO-3 (`[ap:HRHQU6]`): `oc.sh room pause --db ‹path›` evaluates the seal, commits the typed record and reads the
    answer back on that path ONLY; the default `engine.sqlite3` is byte-for-byte untouched and holds no pause."""
    import hashlib

    import oc_room
    from engine.prog.store import ProgRecords
    from engine.store import Store

    default_path = Path(env.store.path)
    before = hashlib.sha256(default_path.read_bytes()).hexdigest()
    custom = tmp_path / "custom-engine.sqlite3"
    with Store.open(custom) as store:
        ProgRecords.ensure(store)
        owner = ProgRecords(store, clock=lambda: NOW)
        owner.mark_migrated(at=T0)
        owner.mark_engine_typed_migrated(at=T0)
        owner.mark_engine_typed_verified(at=T0)
    assert oc_room.main(["pause", ROOT, "--by", "Dan", "--db", str(custom), "--json"]) == 0
    answer = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert answer["ok"] is True and answer["data"]["result"] == "paused"
    assert hashlib.sha256(default_path.read_bytes()).hexdigest() == before
    with Store.open(custom) as store:
        assert ProgRecords.pause(store, ROOT) is not None
    with Store.open(env.store.path) as store:
        assert ProgRecords.pause(store, ROOT) is None
    assert rules.pause_record(note(env)) is not None                # the one-way mirror still landed


def test_a_timed_pause_carries_until_and_expires_without_new_traffic(env, capsys):
    """GroK L3 (W6): --until is admitted on the record as a timed expiry; rules.pause_now reads it expired once the
    instant passes, with zero further writes."""
    until = NOW + 600
    assert env.run("--by", "Dan", "--until", iso(until), "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused"
    body = typed()
    assert (body["until"], body["paused_at"]) == (iso(until), iso(NOW))
    assert r["pause"]["in_force"] is True and rules.pause_now(body, now=NOW + 1)["in_force"] is True
    ended = rules.pause_now(body, now=until + 1)
    assert ended["in_force"] is False and ended["ended"] == {"by": "until", "at": until}
    assert env.run("--status", "--json") == 0 and reply(capsys)["pause"]["in_force"] is True


def test_a_plain_ruling_leaves_dans_pause_for_his_unpause_and_the_follow_up_line(env, capsys):
    """§6.4, A2 as amended ([ap:9JMZ9A]): while Dan's pause is in force, oc_steer's one rule lets a plain ruling stamp
    no resume (its line names the follow-up line and this unpause) and lets the explicit follow-up line stamp one;
    `oc.sh pause --undo --by Dan` still lifts the pause, after which the plain ruling stamps as for any program."""
    import oc_steer
    ruling, stay = SimpleNamespace(program=ROOT, rules=True), "Stay idle: start nothing until Dan says resume."
    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"
    assert asyncio.run(oc_steer.may_resume(ruling, stay)) is False
    said = capsys.readouterr().out
    assert f"⏸ {ROOT} is paused (Program Core)" in said and "follow-up [ap:" in said
    assert f'oc.sh pause "{ROOT}" --undo --by Dan' in said
    assert asyncio.run(oc_steer.may_resume(ruling, "follow-up [ap:FOLLOW]: Resume it now.")) is True
    env.state["now"] = NOW + 60
    assert env.run("--undo", "--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "unpaused" and r["pause"]["ended"] == {"by": "unpause", "at": NOW + 60}
    assert asyncio.run(oc_steer.may_resume(ruling, stay)) is True and capsys.readouterr().out == ""


def test_a_full_program_whose_status_is_unknown_is_paused_with_underlying_unknown(env, capsys, monkeypatch):
    """§6.1 (A3 of [ap:INI0Z6]), §6.3: an UNKNOWN status is not a precondition. A full program whose halted Result
    predates its card's last resume reads UNKNOWN; quiet, live and unsealed, it is paused, underlying UNKNOWN."""
    env.wf.nodes[ROOT]["note"] = root_note(quick=None)
    meta = program_core(monkeypatch, env.wf, env.store)       # indexed as a full program
    meta.feeds["records"].cards[ROOT] = {"result": {"state": "halted", "at": T0 - 100, "text": "stopped for Dan"},
                                         "owed": {"items": []}, "resumed_at": T0 - 50}
    view = meta.program(ROOT, fresh=True)
    assert (view.kind, view.status, view.pause) == ("full", "UNKNOWN", None)
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and r["pause"]["in_force"] is True and r["pause"]["underlying"] == "UNKNOWN"
    assert meta.program(ROOT, fresh=True).status == "paused"


# ----------------------------------------------------------------------------- refusals


def sealed(env):
    oc_seal_ledger.append(CORE, int(T0 * 1000), "[ap:SEAL01]", "oc_seal", via="app:phone", outcome="completed")
    env.state["sealed"] = True


def archived(env):
    env.wf.nodes[ROOT]["archived"] = True


def unreadable(env):
    del env.wf.nodes[ROOT]


def no_program(env):
    env.wf.nodes[ROOT]["note"] = "A plain node.\n\n```yaml\npolicy:\n  profile: quick\n```\n"


def busy(env):
    env.state["quiet"] = (False, [], ["registry -001 ses_x of the program is busy now — a session of the program "
                                      "working now cannot be sealed"])


def cannot_tell_working(env):
    env.state["quiet"] = (False, [], ["OpenCode cannot be read now (silent: OSError): the program's sessions there "
                                      "cannot be ruled out — cannot verify quiescence; not sealing blind"])


def cannot_tell_sealed(env):
    env.wf.nodes[ROOT]["note"] = root_note(seal="[ap:SEAL09]")          # a pointer to a note no store has
    env.state["seal_unknown"] = "[ap:SEAL09]"


def workflowy_silent(env):
    async def down(handle):
        raise ConnectionResetError(104, "Connection reset by peer")
    env.wf.read_note_text = down


def registry_unread(env):
    env.state["registry_unread"] = True             # its registry history cannot be read now


@pytest.mark.parametrize("setup, code, cls, words", [
    (sealed, 3, "sealed", "Sealed: Unseal it first"),
    (archived, 3, "archived", "Its record has left Workflowy: new work is a new program. Nothing written."),
    (unreadable, 3, "unreadable", "The program's root isn't in Workflowy or any archive file"),
    (no_program, 3, "conflict", f"{ROOT} is not a program (missing program_interface block)"),
    (busy, 3, "running", "Working now: registry -001 ses_x of the program is busy now. Pause it once its work stops."),
    (cannot_tell_working, 4, "transient", "Can't tell whether it is working: OpenCode cannot be read now"),
    (cannot_tell_sealed, 4, "transient", "Can't tell whether it is sealed (the root points at seal [ap:SEAL09]"),
    (workflowy_silent, 4, "transient", "Workflowy didn't answer"),
    (registry_unread, 4, "transient", "Can't tell whether it is working: The program's registry history could not "
                                      "be read"),
], ids=["sealed", "archived", "unreadable", "not a program", "busy", "cannot tell working", "cannot tell sealed",
        "workflowy silent", "registry unread"])
def test_each_precondition_refuses_with_its_words_and_exit_and_writes_nothing(env, capsys, setup, code, cls, words):
    """§6.3, §9 P2: sealed, archived, unreadable, not a program and a busy member refuse (exit 3); can't tell whether
    it is working or sealed, or Workflowy silent, refuse (exit 4); nothing is written either way."""
    setup(env)
    held = dict(env.wf.nodes.get(ROOT) or {})
    assert env.run("--by", "Dan", "--json") == code
    r = reply(capsys)
    assert (r["ok"], r["result"], r["refusal"]["class"], r["writes"]) == (False, "refused", cls, [])
    assert words in r["message"] and "Nothing written" in r["message"]
    assert env.wf.edits == 0 and (env.wf.nodes.get(ROOT) or {}) == held
    assert typed() is None                                      # and no typed record either


def test_an_unmigrated_store_refuses_with_its_own_words_and_exit(env, capsys):
    """`[ap:L7WER9]` §6.6: past the writer, a store that has not been through the one-time cutover refuses
    `not_migrated` (exit 3) with nothing written — the sole fail-closed gate, and no YAML-authority fallback."""
    engine_ready(migrated=False, verified=False)
    assert env.run("--by", "Dan", "--json") == 3
    r = reply(capsys)
    assert (r["refusal"]["class"], r["writes"]) == ("not_migrated", [])
    assert "engine_typed cutover pending" in r["message"] and env.wf.edits == 0


def test_unpause_keeps_the_record_preconditions_but_never_asks_about_work(env, capsys):
    """§6.3: quiescence is the pause's alone; an unpause of a paused program goes through while a member works, and
    a sealed program refuses an unpause as it refuses a pause."""
    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"
    busy(env)
    env.state["now"] = NOW + 60
    assert env.run("--undo", "--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "unpaused"
    env.state["quiet"] = QUIET
    sealed(env)
    assert env.run("--undo", "--by", "Dan", "--json") == 3 and reply(capsys)["refusal"]["class"] == "sealed"
    assert env.wf.edits == 2


def test_program_core_that_cannot_answer_is_a_warning_and_the_record_stands(env, capsys, monkeypatch):
    """§6.3 (W6): Program Core is the display answer only. One that cannot answer after the write is a warning, never
    the act undone: the typed record committed and the mirror landed; --status warns the same way and still reads out
    the record it holds."""
    class Unread:
        def program(self, *a, **k):
            raise ConnectionError("the store is locked")
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: Unread())
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and r["writes"] == ["note_edit"]
    assert any("Program Core could not answer after the write" in warning for warning in r["warnings"])
    assert typed()["paused_at"] == iso(NOW)
    assert env.run("--status", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "status" and r["pause"]["in_force"] is True
    assert any("Program Core could not name the program's status" in warning for warning in r["warnings"])
    assert any(n.startswith("record: ") and f'"paused_at": "{iso(NOW)}"' in n for n in r["notes"])


def test_a_pause_whose_live_block_drifted_before_verify_refuses_mirror_drift_exit_6(env, capsys, monkeypatch):
    """Tower B2 (`FM-2`): before `engine_typed_verified_at` is stamped, a live `program_pause` that no longer matches
    the recorded cutover digest is preserved, not overwritten: `mirror_drift` (exit 6) with nothing written."""
    from engine.prog.store import pause_source_sha256
    engine_ready(verified=False, digests={ROOT: {"pause_sha256": pause_source_sha256("")}})
    env.wf.nodes[ROOT]["note"] = root_note() + '\n```yaml\nprogram_pause:\n  by: Dan\n  paused_at: "2026-12-05T00:00:00Z"\n```\n'
    held = note(env)
    assert env.run("--by", "Dan", "--json") == 6
    r = reply(capsys)
    assert (r["refusal"]["class"], r["writes"]) == ("mirror_drift", [])
    assert "drifted before --verify" in r["message"]
    assert note(env) == held and typed() is None                # the live witness kept, nothing committed


def test_real_quiescence_through_program_core_refuses_a_busy_member_and_a_session_it_cannot_read(env, capsys,
                                                                                                monkeypatch):
    """The pause runs the seal's own quiescence (oc_seal.quiescence over Program Core's fresh members): a busy seat
    of the program refuses `running`; a member Program Core cannot read now is "can't tell" (exit 4)."""
    monkeypatch.setattr(oc_seal, "quiescence", env.real_quiescence)
    meta = program_core(monkeypatch, env.wf, env.store,
                        sessions=[card(C1, program=ROOT, title=f"{ROOT}-001 · Test")])
    meta.feeds["claude"].put(card(C1, program=ROOT, title=f"{ROOT}-001 · Test", busy=True))
    assert env.run("--by", "Dan", "--json") == 3
    r = reply(capsys)
    assert r["refusal"]["class"] == "running" and C1 in r["message"] and "is busy now" in r["message"]
    assert r["message"].endswith("Pause it once its work stops. Nothing written.")
    for verb in ("select", "session"):
        monkeypatch.setattr(meta.feeds["claude"], verb, lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert env.run("--by", "Dan", "--json") == 4
    r = reply(capsys)
    assert r["refusal"]["class"] == "transient" and r["message"].startswith("Can't tell whether it is working: ")
    assert env.wf.edits == 0 and typed() is None


def test_by_anyone_but_dan_and_other_usage_errors_are_usage_exit_2(env, capsys):
    """§5.3 (D23): --by other than Dan is a usage refusal; so are the other contract mistakes. Nothing is read."""
    for argv, words in ((["--by", "Manager", "--json"], "--by Dan is required: a pause is set or lifted on Dan's "
                                                        "word only (got --by Manager)"),
                        (["--json"], "--by Dan is required"),
                        (["--undo", "--by", "Dan", "--why", "done with it", "--json"], "--why belongs to a pause"),
                        (["--status", "--by", "Dan", "--json"], "--status only reads: --by"),
                        (["--status", "--undo", "--json"], "--status only reads: --undo"),
                        (["--by", "Dan", "--ref", "Dan's word", "--json"], "--ref is one handle"),
                        (["--by", "Dan", "--why", "see ```this```", "--json"], "--why may not hold ```")):
        assert env.run(*argv) == 2, argv
        r = reply(capsys)
        assert r["refusal"]["class"] == "usage" and words in r["message"], (argv, r["message"])
    assert asyncio.run(oc_pause.run(oc_pause.parser().parse_args(["not-a-root", "--by", "Dan", "--json"]))) == 2
    assert "give the program ROOT handle" in reply(capsys)["message"]
    assert env.wf.edits == 0 and rules.pause_record(note(env)) is None and typed() is None


# ----------------------------------------------------------------------------- the lock, the mirror and its read-back


def test_a_pause_waits_on_the_seals_own_lock_and_refuses_locked_after_its_poll(env, capsys, monkeypatch):
    """§5.3, §7: the same per-program lock as Seal and Unseal. Held past the poll: `locked` (exit 4), nothing
    written; released while the pause waits: the pause goes through."""
    path = Path(oc_history_settings.load().lock_dir) / "program-seal-locks" / f"{CORE}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)                     # a seal or an unseal of this program holds it
        monkeypatch.setattr(oc_seal, "LOCK_SECONDS", 0.5)
        started = time.monotonic()
        assert env.run("--by", "Dan", "--json") == 4
        assert time.monotonic() - started >= 0.5
        r = reply(capsys)
        assert r["refusal"]["class"] == "locked" and "Still sealing elsewhere" in r["message"]
        assert env.wf.edits == 0 and typed() is None
        monkeypatch.setattr(oc_seal, "LOCK_SECONDS", 10.0)
        release = threading.Timer(0.6, lambda: fcntl.flock(fd, fcntl.LOCK_UN))
        release.start()
        started = time.monotonic()
        assert env.run("--by", "Dan", "--json") == 0
        assert time.monotonic() - started >= 0.5 and reply(capsys)["result"] == "paused"
        release.join()
    finally:
        os.close(fd)


def test_a_mirror_its_read_back_does_not_confirm_is_a_warning_never_a_rollback(env, capsys):
    """`FM-3` (W6): the SQLite commit stands as truth. A mirror edit acknowledged but absent from the read-back, or
    changed by another writer before it, is a warning with exit 0 — the act is never re-sent and never rolled back."""
    env.wf.then = ["ignored"]
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert (r["result"], r["writes"]) == ("paused", []) and env.wf.edits == 1
    assert any("its read-back did not confirm it" in warning and "not re-sent" in warning
               for warning in r["warnings"]), r["warnings"]
    assert typed()["paused_at"] == iso(NOW)                     # the typed truth kept
    assert rules.pause_record(note(env)) is None                   # the mirror did not land
    assert env.run("--undo", "--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "unpaused"
    env.wf.then = ["skewed"]
    env.state["now"] = NOW + 60
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and env.wf.edits == 3 and typed()["paused_at"] == iso(NOW + 60)
    assert any("does not read as the typed record" in warning for warning in r["warnings"])
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "already_paused" and env.wf.edits == 3


def test_a_lost_reply_is_read_back_landed_it_is_done_not_landed_it_is_a_warning(env, capsys):
    """§7, `FM-3`: a lost mirror reply is never re-sent. The read-back decides: the block as written is done (exit 0,
    the write counted); a note without it is a warning (exit 0), with the committed record standing."""
    env.wf.fail["edit"] = [("lost", None)]                 # the reply is lost and nothing landed
    env.wf.fail["append_note"] = [("lost", None)]
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert (r["result"], r["writes"]) == ("paused", [])
    assert any("reply lost" in warning or "its reply was lost" in warning for warning in r["warnings"]), r["warnings"]
    assert typed()["paused_at"] == iso(NOW) and rules.pause_record(note(env)) is None and env.wf.edits == 1
    assert env.run("--undo", "--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "unpaused"
    env.state["now"] = NOW + 60
    env.wf.then = ["lost_after"]                           # the edit landed; its reply was lost
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and env.wf.edits == 3          # exactly one mirror press: never re-sent
    assert any("its reply was lost" in warning for warning in r["warnings"]), r["warnings"]


def test_a_refused_mirror_keeps_its_class_and_never_rolls_the_record_back(env, capsys):
    """`FM-3`: the seal's write classes on the mirror. An account refusal (nothing re-sent), a transient refusal and
    an archived root are all warnings with exit 0: the typed record committed and the note is unchanged."""
    for hook in (("error", {"code": "account_write_blocked",
                            "message": "WFB(3) Account writes are blocked until 19:40"}),
                 ("error", "WriteGovernorDeferredError: slot is over an hour out"),
                 ("error", {"code": "archived_node_read_only", "message": "No action was taken"})):
        held = note(env)
        env.wf.fail["edit"] = [hook]
        env.wf.fail["append_note"] = [hook]
        assert env.run("--by", "Dan", "--json") == 0
        r = reply(capsys)
        assert (r["result"], r["writes"]) == ("paused", [])
        assert any("SQLite pause committed; Workflowy mirror:" in warning for warning in r["warnings"]), r["warnings"]
        assert typed() is not None and note(env) == held             # the typed truth stands, the note untouched
        env.wf.fail.clear()
        assert env.run("--undo", "--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "unpaused"
        env.state["now"] += 60

def test_an_unanswering_daemon_is_one_transient_json_reply(env, capsys, monkeypatch):
    monkeypatch.setattr(oc_seal, "client", lambda: Down())
    assert env.run("--by", "Dan", "--json") == 4
    r = reply(capsys)
    assert (r["refusal"]["class"], r["message"]) == ("transient", "Workflowy didn't answer. Nothing written.")
    assert typed() is None


def test_an_unexpected_error_before_the_commit_is_transient_and_writes_nothing(env, capsys, monkeypatch):
    """Never a traceback in place of the reply: an unexpected error on the typed write path is a refusal (exit 4) and
    leaves no record and no mirror write behind."""
    def boom(*a, **kw):
        raise KeyError("the store broke")
    from engine.prog.store import ProgRecords
    monkeypatch.setattr(ProgRecords, "set_pause", boom)
    assert env.run("--by", "Dan", "--json") == 4
    r = reply(capsys)
    assert r["refusal"]["class"] == "transient" and "before anything was written" in r["message"]
    assert typed() is None and env.wf.edits == 0


# ----------------------------------------------------------------------------- --dry-run, --status, --help


def test_dry_run_writes_nothing_and_says_what_it_would_write(env, capsys):
    assert env.run("--by", "Dan", "--why", "a trial", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "  why: a trial\n" in out and "would append the program_pause block" in out
    assert f"DRY RUN — would pause {ROOT} at {iso(NOW)} (via cli); nothing written." in out
    assert env.run("--by", "Dan", "--dry-run", "--json") == 0
    r = reply(capsys)
    assert (r["result"], r["writes"], r["pause"]) == ("would_pause", [], None)
    assert env.wf.edits == 0 and rules.pause_record(note(env)) is None and typed() is None
    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"
    assert env.run("--undo", "--by", "Dan", "--dry-run", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "would_unpause" and r["pause"]["in_force"] is True and env.wf.edits == 1
    assert any("would edit the program_pause block in place" in n for n in r["notes"])


def test_status_prints_program_cores_answer_and_the_record_and_writes_nothing(env, capsys):
    """§5.3 (W6): --status reads the typed record fail-closed and shows Program Core's answer for display; no lock,
    no write, no YAML authority."""
    assert env.run("--status", "--json") == 0
    r = reply(capsys)
    assert (r["action"], r["ok"], r["result"], r["via"], r["pause"]) == ("status", True, "status", None, None)
    assert r["message"] == "not paused · reads done"
    assert "Program Core, read fresh now: status done" in r["notes"] and "record: no typed pause record" in r["notes"]
    assert env.run("--by", "Dan", "--why", "a trial", "--json") == 0 and reply(capsys)["result"] == "paused"
    assert env.run("--status") == 0
    out = capsys.readouterr().out
    # Program Core's pause answer carries the underlying status while it is in force; this fixture indexes no program
    # row, so it reads UNKNOWN — the honest answer for a store that has not seen the program.
    assert f"⏸ paused since {iso(NOW)} by Dan (via cli) · underlying UNKNOWN · why: a trial" in out
    assert "Program Core, read fresh now: status paused" in out and '"why": "a trial"' in out
    assert env.run("--status", "--json") == 0
    r = reply(capsys)
    assert r["pause"]["in_force"] is True and r["pause"]["why"] == "a trial" and env.wf.edits == 1


def test_help_shows_the_three_forms():
    text = oc_pause.parser().format_help()
    for form in ('oc.sh pause "[ap:ROOT]" --by Dan [--why "…" | --why-file F] [--ref "[ap:…]"]',
                 'oc.sh pause "[ap:ROOT]" --undo --by Dan [--ref "[ap:…]"] [--via …] [--json] [--dry-run]',
                 'oc.sh pause "[ap:ROOT]" --status [--json]'):
        assert form in text


def test_working_now_reads_the_registry_by_program_handle_never_the_root_note(monkeypatch):
    """W4-B regression: registry_history reads Room.tenures by a program handle, so working_now() must pass the
    program handle even when root["note"] is the multi-line quick-program note its caller still hands it."""
    seen = []

    async def registry(_wf, program):
        seen.append(program)
        return [{"number": 1, "state": "closed"}]

    monkeypatch.setattr(oc_seal, "registry_history", registry)
    monkeypatch.setattr(oc_seal, "quiescence", lambda rows, program: (True, [], []))
    note = root_note()
    assert "\n" in note and note != ROOT             # a note, never a handle
    reply = oc_pause.PauseReply("pause", CORE, "cli", False)
    asyncio.run(oc_pause.working_now(SimpleNamespace(), reply, ROOT, note))
    assert seen == [ROOT]                            # never root["note"]


def test_mapping_span_reads_yaml_fence_ast_and_ignores_prose():
    prose_only = "Some notes:\nprogram_pause:\n  by: Dan\n"
    assert oc_pause.mapping_span(prose_only) is None
    with_prose_and_fence = (
        "Prose mentioning\nprogram_pause: not a block\n\n"
        "```yaml\n"
        "program_pause:\n"
        '  paused_at: "2026-12-05T00:00:00Z"\n'
        "  by: Dan\n"
        "```\n"
    )
    span = oc_pause.mapping_span(with_prose_and_fence)
    assert span is not None
    assert with_prose_and_fence[span[0]:span[1]] == 'program_pause:\n  paused_at: "2026-12-05T00:00:00Z"\n  by: Dan'
