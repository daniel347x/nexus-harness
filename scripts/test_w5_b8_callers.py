"""W5-B.8 caller cutovers: one oc_peek --sid and stallwatch/wake.sh read Room alone.

No native session listing, active-status read, host inventory, `view --running` or per-session `peek` child runs on
either path; an unread Room, coverage or tool state is reported as UNKNOWN, never as an empty or idle success.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import pytest

import oc_peek
from fixtures.w1_fixtures import make_card1

SCRIPTS = Path(__file__).resolve().parent
SID = "ses_w5b8caller000000000001"
SID2 = "ses_w5b8caller000000000002"
CC = "cc-aabbccdd-abcd-4000-8123-ae0102030405"
AGY = "agy-9369d651-1111-4111-8111-111111111111"


# ------------------------------------------------------------------------------------ oc_peek --sid (Room alone)


def room_row(sid, title=None, phase="done", parent=None, agent=None, model=None):
    """One in-memory Room session row: a constructor-valid card/1 plus the typed facts Room projects."""
    from engine.meta import rules
    facts = {"card1": make_card1(sid, phase=phase, parent=parent)}
    if agent:
        facts["agent"] = agent
    if model:
        facts["model"] = model
    return {"id": sid, "backend": rules.backend_of(sid), "title": title or sid, "parent": parent, "facts": facts}


def open_room(*rows):
    """A fresh Room over an in-memory store with the given zero-argument row builders."""
    from engine.room import Room
    from fixtures.w1_fixtures import make_meta_store
    return Room.over(make_meta_store(sessions=[make() for make in rows]))


def peek_args(sid=None, **extra):
    return argparse.Namespace(**({"sid": sid, "program": None, "worker": None, "index": True, "grep": None,
                                  "regex": False, "at": None, "before": 3, "after": 5, "turns": None, "since": None,
                                  "tools": None, "crop": None, "full": False, "original": False, "all": False}
                                 | extra))


def fake_conversation(monkeypatch, seen=None):
    def conversation(sid, *, original=False, include_tool_bodies=False, **_kw):
        if seen is not None:
            seen.append((sid, original, include_tool_bodies))
        return {"messages": [{"id": "m1", "type": "user", "time": {"created": 1_700_000_000_000}, "text": "hi"}],
                "copy": "live", "label": "live", "row": None}
    monkeypatch.setattr(oc_peek, "conversation", conversation)


@pytest.mark.parametrize("handle,expected", [
    (SID, SID), ("opencode:" + SID, SID),
    (CC, CC), (CC[3:], CC), ("claude:" + CC[3:], CC),
    (AGY, AGY),
])
def test_peek_sid_exact_forms_resolve_through_room_without_native_reads(monkeypatch, capsys, handle, expected):
    """Exact ids (a bare Claude UUID and the History-key aliases included) go through Room.session alone."""
    monkeypatch.setattr(oc_peek, "_open_room",
                        lambda: open_room(lambda: room_row(SID, "oc fixture"),
                                          lambda: room_row(CC, "cc fixture"),
                                          lambda: room_row(AGY, "agy fixture")))
    monkeypatch.setattr(oc_peek, "oc_sessions",
                        lambda: pytest.fail("--sid must not list every OpenCode session"))
    monkeypatch.setattr(oc_peek, "oc_status", lambda: pytest.fail("--sid must not read the active set"))
    monkeypatch.setattr(oc_peek, "claude_inventory", lambda **kw: pytest.fail("--sid must not read a host inventory"))
    seen = []
    fake_conversation(monkeypatch, seen)
    with pytest.raises(SystemExit) as done:
        oc_peek.main(["--sid", handle, "--index"])
    assert done.value.code == 0
    assert [call[0] for call in seen] == [expected]


class FakeRoom:
    """A Room-shaped double for page and coverage behavior; store closes are recorded, never real."""

    def __init__(self, exact=None, pages=(), error=None):
        self._exact = exact
        self._pages = list(pages)
        self._error = error
        self.session_calls = []
        self.page_calls = []
        self.store = None

    def session(self, sid):
        self.session_calls.append(sid)
        if self._error is not None:
            return self._error
        return self._exact or {"ok": False, "error": {"code": "not_found", "message": f"no source has {sid}"}}

    def sessions(self, *, prefix, limit, cursor):
        self.page_calls.append((prefix, limit, cursor))
        return self._pages.pop(0)


def peek_row(sid, phase="running", **extra):
    return {"id": sid, "backend": "opencode", "phase": phase, "title": f"{sid} title", "provider": "openai",
            "model": {"id": "gpt-6.1-sol", "provider": "openai", "variant": None}, "agent": "build", "parent": None,
            **extra}


def test_peek_sid_prefix_drains_every_room_page_before_naming_ambiguity(monkeypatch):
    """A prefix is resolved through every Room.sessions page; a second match on the last page still makes it ambiguous."""
    room = FakeRoom(pages=[
        {"ok": True, "items": [peek_row(SID)], "has_more": True, "next_cursor": "page-2",
         "coverage": {"store": "ok", "opencode": "ok"}, "error": None},
        {"ok": True, "items": [peek_row(SID2)], "has_more": False, "next_cursor": None,
         "coverage": {"store": "ok", "opencode": "ok"}, "error": None},
    ])
    monkeypatch.setattr(oc_peek, "_open_room", lambda: room)
    with pytest.raises(SystemExit) as error:
        oc_peek._room_targets("ses_w5b8caller")
    assert "ambiguous" in str(error.value) and SID in str(error.value) and SID2 in str(error.value)
    assert room.page_calls == [("ses_w5b8caller", 500, None), ("ses_w5b8caller", 500, "page-2")]


def test_peek_sid_prefix_resolves_one_session_and_carries_room_phase_model_and_parent(monkeypatch):
    room = FakeRoom(pages=[
        {"ok": True, "items": [peek_row(SID, parent=CC)], "has_more": True, "next_cursor": "page-2",
         "coverage": {"store": "ok", "opencode": "ok"}, "error": None},
        {"ok": True, "items": [], "has_more": False, "next_cursor": None,
         "coverage": {"store": "ok", "opencode": "ok"}, "error": None},
    ])
    monkeypatch.setattr(oc_peek, "_open_room", lambda: room)
    targets, status, backend_ok = oc_peek._room_targets("ses_w5b8caller")
    assert [target["id"] for target in targets] == [SID]
    assert status == {SID: "busy"} and backend_ok == {SID: True}
    assert targets[0]["metadata"] == {"parent_seat": CC}
    assert targets[0]["model"]["id"] == "gpt-6.1-sol" and targets[0]["agent"] == "build"
    assert len(room.page_calls) == 2


@pytest.mark.parametrize("items", [[], [peek_row(SID)]], ids=["no candidate", "one candidate"])
def test_peek_sid_prefix_under_unread_backend_coverage_is_unknown(monkeypatch, items):
    """A missing or single candidate under unread index/backend coverage proves neither absence nor a unique match."""
    room = FakeRoom(pages=[{"ok": True, "items": items, "has_more": False, "next_cursor": None,
                            "coverage": {"store": "ok", "opencode": "silent"}, "error": None}])
    monkeypatch.setattr(oc_peek, "_open_room", lambda: room)
    with pytest.raises(SystemExit) as error:
        oc_peek._room_targets("ses_w5b8caller")
    assert "Room coverage for opencode is silent" in str(error.value)


def test_peek_sid_prefix_under_unread_store_coverage_is_unknown(monkeypatch):
    room = FakeRoom(pages=[{"ok": True, "items": [peek_row(SID)], "has_more": False, "next_cursor": None,
                            "coverage": {"store": "silent", "opencode": "ok"}, "error": None}])
    monkeypatch.setattr(oc_peek, "_open_room", lambda: room)
    with pytest.raises(SystemExit) as error:
        oc_peek._room_targets("ses_w5b8caller")
    assert "Room coverage for store is silent" in str(error.value)


@pytest.mark.parametrize("page", [
    {"ok": True, "items": [peek_row(SID)], "has_more": True, "next_cursor": None,
     "coverage": {"store": "ok", "opencode": "ok"}, "error": None},
    {"ok": True, "items": [peek_row(SID)], "has_more": True, "next_cursor": "page-2",
     "coverage": {"store": "ok", "opencode": "ok"}, "error": None},
    {"ok": True, "items": [peek_row(SID)], "has_more": "yes", "next_cursor": None,
     "coverage": {"store": "ok", "opencode": "ok"}, "error": None},
    {"ok": True, "items": None, "has_more": False, "next_cursor": None,
     "coverage": {"store": "ok", "opencode": "ok"}, "error": None},
], ids=["no next cursor", "repeated cursor", "no has_more flag", "no items list"])
def test_peek_sid_prefix_incomplete_page_continuation_is_unknown(monkeypatch, page):
    pages = [page] if page["has_more"] is not True or page["next_cursor"] != "page-2" else [
        page, {"ok": True, "items": [], "has_more": True, "next_cursor": "page-2",
               "coverage": {"store": "ok", "opencode": "ok"}, "error": None}]
    room = FakeRoom(pages=pages)
    monkeypatch.setattr(oc_peek, "_open_room", lambda: room)
    with pytest.raises(SystemExit) as error:
        oc_peek._room_targets("ses_w5b8caller")
    assert "cannot be resolved" in str(error.value)
    if page["has_more"] is True and page["next_cursor"] == "page-2":
        assert "repeated its cursor" in str(error.value)


def test_peek_sid_prefix_shape_that_can_name_no_runtime_id_is_a_clean_no_match(monkeypatch):
    monkeypatch.setattr(oc_peek, "_open_room", lambda: pytest.fail("a non-id prefix needs no Room read"))
    with pytest.raises(SystemExit) as error:
        oc_peek._room_targets("nonsense")
    assert "no session matches" in str(error.value)

@pytest.mark.parametrize("failure", ["exact unknown", "page unknown", "room unavailable"])
def test_peek_sid_unread_room_is_an_error_never_an_empty_answer(monkeypatch, failure):
    if failure == "exact unknown":
        room = FakeRoom(error={"ok": False, "data": None,
                               "error": {"code": "unknown_coverage", "message": "store: restore_pending"}})
        monkeypatch.setattr(oc_peek, "_open_room", lambda: room)
        with pytest.raises(SystemExit) as error:
            oc_peek._room_targets(SID)
        assert "coverage is unknown" in str(error.value) and "restore_pending" in str(error.value)
    elif failure == "page unknown":
        room = FakeRoom(pages=[{"ok": False, "items": None, "has_more": False, "next_cursor": None,
                                "coverage": {"store": "silent"},
                                "error": {"code": "unknown_coverage", "message": "store: restore_pending"}}])
        monkeypatch.setattr(oc_peek, "_open_room", lambda: room)
        with pytest.raises(SystemExit) as error:
            oc_peek._room_targets("ses_w5b8caller")
        assert "coverage is unknown" in str(error.value)
    else:
        def refuse():
            raise OSError("no engine store at /nowhere")
        monkeypatch.setattr(oc_peek, "_open_room", refuse)
        with pytest.raises(SystemExit) as error:
            oc_peek._room_targets(SID)
        assert "Room is unavailable" in str(error.value) and "no engine store" in str(error.value)


def test_peek_sid_block_names_room_phase_model_and_parent(monkeypatch, capsys):
    row = room_row(SID, "Room titled session", phase="running", parent=CC, agent="build-conductor",
                   model={"id": "gpt-6.1-sol", "providerID": "openai", "variant": "high"})
    monkeypatch.setattr(oc_peek, "_open_room", lambda: open_room(lambda: row))
    fake_conversation(monkeypatch)
    assert asyncio.run(oc_peek.run(peek_args(SID))) == 0
    out = capsys.readouterr().out
    assert "status=busy" in out and "agent=build-conductor" in out
    assert f"parent={CC[:12]}…" in out
    assert "Room titled session" in out


def test_peek_sid_does_not_reconstruct_rich_messages_from_compact_turns(monkeypatch, capsys):
    """The rich read stays conversation's; Room.turns is never called by peek, and --original reaches conversation."""
    seen = []

    def forbidden(*args, **kwargs):
        pytest.fail("peek must not read compact Room turns")

    def rich(sid, *, original=False, include_tool_bodies=False, **kw):
        seen.append((sid, original))
        return {"messages": [{"id": "m1", "type": "user", "time": {"created": 1}, "text": "rich"}],
                "copy": "live", "label": "live", "row": None}

    monkeypatch.setattr(oc_peek, "_open_room", lambda: open_room(lambda: room_row(SID, "fixture")))
    monkeypatch.setattr(oc_peek, "conversation", rich)
    from engine.room import Room
    monkeypatch.setattr(Room, "turns", forbidden, raising=False)
    assert asyncio.run(oc_peek.run(peek_args(SID, original=True))) == 0
    assert seen == [(SID, True)]
    assert "rich" in capsys.readouterr().out


# ------------------------------------------------------------------------------------ stallwatch/wake.sh (Room alone)


def executable(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)

_ABSENT = object()


def wake_tree(tmp_path: Path, pages, turns, *, catalog=True):
    """Stage the real wake.sh beside a fake oc.sh that serves Room pages, turns and logs every call."""
    from test_w6_ops_ipc_p1_prelude import private_env

    root = tmp_path / "tree"
    here = root / "scripts/stallwatch"
    here.mkdir(parents=True)
    (here / "wake.sh").write_bytes((SCRIPTS / "stallwatch/wake.sh").read_bytes())
    data = tmp_path / "data"
    data.mkdir()
    for name, payload in pages.items():
        (data / f"page-{name}.json").write_text(json.dumps(payload), encoding="utf-8")
    (data / "turns").mkdir()
    for sid, payload in turns.items():
        (data / "turns" / f"{sid}.json").write_text(json.dumps(payload), encoding="utf-8")
    feed = tmp_path / "feed.py"
    feed.write_text(
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "with open(os.environ['TEST_CALLS'], 'a') as log: log.write(json.dumps(args) + '\\n')\n"
        "assert '--json' in args, args\n"
        "data = pathlib.Path(os.environ['TEST_DATA'])\n"
        "assert args[:2] in (['room', 'sessions'], ['room', 'turns']), args\n"
        "if args[:2] == ['room', 'sessions']:\n"
        "    name = '1'\n"
        "    if '--cursor' in args: name = args[args.index('--cursor') + 1]\n"
        "    payload = json.loads((data / ('page-' + name + '.json')).read_text())\n"
        "else:\n"
        "    payload = json.loads((data / 'turns' / (args[2] + '.json')).read_text())\n"
        "code = int(payload.pop('__exit__', 0)) if isinstance(payload, dict) else 0\n"
        "print(json.dumps(payload))\n"
        "sys.exit(code)\n",
        encoding="utf-8",
    )
    executable(root / "scripts/oc.sh",
               f'#!/bin/bash\nexec {shlex.quote(sys.executable)} {shlex.quote(str(feed))} "$@"\n')
    bin_dir = tmp_path / "bin"
    executable(bin_dir / "curl", '#!/bin/bash\nprintf \'%s\\n\' '
               '\'{"observation":{"worker_state":"running","coverage":"ok","proxy_pid":42}}\'\n')
    for name in ("grep", "awk"):
        executable(bin_dir / name, '#!/bin/bash\nprintf "%s\\n" "$0" >> "$TEST_SCRAPERS"\nexit 91\n')
    if catalog:
        (root / "scripts/model_catalog.py").write_bytes((SCRIPTS / "model_catalog.py").read_bytes())
        (root / "config").mkdir()
        models = (SCRIPTS.parent / "config/models.json").read_bytes()
        (root / "config/models.json").write_bytes(b"{broken" if catalog == "broken" else models)
    env = private_env(tmp_path)
    calls, scrapers = tmp_path / "calls.jsonl", tmp_path / "scrapers"
    env.update(PATH=f"{bin_dir}:/usr/bin:/bin", TEST_CALLS=str(calls), TEST_SCRAPERS=str(scrapers),
               TEST_DATA=str(data), STALLWATCH_DIR=str(tmp_path / "load"))
    done = subprocess.run(["bash", str(here / "wake.sh")], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    return done, calls, scrapers


def page(items, *, has_more=False, cursor=None, as_of=None, error=None, coverage=None, code=0, ok=None):
    return {"ok": (error is None) if ok is None else ok, "as_of": as_of or time.time(),
            "coverage": coverage if coverage is not None else {"store": "ok", "opencode": "ok"},
            "stale": [], "data": None, "items": items, "has_more": has_more, "next_cursor": cursor,
            "error": error, "__exit__": code}


def turn(ts, states, *, coverage=None, ok=True):
    return {"ok": ok, "as_of": time.time(),
            "coverage": coverage if coverage is not None else {"store": "ok", "opencode": "ok"}, "stale": [],
            "data": {"session": "fixture", "copy": "live"},
            "items": [{"address": "turn:fixture@msg_1", "message_id": "msg_1", "role": "assistant", "ts": ts,
                       "preview": "fixture", "tool_count": len(states),
                       "tool_states": [{"name": name, "state": state} for name, state in states]}],
            "has_more": False, "next_cursor": None, "error": None}


def wake_row(sid, *, phase="running", provider="openai", model=_ABSENT, title="fixture", backend="opencode"):
    if model is _ABSENT:
        model = {"id": "gpt-6.1-sol", "provider": provider, "variant": None}
    return {"id": sid, "backend": backend, "state": "open", "phase": phase, "title": title,
            "provider": provider, "model": model}


def test_wake_drains_every_room_page_and_selects_typed_gpt_running(tmp_path):
    """Two pages, mixed typed provider/model forms, positive GPT selection, and every tool-state verdict."""
    now = time.time()
    old = now - 1500
    rows = {
        SID: wake_row(SID, title="completed and old"),
        SID2: wake_row(SID2, provider="OpenAI", model="openai/gpt-6.2-sol#xhigh", title="string model"),
    }
    pages = {
        "1": page([rows[SID]], has_more=True, cursor="2"),
        "2": page([rows[SID2],
                   wake_row("ses_gpt_o3", model={"id": "o3-pro", "provider": "openai"}),   # not the registry's GPT rule
                   wake_row("ses_other_provider", provider="xai", model={"id": "grok-4.7", "provider": "xai"}),
                   wake_row("ses_no_model", model=None),                                    # unknown model: never GPT
                   wake_row("ses_waiting", phase="waiting"),
                   wake_row("ses_starting", phase="starting"),
                   wake_row("ses_unread_turn", title="unread turn"),
                   wake_row("ses_unknown_state", title="unknown tool state"),
                   wake_row("ses_pending", title="pending tool"),
                   wake_row("ses_old", title="old completed")]),
    }
    turns = {
        SID: turn(old, [("shell", "completed")]),
        SID2: turn(old, [("shell", "running")]),
        "ses_unread_turn": {"ok": False, "data": None, "items": None, "error": {"code": "copy_unavailable",
                                                                                "message": "live unavailable"}},
        "ses_unknown_state": turn(old, [("shell", "?")]),
        "ses_pending": turn(old, [("shell", "pending")]),
        "ses_old": turn(old, [("shell", "completed"), ("read", "completed")]),
    }
    done, calls, scrapers = wake_tree(tmp_path, pages, turns)
    assert done.returncode == 0, (done.stdout, done.stderr)
    asked = [json.loads(line) for line in calls.read_text().splitlines()]
    sessions = [args for args in asked if args[:2] == ["room", "sessions"]]
    assert len(sessions) == 2 and "--cursor" in sessions[1] and sessions[1][sessions[1].index("--cursor") + 1] == "2"
    for args in sessions:
        assert "--running" in args and "--backend" in args and "--provider" in args
        assert args[args.index("--backend") + 1] == "opencode" and args[args.index("--provider") + 1] == "openai"
    assert not any(args and args[0] in ("view", "peek") for args in asked), asked
    assert not any("anthropic" in " ".join(args) or "deepseek" in " ".join(args) or "openrouter" in " ".join(args)
                   for args in asked), asked
    assert not scrapers.exists(), "wake must not scrape CLI text with grep or awk"
    assert "RUNNING 6 OpenCode GPT sessions" in done.stdout, done.stdout
    wanted = [SID, SID2, "ses_unread_turn", "ses_unknown_state", "ses_pending", "ses_old"]
    lines = {sid: line for sid in wanted for line in done.stdout.splitlines() if line.startswith(sid)}
    assert set(lines) == set(wanted)
    excluded = ["ses_gpt_o3", "ses_other_provider", "ses_no_model", "ses_waiting", "ses_starting"]
    assert not any(line.startswith(sid) for sid in excluded for line in done.stdout.splitlines())
    assert "<<< STALL SIGNATURE" in lines[SID], lines[SID]
    assert "<<< STALL SIGNATURE" in lines["ses_old"], lines["ses_old"]
    assert "<<< STALL SIGNATURE" not in lines[SID2], lines[SID2]
    assert "<<< STALL SIGNATURE" not in lines["ses_pending"], lines["ses_pending"]
    assert "<<< STALL SIGNATURE" not in lines["ses_unknown_state"], lines["ses_unknown_state"]
    assert "<<< STALL SIGNATURE" not in lines["ses_unread_turn"], lines["ses_unread_turn"]
    assert "tools: unknown" in lines["ses_unread_turn"] and "live unavailable" in lines["ses_unread_turn"]
    assert "shell [?]" in lines["ses_unknown_state"]
    assert "shell [pending]" in lines["ses_pending"]
    assert "shell [running]" in lines[SID2]


def test_wake_unreadable_catalog_is_explicitly_unknown_not_another_selector(tmp_path):
    """A failed models-catalog read is UNKNOWN: never a provider-only fallback selection."""
    now = time.time()
    pages = {"1": page([wake_row(SID, title="provider only")], as_of=now)}
    turns = {SID: turn(now - 700, [("shell", "completed")])}
    done, calls, _scrapers = wake_tree(tmp_path, pages, turns, catalog="broken")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "RUNNING unknown · GPT model registry unknown:" in done.stdout, done.stdout
    assert SID not in done.stdout and "<<< STALL SIGNATURE" not in done.stdout
    assert not calls.exists(), "a failed registry must not read the sessions"


def test_wake_empty_sessions_envelope_is_unknown_not_zero_running(tmp_path):
    done, _calls, _scrapers = wake_tree(tmp_path, {"1": {}}, {})
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "RUNNING unknown · Room coverage unknown:" in done.stdout, done.stdout
    assert "RUNNING 0" not in done.stdout and "<<< STALL SIGNATURE" not in done.stdout


def test_wake_degraded_relevant_coverage_is_unknown_not_zero_running(tmp_path):
    pages = {"1": page([], coverage={"store": "ok", "opencode": "silent"})}
    done, _calls, _scrapers = wake_tree(tmp_path, pages, {})
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "RUNNING unknown · Room coverage unknown: Room coverage for opencode is silent" in done.stdout
    assert "RUNNING 0" not in done.stdout and "<<< STALL SIGNATURE" not in done.stdout


def test_wake_unknown_room_coverage_is_explicit_and_never_a_stall(tmp_path):
    pages = {"1": page([], error={"code": "unknown_coverage", "message": "store: restore_pending"}, code=5)}
    done, calls, _scrapers = wake_tree(tmp_path, pages, {})
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "RUNNING unknown · Room coverage unknown: store: restore_pending" in done.stdout
    assert "proxy observer: running ok pid 42" in done.stdout and "load: no load log" in done.stdout
    assert "<<< STALL SIGNATURE" not in done.stdout
    asked = [json.loads(line) for line in calls.read_text().splitlines()]
    assert asked and all(args[:2] == ["room", "sessions"] for args in asked), asked


def test_wake_incomplete_page_is_unknown_not_a_truncated_list(tmp_path):
    pages = {"1": page([wake_row(SID)], has_more=True, cursor=None)}
    done, _calls, _scrapers = wake_tree(tmp_path, pages, {SID: turn(time.time() - 100, [])})
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "RUNNING unknown · Room coverage unknown: Room returned no next cursor" in done.stdout
    assert SID not in done.stdout and "<<< STALL SIGNATURE" not in done.stdout


def test_wake_repeated_cursor_is_unknown_not_a_short_list(tmp_path):
    pages = {"1": page([wake_row(SID)], has_more=True, cursor="2"),
             "2": page([], has_more=True, cursor="2")}
    done, _calls, _scrapers = wake_tree(tmp_path, pages, {})
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "RUNNING unknown · Room coverage unknown: Room repeated its cursor" in done.stdout
    assert SID not in done.stdout


def test_wake_unread_turn_coverage_is_unknown_never_a_stall_signature(tmp_path):
    now = time.time()
    pages = {"1": page([wake_row(SID, title="unread turn coverage")])}
    turns = {SID: turn(now - 1500, [("shell", "completed")], coverage={"store": "ok", "opencode": "silent"})}
    done, _calls, _scrapers = wake_tree(tmp_path, pages, turns)
    assert done.returncode == 0, (done.stdout, done.stderr)
    line = next(line for line in done.stdout.splitlines() if line.startswith(SID))
    assert "tools: unknown" in line and "opencode is silent" in line
    assert "<<< STALL SIGNATURE" not in done.stdout


def test_wake_turn_without_normalized_tool_states_is_unknown(tmp_path):
    now = time.time()
    pages = {"1": page([wake_row(SID, title="no tool states")])}
    turns = {SID: {"ok": True, "as_of": now, "coverage": {"store": "ok", "opencode": "ok"}, "stale": [],
                   "data": {"session": SID, "copy": "live"},
                   "items": [{"address": "turn:fixture@msg_1", "message_id": "msg_1", "role": "assistant",
                              "ts": now - 1500, "preview": "fixture", "tool_count": 0}],
                   "has_more": False, "next_cursor": None, "error": None}}
    done, _calls, _scrapers = wake_tree(tmp_path, pages, turns)
    assert done.returncode == 0, (done.stdout, done.stderr)
    line = next(line for line in done.stdout.splitlines() if line.startswith(SID))
    assert "tools: unknown" in line and "no normalized tool_states" in line
    assert "<<< STALL SIGNATURE" not in done.stdout
