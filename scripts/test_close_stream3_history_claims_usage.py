"""Mixed L3 seams retained under the simple lifecycle contract [ap:40QKKD].

The old park-writer tests left with the deleted park behavior. Retention,
usage migration, capture paging and seal transactions are proved in
test_lifecycle_retention. These cases keep the explicit purge, owner claims
cutoff and failed engine-stop boundaries real across the joined lanes.
"""
from __future__ import annotations

import asyncio

import oc_backend
import oc_seal
import oc_seat
import history_trim
from test_lifecycle_retention import BOOT, NOW, PRIMARY, _seed_session, _settings, world


def test_explicit_stopped_purge_skips_unset_retention_but_keeps_the_real_nine_facts(world, tmp_path):
    store, room = world
    sid = "agy_l3_explicit"
    _seed_session(
        store, sid, engine="antigravity", live_state="stopped",
        boot_id="private-earlier-boot", last_activity_at=NOW,
    )
    boot = tmp_path / "current_boot"
    boot.write_text(BOOT + "\n", encoding="utf-8")
    result = history_trim.purge_one(
        sid, store=store, room=room, settings=_settings(tmp_path),
        con=object(), sources=object(), exports=object(), caller=PRIMARY,
        env={"OPENCODE_SESSION_ID": PRIMARY}, require_caller=True,
        no_transcript=True, boot_id_path=boot, now=NOW, _lock_held=True,
    )
    assert result["ok"] is True and result["outcome"] == "purged"
    assert room.purge(sid)["data"]["state"] == "purged"
    assert room.history_capture(sid)["data"]["status"] == "operator_waived"


def test_explicit_running_purge_uses_the_shared_stop_door(world, tmp_path, monkeypatch):
    store, room = world
    sid = "agy_l3_explicit_running"
    _seed_session(store, sid, engine="antigravity", boot_id="private-earlier-boot")
    stopped = []
    monkeypatch.setattr(
        oc_seat, "_stop_session_engine",
        lambda engine, session, generation, **kw: stopped.append((engine, session, generation))
        or {"status": "already_absent"},
    )
    boot = tmp_path / "current_boot"
    boot.write_text(BOOT + "\n", encoding="utf-8")
    result = history_trim.purge_one(
        sid, store=store, room=room, settings=_settings(tmp_path),
        con=object(), sources=object(), exports=object(), caller=PRIMARY,
        env={"OPENCODE_SESSION_ID": PRIMARY}, require_caller=True,
        no_transcript=True, boot_id_path=boot, now=NOW, _lock_held=True,
    )
    assert result["ok"] is True and result["outcome"] == "purged"
    assert stopped == [("antigravity", sid, 3)]
    assert room.session(sid, live=False)["data"]["ended_by_act"] is True


def test_claims_owner_cutoff_calls_stop_session_without_a_terminal_close_flag(monkeypatch):
    from memory import claims

    calls = []
    monkeypatch.setattr(
        oc_seat, "stop_session",
        lambda sid, **kw: calls.append((sid, kw))
        or {"session": sid, "engine": "opencode", "generation": None,
            "changed": True, "status": "stopped"},
    )
    result = claims._close_claims_session(
        "ses_l3_claims", store_handle="private store", room="private room",
        host="private host", env={"OPENCODE_SESSION_ID": PRIMARY},
    )
    assert result["ok"] is True
    assert [sid for sid, _kwargs in calls] == ["ses_l3_claims"]
    assert calls[0][1]["attested_actor"] is True
    assert calls[0][1]["env"] == {"OPENCODE_SESSION_ID": PRIMARY}


class _PrivateWorkflowy:
    async def call(self, *_args, **_kwargs):
        raise RuntimeError("Workflowy is not part of this private engine-stop proof.")


def test_seal_finish_keeps_absent_orphans_and_failed_stop_receipts_honest(monkeypatch):
    replies = {
        "cc_l3_absent": {"status": "already_absent"},
        "agy_l3_orphans": {"status": "orphans_ended", "pids": [11]},
        "cc_l3_unknown": {"status": "not_known", "code": "run_scope_unreadable",
                          "pids": [], "detail": "not known"},
    }

    class Host:
        def call(self, method, **kwargs):
            assert method in ("close_session", "antigravity")
            return replies[kwargs["session_id"]]

    class Reading:
        def session(self, sid, **_kwargs):
            engine = "antigravity" if sid.startswith("agy") else "claude"
            return {"ok": True, "data": {"engine": engine}}

        def program(self, *_args, **_kwargs):
            return {"ok": False, "code": "not_found"}

        def seat(self, *_args, **_kwargs):
            return {"ok": False, "code": "not_found"}

        def dev_artifacts(self, **_kwargs):
            return {"ok": False, "code": "not_found"}

    monkeypatch.setattr(oc_backend, "connect", lambda **_kwargs: Host())
    monkeypatch.setattr(oc_seal.sessions, "wait_for_no_passing", lambda *_args, **_kwargs: None)
    warnings = asyncio.run(oc_seal.finish(
        {"closed": [("cc_l3_absent", 3), ("agy_l3_orphans", 3)], "returned": [], "tenures_ended": []},
        program="[ap:L3PROG]", caller=PRIMARY, store=object(),
        room=Reading(), wf=_PrivateWorkflowy(),
    ))
    assert all("engine stop" not in warning for warning in warnings)
    warnings = asyncio.run(oc_seal.finish(
        {"closed": [("cc_l3_unknown", 3)], "returned": [], "tenures_ended": []},
        program="[ap:L3PROG]", caller=PRIMARY, store=object(),
        room=Reading(), wf=_PrivateWorkflowy(),
    ))
    assert len([warning for warning in warnings if "engine stop" in warning]) == 1
