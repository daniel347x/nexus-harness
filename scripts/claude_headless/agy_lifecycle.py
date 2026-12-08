"""Native Antigravity lifecycle ownership: fork, resume and load under [ap:YZLENT] §3.5.5.

Enforces distinct child ownership, verified choice readback prerequisites,
same-conversation history verification before attach/insert, fork-boundary
transcript continuity (child transcripts start at the inherited native step
index rather than 0), and honest preservation of uncertain/partial/compacted
delivery without copying live parent pending flags or re-injecting delivered data.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import time

from .agy_context import (
    Transcript,
    capture_chain_for,
    digest,
    latest_model_invocation,
    native_entries_range,
    verify_full_prefix,
)
from .agy_delivery import Delivery, canonical, sha
from .errors import FORGOTTEN, coded

FORGOTTEN_BLOCKER = 'the execution was forgotten: only its tombstone remains'


def forgotten_refusal(verb: str, record: dict) -> RuntimeError:
    """The typed refusal of a resume, load or fork of a forgotten execution (P4 rev 2.8 §6.1 N1.2, as P2 §3.3
    ``may_send`` rule 1): code ``forgotten``, raised before any write or ``agy`` spawn."""
    return coded(RuntimeError(f"cannot {verb} {record.get('execution_id')}: {FORGOTTEN_BLOCKER}"), FORGOTTEN,
                 {'execution_id': record.get('execution_id'),
                  'forget_pending': bool((record.get('forgotten') or {}).get('pending'))})


# @beacon[
#   id=opc@agy_fork_blockers,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The existing native fork admission for live owned non-fork Manager or Conductor self-calls; ordinary seat forks still require completed idle work or a gone owner. A forgotten source (its tombstone, P4 N1.2) is refused first and alone. Native identity, choice, durability and protocol proofs remain shared, with no context cutoff.,
# ]
def agy_fork_blockers(record: dict, *, self_call: bool = False, has_completed_turn: bool | None = None) -> list[str]:
    """Return shared native fork blockers; Manager self-calls use the existing live Conductor proof. A forgotten source
    is its one blocker (P4 rev 2.8 §6.1 N1.2): only its tombstone remains, so nothing else is judged."""
    if record.get('forgotten'):
        return [FORGOTTEN_BLOCKER]
    blockers: list[str] = []
    if not record.get('native_session_id'):
        blockers.append('source has no native conversation identity')
    if record.get('durability') != 'verified':
        blockers.append('source logging durability is not verified')
    owner = record.get('owner')
    if self_call:
        if owner != 'owned':
            blockers.append('self-fork requires a live owned source generation')
        if record.get('forked_from') or (record.get('labels') or {}).get('kind') == 'fork':
            blockers.append('a fork never forks')
        labels = record.get('labels') or {}
        if record.get('role') not in ('conductor', 'Manager') and labels.get('standing_role') != 'conductor':
            blockers.append('self-fork requires a Manager or Conductor source')
    else:
        if owner not in ('owned', 'gone'):
            blockers.append('source ownership is unknown')
    if not record.get('setup_complete'):
        blockers.append('source setup is not complete')
    if not (record.get('choices') or {}).get('verified'):
        blockers.append('source model/effort choices are not verified')
    if record.get('protocol_unknown_reason'):
        blockers.append('source protocol state is unknown: ' + str(record['protocol_unknown_reason']))
    if record.get('terminal_error'):
        err = record['terminal_error']
        msg = err.get('message') if isinstance(err, dict) else str(err)
        blockers.append('source has a terminal error: ' + str(msg))
    if record.get('state') in ('registered', 'starting', 'initializing', 'closing',
                               'closing failed start', 'setup failed'):
        blockers.append(f"source state is {record.get('state')}")
    if not self_call:
        completed = bool(record.get('final_response')) if has_completed_turn is None else bool(has_completed_turn)
        if not completed:
            blockers.append('source has no completed turn yet')
        if owner == 'owned':
            if record.get('own_turn') != 'idle' or record.get('active_response'):
                blockers.append('source own turn is still running')
            if record.get('pending_inputs'):
                blockers.append('source has unresolved pending inputs')
            if record.get('wake_pending') is True:
                blockers.append('source has a background wake pending')
            tasks = record.get('tasks') or {}
            if tasks.get('items') or record.get('fully_idle') is False:
                blockers.append('source background work is still running')
        elif owner == 'gone':
            evidence = record.get('owner_evidence') or {}
            if evidence.get('lock_held') is True:
                blockers.append('source owner lock is still held')
    return blockers


# @beacon[
#   id=opc@agy_attach_blockers,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Single-owner admission check for same-conversation Antigravity resume/load: refuses a forgotten execution (its tombstone, P4 N1.2) first and alone, and refuses an operator force-closed execution unless reopen is explicit; otherwise requires a known native conversation id, owner='gone', no live attached session, and checked process absence with an unheld owner lock so a second writer can never attach.,
# ]
def agy_attach_blockers(record: dict, live_session, evidence: dict, *, reopen: bool = False) -> list[str]:
    """Return blockers preventing a new frontend generation from attaching to an existing native id. A forgotten
    execution is its one blocker (P4 rev 2.8 §6.1 N1.2); an operator force-close blocks until ``reopen`` is
    explicit (the Engine keeper's delivery must never lift a close Dan forced)."""
    if record.get('forgotten'):
        return [FORGOTTEN_BLOCKER]
    blockers: list[str] = []
    if record.get('operator_force_closed') and not reopen:
        forced = record['operator_force_closed']
        decider_obj = forced.get('decider') if isinstance(forced.get('decider'), dict) else {}
        who = decider_obj.get('kind')
        blockers.append('execution was force-closed by the operator'
                        + (f' ({who})' if who else '') + '; an explicit reopen is required')
    if not record.get('native_session_id'):
        blockers.append('execution has no native conversation identity to attach')
    if live_session is not None and live_session.record.get('owner') != 'gone':
        blockers.append('execution already has a live attached frontend owner')
    if record.get('owner') != 'gone':
        blockers.append(f"previous owner is {record.get('owner')!r}, not gone; close it before resuming")
    expected = record.get('process_witness')
    if isinstance(expected, dict) and evidence.get('observed_process') == expected:
        blockers.append('previous native frontend process is still alive')
    if evidence.get('lock_held') is True:
        blockers.append('previous generation owner lock is still held')
    if evidence.get('process_checked') is False and expected is not None:
        blockers.append('previous native process absence could not be verified')
    if evidence.get('lock_held') is None and record.get('run_dir'):
        if (Path(record['run_dir']) / 'owner.lock').exists():
            blockers.append('previous generation owner lock state could not be verified')
    return blockers


def _latest_planner_invocation(store, sid: str, generation: int) -> dict | None:
    latest = latest_model_invocation(store, sid, generation)
    if latest is None:
        return None
    return {
        'step_index': latest['normalized']['step_index'],
        'cursor': latest['normalized']['cursor'],
        'model': latest['normalized'].get('model'),
        'input_tokens': latest.get('input_tokens'),
        'cache_read_tokens': latest.get('cache_read_tokens'),
        'output_tokens': latest.get('output_tokens'),
    }


# @beacon[
#   id=opc@snapshot_fork_provenance,
#   slice_labels=opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=Separate delivery proved inside the parent's intact committed fork prefix and epoch from unresolved child-local required evidence; a pending frontier does not erase proved history, and parent pending flags or batches are never copied.,
# ]
def snapshot_fork_provenance(store, source_record: dict, child_host_uuid: str) -> tuple[dict, list[dict]]:
    """Separate historical delivery inside the fork prefix from pending current residency.

    The delivery owner reconciles before this snapshot. Its delivered state and
    exact consuming receipt can remain proved while a later mutable frontier
    qualifies current residency. Only a matching invocation in this generation's
    committed prefix, in the same native conversation and epoch, qualifies that
    pending case. This neither promotes unknown results nor mutates the parent.
    """
    source_sid = source_record['host_uuid']
    source_gen = source_record['generation']
    source_meta = store.agy_get('source', source_sid, source_gen) or {}
    source_last_step = source_meta.get('last_step') if type(source_meta.get('last_step')) is int else None
    source_continuity_ok = bool(source_meta.get('ok') and not source_meta.get('continuity_lost'))
    pending_prefix = bool(
        source_meta.get('pending') and source_meta.get('prefix_ok') and
        not source_meta.get('continuity_lost') and
        source_meta.get('native_session_id') == source_record.get('native_session_id'))
    committed_invocations = set()
    if pending_prefix and source_last_step is not None:
        attached = type(source_meta.get('attached_from_generation')) is int
        attach_step = (source_meta.get('attached_prior_last_step')
                       if type(source_meta.get('attached_prior_last_step')) is int else None)
        for entry in native_entries_range(
            store, source_record, end_step=source_last_step,
            include_prior_generations=attached, attach_prior_last_step=attach_step,
        ):
            row = entry.get('normalized') or {}
            cursor = row.get('cursor')
            step = row.get('step_index')
            if (row.get('type') == 'PLANNER_RESPONSE'
                    and row.get('source') == 'MODEL' and entry.get('status') == 'DONE'
                    and type(step) is int and step <= source_last_step
                    and isinstance(cursor, str) and ':' in cursor):
                # Resume keeps earlier rows under their origin generation or reobserves them.
                # The native byte span and digest, not that host generation, identify the receipt.
                committed_invocations.add((step, cursor.partition(':')[2], row.get('model')))
    parent_results = sorted(
        store.agy_records('result', source_sid),
        key=lambda r: (r.get('completion_cursor', -1), str(r.get('tool_call_id') or ''), str(r.get('result_id') or '')),
    )
    delivered_summaries: list[dict] = []
    child_unresolved: list[dict] = []
    for res in parent_results:
        state = res.get('state')
        receipt = res.get('delivered_at_invocation') or {}
        cursor = receipt.get('cursor')
        prefix_delivery = bool(
            pending_prefix and res.get('native_session_id') == source_record.get('native_session_id')
            and res.get('context_epoch') == source_meta.get('context_epoch') == source_record.get('context_epoch', 0)
            and isinstance(cursor, str) and ':' in cursor
            and (receipt.get('step_index'), cursor.partition(':')[2], receipt.get('model'))
            in committed_invocations)
        if state == 'delivered' and (not res.get('observation_pending') or prefix_delivery):
            delivered_summaries.append({
                'result_id': res.get('result_id'),
                'tool_call_id': res.get('tool_call_id'),
                'tool_name': res.get('tool_name'),
                'source_bytes': res.get('source_bytes'),
                'source_sha256': res.get('source_sha256'),
                'state': 'delivered',
                'delivered_at_invocation': copy.deepcopy(res.get('delivered_at_invocation')),
                'observation_pending_at_fork': bool(res.get('observation_pending')),
                'residency_at_fork': res.get('residency'),
                'inheritance_basis': ('delivery proved inside the committed native prefix' if prefix_delivery else
                                      'completed parent delivery without pending observation'),
            })
            continue
        if not res.get('required'):
            continue
        child_state = 'compacted' if state == 'compacted' else 'unknown'
        child_residency = 'summary only' if child_state == 'compacted' else 'unknown'
        child_rid = 'inherited-' + sha(canonical([
            child_host_uuid, source_record['execution_id'], res.get('result_id'), res.get('source_key')
        ]).encode())[:32]
        child_unresolved.append({
            'result_id': child_rid,
            'source_key': copy.deepcopy(res.get('source_key')),
            'parent_execution_id': source_record['execution_id'],
            'parent_result_id': res.get('result_id'),
            'native_session_id': None,
            'tool_call_id': res.get('tool_call_id'),
            'tool_name': res.get('tool_name'),
            'original_error': copy.deepcopy(res.get('original_error') or {'state': 'unknown', 'native_error': None}),
            'source_bytes': res.get('source_bytes'),
            'source_sha256': res.get('source_sha256'),
            'artifact_path': res.get('artifact_path'),
            'native_reference': res.get('native_reference'),
            'native_step_index': None,
            'completion_cursor': res.get('completion_cursor', 0),
            'context_epoch': source_record.get('context_epoch', 0),
            'generation': 1,
            'input_uuid': None,
            'route': 'inherited_unresolved',
            'required': True,
            'inherited_from_parent': True,
            'inherited_unresolved': True,
            'parent_state_at_fork': state,
            'state': child_state,
            'residency': child_residency,
            'reason': (
                'inherited compacted parent delivery at fork boundary; residency remains summary only'
                if child_state == 'compacted' else
                f'inherited unresolved parent delivery (state {state}) at fork boundary; '
                'uncertain at attachment and never promoted to delivered on fork'
            ),
        })
    if source_meta.get('continuity_lost'):
        child_unresolved.append({
            'result_id': 'inherited-continuity-' + sha(canonical([child_host_uuid, source_record['execution_id']]).encode())[:24],
            'source_key': ['continuity', source_record['execution_id'], source_gen],
            'parent_execution_id': source_record['execution_id'],
            'parent_result_id': None,
            'native_session_id': None,
            'tool_call_id': None,
            'tool_name': None,
            'original_error': {'state': 'unknown', 'native_error': None},
            'source_bytes': None,
            'source_sha256': None,
            'native_step_index': None,
            'completion_cursor': 0,
            'context_epoch': source_record.get('context_epoch', 0),
            'generation': 1,
            'input_uuid': None,
            'route': 'inherited_unresolved',
            'required': True,
            'inherited_from_parent': True,
            'inherited_unresolved': True,
            'parent_state_at_fork': 'continuity_lost',
            'state': 'unknown',
            'residency': 'unknown',
            'reason': 'source execution lost native transcript continuity before fork: ' + str(
                source_meta.get('reason', 'unknown')),
        })
    provenance = {
        'source_execution_id': source_record['execution_id'],
        'source_host_uuid': source_sid,
        'source_native_session_id': source_record.get('native_session_id'),
        'source_generation': source_gen,
        'source_context_epoch': source_record.get('context_epoch', 0),
        'source_last_step': source_last_step,
        'source_prefix_sha256': source_meta.get('prefix_sha256'),
        'source_continuity_ok': source_continuity_ok,
        'source_prefix_ok': bool(source_meta.get('prefix_ok') and not source_meta.get('continuity_lost')),
        'source_observation_pending': bool(source_meta.get('pending')),
        'source_continuity_lost': bool(source_meta.get('continuity_lost')),
        'source_observation_reason': source_meta.get('reason'),
        'source_last_invocation': _latest_planner_invocation(store, source_sid, source_gen),
        'inherited_delivered_count': len(delivered_summaries),
        'inherited_delivered_results': delivered_summaries,
        'inherited_unresolved_count': len(child_unresolved),
        'forked_at': time.time(),
    }
    return provenance, child_unresolved


def _select_records(store, kind: str, sid: str, clause: str, args: tuple, predicate):
    """Select matching record keys via SQLite (plus ShadowStore overlay) and decode only matches."""
    db = getattr(store, 'db', None)
    if db is None:
        return [r for r in store.agy_records(kind, sid) if predicate(r)]
    overlay = getattr(store, 'overlay', None) or {}
    sql = (f"SELECT rowid, record_key FROM agy_records WHERE kind=? AND host_uuid=? AND ({clause}) "
           'ORDER BY rowid')
    matched = []
    for rowid, key in db.execute(sql, (kind, sid, *args)).fetchall():
        if (kind, sid, key) in overlay:
            continue
        rec = store.agy_get(kind, sid, key)
        if rec is not None and predicate(rec):
            matched.append((rowid, rec))
    if overlay:
        base = 1 << 62
        for (okind, owner, _key), (pos, text) in overlay.items():
            if okind == kind and owner == sid:
                rec = json.loads(text)
                if predicate(rec):
                    matched.append((base + pos, rec))
    matched.sort(key=lambda item: item[0])
    return [rec for _, rec in matched]


# @beacon[
#   id=opc@reconcile_history_on_attach,
#   slice_labels=opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=Verify the prior committed prefix without replaying native rows, seed the new generation at the prior offset and step with capture_base_offset, observe only post-attach bytes, and reconcile unsettled prior receipts and delivery incrementally.,
# ]
def reconcile_history_on_attach(store, record: dict, prior_gen: int, new_gen: int, *, mode: str,
                                prefix_verification: dict | None = None) -> dict:
    """Verify prior native prefix and attach new_gen on the increment without copying prior native rows."""
    sid = record['host_uuid']
    prior_source = store.agy_get('source', sid, prior_gen) or {}
    prior_offset = prior_source.get('offset', 0) if type(prior_source.get('offset')) is int else 0
    prior_prefix = prior_source.get('prefix_sha256')
    prior_tail = prior_source.get('tail_sha256')
    prior_last_step = prior_source.get('last_step', -1) if type(prior_source.get('last_step')) is int else -1
    prior_file_id = prior_source.get('file_identity')

    # Preserve prior receipts; mark any unsettled prior-generation receipt uncertain (never replayed).
    prior_unsettled: list[str] = []
    unsettled_receipts = _select_records(
        store, 'receipt', sid,
        "json_extract(body,'$.generation')=? AND COALESCE(json_extract(body,'$.completed'),0)=0",
        (prior_gen,),
        lambda r: r.get('generation') == prior_gen and not r.get('completed'),
    )
    for receipt in unsettled_receipts:
        prior_unsettled.append(receipt['message_uuid'])
        if receipt.get('status') not in ('uncertain', 'never written', 'not written'):
            receipt.update(
                status='uncertain',
                reason=f'generation {prior_gen} ended before input settled; retained on {mode}, never replayed',
            )
            store.agy_put('receipt', sid, receipt, receipt['message_uuid'])

    # Snapshot prior non-delivered required results so attachment alone can never promote them.
    non_delivered_rows = _select_records(
        store, 'result', sid,
        "json_extract(body,'$.required')=1 AND json_extract(body,'$.state') IN ('incomplete','unknown','compacted')",
        (),
        lambda r: bool(r.get('required')) and r.get('state') in ('incomplete', 'unknown', 'compacted'),
    )
    prior_non_delivered = {
        r['result_id']: (r.get('state'), r.get('reason'), r.get('residency'))
        for r in non_delivered_rows
    }

    transcript = LifecycleTranscript(store, record)
    if prior_source.get('continuity_lost'):
        source = transcript.unavailable(
            'prior generation lost native transcript continuity: ' + str(prior_source.get('reason', 'unknown')),
            continuity_lost=True,
        )
        source.update(attached_from_generation=prior_gen, attached_via=mode,
                      attached_prior_offset=prior_offset, attached_prior_last_step=prior_last_step)
        store.agy_put('source', sid, source, new_gen)
        return {'source': source, 'prior_unsettled_inputs': prior_unsettled, 'continuity_ok': False}

    tpath = prior_source.get('path') or (record.get('last_hook_reference') or {}).get('transcriptPath')
    aroot = prior_source.get('artifact_root') or (record.get('last_hook_reference') or {}).get('artifactDirectoryPath')
    if not (isinstance(tpath, str) and tpath and isinstance(aroot, str) and aroot):
        source = {
            'ok': False, 'prefix_ok': True, 'pending': False,
            'generation': new_gen, 'offset': 0, 'prefix_sha256': digest(b''),
            'tail_sha256': digest(b''), 'last_step': -1,
            'native_session_id': record.get('native_session_id'),
            'attached_from_generation': prior_gen, 'attached_via': mode,
            'attached_prior_offset': prior_offset, 'attached_prior_last_step': prior_last_step,
            'reason': 'no prior hook transcript reference recorded; awaiting first new-generation hook',
        }
        store.agy_put('source', sid, source, new_gen)
        return {'source': source, 'prior_unsettled_inputs': prior_unsettled, 'continuity_ok': False}

    # Verify disk file still matches prior committed prefix before seeding generation N+1.
    verification = prefix_verification
    if verification is None:
        capture_segments = None
        if prior_offset > 0 and prior_prefix is None:
            sources = {s['generation']: s for s in store.agy_records('source', sid)
                       if type(s.get('generation')) is int}
            capture_segments = capture_chain_for(sources, prior_gen, prior_offset, run_dir=record.get('run_dir'))
        verification = verify_full_prefix(
            tpath, prior_offset,
            expected_sha256=prior_prefix,
            expected_tail_sha256=prior_tail,
            expected_file_id=prior_file_id,
            capture_segments=capture_segments,
        )

    if not verification.get('ok'):
        v_reason = str(verification.get('reason') or '')
        if v_reason.startswith('oserror:'):
            err_name = verification.get('error_type') or v_reason.partition(':')[2]
            source = transcript.unavailable(
                f'native transcript unavailable at {mode} attach: {err_name}',
                continuity_lost=bool(prior_offset > 0),
            )
        elif v_reason == 'replaced':
            source = transcript.unavailable('native transcript file was replaced before attach', continuity_lost=True)
        else:
            source = transcript.unavailable('native transcript prefix continuity was lost before attach',
                                            continuity_lost=True)
        source.update(attached_from_generation=prior_gen, attached_via=mode,
                      attached_prior_offset=prior_offset, attached_prior_last_step=prior_last_step)
        store.agy_put('source', sid, source, new_gen)
        return {'source': source, 'prior_unsettled_inputs': prior_unsettled, 'continuity_ok': False}

    # Seed generation N+1 at the verified prior frontier (zero replayed_history rows written) and observe only > prior_offset.
    seeded = {
        'ok': True,
        'prefix_ok': True,
        'pending': False,
        'generation': new_gen,
        'offset': prior_offset,
        'prefix_sha256': verification['prefix_sha256'],
        'tail_sha256': verification['tail_sha256'],
        'last_step': prior_last_step,
        'capture_base_offset': prior_offset,
        'native_session_id': record.get('native_session_id'),
        'path': tpath,
        'artifact_root': aroot,
        'file_identity': verification['file_identity'],
        'context_epoch': prior_source.get('context_epoch', record.get('context_epoch', 0)),
        'attached_from_generation': prior_gen,
        'attached_via': mode,
        'attached_prior_offset': prior_offset,
        'attached_prior_last_step': prior_last_step,
        'reconciled': False,
        'reconciled_through_step': prior_last_step,
        'reason': 'continuous complete native prefix',
    }
    if 'inline_awaiting_invocation' in prior_source:
        seeded['inline_awaiting_invocation'] = list(prior_source['inline_awaiting_invocation'])
    record['context_epoch'] = seeded['context_epoch']
    old_scan = record.get('task_scan')
    if (isinstance(old_scan, dict) and old_scan.get('generation') == prior_gen
            and old_scan.get('through_step') == prior_last_step):
        record['task_scan'] = {
            **copy.deepcopy(old_scan),
            'generation': new_gen,
            'current_progress': False,
        }
    with store.batch(defer_sync=True):
        store.agy_put('source', sid, seeded, new_gen)
        store.agy_put('execution', sid, record)

    attach_payload = {
        'conversationId': record['native_session_id'],
        'transcriptPath': tpath,
        'artifactDirectoryPath': aroot,
    }
    source = transcript.observe(attach_payload)
    new_entries = list(getattr(transcript, '_last_observed_entries', ()))
    source.update(
        attached_from_generation=prior_gen,
        attached_via=mode,
        attached_prior_offset=prior_offset,
        attached_prior_last_step=prior_last_step,
    )
    if new_entries:
        with store.batch(defer_sync=True):
            for entry in new_entries:
                entry['observed_at_attach'] = True
                store.agy_put('native', sid, entry, entry['normalized']['cursor'])
            store.agy_put('source', sid, source, new_gen)
    else:
        store.agy_put('source', sid, source, new_gen)

    # Reconcile prior delivery incrementally against post-attach rows; never promote already-broken deliveries.
    delivery = Delivery(store, record, create=True)
    new_rows = [entry['normalized'] for entry in new_entries]
    cur_step = source.get('last_step', prior_last_step)
    awaiting = delivery.reconcile(
        new_rows, source,
        incremental=True,
        prev_through_step=prior_last_step,
        through_step=cur_step,
        prev_source=prior_source,
    )
    source['reconciled_through_step'] = cur_step
    source['inline_awaiting_invocation'] = awaiting
    store.agy_put('source', sid, source, new_gen)

    for rid, (old_state, old_reason, old_residency) in prior_non_delivered.items():
        current = store.agy_get('result', sid, rid)
        if current is not None and current.get('state') == 'delivered':
            current.update(
                state=old_state,
                residency=old_residency or 'unknown',
                reason=old_reason or f'prior {old_state} delivery cannot be promoted to delivered by {mode} attach',
            )
            store.agy_put('result', sid, current, rid)
    # Any prior-gen prepared/emitted result still unaccepted after actual history check is visibly uncertain.
    unaccepted_prior = _select_records(
        store, 'result', sid,
        "json_extract(body,'$.generation')=? AND json_extract(body,'$.state') IN ('prepared','emitted')",
        (prior_gen,),
        lambda r: r.get('generation') == prior_gen and r.get('state') in ('prepared', 'emitted'),
    )
    for res in unaccepted_prior:
        res.update(
            state='unknown',
            residency='unknown',
            reason=f'prior generation {prior_gen} ended with unaccepted {res["state"]} insertion; '
                   f'visible at {mode} attach, never promoted to delivered or re-emitted',
        )
        store.agy_put('result', sid, res, res['result_id'])
    return {
        'source': source,
        'prior_unsettled_inputs': prior_unsettled,
        'continuity_ok': bool(source.get('ok') and not source.get('continuity_lost')),
    }


# @beacon[
#   id=opc@AgyLifecycleTranscript,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Transcript subclass for forked and resumed Antigravity executions: establishes a forked child's non-zero starting step_index on first observation (proved by F1 on agy 1.5.25), rejects step regressions behind the parent fork boundary, records fork_boundary and fork_first_call, and delegates all non-fork reads unchanged to agy_context.Transcript.,
# ]
class LifecycleTranscript(Transcript):
    """Transcript observer handling forked child non-zero starting steps and fork_first_call capture."""

    def __init__(self, store, record):
        super().__init__(store, record)
        self._fork_seed_step: int | None = None

    def _initial_last_step(self, source):
        last = super()._initial_last_step(source)
        if last < 0 and self._fork_seed_step is not None:
            return self._fork_seed_step
        return last

    def rows(self, *, start_step=None, end_step=None):
        actual = super().rows(start_step=start_step, end_step=end_step)
        if not actual and self._fork_seed_step is not None and start_step is None and end_step is None:
            return [{'step_index': self._fork_seed_step}]
        return actual

    def _peek_fork_first_step(self, payload, source):
        native = self.record.get('native_session_id')
        if payload.get('conversationId') != native or not native:
            return None, None
        value, root_value = payload.get('transcriptPath'), payload.get('artifactDirectoryPath')
        if not isinstance(value, str) or not isinstance(root_value, str):
            return None, None
        path, root = Path(value), Path(root_value)
        if (not path.is_absolute() or not root.is_absolute() or root.name != native
                or not path.resolve().is_relative_to(root.resolve()) or path.is_symlink()
                or path.name != 'transcript_full.jsonl'):
            return None, None
        try:
            with path.open('rb') as handle:
                first_line = handle.readline()
        except OSError:
            return None, None
        if not first_line.endswith(b'\n'):
            return None, None
        try:
            first = json.loads(first_line[:-1].decode('utf-8'))
        except (UnicodeError, ValueError):
            return None, None
        if not isinstance(first, dict) or type(first.get('step_index')) is not int:
            return None, None
        first_step = first['step_index']
        if first_step < 0:
            return None, 'forked child native record has negative starting step index'
        prov = self.record.get('fork_provenance') or {}
        src_last = prov.get('source_last_step')
        if type(src_last) is int and src_last >= 0 and first_step <= src_last:
            return None, (
                f'forked child starting step {first_step} does not follow source fork boundary step {src_last}')
        boundary = self.record.get('fork_boundary') or {}
        if boundary.get('established') and type(boundary.get('child_start_step')) is int:
            if first_step != boundary['child_start_step']:
                return None, (
                    f"forked child starting step {first_step} changed from established boundary "
                    f"{boundary['child_start_step']}")
        return first_step, None

    # @beacon[
    #   id=opc-neon-host@LifecycleTranscript.observe,
    #   slice_labels=opc-neon-host,
    #   kind=ast,
    #   comment=Establish a fork child's proved nonzero first-step boundary before ordinary transcript observation and retain its first invocation evidence; non-fork observations still use the same strict prefix owner.,
    # ]
    def observe(self, payload, *, arrival=None, max_rows=None, max_bytes=None):
        is_fork = bool(self.record.get('forked_from'))
        source = self.source()
        first_step = None
        if is_fork and source.get('offset', 0) == 0 and source.get('last_step', -1) < 0 and not source.get('continuity_lost'):
            first_step, err = self._peek_fork_first_step(payload, source)
            if err is not None:
                return self.unavailable(err, source, continuity_lost=True)
            if first_step is not None and first_step > 0:
                self._fork_seed_step = first_step - 1
        try:
            observed = super().observe(payload, arrival=arrival, max_rows=max_rows, max_bytes=max_bytes)
        finally:
            self._fork_seed_step = None
        if is_fork:
            boundary = self.record.get('fork_boundary') or {}
            if not boundary.get('established'):
                entries = getattr(self, '_last_observed_entries', ())
                first_row = entries[0]['normalized'] if entries else None
                if first_row is None and observed.get('last_step', -1) >= 0:
                    committed = super().rows()
                    first_row = committed[0] if committed else None
                if first_row is not None:
                    prov = self.record.get('fork_provenance') or {}
                    established = {
                        'established': True,
                        'source_last_step': prov.get('source_last_step'),
                        'child_start_step': first_row['step_index'],
                        'child_first_cursor': first_row['cursor'],
                    }
                    self.record['fork_boundary'] = established
                    observed['fork_boundary'] = established
                    with self.store.batch(defer_sync=True):
                        self.store.agy_put('source', self.sid, observed, self.generation)
                        self.store.agy_put('execution', self.sid, self.record)
            if not self.record.get('fork_first_call'):
                first_call = _latest_planner_invocation(self.store, self.sid, self.generation)
                if first_call is not None:
                    self.record['fork_first_call'] = first_call
                    self.store.agy_put('execution', self.sid, self.record)
        return observed
