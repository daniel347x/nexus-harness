"""Step a: preserve the study's conversations into the kit before anything can trim them.

File copies and read-only GETs only: nothing is sent to, forked from or resumed in any live session.
- the study Conductor: its host launch snapshot (launch.json, mcp.json, prompt.md, settings.json) and transcript;
- the study worker: its session info, every message, the server's own export and its instruction entries;
- the Manager (Manager-Session-325, granted by [ap:SP9ZR5]): transcript and launch snapshot, for the conditional
  Manager stage only.
"""
from __future__ import annotations

import datetime as dt
import shutil
import sys

from replay_box.common import (CLAUDE_PROJECTS, CONDUCTOR_CWD_SLUG, CONDUCTOR_SID, HOST_STATE, MANAGER_CWD_SLUG,
                               MANAGER_SID, PRESERVE, WORKER_SID, OpenCodeAPI, private_dir, sha256_file, write_json)

LAUNCH_FILES = ("launch.json", "mcp.json", "prompt.md", "settings.json")


def _copy(src, dst) -> dict:
    private_dir(dst.parent)
    shutil.copyfile(src, dst)
    dst.chmod(0o600)
    return {"from": str(src), "to": str(dst), "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}


def _claude(sid: str, slug: str, name: str) -> list[dict]:
    out, rows = PRESERVE / name, []
    for gen in sorted((HOST_STATE / sid).glob("g*")):
        for f in LAUNCH_FILES:
            if (gen / f).exists():
                rows.append(_copy(gen / f, out / "launch" / gen.name / f))
    rows.append(_copy(CLAUDE_PROJECTS / slug / f"{sid}.jsonl", out / f"{sid}.jsonl"))
    return rows


def _worker() -> list[dict]:
    api, out = OpenCodeAPI.live(), PRESERVE / "worker-ses_df19c8d8"
    info = api.get(f"/api/session/{WORKER_SID}")
    messages = api.messages(WORKER_SID)
    export = api.get(f"/api/experimental/session/{WORKER_SID}/export")
    code, entries = api.call("GET", f"/api/experimental/session/{WORKER_SID}/instructions/entries")
    rows = []
    for fname, value in (("session.json", info), ("messages.json", messages), ("export.json", export),
                         ("instruction-entries.json", {"status": code, "value": entries})):
        p = write_json(out / fname, value)
        rows.append({"from": f"GET live OpenCode ({fname})", "to": str(p), "bytes": p.stat().st_size,
                     "sha256": sha256_file(p)})
    rows.append({"note": f"{len(messages)} messages; export holds "
                         f"{len(((export or {}).get('data') or {}).get('messages') or [])}"})
    return rows


def main() -> int:
    private_dir(PRESERVE)
    rows = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "conductor": _claude(CONDUCTOR_SID, CONDUCTOR_CWD_SLUG, "conductor-ef188884"),
            "manager": _claude(MANAGER_SID, MANAGER_CWD_SLUG, "manager-508a29a3"),
            "worker": _worker()}
    write_json(PRESERVE / "manifest.json", rows)
    for group in ("conductor", "manager", "worker"):
        for r in rows[group]:
            print(group, r.get("to", ""), r.get("bytes", ""), (r.get("sha256") or "")[:12], r.get("note", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
