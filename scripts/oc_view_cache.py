"""Immutable Boom content, pure own-key freshness policy and answerer context preferences.

All clocks in this module are epoch seconds. Writer/run state transitions belong
to oc_view_run and the Boom SQLite authority, not to this store. Cache.touch records a
debounced non-standing last use through Boom.touch; observation of new messages does
not touch a cache and a read path never sweeps disk.

The boom's history (contract [ap:NO3P6I] §1.4): every answered question also has one slim record,
``questions/‹run id›.json`` (question, answer, who asked, its answer nodes), written at publication and
never swept or replaced; disposable heavy content is reclaimed by the existing Boom owner.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time



POLICY = "boom-one-r7"
ROOT = Path.home() / ".local/state/opencode-companion/view-summaries/v2"
SCRATCH = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/boom-research")
HOUR = 3600
DAY = 24 * HOUR
IDLE_SECONDS = 7 * DAY
TERMINAL = {"ready", "failed", "cancelled"}
# Existing evidence-token estimate and soft standing-packet target.
CHARS_PER_TOKEN = 2.2
BUDGET_TOKENS = 300_000
# The existing size grammar supplies the answerer's declared-window target,
# not a packet-file truncation rule or an account-key discriminator.
TOOL_SIZES = {"small": 60_000, "medium": 150_000, "large": 250_000}
TOOL_DEFAULT_SIZE = "large"
TOOL_MIN_TOKENS, TOOL_MAX_TOKENS = 30_000, 300_000
ANSWER_ROOM_TOKENS = 150_000
# The boom's history ([ap:NO3P6I] §1.4–1.6): one slim record per answered question, never swept; the answer node's
# title; `--asked`'s default row count; the older records offered to the gatherer beyond the newest ten.
QUESTIONS = "questions"
QUESTION_VERSION = 1
RECORD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
ANSWER_TITLE = "🧾 Answer ·"
ANSWER_TITLE_WORDS = 60
ASKED_LIMIT = 10
ASKED_PREVIEW = 100


def opus_tokens(value):
    """Estimated Opus tokens for a text (or a character count)."""
    count = value if isinstance(value, int) else len(value or "")
    return math.ceil(count / CHARS_PER_TOKEN)


# @beacon[
#   id=oc-view-cache@tool_numbers,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Parse the retained --tools size grammar and declared-window context preference with unchanged numeric fields; these values neither truncate the on-disk packet nor split an account key, and no undeclared model window is invented.,
# ]
def tool_numbers(size=None, *, window: int | None = None):
    """{"size", "budget", "selection", "ceiling"} (plus "target" when explicit `window` is supplied) for one --tools SIZE.

    SIZE is small, medium or large (None, the flag without a value, is large), or a token count from 30K to
    300K: 180K, 180k, 180000 (an int is a count). `size` is the normalized label (large, 180K); the budget D,
    the selection aim 0.8·D and the ceiling 1.5·D are tokens. No 1M default window is invented here.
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
    out = {"size": label, "budget": budget, "selection": budget * 4 // 5, "ceiling": ceiling}
    if isinstance(window, int) and not isinstance(window, bool) and window > 0:
        out["target"] = min(1.0, (ceiling + ANSWER_ROOM_TOKENS) / window)
    return out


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
#   comment=The pure account identity: SHA-256 of compact UTF-8 JSON containing only the canonical program key and normalized question, with no model, size, mode or thread discriminator.,
# ]
def account_key(program_uuid, hint):
    """One account per canonical program and exact normalized question."""
    value = [program_uuid, effective_hint(hint)]
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


# Who is Dan ([ap:NO3P6I] §1.5; U9-P1): his recorded Manager and its forks only — never "unknown" or absent.
DAN_ASKERS = frozenset({"manager", "fork"})


# @beacon[
#   id=oc-view-cache@agent_asker,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Classify actual recorded manager/fork or agent asker provenance for question history and briefs; unknown stays unknown and an explicit prompt-author marker retains its meaning.,
# ]
def agent_asker(asker, *, prompt_author=None):
    """Who asked a stored question when it was not Dan's recorded Manager or fork: returns None only for
    `DAN_ASKERS` (`manager`, `fork`) or explicit `prompt_author=False` Dan claim; an unknown or unrecorded asker
    returns `{"kind": "unknown"}` / `{"kind": "not_recorded"}` instead of claiming Dan."""
    asker = asker if isinstance(asker, dict) else {}
    raw_kind = str(asker.get("kind") or "").strip()
    if prompt_author is True:
        return {"kind": "prompt_author"}
    if raw_kind in DAN_ASKERS or (raw_kind == "prompt_author" and prompt_author is False):
        return None
    if not raw_kind:
        return {"kind": "not_recorded"}
    return {"kind": raw_kind, **({"own": bool(asker.get("own"))} if asker.get("program") else {})}


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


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
    nodes, size, partial, answerSha256}; `asker` retains its recorded provenance; nodes start empty."""
    asker = asker or {}
    return {"v": QUESTION_VERSION, "runId": record, "program": program, "key": key, "question": question,
            "answer": answer, "askedAt": _number(asked_at), "answeredAt": _number(answered_at),
            "asker": {"kind": asker.get("kind") or "unknown", "session": asker.get("session"),
                      "runtime": asker.get("runtime"), "program": asker.get("program"), "own": bool(asker.get("own"))},
            "nodes": [], "size": len(answer or ""), "partial": bool(partial),
            "answerSha256": hashlib.sha256(answer.encode("utf-8")).hexdigest()}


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
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=One per-program content owner for fsynced immutable bodies and permanent questions using the shared shape/checksum verifier; it has no account/run authority, and touch delegates actual non-standing use to Boom.,
# ]
class Cache:
    """Immutable body and permanent-question content, never operational account/run authority.

    Content locks compose without recursively flocking the same file. Missing
    question files miss; corruption propagates through the one shared verifier.
    """

    def __init__(self, program_uuid, root=None, scratch=None):
        self.program_uuid = program_uuid
        self.root = Path(ROOT if root is None else root)
        self.scratch = Path(SCRATCH if scratch is None else scratch)
        self.directory = self.root / program_uuid

    def lock(self, name="program", blocking=True):
        return _flock(self.directory / ".locks" / (name + ".lock"), blocking)

    def _storage(self, blocking=True):
        return _flock(self.directory / ".cache.lock", blocking)

    @staticmethod
    def _write_bytes(path, data):
        """Publish bytes atomically: unique temporary file, flush, fsync, then os.replace."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{os.urandom(8).hex()}")
        try:
            with temp.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        except BaseException:
            try:
                temp.unlink()
            except OSError:
                pass
            raise

    def write_body_blob(self, run_id, text):
        """One immutable run-keyed Markdown body: (path, sha256), fsynced before any SQLite commit."""
        data = str(text).encode("utf-8")
        path = self.directory / "blobs" / f"{run_id}.md"
        self._write_bytes(path, data)
        return str(path), hashlib.sha256(data).hexdigest()

    def read_body_blob(self, body_path, expected_sha256):
        """Read one published body, verifying its stored SHA-256; a mismatch raises, never a silent fallback."""
        data = Path(body_path).read_bytes()
        if hashlib.sha256(data).hexdigest() != str(expected_sha256):
            raise ValueError("body_sha256_mismatch")
        return data.decode("utf-8")

    def touch(self, key=None, now=None, claim=False, human=False):
        """Record one debounced non-standing use through Boom.touch (last_used_at only, never published_at);
        store errors propagate visibly instead of being swallowed."""
        if key is None:
            return False
        from engine.prog.boom import Boom
        from engine.store import Store, default_path
        if not default_path().exists():
            return False
        with Store.open() as store:
            return Boom(store).touch(self.program_uuid, key, at=time.time() if now is None else now)

    def question_path(self, record):
        """questions/‹record›.json; a record id that is not a run id (a path, say) raises ValueError."""
        if not RECORD_ID.fullmatch(str(record or "")):
            raise ValueError(f"not a boom run id: {record!r}")
        return self.directory / QUESTIONS / f"{record}.json"

    # @beacon[
    #   id=oc-view-cache@Cache.load_question,
    #   slice_labels=opc-boom,
    #   kind=ast,
    #   comment=Load one permanent question using Boom's shared shape and sha256/answerSha256/answer_sha256 verifier. A missing file or invalid selector returns None; unreadable/corrupt JSON and checksum mismatches raise typed errors, while legacy records without checksums remain readable.,
    # ]
    def load_question(self, record):
        """One verified slim record, or None for an absent file or invalid selector; corruption never misses."""
        from engine.prog.boom import BoomAnswerError, read_question_record
        try:
            path = self.question_path(record)
        except ValueError:
            return None
        try:
            verified = read_question_record(path)
            if not isinstance(verified.get("nodes"), list):
                verified = {**verified, "nodes": []}
            return verified
        except BoomAnswerError as error:
            if error.code == "blob_missing":
                return None
            raise

    def save_question(self, record):
        """Publish one slim record atomically and durably (its own file: a later answer under the same key never
        replaces it); the bytes are fsynced before the SQLite publication records it."""
        path = self.question_path(record["runId"])
        data = (json.dumps({**record, "program": self.program_uuid}, ensure_ascii=False, separators=(",", ":"),
                           allow_nan=False) + "\n").encode("utf-8")
        with self._storage():
            self._write_bytes(path, data)

    # @beacon[
    #   id=oc-view-cache@Cache.questions,
    #   slice_labels=opc-boom,
    #   kind=ast,
    #   comment=The Boom history read: every permanent question is loaded through the shared shape and checksum verifier, newest answered first with optional time and count selection. Missing files miss, corruption fails closed, legacy checksum-free records remain valid, and no account state is read or written.,
    # ]
    def questions(self, since=None, limit=None):
        """The program's slim records, newest answered first: only those answered at or after `since` (epoch
        seconds), at most `limit` (None or 0: all). No model, build or Workflowy access; corrupt records fail closed.
        The permanent files are history content; no account/run read or migration runs here."""
        if not self.directory.is_dir():
            return []
        rows = [record for path in (self.directory / QUESTIONS).glob("*.json")
                if (record := self.load_question(path.stem)) is not None]
        if since is not None:
            rows = [row for row in rows if (_number(row.get("answeredAt")) or 0) >= since]
        rows.sort(key=lambda row: (_number(row.get("answeredAt")) or 0, row["runId"]), reverse=True)
        return rows[:limit] if limit else rows

# @beacon[
#   id=oc-view-cache@choose_action,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Pure full-build cadence over actual account facts: explicit refresh bypasses, failed attempts retain their recorded cooldown, and compatible published accounts retain their successful-generation hour; every due request is full-only.,
# ]
def choose_action(entry, configuration, refresh=False, now=None):
    """Choose a full build or an existing hourly/cooldown hold without mutating state."""
    now = time.time() if now is None else now
    entry = entry or {}

    def action(kind, reason, next_at=None):
        return {"kind": kind, "reason": reason, "nextAutomaticAt": next_at}

    if refresh:
        return action("full", "Explicit refresh rebuilds from current sources.")

    attempt = entry.get("attempt") or {}
    failed_at = _number(attempt.get("at"))
    failed = attempt.get("state") in {"failed", "refused", "quota-refused", "quota_refused"} or attempt.get("quotaRefused") is True
    if failed:
        if "nextAutomaticAt" in attempt:
            next_at = _number(attempt.get("nextAutomaticAt"))
            if next_at is not None and now < next_at:
                return action(None, "The latest failed or quota-refused attempt waits one hour before an automatic retry.",
                              next_at=next_at)
        elif failed_at is not None and now < failed_at + HOUR:
            return action(None, "The latest failed or quota-refused attempt waits one hour before an automatic retry.",
                          next_at=failed_at + HOUR)

    if not _usable(entry):
        return action("full", "The requested account is missing; build it from current sources.")
    previous = entry.get("configuration") or {}
    if any(previous.get(key) != configuration.get(key) for key in ("model", "effort", "policy")):
        return action("full", "The requested writer configuration needs a compatible full account.")

    generated_at = _number(entry["account"].get("at"))
    if generated_at is None:
        return action("full", "The requested account has no recorded generation clock; build a full account.")
    if now < generated_at + HOUR:
        return action(None, "The account is inside its successful-generation hour; program changes wait.",
                      next_at=generated_at + HOUR)
    return action("full", "The successful-generation hour has elapsed; build from current sources.")
