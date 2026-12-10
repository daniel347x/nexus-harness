"""Boom accounts, one reusable gathering, the shared automatic-update policy, and the tool mode's numbers.

All clocks in this module are epoch seconds. Writer/run state transitions belong
to oc_view_run, not to this store. Cache.touch records a real cache request and
offers the throttled, global seven-day sweep; observation of new messages does
not touch a cache. Ordinary successful operations print nothing.

The boom's history (contract [ap:NO3P6I] §1.4): every answered question also has one slim record,
``questions/‹run id›.json`` (question, answer, who asked, its answer nodes), written at publication and
never swept or replaced; the heavy entry beside it (cut, manifest, fingerprints) still ages out.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import time

import mark_files


POLICY = "boom-one-r7"
ROOT = Path.home() / ".local/state/opencode-companion/view-summaries/v2"
SCRATCH = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/boom-research")
HOUR = 3600
DAY = 24 * HOUR
IDLE_SECONDS = 7 * DAY
SWEEP_SECONDS = 6 * HOUR
TERMINAL = {"ready", "failed", "cancelled"}
# Real Opus tokens run about 1.7x characters/4 on program evidence (the boom's own
# receipts): characters / 2.2 is the estimate. At or under the budget the writer
# reads the whole packet; over it the gatherer selects, aiming at the selection
# target (less only what the writer's frame leaves under the ceiling). No writer
# prompt is ever sent over the ceiling.
CHARS_PER_TOKEN = 2.2
BUDGET_TOKENS = 300_000
SELECTION_TOKENS = 450_000
CEILING_TOKENS = 700_000
MAX_DELTAS = 3
# A follow-up: the combiner sees the newest stored questions (one per distinct words) with their whole answers;
# the related ones it picks are attached verbatim. Dan's own newest THREAD_HUMAN_RESERVE questions are offered too
# when a prompt author's questions (--prompt-author) have pushed them out of that window, so a run of an author's
# questions never hides his antecedent.
THREAD_WINDOW = 10
THREAD_HUMAN_RESERVE = 3
# Tool mode (every question; --tools SIZE sets its size): the size is the direct budget D; the gatherer's selection aim is 0.8·D and the
# answering agent's first message never exceeds the ceiling 1.5·D. The answering seat's context target is the
# ceiling plus about 150K of working room (some 18 lookups), over its window. A cost knob, never part of a key.
TOOL_SIZES = {"small": 60_000, "medium": 150_000, "large": 250_000}
TOOL_DEFAULT_SIZE = "large"
TOOL_MIN_TOKENS, TOOL_MAX_TOKENS = 30_000, 300_000
ANSWER_ROOM_TOKENS = 150_000
ANSWER_WINDOW_TOKENS = 1_000_000
# A tool-mode follow-up: under the guard (the ten candidates' questions and whole answers) the combiner selects;
# over it all ten go to the gatherer, each answer over ELIDE_CHARS shown as its head and tail around its path.
THREAD_GUARD_TOKENS = 80_000
ELIDE_CHARS = 4_000
ELIDE_HEAD = 2_500
ELIDE_TAIL = 1_000
# The boom's history ([ap:NO3P6I] §1.4–1.6): one slim record per answered question, never swept; the answer node's
# title; `--asked`'s default row count; the older records offered to the gatherer beyond the newest ten.
QUESTIONS = "questions"
QUESTION_VERSION = 1
BACKFILL_MARK = ".backfill"
RECORD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
ANSWER_TITLE = "🧾 Answer ·"
ANSWER_TITLE_WORDS = 60
ASKED_LIMIT = 10
ASKED_PREVIEW = 100
OLDER_QUESTIONS = 40
# A question asked again ([ap:NO3P6I] §1.8): within the hour of its stored answer (or of the last check that found its
# records unchanged) the stored answer; later, a delta on it when the records changed, else the stored answer with
# UNCHANGED_LINE. A delta's changes go inline whole up to DELTA_INLINE_TOKENS (E2 [ap:X2YFT0]: about 50K), past it
# as a file with their table of contents inline; past the size's ceiling C a full build replaces the delta.
UNCHANGED_LINE = "Nothing in the program's records has changed since this answer ({when})."
DELTA_INLINE_TOKENS = 50_000


def opus_tokens(value):
    """Estimated Opus tokens for a text (or a character count)."""
    count = value if isinstance(value, int) else len(value or "")
    return math.ceil(count / CHARS_PER_TOKEN)


# @beacon[
#   id=oc-view-cache@tool_numbers,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The tool mode's numbers for one --tools SIZE (small 60K, medium 150K, large 250K the default, or a token count from 30K to 300K such as 180K): the direct budget D, the selection aim 0.8·D and the ceiling 1.5·D in tokens, and the answering seat's context target (the ceiling plus 150K of working room over a 1M window); anything else raises ValueError naming the valid forms.,
# ]
def tool_numbers(size=None):
    """{"size", "budget", "selection", "ceiling", "target"} for one --tools SIZE.

    SIZE is small, medium or large (None, the flag without a value, is large), or a token count from 30K to
    300K: 180K, 180k, 180000 (an int is a count). `size` is the normalized label (large, 180K); the budget D,
    the selection aim 0.8·D and the ceiling 1.5·D are tokens; `target` is the answering seat's context fraction,
    (ceiling + ANSWER_ROOM_TOKENS) / ANSWER_WINDOW_TOKENS (for another window, divide by that one instead).
    Anything else raises ValueError naming the valid forms (an argparse type turns it into the flag's error)."""
    if size is None:
        size = TOOL_DEFAULT_SIZE
    word = size.strip().lower() if isinstance(size, str) else None
    if word in TOOL_SIZES:
        label, budget = word, TOOL_SIZES[word]
    else:
        if isinstance(size, int) and not isinstance(size, bool):
            budget = size
        else:
            match = re.fullmatch(r"([0-9]+)(k?)", word or "")
            budget = int(match.group(1)) * (1000 if match.group(2) else 1) if match else None
        if budget is None or not TOOL_MIN_TOKENS <= budget <= TOOL_MAX_TOKENS:
            words = ", ".join(f"{name} ({tokens // 1000}K{', the default' if name == TOOL_DEFAULT_SIZE else ''})"
                              for name, tokens in TOOL_SIZES.items())
            raise ValueError(f"invalid size {size!r}: use {words}, or a token count from {TOOL_MIN_TOKENS // 1000}K "
                             f"to {TOOL_MAX_TOKENS // 1000}K, written 180K, 180k or 180000")
        label = f"{budget // 1000}K" if budget % 1000 == 0 else str(budget)
    ceiling = budget * 3 // 2
    return {"size": label, "budget": budget, "selection": budget * 4 // 5, "ceiling": ceiling,
            "target": (ceiling + ANSWER_ROOM_TOKENS) / ANSWER_WINDOW_TOKENS}


def normalize_hint(text):
    """One normalization for --hint, --hint-file PATH and --hint-file -: line endings become LF and
    trailing newlines go, so the same words make one key whichever way they arrived."""
    if text is None:
        return None
    return str(text).replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")


def effective_hint(text):
    """Whitespace-only is absent (the standing account); otherwise the normalized question is identity."""
    text = normalize_hint(text)
    return text if text is not None and text.strip() else None


# @beacon[
#   id=oc-view-cache@account_key,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The one identity of a boom answer: SHA-256 of program and question, plus a follow-up's attached earlier-question keys in order; a tool-mode answer ends with the tools marker (so the ordinary answer to the same words is never a tool question's hit, and the size never splits a key) and its thread may be the bypass's all-offered keys; ordinary keys are byte-identical to before tool mode.,
# ]
def account_key(program_uuid, hint, thread=None, tools=False):
    """One account per program x question: full SHA-256 of compact UTF-8 JSON, independent of the
    writer and of how the account is built (direct or gathered). The empty question is the standing key.
    A follow-up's key adds the keys of the earlier questions attached to it, in order, so the same words
    in another thread never share an answer; with none attached it is the question's own key.

    A tool-mode answer (`tools` truthy: True or the run's tool_numbers) ends with the "tools" marker:
    [program, question, "tools"] (none attached, or the combiner failed), [program, question, keys, "tools"]
    (selected), [program, question, {"all": keys}, "tools"] (the bypass: every candidate offered, so the key
    never depends on what the gatherer later picks). Without it the ordinary answer to the same words would be
    a hit for a tool question. The size is not part of any key; ordinary keys are unchanged."""
    if isinstance(thread, dict):
        if set(thread) != {"all"}:
            raise ValueError("a bypass thread is {'all': [the offered keys]}")
        keys = list(thread["all"] or [])
        attached = [{"all": keys}] if keys else []
    else:
        attached = [list(thread)] if thread else []
    value = [program_uuid, effective_hint(hint)] + attached + (["tools"] if tools else [])
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


# Who is Dan ([ap:NO3P6I] §1.5): his Manager and its forks, and a caller with no session (a terminal, the App).
DAN_ASKERS = frozenset({"manager", "fork", "unknown"})


# @beacon[
#   id=oc-view-cache@agent_asker,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Who is Dan for the boom ([ap:NO3P6I] §1.5): his Manager, its forks and a caller with no session (DAN_ASKERS), and every legacy unmarked question; any other asker kind is an agent's, returned as its kind and, when its program is known, whether it is this program's own, for the who-asked marks, the selector and the briefs; an entry's promptAuthor marker decides a prompt author's question, so Dan's claim wins.,
# ]
def agent_asker(asker, *, prompt_author=None):
    """Who asked a stored question when it was an agent, not Dan (contract [ap:NO3P6I] §1.5): {"kind"} plus "own" (the
    asker's program is this one) when its program is known; None when Dan asked it. `asker` is the stored
    {kind, session, runtime, program, own} (oc_view_run.asker_of); `manager`, `fork` and `unknown` are Dan's, and so
    is a legacy question with no asker. `prompt_author`, when given, is an entry's promptAuthor marker and decides a
    prompt author's question on its own: an answer Dan asked for or already holds is his, though its asker says
    prompt_author (oc_view_run._entry_after). A slim record has no marker and goes by its asker."""
    asker = asker if isinstance(asker, dict) else {}
    kind = "prompt_author" if prompt_author else asker.get("kind")
    if not kind or kind in DAN_ASKERS or (kind == "prompt_author" and prompt_author is False):
        return None
    return {"kind": str(kind), **({"own": bool(asker.get("own"))} if asker.get("program") else {})}


# @beacon[
#   id=oc-view-cache@earlier_questions,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The follow-up combiner's candidates: the program's newest stored questions with a usable answer, one per distinct words (the newest answer, either mode), never these words, oldest first by (answered, key); a question once stored standalone joins the shared history like any other; the window is the newest ten, plus Dan's own newest three when agents' questions pushed them out (legacy, unmarked history is Dan's, so it is unchanged); each row says who asked those words when no entry for them is Dan's (asker: agent_asker's kind and own; promptAuthor when that agent is the prompt author).,
# ]
def earlier_questions(entries, hint, limit=THREAD_WINDOW, reserve=THREAD_HUMAN_RESERVE):
    """The program's newest stored questions with a usable answer, oldest first, one per distinct words: the
    newest usable answer to them, whichever mode wrote it (an ordinary answer, a tool answer, the same words in
    another thread). Never this question's own words (the same words asked again are the same question, not an
    earlier one in its thread); a stored `standalone` mark (the retired --standalone) no longer keeps a question
    out: every question joins the program's shared history. The limit counts distinct words.

    Words are Dan's when any usable entry for them is Dan's (agent_asker: his Manager, its forks, a terminal, and
    every legacy entry with no asker and no promptAuthor marker). Otherwise the row says who asked: "asker", the
    newest entry's {"kind", "own"?}, and "promptAuthor" True when that agent is the program's prompt author; a
    row of Dan's has "asker" None and "promptAuthor" False. Beside the newest `limit`, Dan's own newest `reserve`
    words are kept, so more than `limit` recent agent questions never crowd his antecedents out; with none the
    reserve is inside the window and the rows are exactly the window. The order, (answered at, key), is
    deterministic, so the same entries always give the same candidates (the follow-up decision kept per words
    depends on it)."""
    hint = effective_hint(hint)
    newest, dans = {}, set()
    for key, entry in entries.items():
        words = effective_hint(entry.get("hint"))
        if not _usable(entry) or words in (None, hint):
            continue
        if agent_asker(entry.get("asker"), prompt_author=bool(entry.get("promptAuthor"))) is None:
            dans.add(words)
        row = {"key": key, "hint": words, "at": _generation(entry), "entry": entry}
        if words not in newest or (row["at"], row["key"]) > (newest[words]["at"], newest[words]["key"]):
            newest[words] = row
    rows = sorted(newest.values(), key=lambda row: (row["at"], row["key"]))
    if not limit:
        return []
    for row in rows:
        entry = row["entry"]
        row["asker"] = None if row["hint"] in dans else \
            agent_asker(entry.get("asker"), prompt_author=bool(entry.get("promptAuthor")))
        row["promptAuthor"] = (row["asker"] or {}).get("kind") == "prompt_author"
    kept = {row["key"] for row in rows[-limit:]}
    if reserve:
        kept |= {row["key"] for row in [row for row in rows if row["asker"] is None][-reserve:]}
    return [row for row in rows if row["key"] in kept]


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _json(path):
    state, value, _error = mark_files.read_document(path)
    return value if state == "ok" and isinstance(value, dict) else None


def _publish_json(path, value):
    # Reuse the existing verified, unique-temp atomic byte publisher. A failed
    # write raises; a cache publication must not be reported as a successful hit.
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    mark_files.publish(path, data)


@contextmanager
def _flock(path, blocking=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield fd
    finally:
        os.close(fd)


def _usable(entry):
    account = (entry or {}).get("account")
    return (isinstance(account, dict) and account.get("status", "ready") == "ready"
            and isinstance(account.get("text"), str) and bool(account["text"].strip()))


def _generation(entry):
    return _number((entry.get("account") or {}).get("at")) or 0


def _newest(candidates):
    return max(candidates, key=lambda key: (_generation(candidates[key]), key), default=None)


def newest_standing(entries):
    """The key of the newest usable standing (unhinted) account of any build or earlier mode, or None: what a tool
    question shows while its answer builds when its words have no ordinary answer ([ap:GMOCN3] §2.3)."""
    return _newest({key: entry for key, entry in entries.items()
                    if _usable(entry) and effective_hint(entry.get("hint")) is None})


def _fallback(entries):
    """The newest standing (unhinted) account of any build or earlier mode, else the newest of any kind (what the
    standing account's own request shows while its first build runs)."""
    return newest_standing(entries) or _newest({key: entry for key, entry in entries.items() if _usable(entry)})


# ----------------------------------------------------------------------------- the boom's history (§1.2–1.5)

def record_id(key, entry) -> str:
    """The slim record id of a stored question entry: the record it names (`record`, written at publication; a
    run's later publication cycle is ‹run›-N), else the run its account or build names, else legacy-‹key, 24›."""
    entry = entry or {}
    for value in (entry.get("record"), (entry.get("account") or {}).get("runId"), (entry.get("build") or {}).get("runId")):
        if isinstance(value, str) and RECORD_ID.fullmatch(value):
            return value
    return "legacy-" + str(key)[:24]


def is_partial(account) -> bool:
    """A tool answer labelled partial by its answering agent (oc_view_answer: `Partial answer —`)."""
    account = account or {}
    return bool((account.get("answerer") or {}).get("partialReason")) or \
        str(account.get("text") or "").startswith("Partial answer —")


def question_record(*, record, program, key, question, answer, asked_at, answered_at, asker, partial=False):
    """One slim record ([ap:NO3P6I] §1.4): {v, runId, program, key, question, answer, askedAt, answeredAt, asker,
    nodes, size, partial}; `asker` is {kind, session, runtime, program, own} (§1.5); nodes start empty."""
    asker = asker or {}
    return {"v": QUESTION_VERSION, "runId": record, "program": program, "key": key, "question": question,
            "answer": answer, "askedAt": _number(asked_at), "answeredAt": _number(answered_at),
            "asker": {"kind": asker.get("kind") or "unknown", "session": asker.get("session"),
                      "runtime": asker.get("runtime"), "program": asker.get("program"), "own": bool(asker.get("own"))},
            "nodes": [], "size": len(answer or ""), "partial": bool(partial)}


def legacy_record(program, key, entry, receipt=None):
    """The backfill's slim record for a stored question entry that has none: the asker the entry names (since the
    history), else the legacy rule (prompt_author when marked, else manager: unmarked history is Dan's) with its
    receipt's session if any."""
    account, receipt = entry["account"], receipt or {}
    asker = entry.get("asker") if isinstance(entry.get("asker"), dict) else {
        "kind": "prompt_author" if entry.get("promptAuthor") else "manager",
        "session": receipt.get("callerSession"), "runtime": receipt.get("callerRuntime")}
    return question_record(record=record_id(key, entry), program=program, key=key,
                           question=effective_hint(entry.get("hint")), answer=account["text"],
                           asked_at=receipt.get("startedAt"), answered_at=account.get("at"), asker=asker,
                           partial=is_partial(account))


def _record(value):
    """A readable slim record, or None."""
    if (isinstance(value, dict) and isinstance(value.get("runId"), str) and RECORD_ID.fullmatch(value["runId"])
            and isinstance(value.get("question"), str) and isinstance(value.get("answer"), str)):
        if not isinstance(value.get("nodes"), list):
            value["nodes"] = []
        return value
    return None


def utc_minute(at) -> str:
    """`YYYY-MM-DD HH:MM`Z, the history's one clock."""
    try:
        return datetime.fromtimestamp(float(at), timezone.utc).strftime("%Y-%m-%d %H:%M") + "Z"
    except (TypeError, ValueError, OverflowError, OSError):
        return "unknown time"


def answer_size(characters) -> str:
    """An answer's size in characters, e.g. 950, 8.4K, 1.2M."""
    count = int(characters or 0)
    return str(count) if count < 1000 else f"{count / 1000:.1f}K" if count < 1_000_000 else f"{count / 1_000_000:.1f}M"


def asker_text(asker, *, short=False) -> str:
    """`‹kind›[ own][ ‹session›]`; `short=True` omits the session id for compact `--asked` rows."""
    asker = asker or {}
    session = "" if short else str(asker.get("session") or "")
    return ((asker.get("kind") or "unknown") + (" own" if asker.get("own") else "")
            + (" " + session if session else ""))


def asked_row(record) -> str:
    """One `--asked` row ([ap:NO3P6I] §1.2): run id · answered · asker · the question's first ASKED_PREVIEW chars ·
    the answer's size · its first node or `no node`."""
    question = " ".join(str(record.get("question") or "").split())
    nodes = [row["ap"] for row in record.get("nodes") or [] if isinstance(row, dict) and row.get("ap")]
    size = record.get("size") if isinstance(record.get("size"), int) else len(record.get("answer") or "")
    return " · ".join([str(record.get("runId")), utc_minute(record.get("answeredAt")), asker_text(record.get("asker"), short=True),
                       '"' + question[:ASKED_PREVIEW] + ("…" if len(question) > ASKED_PREVIEW else "") + '"', answer_size(size),
                       nodes[0] if nodes else "no node"])


def answer_title(record) -> str:
    """The answer node's title: `🧾 Answer · ‹run id› · ‹the question's first words›`, the words at most 60
    characters, cut at a word boundary, `…` when cut."""
    words = " ".join(str(record.get("question") or "").split())
    if len(words) > ANSWER_TITLE_WORDS:
        cut = words[:ANSWER_TITLE_WORDS - 1]
        if words[ANSWER_TITLE_WORDS - 1] != " " and " " in cut:
            cut = cut[:cut.rfind(" ")]
        words = cut.rstrip() + "…"
    return f"{ANSWER_TITLE} {record['runId']} · {words}"


def answer_header(record, program) -> str:
    """`Run ‹id› · answered ‹YYYY-MM-DD HH:MM›Z · asked by ‹asker› · program ‹handle›`: the node's first line and
    --answer's header."""
    return (f"Run {record['runId']} · answered {utc_minute(record.get('answeredAt'))} · asked by "
            f"{asker_text(record.get('asker'))} · program {program}")


ANSWER_SEPARATOR = "\n\n---\n\n"


def answer_note(record, program) -> str:
    """The answer node's note ([ap:NO3P6I] §1.3): the header, a blank line, `Question:` and the question verbatim, a
    blank line, `---`, a blank line, then the answer byte for byte (the tail its verification compares)."""
    return answer_header(record, program) + "\n\nQuestion:\n" + record["question"] + ANSWER_SEPARATOR + record["answer"]


def since_epoch(text, now=None) -> float:
    """`--asked --since T`: an ISO time (a bare date or a time without a zone is UTC) or a span back from now
    (90m, 12h, 7d, 2w) → epoch seconds; anything else raises ValueError."""
    now = time.time() if now is None else now
    value = str(text or "").strip()
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([mhdw])", value, re.I)
    if match:
        return now - float(match.group(1)) * {"m": 60, "h": HOUR, "d": DAY, "w": 7 * DAY}[match.group(2).lower()]
    try:
        parsed = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", value))
    except ValueError:
        raise ValueError(f"--since {text!r}: use an ISO time (2026-11-24 or 2026-11-24T08:00Z) or a span such as "
                         "7d or 12h") from None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()


# @beacon[
#   id=oc-view-cache@Cache,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One local per-program store for exact-focus accounts self-contained gathering common run receipts and the boom's history (one slim record per answered question, questions/‹run›.json, never swept); read errors miss verified atomic write failures propagate and flock coordinates publication with global last-use cleanup.,
# ]
class Cache:
    """Persistent accounts and common-run files shared across checkouts.

    The public program/run locks compose caller-owned claims. Short storage
    locks are separate so saving under Cache.lock() never recursively flocks
    the same file. Hold lock('run-' + run_id) for an owner's lifetime; receipts
    use ownerPid/ownerStart and waiters [{pid, start}] for surviving readers.
    Read errors are misses; publication errors propagate to the run owner.
    """

    def __init__(self, program_uuid, root=None, scratch=None):
        self.program_uuid = program_uuid
        self.root = Path(ROOT if root is None else root)
        self.scratch = Path(SCRATCH if scratch is None else scratch)
        self.directory = self.root / program_uuid

    def account_path(self, key):
        return self.directory / "accounts" / key / "entry.json"

    def lock(self, name="program", blocking=True):
        return _flock(self.directory / ".locks" / (name + ".lock"), blocking)

    def _storage(self, blocking=True):
        return _flock(self.directory / ".cache.lock", blocking)

    def _entry(self, key):
        entry = _json(self.account_path(key))
        if (entry is not None and entry.get("program", self.program_uuid) == self.program_uuid
                and all(entry.get(field) is None or isinstance(entry[field], dict)
                        for field in ("account", "attempt", "configuration"))
                and (entry.get("hint") is None or isinstance(entry["hint"], str))):
            return entry
        return None

    def _entries(self):
        return {path.parent.name: entry for path in sorted((self.directory / "accounts").glob("*/entry.json"))
                if (entry := self._entry(path.parent.name)) is not None}

    def load_entry(self, key):
        try:
            with self._storage():
                return self._entry(key)
        except OSError:
            return None

    def entries(self):
        try:
            with self._storage():
                return self._entries()
        except OSError:
            return {}

    def display(self, key):
        """Return the actual usable account and its key, never a relabelled focus."""
        try:
            with self._storage():
                requested = self._entry(key)
                if _usable(requested):
                    return key, requested
                entries = self._entries()
                fallback = _fallback(entries)
                return (fallback, entries[fallback]) if fallback is not None else (None, None)
        except OSError:
            return None, None

    def load_program(self):
        try:
            with self._storage():
                return _json(self.directory / "program.json") or {}
        except OSError:
            return {}

    def save_program(self, value):
        with self._storage():
            _publish_json(self.directory / "program.json", {**value, "program": self.program_uuid})

    def save_entry(self, key, value):
        with self._storage():
            _publish_json(self.account_path(key), {**value, "program": self.program_uuid})

    def load_gathering(self):
        """Read only a coherent, self-contained packet; missing/damaged bytes miss."""
        try:
            with self._storage():
                packet = _json(self.directory / "gathering.json")
                if packet is None:
                    return None
                data = (self.directory / "gathering.md").read_bytes()
                text = data.decode("utf-8")
                if packet.get("textSha256") != hashlib.sha256(data).hexdigest():
                    return None
                return {**packet, "text": text}
        except (OSError, UnicodeError):
            return None

    def store_gathering(self, packet):
        """Replace the program's one full packet, not a per-focus scratch pointer.

        Both readers and writers hold the storage lock. The content hash makes
        an interrupted two-file replacement an explicit miss, never mixed source
        evidence. Ordinary I/O failures propagate instead of claiming a save.
        """
        data = packet["text"].encode("utf-8")
        metadata = {key: deepcopy(value) for key, value in packet.items() if key != "text"}
        metadata["textSha256"] = hashlib.sha256(data).hexdigest()
        with self._storage():
            mark_files.publish(self.directory / "gathering.md", data)
            _publish_json(self.directory / "gathering.json", metadata)

    def load_thread(self, key):
        """The follow-up selector's last decision for one question's words (its own key), or None."""
        try:
            with self._storage():
                value = (_json(self.directory / "threads.json") or {}).get(key)
                return value if isinstance(value, dict) else None
        except OSError:
            return None

    def save_thread(self, key, decision, now=None):
        """Keep one decision per question's words; decisions idle seven days are dropped on each write."""
        now = time.time() if now is None else now
        with self._storage():
            threads = {name: value for name, value in (_json(self.directory / "threads.json") or {}).items()
                       if isinstance(value, dict) and now - (_number(value.get("at")) or 0) < IDLE_SECONDS}
            threads[key] = {**decision, "at": now}
            _publish_json(self.directory / "threads.json", threads)

    def touch(self, key=None, now=None, claim=False, human=False):
        """Record program/packet/display use, then offer one global idle sweep. `claim` (the same words
        asked without --standalone) makes a standalone question's account an ordinary one in Dan's thread;
        `human` (the same words asked by Dan, neither --prompt-author nor --standalone) makes a prompt author's
        answer his: an answer Dan holds is never the author's alone."""
        now = time.time() if now is None else now
        with self._storage():
            program = _json(self.directory / "program.json") or {}
            _publish_json(self.directory / "program.json", {**program, "program": self.program_uuid, "lastUseAt": now})
            packet = _json(self.directory / "gathering.json")
            if packet is not None:
                _publish_json(self.directory / "gathering.json", {**packet, "lastUseAt": now})
            entry = self._entry(key) if key is not None else None
            if entry is not None:
                entry = {**entry, "lastUseAt": now}
                if claim:
                    entry.pop("standalone", None)
                if human:
                    entry.pop("promptAuthor", None)
                _publish_json(self.account_path(key), entry)
        cache_sweep(self.root, self.scratch, now=now)

    def run_path(self, run_id):
        return self.directory / "runs" / run_id

    def load_run(self, run_id):
        try:
            with self._storage():
                return _json(self.run_path(run_id) / "run.json")
        except OSError:
            return None

    def save_run(self, run_id, value):
        with self._storage():
            _publish_json(self.run_path(run_id) / "run.json",
                          {**value, "runId": run_id, "program": self.program_uuid})

    def runs(self):
        try:
            with self._storage():
                return [value for path in sorted((self.directory / "runs").glob("*/run.json"))
                        if (value := _json(path)) is not None]
        except OSError:
            return []

    def question_path(self, record):
        """questions/‹record›.json; a record id that is not a run id (a path, say) raises ValueError."""
        if not RECORD_ID.fullmatch(str(record or "")):
            raise ValueError(f"not a boom run id: {record!r}")
        return self.directory / QUESTIONS / f"{record}.json"

    def load_question(self, record):
        """One slim record by its run id, or None (unknown, unreadable, or not a run id)."""
        try:
            path = self.question_path(record)
            with self._storage():
                return _record(_json(path))
        except (OSError, ValueError):
            return None

    def save_question(self, record):
        """Publish one slim record (its own file: a later answer under the same key never replaces it)."""
        with self._storage():
            _publish_json(self.question_path(record["runId"]), {**record, "program": self.program_uuid})

    # @beacon[
    #   id=oc-view-cache@Cache.questions,
    #   slice_labels=opc-boom,
    #   kind=ast,
    #   comment=The boom's history read ([ap:NO3P6I] §1.4): every slim record of the program (questions/‹run›.json, never swept), newest answered first, since an epoch time and up to a limit; the first read backfills the records of question entries stored before the history (backfill_questions). Used by --asked, the gatherer's older-question lines and oc.sh engage.,
    # ]
    def questions(self, since=None, limit=None):
        """The program's slim records, newest answered first: only those answered at or after `since` (epoch
        seconds), at most `limit` (None or 0: all). The first read backfills (backfill_questions). Free: no model,
        no build, no Workflowy; unreadable records are skipped."""
        if not self.directory.is_dir():
            return []
        self.backfill_questions()
        try:
            with self._storage():
                rows = [record for path in (self.directory / QUESTIONS).glob("*.json")
                        if (record := _record(_json(path))) is not None]
        except OSError:
            return []
        if since is not None:
            rows = [row for row in rows if (_number(row.get("answeredAt")) or 0) >= since]
        rows.sort(key=lambda row: (_number(row.get("answeredAt")) or 0, row["runId"]), reverse=True)
        return rows[:limit] if limit else rows

    def backfill_questions(self):
        """B1's one-time backfill, on the program's first history read (and on every sweep, cache_sweep): a slim
        record for each stored question entry with a usable answer that has none, then the mark. Idempotent; a
        record is never replaced. Returns how many it wrote."""
        mark = self.directory / QUESTIONS / BACKFILL_MARK
        if mark.is_file():
            return 0
        try:
            with self._storage():
                written, unsaved = self._keep_questions(self._entries())
                if not unsaved:
                    mark.parent.mkdir(parents=True, exist_ok=True)
                    mark.write_text(f"{QUESTION_VERSION}\n", encoding="utf-8")
                return written
        except OSError:
            return 0

    def ensure_question(self, key):
        """The slim record of one stored question entry, written now if it has none (the backfill for one key)."""
        try:
            with self._storage():
                entry = self._entry(key)
                if entry is not None:
                    self._keep_questions({key: entry})
        except OSError:
            pass
        return self.load_question(record_id(key, self.load_entry(key)))

    def _keep_questions(self, entries):
        """Under the storage lock: write the missing slim record of every usable question entry (legacy_record) →
        (records written, keys whose record could not be written: the sweep keeps those entries)."""
        written, unsaved = 0, set()
        for key, entry in entries.items():
            if not _usable(entry) or effective_hint(entry.get("hint")) is None:
                continue
            record = record_id(key, entry)
            path = self.directory / QUESTIONS / f"{record}.json"
            try:
                if path.exists():
                    continue
                receipt = _json(self.run_path(record) / "run.json")
                _publish_json(path, legacy_record(self.program_uuid, key, entry,
                                                  receipt if (receipt or {}).get("runId") == record else None))
                written += 1
            except OSError:
                unsaved.add(key)
        return written, unsaved


def find_question(record, *, root=None, program=None):
    """(program UUID, slim record) for one run id: from `program`'s history when given, else any program's; a
    program not yet backfilled is backfilled before it is read. (None, None) when no record has that id."""
    root = Path(ROOT if root is None else root)
    if not RECORD_ID.fullmatch(str(record or "")):
        return None, None
    folders = ([root / program] if program else
               sorted(path for path in root.iterdir() if path.is_dir() and not path.name.startswith("."))
               if root.is_dir() else [])
    for folder in folders:
        cache = Cache(folder.name, root)
        found = cache.load_question(record)
        if found is None and folder.is_dir() and cache.backfill_questions():
            found = cache.load_question(record)
        if found is not None:
            return folder.name, found
    return None, None


# @beacon[
#   id=oc-view-cache@choose_action,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Pure cadence policy, the standing account's: refresh and the failed-attempt hour first, then purpose/policy rebuilds, cold or changed-writer builds, the successful-generation hour, cheap unknown probes, and due updates (a full after three deltas or a day); plan_build then applies the measured budget. A question (always a tool question) asked again is decided by question_action instead (its hour, then a delta when its records changed); request consults this for a question only when it has no earlier answer to build on, or on --refresh. Age or messages alone never spend a call.,
# ]
def choose_action(entry, configuration, probe=None, refresh=False, now=None):
    """Choose work without mutating account, cut, attempt, or successful counters.

    `probe.changed` means changed program records only. Native messages and
    outside dependencies are current context/provenance, not change triggers.
    A `probe` action asks the background owner to establish cheap freshness; it
    is not permission to invent a changed result or start a model full build.
    A `delta` here means "an update is due"; the owner measures the packet and
    plan_build decides whether it really runs as a delta or as a full rebuild.
    A question is always a tool question: one asked again, or a near-repeat, is
    decided by question_action; request asks this only about a question with no
    earlier answer to build on (its first build, a failed key's hour) and --refresh.
    """
    now = time.time() if now is None else now
    entry, probe = entry or {}, probe or {}

    def action(kind, reason, regather=False, next_at=None):
        return {"kind": kind, "reason": reason, "regather": regather, "nextAutomaticAt": next_at}

    if refresh:
        return action("full", "Explicit refresh rebuilds from current sources.", True)

    attempt = entry.get("attempt") or {}
    failed_at = _number(attempt.get("at"))
    failed = attempt.get("state") in {"failed", "refused", "quota-refused", "quota_refused"} or attempt.get("quotaRefused") is True
    if failed and failed_at is not None and now < failed_at + HOUR:
        return action(None, "The latest failed or quota-refused attempt waits one hour before an automatic retry.",
                      next_at=failed_at + HOUR)

    previous = entry.get("configuration") or {}
    policy_changed = (probe.get("policyChanged") is True
                      or (_usable(entry) and previous.get("policy") != configuration.get("policy")))
    if probe.get("purposeChanged") is True:
        return action("full", "The purpose, Brief, or assignment changed; rebuild the source gathering.", True)
    if policy_changed:
        return action("full", "The collection policy changed; rebuild the source gathering.", True)
    if not _usable(entry):
        return action("focus", "The requested account is missing; reuse or supplement the program gathering.")
    if any(previous.get(key) != configuration.get(key) for key in ("model", "effort", "policy")):
        return action("focus", "The requested writer configuration needs its own compatible account.")

    generated_at = _number(entry["account"].get("at"))
    if generated_at is None:
        return action("focus", "The requested account has no usable generation clock; build a compatible account.")
    if now < generated_at + HOUR:
        return action(None, "The account is inside its successful-generation hour; program changes wait.",
                      next_at=generated_at + HOUR)
    if probe.get("changed") is False:
        return action(None, "No new program-record material is eligible; account age alone needs no call.")
    if probe.get("changed") is not True:
        return action("probe", "Program freshness is unknown; establish changes in the background without a speculative model call.")

    # Drift recovery: the next due update after three deltas or a day is a full rebuild.
    if (_number(entry.get("deltaCount")) or 0) >= MAX_DELTAS:
        return action("full", "Three successful deltas have accumulated; the next due update is a full rebuild.", True)
    last_full_at = _number(entry.get("lastFullAt"))
    if last_full_at is not None and now >= last_full_at + DAY:
        return action("full", "The last full account is at least 24 hours old and program records changed.", True)
    return action("delta", "At least one hour has passed and program records changed; an update is due.")


def full_owed(base, configuration, now=None):
    """Why a delta cannot build on this base account (None when it can)."""
    now = time.time() if now is None else now
    if not _usable(base):
        return "There is no base account to build on; this is a full build."
    previous = base.get("configuration") or {}
    if any(previous.get(key) != configuration.get(key) for key in ("model", "effort", "policy")):
        return "The base account was written under another writer or policy; this is a full build."
    if (_number(base.get("deltaCount")) or 0) >= MAX_DELTAS:
        return "The base account already carries three deltas; this is a full rebuild."
    last_full_at = _number(base.get("lastFullAt"))
    if last_full_at is None or now >= last_full_at + DAY:
        return "The base account's last full build is a day old or unknown; this is a full rebuild."
    return None


# @beacon[
#   id=oc-view-cache@question_action,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The same-words decision for a question ([ap:NO3P6I] §1.8), pure: from its base (oc_view_run.question_base) within the hour of the stored answer, or of the last check that found the program's records unchanged, the stored answer (no run; UNCHANGED_LINE when that check said so); older, an update on it (kind delta: the owner checks the records without a model call and then shows the stored answer, builds the delta, or a full build on a trigger, question_full_reason); a near-repeat (the selector's base) an update on that answer; no base a full build, a swept answer to these words attached as related; --refresh a full build. Age alone never forces a full build.,
# ]
def question_action(base, *, refresh=False, now=None):
    """How a question is answered from its base ([ap:NO3P6I] §1.8) → {"kind", "reason"}: kind None (the stored answer:
    no run), "delta" (an update is due on the base: the owner decides nothing changed, a delta or a full build) or
    "full" (a fresh build; --refresh, or no earlier answer to build on).

    `base` is oc_view_run.question_base's: {"key", "sameWords", "usable", "at", "checkedAt", "recordId", …} or None.
    The same words within the hour of the stored answer, or of the last check that found the records unchanged
    ("checkedAt"), are the stored answer; older, an update. A near-repeat (the selector's base, usable) is an update on
    that answer whatever its age. Anything else, a swept answer to these words included, is a full build."""
    now = time.time() if now is None else now
    base = base if isinstance(base, dict) else {}
    held = base.get("usable")
    if refresh:
        return {"kind": "full", "reason": "Explicit refresh rebuilds from current sources"
                + ("; the stored answer is attached as related." if held or base.get("recordId") else ".")}
    if held and base.get("sameWords"):
        at, checked = _number(base.get("at")) or 0, _number(base.get("checkedAt")) or 0
        if now < max(at, checked) + HOUR:
            return {"kind": None, "reason": UNCHANGED_LINE.format(when=base.get("when") or "its time") if checked > at
                    else "Within the hour of this answer: the stored answer."}
        return {"kind": "delta", "reason": "The stored answer is more than an hour old: the program's records are "
                "checked for changes since it, and it is brought up to date if they changed."}
    if held:
        return {"kind": "delta", "reason": "A near-repeat of an earlier question: that answer is brought up to date "
                "for this one."}
    return {"kind": "full", "reason": "A new question: a full build" + (
        ", the earlier answer to these words attached as related (its heavy entry aged out)." if base.get("recordId")
        else ".")}


# @beacon[
#   id=oc-view-cache@question_full_reason,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Why a full build replaces a question's delta ([ap:NO3P6I] §1.8), or None when the delta runs: --refresh; a partial or failed base; three deltas in a row (MAX_DELTAS); a swept cut (no heavy entry or no fingerprints); a wider scope than the base answered (asked at a larger size than it; for a near-repeat the selector's base already means the same scope); the changes since its cut over the size's ceiling C. Age is never a reason.,
# ]
def question_full_reason(base, *, refresh=False, numbers=None, changes_tokens=None):
    """Why a full build replaces the delta on this base entry (one line), or None. `numbers` is the run's tool_numbers;
    `changes_tokens` the changes since the base's cut, estimated (None: not measured yet). The old answer is then
    attached to the full build as related (oc_view_run)."""
    if refresh:
        return "Explicit refresh rebuilds from current sources."
    if not isinstance(base, dict) or not base:
        return "The earlier answer's heavy entry has aged out (its cut was swept): a full build."
    if not _usable(base):
        return "The earlier answer failed or holds no text: a full build."
    if is_partial(base.get("account")):
        return "The earlier answer is partial: a full build."
    if not ((base.get("cut") or {}).get("nodes")):
        return "The earlier answer kept no record fingerprints (its cut was swept): a full build."
    if (_number(base.get("deltaCount")) or 0) >= MAX_DELTAS:
        return "Three deltas in a row: the next update is a full build."
    numbers = numbers if isinstance(numbers, dict) else {}
    before = _number((((base.get("build") or {}).get("tools")) or {}).get("budget"))
    if before is not None and _number(numbers.get("budget")) is not None and numbers["budget"] > before:
        return (f"A wider scope than the earlier answer: it was answered at size {base['build']['tools'].get('size')}, "
                f"this question asks for {numbers.get('size')}: a full build.")
    ceiling = _number(numbers.get("ceiling"))
    if changes_tokens is not None and ceiling is not None and changes_tokens > ceiling:
        return (f"The changes since the earlier answer are about {int(changes_tokens):,} tokens, over this size's "
                f"ceiling of {int(ceiling):,}: a full build.")
    return None


# @beacon[
#   id=oc-view-cache@plan_build,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Turns a due build into the one actually run from the measured direct prompt. Without a budget (the sealed writer: the standing account only) at or under 300K always a full direct build from the whole packet, over it a gathered delta on its previous account unless a full is owed. With a tool-mode budget (a question's full build: the size's D) the gatherer always runs: route direct with job outside at or under D (the whole packet reaches the answering agent; the gatherer brings what lies outside it), route gathered with job select over it; a question's delta never comes here (it runs without a gatherer, oc_view_run._delta_generation).,
# ]
def plan_build(action, *, estimated, base, configuration, changes_estimated=None, now=None, budget=None):
    """Route and kind for one build. `estimated` is the direct prompt in Opus tokens;
    `base` is the standing account's previous account;
    `changes_estimated` measures the deterministic changes file since the base's cut.

    `budget` is tool mode's direct budget D (tool_numbers' "budget"; every question is a tool question; None: the
    sealed writer's standing account, unchanged). The gatherer always runs and names its job: route "direct" with
    job "outside" at or under D (the answering agent gets the whole packet; the gatherer brings what lies outside
    it), route "gathered" with job "select" over it. This plans a question's full build only: its delta runs without
    a gatherer (oc_view_run._delta_generation) and never reaches here."""
    if budget is not None:
        over = estimated is not None and estimated > budget
        route, job = ("gathered", "select") if over else ("direct", "outside")
        reason = ("Tool mode: the packet is over the budget; the gatherer selects its evidence for the answering "
                  "agent and brings what lies outside it." if over else
                  "Tool mode: the whole packet fits the budget; the answering agent reads all of it, and the "
                  "gatherer brings what lies outside it.")
        return {"kind": "full", "route": route, "job": job, "reason": reason, "overBudget": over,
                "estimatedTokens": estimated, "budgetTokens": budget, "changesEstimatedTokens": changes_estimated}
    over = estimated is not None and estimated > BUDGET_TOKENS

    def plan(kind, route, reason):
        return {"kind": kind, "route": route, "reason": reason, "overBudget": over,
                "estimatedTokens": estimated, "changesEstimatedTokens": changes_estimated}

    if not over:
        return plan("full", "direct", "The whole packet fits the budget; the writer reads all of it with the question.")
    why = "The packet is over the budget; the gatherer selects the evidence."
    if (action or {}).get("kind") == "full" or (action or {}).get("regather"):
        return plan("full", "gathered", why + " " + ((action or {}).get("reason") or "A full rebuild is owed."))
    owed = full_owed(base, configuration, now)
    if owed:
        return plan("full", "gathered", why + " " + owed)
    if changes_estimated is None:
        return plan("full", "gathered", why + " The changes since the base could not be measured; this is a full build.")
    if changes_estimated > BUDGET_TOKENS:
        return plan("full", "gathered", why + " The changes since the base are themselves over the budget; this is a full rebuild.")
    return plan("delta", "gathered", why + " A delta: the base account plus what the gatherer selects from the changes since it.")


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def _last_use(value, path):
    known = _number((value or {}).get("lastUseAt"))
    return known if known is not None else _mtime(path)


def _process_matches(pid, start, boot_id=None):
    """Positive Linux process identity through the shared witness; a recycled pid, a zombie or a start tick from
    another boot never matches. ``boot_id`` is the recorded boot of new receipts; a legacy record without it still
    proves the start tick on this boot."""
    from proc_witness import witness_matches
    return witness_matches({"pid": pid, "start_ticks": start, "boot_id": boot_id}) is True


def _active_receipt(receipt):
    receipt = receipt or {}
    if receipt.get("state") not in TERMINAL and _process_matches(
            receipt.get("ownerPid"), receipt.get("ownerStart"), receipt.get("ownerBootId")):
        return True
    return any(isinstance(waiter, dict) and _process_matches(waiter.get("pid"), waiter.get("start"),
                                                            waiter.get("boot_id"))
               for waiter in receipt.get("waiters", []) or [])


def _remove(path, counts, kind):
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
        counts[kind] += 1
    except FileNotFoundError:
        pass
    except OSError:
        counts["errors"] += 1


# @beacon[
#   id=oc-view-cache@cache_sweep,
#   slice_labels=opc-basic,opc-stores,
#   kind=ast,
#   comment=Silent six-hour flock-and-stamp sweep covers every owned program cache and run scratch after seven idle days (accounts by their own last use, so the follow-up selector sees only questions used within a week); never removes the history (questions/): it first writes the slim record of every stored question that lacks one, and keeps an entry whose record could not be written; checks stable run locks one at a time and preserves actual fallback active owner or waiter files and their gathering.,
# ]
def cache_sweep(root=None, scratch=None, now=None, force=False):
    """Collect only regenerable files in these two owned roots, never History/APs or the boom's history.

    Program request clocks govern packets, follow-up decisions and terminal/abandoned
    runs. Other account entries use their own request clocks. A held lifetime run lock or
    an exact live owner/waiter witness protects active files and the packet.
    Stable lock inodes are retained and inspected one at a time so cleanup
    neither splits an owner's flock nor holds all historical descriptors.
    The slim records (questions/) are never removed: before any entry can go, every stored
    question gets its record (Cache._keep_questions, the backfill), and an entry whose
    record could not be written stays, so an answer once given is never lost.
    """
    root, scratch = Path(ROOT if root is None else root), Path(SCRATCH if scratch is None else scratch)
    now = time.time() if now is None else now
    counts = {"gatherings": 0, "accounts": 0, "threads": 0, "runs": 0, "scratch": 0, "questions": 0, "errors": 0}
    try:
        with _flock(root / ".sweep.lock", blocking=False) as fd:
            with os.fdopen(os.dup(fd), "r+b") as stamp:
                fields = stamp.read().decode("ascii", errors="replace").split()
                try:
                    recent = len(fields) == 2 and fields[0] == POLICY and 0 <= now - float(fields[1]) < SWEEP_SECONDS
                except ValueError:
                    recent = False
                if recent and not force:
                    return counts
                stamp.seek(0)
                stamp.write(f"{POLICY} {now}".encode("ascii"))
                stamp.truncate()
                stamp.flush()

            # Include scratch-only receipts when finding active readers. A
            # packet cannot expire just because its active run lost a local
            # receipt but retained the owner/waiter facts in owned scratch.
            scratch_rows = {path.name: _json(path / "run.json") for path in scratch.glob("*")
                            if path.is_dir() and not path.is_symlink()}
            handled_scratch = set()
            program_use = {}
            for directory in sorted(root.iterdir()):
                if not directory.is_dir() or directory.is_symlink() or directory.name.startswith("."):
                    continue
                cache = Cache(directory.name, root, scratch)
                try:
                    with cache.lock(blocking=False), cache._storage(blocking=False):
                        entries = cache._entries()
                        # The history first: every stored question keeps its slim record before anything can go.
                        written, unsaved = cache._keep_questions(entries)
                        counts["questions"] += written
                        program = _json(directory / "program.json")
                        packet = _json(directory / "gathering.json")
                        uses = [_last_use(program, directory / "program.json")]
                        if packet is not None:
                            uses.append(_last_use(packet, directory / "gathering.json"))
                        uses.extend(_last_use(entry, cache.account_path(key)) for key, entry in entries.items())
                        last_use = max(uses)
                        program_use[directory.name] = last_use
                        idle = now - last_use >= IDLE_SECONDS
                        fallback = _fallback(entries)
                        run_ids = {path.name for path in (directory / "runs").glob("*") if path.is_dir()}
                        run_ids.update(path.stem.removeprefix("run-") for path in (directory / ".locks").glob("run-*.lock"))
                        run_ids.update(run_id for run_id, row in scratch_rows.items()
                                       if row and row.get("program") == directory.name)
                        rows, active = {}, set()
                        for run_id in run_ids:
                            receipt = _json(cache.run_path(run_id) / "run.json")
                            scratch_receipt = scratch_rows.get(run_id)
                            rows[run_id] = receipt or scratch_receipt
                            try:
                                # Inspect one stable lock inode at a time. Old
                                # run locks outlive their files, so retaining
                                # every idle descriptor here would grow with
                                # all previous generations of the program.
                                with cache.lock("run-" + run_id, blocking=False):
                                    pass
                            except BlockingIOError:
                                active.add(run_id)
                            if _active_receipt(receipt) or _active_receipt(scratch_receipt):
                                active.add(run_id)

                        if idle and not active:
                            before = counts["gatherings"]
                            for name in ("gathering.json", "gathering.md"):
                                _remove(directory / name, counts, "gatherings")
                            # Count packets, including a damaged single-file
                            # packet, rather than its component files.
                            counts["gatherings"] = before + int(counts["gatherings"] > before)
                            if (directory / "threads.json").exists():
                                _remove(directory / "threads.json", counts, "threads")
                        if not active:
                            for path in (directory / "accounts").glob("*"):
                                entry = entries.get(path.name)
                                entry_path = path / "entry.json"
                                use_path = entry_path if entry_path.exists() else path
                                if path.name != fallback and path.name not in unsaved and \
                                        now - _last_use(entry, use_path) >= IDLE_SECONDS:
                                    _remove(path, counts, "accounts")
                        for run_id, receipt in rows.items():
                            handled_scratch.add(run_id)
                            run_use = _number((receipt or {}).get("lastUseAt"))
                            if run_id in active or not idle or (run_use is not None and now - run_use < IDLE_SECONDS):
                                continue
                            try:
                                with cache.lock("run-" + run_id, blocking=False):
                                    if _active_receipt(_json(scratch / run_id / "run.json")):
                                        continue
                                    _remove(cache.run_path(run_id), counts, "runs")
                                    _remove(scratch / run_id, counts, "scratch")
                            except BlockingIOError:
                                continue
                except BlockingIOError:
                    # A cache access/claim owns the program now; retain its
                    # scratch as well instead of reconsidering it as orphaned.
                    handled_scratch.update(run_id for run_id, row in scratch_rows.items()
                                           if row and row.get("program") == directory.name)
                    handled_scratch.update(path.name for path in (directory / "runs").glob("*"))
                except OSError:
                    counts["errors"] += 1

            for run_id, receipt in scratch_rows.items():
                if run_id in handled_scratch:
                    continue
                path = scratch / run_id
                use = _last_use(receipt, path)
                if receipt and receipt.get("program") in program_use:
                    use = max(use, program_use[receipt["program"]])
                if now - use < IDLE_SECONDS or _active_receipt(receipt):
                    continue
                try:
                    with ExitStack() as locks:
                        # An orphan may still have a run-local reader lock.
                        if (path / "run.lock").exists():
                            locks.enter_context(_flock(path / "run.lock", blocking=False))
                        _remove(path, counts, "scratch")
                except BlockingIOError:
                    continue
    except BlockingIOError:
        pass  # another checkout already owns this one global sweep
    except OSError:
        counts["errors"] += 1
    return counts
