"""U3's fix leg (WorkOrder [ap:LPP1YU]; contract [ap:1AJIEE] rev 3 §§6.3, 6.5, 6.7, 6.8, 7):

U3F-W1 · a failed adopted manual fork has one handler, the engine. When `fork --self` has transferred the delivered
returns into the engine's handling action (entry manual), the call's own wait never tells the base to fork again or to
handle the return itself: attempt 1 ending without an account or a usable page says the engine retries once and hands
the returns back only by its own notice, and the engine's attempt 2 still launches once. An unadopted manual fork that
ends without an account keeps today's words.

U3F-W2 · a base's startup record claims only what reached the base. `oc.sh conductor_loads summary` prints the startup
material in parts that each arrive whole inline (Claude Code's 30,000 characters, the OpenCode guard's 51,200 bytes),
each part but the last naming the next; `--record` records exactly the parts printed, so a run that stops after part 1
records no witness from part 2, and the fork lane's packet subtracts only the recorded spans.

The engine store, the fork lane, U2's dispatcher and action child, P2's real read-only arm resolver and the CLIs are
the real ones (the Leg 5 and P4 fixtures); the native boundaries are the existing fakes.
"""
from __future__ import annotations

import json
import re
import shlex
from copy import deepcopy
from types import SimpleNamespace

import pytest

import conductor_loads
import oc_backend
import oc_claude
import oc_manager_fork
import oc_seat
from engine.switchboard import conductor_forks, return_actions, return_lanes
from test_conductor_fork_manual_retry_and_doors import _deliver_lane2, file_env  # noqa: F401
from test_conductor_loads import POINTERS, _PointRead, doc, program_sources
from test_oc_manager_fork import ENTRY, ME as OC_ME, NEW as OC_NEW, NEXT as OC_NEXT, conducting as oc_conducting, native  # noqa: F401
from test_oc_seat_conductor_fork import CON, PROGRAM, RET, conducting, waits  # noqa: F401
from test_switchboard_conductor_forks import P, env, fork_rows, qualify, run_child  # noqa: F401

TODAY = ("⚠️ needs attention: Conductor fork {fork} ended without its account. Look (`oc.sh seat info {fork}`), then "
         "fork again with the same --return and `--note 'fork {fork} died on this return'`; a second failure: handle the "
         "return yourself.")


def _args(**over):
    return SimpleNamespace(**{"fork_self": True, "returns": [RET], "note": None, "max": None, "variant": None,
                              "allow_high_context": False, **over})


def _engine_owns_it(out: str, action) -> None:
    """The adopted wait's words: the engine's action and its one automatic retry; never the base's own retry."""
    assert f"the engine's return action {action}" in out
    assert "retries once by itself (attempt 2" in out and "only by its own notice" in out
    assert "fork again" not in out and "handle the return yourself" not in out and "── account ──" not in out


def _attempt_two_launches_once(env, row_id, first) -> None:
    run_child(env, row_id)                                   # the engine adopts the manual door's attempt 1: running
    assert return_actions._row(env.store, row_id, by_id=True)["evidence"]["phase"] == "running"
    env.native.fails(first)                                  # attempt 1 definitely ended without a page
    run_child(env, row_id)
    assert [launch["attempt"] for launch in env.native.launched] == [2]
    run_child(env, row_id)                                   # attempt 2 still running: nothing more is launched
    assert len(env.native.launched) == 1


# ---------------------------------------------------------------- U3F-W1


@pytest.mark.parametrize("code,last_words", [(oc_backend.EXIT_ATTENTION, ""),
                                             (oc_backend.EXIT_DONE, "API Error: 529 overloaded; the turn stopped")])
def test_a_failed_adopted_manual_fork_on_claude_leaves_the_return_to_the_engine(conducting, file_env, monkeypatch,
                                                                                 capsys, code, last_words):
    """The adopted command returns after launch; an explicit later wait retains the engine-owned failure wording."""
    env = file_env
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)
    rid, lane2 = _deliver_lane2(env, "ses_w1c", base_session=CON, monkeypatch=monkeypatch)
    conducting["host"].record["last_input_uuid"] = lane2["input_id"]
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))
    monkeypatch.setattr(oc_claude, "wait", waits(code, last_words)[0])
    assert oc_seat.cmd_fork_self(_args()) == 0
    row, = fork_rows(env, PROGRAM)
    first = row["evidence"]["manual_launch"]["native_id"]
    got = oc_seat.conductor_fork_wait(first, max_s=3000)
    out = capsys.readouterr().out
    assert int(got) == oc_backend.EXIT_ATTENTION and first == conducting["started"][-1]["execution_id"]
    _engine_owns_it(out, row["id"])
    assert not last_words or last_words not in out                       # no error passed off as an account
    _attempt_two_launches_once(env, row["id"], first)


def test_an_explicit_wait_on_an_adopted_manual_fork_can_still_print_its_page(conducting, file_env, monkeypatch,
                                                                          capsys):
    """Only an explicit later wait prints the page; the adopted launch command owns no completion doorbell."""
    env = file_env
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)
    _, lane2 = _deliver_lane2(env, "ses_w1p", base_session=CON, monkeypatch=monkeypatch)
    conducting["host"].record["last_input_uuid"] = lane2["input_id"]
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))
    monkeypatch.setattr(oc_claude, "wait", waits(oc_backend.EXIT_DONE, "Done.\n\nCONDUCTOR PAGE · [ap:PAGE01]")[0])
    monkeypatch.setattr(oc_seat, "_fork_end_lines", lambda fork: [])
    assert oc_seat.cmd_fork_self(_args()) == 0
    row, = fork_rows(env, PROGRAM)
    assert oc_seat.conductor_fork_wait(row["evidence"]["manual_launch"]["native_id"], max_s=3000) == 0
    out = capsys.readouterr().out
    assert "── account ──\nDone.\n\nCONDUCTOR PAGE · [ap:PAGE01]" in out and "retries once" not in out


def test_a_failed_adopted_manual_fork_on_opencode_leaves_the_return_to_the_engine(oc_conducting, file_env,
                                                                                   monkeypatch, capsys):
    """The OpenCode command returns after transfer; an explicit later wait keeps the same recovery wording."""
    env = file_env
    rid, lane2 = _deliver_lane2(env, "ses_w1o", base_session=OC_ME, monkeypatch=monkeypatch)
    history = [{"id": OC_NEXT, "type": "assistant"}, {"id": ENTRY, "type": "assistant"},
               {"id": lane2["input_id"], "type": "user"}]
    monkeypatch.setattr(oc_manager_fork, "oc_recent_messages", lambda sid, n=20: list(history))
    monkeypatch.setattr(oc_manager_fork, "oc_messages", lambda sid: list(reversed(history)))
    for name in ("CC_CONTEXT_EXECUTION_ID", "CC_CONTEXT_BINDING", "CC_CONTEXT_HOST_SOCKET", "AGY_CONTEXT_EXECUTION_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_SESSION_ID", OC_ME)
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))

    def wait_any(sid, max_s, superseded=None, tail=None, result_text=None):
        assert sid == OC_NEW
        print(f"⚙️  {OC_NEW} idle · no assistant text")
        return oc_backend.EXIT_DONE
    monkeypatch.setattr(oc_seat, "wait_any", wait_any)
    assert oc_seat.cmd_fork_self(_args()) == 0
    got = oc_seat.conductor_fork_wait(OC_NEW, max_s=3000)
    out = capsys.readouterr().out
    row, = fork_rows(env, PROGRAM)
    assert row["evidence"]["manual_launch"]["native_id"] == OC_NEW and int(got) == oc_backend.EXIT_ATTENTION
    _engine_owns_it(out, row["id"])
    _attempt_two_launches_once(env, row["id"], OC_NEW)


def test_an_unadopted_manual_fork_that_ends_without_an_account_keeps_todays_words(conducting, file_env, monkeypatch,
                                                                                  capsys):
    """A program that has not adopted: the same delivered return and a live engine store, but today's fork and today's
    words, byte for byte; no handling action exists."""
    env = file_env
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)
    _, lane2 = _deliver_lane2(env, "ses_w1u", base_session=CON, monkeypatch=monkeypatch)
    conducting["host"].record["last_input_uuid"] = lane2["input_id"]
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "heavy"})
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: pytest.fail("an unadopted call waited on the engine"))
    monkeypatch.setattr(oc_claude, "wait", waits(oc_backend.EXIT_ATTENTION)[0])
    got = oc_seat.cmd_fork_self(_args())
    out = capsys.readouterr().out
    fork = conducting["started"][-1]["execution_id"]
    assert int(got) == oc_backend.EXIT_ATTENTION and fork_rows(env, PROGRAM) == []
    assert out.endswith(TODAY.format(fork=fork) + "\n")
    assert oc_seat._adopted_manual_action(fork) is None


# ---------------------------------------------------------------- U3F-W2


def _big_sources(manifest):
    """A program whose startup material is several parts: a long multi-byte core note and one line longer than a
    part (only such a line is ever cut inside itself)."""
    long = "".join(f"Rule {i} · keep — 🍴 the line the base must read whole, and every word of it, too.\n"
                   for i in range(1_400))
    return program_sources(manifest, **{
        "[ap:RDT0YE]": doc("# [ap:RDT0YE]\n" + long + "core-marker-[ap:RDT0YE].\n", "[ap:RDT0YE]", 100),
        "[ap:93GK36]": doc("# [ap:93GK36]\n" + "é" * 40_000 + "\ncore-marker-[ap:93GK36].\n", "[ap:93GK36]", 100)})


def _cli(monkeypatch, env, docs, tmp_path):
    import oc_conductor_loads as cli
    monkeypatch.setattr(cli, "CLIENT", lambda: _PointRead(docs))
    monkeypatch.setattr(cli, "STORE", lambda: env.store)
    monkeypatch.setattr(cli, "CACHE_DIR", tmp_path / "startup-cache", raising=False)

    async def pointers(program, client, *, base=None):
        return deepcopy(POINTERS)
    monkeypatch.setattr(conductor_loads, "program_pointers", pointers)
    monkeypatch.setattr(conductor_loads, "resident_set", lambda *a, **k: pytest.fail("never the resident set"))
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-conductor")      # the fresh base's own turn
    return cli


def _run_part(cli, capsys, argv) -> str:
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-16-le")) // 2 <= conductor_loads.PART_UNITS            # Claude Code: whole, inline
    assert len(out.encode("utf-8")) <= conductor_loads.PART_BYTES                      # the OpenCode guard: whole
    return out


def test_startup_material_arrives_in_whole_parts_and_the_record_holds_only_printed_spans(env, monkeypatch, tmp_path,
                                                                                     capsys):
    manifest = conductor_loads.load_manifest()
    docs = _big_sources(manifest)
    cli = _cli(monkeypatch, env, docs, tmp_path)
    material = conductor_loads.startup_material({**deepcopy(POINTERS), "sources": docs}, manifest)
    layout = conductor_loads.startup_parts(material)
    count = layout["count"]
    assert count >= 3 and len(material["text"].encode("utf-8")) > 2 * conductor_loads.PART_BYTES
    assert "".join(p["body"] for p in layout["parts"]) == material["text"]            # the whole, never capped
    whole = set(material["inventory"]["witnesses"])

    # part 1, then the run stops: the record names no witness from part 2
    out = _run_part(cli, capsys, ["summary", P, "--record"])
    assert out.startswith(f"## Startup material · part 1 of {count} · material sha256 {layout['material_sha256'][:16]}")
    assert layout["parts"][0]["body"] in out and "Recorded as cc-conductor's startup inventory" in out
    follow = re.search(r"Run next: `(.+)`", out).group(1)
    assert follow.startswith("bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh "
                             "conductor_loads summary") and follow.endswith("--part 2")
    assert f"--record --material-sha256 {layout['material_sha256']}" in follow
    first = conductor_forks.startup_record(env.store, P, "cc-conductor")
    assert first["parts"] == {"material_sha256": layout["material_sha256"], "of": count, "printed": [1]}
    in_part_two = {e["witness"] for e in material["inventory"]["entries"]
                   if any(2 in layout["_coverage"].get(((e["source"], e["source_digest"], e["revision_or_modified"]), n),
                                                       set()) for n in range(e["start_line"], e["end_line"] + 1))}
    assert in_part_two and not in_part_two & set(first["witnesses"])
    assert first["witnesses"] and set(first["witnesses"]) < whole
    assert set(first["witnesses"]) == set(conductor_loads.printed_inventory(material, layout, {1})["witnesses"])

    # the fork lane's packet against that record subtracts only the recorded spans
    monkeypatch.setattr(env.F, "MATERIAL", lambda program, act: {**deepcopy(POINTERS), **act, "sources": docs})
    qualify(env, "ses_parts")
    fork, = [r for r in fork_rows(env) if not (r["evidence"] or {}).get("record")]
    run_child(env, fork["id"])
    packet = env.native.launched[-1]["packet"]
    recorded = [e for e in first["entries"] if e["witness"] != (first.get("baton") or {}).get("witness")]
    assert f"Inherited unchanged: {len(recorded)} standing source spans" in packet
    assert "core-marker-[ap:QE4RXD]" not in packet                                    # printed in part 1: inherited
    assert "new: [ap:RDT0YE]" in packet and "core-marker-[ap:RDT0YE]" in packet        # never reached the base: sent
    assert "new: [ap:93GK36]" in packet
    assert ("new: the generated card" in packet) == ("card" not in first)

    # every further part, each by the command the one before names: the record becomes exactly their union
    printed = [1]
    while follow:
        number = int(follow.rsplit("--part ", 1)[1])
        out = _run_part(cli, capsys, shlex.split(follow)[3:])
        assert f"· part {number} of {count} ·" in out and layout["parts"][number - 1]["body"] in out
        printed.append(number)
        match = re.search(r"Run next: `(.+)`", out)
        follow = match.group(1) if match else None
    assert printed == list(range(1, count + 1)) and f"✅ Part {count} of {count}" in out
    last = conductor_forks.startup_record(env.store, P, "cc-conductor")
    assert last["parts"]["printed"] == printed and set(last["witnesses"]) == whole
    assert last["card"] == material["inventory"]["card"] and last["baton"] == material["inventory"]["baton"]


def test_summary_later_parts_use_part_one_snapshot_without_workflowy(env, monkeypatch, tmp_path, capsys):
    """A later command reads the first assembly, even after sources move; losing that snapshot never reassembles."""
    manifest = conductor_loads.load_manifest()
    docs = _big_sources(manifest)
    cli = _cli(monkeypatch, env, docs, tmp_path)
    reads = []
    read_documents = conductor_loads.read_documents

    async def counted(handles, wf):
        reads.append(list(handles))
        return await read_documents(reads[-1], wf)
    monkeypatch.setattr(conductor_loads, "read_documents", counted)
    initial = ["summary", P, "--json", "--record", "--base", "cc-cache-base",
               "--init-model-page", "[ap:P7G3HA]", "--running-relay"]
    assert cli.main(initial) == 0
    first = json.loads(capsys.readouterr().out)
    digest = first["part"]["material_sha256"]
    follow = shlex.split(first["part"]["next"])[3:]   # after bash, oc.sh and conductor_loads
    material = conductor_loads.startup_material({**deepcopy(POINTERS), "live_relay": True, "sources": docs}, manifest)
    layout = conductor_loads.startup_parts(material)
    assert len(reads) == 1 and layout["material_sha256"] == digest

    docs["[ap:RDT0YE]"] = doc("A newer, much shorter source.\n", "[ap:RDT0YE]", 101)
    assert cli.main(follow) == 0
    second = json.loads(capsys.readouterr().out)
    assert len(reads) == 1, "part 2 must not call read_documents again"
    assert second["part"]["number"] == 2 and second["part"]["material_sha256"] == digest
    assert layout["parts"][1]["body"] in second["text"]
    assert second["inventory"] == first["inventory"] and second["profile"] == "running_relay"
    assert second["recorded"]["parts"] == [1, 2]
    assert conductor_forks.startup_record(env.store, P, "cc-cache-base")["parts"]["material_sha256"] == digest
    assert follow[follow.index("--material-sha256") + 1] == digest and len(digest) == 64
    snapshot = cli.CACHE_DIR / f"{digest}.json"
    assert json.loads(snapshot.read_text(encoding="utf-8"))["text"] == material["text"]
    snapshot.unlink()

    for missing in (follow, ["summary", P, "--part", "2"]):
        with pytest.raises(SystemExit) as bad:
            cli.main(missing)
        assert bad.value.code == 2 and "--part 1" in capsys.readouterr().err
        assert len(reads) == 1, "a missing snapshot must not fall back to live Workflowy"
    assert cli.main(initial) == 0                              # a fresh part 1 does read the new sources
    fresh = json.loads(capsys.readouterr().out)
    assert len(reads) == 2 and fresh["part"]["material_sha256"] != digest
    assert fresh["recorded"]["parts"] == [1]                   # different material never unions old printed parts


def test_a_material_that_fits_one_part_is_one_part_and_parts_never_drop_a_line():
    manifest = conductor_loads.load_manifest()
    small = conductor_loads.startup_material({**deepcopy(POINTERS), "sources": program_sources(manifest)}, manifest)
    one = conductor_loads.startup_parts(small)
    assert one["count"] == 1 and one["parts"][0]["body"] == small["text"]
    assert set(conductor_loads.printed_inventory(small, one, {1})["witnesses"]) == set(small["inventory"]["witnesses"])
    # with a tiny part the same material still arrives whole, line by line; a span split across parts counts only
    # when every part that carries one of its lines was printed
    tiny = conductor_loads.startup_parts(small, units=2_400, octets=2_600)
    assert tiny["count"] > 1 and "".join(p["body"] for p in tiny["parts"]) == small["text"]
    assert all(len(p["body"].encode("utf-8")) <= 600 for p in tiny["parts"])
    last_only = conductor_loads.printed_inventory(small, tiny, {tiny["count"]})
    for entry in last_only["entries"]:
        version = (entry["source"], entry["source_digest"], entry["revision_or_modified"])
        assert all(tiny["_coverage"][(version, n)] == {tiny["count"]}
                   for n in range(entry["start_line"], entry["end_line"] + 1))
    assert set(conductor_loads.printed_inventory(small, tiny, range(1, tiny["count"] + 1))["witnesses"]) == \
        set(small["inventory"]["witnesses"])


def test_the_startup_output_names_the_two_decision_inputs_it_does_not_read():
    """U3F-L4: the accepted-frontier chronology and the memory-cited DECISIONs are named under Not obtained when the
    adapter supplies neither; supplied, they are not."""
    manifest = conductor_loads.load_manifest()
    docs = program_sources(manifest)
    plain = conductor_loads.startup_material({**deepcopy(POINTERS), "sources": docs}, manifest)
    named = [g for g in plain["unavailable"] if g.get("source") == "decisions"]
    assert len(named) == 2 and "accepted-frontier chronology" in named[0]["reason"]
    assert "cited as sources by live memory" in named[1]["reason"] and "accepted-frontier chronology" in plain["text"]
    supplied = deepcopy(POINTERS)
    supplied["decision_inputs"].update(unabsorbed=[], live_sources=[])
    full = conductor_loads.startup_material({**supplied, "sources": docs}, manifest)
    assert not [g for g in full["unavailable"] if g.get("source") == "decisions"]
    assert json.dumps(full["inventory"])                                               # still plain JSON
