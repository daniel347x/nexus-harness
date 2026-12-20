"""Canonical Claude host error codes, envelope builder, and shared wire decoder (Contract C §1, [ap:S1WYLR])."""

import logging

logger = logging.getLogger(__name__)

OPERATION_FAILED = 'operation_failed'
EXECUTION_NOT_FOUND = 'execution_not_found'
UNKNOWN_METHOD = 'unknown_method'
QUESTIONS_NOT_READY = 'questions_not_ready'
QUESTION_REFUSED = 'question_refused'
INVALID_LIST_CURSOR = 'invalid_list_cursor'
TRANSITION_IN_PROGRESS = 'transition_in_progress'
EXECUTION_EXISTS = 'execution_exists'
FORK_UNAVAILABLE = 'fork_unavailable'
ADMISSION_MISSING = 'admission_missing'
SEAT_CAP = 'seat_cap'
SOCKET_BUSY = 'socket_busy'
READER_UNAVAILABLE = 'reader_unavailable'
SEND_BUSY = 'send_busy'
OWN_TURN_BUSY = 'own_turn_busy'
INPUT_PENDING = 'input_pending'
RETRY_ACTIVE = 'retry_active'
RECOVERY_ACTIVE = 'recovery_active'
CONTROL_BUSY = 'control_busy'
NATIVE_NOT_READY = 'native_not_ready'
REPLY_CHANNEL_CLOSED = 'reply_channel_closed'
SETTINGS_PENDING = 'settings_pending'
DURABILITY_UNAVAILABLE = 'durability_unavailable'
NATIVE_LOGIN_MISSING = 'native_login_missing'
ACCESS_LAPSED = 'access_lapsed'
LOGIN_GRANT_EXPIRED = 'login_grant_expired'
EVENT_NOT_RETAINED = 'event_not_retained'
RAW_UNAVAILABLE = 'raw_unavailable'
UNFILTERED_LIST = 'unfiltered_list'
LIMIT_TOO_LARGE = 'limit_too_large'
ORDER_PENDING = 'order_pending'
# P2 rev 2.5 (§4.8.2, §5.2): Neon account-bound generations, start gate and quota-switch refusals.
NEON_GATE_CLOSED = 'neon_gate_closed'
LOGIN_CHANGED = 'login_changed'
ACCOUNT_UNKNOWN = 'account_unknown'
ACCOUNT_MISMATCH = 'account_mismatch'
NOT_QUIET = 'not_quiet'
ACCOUNT_NOT_EXPECTED = 'account_not_expected'
VALIDATION_REQUIRED = 'validation_required'
QUOTA_UNREAD = 'quota_unread'
FORGOTTEN = 'forgotten'  # a resume, load or fork of a forgotten execution's tombstone (P4 rev 2.8 §6.1 N1.2)
OPERATOR_FORCE_CLOSED = 'operator_force_closed'  # a resume, load or fork of an execution the operator force-closed; explicit reopen required
INVALID_REQUEST = 'invalid_request'  # a first packet whose shape cannot be a request (e.g. 'method' is not a string)

BUSY_CODES = frozenset((
    SEND_BUSY,
    OWN_TURN_BUSY,
    INPUT_PENDING,
    RETRY_ACTIVE,
    RECOVERY_ACTIVE,
    CONTROL_BUSY,
))

INPUT_PREADMISSION_CODES = frozenset((
    OWN_TURN_BUSY,
    NATIVE_NOT_READY,
    REPLY_CHANNEL_CLOSED,
    RETRY_ACTIVE,
    DURABILITY_UNAVAILABLE,
    SETTINGS_PENDING,
))


def error_object(code, message='', extra=None):
    """Build the canonical Contract C error object: ``{code, message, extra}``."""
    return {
        'code': code if isinstance(code, str) and code else OPERATION_FAILED,
        'message': message if isinstance(message, str) else str(message),
        'extra': dict(extra) if isinstance(extra, dict) else {},
    }


def coded(error, code, extra=None):
    """Attach a semantic code and optional extra dict to an existing exception without changing its class."""
    extra_dict = dict(extra) if isinstance(extra, dict) else {}
    error.code = code
    error.extra = extra_dict
    error.error = error_object(code, str(error), extra_dict)
    return error


def error_code(error):
    """Return the semantic snake_case code carried by ``error``, or None when uncoded."""
    obj = getattr(error, 'error', None)
    if isinstance(obj, dict):
        code = obj.get('code')
        if isinstance(code, str) and code:
            return code
    code = getattr(error, 'code', None)
    if isinstance(code, str) and code:
        return code
    return None


def error_extra(error):
    """Return the structured extra dict carried by ``error`` (empty dict when absent)."""
    obj = getattr(error, 'error', None)
    if isinstance(obj, dict) and isinstance(obj.get('extra'), dict):
        return obj['extra']
    extra = getattr(error, 'extra', None)
    if isinstance(extra, dict):
        return extra
    return {}


def error_dict(error):
    """Return the canonical error object for ``error`` when it carries a semantic code, else None."""
    obj = getattr(error, 'error', None)
    if isinstance(obj, dict) and isinstance(obj.get('code'), str) and obj['code']:
        return error_object(obj['code'], obj.get('message', ''), obj.get('extra'))
    code = getattr(error, 'code', None)
    if isinstance(code, str) and code:
        return error_object(code, str(error), error_extra(error))
    return None


# @beacon[
#   id=opc@failure_envelope,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=Builds the Claude host's wire failure envelope (Contract C §1, amended [ap:S1WYLR]): keeps legacy error type name and top-level message for running old callers while adding semantic code and optional extra from the exception itself, never classifying prose; non-public exceptions stay generic operation_failed on the wire and are logged with their full traceback.,
# ]
def failure_envelope(error):
    """Build the host/Reader failure reply from an exception's attached code (never by parsing its message)."""
    public = isinstance(error, (ValueError, RuntimeError))
    if not public:
        # The wire reply hides the cause; the journal must not.
        logger.error('hidden behind operation_failed: %s: %s', type(error).__name__, error,
                     exc_info=(type(error), error, error.__traceback__))
    message = str(error) if public else 'infrastructure failure; inspect state/private records'
    code = (error_code(error) if public else None) or OPERATION_FAILED
    extra = error_extra(error) if public else {}
    reply = {'ok': False, 'error': type(error).__name__, 'message': message, 'code': code}
    if extra:
        reply['extra'] = dict(extra)
    return reply


def is_reader_unavailable_reply(response):
    """True only for a well-formed ReaderUnavailable refusal (exact legacy 3-key, canonical dict error, or
    additive code); never generalizes malformed replies into Reader unavailability."""
    if not isinstance(response, dict) or response.get('ok') is not False:
        return False
    err = response.get('error')
    if isinstance(err, dict):
        return (set(response) <= {'ok', 'error'}
                and set(err) <= {'code', 'message', 'extra'}
                and err.get('code') == READER_UNAVAILABLE
                and isinstance(err.get('message', ''), str)
                and ('extra' not in err or err['extra'] is None or isinstance(err['extra'], dict)))
    if not isinstance(err, str):
        return False
    if err == 'ReaderUnavailable' and set(response) <= {'ok', 'error', 'message'}:
        return isinstance(response.get('message', ''), str)
    return (response.get('code') == READER_UNAVAILABLE
            and set(response) <= {'ok', 'error', 'message', 'code', 'extra'}
            and isinstance(response.get('message', ''), str)
            and ('extra' not in response or response['extra'] is None or isinstance(response['extra'], dict)))


# @beacon[
#   id=opc@decode_error,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=Single wire error decoder shared by client.unpack, PaneHostClient and oc_tripwire (Contract C §1, [ap:S1WYLR]): normalises canonical dict error, additive code/extra, and exact legacy ReaderUnavailable into (error_object, legacy_type); uncoded legacy strings become operation_failed; malformed envelopes return None.,
# ]
def decode_error(response):
    """Decode a failed host reply ``{'ok': False, ...}`` → ``(error_object, legacy_type_or_None)``, or None if invalid."""
    if not isinstance(response, dict) or response.get('ok') is not False:
        return None
    err = response.get('error')
    if isinstance(err, dict):
        code = err.get('code')
        if not isinstance(code, str) or not code:
            return None
        msg = err.get('message', '')
        if msg is None:
            msg = ''
        if not isinstance(msg, str):
            return None
        extra = err.get('extra')
        if extra is not None and not isinstance(extra, dict):
            return None
        if code == READER_UNAVAILABLE and not is_reader_unavailable_reply(response):
            return None
        return error_object(code, msg, extra), None
    if not isinstance(err, str):
        return None
    if is_reader_unavailable_reply(response):
        msg = response.get('message') or 'the read process is not running'
        return error_object(READER_UNAVAILABLE, msg, response.get('extra')), err
    if 'code' in response:
        code = response['code']
        if not isinstance(code, str) or not code:
            return None
    else:
        code = OPERATION_FAILED
    extra = response.get('extra')
    if extra is not None and not isinstance(extra, dict):
        return None
    raw_msg = response.get('message')
    if raw_msg is not None and not isinstance(raw_msg, str):
        return None
    if code == READER_UNAVAILABLE:
        return None  # malformed reader_unavailable envelope is never generalized into ReaderUnavailable
    return error_object(code, '' if raw_msg is None else raw_msg, extra), err
