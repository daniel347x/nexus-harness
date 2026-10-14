"""The single process-close predicate. Silence is never evidence of settlement."""


# @beacon[
#   id=opc@process_settlement_blockers,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared close collector and restart holds; native work and unknown evidence fail closed independently of elapsed silence.,
# ]
def settlement_blockers(record, *, require_native=None, ignore_control=None):
    reasons = []
    pending = record.get('pending_message_uuids') or []
    if pending:
        reasons.append(f'accepted input awaiting a result ({len(pending)} message UUID(s))')
    for key, explanation in (
        ('setting_control_pending', 'settings control pending (native applied readback unfinished)'),
        ('settings_mismatch', 'effective settings unverified or mismatched'),
        ('native_retry_active', 'native retry active'),
        ('background_unsettled', 'background tasks unsettled'),
        ('background_tasks', 'registered background task(s) present'),
        ('pending_recovery', 'a scheduled recovery is pending'),
        ('pending_escalations', 'pending escalation(s) awaiting operator disposition'),
        ('protocol_attention', 'protocol attention; work evidence is incomplete'),
        ('pending_native_requests', 'native permission/dialog request awaiting delivery'),
        ('native_queued_turns', 'native queued turn(s) pending'),
        ('financial_route_attention', 'native financial route attention'),
        ('stdout_eof', 'native reply channel EOF'),
    ):
        if record.get(key):
            reasons.append(explanation)
    controls = [rid for rid in record.get('pending_control_requests', []) if rid != ignore_control]
    if controls:
        reasons.append('native control reply pending')
    if record.get('infrastructure_error'):
        reasons.append(f"host-reported durability failure: {record['infrastructure_error']}")
    if record.get('owner') in ('unknown', 'draining') or record.get('state') == 'ownership_unknown':
        reasons.append('native ownership uncertainty')
    if record.get('native_session_state') in ('running', 'requires_action'):
        reasons.append('native turn or required action in progress')
    # Pre-state-push generations retain their explicit operator-close compatibility. They are
    # NEVER collector eligible. New generations and all collector decisions require native proof.
    if require_native is None:
        require_native = record.get('native_state_required', False)
    if require_native:
        if record.get('native_session_state') != 'idle':
            reasons.append('native session state is not verified idle')
        if record.get('background_level_known') is not True:
            reasons.append('native background task level is unknown')
        if record.get('state') != 'ready' or record.get('owner') != 'host':
            reasons.append('native transport is not a ready owned process')
    return reasons
