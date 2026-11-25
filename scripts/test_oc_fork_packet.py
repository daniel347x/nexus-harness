"""The gatherer's reads, deadlines and receipts, with no live services."""
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

import oc_fork_packet as f

TEXTS = {f.LAUNCH_DOCTRINE: "Launch doctrine for this fork\n"}

@pytest.fixture
def fake(tmp_path, monkeypatch):
    rules = tmp_path / "AGENTS.md"
    rules.write_text("Quick doctrine 🧭\n", encoding="utf-8")
    monkeypatch.setattr(f, "PACKET_DIR", tmp_path / "packets")
    monkeypatch.setattr(f, "READS", (replace(f.READS[0], target=str(rules)), *f.READS[1:]))
    state = SimpleNamespace(
        rules=rules, calls=[], opened=0, closed=0, commands={}, delay=0,
        notes={
            "[ap:8TRTVQ]": "Routing doctrine\n",
            "[ap:FWSV8B]": "Engagement guidelines\n",
            "[ap:XUWU84]": "Template\n## For the Manager\nSeed it\n\n## For the Conductor\nNot in the packet\n",
            "[ap:XSCRU6]": "Shapes\n",
            "[ap:51IP7G]": "Preamble\n#### §P5ab\nNot it\n#### §P5a · Seed rules\nTake this\n"
                           "##### Detail\nAlso this\n### Next part\nNot in the packet\n",
            "[ap:UM3CSW]": "Ladders\n",
        },
        peek="Project Maps\n[ap:MAP] One map\n",
    )

    class Workflowy:
        last_result = None

        async def __aenter__(self):
            state.opened += 1
            return self

        async def __aexit__(self, *exc):
            state.closed += 1

        async def call(self, family, verb, params):
            state.calls.append((family, verb, params))
            await asyncio.sleep(state.delay)
            if family == "node":
                value = state.notes[params["node_handle"]]
                return f"Node name\n{value}" if isinstance(value, str) else json.dumps(value)
            if isinstance(state.peek, BaseException):
                raise state.peek
            return state.peek

    def run(argv, *, timeout, capture_output, encoding, errors):
        assert argv[:2] == ["bash", str(f.OC_SH)]
        assert capture_output and encoding == "utf-8" and errors == "replace"
        assert 0 < timeout <= f.FORK_PACKET_WAIT_S
        args = tuple(argv[2:])
        state.calls.append(args)
        time.sleep(state.delay)
        value = state.commands.get(args, "Observation: " + " ".join(args) + "\n")
        if callable(value):
            value = value(timeout)
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, tuple):
            return subprocess.CompletedProcess(argv, value[0], value[1], value[2])
        return subprocess.CompletedProcess(argv, 0, value, "")

    monkeypatch.setattr(f, "WorkflowyHTTP", Workflowy)
    # Patch only the production module's subprocess use; child tests use the real Python launcher.
    monkeypatch.setattr(f, "subprocess", SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired))
    return state


def test_read_table():
    assert [(r.name, r.kind, r.target, r.cap) for r in f.READS] == [
        ("Quick worker rules", "file", "/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker/AGENTS.md", 40_000),
        ("🚦 PARALLEL PROGRAMS", "note", "[ap:8TRTVQ]", 24_000),
        ("PROGRAM ENGAGEMENT", "note", "[ap:FWSV8B]", 16_000),
        ("Running programs", "command", ("view", "--running", "--records"), 12_000),
        ("Recent programs", "command", ("view", "--recent", "30", "--records"), 24_000),
        ("Posture", "command", ("posture",), 16_000),
        ("Manager and host health", "command", ("managers",), 6_000),
        ("Codebook", "command", ("stamp", "--rows"), 12_000),
        ("QUICK PROGRAM, the Manager's part", "note", "[ap:XUWU84]", 40_000),
        ("Project Maps index", "peek", "289782c6", 6_000),
        ("Shape library", "note", "[ap:XSCRU6]", 20_000),
        ("Seed-advice rules", "note", "[ap:51IP7G]", 6_000),
        ("Seat ladders", "note", "[ap:UM3CSW]", 24_000),
        ("Launch doctrine", "text", "Launch doctrine", 24_000),
    ]
    assert [r.group for r in f.READS] == ["always"] + ["routing"] * 4 + ["launch"] * 9
    assert [r.fallback for r in f.READS] == [None] * 5 + [("usage",)] + [None] * 8
    assert (f.FORK_PACKET_WAIT_S, f.PACKET_CAP, f.GROUPS, f.LATER) == (
        120.0, 200_000, ("always", "routing", "launch"), ("routing", "launch"))
    assert f.CUT_ORDER == ("Seat ladders", "Shape library", "Recent programs", "QUICK PROGRAM, the Manager's part")


def test_always_group_reads_only_rules_and_keeps_file_bytes(fake):
    fake.rules.write_bytes("Quick doctrine 🧭\r\n\n".encode("utf-8"))
    pkt = f.gather("always")
    assert "Quick doctrine 🧭\r\n\n" in pkt.text
    assert "===== FIXED READS · always · gathered by your launch at " in pkt.text
    assert "· 1 of 1 items =====" in pkt.text
    assert list(pkt.parts) == ["always"] and pkt.parts["always"] == pkt.text
    assert fake.opened == 0 and fake.calls == []


def test_unknown_group_is_a_callers_error():
    with pytest.raises(ValueError, match="unknown packet group fork"):
        f.gather("fork")


def test_reads_run_beside_each_other_and_use_one_session(fake):
    fake.delay = 0.15
    # Prove all commands enter before any can finish, rather than relying only on wall time.
    commands = [r.target for r in f.READS if r.kind == "command"] + [("usage",)]
    barrier = threading.Barrier(len(commands))

    def overlap(timeout):
        barrier.wait(timeout=min(1, timeout))
        return "Command output\n"

    fake.commands = dict.fromkeys(commands, overlap)
    pkt = f.gather(texts=TEXTS)
    assert [r["status"] for r in pkt.summary["items"]] == ["ok"] * 14
    assert [r["group"] for r in pkt.summary["items"]] == [r.group for r in f.READS]
    assert list(pkt.parts) == ["always", "routing", "launch"]
    assert pkt.text == "\n\n".join(pkt.parts.values())
    assert "### 14 · Launch doctrine · the call that started you · written " in pkt.parts["launch"]
    assert pkt.summary["wall_ms"] < 650  # Not six sleeps plus asynchronous Workflowy reads.
    assert fake.opened == fake.closed == 1
    wf = [call for call in fake.calls if isinstance(call[-1], dict)]
    assert wf == [
        ("node", "read", {"node_handle": "[ap:8TRTVQ]", "max_lines": 0}),
        ("node", "read", {"node_handle": "[ap:FWSV8B]", "max_lines": 0}),
        ("node", "read", {"node_handle": "[ap:XUWU84]", "max_lines": 0}),
        ("anchor", "dock.peek", {"dock_handle": "289782c6"}),
        ("node", "read", {"node_handle": "[ap:XSCRU6]", "max_lines": 0}),
        ("node", "read", {"node_handle": "[ap:51IP7G]", "max_lines": 0}),
        ("node", "read", {"node_handle": "[ap:UM3CSW]", "max_lines": 0}),
    ]


def test_sections_use_their_exact_boundaries(fake):
    pkt = f.gather()
    assert "Template\n## For the Manager\nSeed it\n" in pkt.text
    assert "#### §P5a · Seed rules\nTake this\n##### Detail\nAlso this\n" in pkt.text
    for dropped in ("Not in the packet", "§P5ab", "Preamble", "### Next part"):
        assert dropped not in pkt.text
    assert f._section("#### §P5a\nKeep\n#### §P5b\nDrop\n", f.READS[11].section) == "#### §P5a\nKeep\n"


def test_independent_errors_and_missing_sections(fake):
    fake.commands[("managers",)] = (3, "not success", "host offline\nmore detail")
    fake.commands[("stamp", "--rows")] = ValueError("broken codebook\nmore detail")
    fake.notes["[ap:XSCRU6]"] = {"success": False, "error": {"message": "connection lost\nmore detail"}}
    fake.peek = RuntimeError("no connected Workflowy tab")
    fake.notes["[ap:XUWU84]"] = "Template without the ending"
    fake.notes["[ap:51IP7G]"] = "No seed section"
    fake.commands[("view", "--running", "--records")] = "invalid text \ud800\n"
    pkt = f.gather()
    items = pkt.summary["items"]
    assert items[3]["status"] == "error"
    assert [r["status"] for r in items[6:12]] == ["error", "error", "missing", "error", "error", "missing"]
    for detail in ("host offline", "broken codebook", "no connected Workflowy tab", "connection lost",
                   "read [ap:51IP7G] §P5a", "read [ap:XUWU84] (before ## For the Conductor)", "peek 289782c6 yourself"):
        assert detail in pkt.text
    assert "more detail" not in pkt.text
    assert "Ladders" in pkt.text


@pytest.mark.parametrize("posture", ["ok", "error", "timeout", "both miss"])
def test_usage_starts_beside_posture_and_is_only_used_on_a_miss(fake, posture):
    usage_started, posture_started = threading.Event(), threading.Event()
    fake.delay = 0

    def primary(timeout):
        posture_started.set()
        assert usage_started.wait(0.5)
        if posture == "timeout":
            time.sleep(timeout)
            raise subprocess.TimeoutExpired("posture", timeout)
        if posture != "ok":
            return 1, "", "posture's first error\nnot this line"
        return "Primary posture output\n"

    def usage(timeout):
        usage_started.set()
        assert posture_started.wait(0.5)
        return (2, "", "usage's first error\nnot this line") if posture == "both miss" else "Fallback quota output\n"

    fake.commands = {("usage",): usage, ("posture",): primary}
    pkt = f.gather(deadline_s=0.6)
    item = pkt.summary["items"][5]
    assert usage_started.is_set() and posture_started.is_set()
    assert item["fallback"]["used"] == (posture in {"error", "timeout"})
    if posture == "ok":
        assert "Primary posture output" in pkt.text
        assert "Fallback quota output" not in pkt.text
    elif posture == "both miss":
        assert item["status"] == item["fallback"]["status"] == "error"
        assert "`oc.sh posture` and `oc.sh usage`" in pkt.text
        assert "usage's first error" in pkt.text and "posture's first error" in pkt.text
    else:
        assert item["status"] == item["fallback"]["status"] == "ok"
        assert "Fallback quota output" in pkt.text
        assert "with every subscription's quota but not posture's bands or the status page's holds, spikes and order" in pkt.text
        assert ("failed (posture's first error)" if posture == "error" else "timed out at 0.6 s") in pkt.text
        assert "`oc.sh usage`, in place of `oc.sh posture`" in pkt.text
    assert "not this line" not in pkt.text


def test_subprocess_at_deadline_is_killed(fake, tmp_path, monkeypatch):
    # A disposable launcher, not oc.sh. Exec gives the sleeper the pid run() owns.
    launcher = tmp_path / "fake oc.sh"
    pid_file = tmp_path / "child.pid"
    launcher.write_text(f'printf "%s" "$$" > "{pid_file}"\nexec sleep 60\n', encoding="utf-8")
    monkeypatch.setattr(f, "OC_SH", launcher)
    monkeypatch.setattr(f, "READS", (f.READS[0], f.READS[3]))  # local rules, then one slow command
    finished = threading.Event()

    def run(*args, **kwargs):
        try:
            return subprocess.run(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(f.subprocess, "run", run)
    started = time.monotonic()
    pkt = f.gather(deadline_s=0.4)
    elapsed = time.monotonic() - started
    try:
        assert finished.wait(1)
        assert not Path(f"/proc/{pid_file.read_text()}").exists()
        assert 0.33 <= elapsed < 0.9
        assert pkt.summary["items"][1]["status"] == "timeout"
        assert "✗ timeout: timed out at 0.4 s: run `oc.sh view --running --records`" in pkt.text
        assert "Quick doctrine" in pkt.text
    finally:
        if pid_file.exists() and not finished.is_set():
            try:
                os.kill(int(pid_file.read_text()), 9)
            except ProcessLookupError:
                pass


def test_item_cap_counts_utf8_and_keeps_whole_lines(fake):
    row = "🧪" * 1000 + "\n"
    fake.rules.write_bytes((row * 12).encode("utf-8"))
    pkt = f.gather("always")
    item = pkt.summary["items"][0]
    assert item["status"] == "cut"
    assert item["bytes"] <= 40_000
    assert row * 9 + "[cut at 36.0 KB of 48.0: read the rest by " in pkt.text
    assert "| ✂ 36.0 of 48.0 KB |" in pkt.text


@pytest.mark.parametrize("cap", [216_000, 200_000])
def test_whole_packet_cuts_in_order_and_only_those_items(fake, cap, monkeypatch):
    texts = {}
    for read in f.READS:
        text = ("x" * 999 + "\n") * (read.cap // 1000)
        if read.kind == "text":
            texts[read.target] = "Launch doctrine, short\n"
        elif read.kind == "file":
            fake.rules.write_text(text, encoding="utf-8")
        elif read.kind == "command":
            fake.commands[read.target] = text
        elif read.kind == "peek":
            fake.peek = text
        else:
            fake.notes[read.target] = text
    fake.notes["[ap:XUWU84]"] += "## For the Conductor\n"
    p5a = "#### §P5a\n"
    fake.notes["[ap:51IP7G]"] = p5a + fake.notes["[ap:51IP7G]"][len(p5a.encode()):] + "#### §P5b\n"
    monkeypatch.setattr(f, "PACKET_CAP", cap)
    render = f._render
    seen = []

    def track(*args):
        seen.append(args[-1].copy())
        return render(*args)

    monkeypatch.setattr(f, "_render", track)
    pkt = f.gather(texts=texts)
    order = [next(i for i, read in enumerate(f.READS, 1) if read.name == name) for name in f.CUT_ORDER]
    assert order == [13, 11, 5, 9]
    assert len(pkt.text.encode("utf-8")) == pkt.summary["bytes"] <= cap
    assert seen == [set(order[:i]) for i in range(len(seen))]
    assert len(seen) == (5 if cap == 200_000 else 4)
    for i, (item, read) in enumerate(zip(pkt.summary["items"], f.READS), 1):
        if i in seen[-1]:
            assert item["status"] == "cut"
            assert item["bytes"] <= read.cap // 2
        else:
            assert item["status"] == "ok"
            assert item["bytes"] == (len(texts[read.target]) if read.kind == "text" else read.cap)


def test_gather_internal_failure_gives_full_unavailable_frame(fake, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("internal fault\ntrace")

    monkeypatch.setattr(f, "run_bounded", broken)
    pkt = f.gather(texts=TEXTS)
    assert [r["status"] for r in pkt.summary["items"]] == ["missing"] * 13 + ["ok"]   # its own text never fails
    for group, n, of in (("always", 0, 1), ("routing", 0, 4), ("launch", 1, 9)):
        assert f"FIXED READS · {group} · " in pkt.parts[group] and f"· {n} of {of} items =====" in pkt.parts[group]
    assert "internal fault" in pkt.text and "trace" not in pkt.text
    assert "oc.sh posture" in pkt.text and "oc.sh usage" in pkt.text


def test_begin_returns_a_gathered_packet(fake):
    pkt = f.begin("always", deadline_s=1).result()
    assert pkt.summary["items"][0]["status"] == "ok"


def test_begin_renders_the_starters_texts_given_late(fake):
    pending = f.begin(("routing", "launch"), deadline_s=1)
    pkt = pending.result(TEXTS)
    assert list(pkt.parts) == ["routing", "launch"]
    assert "Launch doctrine for this fork" in pkt.parts["launch"]
    assert "Launch doctrine for this fork" not in pkt.parts["routing"]
    assert "its starter supplied no text" in pending.result().parts["launch"]


def test_begin_catches_exception_in_gatherer(monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("gather thread failed")

    monkeypatch.setattr(f, "_outcomes", broken)
    pkt = f.begin("always", deadline_s=1).result()
    assert "gather thread failed" in pkt.text


def test_begin_returns_unavailable_at_deadline_plus_two(monkeypatch):
    release = threading.Event()

    def stalled(groups, deadline_s):
        release.wait()
        raise RuntimeError("late packet")

    monkeypatch.setattr(f, "_outcomes", stalled)
    try:
        started = time.monotonic()
        pending = f.begin("always", deadline_s=0.05)
        assert "the gather overran its deadline" in pending.result(TEXTS).text
        assert 2.0 <= time.monotonic() - started < 2.55
    finally:
        release.set()


def test_single_flight_reuses_each_item_with_its_time_and_expires(fake):
    fake.delay = 0.08
    barrier = threading.Barrier(2)

    def gather():
        barrier.wait(timeout=2)
        return f.gather(texts=TEXTS)

    with ThreadPoolExecutor(2) as pool:
        packets = pool.submit(gather), pool.submit(gather)
        a, b = (p.result(timeout=4) for p in packets)
    assert a.summary["items"] == b.summary["items"]
    assert all(r["status"] == "ok" for r in a.summary["items"])
    assert Counter(c for c in fake.calls if not isinstance(c[-1], dict)) == Counter(
        [r.target for r in f.READS if r.kind == "command"] + [("usage",)])
    assert sum(isinstance(c[-1], dict) for c in fake.calls) == 7
    assert re.findall(r"gathered (\d\d:\d\d:\d\d) UTC", a.text) == re.findall(r"gathered (\d\d:\d\d:\d\d) UTC", b.text)
    paths = list((f.PACKET_DIR / "cache").glob("*.json"))
    assert len(paths) == 14
    path = next(p for p in paths if "Observation: posture" in p.read_text(encoding="utf-8"))
    prior = json.loads(path.read_text(encoding="utf-8"))
    older = time.time() - 70
    path.write_text(json.dumps({**prior, "at": older}), encoding="utf-8")
    fake.calls.clear()
    pkt = f.gather()
    clock = datetime.fromtimestamp(older, timezone.utc).strftime("%H:%M:%S")
    assert f"### 6 · Posture · `oc.sh posture` · gathered {clock} UTC" in pkt.text
    assert not fake.calls
    path.write_text(json.dumps({**prior, "at": time.time() - 91}), encoding="utf-8")
    fake.calls.clear()
    assert f.gather().summary["items"][5]["status"] == "ok"
    assert fake.calls == [("posture",)]


def test_single_flight_does_not_repeat_a_command_that_timed_out(fake):
    entered = threading.Event()
    command = ("view", "--running", "--records")

    def time_out(timeout):
        entered.set()
        time.sleep(timeout)
        raise subprocess.TimeoutExpired(command, timeout)

    fake.commands[command] = time_out
    first = f.begin(deadline_s=0.45)
    assert entered.wait(1)
    second = f.begin(deadline_s=1.5)
    assert first.result().summary["items"][3]["status"] == "timeout"
    assert second.result().summary["items"][3]["status"] == "timeout"
    assert fake.calls.count(command) == 1


def test_render_and_scalar_label(fake):
    from claude_headless.host import validate_labels

    fake.peek = RuntimeError("no connected Workflowy tab")
    pkt = f.gather(texts=TEXTS)
    s = pkt.summary
    assert re.match(r"===== FIXED READS · always · gathered by your launch at \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC · 1 of 1 items =====\n", pkt.text)
    assert re.match(r"===== FIXED READS · launch · gathered by your launch at [-\d :]+ UTC · 8 of 9 items =====\n",
                    pkt.parts["launch"])
    for part in pkt.parts.values():
        assert part.endswith("===== END OF FIXED READS =====") and f.FRAME in part
        assert "| # | Read | Source | Gathered (UTC) | Size |" in part
    assert re.findall(r"^\| (\d+) \|", pkt.text, re.MULTILINE) == list(map(str, range(1, 15)))
    assert " | `289782c6` (Dock peek) | ✗ error: no connected Workflowy tab: peek 289782c6 yourself | — |" in pkt.text
    assert re.search(r"^### 4 · Running programs · `oc\.sh view --running --records` · gathered \d\d:\d\d:\d\d UTC$", pkt.text, re.MULTILINE)
    assert s["bytes"] == len(pkt.text.encode("utf-8")) and s["est_tokens"] == s["bytes"] // 4
    assert pkt.label.startswith("always+routing+launch · ")
    assert pkt.label.endswith(" · ok 13 · cut — · missing 10")
    assert len(pkt.label) < 200 and len(pkt.label.splitlines()) == 1
    assert validate_labels({"fork_packet": pkt.label}) == {"fork_packet": pkt.label}


def test_save_writes_each_group_then_its_receipt_and_prunes_whole_forks(fake, monkeypatch):
    pkt = f.gather(texts=TEXTS)
    f.PACKET_DIR.mkdir(parents=True, exist_ok=True)
    for n in range(301):
        for name in (f"old-{n:03}.json", f"old-{n:03}.routing.md", f"old-{n:03}.launch.md", f"old-{n:03}.md"):
            path = f.PACKET_DIR / name
            path.write_text("old", encoding="utf-8")
            os.utime(path, (n, n))
    path = Path(pkt.save("cc-example"))
    assert path == f.PACKET_DIR / "cc-example.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    for group in f.GROUPS:
        saved = f.PACKET_DIR / f"cc-example.{group}.md"
        assert saved.read_bytes() == pkt.parts[group].encode("utf-8")
        assert receipt["files"][group] == {"path": str(saved), "bytes": saved.stat().st_size,
                                           "items": [r.name for r in f.READS if r.group == group]}
    assert receipt["fork"] == "cc-example"
    assert [(r["name"], r["group"]) for r in receipt["items"]] == [(r.name, r.group) for r in f.READS]
    assert receipt["items"][0]["sha256"] == sha256(fake.rules.read_bytes()).hexdigest()
    assert len(list(f.PACKET_DIR.glob("*.json"))) == 300
    assert not list(f.PACKET_DIR.glob("old-001.*"))    # the oldest fork goes whole
    assert len(list(f.PACKET_DIR.glob("old-002.*"))) == 4
    assert f.wait_saved("cc-example", time.monotonic()) == receipt

    def refuses(*a, **kw):
        raise PermissionError("cannot write")

    monkeypatch.setattr(f.mark_files, "publish", refuses)
    assert pkt.save("ses_example") is None
    assert pkt.save("../escape") is None


def test_wait_saved_polls_until_the_receipt_lands_or_the_deadline(fake):
    clock = [0.0]
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        clock[0] += seconds
        if len(naps) == 3:
            f.gather("always").save("cc-late")

    receipt = f.wait_saved("cc-late", 10, clock=lambda: clock[0], sleep=sleep)
    assert receipt["fork"] == "cc-late" and naps == [f.SAVED_POLL_S] * 3
    naps.clear()
    start = clock[0]
    assert f.wait_saved("cc-never", start + 1.2, clock=lambda: clock[0], sleep=sleep) is None
    assert naps and abs(sum(naps) - 1.2) < 1e-9
    assert f.wait_saved("../x", 10) is None


def test_save_when_ready_saves_after_the_gather_with_the_starters_texts(fake):
    pending = f.begin(deadline_s=1)
    thread = f.save_when_ready(pending, "cc-saver", TEXTS)
    thread.join(5)
    assert not thread.is_alive()
    launch = (f.PACKET_DIR / "cc-saver.launch.md").read_text(encoding="utf-8")
    assert "Launch doctrine for this fork" in launch and "Seat ladders" in launch
    assert (f.PACKET_DIR / "cc-saver.routing.md").is_file() and (f.PACKET_DIR / "cc-saver.json").is_file()


def test_menu_lists_every_held_back_read_with_its_groups_file():
    menu = f.menu("cc-m")
    rows = menu.splitlines()[2:]
    assert len(rows) == 13
    assert rows[0] == f"| 2 | 🚦 PARALLEL PROGRAMS | routing | ≤ 24 KB | `{f.PACKET_DIR}/cc-m.routing.md` |"
    assert rows[-1] == f"| 14 | Launch doctrine | launch | ≤ 24 KB | `{f.PACKET_DIR}/cc-m.launch.md` |"
    assert "Quick worker rules" not in menu


# A fresh interpreter must exit normally while real WorkflowyHTTP is inside
# either of its to_thread calls. Only http.client I/O and credentials are faked.
CHILD = textwrap.dedent("""\
    import concurrent.futures, http.client, json, os, sys, threading, time
    from pathlib import Path
    import oc_fork_packet as f

    phase, mode, cache = sys.argv[1:]
    f.PACKET_DIR = Path(cache)
    f.READS = (f.READS[1], f.READS[10], f.READS[12])
    os.environ["WORKFLOWY_BROKER_TOKEN"] = "fake token"
    os.environ["WORKFLOWY_MCP_URL"] = "http://not-a-live-service.invalid/mcp"
    stalled = threading.Event()

    class Reply:
        status = 200
        def __init__(self, body):
            self.body = body
        def getheader(self, key, default=None):
            return "fake-session" if key == "Mcp-Session-Id" else default
        def read(self):
            return json.dumps(self.body).encode()

    class Connection:
        def __init__(self, *a, **kw):
            pass
        def request(self, method, path, body=None, headers=None):
            call = json.loads(body) if body else {}
            rpc = call.get("method")
            if method == "DELETE":
                if phase == "cleanup":
                    stalled.set()
                    threading.Event().wait()
                answer = {}
            elif rpc == "initialize":
                answer = {"protocolVersion": "2025-03-26"}
            elif rpc == "tools/call":
                handle = call["params"]["arguments"]["params"]["node_handle"]
                if phase == "request" and handle == "[ap:XSCRU6]":
                    stalled.set()
                    threading.Event().wait()
                answer = {"content": [{"type": "text", "text": "Name\\nRead " + handle}]}
            else:
                answer = {}
            self.response = Reply({"id": call.get("id"), "result": answer})
        def getresponse(self):
            return self.response
        def close(self):
            pass

    http.client.HTTPConnection = Connection
    if mode == "control":
        f._DaemonExecutor = concurrent.futures.ThreadPoolExecutor
    started = time.monotonic()
    pending = f.begin(deadline_s=0.55 if mode == "result" else 30)
    assert stalled.wait(2), "the fake never reached its blocking I/O"
    print("stalled " + phase, flush=True)
    if mode == "result":
        pkt = pending.result()
        print(json.dumps({"elapsed": time.monotonic() - started, "text": pkt.text, "summary": pkt.summary}), flush=True)
    else:
        # Refuse the simulated launch without even waiting for Pending.result().
        raise SystemExit(19)
    """)


@pytest.mark.parametrize("phase", ["request", "cleanup"])
@pytest.mark.parametrize("mode", ["result", "refuse"])
def test_stalled_workflowy_preserves_siblings_and_cannot_hold_process_open(tmp_path, phase, mode):
    child = subprocess.run([sys.executable, "-c", CHILD, phase, mode, str(tmp_path)],
                           cwd=Path(f.__file__).parent, capture_output=True, text=True, timeout=4)
    assert child.returncode == (0 if mode == "result" else 19), child.stderr
    first, _, outcome = child.stdout.partition("\n")
    assert first == f"stalled {phase}"
    if mode == "result":
        data = json.loads(outcome)
        summary = data["summary"]
        assert 0.48 <= data["elapsed"] <= 0.95
        assert 480 <= summary["wall_ms"] <= 850
        assert "Read [ap:8TRTVQ]" in data["text"]
        if phase == "request":
            assert [row["status"] for row in summary["items"]] == ["ok", "timeout", "timeout"]
            assert "✗ timeout" in data["text"] and "read [ap:UM3CSW]" in data["text"]
        else:
            assert [row["status"] for row in summary["items"]] == ["ok", "ok", "ok"]
            assert "Read [ap:UM3CSW]" in data["text"]


def test_plain_executor_would_hold_process_open_at_cleanup(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        subprocess.run([sys.executable, "-c", CHILD, "cleanup", "control", str(tmp_path)],
                       cwd=Path(f.__file__).parent, capture_output=True, timeout=2.5)
    assert exc.value.stdout == b"stalled cleanup\n"
