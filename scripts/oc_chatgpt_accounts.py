#!/usr/bin/env python3
"""Switch a mapped ChatGPT account (R18 3-step act, no verification turn) or inspect live status."""
from __future__ import annotations

import argparse
import json
import signal
import urllib.error
import urllib.parse
from typing import Any, Callable

import chatgpt_accounts as accounts

SWITCH_LIMITS = {
    "preflight": "observational_only_no_engine_cas",
    "concurrency": "last_writer_wins",
    "lost_reply": "not_known_no_auto_retry_no_rollback",
    "verification": "switched_not_verified_next_real_turn_proves_it",
}


def _http_status(error: BaseException) -> int | None:
    if isinstance(error, urllib.error.HTTPError):
        return int(error.code)
    status = getattr(error, "status", None)
    if isinstance(status, int) and not isinstance(status, bool) and status >= 400:
        return status
    return None


def _activate_post(route: str) -> Any:
    import oc_client

    return oc_client.oc_call("POST", route)


# @beacon[
#   id=oc-chatgpt-accounts@use_account,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=R18 3-step ChatGPT account switch with NO verification turn ([ap:95BZJ7]): (1) observational GET /api/integration preflight refusing conflict with zero POST when expected_active_id mismatches, (2) POST /api/credential/<id>/activate reporting lost replies as not_known with zero auto-retry/rollback, and (3) live GET /api/integration readback never assumed from activation, returning phase='switched' and verification='switched_not_verified'.,
# ]
def use_account(
    account: accounts.Account,
    expected_active_id: str | None = None,
    model: str | None = None,
    *,
    get: Callable[..., Any] | None = None,
    post: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Activate `account.credential_id` in OpenCode in three steps without a verification turn.

    1. Observational preflight via live ``GET /api/integration`` (NOT engine CAS; last writer wins).
    2. Native ``POST /api/credential/<url-encoded id>/activate`` (zero auto-retry, zero rollback).
    3. Immediate live ``GET /api/integration`` readback (never assumed from the POST).
    """
    del model  # R18 verification turn explicitly removed under Manager-Session-422 [ap:95BZJ7]
    if not account.credential_id:
        raise accounts.RegistryError(f"{account.label} has no mapped opencode_credential_id")

    before = accounts.opencode_active(get)
    base = {
        "restored": False,
        "fromCredentialId": before.get("credential_id"),
        "label": account.label,
        "active_before": before,
        "verification": "switched_not_verified",
        "limits": dict(SWITCH_LIMITS),
    }

    # Step 1: observational preflight (refuse with ZERO POST on mismatch or unknown active when expected_active_id set)
    if expected_active_id is not None:
        if not before.get("known"):
            return {
                **base,
                "ok": False,
                "phase": "not_known",
                "attempted": False,
                "nativeProblem": before.get("detail"),
                "detail": (
                    f"observational preflight could not read live active OpenAI credential "
                    f"({before.get('detail')}); zero POST sent"
                ),
                "active_after": None,
                "activation": None,
            }
        if before.get("credential_id") != expected_active_id and before.get("credential_id") != account.credential_id:
            return {
                **base,
                "ok": False,
                "phase": "conflict",
                "attempted": False,
                "nativeProblem": None,
                "detail": (
                    f"observational preflight conflict: expected active credential {expected_active_id}, "
                    f"live GET /api/integration reports {before.get('credential_id')}; zero POST sent "
                    "(preflight is observational only, not engine CAS)"
                ),
                "active_after": None,
                "activation": None,
            }

    if before.get("known") and before.get("credential_id") == account.credential_id:
        return {
            **base,
            "ok": True,
            "phase": "unchanged",
            "attempted": False,
            "nativeProblem": None,
            "detail": (
                f"{account.label} ({account.credential_id}) is already active in live GET /api/integration; "
                "switched, not verified (next real turn proves the saved login)"
            ),
            "active_after": before,
            "activation": None,
        }

    # Step 2: activation POST (zero auto-retry, zero rollback)
    route = "/api/credential/" + urllib.parse.quote(account.credential_id, safe="") + "/activate"
    poster = post or _activate_post
    try:
        poster(route)
    except Exception as exc:  # noqa: BLE001 - report explicit HTTP refusal vs lost-reply not_known without secrets
        status = _http_status(exc)
        if status is not None:
            return {
                **base,
                "ok": False,
                "phase": "failed",
                "attempted": True,
                "nativeProblem": f"HTTP {status}",
                "detail": (
                    f"OpenCode refused activation of {account.label} ({account.credential_id}) with HTTP {status}; "
                    "zero auto-retry and zero rollback"
                ),
                "active_after": None,
                "activation": {"ok": False, "route": route, "http_status": status},
            }
        err_name = accounts._error_name(exc)
        return {
            **base,
            "ok": False,
            "phase": "not_known",
            "attempted": True,
            "nativeProblem": err_name,
            "detail": (
                f"activation reply lost or transport failed ({err_name}) for {account.label}; "
                "outcome is not known — inspect `oc.sh chatgpt_accounts status` "
                "(zero auto-retry and zero rollback)"
            ),
            "active_after": None,
            "activation": {"ok": None, "route": route, "error": err_name},
        }

    activation = {"ok": True, "route": route}

    # Step 3: immediate live GET /api/integration readback (never assumed from POST)
    after = accounts.opencode_active(get)
    if after.get("known") and after.get("credential_id") == account.credential_id:
        return {
            **base,
            "ok": True,
            "phase": "switched",
            "attempted": True,
            "nativeProblem": None,
            "detail": (
                f"switched to {account.label} ({account.credential_id}) per live GET /api/integration "
                "(switched, not verified; next real turn proves the saved login; "
                "preflight is observational only and last writer wins)"
            ),
            "active_after": after,
            "activation": activation,
        }
    if not after.get("known"):
        return {
            **base,
            "ok": False,
            "phase": "not_known",
            "attempted": True,
            "nativeProblem": after.get("detail"),
            "detail": (
                f"activation POST returned for {account.label}, but live GET /api/integration readback "
                f"is not known ({after.get('detail')}); zero auto-retry and zero rollback"
            ),
            "active_after": after,
            "activation": activation,
        }
    return {
        **base,
        "ok": False,
        "phase": "failed",
        "attempted": True,
        "nativeProblem": f"live active credential is {after.get('credential_id')}",
        "detail": (
            f"activation POST returned for {account.label} ({account.credential_id}), but live "
            f"GET /api/integration reports {after.get('credential_id')} (last writer wins; "
            "zero auto-retry and zero rollback)"
        ),
        "active_after": after,
        "activation": activation,
    }


def _status_payload(path: str | None = None, *, get=None, store=None, room=None) -> dict[str, Any]:
    inventory = accounts.account_inventory(path=path, get=get)
    evidence = accounts.login_evidence(path=path, get=get, store=store, room=room)
    active = inventory["active"]
    ok = bool(active.get("known")) and inventory.get("mapping") == "configured"
    if active.get("known"):
        label = next(
            (r["quota"]["label"] for r in inventory["accounts"] if r.get("active") and r["quota"].get("label")),
            None,
        )
        who = f"{label} ({active['credential_id']})" if label else f"{active['credential_label']} ({active['credential_id']})"
        detail = f"active OpenAI credential in live GET /api/integration: {who}; login not probed (read-only)."
    else:
        detail = f"active OpenAI credential not_known: {active.get('detail')}"
    return {
        "ok": ok,
        "detail": detail,
        "active": active,
        "inventory": inventory,
        "login_evidence": evidence,
    }


# @beacon[
#   id=opc@chatgpt_accounts_main,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=CLI entry point for oc.sh chatgpt_accounts list|status|use: live GET /api/integration listing, R11 login_evidence status with zero probe or cached quota, and R18 3-step use_account with optional --expected-active and zero timeouts.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="verb", required=True)
    use = sub.add_parser("use", help="activate saved credential in OpenCode and confirm via live GET /api/integration")
    use.add_argument("label", metavar="LABEL", help="label in chatgpt-accounts.json")
    use.add_argument("--expected-active", default=None, help="observational preflight expected active credential ID")
    use.add_argument("--model", default=None, help="optional model context (no verification turn is sent)")
    use.add_argument("--json", action="store_true")
    sub.add_parser("list", help="configured accounts and live OpenCode active selection").add_argument(
        "--json", action="store_true"
    )
    sub.add_parser("status", help="read-only live OpenCode selection and R11 login evidence").add_argument(
        "--json", action="store_true"
    )
    args = parser.parse_args(argv)
    indent: int | None = 2
    try:
        if args.verb == "list":
            result = accounts.list_accounts()
            print(json.dumps(result, indent=2))
            return 0 if result["active"]["known"] else 1
        if args.verb == "use":
            account = accounts.account_for_label(args.label)
            result = use_account(account, expected_active_id=args.expected_active, model=args.model)
        else:
            result = _status_payload()
    except KeyboardInterrupt:
        detail = "ChatGPT check interrupted"
        print(json.dumps({"ok": False, "detail": detail}) if args.json else detail)
        return 1
    except Exception as error:  # noqa: BLE001 - expose RegistryError text or exception type only, never secrets
        detail = (
            str(error)
            if isinstance(error, accounts.RegistryError)
            else f"ChatGPT check failed ({accounts._error_name(error)})"
        )
        result = {"ok": False, "detail": detail}
        indent = None
    print(json.dumps(result, indent=indent) if args.json else result["detail"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    def interrupted(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
