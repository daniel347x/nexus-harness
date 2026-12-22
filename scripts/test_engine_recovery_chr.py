"""Unit 2 checkpoint 2c-hooks tests for X20 + CH-R (SO_PEERPIDFD attestation, due_waiting_messages, recovery_work, next_generation).

Private temporary / in-memory SQLite stores only.
"""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import socket
import sys
import types
from typing import Any

import pytest

from engine import identity
from engine.identity import INIT_CGROUP_NS, IdentityRefused
from engine.room import Room
from engine.state import StateRefused, messages, process, resume_write_modules, schema as state_schema, sessions
from engine.store import Store


_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-4-6": {"family": "claude"},
        "google/gemini-4-neon": {"family": "gemini"},
    },
    "rules": {"no_chinese": ["deepseek"]},
    "ladders": {"safe": ["anthropic/claude-opus-4-6"]},
}


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _reg_mod(monkeypatch: pytest.MonkeyPatch, name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)


def _write_ownership(tmp_path: Path, *, fillers_toml: str, actors_toml: str = "", name: str = "own.toml") -> Path:
    path = tmp_path / name
    actors = actors_toml or (
        '[[non_session_actors]]\n'
        'id = "job:oc-session-recover"\n'
        'kind = "job"\n'
        'unit = "oc-session-recover.service"\n'
        'acts = ["own_failure", "session_recover"]\n'
    )
    if fillers_toml.lstrip().startswith("[["):
        text = "message_key_families = []\n\n" + fillers_toml + "\n" + actors
    else:
        text = fillers_toml + "\nmessage_key_families = []\n\n" + actors
    path.write_text(text, encoding="utf-8")
    return path


def _setup_fake_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    boot_id: str = "boot-new",
    live_pids: dict[int, int] | None = None,
) -> Path:
    fake_proc = tmp_path / "proc_state"
    fake_proc.mkdir(exist_ok=True)
    fake_boot = tmp_path / "boot_id"
    fake_boot.write_text(boot_id + "\n", encoding="utf-8")
    for pid, ticks in (live_pids or {}).items():
        pdir = fake_proc / str(pid)
        pdir.mkdir(exist_ok=True)
        (pdir / "stat").write_text(f"{pid} (worker) S " + "0 " * 18 + f"{ticks}\n", encoding="utf-8")
    monkeypatch.setattr(process, "PROC", fake_proc)
    monkeypatch.setattr(process, "BOOT_ID_PATH", fake_boot)
    return fake_proc


def test_attested_peer_unit_so_peerpidfd_p1_and_pid_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """attested_peer_unit uses exclusively SO_PEERPIDFD (literal 77), enforces P1, and catches pid reuse."""
    assert identity._SO_PEERPIDFD == 77
    cfg = _write_ownership(tmp_path, fillers_toml="extension_fillers = []\n")

    # 1. Real AF_UNIX socketpair confirms kernel SO_PEERPIDFD (77) returns a live pidfd on this host,
    #    and fails closed with not_attested when the test process is not in a listed system.slice unit.
    s1, s2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        raw_fd = s1.getsockopt(socket.SOL_SOCKET, 77)
        try:
            assert isinstance(raw_fd, int) and raw_fd >= 0
            fdinfo_text = Path(f"/proc/self/fdinfo/{raw_fd}").read_text(encoding="utf-8")
            assert f"Pid:\t{os.getpid()}" in fdinfo_text
        finally:
            os.close(raw_fd)
        with pytest.raises(IdentityRefused) as exc_live:
            identity.attested_peer_unit(s1, required_act="session_recover", config_path=cfg)
        assert exc_live.value.code == "not_attested"
    finally:
        s1.close()
        s2.close()

    # 2. Controlled /proc layout testing happy path, act_not_listed, P1 session env var, bad ns/cgroup,
    #    getsockopt OSError (zero SO_PEERCRED fallback), and pidfd re-check mismatch (pid reuse).
    fake_proc = tmp_path / "fake_proc"
    peer_pid = 42424

    class _FakeSock:
        def __init__(self, *, raise_err: OSError | None = None) -> None:
            self._raise_err = raise_err
            self.last_fd: int | None = None
            self.seen_args: tuple[int, int] | None = None

        def getsockopt(self, level: int, optname: int) -> int:
            self.seen_args = (level, optname)
            if self._raise_err is not None:
                raise self._raise_err
            fd = os.open(os.devnull, os.O_RDONLY)
            self.last_fd = fd
            fdinfo = fake_proc / "self" / "fdinfo" / str(fd)
            fdinfo.parent.mkdir(parents=True, exist_ok=True)
            fdinfo.write_text(f"pos:\t0\nPid:\t{peer_pid}\n", encoding="utf-8")
            return fd

    def _populate_peer(*, ns_target: str = INIT_CGROUP_NS, cgroup_line: str = "0::/system.slice/oc-session-recover.service\n", environ_bytes: bytes = b"PATH=/usr/bin\x00HOME=/root\x00") -> None:
        pdir = fake_proc / str(peer_pid)
        ns_dir = pdir / "ns"
        ns_dir.mkdir(parents=True, exist_ok=True)
        ns_link = ns_dir / "cgroup"
        if ns_link.exists() or ns_link.is_symlink():
            ns_link.unlink()
        ns_link.symlink_to(ns_target)
        (pdir / "cgroup").write_text(cgroup_line, encoding="utf-8")
        (pdir / "environ").write_bytes(environ_bytes)

    monkeypatch.setattr(identity, "_PROC_ROOT", fake_proc)
    _populate_peer()

    # Happy path + fd closed in finally
    sock_ok = _FakeSock()
    assert identity.attested_peer_unit(sock_ok, required_act="session_recover", config_path=cfg) == (
        "job",
        "oc-session-recover",
    )
    assert sock_ok.seen_args == (socket.SOL_SOCKET, 77)
    assert sock_ok.last_fd is not None
    with pytest.raises(OSError) as fd_exc:
        os.fstat(sock_ok.last_fd)
    assert fd_exc.value.errno == errno.EBADF

    # Unlisted act -> act_not_listed
    with pytest.raises(IdentityRefused) as exc_act:
        identity.attested_peer_unit(_FakeSock(), required_act="close", config_path=cfg)
    assert exc_act.value.code == "act_not_listed"

    # getsockopt failure -> not_attested (zero SO_PEERCRED / pidfd_open fallback)
    with pytest.raises(IdentityRefused) as exc_opt:
        identity.attested_peer_unit(_FakeSock(raise_err=OSError(errno.ENOPROTOOPT, "no opt")), config_path=cfg)
    assert exc_opt.value.code == "not_attested"

    # P1: non-empty session identity var in peer /proc/<pid>/environ -> not_attested
    _populate_peer(environ_bytes=b"PATH=/usr/bin\x00CC_CONTEXT_EXECUTION_ID=ses_123\x00")
    with pytest.raises(IdentityRefused) as exc_p1:
        identity.attested_peer_unit(_FakeSock(), required_act="session_recover", config_path=cfg)
    assert exc_p1.value.code == "not_attested"

    # Wrong cgroup namespace -> not_attested
    _populate_peer(ns_target="cgroup:[9999999999]")
    with pytest.raises(IdentityRefused) as exc_ns:
        identity.attested_peer_unit(_FakeSock(), required_act="session_recover", config_path=cfg)
    assert exc_ns.value.code == "not_attested"

    # Non-system.slice cgroup -> not_attested
    _populate_peer(cgroup_line="0::/user.slice/user-1000.slice/session-1.scope\n")
    with pytest.raises(IdentityRefused) as exc_cg:
        identity.attested_peer_unit(_FakeSock(), required_act="session_recover", config_path=cfg)
    assert exc_cg.value.code == "not_attested"

    # PID reuse between first and second fdinfo reads -> not_attested
    _populate_peer()
    real_read_text = Path.read_text
    fdinfo_reads = {"n": 0}

    def _flip_pid_on_second_read(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.parent.name == "fdinfo":
            fdinfo_reads["n"] += 1
            if fdinfo_reads["n"] >= 2:
                return "pos:\t0\nPid:\t99999\n"
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _flip_pid_on_second_read)
    with pytest.raises(IdentityRefused) as exc_reuse:
        identity.attested_peer_unit(_FakeSock(), required_act="session_recover", config_path=cfg)
    assert exc_reuse.value.code == "not_attested"


def test_due_waiting_messages_and_recovery_work_and_room(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """due_waiting_messages(..., limit=1), sessions.recovery_work, and Room.recovery_work evaluate core facts uniformly."""
    _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-1")
    store = Store.memory()
    state_schema.ensure(store)
    from engine.purge.schema import ensure as ensure_purge
    ensure_purge(store)
    from engine.operations.schema import ensure as ensure_operations
    ensure_operations(store)
    with store.write("purge") as tx:
        tx.execute(
            "INSERT INTO purges(target, engine, state, members_json) VALUES ('ses_gone_closed', 'claude', 'purged', '[]')"
        )
    clock_now = {"t": 1000.0}
    room = Room(store, clock=lambda: clock_now["t"])
    try:
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:PRGOPEN]', 'full', 'open')")
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:PRGSEAL]', 'full', 'sealed')")
            tx.execute(
                "INSERT INTO sessions(id, engine, program, role, generation, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_cond', 'claude', '[ap:PRGOPEN]', 'conductor', 1, 'program:[ap:PRGOPEN]', 1, 5, 0, ?, 100.0)",
                (_sha256("c1"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_primary', 'claude', 'manager', 1, 'role:primary', 1, 0, 0, ?, 100.0)",
                (_sha256("p1"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_inbox', 'claude', 'inbox', 1, 'role:inbox', 1, 0, 0, ?, 100.0)",
                (_sha256("i1"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, holds_seat, covered_seq, close_on_done, binding_sha256, started_at, close_requested_at) "
                "VALUES ('ses_gone_closed', 'claude', 'worker', 1, 0, 0, 0, ?, 100.0, 200.0)",
                (_sha256("gc"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_still_open', 'opencode', 'worker', 1, 0, 0, 0, ?, 100.0)",
                (_sha256("so"),),
            )

            # Absent session
            with pytest.raises(StateRefused) as exc_nf:
                sessions.recovery_work(tx, "ses_nope", now=1000.0)
            assert exc_nf.value.code == "no_session_row"

            # Warm waiting message excluded by default (exclude_warm=True), included when exclude_warm=False
            m_warm = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('w1', 'steer', 'job:oc-base-warm', 'ses_cond', 'w', 'now', 'queue', 100.0, 'waiting', 0)"
            ).lastrowid
            assert messages.due_waiting_messages(tx, ["ses_cond"], now=1000.0, exclude_warm=True, limit=1) == []
            due_warm = messages.due_waiting_messages(tx, ["ses_cond"], now=1000.0, exclude_warm=False, limit=1)
            assert [row["id"] for row in due_warm] == [m_warm]

            # Future at:T skipped; superseded skipped; gone:<open> skipped; sealed program skipped
            m_future = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('fut1', 'steer', 'ses_primary', 'ses_cond', 'f', 'at:2000', 'steer', 101.0, 'waiting', 0)"
            ).lastrowid
            m_sup_root = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('sup1', 'steer', 'ses_primary', 'ses_cond', 's1', 'now', 'steer', 102.0, 'waiting', 0)"
            ).lastrowid
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, supersedes, wake, delivery, created_at, state, claims) "
                "VALUES ('sup2', 'steer', 'ses_primary', 'ses_cond', 's2', ?, 'at:5000', 'steer', 103.0, 'waiting', 0)",
                (m_sup_root,),
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('gone-open', 'steer', 'ses_primary', 'ses_cond', 'g', 'gone:ses_still_open', 'steer', 104.0, 'waiting', 0)"
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('sealed-m', 'steer', 'ses_primary', 'program:[ap:PRGSEAL]', 'sp', 'now', 'steer', 105.0, 'waiting', 0)"
            )
            assert messages.due_waiting_messages(tx, ["ses_cond", "program:[ap:PRGSEAL]"], now=1000.0, limit=1) == []
            assert sessions.recovery_work(tx, "ses_cond", now=1000.0) == {"status": "none", "message_id": None}

            # Advance clock past at:2000 -> m_future becomes due!
            due_future = messages.due_waiting_messages(tx, ["ses_cond"], now=2000.0, limit=1)
            assert [row["id"] for row in due_future] == [m_future]

            # NULL sender (C7 carried) on held program:[ap:PRGOPEN] is KEPT even when exclude_warm=True!
            m_prog_null = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('prog-null', 'steer', NULL, 'program:[ap:PRGOPEN]', 'carried', 'now', 'steer', 106.0, 'waiting', 0)"
            ).lastrowid
            assert sessions.recovery_work(tx, "ses_cond", now=1000.0) == {"status": "due", "message_id": m_prog_null}

            # gone:<closed> is due on held role:primary; standing seat role:inbox is NOT checked via seat address
            m_pri = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('pri-gone', 'steer', 'ses_cond', 'role:primary', 'done', 'gone:ses_gone_closed', 'steer', 107.0, 'waiting', 0)"
            ).lastrowid
            m_inbox = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('inb-seat', 'steer', 'ses_primary', 'role:inbox', 'hi', 'now', 'steer', 108.0, 'waiting', 0)"
            ).lastrowid
            assert sessions.recovery_work(tx, "ses_primary", now=1000.0) == {"status": "due", "message_id": m_pri}
            assert sessions.recovery_work(tx, "ses_inbox", now=1000.0) == {"status": "due", "message_id": m_inbox}
            tx.execute("UPDATE messages SET state = 'returned' WHERE id = ?", (m_inbox,))

            # covered:<M> becomes due once target M (addressed to another session) is returned
            m_target = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('cov-tgt', 'steer', 'ses_primary', 'ses_still_open', 't', 'now', 'steer', 109.0, 'waiting', 0)"
            ).lastrowid
            m_cov = tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('cov-wait', 'steer', 'ses_primary', 'ses_inbox', 'c', ?, 'steer', 110.0, 'waiting', 0)",
                (f"covered:{m_target}",),
            ).lastrowid
            assert sessions.recovery_work(tx, "ses_inbox", now=1000.0) == {"status": "none", "message_id": None}
            tx.execute("UPDATE messages SET state = 'returned' WHERE id = ?", (m_target,))
            assert sessions.recovery_work(tx, "ses_inbox", now=1000.0) == {"status": "due", "message_id": m_cov}

            # Owed work takes precedence over due waiting messages
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('owed-1', 'steer', 'ses_primary', 'ses_cond', 'o', 'now', 'steer', 111.0, 'passed', 1, 'ses_cond', 6)"
            )
            assert sessions.recovery_work(tx, "ses_cond", now=1000.0) == {"status": "owed", "message_id": None}

        # Room.recovery_work delegates cleanly
        assert room.recovery_work("ses_nope")["code"] == "not_found"
        rw_cond = room.recovery_work("ses_cond")
        assert rw_cond["ok"] is True and rw_cond["data"] == {"session": "ses_cond", "status": "owed", "message_id": None}
        rw_pri = room.recovery_work("ses_primary")
        assert rw_pri["ok"] is True and rw_pri["data"] == {"session": "ses_primary", "status": "due", "message_id": m_pri}
    finally:
        store.close()


def test_next_generation_attested_peer_x20_read_only_and_manual_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """next_generation enforces read-only X20 before UPDATE sessions and passes caller=attested_peer to X1(record)."""
    _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-new", live_pids={7777: 555})
    events: list[tuple[str, Any]] = []
    refuse_x20 = {"on": False}

    def _x1(tx: Any, *, phase: str, caller: str | None = None, **kw: Any) -> None:
        events.append((f"X1:{phase}", {"caller": caller, "session": kw.get("session")}))
        if phase == "record" and caller == "job:oc-session-recover":
            sid = kw["session"]
            gen = tx.execute("SELECT generation FROM sessions WHERE id = ?", (sid,)).fetchone()["generation"]
            assert gen == 2  # UPDATE sessions already ran BEFORE X1(record)!
            tx.execute(
                "INSERT INTO recovered_generations(session_id, generation, recorded_at) VALUES (?, ?, 999.0)",
                (sid, gen),
            )

    def _x20(tx: Any, *, session: str, expected_generation: int, attested_peer: str) -> None:
        gen_before = tx.execute("SELECT generation FROM sessions WHERE id = ?", (session,)).fetchone()["generation"]
        assert gen_before == expected_generation  # X20 runs strictly BEFORE UPDATE sessions!
        events.append(("X20", {"session": session, "expected_generation": expected_generation, "attested_peer": attested_peer}))
        if refuse_x20["on"]:
            raise StateRefused("recovery_budget_exhausted", "budget spent")

    mod_name = "_test_2ch_chr_f5"
    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f1": lambda ctx: {"X1": lambda tx, **kw: None},
            "make_f5": lambda ctx: {"X1": _x1, "X20": _x20},
        },
    )
    cfg_f5 = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F1"\nfactory = "{mod_name}:make_f1"\n'
            'interfaces = ["X1"]\nstore_modules = []\n\n'
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\n'
            'interfaces = ["X1", "X20"]\nstore_modules = ["supervision"]\n'
        ),
        name="f5.toml",
    )
    cfg_no_f5 = _write_ownership(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F1"\nfactory = "{mod_name}:make_f1"\n'
            'interfaces = ["X1"]\nstore_modules = []\n'
        ),
        name="nof5.toml",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f5)

    store = Store.memory()
    state_schema.ensure(store)
    from engine.purge.schema import ensure as ensure_purge
    ensure_purge(store)
    from engine.operations.schema import ensure as ensure_operations
    ensure_operations(store)
    with store.write("supervision") as tx:
        tx.execute(
            "CREATE TABLE recovered_generations("
            "session_id TEXT NOT NULL, generation INTEGER NOT NULL, recorded_at REAL NOT NULL, "
            "PRIMARY KEY(session_id, generation))"
        )
    try:
        assert resume_write_modules() == ("state", "supervision")
        with store.write(("state", "supervision")) as tx:
            tx.execute("INSERT INTO programs(id, kind, excluded_families, lifecycle) VALUES ('[ap:PRG1]', 'full', '[]', 'open')")
            tx.execute("INSERT INTO programs(id, kind, excluded_families, lifecycle) VALUES ('[ap:PRG2]', 'full', '[]', 'sealed')")
            tx.execute(
                "INSERT INTO sessions(id, engine, program, role, model, generation, pid, pid_start, boot_id, run_dir, cwd, effort, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_rec', 'claude', '[ap:PRG1]', 'conductor', 'anthropic/claude-opus-4-6', 1, 9001, 100, 'boot-old', '/tmp/run/rec', '/tmp/cwd', 'high', 'program:[ap:PRG1]', 1, 0, 0, ?, 100.0)",
                (_sha256("r1"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, model, generation, boot_id, run_dir, cwd, effort, seat, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_stand', 'claude', 'inbox', 'anthropic/claude-opus-4-6', 1, 'boot-old', '/tmp/run/stand', '/tmp/cwd', 'high', 'role:inbox', 1, 0, 0, ?, 100.0)",
                (_sha256("st1"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, program, role, model, generation, boot_id, run_dir, cwd, effort, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_sealed_p', 'claude', '[ap:PRG2]', 'worker', 'anthropic/claude-opus-4-6', 1, 'boot-old', '/tmp/run/sp', '/tmp/cwd', 'high', 0, 0, 0, ?, 100.0)",
                (_sha256("sp1"),),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, program, role, model, generation, pid, pid_start, boot_id, run_dir, cwd, effort, holds_seat, covered_seq, close_on_done, binding_sha256, started_at) "
                "VALUES ('ses_live', 'claude', '[ap:PRG1]', 'worker', 'anthropic/claude-opus-4-6', 1, 7777, 555, 'boot-new', '/tmp/run/live', '/tmp/cwd', 'high', 0, 0, 0, ?, 100.0)",
                (_sha256("lv1"),),
            )

            # Invalid attested_peer -> invalid_argument
            with pytest.raises(StateRefused) as exc_bad:
                sessions.next_generation(
                    tx, session="ses_rec", expected_generation=1, boot_id="boot-new",
                    binding_sha256=_sha256("r2"), attested_peer="job:other",
                )
            assert exc_bad.value.code == "invalid_argument"

            # Standing seat excluded
            with pytest.raises(StateRefused) as exc_stand:
                sessions.next_generation(
                    tx, session="ses_stand", expected_generation=1, boot_id="boot-new",
                    binding_sha256=_sha256("st2"), attested_peer="job:oc-session-recover", now=500.0,
                )
            assert exc_stand.value.code == "standing_seat_excluded"

            # Sealed program refused
            with pytest.raises(StateRefused) as exc_seal:
                sessions.next_generation(
                    tx, session="ses_sealed_p", expected_generation=1, boot_id="boot-new",
                    binding_sha256=_sha256("sp2"), attested_peer="job:oc-session-recover", now=500.0,
                )
            assert exc_seal.value.code == "program_not_open"

            # No recovery work -> no_recovery_work
            with pytest.raises(StateRefused) as exc_nowork:
                sessions.next_generation(
                    tx, session="ses_rec", expected_generation=1, boot_id="boot-new",
                    binding_sha256=_sha256("r2"), attested_peer="job:oc-session-recover", now=500.0,
                )
            assert exc_nowork.value.code == "no_recovery_work"

            # Seed due work for ses_rec and ses_live
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('due-rec', 'steer', 'ses_stand', 'program:[ap:PRG1]', 'go', 'now', 'steer', 200.0, 'waiting', 0)"
            )
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('due-live', 'steer', 'ses_stand', 'ses_live', 'go', 'now', 'steer', 200.0, 'waiting', 0)"
            )

            # live_replacement=True is forced False for job:oc-session-recover -> live same-boot session refused!
            with pytest.raises(StateRefused) as exc_live:
                sessions.next_generation(
                    tx, session="ses_live", expected_generation=1, boot_id="boot-new",
                    binding_sha256=_sha256("lv2"), live_replacement=True,
                    attested_peer="job:oc-session-recover", now=500.0,
                )
            assert exc_live.value.code == "generation_end_not_known"

            # Missing F5 X20 -> required_piece_missing:F5
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_no_f5)
            with pytest.raises(StateRefused) as exc_nof5:
                sessions.next_generation(
                    tx, session="ses_rec", expected_generation=1, boot_id="boot-new",
                    binding_sha256=_sha256("r2"), attested_peer="job:oc-session-recover", now=500.0,
                )
            assert exc_nof5.value.code == "required_piece_missing:F5"
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f5)

            # X20 refusal leaves generation untouched and writes zero recovered_generations row
            refuse_x20["on"] = True
            with pytest.raises(StateRefused) as exc_x20:
                sessions.next_generation(
                    tx, session="ses_rec", expected_generation=1, boot_id="boot-new",
                    binding_sha256=_sha256("r2"),
                    catalog=_CATALOG, attested_peer="job:oc-session-recover", now=500.0,
                )
            assert exc_x20.value.code == "recovery_budget_exhausted"
            assert tx.execute("SELECT generation FROM sessions WHERE id = 'ses_rec'").fetchone()["generation"] == 1
            assert tx.execute("SELECT COUNT(*) FROM recovered_generations").fetchone()[0] == 0

            # Successful recovery: exact order X1(gate) -> X20 (read-only) -> UPDATE -> X1(record)
            refuse_x20["on"] = False
            events.clear()
            res = sessions.next_generation(
                tx, session="ses_rec", expected_generation=1, boot_id="boot-new",
                binding_sha256=_sha256("r2"),
                catalog=_CATALOG, attested_peer="job:oc-session-recover", now=500.0,
            )
            assert res["generation"] == 2
            assert [e[0] for e in events] == ["X1:gate", "X20", "X1:record"]
            assert events[0][1]["caller"] == "job:oc-session-recover"
            assert events[1][1] == {"session": "ses_rec", "expected_generation": 1, "attested_peer": "job:oc-session-recover"}
            assert events[2][1]["caller"] == "job:oc-session-recover"
            assert tx.execute(
                "SELECT generation FROM recovered_generations WHERE session_id = 'ses_rec'"
            ).fetchone()["generation"] == 2

            # Manual resume (attested_peer=None) NEVER calls X20 and allows live_replacement=True!
            events.clear()
            res_man = sessions.next_generation(
                tx, session="ses_live", expected_generation=1, boot_id="boot-new",
                binding_sha256=_sha256("lv2"), live_replacement=True,
                requested_model="anthropic/claude-opus-4-6", catalog=_CATALOG,
                attested_peer=None, now=501.0,
            )
            assert res_man["generation"] == 2
            assert [e[0] for e in events] == ["X1:gate", "X1:record"]
            assert events[0][1]["caller"] is None and events[1][1]["caller"] is None
    finally:
        store.close()
