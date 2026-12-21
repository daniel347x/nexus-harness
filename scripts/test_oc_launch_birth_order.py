"""Quick-launch birth-order proofs for [ap:U29ZCO] rev 2, using private stores only.

P1 runs the real quick CLI orchestration and real sessions.start with production fillers.
_RealStartHost mirrors the host's row construction, not its preflight, lock or native spawn.
"""
from __future__ import annotations

import json

import pytest

import oc_backend
import oc_client
import oc_launch
import oc_quick
import oc_receipt
from test_oc_launch_birth_rows import _CATALOG, _setup_store
from test_u2_k2_start_client_and_births import (
    _RealStartHost,
    _make_full_store,
    _seed_primary_and_programs,
    set_neon_gate,
)


@pytest.mark.parametrize(
    "model,engine,prefix",
    [
        ("anthropic/claude-opus-5-5", "claude", "cc-"),
        ("antigravity/gemini-4-neon", "antigravity", "agy-"),
    ],
    ids=["Claude", "Neon"],
)
def test_quick_host_conductor_birth_precedes_real_sessions_start(tmp_path, monkeypatch, model, engine, prefix):
    """P1: the reported scouted path births its row before either host calls real sessions.start."""
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(json.dumps({
        "claude_backend": "claude-code",
        "claude_max_seats": 10,
        "claude_quota_seven_day": 0.97,
        "max_live_manager_forks": 12,
        "fork_context_limit": 0.65,
        "openrouter_min_remaining_usd": 5.0,
    }), encoding="utf-8")
    monkeypatch.setattr(oc_backend, "CONFIG_PATH", cfg)
    job = tmp_path / "job.md"
    job.write_text("# Job\nDo bounded work.\n", encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    store, room = _make_full_store(tmp_path / "engine.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        set_neon_gate(store, state="open", expected_version=0, caller="ses_primary", env=env, now=105.0)
        host = _RealStartHost(store, config_path=cfg, run_dir=run_dir, cwd=tmp_path)

        async def check_handles(_args):
            return {"parent": {"uuid": "private-parent"}, "maps": [], "skyview": None}

        async def create_home(_args, _job_text):
            return "[ap:QBTH01]", "private-root", "[ap:QBJOB1]"

        written_roots = []

        async def write_root(root, note):
            written_roots.append((root, note))

        monkeypatch.setattr(oc_quick, "check_handles", check_handles)
        monkeypatch.setattr(oc_quick, "create_home", create_home)
        monkeypatch.setattr(oc_quick, "write_root", write_root)
        monkeypatch.setattr(oc_quick, "check_runtimes", lambda *args, **kwargs: None)
        parser = oc_quick.build_parser()
        args = parser.parse_args([
            "--parent", "[ap:QBPARN]",
            "--title", "Host Conductor birth",
            "--job", str(job),
            "--authority", "[ap:QBAUTH]",
            "--row", "IMPL.primary",
            "--route", "scouted",
            "--exclusions", "none",
            "--model", model,
            "--variant", "xhigh",
            "--no-wait", "--no-map",
        ])
        assert room.program("[ap:QBTH01]", live=False)["ok"] is False
        rc, payload = oc_quick._run_quick(parser, args, store=store, room=room, host=host, env=env)
        assert rc == 0
        assert payload["kind"] == "quick"
        conductor = payload["conductor"]
        sid = conductor["session"]
        assert sid.startswith(prefix)
        program = room.program("[ap:QBTH01]", live=False)["data"]
        assert (program["kind"], program["lifecycle"]) == ("quick", "open")
        session = room.session(sid, live=False)["data"]
        assert (session["engine"], session["program"], session["row"]) == (engine, "[ap:QBTH01]", "CONDUCTOR")
        seat = room.seat("program:[ap:QBTH01]")["data"]
        assert (seat["status"], seat["holder"], seat["seat_number"]) == ("held", sid, 1)
        assert seat["seat_input"] == conductor["message_id"]
        m1 = room.message(conductor["message_id"])["data"]
        assert m1["key"] == conductor["m1_key"] == f"birth:[ap:QBTH01]:{sid}"
        assert m1["to"] == sid
        assert len(host.calls) == 1
        method, wire = host.calls[0]
        assert method == ("launch" if engine == "claude" else "antigravity")
        if engine == "antigravity":
            assert wire["operation"] == "launch"
        assert (wire["program"], wire["program_kind"], wire["seat"]) == (
            "[ap:QBTH01]", "program", "program:[ap:QBTH01]",
        )
        assert written_roots and written_roots[0][0] == "[ap:QBTH01]"
    finally:
        store.close()


@pytest.mark.parametrize("lost", [False, True], ids=["native refusal", "lost reply"])
def test_birth_native_error_keeps_metadata_and_adds_attributed_fact(monkeypatch, lost):
    """P2(i, ii): a pre-seat host error keeps its identity fields and gains only this attempt's birth fact."""
    store, room = _setup_store()
    original = oc_backend.SeatError(
        "Host launch refused" if not lost else "Host reply was lost",
        oc_backend.EXIT_ERROR if not lost else oc_backend.EXIT_UNKNOWN,
        lost=lost,
        backend="claude",
        error={"code": "host_refused" if not lost else "reply_lost", "message": "Native launch failed",
               "extra": {"operation": "launch"}},
    )

    class RefusingHost:
        def call(self, method, **params):
            assert method == "launch"
            raise original

    try:
        with pytest.raises(oc_backend.SeatError) as caught:
            oc_launch.birth_program(
                program="[ap:QBERR1]", kind="quick", exclusions="none", job="[ap:QBJOB1]",
                model="anthropic/claude-opus-5-5", variant="xhigh", engine="claude", no_wait=True,
                store=store, room=room, host=RefusingHost(), catalog=_CATALOG,
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
            )
        error = caught.value
        assert (error.code, error.exit_code, error.lost, error.backend) == (
            original.code, original.exit_code, original.lost, original.backend,
        )
        assert error.error["code"] == original.error["code"]
        assert error.error["extra"] == original.error["extra"]
        clause = (
            '· program [ap:QBERR1] was born by this launch, which seated no Conductor; '
            'its seat holder is Room\'s to say (oc.sh room program "[ap:QBERR1]"); with none, '
            'oc.sh launch "[ap:QBERR1]" --seeded --quick --job "[ap:QBJOB1]" '
            '--model anthropic/claude-opus-5-5 --variant xhigh seats one, '
            'and oc.sh room seal "[ap:QBERR1]" ends it'
        )
        assert str(error) == f"{original} {clause}"
        assert clause in oc_receipt.make_error(error)["message"]
        assert error.__cause__ is original
        assert "was born by this launch" not in str(original)
        assert room.program("[ap:QBERR1]", live=False)["data"]["lifecycle"] == "open"
        assert room.seat("program:[ap:QBERR1]")["data"]["holder"] is None
        assert store.read("SELECT id FROM sessions WHERE program = ?", ("[ap:QBERR1]",)) == []
    finally:
        store.close()


def test_seeded_native_error_has_no_birth_clause():
    """P2(iii): the same native refusal on an existing program passes through unchanged."""
    store, room = _setup_store()
    original = oc_backend.SeatError("Host launch refused", code="host_refused", backend="claude")

    class RefusingHost:
        def call(self, method, **params):
            raise original

    try:
        env = {"OPENCODE_SESSION_ID": "ses_mgr"}
        oc_launch.seed_program_birth("[ap:QBSEED]", kind="quick", excluded_families="none", store=store, env=env)
        with pytest.raises(oc_backend.SeatError) as caught:
            oc_launch.launch_seeded(
                program="[ap:QBSEED]", kind="quick", model="anthropic/claude-opus-5-5", variant="xhigh",
                no_wait=True, store=store, room=room, host=RefusingHost(), catalog=_CATALOG, env=env,
            )
        assert caught.value is original
        assert "was born by this launch" not in str(caught.value)
        assert room.seat("program:[ap:QBSEED]")["data"]["holder"] is None
    finally:
        store.close()


def test_delivery_unknown_after_seat_commit_has_no_birth_clause(monkeypatch):
    """P2(iv): a post-seat delivery failure is unknown, not a failed attempt to seat a Conductor."""
    store, room = _setup_store()

    class RoomWithoutWatch:
        open_state_watch = None

        def __getattr__(self, name):
            return getattr(room, name)

    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (200, {"id": "ses_qbwatch"}))
    try:
        with pytest.raises(oc_backend.SeatError) as caught:
            oc_launch.birth_program(
                program="[ap:QBWATCH]", kind="full", exclusions="none",
                model="openai/gpt-6.1-sol", variant="xhigh", no_wait=False,
                store=store, room=RoomWithoutWatch(), catalog=_CATALOG,
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
            )
        error = caught.value
        assert (error.code, error.exit_code, error.lost) == ("state_watch_unavailable", oc_backend.EXIT_UNKNOWN, False)
        assert str(error) == "❌ state watch unavailable: Room.open_state_watch is required (pending 2c-hooks)"
        assert "was born by this launch" not in str(error)
        seat = room.seat("program:[ap:QBWATCH]")["data"]
        assert (seat["holder"], seat["seat_number"]) == ("ses_qbwatch", 1)
        assert room.message(seat["seat_input"])["data"]["key"] == "birth:[ap:QBWATCH]:ses_qbwatch"
    finally:
        store.close()
