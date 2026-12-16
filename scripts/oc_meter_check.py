#!/usr/bin/env python3
"""Find model calls no configured subscription meter counts.

    oc.sh meter_check [--since 14d] [--json]               read-only coverage inspection
    oc.sh meter_check --notify --through <build_id>        send owed per-build notices via Mail

Unit 9's usage-db build commits each build's canonical gap set to usage.sqlite.meter_builds (N-5)
and calls after_build(db_path, through=build_id) directly in-process inside usage-db-build.service
(job:usage-db-build, acts = ["own_failure", "notice"]). Mail's key meter-check:<build_id> is the
sole sent fact; zero sidecar state, zero UTC-day key, zero lone-reader inference, zero swallows.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any

from usage_db_store import DEFAULT_DB, connect as connect_usage_db, meter_builds_after

LOOKBACK = 14 * 86400
UNPRICED = "api_proxy_usd IS NULL AND usage_known=1"
UNKNOWN_USAGE = "api_proxy_usd IS NULL AND COALESCE(usage_known,0)!=1"
REASONS = {
    "unregistered_route": "no registry account covers this provider and model; subscription or cash use is unknown",
    "unregistered_account": "the recorded billing identity has no matching reader account in the current registry",
    "ambiguous_account": "the call has no recorded billing_account; reader attribution is never inferred",
    "no_meter": "matching accounts are disabled or declare no usage meter",
    "missing_allowance": "no enabled ledger meter has this model or '*' in settings.limits",
    "missing_price": "usage is recorded but api_proxy_usd is null, so the ledger counts no dollars",
    "unknown_usage": "api_proxy_usd and usage are unknown; a failed call is not proof of a missing price or charge",
}
_CANONICAL_FIELDS = ("key", "kind", "account", "provider", "model", "billing_account", "reason")


def _key(kind, account, provider, model, billing) -> str:
    return json.dumps([kind, account, provider, model, billing], separators=(",", ":"))


# @beacon[
#   id=oc-meter-check@check_coverage,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compare observed provider, model, and recorded calls.billing_account against enabled registry reader and ledger coverage without lone-reader inference or open-step wall-clock heuristics; pure read-only queries returning sorted gaps.,
# ]
def check_coverage(db, accounts, *, since, until, capabilities=None, aliases=None) -> dict[str, Any]:
    """Check declared meter coverage strictly from recorded calls.billing_account and registry capabilities.

    Ledger meters match providers (they do not filter billing_account). Reader meters match strictly
    against a recorded billing_account (label, account id, credential id, or explicit alias) — never
    by inferring a lone reader when billing_account is empty/null. UNKNOWN_USAGE uses no wall-clock
    open-step heuristic.
    """
    import oc_subscriptions as subs

    aliases = aliases or {}
    specs = [
        (a, (capabilities or {}).get(a.id) or subs.ADAPTERS[a.provider].capabilities(a, None))
        for a in accounts
    ]
    rows = db.execute(
        "SELECT provider, model, COALESCE(billing_account,''), COUNT(*), "
        "COALESCE(SUM(api_proxy_usd),0), MIN(timestamp), MAX(timestamp), "
        f"SUM({UNPRICED}), SUM({UNKNOWN_USAGE}), "
        f"MIN(CASE WHEN {UNPRICED} THEN timestamp END), MAX(CASE WHEN {UNPRICED} THEN timestamp END), "
        f"MIN(CASE WHEN {UNKNOWN_USAGE} THEN timestamp END), MAX(CASE WHEN {UNKNOWN_USAGE} THEN timestamp END) "
        "FROM calls WHERE timestamp>=:since AND timestamp<:until "
        "GROUP BY provider,model,COALESCE(billing_account,'')",
        {"since": since, "until": until},
    ).fetchall()
    gaps: dict[str, dict[str, Any]] = {}
    covered_calls = total = 0

    def add(kind, account, provider, model, billing, calls, usd, first, latest):
        key = _key(kind, account, provider, model, billing)
        entry = gaps.setdefault(
            key,
            {
                "key": key,
                "kind": kind,
                "account": account,
                "provider": provider,
                "model": model,
                "billing_account": billing,
                "calls": 0,
                "priced_usd": 0.0,
                "first_call": first,
                "latest_call": latest,
                "reason": REASONS[kind],
            },
        )
        entry["calls"] += calls
        entry["priced_usd"] += usd
        entry["first_call"] = min(entry["first_call"], first)
        entry["latest_call"] = max(entry["latest_call"], latest)

    for provider, model, billed, count, usd, first, latest, unpriced, unknown, pf, pl, uf, ul in rows:
        total += count
        route = f"{provider or ''}/{model or ''}"
        candidates = [
            (a, c)
            for a, c in specs
            if any(route.startswith(prefix) for prefix in c.get("model_families") or [])
        ]
        ledgers = [(a, c) for a, c in candidates if a.provider == "ledger"]
        readers = [(a, c) for a, c in candidates if a.provider != "ledger"]
        matched = [
            (a, c)
            for a, c in readers
            if billed
            and (
                billed in (a.id, a.label)
                or aliases.get((provider, billed)) == a.id
                or any(r.get("id") == billed for r in a.credentials)
            )
        ]
        if any(a.enabled and c.get("read_usage") and c.get("quota_kind") != "none" for a, c in matched):
            covered_calls += count
            continue
        metering = [(a, c) for a, c in ledgers if a.enabled and c.get("read_usage")]
        if metering:
            allowed = [
                a for a, _ in metering
                if isinstance(a.settings.get("limits"), dict)
                and a.settings["limits"].get(model, a.settings["limits"].get("*"))
            ]
            account = ",".join(sorted(a.id for a, _ in metering))
            if not allowed:
                add("missing_allowance", account, provider, model, None, count, usd, first, latest)
            else:
                covered_calls += count - unpriced - unknown
                account = ",".join(sorted(a.id for a in allowed))
            if unpriced:
                add("missing_price", account, provider, model, None, unpriced, 0, pf, pl)
            if unknown:
                add("unknown_usage", account, provider, model, None, unknown, 0, uf, ul)
            continue
        kind = (
            "no_meter"
            if matched or ledgers
            else "ambiguous_account"
            if not billed and readers
            else "unregistered_account"
            if readers
            else "unregistered_route"
        )
        add(
            kind,
            ",".join(sorted(a.id for a, _ in matched or candidates)) or None,
            provider,
            model,
            billed,
            count,
            usd,
            first,
            latest,
        )
    ordered = sorted(gaps.values(), key=lambda g: g["key"])
    return {
        "schema": "meter-check/1",
        "since": since,
        "until": until,
        "calls": total,
        "covered_calls": covered_calls,
        "gaps": ordered,
        "complete": True,
    }


def canonical_gaps(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Deterministic canonical gap-set projection sorted by key for N-5 meter_builds.gaps_json."""
    by_key: dict[str, dict[str, Any]] = {}
    for gap in report.get("gaps") or ():
        key = str(gap["key"])
        by_key[key] = {field: gap.get(field) for field in _CANONICAL_FIELDS}
    return [by_key[k] for k in sorted(by_key)]


def canonical_gaps_json(report_or_gaps: Mapping[str, Any] | list[dict[str, Any]]) -> str:
    """Serialize the canonical gap set deterministically for N-5 storage and predecessor comparison."""
    gaps = canonical_gaps(report_or_gaps) if isinstance(report_or_gaps, Mapping) else [
        {field: g.get(field) for field in _CANONICAL_FIELDS}
        for g in sorted(report_or_gaps, key=lambda item: str(item["key"]))
    ]
    return json.dumps(gaps, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _aliases(db, registry, since, until):
    """Reuse the billing hook's registry mapping for retained raw credential IDs."""
    import oc_subscriptions as subs

    result = {}
    for provider, billed in db.execute(
        "SELECT DISTINCT provider,billing_account FROM calls WHERE timestamp>=? AND timestamp<? "
        "AND billing_account LIKE 'cred_%'",
        (since, until),
    ):
        result[provider, billed] = subs.billing_account(provider, billed, registry.path)
    return result


def inspect_db(db, *, since, until, registry_path: str | Path | None = None) -> dict[str, Any]:
    """Run read-only coverage comparison against an already-open usage.sqlite connection; DB errors raise loudly."""
    import oc_subscriptions as subs

    try:
        registry = subs.load(registry_path)
    except subs.RegistryError as error:
        # Never turn a broken registry into an empty valid set; record an explicit gap so build alerts role:primary.
        return {
            "schema": "meter-check/1",
            "since": since,
            "until": until,
            "calls": None,
            "covered_calls": None,
            "complete": False,
            "gaps": [
                {
                    "key": "registry_unreadable",
                    "kind": "registry_unreadable",
                    "account": None,
                    "provider": None,
                    "model": None,
                    "billing_account": None,
                    "calls": 0,
                    "priced_usd": 0,
                    "reason": f"subscription coverage cannot be checked ({type(error).__name__})",
                }
            ],
        }
    report = check_coverage(
        db,
        registry.accounts,
        since=since,
        until=until,
        aliases=_aliases(db, registry, since, until),
    )
    report.update(registry_source=registry.source, registry_path=registry.path, notes=registry.warnings)
    if registry.warnings:
        report["complete"] = False
        report["gaps"].append(
            {
                "key": "registry_discovery",
                "kind": "registry_discovery",
                "account": None,
                "provider": None,
                "model": None,
                "billing_account": None,
                "calls": 0,
                "priced_usd": 0,
                "reason": "native account discovery is incomplete; inspect the registry notes",
            }
        )
        report["gaps"].sort(key=lambda g: g["key"])
    return report


def inspect(db_path: Path | str, *, since, until, registry_path: str | Path | None = None) -> dict[str, Any]:
    """Open usage.sqlite strictly read-only and run coverage comparison; loud on DB or registry error."""
    with closing(connect_usage_db(db_path, readonly=True)) as db:
        return inspect_db(db, since=since, until=until, registry_path=registry_path)


def gap_line(gap: Mapping[str, Any]) -> str:
    identity = gap.get("account") or "no account"
    route = f"{gap.get('provider') or '?'}/{gap.get('model') or '?'}"
    billed = f" · billing {gap['billing_account']}" if gap.get("billing_account") else ""
    calls = f" · {gap['calls']} calls" if gap.get("calls") is not None else ""
    return f"{identity} · {route}{billed}{calls} · {gap.get('reason') or ''}"


def notice_text(build_id: int, gaps: list[Mapping[str, Any]], *, finished_at: float | None = None) -> str:
    """Format one concise per-build notice body for Mail.send (key meter-check:<build_id>)."""
    when = (
        datetime.fromtimestamp(float(finished_at), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if isinstance(finished_at, (int, float))
        else "not recorded"
    )
    head = f"Subscription meter check (build {build_id}, finished {when}): {len(gaps)} coverage gap(s).\n"
    tail = (
        "\nThis check never switches accounts or changes policy. "
        "Read current coverage: oc.sh meter_check --json."
    )
    rows = sorted(gaps, key=lambda g: (g.get("kind") in ("unknown_usage", "ambiguous_account"), str(g.get("key", ""))))
    shown: list[str] = []
    for gap in rows:
        line = "- " + gap_line(gap)
        if len(head + "\n".join([*shown, line]) + tail) > 1400:
            break
        shown.append(line)
    extra = f"\n{len(rows) - len(shown)} more findings in usage.sqlite.meter_builds." if len(shown) < len(rows) else ""
    return head + "\n".join(shown) + extra + tail


# @beacon[
#   id=oc-meter-check@after_build,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=In-process post-commit N-5 meter notice sender inside usage-db-build.service (job:usage-db-build, act notice): pages usage_db_store.meter_builds_after(after=0, limit=page_limit, through=through) strictly to exhaustion, checks Room.message_by_key('meter-check:<build_id>'), sends owed notices oldest first via Mail.send to role:primary, and propagates every read/Room/attestation/send error loudly with zero swallow or day key.,
# ]
def after_build(
    db_path: Path | str,
    *,
    through: int,
    store=None,
    room=None,
    env: Mapping[str, Any] | None = None,
    page_limit: int = 200,
) -> dict[str, Any]:
    """Send owed per-build N-5 meter-check notices oldest first through Mail.send; loud on any error."""
    if isinstance(through, bool) or not isinstance(through, int) or through <= 0:
        raise ValueError(f"through must be a positive integer build_id, got {through!r}")
    if isinstance(page_limit, bool) or not isinstance(page_limit, int) or page_limit <= 0:
        raise ValueError(f"page_limit must be a positive integer, got {page_limit!r}")

    from engine.msg.store import Mail
    from engine.room import Room
    from engine.store import Store

    owned_store = Store.open(create=False) if store is None else None
    active_store = owned_store if store is None else store
    active_room = Room.over(active_store) if room is None else room
    mail = Mail(active_store)

    try:
        with closing(connect_usage_db(db_path, readonly=True)) as db:
            after = 0
            pages = 0
            examined = 0
            sent_builds: list[int] = []
            already_sent_builds: list[int] = []
            while True:
                page = meter_builds_after(db, after=after, limit=page_limit, through=through)
                if not page:
                    break
                pages += 1
                for row in page:
                    build_id = int(row["build_id"])
                    if build_id <= after or build_id > through:
                        raise RuntimeError(
                            f"meter_builds_after returned out-of-range build_id {build_id} "
                            f"(after={after}, through={through})"
                        )
                    after = build_id
                    examined += 1
                    key = f"meter-check:{build_id}"
                    lookup = active_room.message_by_key(key)
                    if lookup.get("ok"):
                        already_sent_builds.append(build_id)
                        continue
                    err = lookup.get("error") or {}
                    if err.get("code") != "not_found":
                        raise RuntimeError(
                            f"Room.message_by_key({key!r}) failed: "
                            f"{err.get('code') or 'unknown'}: {err.get('message') or ''}"
                        )
                    gaps = json.loads(row["gaps_json"])
                    body = notice_text(build_id, gaps, finished_at=row["finished_at"])
                    mail.send(
                        to="role:primary",
                        kind="notice",
                        delivery="steer",
                        wake="now",
                        key=key,
                        body=body,
                        act="notice",
                        attested_actor=True,
                        env=env,
                    )
                    sent_builds.append(build_id)
            return {
                "through": through,
                "pages": pages,
                "examined": examined,
                "sent": sent_builds,
                "already_sent": already_sent_builds,
            }
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=oc-meter-check@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=CLI over fixed DEFAULT_DB (no environment DB override): read-only coverage inspection by default (--since, --json), or --notify --through <build_id> invoking after_build directly and exiting non-zero loudly on any failure.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--since", default="14d", help="duration or zoned ISO timestamp")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--notify", action="store_true", help="send owed N-5 per-build notices via Mail")
    parser.add_argument("--through", type=int, default=None, help="committed build_id upper bound for --notify")
    args = parser.parse_args(argv)

    if args.notify:
        if args.through is None or args.through <= 0:
            parser.error("--notify requires positive --through <build_id>")
        try:
            receipt = after_build(args.db, through=args.through)
        except Exception as error:
            print(f"meter_check: {type(error).__name__}: {error}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
        else:
            print(
                f"Meter check notify through build {receipt['through']}: "
                f"sent={len(receipt['sent'])} already_sent={len(receipt['already_sent'])} pages={receipt['pages']}"
            )
        return 0

    from oc_usage_db import stamp

    now = time.time()
    try:
        since = stamp(args.since, now)
        if since >= now:
            parser.error("--since must precede now")
        report = inspect(args.db, since=since, until=now)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"Meter coverage: {len(report['gaps'])} gaps or uncertainties · {report['calls']} calls checked")
            for gap in report["gaps"]:
                print("  - " + gap_line(gap))
            for note in report.get("notes") or []:
                print("  - " + note)
        return 1 if report["gaps"] or not report["complete"] else 0
    except Exception as error:
        print(f"meter_check: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
