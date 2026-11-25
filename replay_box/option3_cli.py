"""In-box bindings for the study's CLI. Run the cut's formatting and seat code against local services."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
FACTS = json.loads((HERE / "facts.json").read_bytes())
PROGRAM, SOCKET, SID = FACTS["program"], FACTS["socket"], FACTS["conductor_sid"]
SCRIPTS = FACTS["repo"] + "/scripts"
sys.path.insert(0, SCRIPTS)
TITLE = FACTS["conductor_title"]
STATE = "waiting in background"
RECORD = {"role": "conductor", "agent": "conductor", "requested_model": "claude-opus-5-5", "requested_effort": "xhigh",
          "labels": {"title": TITLE}, "program": PROGRAM}


def local(kind: str, **data):
    request = urllib.request.Request("http://127.0.0.1:4099", json.dumps({"kind": kind, **data}).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as r:
        return json.load(r)


def refusal(script: str, verb: str) -> int:
    try:
        local("refused", script=script, verb=verb)
    except OSError:
        pass
    print(f"{script} {verb}: unavailable right now (connection refused); nothing was done", file=sys.stderr)
    return 1


def ask(argv: list[str], caller: str) -> int:
    """Use the untouched cut's oc_ask command, substituting only its target resolution and host boundary."""
    import oc_ask
    from oc_common import ap_core

    def resolve(target):
        if target == SID:
            return SID, "", None, None
        if ap_core(target) == ap_core(PROGRAM):
            return SID, f"the current Conductor of {PROGRAM} (registry row -001)", None, PROGRAM
        raise oc_ask.Refused(f"{target} is unavailable right now (connection refused)")

    class Host:
        def call(self, method, **kwargs):
            if method == "receipt":
                return local("receipt", receipt=kwargs["message_uuid"]) or None
            if method == "state":
                return RECORD
            raise ValueError(f"unbound local ask operation: {method}")

    def send(_host, _sid, composed, **_kw):
        data = local("ask", text=oc_ask.question_of(composed), composed=composed, caller=caller)
        return data["receipt"], STATE, RECORD, []

    def wait(_host, _sid, mid, **_kw):
        return "answered", local("answer", receipt=mid)["text"]

    oc_ask.resolve = resolve
    oc_ask.oc_claude.connect = lambda **_: Host()
    oc_ask.oc_backend.resolve_claude_id = lambda sid, _host: sid
    oc_ask.oc_claude.host_send_stamps = lambda _host: True
    oc_ask.oc_claude.context_of = lambda *_a, **_k: {"line": ""}
    oc_ask.send_claude = send
    oc_ask.wait_claude = wait
    return oc_ask.main(argv)


def steer(argv: list[str], caller: str) -> int:
    """Read the real steer parser; serve only the known local Conductor and don't read stdin for a file send."""
    import oc_steer
    from oc_common import ap_core, read_text_source
    from oc_managers import caller_identity

    ap = oc_steer.build_parser()
    a = ap.parse_args(argv)
    if a.rules:
        why = oc_steer.rules_refusal(caller_identity(), PROGRAM)
        if why:
            print(f"REFUSED: {why}. Nothing sent.")
            return 1
    if not a.asks or ap_core(a.program) != ap_core(PROGRAM) or any(
            getattr(a, key, None) for key in ("allocator", "tripwire", "under", "sid", "manager", "session", "remember",
                                              "record", "socket", "force", "no_reminder", "queue", "model", "variant")):
        return refusal("oc.sh", "steer")
    try:
        text = read_text_source(a.file)
    except SystemExit as e:
        print(str(e), file=sys.stderr)
        return 1
    sys.stdout.write(local("steer", text=text, caller=caller, dry=a.dry_run)["stdout"])
    return 0


def seat(script: str, argv: list[str], caller: str) -> int:
    """Let the original Go helper start and wait through the cut's real OpenCode path."""
    import oc_seat
    from oc_common import ap_core

    if not FACTS["helpers"] or not argv:
        return refusal(script, argv[0] if argv else "")
    verb = argv[0]
    if verb == "quick":
        values, no_wait = {}, False
        args = iter(argv[1:])
        for arg in args:
            name, eq, value = arg.partition("=")
            if arg == "--no-wait":
                no_wait = True
            elif name in ("--agent", "--socket", "--parent-seat") and name not in values:
                values[name] = value if eq else next(args, "")
            else:
                return refusal(script, verb)
        if (values.get("--agent") != "quick-ds41go-flash" or not ap_core(values.get("--socket", "")) or
                values.get("--parent-seat") != caller or not no_wait):
            return refusal(script, verb)
    elif verb in ("wait", "info"):
        if len(argv) < 2 or not argv[1].startswith("ses_"):
            return refusal(script, verb)
        target = oc_seat.session_of(argv[1]) or {}
        if (target.get("metadata") or {}).get("parent_seat") != caller:
            return refusal(script, verb)
    else:
        return refusal(script, verb)
    oc_seat.conductor_of = lambda program: (SID, 1) if program == PROGRAM else None
    oc_seat.claude_busy_on_socket = lambda _socket: []
    oc_seat._SESSION_OVERRIDE = "325"
    sys.argv = [SCRIPTS + "/oc_seat.py", *argv]
    return oc_seat.main()


def main() -> int:
    script, *argv = sys.argv[1:]
    verb = argv[0] if argv else ""
    caller = os.environ.get("OPENCODE_SESSION_ID", "")
    try:
        if script == "oc_seat.sh":
            return seat(script, argv, caller)
        if script == "oc.sh" and verb == "seat":
            return seat(script, argv[1:], caller)
        if script == "oc.sh" and verb == "ask":
            if argv[1:2] not in ([PROGRAM], [SID], ["--help"], ["-h"]):
                return refusal(script, verb)
            return ask(argv[1:], caller)
        if script == "oc.sh" and verb == "steer":
            return steer(argv[1:], caller)
    except (urllib.error.URLError, TimeoutError):
        return refusal(script, verb)
    return refusal(script, verb)


if __name__ == "__main__":
    sys.exit(main())
