#!/usr/bin/env python3
"""Switch a mapped ChatGPT account, or read catalogs and passive login evidence without probing."""
import argparse
from datetime import datetime
import json
import signal

import chatgpt_accounts as accounts
from chatgpt_readiness import ChatGptReadiness, CATALOG_TIMEOUT, PROBE_TIMEOUT, positive_seconds


def cached_quota(account):
    """Cheap historical figures only: no quota HTTP request, token read or renewal on the switch path."""
    try:
        saved = json.loads(account.cache_path.read_text(encoding="utf-8"))
        if saved.get("cache_tag") != account.cache_tag:
            return ""
        windows = [f"{w['label']} {w['percent']:g}% used" for w in saved["windows"]
                   if isinstance(w.get("percent"), (int, float))]
        observed = datetime.fromtimestamp(saved["observed_at"]).astimezone().strftime("%Y-%m-%d %H:%M %Z")
        return f" Cached quota ({observed}, historical): {', '.join(windows)}." if windows else ""
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return ""


def use_account(account, *, directory="/tmp", timeout=CATALOG_TIMEOUT, probe_timeout=PROBE_TIMEOUT,
                expected_active_id=None):
    """Run the existing activation/proof/rollback engine in process for CLI and registry callers."""
    if not account.credential_id:
        raise accounts.RegistryError(f"{account.label} has no mapped opencode_credential_id")
    checker = ChatGptReadiness(directory=directory, timeout=timeout, probe_timeout=probe_timeout)
    return checker.use(account.credential_id, label=account.label, expected_active_id=expected_active_id)


# @beacon[
#   id=opc@chatgpt_accounts_main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Keeps the shared switch proof and catalog-only status verdict. Adds passive login observations to status JSON without changing list, use, text status or exit behavior.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="verb", required=True)
    use = sub.add_parser("use", help="activate, wait, exact-model probe; restore previous login on failure")
    use.add_argument("label", metavar="LABEL", help="label in chatgpt-accounts.json")
    sub.add_parser("list", help="public saved accounts and configured quota bindings").add_argument("--json", action="store_true")
    status = sub.add_parser("status", help="read-only available-catalog check of the current login; no model turn")
    for command in (use, status):
        command.add_argument("--timeout", type=positive_seconds, default=CATALOG_TIMEOUT,
                             help="seconds per catalog settlement pass (default: 30)")
        command.add_argument("--directory", default="/tmp", help="probe Location (default: /tmp)")
        command.add_argument("--json", action="store_true")
    use.add_argument("--probe-timeout", type=positive_seconds, default=PROBE_TIMEOUT,
                     help="seconds for each exact-model probe (default: 180; rollback has its own budget)")
    args = parser.parse_args(argv)
    indent = 2
    try:
        if args.verb == "list":
            result = accounts.list_accounts()
            print(json.dumps(result, indent=2))
            return 0 if result["active"]["known"] else 1
        if args.verb == "use":
            account = accounts.account_for_label(args.label)
            result = use_account(account, directory=args.directory, timeout=args.timeout,
                                 probe_timeout=getattr(args, "probe_timeout", PROBE_TIMEOUT))
            if result["ok"]:
                result["detail"] += cached_quota(account)
        else:
            checker = ChatGptReadiness(directory=args.directory, timeout=args.timeout)
            result = checker.check()
            active, proof = result["active"], result["proof"]
            label = checker._label(active["credential_id"], active["credential_label"])
            result["detail"] = f"{label}: catalog ready in {len(proof['locations'])} observed Locations; login not probed (read-only; no switch)."
    except KeyboardInterrupt:
        detail = "ChatGPT check interrupted"
        print(json.dumps({"ok": False, "detail": detail}) if args.json else detail)
        return 1
    except Exception as error:
        # Only our errors' text is publishable; native errors may carry request bodies.
        from chatgpt_readiness import ReadinessError
        detail = str(error) if isinstance(error, (ReadinessError, accounts.RegistryError)) else (
            "ChatGPT check failed (" + accounts._error_name(error) + ")")
        result = {"ok": False, "detail": detail}
        indent = None
    if args.verb == "status" and args.json:
        try:
            result["login_evidence"] = accounts.login_evidence()
        except KeyboardInterrupt:
            result = {"ok": False, "detail": "ChatGPT check interrupted"}
            indent = None
    print(json.dumps(result, indent=indent) if args.json else result["detail"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
