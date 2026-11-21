"""The usage ledger's narrow projection of passive ChatGPT login observations."""
from __future__ import annotations

import json
import re

BUILD_KEY = "chatgpt-login-evidence-v1"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS chatgpt_login_observations (
         call_id TEXT PRIMARY KEY, credential_id TEXT, category TEXT NOT NULL,
         observed_at REAL NOT NULL, model TEXT)""",
    """CREATE INDEX IF NOT EXISTS chatgpt_login_latest
         ON chatgpt_login_observations(category, credential_id, observed_at DESC, call_id DESC)""",
)
FAILURE_CATEGORIES = (
    "authorization_without_http", "grant_rejected", "authentication_rejected", "entitlement_rejected",
    "http_401", "http_403", "quota", "cancelled", "transport",
)
UNSCOPED_AUTH_CATEGORY = "authorization_provider_unknown"
CREDENTIAL_ID = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
# Only configured or known ChatGPT model names may cross the status boundary, not arbitrary provider text.
PUBLIC_MODELS = frozenset({
    "gpt-5.5", "gpt-5.5-fast", "gpt-5.6-luna", "gpt-5.6-luna-fast", "gpt-5.6-sol", "gpt-5.6-sol-fast",
    "gpt-5.6-terra", "gpt-5.6-terra-fast", "gpt-6-astra", "gpt-6-astra-fast", "gpt-6-luna", "gpt-6-luna-fast",
    "gpt-6-sol", "gpt-6-sol-fast", "gpt-6.1-sol", "gpt-6.1-sol-fast", "gpt-6.1-terra", "gpt-6.1-terra-fast",
    "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.2-sol-fast",
})


def _failure_category(error):
    if not isinstance(error, dict):
        return None
    kind, status = error.get("type"), error.get("status")
    if kind == "aborted":
        return "cancelled"
    if kind in ("provider.transport", "provider.timeout"):
        return "transport"
    response = error.get("response")
    body = response.get("body") if isinstance(response, dict) else None
    try:
        envelope = json.loads(body) if isinstance(body, str) else None
    except (ValueError, RecursionError):
        envelope = None
    item = envelope.get("error", envelope) if isinstance(envelope, dict) else None
    code = item.get("code") if isinstance(item, dict) else item
    if kind in ("provider.chatgpt-limit", "provider.rate-limit", "provider.quota") or status in (402, 429) or code in (
        "subscription_sharing_usage_limit_exceeded", "subscription_sharing_workplace_individual_usage_limit_exceeded",
    ):
        return "quota"
    if code == "invalid_grant":
        return "grant_rejected"
    if code in ("subscription_sharing_invalid_user", "chatpass_v2_scope_not_authorized",
                "chatpass_v2_invalid_authorization_context", "invalid_api_key"):
        return "authentication_rejected"
    if code == "subscription_sharing_user_not_eligible":
        return "entitlement_rejected"
    if status == 401:
        return "http_401"
    if status == 403:
        return "http_403"
    if kind == "provider.auth" and status is None:
        # This is the shape of Integration.AuthorizationError, including refresh, but also of
        # some provider auth errors. The persisted envelope does not retain their exact origin.
        return "authorization_without_http"
    return None


def _record(db, call_id, credential_id, category, at, model):
    db.execute("""INSERT INTO chatgpt_login_observations VALUES (?,?,?,?,?)
        ON CONFLICT(call_id) DO UPDATE SET credential_id=excluded.credential_id, category=excluded.category,
        observed_at=excluded.observed_at, model=excluded.model
        WHERE chatgpt_login_observations.observed_at <= excluded.observed_at
        AND (chatgpt_login_observations.credential_id IS NOT excluded.credential_id
             OR chatgpt_login_observations.category IS NOT excluded.category
             OR chatgpt_login_observations.observed_at IS NOT excluded.observed_at
             OR chatgpt_login_observations.model IS NOT excluded.model)""",
               (call_id, credential_id, category, at, model if model in PUBLIC_MODELS else None))


def record_native_login_failure(db, call, error, completed):
    """Use the native failure clock, not the build clock or a refusal's nearby proxy timestamp."""
    if call["provider"] == "openai" and error and type(completed) in (int, float):
        category = _failure_category(error)
        if category and call["timestamp"] <= completed / 1000:
            _record(db, call["id"], None, category, completed / 1000, call["model"])


def record_unscoped_authorizations(db, source, low, until):
    """Refresh can fail before a step exists. The native idle row has no model or credential."""
    for event_id, at in source.execute("""SELECT id, time_created FROM session_message
        WHERE time_created>=? AND time_created<? AND type='idle'
        AND json_extract(data,'$.outcome')='failed' AND json_extract(data,'$.error.type')='provider.auth'
        AND json_extract(data,'$.error.status') IS NULL""", (int(low * 1000), int(until * 1000))):
        _record(db, "opencode:" + event_id, None, UNSCOPED_AUTH_CATEGORY, at / 1000, None)


# @beacon[
#   id=usage-db-login@record_sampled_login_success,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Projects a completed native GPT step only when the billing window has one usable OAuth connection sample and no observed overlap. This is qualified success and never request ownership.,
# ]
def record_sampled_login_success(db, call, window, overlaps):
    """Reevaluate a success when an ambiguous attempt or delayed billing line surfaces."""
    at = call["timestamp"] + call["duration_ms"] / 1000
    if not call["timestamp"] <= at or call["model"] not in PUBLIC_MODELS:
        return
    # Exact duplicate hook facts are not independent attempts. Keep invalid or conflicting
    # attempts in the window so they cannot silently promote the last usable sample.
    samples = {tuple(row.get(key) if isinstance(row.get(key), (str, int)) else None
                     for key in ("schema", "observed_at_ms", "pid", "provider", "model", "kind",
                                 "connection", "method", "credential_id")) for row in window}
    if len(samples) == 1 and not overlaps:
        schema, sampled, _, provider, model_ref, kind, connection, method, credential = next(iter(samples))
        expected = f"openai/{call['model']}"
        if (schema == 1 and provider == "openai" and isinstance(model_ref, str)
                and model_ref.split("#", 1)[0] == expected and kind == "primary"
                and connection == "credential" and method == "oauth"
                and isinstance(credential, str) and CREDENTIAL_ID.fullmatch(credential)
                and 0 <= round(call["timestamp"] * 1000) - sampled <= 5000):
            _record(db, call["id"], credential, "success", at, call["model"])
            return
    if samples or overlaps:
        # A contradiction can invalidate a provisional success; an absent log alone does not erase history.
        db.execute("""DELETE FROM chatgpt_login_observations
                      WHERE call_id=? AND category='success' AND observed_at<=?""", (call["id"], at))
