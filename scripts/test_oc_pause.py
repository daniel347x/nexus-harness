"""oc.sh pause (U03 P2, spec [ap:2UPBBM] §5.3, §6.1, §6.3, §7, §9) against the seal tests' fakes.

Workflowy is test_oc_seal's FakeDaemon (exact-text edits, archived refusals, lost replies) with two more edit outcomes
a pause must read back through; the lock is the seal's own (oc_seal.program_lock, in the conftest's private lock
folder); Program Core is the real Meta on test_engine_meta's in-memory adapters, its records reading the fake daemon's
root as it is now, so every "is it paused" answer here is rules.pause_now's, never the test's. Quiescence is the seal's
fake (a stub answer) except where a test hands the real one Program Core's sessions. No test touches live Workflowy,
the real Library or a live program.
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
import oc_registry
import oc_seal
import oc_seal_ledger
from engine.meta import rules
from test_engine_meta import C1, T0, card, meta_indexed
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


class Daemon(FakeDaemon):
    """test_oc_seal's fake daemon, counting edits, plus three edit outcomes a pause reads back through: ``lost_after``
    (the edit landed, its reply was lost), ``ignored`` (acknowledged, never applied) and ``skewed`` (applied, then
    another writer changed the block before the read-back)."""

    def __init__(self):
        super().__init__()
        self.then, self.edits = [], 0

    async def call(self, family, verb, params):
        if (family, verb) != ("node", "edit"):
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


def program_core(monkeypatch, wf, *, sessions=()):
    """The real Program Core (Meta, indexed as the keeper's step indexes it) whose records read the fake daemon's root
    as it is now, handed to oc_pause through oc_meta.open_meta (the conftest fence refuses the live one)."""
    meta = meta_indexed(roots={ROOT: {"name": f"{ROOT} ⚡ QUICK PROGRAM · Test program", "note": wf.nodes[ROOT]["note"],
                                      "registry": []}}, claude=sessions)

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
    state = {"quiet": QUIET, "now": NOW}
    monkeypatch.setattr(oc_seal, "client", lambda: wf)
    real_quiescence = oc_seal.quiescence
    monkeypatch.setattr(oc_seal, "quiescence", lambda rows, program: state["quiet"])
    monkeypatch.setattr(oc_pause, "clock", lambda: state["now"])
    meta = program_core(monkeypatch, wf)

    def run(*argv):
        library = oc_history_settings.load().library_dir          # never the real Manager Library
        assert "ManagerLibrary" not in library
        return asyncio.run(oc_pause.run(oc_pause.parser().parse_args([ROOT, *argv])))
    return SimpleNamespace(wf=wf, state=state, meta=meta, run=run, real_quiescence=real_quiescence)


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


def test_a_pause_appends_the_block_then_each_act_edits_it_in_place_and_reads_back(env, capsys):
    """§5.1, §9 P2: the first pause appends one block after everything the note holds; an unpause sets the three
    unpaused_ fields in place; a second pause rewrites the act fields and sets those back to null; each read back,
    each one edit, and Program Core's answer after the act in the reply."""
    before = note(env)
    assert env.run("--by", "Dan", "--via", "app:desktop", "--why", "coming back after the trial", "--ref",
                   "[ap:VTBBAP]", "--json") == 0
    r = reply(capsys)
    assert (r["action"], r["ok"], r["result"], r["writes"], r["via"]) == ("pause", True, "paused", ["note_edit"],
                                                                          "app:desktop")
    first = record(via="app:desktop", why="coming back after the trial", ref="[ap:VTBBAP]")
    assert rules.pause_record(note(env)) == first
    assert note(env).startswith(before.rstrip("\n") + "\n\n```yaml\nprogram_pause:\n")
    assert note(env).endswith("  unpaused_via: null\n```\n") and note(env).count("program_pause:") == 1
    assert ('  # Dan\'s acts only. Whether a pause is in force is Program Core\'s answer (oc.sh pause "[ap:PRG001]" '
            '--status). Written only by oc.sh pause.\n  paused_at: "' + iso(NOW) + '"\n  by: Dan\n  via: app:desktop\n'
            ) in note(env)
    assert r["pause"]["in_force"] is True and r["pause"]["since"] == NOW and r["pause"]["underlying"] == "done"
    assert r["message"] == f"⏸ Paused {ROOT} since {iso(NOW)} by Dan (via app:desktop) · underlying done"
    assert not any(b["errors"] for b in oc_records_check.check_note(note(env), require_interface=True))

    env.state["now"] = NOW + 60
    assert env.run("--undo", "--by", "Dan", "--via", "app:phone", "--json") == 0
    r = reply(capsys)
    assert (r["action"], r["result"], r["writes"]) == ("unpause", "unpaused", ["note_edit"])
    lifted = {**first, "unpaused_at": iso(NOW + 60), "unpaused_by": "Dan", "unpaused_via": "app:phone"}
    assert rules.pause_record(note(env)) == lifted and note(env).count("program_pause:") == 1
    assert not any(b["errors"] for b in oc_records_check.check_note(note(env), require_interface=True))
    assert r["pause"]["in_force"] is False and r["pause"]["ended"] == {"by": "unpause", "at": NOW + 60}
    assert r["message"] == f"▶ Unpaused {ROOT}: it reads done"

    env.state["now"] = NOW + 120
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and r["pause"]["since"] == NOW + 120
    assert rules.pause_record(note(env)) == record(paused_at=iso(NOW + 120))
    assert note(env).startswith(before.rstrip("\n") + "\n\n```yaml\nprogram_pause:\n")   # still one block, in place
    assert note(env).count("program_pause:") == 1 and env.wf.edits == 3


def test_why_is_one_line_and_ref_one_handle_and_an_escaped_root_takes_the_block_at_its_end(env, capsys, tmp_path):
    """--why-file's lines join into one; a bare core is the handle; a root note whose quotes come back escaped (some
    cached roots store &quot;) is edited by its exact text all the same."""
    env.wf.nodes[ROOT]["note"] = root_note(escaped=True)
    why = tmp_path / "why.md"
    why.write_text("Coming back to it\nafter the trial,  with $5 and `ticks`.\n", encoding="utf-8")
    assert env.run("--by", "Dan", "--why-file", str(why), "--ref", "vtbbap", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused"
    assert rules.pause_record(note(env)) == record(why="Coming back to it after the trial, with $5 and `ticks`.",
                                                   ref="[ap:VTBBAP]")
    assert note(env).startswith(root_note(escaped=True).rstrip("\n") + "\n\n```yaml\n")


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
    assert rules.pause_record(note(env))["paused_at"] == iso(NOW) and env.wf.edits == 1
    assert env.run("--undo", "--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "unpaused"
    env.state["now"] = NOW + 10
    assert env.run("--undo", "--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "not_paused" and env.wf.edits == 2
    assert r["message"] == f"Not paused (its pause ended by unpause at {iso(NOW + 5)}): nothing written."


def test_the_no_op_is_program_cores_answer_never_the_records(env, capsys):
    """§5.4, invariant 1: whether the pause is in force is Program Core's answer. A resume after the pause ends it
    (the card's resumed_at) while the record still holds no unpause: an unpause is then a no-op, and a pause writes
    a new act."""
    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"
    env.meta.feeds["records"].cards[ROOT] = {"resumed_at": NOW + 30}
    env.state["now"] = NOW + 60
    assert env.run("--undo", "--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "not_paused" and r["pause"]["ended"] == {"by": "resume", "at": NOW + 30}
    assert rules.pause_record(note(env))["unpaused_at"] is None and env.wf.edits == 1
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "paused" and r["pause"]["in_force"] is True and r["pause"]["since"] == NOW + 60
    assert rules.pause_record(note(env))["paused_at"] == iso(NOW + 60) and env.wf.edits == 2


def test_u03_a2_a_plain_ruling_leaves_dans_pause_for_his_unpause_and_the_follow_up_line(env, capsys):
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
    meta = program_core(monkeypatch, env.wf)                  # indexed as a full program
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


def workflowy_silent(env):
    async def down(handle):
        raise ConnectionResetError(104, "Connection reset by peer")
    env.wf.read_note_text = down


def registry_unread(env):
    env.wf.nodes[ROOT]["note"] = with_archive(root_note(), handle="[ap:GONE00]")   # its sessions archive is gone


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


def test_program_core_that_cannot_answer_is_cant_tell_and_its_unknown_record_a_conflict(env, capsys, monkeypatch):
    """§6.3 exit 4: with a block in the root, Program Core is asked whether it is in force; when it cannot answer,
    nothing is written. A block Program Core cannot read is a conflict that names records_check."""
    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"

    class Unread:
        def program(self, *a, **k):
            raise ConnectionError("the store is locked")
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: Unread())
    env.state["now"] = NOW + 60
    assert env.run("--undo", "--by", "Dan", "--json") == 4
    r = reply(capsys)
    assert r["refusal"]["class"] == "transient" and r["message"].startswith(
        "Can't tell whether it is paused now: Program Core could not read it (ConnectionError: the store is locked)")
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: env.meta)
    env.wf.nodes[ROOT]["note"] = note(env).replace("  by: Dan\n", "  by: Manager\n", 1)
    assert env.run("--undo", "--by", "Dan", "--json") == 3
    r = reply(capsys)
    assert r["refusal"]["class"] == "conflict" and "says by: Manager" in r["message"]
    assert f'`oc.sh records_check "{ROOT}"` names the fix' in r["message"] and env.wf.edits == 1


def test_real_quiescence_through_program_core_refuses_a_busy_member_and_a_session_it_cannot_read(env, capsys,
                                                                                                monkeypatch):
    """The pause runs the seal's own quiescence (oc_seal.quiescence over Program Core's fresh members): a busy seat
    of the program refuses `running`; a member Program Core cannot read now is "can't tell" (exit 4)."""
    monkeypatch.setattr(oc_seal, "quiescence", env.real_quiescence)
    meta = program_core(monkeypatch, env.wf, sessions=[card(C1, program=ROOT, title=f"{ROOT}-001 · Test")])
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
    assert env.wf.edits == 0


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
    assert env.wf.edits == 0 and rules.pause_record(note(env)) is None


# ----------------------------------------------------------------------------- the lock, the write and its read-back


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
        assert env.wf.edits == 0
        monkeypatch.setattr(oc_seal, "LOCK_SECONDS", 10.0)
        release = threading.Timer(0.6, lambda: fcntl.flock(fd, fcntl.LOCK_UN))
        release.start()
        started = time.monotonic()
        assert env.run("--by", "Dan", "--json") == 0
        assert time.monotonic() - started >= 0.5 and reply(capsys)["result"] == "paused"
        release.join()
    finally:
        os.close(fd)


def test_an_edit_its_read_back_does_not_confirm_is_uncertain_exit_5_and_never_re_sent(env, capsys):
    """§7, §9 P2: an edit acknowledged but not in the note, or changed by another writer before the read-back, is
    uncertain (exit 5), sent once; the next press looks first (here: Program Core reads it paused, a no-op)."""
    env.wf.then = ["ignored"]
    assert env.run("--by", "Dan", "--json") == 5
    r = reply(capsys)
    assert (r["refusal"]["class"], r["writes"]) == ("uncertain", ["note_edit"]) and env.wf.edits == 1
    assert "Workflowy acknowledged it, but its read-back did not confirm it (the root's program_pause block reads " \
           "absent). Not re-sent" in r["message"]
    assert rules.pause_record(note(env)) is None
    env.wf.then = ["skewed"]
    assert env.run("--by", "Dan", "--json") == 5
    r = reply(capsys)
    assert r["refusal"]["class"] == "uncertain" and env.wf.edits == 2 and '"why": "a hand edit"' in r["message"]
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "already_paused" and env.wf.edits == 2


def test_a_lost_reply_is_read_back_landed_it_is_done_not_landed_it_is_uncertain(env, capsys):
    """§7: a lost reply is never re-sent. The read-back decides: the block as written is done (exit 0); a note
    without it is uncertain (exit 5), and the next press finds the asked state or writes it once."""
    env.wf.fail["edit"] = [("lost", None)]                 # the reply is lost and nothing landed
    assert env.run("--by", "Dan", "--json") == 5
    r = reply(capsys)
    assert (r["refusal"]["class"], r["writes"]) == ("uncertain", []) and "its reply was lost" in r["message"]
    assert rules.pause_record(note(env)) is None and env.wf.edits == 1
    env.wf.then = ["lost_after"]                           # the edit landed; its reply was lost
    assert env.run("--by", "Dan", "--json") == 0
    r = reply(capsys)
    assert (r["result"], r["writes"]) == ("paused", ["note_edit"]) and env.wf.edits == 2
    assert any("the read-back shows the block as written" in n for n in r["notes"])


def test_a_refused_edit_keeps_its_class_and_writes_nothing(env, capsys):
    """The seal's write classes: an account refusal (the queue pauses everything, nothing re-sent) and a transient
    refusal are exit 4; an archived root at the edit is exit 3; the note is unchanged."""
    held = note(env)
    for hook, code, cls in ((("error", {"code": "account_write_blocked", "message": "WFB(3) Account writes are blocked until 19:40"}), 4, "account"),
                            (("error", "WriteGovernorDeferredError: slot is over an hour out"), 4, "transient"),
                            (("error", {"code": "archived_node_read_only", "message": "No action was taken"}), 3, "archived")):
        env.wf.fail["edit"] = [hook]
        assert env.run("--by", "Dan", "--json") == code
        r = reply(capsys)
        assert (r["refusal"]["class"], r["writes"]) == (cls, []) and "Nothing written" in r["message"]
    assert note(env) == held and env.wf.writes == []


def test_an_unanswering_daemon_is_one_transient_json_reply(env, capsys, monkeypatch):
    monkeypatch.setattr(oc_seal, "client", lambda: Down())
    assert env.run("--by", "Dan", "--json") == 4
    r = reply(capsys)
    assert (r["refusal"]["class"], r["message"]) == ("transient", "Workflowy didn't answer. Nothing written.")


def test_an_unexpected_error_is_transient_before_the_write_and_uncertain_after(env, capsys, monkeypatch):
    """Never a traceback in place of the reply: before the write it is transient (exit 4); once the edit landed it is
    uncertain (exit 5)."""
    real = oc_pause.block_edit
    monkeypatch.setattr(oc_pause, "block_edit", lambda *a: {}["boom"])
    assert env.run("--by", "Dan", "--json") == 4
    r = reply(capsys)
    assert r["refusal"]["class"] == "transient" and "before anything was written" in r["message"]
    monkeypatch.setattr(oc_pause, "block_edit", real)
    reads = {"n": 0}
    read_node = oc_seal.read_node

    async def broken_read_back(wf, handle):
        reads["n"] += 1
        if reads["n"] == 2:
            raise KeyError("the read-back broke")
        return await read_node(wf, handle)
    monkeypatch.setattr(oc_seal, "read_node", broken_read_back)
    assert env.run("--by", "Dan", "--json") == 5
    r = reply(capsys)
    assert (r["refusal"]["class"], r["writes"]) == ("uncertain", ["note_edit"])


# ----------------------------------------------------------------------------- --dry-run, --status, --help


def test_dry_run_writes_nothing_and_says_what_it_would_write(env, capsys):
    assert env.run("--by", "Dan", "--why", "a trial", "--dry-run") == 0
    out = capsys.readouterr().out
    assert '  why: "a trial"\n' in out and "would append the program_pause block" in out
    assert f"DRY RUN — would pause {ROOT} at {iso(NOW)} (via cli); nothing written." in out
    assert env.run("--by", "Dan", "--dry-run", "--json") == 0
    r = reply(capsys)
    assert (r["result"], r["writes"], r["pause"]) == ("would_pause", [], None)
    assert env.wf.edits == 0 and rules.pause_record(note(env)) is None
    assert env.run("--by", "Dan", "--json") == 0 and reply(capsys)["result"] == "paused"
    assert env.run("--undo", "--by", "Dan", "--dry-run", "--json") == 0
    r = reply(capsys)
    assert r["result"] == "would_unpause" and r["pause"]["in_force"] is True and env.wf.edits == 1
    assert any("would edit the program_pause block in place" in n for n in r["notes"])


def test_status_prints_program_cores_answer_and_the_record_and_writes_nothing(env, capsys):
    """§5.3: --status reads Program Core fresh and prints its answer and the record; no lock, no write."""
    assert env.run("--status", "--json") == 0
    r = reply(capsys)
    assert (r["action"], r["ok"], r["result"], r["via"], r["pause"]) == ("status", True, "status", None, None)
    assert r["message"] == "not paused · reads done"
    assert "Program Core, read fresh now: status done" in r["notes"] and "record: no program_pause block" in r["notes"]
    assert env.run("--by", "Dan", "--why", "a trial", "--json") == 0 and reply(capsys)["result"] == "paused"
    assert env.run("--status") == 0
    out = capsys.readouterr().out
    assert f"⏸ paused since {iso(NOW)} by Dan (via cli) · underlying done · why: a trial" in out
    assert "status paused" in out and f'record: {{"paused_at": "{iso(NOW)}", "by": "Dan"' in out
    assert env.run("--status", "--json") == 0
    r = reply(capsys)
    assert r["pause"]["in_force"] is True and r["pause"]["underlying"] == "done" and env.wf.edits == 1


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
