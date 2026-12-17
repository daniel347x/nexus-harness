#!/usr/bin/env python3
"""Enroll, inspect, renew, or select Claude Max logins on the one store (F1 §3.8)."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import sys
from typing import Any
import warnings

from claude_headless import accounts
from engine.room import Room
from engine.store import Store
from oc_backend import SeatError, connect


# @beacon[
#   id=opc@claude_accounts_use,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=oc.sh claude_accounts use LABEL selects the new-work Claude login strictly through the live Claude host use_account verb (with wait=True and I-3 caller env); zero fallback or direct selector file write.,
# ]
def use(label: str, *, expected_version: int | None = None, client: Any = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Select a Claude login for new work through the live Claude host (`Host.use_account`)."""
    host = connect(require_seats=False, wait=True) if client is None else client
    params: dict[str, Any] = {"label": label, "env": dict(os.environ) if env is None else dict(env)}
    if expected_version is not None:
        params["expected_version"] = expected_version
    return host.call("use_account", **params)


# @beacon[
#   id=opc@claude_accounts_status,
#   slice_labels=opc-provider-billing,opc-claude-seats,
#   kind=ast,
#   comment=Read Claude login selection, interactive sign-in timestamps, 4-state login watch health, and open sessions by login strictly through Room plus the enrollment registry (zero SeatError swallows, zero annual credentials, zero host RPC fallback).,
# ]
def status(*, store: Store | None = None, registry_file: str | Path | None = None) -> dict[str, Any]:
    """Read enrolled accounts, `Room.login_selection()`, `Room.login_signins()`, and `Room.login_watch_health()`."""
    owned = False
    target_store = store
    if target_store is None:
        target_store = Store.open()
        owned = True
    try:
        room = Room(target_store)
        sel_ans = room.login_selection()
        if not sel_ans.get("ok"):
            raise RuntimeError(f"Room.login_selection failed: {sel_ans.get('code')}: {sel_ans.get('message')}")
        signins_ans = room.login_signins()
        if not signins_ans.get("ok"):
            raise RuntimeError(f"Room.login_signins failed: {signins_ans.get('code')}: {signins_ans.get('message')}")
        watch_ans = room.login_watch_health()
        if not watch_ans.get("ok"):
            raise RuntimeError(f"Room.login_watch_health failed: {watch_ans.get('code')}: {watch_ans.get('message')}")
    finally:
        if owned:
            target_store.close()

    registry_error: str | None = None
    enrolled: list[dict[str, Any]] = []
    try:
        reg = accounts.read_registry(registry_file)
        enrolled = accounts.enrolled_entries(reg)
    except (OSError, ValueError) as exc:
        registry_error = str(exc)

    signins_by_label = {row["label"]: row for row in (signins_ans.get("items") or [])}
    watch_data = watch_ans.get("data") or {}
    health_by_label = {row["label"]: row for row in (watch_data.get("accounts") or [])}

    merged: list[dict[str, Any]] = []
    for entry in enrolled:
        lbl = entry["label"]
        merged.append(
            {
                "label": lbl,
                "email": entry["email"],
                "identity": entry["identity"],
                "config_dir": entry["config_dir"],
                "scope": entry["scope"],
                "signin": signins_by_label.get(lbl),
                "watch": health_by_label.get(lbl),
            }
        )

    selection = sel_ans.get("data")
    return {
        "selection": selection,
        "default_for_new_work": selection,
        "enrollment_status": watch_data.get("enrollment_status", "not_recorded"),
        "watch_checked_at": watch_data.get("checked_at"),
        "watch_detail": watch_data.get("detail"),
        "registry_error": registry_error,
        "accounts": merged,
    }


def _paste_code(url: str) -> str:
    print(f"Open this link in the browser signed into the intended Claude account:\n{url}", flush=True)
    prompt = "Paste the code#state here and press Enter: "
    if sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                return getpass.getpass(prompt)
            except getpass.GetPassWarning:
                raise ValueError("This terminal could not hide the paste; run the command in a WSL terminal.") from None
    print(prompt, end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().rstrip("\r\n")


def format_status(result: dict[str, Any]) -> str:
    """Compact human/agent status table; full objects remain under --json."""
    sel = result.get("selection")
    sel_label = sel.get("label") if isinstance(sel, dict) else "none (not selected)"
    ver = f" (v{sel['version']})" if isinstance(sel, dict) and sel.get("version") is not None else ""
    lines = [
        f"Claude accounts · selected: {sel_label}{ver} · watch registry: {result.get('enrollment_status', 'not_recorded')}"
    ]
    if result.get("registry_error"):
        lines.append(f"  ⚠️ enrollment registry unreadable: {result['registry_error']}")
    if result.get("watch_detail"):
        lines.append(f"  ⚠️ watch detail: {result['watch_detail']}")
    rows = result.get("accounts") or []
    if not rows:
        lines.append("  (no enrolled accounts)")
        return "\n".join(lines)
    for row in rows:
        label = str(row.get("label") or "?")
        mark = "*" if isinstance(sel, dict) and label == sel.get("label") else " "
        email = row.get("email") or "—"
        watch = row.get("watch") or {}
        w_status = watch.get("status") or "not_recorded"
        exp = watch.get("login_expires_at") or "not known"
        signin = row.get("signin") or {}
        signed_at = signin.get("signed_in_at") or "untracked"
        lines.append(f"{mark} {label:<10} {email:<28} · watch={w_status} · expires={exp} · signed_in={signed_at}")
    return "\n".join(lines)


# @beacon[
#   id=opc@claude_accounts_main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=oc.sh claude_accounts enroll/list/status/login/use (setup-token and _expiry-notice deleted): reads Room login tables fail-closed, records interactive sign-ins into login_signins, and commits selection through live Host.use_account.,
# ]
def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="verb", required=True)
    enroll_p = sub.add_parser("enroll")
    enroll_p.add_argument("label", metavar="LABEL", help="lowercase letters, digits and hyphens")
    enroll_p.add_argument("--email", required=True)
    for name in ("list", "status"):
        sub.add_parser(name).add_argument("--json", action="store_true")
    login_p = sub.add_parser("login", help="renew this enrolled monthly login through the browser")
    login_p.add_argument("label", metavar="LABEL")
    choice_p = sub.add_parser("use", help="select this login for new work through the live Claude host")
    choice_p.add_argument("label", metavar="LABEL")
    choice_p.add_argument("--expected-version", type=int, default=None)
    choice_p.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.verb == "login":
            from claude_headless.login_flow import renew_login

            reading = renew_login(args.label, _paste_code)
            print(json.dumps(reading, indent=2))
            return 0
        if args.verb == "enroll":
            result = accounts.enroll(args.label, args.email)
            print(json.dumps(result, indent=2))
            return 0
        if args.verb == "use":
            result = use(args.label, expected_version=args.expected_version)
            print(json.dumps(result, indent=2))
            return 0
        result = status()
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(format_status(result))
        return 0
    except (ValueError, OSError, RuntimeError, SeatError) as error:
        if args.verb == "use" and getattr(args, "json", False):
            print(json.dumps({"action": "use_account", "error": str(error)}))
        else:
            print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if args.verb != "login":
            raise
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
