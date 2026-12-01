"""Stage 1's rows for `oc_seat.sh wait` (spec [ap:VXED27] §18, §25 S0): cmd_wait, socket_wait and fork_wait each keep a
mirrored watch row open in the engine's store while they wait and close it when they return, from whatever thread runs
them (an asyncio.to_thread executor here: the store's real cross-thread path, never a stub); and a store that is absent
or cannot be opened never changes what a wait does or prints."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import oc_backend
import oc_seat
from engine.meta import index
from engine.store import Store, default_path
from engine.switchboard import ensure, watches

CLAUDE = "cc-d0000000-0000-4000-8000-00000000000d"
FORK = "ses_fork00000000000000000000"
SOCKET = "[ap:WAITS1]"


def engine_store() -> None:
    """The engine's store as a release leaves it (OC_ENGINE_DIR is conftest's private folder): the Switchboard's tables,
    and Meta's index knowing the waited sessions, so placing a row reads no backend."""
    with Store.open() as store:
        ensure(store)
        index.ensure(store)
        with store.write("meta") as tx:
            index.put_sessions(tx, [{"id": CLAUDE, "backend": "claude", "program": "[ap:PROGW1]", "tracked": 1},
                                    {"id": FORK, "backend": "opencode", "tracked": 1}])


def rows() -> list[tuple]:
    if not default_path().exists():
        return []
    try:
        with Store.open() as store:
            return [(w["target"], w["owner"], w["mode"], w["state"]) for w in
                    (watches.view(r) for r in store.read("SELECT * FROM sb_watches ORDER BY id"))]
    except Exception:  # noqa: BLE001 — the test's own look at a store it broke
        return ["unreadable"]


def on_a_worker(fn, *args, **kwargs):
    """The wait run on an executor thread, as a caller off its main thread runs it → its return value."""
    return asyncio.run(asyncio.to_thread(fn, *args, **kwargs))


def a_session_wait(monkeypatch, seen: list):
    monkeypatch.setattr(oc_seat.oc_claude, "wait", lambda sid, **kw: (seen.append(rows()), oc_backend.EXIT_RUNNING)[1])
    a = NS(sid=CLAUDE, socket=None, forklift=False, doorbell=None, max=60, tail=None, keep_others=False, force=False)
    return on_a_worker(oc_seat.cmd_wait, a)


def test_a_session_wait_keeps_its_row_open_while_it_waits_and_closes_it_when_it_returns(monkeypatch):
    engine_store()
    seen: list = []
    code = a_session_wait(monkeypatch, seen)
    assert seen == [[(CLAUDE, "manager", "mirror", "open")]]           # open while it waited
    assert rows() == [(CLAUDE, "manager", "mirror", "closed")] and int(code) == oc_backend.EXIT_RUNNING


def test_a_socket_wait_and_a_fork_wait_keep_theirs(monkeypatch):
    engine_store()
    seen: list = []
    monkeypatch.setattr(oc_seat.oc_socket_wait, "boom_wait",
                        lambda socket, remaining, **kw: (seen.append(rows()), oc_backend.EXIT_DONE)[1])
    assert on_a_worker(oc_seat.socket_wait, SOCKET, 60) == oc_backend.EXIT_DONE
    assert seen == [[(SOCKET, "manager", "mirror", "open")]] and rows() == [(SOCKET, "manager", "mirror", "closed")]

    seen.clear()
    monkeypatch.setattr(oc_seat, "wait_any", lambda fork, max_s, handed, **kw: (seen.append(rows()),
                                                                                oc_backend.EXIT_RUNNING)[1])
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda fork: ([], None))
    code = on_a_worker(oc_seat.fork_wait, FORK, doorbell=None, max_s=60, caller=None)
    assert int(code) == oc_backend.EXIT_RUNNING
    assert seen == [[(SOCKET, "manager", "mirror", "closed"), (FORK, "manager", "mirror", "open")]]
    assert rows()[-1] == (FORK, "manager", "mirror", "closed")


def test_a_conductor_forks_own_wait_keeps_its_row_too(monkeypatch):
    """[ap:E9JV6R] point 6, built in S1: conductor_fork_wait (a Conductor fork's one bell, fork --self and wait --fork on
    a Conductor fork) keeps the same mirrored row as the other waits."""
    engine_store()
    seen: list = []
    monkeypatch.setattr(oc_seat, "wait_any", lambda fork, max_s, **kw: (seen.append(rows()),
                                                                        oc_backend.EXIT_RUNNING)[1])
    code = on_a_worker(oc_seat.conductor_fork_wait, FORK, max_s=60)
    assert int(code) == oc_backend.EXIT_RUNNING
    assert seen == [[(FORK, "manager", "mirror", "open")]] and rows() == [(FORK, "manager", "mirror", "closed")]


def test_a_store_absent_or_unopenable_never_changes_what_a_wait_does_or_prints(monkeypatch, capsys):
    said = []
    for store in ("absent", "corrupt", "kept"):
        if store == "corrupt":
            default_path().parent.mkdir(parents=True, exist_ok=True)
            default_path().write_bytes(b"not a database, " * 64)
        elif store == "kept":
            default_path().unlink()
            engine_store()
        seen: list = []
        code = a_session_wait(monkeypatch, seen)
        said.append((int(code), capsys.readouterr()))
        assert seen == {"absent": [[]], "corrupt": [["unreadable"]],
                        "kept": [[(CLAUDE, "manager", "mirror", "open")]]}[store]
    assert said[0] == said[1] == said[2]                                # the same code, the same words, every time
    assert rows() == [(CLAUDE, "manager", "mirror", "closed")]
