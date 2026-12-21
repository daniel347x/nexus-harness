"""F2 concrete trim surface: retired trim_pending_design_rev, CLI doors, and I-3 attestation."""
from pathlib import Path

import history_trim as trim
import oc_history
import oc_history_settings


def _f2_store_with_session(tmp_path):
    from engine.mark import schema as mark_schema
    from engine.purge import ensure as ensure_purge
    from engine.state import schema as state_schema
    from engine.store import Store

    store = Store.open(create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    ensure_purge(store)
    with store.write('state') as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, started_at, close_on_done) "
            "VALUES ('ses_caller_open', 'opencode', 'worker', 1, 0, 0, 100.0, 0)"
        )
    return store


def test_no_adapter_or_legacy_policy_surface_remains():
    assert all(not hasattr(trim, name) for name in (
        '_TrimAdapter', 'ClaudeTrim', 'OpenCodeTrim', 'NeonTrim', '_trim_adapters',
        '_freestanding_keeps', '_program_trim_state', '_active_session_references',
        '_escalation_state', '_write_originals', 'TRIM_PENDING_CODE', 'TRIM_PENDING_REASON',
        'UNNAMED_QUIET_DAYS', 'restore_native', 'forget_native'))


def test_live_sweep_with_empty_purges_leaves_no_originals(tmp_path):
    store = _f2_store_with_session(tmp_path)
    try:
        settings = oc_history_settings.load()
        result = trim.run(settings=settings, dry_run=False, store=store)
        assert result['deleted'] == []
        assert result['failures'] == []
        assert result['originals'] == []
        assert not Path(settings.originals_dir).exists()
    finally:
        store.close()


def test_cli_purge_list_replan_and_i3_caller_attestation(tmp_path, monkeypatch, capsys):
    store = _f2_store_with_session(tmp_path)
    try:
        with store.write(('purge', 'state')) as tx:
            tx.execute(
                "INSERT INTO sessions ("
                "id, engine, role, generation, holds_seat, covered_seq, started_at, "
                "close_requested_at, program_kind, close_on_done"
                ") VALUES ('ses_ret', 'opencode', 'worker', 1, 0, 0, 100.0, 200.0, 'freestanding', 0)"
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, why) "
                "VALUES ('ses_ret', 'opencode', 'ses_ret', 'plan_returned', 1, 'plan_notice_returned:dropped')"
            )
    finally:
        store.close()

    # --list is pure read-only and needs no caller identity.
    assert oc_history.main(['purge', '--list']) == 0
    listed = capsys.readouterr().out
    assert 'ses_ret' in listed and 'plan_returned' in listed

    # --replan and --apply require an I-3 attested session caller.
    assert oc_history.main(['purge', '--key', 'ses_ret', '--replan']) == 1
    assert 'no_identity' in capsys.readouterr().err
    assert oc_history.main(['purge', '--key', 'opencode:ses_named', '--apply']) == 1
    assert 'no_identity' in capsys.readouterr().err

    # With an attested open caller, --replan resets plan_returned -> pending cleanly.
    monkeypatch.setenv('OPENCODE_SESSION_ID', 'ses_caller_open')
    assert oc_history.main(['purge', '--key', 'ses_ret', '--replan']) == 0
    out = capsys.readouterr().out
    assert '"state":"pending"' in out


def test_keyed_purge_preview_forwards_the_apply_options(monkeypatch, capsys):
    """The CLI asks F2, not the retired archive-key planner, with identical explicit inputs."""
    calls = []

    def assess(target, **kwargs):
        calls.append((target, kwargs))
        return {'ok': True, 'dry_run': True, 'target': target, 'required_actions': [], 'failures': []}

    def legacy(*args, **kwargs):
        raise AssertionError('The keyed preview must not enter the legacy planner')

    monkeypatch.setattr(trim, 'assess_purge', assess, raising=False)
    monkeypatch.setattr(trim, 'trim_one', legacy)
    assert oc_history.main([
        'purge', '--key', 'agy_preview', '--path', '/recorded/run',
        '--transcript-path', '/explicit/transcript.jsonl', '--no-transcript',
    ]) == 0
    assert len(calls) == 1
    target, options = calls[0]
    assert target == 'agy_preview'
    assert options['paths'] == ['/recorded/run']
    assert options['transcript_path'] == '/explicit/transcript.jsonl'
    assert options['no_transcript'] is True
    assert '"dry_run":true' in capsys.readouterr().out
