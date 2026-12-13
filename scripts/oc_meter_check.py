#!/usr/bin/env python3
"""Find model calls no configured subscription meter counts.

    oc.sh meter_check [--since 14d] [--json]   read only, including delivery status
    oc.sh meter_check --notify                report new or materially grown gaps to the Manager on duty

The existing usage-db build runs --notify after committing new calls and prices.
This is a coverage check, not a meter: it neither prices calls nor changes accounts.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing, redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

from usage_db_store import DEFAULT_DB

LOOKBACK = 14 * 86400
STATE = Path.home() / ".local/state/opencode-companion/meter-check.json"
# OpenCode appends a call's row when its step starts and writes its usage, finish and completion together when
# the step closes or fails (core/src/session/message-updater.ts). Until then the row has none of the three: a step
# still open at its source, streaming or running its tools, which the next build revisits. It is not yet an
# uncertainty. One open longer than OPEN_STEP_S has lost its process mid-step and counts again: a day sits well
# above the longest step on record (12.6 hours), and it only delays the notice for that rare abandoned step.
OPEN_STEP_S = 86400
OPEN_STEP = "(finish IS NULL AND error_code IS NULL AND duration_ms IS NULL AND timestamp>:open_since)"
UNPRICED = "api_proxy_usd IS NULL AND usage_known=1"
UNKNOWN_USAGE = "api_proxy_usd IS NULL AND COALESCE(usage_known,0)!=1 AND NOT " + OPEN_STEP
REASONS = {
    "unregistered_route": "no registry account covers this provider and model; subscription or cash use is unknown",
    "unregistered_account": "the recorded billing identity has no matching reader account in the current registry",
    "ambiguous_account": "the call has no billing identity and several reader accounts could cover it",
    "no_meter": "matching accounts are disabled or declare no usage meter",
    "missing_allowance": "no enabled ledger meter has this model or '*' in settings.limits",
    "missing_price": "usage is recorded but api_proxy_usd is null, so the ledger counts no dollars",
    "unknown_usage": "api_proxy_usd and usage are unknown; a failed call is not proof of a missing price or charge",
}


def _key(kind, account, provider, model, billing):
    return json.dumps([kind, account, provider, model, billing], separators=(",", ":"))


# @beacon[
#   id=oc-meter-check@check_coverage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compare observed provider model and billing identities with enabled registry reader and ledger coverage; real account meters need no call prices while ledger gaps distinguish missing allowances missing prices and unknown usage; a step still open at its source whose usage the next build brings is no finding. Read queries only and never infer a login from the active selector.,
# ]
def check_coverage(db, accounts, *, since, until, capabilities=None, aliases=None):
    """Check declared meter coverage, not meter freshness, correctness or unrecorded traffic.

    Ledger meters deliberately match providers, exactly as oc_usage_ledger._spend
    does today; they do not filter billing_account. Reader matches use saved labels
    or credential references. A singleton route with no billing identity is
    labelled as route coverage, not proof of a historical login. A call whose step
    is still open at its source has no usage yet and is neither gap nor finding.
    """
    import oc_subscriptions as subs
    aliases = aliases or {}
    specs = [(a, (capabilities or {}).get(a.id) or subs.ADAPTERS[a.provider].capabilities(a, None))
             for a in accounts]
    rows = db.execute(
        "SELECT provider, model, COALESCE(billing_account,''), COUNT(*), "
        "COALESCE(SUM(api_proxy_usd),0), MIN(timestamp), MAX(timestamp), "
        f"SUM({UNPRICED}), SUM({UNKNOWN_USAGE}), "
        f"MIN(CASE WHEN {UNPRICED} THEN timestamp END), MAX(CASE WHEN {UNPRICED} THEN timestamp END), "
        f"MIN(CASE WHEN {UNKNOWN_USAGE} THEN timestamp END), MAX(CASE WHEN {UNKNOWN_USAGE} THEN timestamp END) "
        "FROM calls WHERE timestamp>=:since AND timestamp<:until "
        "GROUP BY provider,model,COALESCE(billing_account,'')",
        {"since": since, "until": until, "open_since": until - OPEN_STEP_S}).fetchall()
    gaps = {}
    covered_calls = total = 0

    def add(kind, account, provider, model, billing, calls, usd, first, latest):
        key = _key(kind, account, provider, model, billing)
        entry = gaps.setdefault(key, {
            "key": key, "kind": kind, "account": account, "provider": provider, "model": model,
            "billing_account": billing, "calls": 0, "priced_usd": 0.0, "first_call": first,
            "latest_call": latest, "reason": REASONS[kind],
        })
        entry["calls"] += calls
        entry["priced_usd"] += usd
        entry["first_call"] = min(entry["first_call"], first)
        entry["latest_call"] = max(entry["latest_call"], latest)

    for provider, model, billed, count, usd, first, latest, unpriced, unknown, pf, pl, uf, ul in rows:
        total += count
        route = f"{provider or ''}/{model or ''}"
        candidates = [(a, c) for a, c in specs
                      if any(route.startswith(prefix) for prefix in c.get("model_families") or [])]
        ledgers = [(a, c) for a, c in candidates if a.provider == "ledger"]
        readers = [(a, c) for a, c in candidates if a.provider != "ledger"]
        matched = [(a, c) for a, c in readers
                   if billed in (a.id, a.label) or aliases.get((provider, billed)) == a.id
                   or any(r.get("id") == billed for r in a.credentials if billed)]
        # A provider-wide ledger already counts every call on its providers,
        # including old credential IDs and missing billing attribution.
        if not billed and len(readers) == 1:
            matched = readers
        if any(a.enabled and c.get("read_usage") and c.get("quota_kind") != "none" for a, c in matched):
            covered_calls += count
            continue
        metering = [(a, c) for a, c in ledgers if a.enabled and c.get("read_usage")]
        if metering:
            allowed = [a for a, _ in metering
                       if a.settings["limits"].get(model, a.settings["limits"].get("*"))]
            account = ",".join(sorted(a.id for a, _ in metering))
            if not allowed:
                add("missing_allowance", account, provider, model, None, count, usd, first, latest)
            else:
                covered_calls += count - unpriced - unknown
                account = ",".join(sorted(a.id for a in allowed))
            # Price and usage uncertainties remain visible even when an allowance
            # is also missing. They are independent repairs, not added spend.
            if unpriced:
                add("missing_price", account, provider, model, None, unpriced, 0, pf, pl)
            if unknown:
                add("unknown_usage", account, provider, model, None, unknown, 0, uf, ul)
            continue
        kind = ("no_meter" if matched or ledgers else "ambiguous_account" if not billed and readers
                else "unregistered_account" if readers else "unregistered_route")
        add(kind, ",".join(sorted(a.id for a, _ in matched or candidates)) or None,
            provider, model, billed, count, usd, first, latest)
    return {"schema": "meter-check/1", "since": since, "until": until, "calls": total,
            "covered_calls": covered_calls, "gaps": list(gaps.values()), "complete": True}


def _aliases(db, registry, since, until):
    """Reuse the billing hook's registry mapping for retained raw credential IDs."""
    import oc_subscriptions as subs
    result = {}
    for provider, billed in db.execute(
            "SELECT DISTINCT provider,billing_account FROM calls WHERE timestamp>=? AND timestamp<? "
            "AND billing_account LIKE 'cred_%'", (since, until)):
        result[provider, billed] = subs.billing_account(provider, billed, registry.path)
    return result


def inspect(db_path, *, since, until):
    """Load the existing registry and open only the independent usage ledger, read-only."""
    import oc_subscriptions as subs
    uri = Path(db_path).expanduser().resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        try:
            registry = subs.load()
            report = check_coverage(db, registry.accounts, since=since, until=until,
                                    aliases=_aliases(db, registry, since, until))
            report.update(registry_source=registry.source, registry_path=registry.path, notes=registry.warnings)
            if registry.warnings:
                report["complete"] = False
                report["gaps"].append({
                    "key": "registry_discovery", "kind": "registry_discovery", "account": None,
                    "provider": None, "model": None, "billing_account": None, "calls": 0, "priced_usd": 0,
                    "reason": "native account discovery is incomplete; inspect the registry notes",
                })
            return report
        except (subs.RegistryError, OSError, ValueError) as error:
            # Do not convert a broken registry to an empty, apparently valid set.
            # Exception messages can carry provider detail; the type suffices here.
            return {"schema": "meter-check/1", "since": since, "until": until, "calls": None,
                    "covered_calls": None, "complete": False, "gaps": [{
                        "key": "registry_unreadable", "kind": "registry_unreadable", "account": None,
                        "provider": None, "model": None, "billing_account": None, "calls": 0, "priced_usd": 0,
                        "reason": f"subscription coverage cannot be checked ({type(error).__name__})",
                    }]}


def state_path(db_path):
    path = Path(db_path).expanduser().resolve()
    default = Path(DEFAULT_DB).expanduser().resolve()
    if path == default:
        return STATE
    digest = hashlib.sha256(str(path).encode()).hexdigest()[:12]
    return STATE.with_name(f"meter-check-{digest}.json")


def read_state(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"reported": {}, "pending": None}


def write_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(state, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _growth(db, gap, since, until):
    where = ["provider IS :provider", "model IS :model", "timestamp>=:since", "timestamp<:until"]
    values = {"provider": gap.get("provider"), "model": gap.get("model"), "since": since, "until": until}
    if gap.get("billing_account") is not None:
        where.append("COALESCE(billing_account,'')=:billing")
        values["billing"] = gap["billing_account"]
    if gap["kind"] == "missing_price":
        where.append(UNPRICED)
    elif gap["kind"] == "unknown_usage":
        where.append(UNKNOWN_USAGE)   # the calls the check itself counts; a step still open grows nothing
        values["open_since"] = until - OPEN_STEP_S
    return db.execute("SELECT COUNT(*), COALESCE(SUM(api_proxy_usd),0) FROM calls WHERE " +
                      " AND ".join(where), values).fetchone()


def _remember(state, pending):
    for gap in pending["gaps"]:
        old = state["reported"].get(gap["key"], {})
        if old.get("through", 0) <= pending["until"]:
            state["reported"][gap["key"]] = {"through": pending["until"], "calls": gap["calls"],
                                            "priced_usd": gap["priced_usd"]}


def _acknowledge(state):
    pending = state["pending"]
    _remember(state, pending)
    pending["phase"] = "admitted"
    state["last_delivery"] = pending.get("receipt")
    state["last_notice"] = pending
    state["pending"] = None


def gap_line(gap):
    identity = gap.get("account") or "no account"
    route = f"{gap.get('provider') or '?'}/{gap.get('model') or '?'}"
    billed = f" · billing {gap['billing_account']}" if gap.get("billing_account") else ""
    return f"{identity} · {route}{billed} · {gap['calls']} calls · {gap['reason']}"


def notice_text(pending, path):
    """Fit the ordinary Manager message cap; retain every full finding in the outbox."""
    head = f"Subscription meter check: {len(pending['gaps'])} new or grown gaps or uncertainties.\n"
    tail = ("\nCounts overlap. Unknown usage or billing is not proof of an unmetered charge. "
            "This check never switches accounts or changes policy.\n"
            f"Every finding and the delivery receipt: {path}\nRead current coverage: oc.sh meter_check --json.")
    rows = sorted(pending["gaps"], key=lambda g: (g["kind"] in ("unknown_usage", "ambiguous_account"), g["key"]))
    shown = []
    for gap in rows:
        line = "- " + gap_line(gap)
        if len(head + "\n".join([*shown, line]) + tail) > 1400:
            break
        shown.append(line)
    extra = f"\n{len(rows) - len(shown)} more findings in the retained notice." if len(shown) < len(rows) else ""
    return head + "\n".join(shown) + extra + tail


def _mail_get(message_id=None, *, key=None):
    """Ask Room only; a missing pre-send key is absence, never a missing committed receipt."""
    from engine.room import Room
    room = Room.open()
    try:
        answer = room.mail_get(message_id, key=key)
    finally:
        room.store.close()
    error = answer.get("error") or {}
    if error:
        if key is not None and error.get("code") == "not_found":
            return None
        raise RuntimeError("mail_not_found" if error.get("code") == "not_found" else
                           f"Mail read failed: {error.get('code')}")
    if not answer.get("ok"):
        raise RuntimeError("Mail read failed")
    return answer["data"]


def _reconcile(dispatch):
    """Read the committed Mail obligation as delivered, in flight or terminally failed; never probe a backend."""
    if dispatch.get("backend") != "mail" or type(dispatch.get("mail_id")) is not int:
        raise ValueError("a Mail dispatch with an integer mail_id is required")
    message = _mail_get(dispatch["mail_id"])
    if message["state"] == "delivered":
        return "delivered", {**dispatch, "delivered_to": message.get("delivered_to"),
                             "native_message_id": message.get("native_message_id")}
    if message["state"] in ("pending", "delivering", "held", "uncertain"):
        return "in_flight", None
    if message["state"] in ("withdrawn", "returned"):
        return "failed", message.get("why") or message["state"]
    raise ValueError(f"unknown Mail state {message['state']!r}")


# @beacon[
#   id=oc-meter-check@deliver_notice,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Deliver a retained meter notice through the Manager or inbox using one persisted Mail key. Recover crash-between-commit-and-dispatch by read-only Room key lookup; acknowledge only delivered, retain in-flight obligations and rearm terminal failures without native probes or arrival callbacks.,
# ]
async def deliver_notice(path, state):
    """Retain the stable key before commit and reconcile actual Mail delivery, never enqueue as acknowledgement."""
    pending = state["pending"]
    pending.setdefault("attempt_seq", 1)
    pending.setdefault("mail_key", f"meter:{pending['since']}:{pending['until']}:{pending['attempt_seq']}")
    write_state(path, state)
    if pending["phase"] != "sending":
        prior = _mail_get(key=pending["mail_key"])
        if prior is not None:
            pending.update(phase="sending", dispatch={"backend": "mail", "mail_id": int(prior["id"]),
                           "message_id": f"M-{prior['id']}", "mail_key": pending["mail_key"]})
    if pending["phase"] == "sending":
        outcome, receipt = _reconcile(pending["dispatch"])
        if outcome == "delivered":
            pending["receipt"] = receipt
            _acknowledge(state)
        elif outcome == "failed":
            pending["phase"] = "waiting"
            pending["attempt_seq"] += 1
            pending["mail_key"] = f"meter:{pending['since']}:{pending['until']}:{pending['attempt_seq']}"
            pending.pop("dispatch", None)
        write_state(path, state)
        return
    import oc_managers
    import oc_steer
    from oc_archive_schedule import local_duty
    who = {"kind": "session", "label": "Subscription meter check"}
    directory = local_duty(await oc_managers.manager_state(who=who, env={}))
    args = oc_steer.build_parser().parse_args(["--manager", "--asks", "--file", "-"])
    args.automated_notice = True
    args.deliver_wait = 2
    args.mail_key = pending["mail_key"]

    def dispatch(info):
        if info.get("backend") != "mail" or type(info.get("mail_id")) is not int:
            raise ValueError("meter notice requires a Mail dispatch")
        pending.update(phase="sending", dispatch={**info, "mail_key": pending["mail_key"]})
        write_state(path, state)

    args.on_dispatch = dispatch
    code = await oc_steer.run_manager(args, notice_text(pending, path), args.manager, who=who, state=directory)
    if code:
        raise RuntimeError(f"meter notice Mail commit failed with exit {code}")
    # A pending-only hook may have lost the race to delivery or failed after commit. The durable key is sufficient.
    prior = _mail_get(key=pending["mail_key"])
    if prior is None:
        raise RuntimeError("mail_not_found")
    pending.update(phase="sending", dispatch={**pending.get("dispatch", {}), "backend": "mail",
                   "mail_id": int(prior["id"]), "message_id": f"M-{prior['id']}", "mail_key": pending["mail_key"]})
    outcome, receipt = _reconcile(pending["dispatch"])
    if outcome == "delivered":
        pending["receipt"] = receipt
        _acknowledge(state)
    elif outcome == "failed":
        pending.update(phase="waiting", attempt_seq=pending["attempt_seq"] + 1)
        pending["mail_key"] = f"meter:{pending['since']}:{pending['until']}:{pending['attempt_seq']}"
        pending.pop("dispatch", None)
    write_state(path, state)


# @beacon[
#   id=oc-meter-check@notify,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Persist and deliver new or materially grown meter gaps under one state lock. Reconcile outstanding Mail read-only without blocking newer gaps, retain unknown receipts visibly and remove only a terminal failure's matching reported volume so active gaps can retry; stable keys survive until refreshes.,
# ]
def notify(report, db_path, *, path=None, deliver=None):
    """One small outbox, shared by the CLI and the existing 15-minute build."""
    import fcntl
    path = Path(path or state_path(db_path))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"active_gaps": len(report["gaps"]), "delivery": "another check is in progress",
                    "state_file": str(path)}
        state = read_state(path)
        unconfirmed = state.setdefault("unconfirmed", [])
        if state["pending"] and state["pending"]["phase"] == "sending":
            # Dispatch was witnessed, but acceptance was not. Remember its volume
            # for deduplication, not as a delivery receipt. Later new gaps must
            # still be able to reach the Manager.
            _remember(state, state["pending"])
            unconfirmed.append(state["pending"])
            state["pending"] = None
            write_state(path, state)
        for pending in list(unconfirmed):
            try:
                outcome, receipt = _reconcile(pending["dispatch"])
                if outcome == "delivered":
                    pending.update(receipt=receipt, phase="admitted")
                    state["last_delivery"], state["last_notice"] = receipt, pending
                    unconfirmed.remove(pending)
                elif outcome == "failed":
                    unconfirmed.remove(pending)
                    for gap in pending["gaps"]:
                        old = state["reported"].get(gap["key"])
                        if old and old["through"] == pending["until"]:
                            state["reported"].pop(gap["key"], None)
            except Exception as error:  # noqa: BLE001 - retain this exact dispatch, not another send
                pending["delivery_error"] = ("mail_not_found" if str(error) == "mail_not_found" else
                                              f"delivery could not be confirmed ({type(error).__name__})")
                state["delivery_error"] = pending["delivery_error"]
        if not unconfirmed and not state["pending"]:
            state.pop("delivery_error", None)
        current = {g["key"]: g for g in report["gaps"]}
        if report["complete"]:
            state["reported"] = {k: v for k, v in state["reported"].items() if k in current}
        if state["pending"] and state["pending"]["phase"] == "waiting" and report["complete"]:
            state["pending"]["gaps"] = [current[g["key"]] for g in state["pending"]["gaps"] if g["key"] in current]
            state["pending"]["until"] = report["until"]
            if not state["pending"]["gaps"]:
                state["pending"] = None
        if not state["pending"]:
            due = []
            uri = Path(db_path).expanduser().resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                for key, gap in current.items():
                    old = state["reported"].get(key)
                    if old is None:
                        due.append(gap)
                    elif gap.get("provider"):
                        count, usd = _growth(db, gap, max(report["since"], old["through"]), report["until"])
                        if count >= max(100, old["calls"]) or usd >= max(5, old["priced_usd"]):
                            due.append(gap)
            if due:
                state["pending"] = {"phase": "waiting", "gaps": due, "since": report["since"],
                                    "until": report["until"]}
        state.update(checked_at=report["until"], active_gaps=len(current), complete=report["complete"])
        if state["pending"]:
            state["pending"].setdefault("attempt_seq", 1)
            p = state["pending"]
            p.setdefault("mail_key", f"meter:{p['since']}:{p['until']}:{p['attempt_seq']}")
        write_state(path, state)
        if state["pending"]:
            try:
                asyncio.run((deliver or deliver_notice)(path, state))
                state.pop("delivery_error", None)
            except Exception as error:  # noqa: BLE001 - keep this notice for the next existing timer run
                state["delivery_error"] = f"delivery could not be confirmed ({type(error).__name__})"
            write_state(path, state)
        for pending in unconfirmed:
            if pending.get("delivery_error"):
                state["delivery_error"] = pending["delivery_error"]
        write_state(path, state)
        return {"active_gaps": len(current), "delivery": (state["pending"] or {}).get(
                    "phase", "confirmation outstanding" if unconfirmed else "settled"),
                "unconfirmed_notices": len(unconfirmed),
                "state_file": str(path), "error": state.get("delivery_error")}


# @beacon[
#   id=oc-meter-check@after_build,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Run the automatic meter coverage check through oc.sh after a committed call build so delivery has the Manager client's SDK environment; return a compact nonfatal receipt within a bounded child run without mixing notice text into build JSON.,
# ]
def after_build(db_path):
    """Run delivery through the launcher, which supplies the Manager client's SDK environment."""
    import subprocess
    try:
        done = subprocess.run(
            ["bash", str(Path(__file__).resolve().with_name("oc.sh")), "meter_check",
             "--db", str(db_path), "--notify", "--json"],
            capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
        if done.returncode not in (0, 1):
            raise RuntimeError("meter check command failed")
        report = json.loads(done.stdout)
        return {"active_gaps": len(report["gaps"]), "complete": report["complete"], **report["notification"]}
    except Exception as error:  # noqa: BLE001 - a diagnostic must not roll back ingested calls
        print(f"Meter coverage check failed ({type(error).__name__}); run oc.sh meter_check --json.",
              file=sys.stderr)
        return {"error": f"coverage check failed ({type(error).__name__})"}


# @beacon[
#   id=oc-meter-check@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only meter coverage CLI over the retained 14-day call ledger and existing subscription registry; optional notify uses the same deduplicated Manager outbox as the usage-db build and reports pending or uncertain delivery without claiming it arrived.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("OC_USAGE_DB", DEFAULT_DB)))
    parser.add_argument("--since", default="14d", help="duration or zoned ISO timestamp")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--notify", action="store_true", help="deliver new or materially grown gaps to the Manager on duty")
    parser.add_argument("--state", type=Path, help="override the local notification state path")
    args = parser.parse_args(argv)
    from oc_usage_db import stamp
    now = time.time()
    try:
        since = stamp(args.since, now)
        if since >= now:
            parser.error("--since must precede now")
        report = inspect(args.db, since=since, until=now)
        path = args.state or state_path(args.db)
        if args.notify:
            with redirect_stdout(sys.stderr):
                report["notification"] = notify(report, args.db, path=path)
        else:
            state = read_state(path)
            report["notification"] = {"delivery": (state.get("pending") or {}).get(
                                          "phase", "confirmation outstanding" if state.get("unconfirmed") else "none pending"),
                                      "unconfirmed_notices": len(state.get("unconfirmed") or []),
                                      "state_file": str(path), "error": state.get("delivery_error")}
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"Meter coverage: {len(report['gaps'])} gaps or uncertainties · {report['calls']} calls checked")
            for gap in report["gaps"]:
                print("  - " + gap_line(gap))
            for note in report.get("notes") or []:
                print("  - " + note)
            print(f"Delivery: {report['notification']['delivery']} · {path}")
        return 1 if report["gaps"] or not report["complete"] else 0
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"meter_check: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
