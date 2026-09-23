#!/usr/bin/env python3
"""oc_preflight.py — can this program actually be launched? One line per check, ✅/❌, exit 1 on any ❌.

    python scripts/oc_preflight.py "[ap:PROG]" [--tabs 'Load GLIMPSE:modal' 'CARTOGRAPHER DOCS:modal' 'X:live']
                                   [--estates "[ap:E1]" "[ap:E2]" ...] [--no-estates]
                                   [--brief "[ap:X]" ...] [--authority "[ap:Y]"] [--no-workflowy]

Checks (Session-019 was burned exactly here — [ap:AFPPFU]):
  server   GET /global/health healthy · GET /mcp reachable and `workflowy` connected (MCP does not init until /mcp is asked)
  tabs     system.broker.status → every expected tab present, with its mode settled against the expected one:
             URL `#?q=…` (search, no zoomed root) → modal · `#/‹root›…` (zoomed root, with or without q=) → live
             a BARE url (no fragment) carries no signal — the mode is then settled by READING the tab in its
               declared mode (`render_spec:'modal'` for modal, a headings-only live GLIMPSE for live);
               `--no-probe-modes` skips that and reports `?` as before
           expected tabs: --tabs, else the program's StageConfiguration `standing_tabs` (if readable), else just listed
           `Load GLIMPSE` tab present — always
  estates  every estate RENDERS: glimpse(verb='estate', headings_only, output_file=‹temp pattern›) → read ONLY the compact
             ack (rendered / failed / failed_entries) — no estate content enters this process's output; the temp files
             are deleted afterwards. One ✅/❌ per estate; a ❌ names each failed entry and its error.
           expected estates: --estates, else the StageConfiguration's `standing_estates` (each entry's `entries` subset
             honoured), else none. --no-estates skips the check. ([ap:Y4DHSH] §Estate reads · Manager-Session-038)
  program  root resolves and carries a program_interface block · StageConfiguration handle resolves
           brief / authority handles resolve (--brief/--authority, else those named on the newest registry row)
  prior    the newest registry row's session is idle (a busy prior conductor must not be superseded — [ap:O2QNOF] §6)

Read-only. Never sends, never writes.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import urllib.parse

from oc_common import (
    Workflowy,
    ap_core,
    find_yaml_key,
    newest_live_row,
    note_json,
    oc_request,
    oc_sessions,
    oc_status,
    registry_from_note,
    sessions_by_id,
)

REQUIRED_TAB = "Load GLIMPSE"


class Report:
    def __init__(self) -> None:
        self.fail = 0

    def ok(self, label: str, detail: str = "") -> None:
        print(f"✅ {label}" + (f" — {detail}" if detail else ""))

    def bad(self, label: str, detail: str = "") -> None:
        self.fail += 1
        print(f"❌ {label}" + (f" — {detail}" if detail else ""))

    def note(self, label: str, detail: str = "") -> None:
        print(f"·  {label}" + (f" — {detail}" if detail else ""))


def infer_mode(url: str) -> str:
    """q= without a zoomed root → modal · a zoomed root (#/hex…) → live · anything else → ?

    `?` means THE URL CARRIES NO SIGNAL (a bare `https://workflowy.com/`), not a fault: Workflowy's
    address bar does not always show the tab's zoom/query. Never report that as a wrong mode — settle it
    with probe_mode() (a real read), which is the evidence [ap:AFPPFU] actually asks for.
    """
    frag = urllib.parse.urlsplit(url or "").fragment or ""
    has_root = bool(re.match(r"^/[0-9a-fA-F]{6,}", frag))
    has_q = "q=" in frag
    if has_root:
        return "live"
    if has_q:
        return "modal"
    return "?"


async def probe_mode(wf: "Workflowy", alias: str, mode: str) -> tuple[bool, str]:
    """Settle a tab's declared mode by READING it that way, rather than by guessing from its URL.
    modal → render_spec:'modal' (the dock's own projection) · live → a headings-only live DOM read.
    Returns (ok, detail). A refusal or an empty read is a real ❌; a success is positive evidence."""
    params: dict = {"target_tab": alias, "headings_only": True}
    if mode == "modal":
        params["render_spec"] = "modal"
    try:
        txt = await wf.call("glimpse", "run", params)
    except Exception as e:  # noqa: BLE001
        return False, f"declared {mode}, but reading the tab that way failed: {str(e)[:140]}"
    j = note_json(txt)
    if j and j.get("success") is False:
        err = j.get("error")
        return False, f"declared {mode}, but the read was refused: {json.dumps(err)[:160] if err else txt[:160]}"
    body = (txt or "").strip()
    if len(body) < 20:
        return False, (f"declared {mode}, but reading the tab that way returned nothing usable "
                       f"({len(body)} chars) — is it staged, and (for live) scrolled to the bottom?")
    return True, (f"{mode} CONFIRMED BY READ ({len(body):,} chars) — the broker's URL for this tab is bare, "
                  f"so the mode was settled by reading it, not inferred")


def parse_expected_tabs(specs: list[str] | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for spec in specs or []:
        alias, _, mode = spec.rpartition(":")
        if not alias:
            alias, mode = spec, "?"
        mode = (mode or "?").strip().lower()
        if mode not in ("modal", "live", "?"):
            raise SystemExit(f"--tabs '{spec}': mode must be modal or live")
        out.append((alias.strip(), mode))
    return out


def standing_tabs_from_note(note: str) -> list[tuple[str, str]] | None:
    """StageConfiguration → standing_tabs: [{alias, mode, roles}] anywhere inside its YAML fences."""
    import yaml

    for fence in re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", note, flags=re.S):
        if "standing_tabs" not in fence:
            continue
        try:
            doc = yaml.safe_load(fence)
        except Exception:  # noqa: BLE001
            continue
        tabs = find_yaml_key(doc, "standing_tabs")
        if isinstance(tabs, list):
            out = []
            for t in tabs:
                if isinstance(t, dict) and t.get("alias"):
                    out.append((str(t["alias"]), str(t.get("mode") or "?").lower()))
            return out
    return None


def standing_estates_from_note(note: str) -> list[dict] | None:
    """StageConfiguration → standing_estates: [{handle, roles, read, view, entries}] anywhere inside its YAML fences.
    Returns [{'handle': str, 'entries': list|None}] (roles/read/view do not change whether an estate renders)."""
    import yaml

    for fence in re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", note, flags=re.S):
        if "standing_estates" not in fence:
            continue
        try:
            doc = yaml.safe_load(fence)
        except Exception:  # noqa: BLE001
            continue
        ests = find_yaml_key(doc, "standing_estates")
        if isinstance(ests, list):
            out = []
            for e in ests:
                if isinstance(e, dict) and e.get("handle"):
                    entries = e.get("entries")
                    out.append({"handle": str(e["handle"]),
                                "entries": list(entries) if isinstance(entries, list) and entries else None})
            return out
        if ests is None:
            return []
    return None


def _estate_temp_pattern(handle: str) -> tuple[str, bool]:
    """Where the daemon writes the throwaway headings-only files. The daemon runs on WINDOWS, so the path must be a
    Windows path; from Windows we use the user's temp dir and clean up. (From WSL we cannot clean a Windows temp
    path reliably, so we point at C:\\temp and leave the tiny files — oc_* scripts are meant to run on Windows.)"""
    tag = re.sub(r"[^A-Za-z0-9]+", "", handle)[:24] or "estate"
    if os.name == "nt":
        return os.path.join(tempfile.gettempdir(), f"oc_preflight_estate_{tag}_{{index}}.md"), True
    return f"C:\\temp\\oc_preflight_estate_{tag}_{{index}}.md", False


async def check_estate(wf: "Workflowy", handle: str, entries: list | None) -> tuple[bool, str]:
    """Render one estate headings-only TO DISK and judge it from the compact ack alone. (ok, detail)."""
    pattern, can_clean = _estate_temp_pattern(handle)
    params: dict = {"handle": handle, "headings_only": True, "output_file": pattern}
    if entries:
        params["entries"] = entries
    try:
        txt = await wf.call("glimpse", "estate", params)
    except Exception as e:  # noqa: BLE001
        return False, f"the estate call failed: {str(e)[:160]}"
    j = note_json(txt)
    if not j:
        return False, f"unexpected reply (not a compact ack): {(txt or '')[:160]}"
    if can_clean:
        for f in j.get("output_files") or []:
            try:
                os.remove(f.get("path", ""))
            except OSError:
                pass
    if j.get("success") is False and not j.get("estate"):
        err = j.get("error")
        return False, f"refused: {json.dumps(err)[:200] if err else txt[:200]}"
    est = j.get("estate") or {}
    name = (est.get("node_name") or "")[:60]
    rendered, failed = int(est.get("rendered") or 0), int(est.get("failed") or 0)
    selected = est.get("selected", est.get("entry_count", "?"))
    fails = j.get("failed_entries") or []
    if failed or not rendered:
        why = " · ".join(f"[{f.get('index')}] {f.get('display')}: {str(f.get('error'))[:120]}" for f in fails)
        return False, f"{name} — {rendered}/{selected} entries rendered, {failed} failed — {why or 'nothing rendered'}"
    return True, f"{name} — {rendered}/{selected} entries render (headings-only, judged from the ack; no content loaded)"


async def resolve_handle(wf: Workflowy, handle: str) -> tuple[bool, str]:
    """[ap:X] → anchor.point.resolve; anything else → node.read. (title or error)."""
    if ap_core(handle):
        txt = await wf.call("anchor", "point.resolve", {"ap_id": handle})
        j = note_json(txt) or {}
        cands = j.get("candidates") or []
        if j.get("success") and len(cands) == 1:
            return True, (cands[0].get("name") or "")[:90]
        if j.get("success") and len(cands) > 1:
            return False, f"{len(cands)} candidates"
        return False, (json.dumps(j.get("error")) if j.get("error") else txt)[:160]
    try:
        name, _ = await wf.read_note(handle)
        return True, name[:90]
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:160]


async def run(args: argparse.Namespace) -> int:
    r = Report()
    program = args.program
    print("=" * 96)
    print(f"PREFLIGHT · {program}")
    print("-" * 96)

    # ---- server
    code, health = oc_request("GET", "/global/health", timeout=20)
    if code == 200 and isinstance(health, dict) and health.get("healthy"):
        r.ok("server /global/health", f"v{health.get('version')}")
    else:
        r.bad("server /global/health", f"{code} {str(health)[:120]}")
        print("=" * 96)
        return 1
    code, mcp = oc_request("GET", "/mcp", timeout=60)
    if code == 200 and isinstance(mcp, dict):
        wf_state = ((mcp.get("workflowy") or {}).get("status") if isinstance(mcp.get("workflowy"), dict) else None)
        summary = ", ".join(f"{k}={v.get('status') if isinstance(v, dict) else v}" for k, v in mcp.items())
        (r.ok if wf_state == "connected" else r.bad)("server /mcp", summary or "(no MCP servers)")
    else:
        r.bad("server /mcp", f"{code} {str(mcp)[:120]}")

    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001
        r.bad("server /session", str(e)[:120])
        sessions = []
    by_id = sessions_by_id(sessions)
    status_ok, status = oc_status()

    expected = parse_expected_tabs(args.tabs)
    if args.no_workflowy:
        r.note("Workflowy checks skipped (--no-workflowy)")
        print("=" * 96)
        return 1 if r.fail else 0

    # ---- Workflowy: tabs, program, handles, prior session
    try:
        async with Workflowy() as wf:
            # tabs
            txt = await wf.call("system", "broker.status", {})
            bs = note_json(txt) or {}
            endpoints = bs.get("endpoints") or []
            if not bs.get("success"):
                r.bad("broker.status", txt[:160])
            live_tabs: dict[str, dict] = {}
            for ep in endpoints:
                alias = ep.get("alias")
                if alias:
                    live_tabs[alias] = ep
            r.note(f"tabs connected: {len(endpoints)}",
                   ", ".join(f"{a} [{infer_mode(e.get('url', ''))}]" for a, e in live_tabs.items()) or "(none with an alias)")

            # program root + StageConfiguration
            root_note = ""
            rows: list[dict] = []
            estates: list[dict] | None = (
                None if args.no_estates else ([{"handle": h, "entries": None} for h in args.estates] if args.estates else None)
            )
            estates_source = "--estates" if args.estates else ""
            try:
                root_name, root_note = await wf.read_note(program)
                iface, rows = registry_from_note(root_note)
                if iface is None:
                    r.bad("program root resolves", f"{root_name[:80]} — no program_interface block (legacy / not seeded)")
                else:
                    seed = iface.get("seed") if isinstance(iface.get("seed"), dict) else {}
                    r.ok("program root resolves", f"{root_name[:80]} · seed.state={seed.get('state')} · {len(rows)} registry rows")
                    sc = seed.get("stage_configuration")
                    sc_handle = sc.get("handle") if isinstance(sc, dict) else sc
                    if sc_handle:
                        ok, detail = await resolve_handle(wf, str(sc_handle))
                        (r.ok if ok else r.bad)(f"StageConfiguration {sc_handle} resolves", detail)
                        if ok and not expected:
                            _, sc_note = await wf.read_note(str(sc_handle))
                            st = standing_tabs_from_note(sc_note)
                            if st is not None:
                                expected = st
                                r.note("expected tabs from StageConfiguration.standing_tabs",
                                       ", ".join(f"{a}:{m}" for a, m in expected) or "(empty list)")
                            else:
                                r.note("StageConfiguration has no readable standing_tabs", "listing live tabs only")
                        if ok and estates is None and not args.no_estates:
                            _, sc_note = await wf.read_note(str(sc_handle))
                            se = standing_estates_from_note(sc_note)
                            if se:
                                estates = se
                                estates_source = "StageConfiguration.standing_estates"
                            else:
                                r.note("StageConfiguration declares no standing_estates", "no estates to check")
                    else:
                        r.note("no StageConfiguration handle in seed", "skipping standing_tabs")
            except Exception as e:  # noqa: BLE001
                r.bad("program root resolves", str(e)[:160])

            # expected tabs vs live
            for alias, mode in expected:
                ep = live_tabs.get(alias)
                if not ep:
                    r.bad(f"tab '{alias}' present", "not connected to the broker (open it and set its alias in the widget)")
                    continue
                inferred = infer_mode(ep.get("url", ""))
                if mode == inferred:
                    r.ok(f"tab '{alias}' present [{inferred}]", f"seen {ep.get('seconds_since_seen', '?')}s ago")
                    continue
                if inferred == "?" and not args.no_probe_modes and mode in ("modal", "live"):
                    ok, detail = await probe_mode(wf, alias, mode)
                    (r.ok if ok else r.bad)(f"tab '{alias}' mode", detail)
                    continue
                if mode == "?":
                    r.ok(f"tab '{alias}' present [{'? — bare URL' if inferred == '?' else inferred}]",
                         "no mode expected; pass 'ALIAS:modal' / 'ALIAS:live' to check it")
                    continue
                r.bad(f"tab '{alias}' mode", f"expected {mode}, inferred {inferred} from {ep.get('url', '')[:90]}")
            # estates — each must render; judged from the compact ack only
            if args.no_estates:
                r.note("estate checks skipped (--no-estates)")
            elif estates:
                r.note(f"expected estates from {estates_source}",
                       ", ".join(e["handle"] + (f" entries={e['entries']}" if e["entries"] else "") for e in estates))
                for e in estates:
                    ok, detail = await check_estate(wf, e["handle"], e["entries"])
                    (r.ok if ok else r.bad)(f"estate {e['handle']} renders", detail)

            if REQUIRED_TAB in live_tabs:
                if not any(a == REQUIRED_TAB for a, _ in expected):
                    r.ok(f"tab '{REQUIRED_TAB}' present [{infer_mode(live_tabs[REQUIRED_TAB].get('url', ''))}]")
            else:
                r.bad(f"tab '{REQUIRED_TAB}' present", "every ignition starts with Load GLIMPSE — this tab must be open and aliased")

            # brief / authority handles
            newest = None
            if rows:
                newest = sorted(rows, key=lambda x: int(x.get("number") or 0), reverse=True)[0]
            briefs = list(args.brief or [])
            authority = args.authority
            if not briefs and newest:
                b = newest.get("briefs")
                briefs = [b] if isinstance(b, str) else list(b or [])
                if briefs:
                    r.note(f"briefs taken from registry row -{int(newest.get('number') or 0):03d}", ", ".join(briefs))
            if not authority and newest and newest.get("authority"):
                authority = str(newest["authority"])
                r.note(f"authority taken from registry row -{int(newest.get('number') or 0):03d}", authority)
            for h in briefs:
                ok, detail = await resolve_handle(wf, h)
                (r.ok if ok else r.bad)(f"brief {h} resolves", detail)
            if authority:
                ok, detail = await resolve_handle(wf, authority)
                (r.ok if ok else r.bad)(f"authority {authority} resolves", detail)
            elif not briefs:
                r.note("no brief/authority handles given or on the registry", "pass --brief / --authority to check them")

            # prior session
            if not rows:
                r.ok("prior conductor session", "none registered — a fresh -001")
            else:
                live_row = newest_live_row(rows, by_id)
                if not live_row:
                    r.ok("prior conductor session idle", "no registry row has a live session on the server")
                else:
                    sid = live_row["opencode_session_id"]
                    st = status.get(sid, "idle") if status_ok else "unknown"
                    label = f"prior conductor -{int(live_row.get('number') or 0):03d} {sid}"
                    if st == "idle":
                        r.ok(f"{label} idle", (by_id[sid].get("title") or "")[:70])
                    elif st == "unknown":
                        r.bad(f"{label} status", "/session/status unavailable — cannot tell idle from busy")
                    else:
                        kids = [s for s in sessions if s.get("parentID") == sid and status.get(s["id"], "idle") != "idle"]
                        r.bad(f"{label} is {st}", f"{len(kids)} live worker(s) — do not seat a successor while it may still be running")
    except Exception as e:  # noqa: BLE001
        r.bad("Workflowy daemon", str(e)[:200])

    print("-" * 96)
    print(("❌ PREFLIGHT FAILED: %d check(s)" % r.fail) if r.fail else "✅ PREFLIGHT CLEAR")
    print("=" * 96)
    return 1 if r.fail else 0


def main() -> None:
    ap = argparse.ArgumentParser(description="preflight a program launch: server, tabs+modes, handles, prior session idle")
    ap.add_argument("program", help="program root handle, e.g. [ap:Y3DWY2]")
    ap.add_argument("--tabs", nargs="+", help="expected tabs as 'ALIAS:modal' / 'ALIAS:live' (default: the StageConfiguration's standing_tabs)")
    ap.add_argument("--estates", nargs="+", help="estate handle(s) that must render (default: the StageConfiguration's standing_estates)")
    ap.add_argument("--no-estates", action="store_true", help="skip the estate render checks")
    ap.add_argument("--brief", action="append", help="brief handle(s) to resolve (default: the newest registry row's)")
    ap.add_argument("--authority", help="authority handle to resolve (default: the newest registry row's)")
    ap.add_argument("--no-workflowy", action="store_true", help="server checks only")
    ap.add_argument("--no-probe-modes", action="store_true",
                    help="do not read a tab to settle a bare-URL mode (reports '?' and skips the mode check)")
    args = ap.parse_args()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
