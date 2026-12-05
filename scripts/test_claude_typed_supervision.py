"""The installed CLI's typed envelopes, with deliberately unrelated failure wording."""
import asyncio
import uuid

import pytest

from claude_headless.supervision import classify_result
from test_claude_headless_supervision import cleanup, frame, held, setup


@pytest.mark.parametrize('facts,category,handler', [
    ({'api_error_status': 401}, 'auth', 'alert_no_retry'),
    ({'api_error_type': 'authentication_error'}, 'auth', 'alert_no_retry'),
    ({'api_error_status': 402}, 'financial_entitlement', 'alert_no_retry'),
    ({'api_error_status': 403}, 'financial_entitlement', 'alert_no_retry'),
    ({'api_error': 'model_requires_usage_credits'}, 'financial_entitlement', 'alert_no_retry'),
    ({'api_error': 'long_context_credits_required'}, 'financial_entitlement', 'alert_no_retry'),
    ({'terminal_reason': 'prompt_too_long'}, 'context', 'continuation_needed'),
    ({'terminal_reason': 'blocking_limit'}, 'context', 'continuation_needed'),
    ({'terminal_reason': 'rapid_refill_breaker'}, 'context', 'continuation_needed'),
    ({'api_error': 'message_over_context_limit'}, 'context', 'continuation_needed'),
    ({'stop_reason': 'model_context_window_exceeded'}, 'context', 'continuation_needed'),
    ({'subtype': 'error_max_turns'}, 'turn_limit', 'continuation_needed'),
    ({'terminal_reason': 'max_turns'}, 'turn_limit', 'continuation_needed'),
    ({'subtype': 'error_max_budget_usd'}, 'budget', 'configuration_needed'),
    ({'terminal_reason': 'budget_exhausted'}, 'budget', 'configuration_needed'),
    ({'startup_failure_reason': 'config_file_invalid'}, 'invalid_config', 'configuration_needed'),
    ({'startup_failure_reason': 'managed_settings_invalid'}, 'invalid_config', 'configuration_needed'),
    ({'api_error_status': 429}, 'capacity_quota', 'wait_continue_once'),
    ({'api_error_status': 529}, 'capacity_quota', 'wait_continue_once'),
    ({'api_error': 'usage_limit_reached'}, 'capacity_quota', 'wait_continue_once'),
    ({'api_error_type': 'rate_limit_error'}, 'capacity_quota', 'wait_continue_once'),
    ({'api_error_status': 500}, 'native_api', 'escalate'),
    ({'api_error': 'connection_failed'}, 'native_api', 'escalate'),
    ({'api_error': 'stream_idle_timeout'}, 'native_api', 'escalate'),
])
@pytest.mark.parametrize('words', ['', 'quota authentication context budget 500', 'Unrelated provider wording.'])
def test_native_fields_choose_the_handler_despite_unrelated_words(facts, category, handler, words):
    result = classify_result({'subtype': 'success', 'is_error': True, 'result': words,
                              'errors': [words], **facts})
    assert (result['category'], result['handler']) == (category, handler)
    assert result['task_acceptance'] == 'unjudged'


@pytest.mark.parametrize('reason', ['aborted_streaming', 'aborted_tools', 'interrupted', 'aborted'])
def test_authorized_interrupt_uses_native_reason_not_words(reason):
    event = {'subtype': 'error_during_execution', 'terminal_reason': reason, 'errors': ['Unrelated failure.']}
    assert classify_result(event, True)['handler'] == 'record_only'
    assert classify_result(event, False)['handler'] == 'escalate'


@pytest.mark.parametrize('words', [
    'quota', 'API Error: 429', 'overloaded', 'Not logged in', 'OAuth access token expired',
    'billing payment 402 403', 'Prompt is too long', 'context', 'turn limit', 'budget',
    'interrupt', '500 Request timed out', 'The response stream was malformed.',
])
def test_words_without_native_facts_never_choose_a_handler(words):
    result = classify_result({'subtype': 'error_during_execution', 'errors': [words]}, True)
    assert (result['category'], result['handler']) == ('unknown', 'escalate')


@pytest.mark.parametrize('facts', [
    {'api_error': 'future_failure'},
    {'api_error_status': 503, 'api_error_type': 'overloaded_error'},
    {'subtype': 'error_future_budget'},
    {'terminal_reason': 'aborted_future'},
    {'startup_failure_reason': 'future_config_reason'},
])
def test_unknown_typed_failures_escalate(facts):
    assert classify_result({'is_error': True, 'result': 'quota', **facts}, True)['handler'] == 'escalate'


@pytest.mark.parametrize('error,category,handler', [
    ('authentication_failed', 'auth', 'alert_no_retry'),
    ('oauth_org_not_allowed', 'auth', 'alert_no_retry'),
    ('billing_error', 'financial_entitlement', 'alert_no_retry'),
    ('rate_limit', 'capacity_quota', 'wait_continue_once'),
    ('overloaded', 'capacity_quota', 'wait_continue_once'),
    ('server_error', 'native_api', 'escalate'),
    ('invalid_request', 'unknown', 'escalate'),
])
def test_primary_assistant_discriminant_is_not_result_prose(error, category, handler):
    result = classify_result({'is_error': True, 'terminal_reason': 'api_error', 'result': 'quota context OAuth'},
                             assistant_error={'error': error})
    assert (result['category'], result['handler']) == (category, handler)


def test_context_cut_is_distinct_from_the_output_token_limit():
    event = {'is_error': True, 'terminal_reason': 'api_error', 'api_error': 'max_output_tokens'}
    assert classify_result(event, assistant_error={
        'api_error': 'max_output_tokens', 'api_error_params': {'cut': 'context_window'}})['handler'] == 'continuation_needed'
    assert classify_result(event, assistant_error={
        'api_error': 'max_output_tokens', 'api_error_params': {'cut': 'output_limit'}})['handler'] == 'escalate'


@pytest.mark.parametrize('facts,handler', [
    ({'api_error': 'no_response'}, 'escalate'),
    ({'api_error': 'future_failure'}, 'escalate'),
    ({'api_error_status': 500}, 'escalate'),
    ({'api_error_status': 429}, 'wait_continue_once'),
])
def test_result_api_cause_cannot_borrow_a_different_assistant_auth_error(facts, handler):
    result = classify_result({'is_error': True, 'terminal_reason': 'api_error', **facts},
                             assistant_error={'error': 'authentication_failed'})
    assert result['handler'] == handler


@pytest.mark.parametrize('scope', ['current', 'child', 'sidechain', 'earlier_turn', 'earlier_generation',
                                  'ordinary_assistant_after', 'non_api_terminal'])
def test_host_uses_only_current_primary_terminal_assistant_evidence(tmp_path, scope):
    async def scenario():
        host, session, clock = await setup(tmp_path)
        try:
            mid = await held(session)
            frame(session, {'type': 'system', 'subtype': 'init', 'model': 'claude-haiku-5-5'})
            event = {'type': 'assistant', 'error': 'authentication_failed', 'is_api_error_message': True,
                     'message': {'content': []}}
            if scope == 'child':
                event['parent_tool_use_id'] = 'native-child'
            if scope == 'sidechain':
                event['isSidechain'] = True
            frame(session, event)
            if scope == 'earlier_turn':
                frame(session, {'type': 'system', 'subtype': 'init', 'model': 'claude-haiku-5-5'})
            if scope == 'earlier_generation':
                session.update(last_assistant_error={**session.record['last_assistant_error'], 'generation': 0})
            if scope == 'ordinary_assistant_after':
                frame(session, {'type': 'assistant', 'message': {'content': []}})
            frame(session, {'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success',
                            'is_error': True, 'terminal_reason': 'model_error' if scope == 'non_api_terminal' else 'api_error',
                            'user_message_uuid': mid, 'result': 'quota OAuth context'})
            receipt = host.store.get('receipts', session.sid, mid)
            assert receipt['results'][-1]['category'] == ('auth' if scope == 'current' else 'unknown')
            assert receipt['results'][-1]['handler'] == ('alert_no_retry' if scope == 'current' else 'escalate')
            assert not host.store.records('recoveries')
        finally:
            await cleanup(host)
    asyncio.run(scenario())


@pytest.mark.parametrize('scope', ['current', 'earlier_turn', 'earlier_generation', 'allowed_warning',
                                  'other_typed_error', 'non_api_terminal'])
def test_host_uses_only_this_turns_rejected_rate_for_a_missing_api_cause(tmp_path, scope):
    async def scenario():
        host, session, clock = await setup(tmp_path)
        try:
            mid = await held(session)
            frame(session, {'type': 'system', 'subtype': 'init', 'model': 'claude-haiku-5-5'})
            frame(session, {'type': 'rate_limit_event', 'rate_limit_info': {
                'status': 'allowed_warning' if scope == 'allowed_warning' else 'rejected',
                'resetsAt': clock[0] + 120}})
            if scope == 'earlier_turn':
                frame(session, {'type': 'system', 'subtype': 'init', 'model': 'claude-haiku-5-5'})
            if scope == 'earlier_generation':
                session.update(last_rate_limit_generation=0)
            frame(session, {'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success', 'is_error': True,
                            'terminal_reason': 'model_error' if scope == 'non_api_terminal' else 'api_error',
                            **({'api_error': 'future_failure'} if scope == 'other_typed_error' else {}),
                            'user_message_uuid': mid, 'result': 'Unrelated failure wording.'})
            receipt = host.store.get('receipts', session.sid, mid)
            assert receipt['results'][-1]['handler'] == ('wait_continue_once' if scope == 'current' else 'escalate')
            recoveries = host.store.records('recoveries')
            assert len(recoveries) == int(scope == 'current')
            if recoveries:
                assert recoveries[0]['due_at'] == clock[0] + 120
        finally:
            await cleanup(host)
    asyncio.run(scenario())
