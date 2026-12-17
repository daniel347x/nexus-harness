"""🎙 Dictation through the App's own microphone (POST /api/dictation): the phone records, this server transcribes.

Since 2026-11-23 Wispr Flow's iPhone keyboard records inside itself, so it hears nothing while it is hidden. The phone
page records instead, through the browser's microphone, only between two taps of its 🎙, and posts the recording here
as 16 kHz mono 16-bit WAV. ElevenLabs Scribe turns it into text with the key in
~/.config/opencode-companion/dictation.json (mode 600); the key never reaches the browser, a response or a log.

    {"provider": "elevenlabs", "elevenlabs": {"api_key": "sk_…", "model_id": "scribe_v3", "language_code": "en",
                                              "no_verbatim": true, "keyterms": [], "doubt_logprob": -0.3}}

Everything but the key is optional (the defaults below); the file is read on every request, so config edits need no
restart. Keyterms are billed by ElevenLabs and bias recognition toward those words or phrases, not a replacement rule.
Use a short list of terms relevant to the current dictation; omit it or set it to [] for unprompted transcription.
The batch API takes keyterms but no free-text chat history. Every
recording is written under ~/.local/state/opencode-companion/dictation/ before ElevenLabs is called, with its outcome
beside it, so a failed transcription loses nothing; at each write the newest KEEP recordings stay, decided by the
recording's own recorded write time (never a file's mtime), and a recording whose time is not recorded is listed and
never dropped.

Scribe scores every word it writes (`words[].logprob`, the log of the probability it gave that word, 0 = certain). The
words it doubted come back beside the text (`doubted`, see doubted_spans) and the phone hands them to ✨ Refine as likely
mis-transcriptions. `doubt_logprob` sets the line (null: none are reported); -0.3 was chosen on Dan's own recordings.
"""
from __future__ import annotations

import errno
import json
import math
import os
import re
import struct
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

CONFIG_PATH = Path.home() / ".config" / "opencode-companion" / "dictation.json"
STATE_DIR = Path.home() / ".local" / "state" / "opencode-companion" / "dictation"
BODY_LIMIT = 40 * 1024 * 1024   # about 21 minutes of 16 kHz mono 16-bit audio
MAX_SECONDS = 20 * 60           # the page stops a recording at 20 minutes
MIN_SECONDS = 0.3
KEEP = 40
ELEVENLABS_URL = "https://api.elevenlabs.io/v1/speech-to-text"
# scribe_v3, no_verbatim: ElevenLabs drops filler words and false starts, as Wispr did; Refine does the rest.
# doubt_logprob -0.3 (p ≈ 0.74), measured on 16 of Dan's saved recordings (2,412 words, 2026-11-25): the misheard words
# there ("Boone" for boom -1.02) and the project terms Scribe was unsure of ("DeepSeek" -1.01, "Opus" -0.32) fall below
# it, while nine words in ten score above -0.02; about 1.7% of words fall below it, two or three a minute of speech.
# What it cannot see: a sound-alike written confidently as real words ("open code" for OpenCode, -0.08).
DEFAULTS = {"model_id": "scribe_v3", "language_code": "en", "no_verbatim": True, "doubt_logprob": -0.3}
MAX_DOUBTED = 60                # spans per recording at most (the most doubtful), so a noisy one cannot swamp Refine
_prune_lock = threading.Lock()
_EDGE = re.compile(r"^[^\w]*(.*?)[^\w]*$", re.S)  # a word without the punctuation around it ("DeepSeek," → DeepSeek)


class DictationError(Exception):
    """A refusal or failure in plain words; code is the HTTP status, status a short machine word."""

    def __init__(self, code: int, status: str, message: str, saved: str | None = None):
        super().__init__(message)
        self.code, self.status, self.saved = code, status, saved


def load_config(path: Path | None = None) -> dict:
    """ElevenLabs' settings (defaults filled in); 503 not-configured without a usable key."""
    path = Path(path or CONFIG_PATH)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DictationError(503, "not-configured", f"dictation is not set up on the pane server ({path.name} is missing)")
    except (OSError, ValueError) as error:
        raise DictationError(503, "not-configured", f"{path.name} is unreadable: {type(error).__name__}")
    if not isinstance(raw, dict) or (raw.get("provider") or "elevenlabs") != "elevenlabs":
        raise DictationError(503, "not-configured", f"{path.name} must name the elevenlabs provider")
    settings = {**DEFAULTS, **(raw.get("elevenlabs") if isinstance(raw.get("elevenlabs"), dict) else {})}
    key = settings.get("api_key")
    if not isinstance(key, str) or not key.strip():
        raise DictationError(503, "not-configured", f"{path.name} has no elevenlabs api_key")
    settings["api_key"] = key.strip()
    return settings


def status(path: Path | None = None) -> dict:
    """What the page may know: ready or not, the model, the limit. Never the key."""
    try:
        settings = load_config(path)
    except DictationError as error:
        return {"ready": False, "status": error.status, "error": str(error), "maxSeconds": MAX_SECONDS}
    return {"ready": True, "provider": "elevenlabs", "model": settings["model_id"], "maxSeconds": MAX_SECONDS}


def parse_wav(data: bytes) -> dict:
    """The WAV's format and its PCM samples (chunk walk, not a fixed 44-byte header); 400 for anything else."""
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise DictationError(400, "audio", "the recording is not a WAV file")
    fmt, pcm, at = None, None, 12
    while at + 8 <= len(data):
        kind, size = data[at:at + 4], struct.unpack("<I", data[at + 4:at + 8])[0]
        body = data[at + 8:at + 8 + size]
        if kind == b"fmt " and len(body) >= 16:
            fmt = struct.unpack("<HHIIHH", body[:16])
        elif kind == b"data":
            pcm = body
            break
        at += 8 + size + (size & 1)
    if fmt is None or pcm is None:
        raise DictationError(400, "audio", "the WAV has no format or no audio")
    encoding, channels, rate, _byte_rate, _align, bits = fmt
    if encoding != 1 or bits != 16 or channels < 1 or rate < 8000:
        raise DictationError(400, "audio", "the WAV must be 16-bit PCM")
    seconds = len(pcm) / (rate * channels * 2)
    if seconds < MIN_SECONDS:
        raise DictationError(400, "audio", "the recording is too short to transcribe")
    if seconds > MAX_SECONDS + 30:
        raise DictationError(413, "body-limit", f"the recording is longer than {MAX_SECONDS // 60} minutes")
    return {"rate": rate, "channels": channels, "pcm": pcm, "seconds": seconds}


def _multipart(fields: list[tuple[str, str]], file_name: str, file_type: str, file_bytes: bytes) -> tuple[bytes, str]:
    """Encode ordered form fields, allowing one name to occur more than once."""
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
             for name, value in fields]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
                 f'Content-Type: {file_type}\r\n\r\n'.encode() + file_bytes + b"\r\n")
    return b"".join(parts) + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


def _u16(text: str) -> int:
    """The length of `text` in UTF-16 code units: the browser's string offsets."""
    return len(text.encode("utf-16-le")) // 2


# @beacon[
#   id=opc-pane@dictation.doubted_spans,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=🎙 The words Scribe itself doubted, for ✨ Refine: a word is doubted when its logprob, or that of the spacing entry just before it (Scribe often puts a word's first-token doubt there: the space before DeepSeek -1.01, the word itself -0.51), is below the threshold. Neighbouring doubted words with no punctuation between them merge into one span, its punctuation trimmed; at most MAX_DOUBTED, the most doubtful. Offsets are UTF-16 units into the stripped text the page receives. Anything it cannot place (the words not joining to the text, a malformed entry) gives an empty list, never an error.,
# ]
def doubted_spans(answer: dict, threshold: float | None) -> list[dict]:
    """[{start, end, text, logprob}] for the words of a Scribe answer scored below `threshold`, in text order."""
    if threshold is None:
        return []
    try:
        words, text = answer.get("words"), answer["text"]
        if not isinstance(words, list) or not words or "".join(w["text"] for w in words) != text:
            return []
        lead = _u16(text) - _u16(text.lstrip())
        size = _u16(text.strip())
        spans, at, before, joined = [], 0, 0.0, False  # before: the spacing's logprob; joined: the last word was doubted
        for word in words:
            piece, kind, logprob = word["text"], word.get("type"), float(word["logprob"])
            if not math.isfinite(logprob):
                logprob = -math.inf
            start, at = at, at + _u16(piece)
            if kind == "spacing":
                before = logprob
                continue
            score, before = min(logprob, before), 0.0
            edge = _EDGE.match(piece)
            core = edge.group(1)
            if kind != "word" or not core or score >= threshold:
                joined = False
                continue
            head = start + _u16(piece[:edge.start(1)]) - lead
            span = [head, head + _u16(core), score]
            if joined and spans and edge.start(1) == 0:
                spans[-1][1], spans[-1][2] = span[1], min(spans[-1][2], score)
            else:
                spans.append(span)
            joined = edge.end(1) == len(piece)  # punctuation after it ends the span ("tool," | "DeepSeek")
        spans = [s for s in spans if 0 <= s[0] < s[1] <= size]
        if len(spans) > MAX_DOUBTED:
            spans = sorted(sorted(spans, key=lambda s: s[2])[:MAX_DOUBTED])
        stripped = text.strip().encode("utf-16-le")
        return [{"start": s, "end": e, "text": stripped[2 * s:2 * e].decode("utf-16-le"),
                 "logprob": round(max(score, -99.0), 3)} for s, e, score in spans]
    except (KeyError, TypeError, ValueError, AttributeError, UnicodeDecodeError):
        return []


# @beacon[
#   id=opc-pane@dictation.elevenlabs,
#   slice_labels=opc-pane,opc-app-surface,
#   kind=ast,
#   comment=Sends one Scribe transcription request and returns its recorded words or a named provider failure, with no App timeout, sleep or retry.,
# ]
def elevenlabs(data: bytes, wav: dict, settings: dict, *, opener=urllib.request.urlopen) -> dict:
    """Send one Scribe batch request with configured keyterms and raw 16 kHz mono PCM where possible.

    The provider's response or transport failure ends the call; the App imposes no wall-clock cutoff.
    Other audio goes as the WAV itself. Word timestamps are asked for: each word comes with its logprob, and the doubted
    ones go back beside the text (doubted_spans). Failures come back as DictationError in plain words, without the key.
    """
    fields = [("model_id", settings["model_id"]), ("tag_audio_events", "false"),
              ("timestamps_granularity", "word")]
    if settings.get("language_code"):
        fields.append(("language_code", settings["language_code"]))
    if settings.get("no_verbatim"):
        fields.append(("no_verbatim", "true"))
    keyterms = settings.get("keyterms")
    if isinstance(keyterms, list):
        fields.extend(("keyterms", term) for term in keyterms if isinstance(term, str) and term.strip())
    if wav["rate"] == 16000 and wav["channels"] == 1:
        fields.append(("file_format", "pcm_s16le_16"))
        body, ctype = _multipart(fields, "dictation.pcm", "application/octet-stream", wav["pcm"])
    else:
        body, ctype = _multipart(fields, "dictation.wav", "audio/wav", data)
    request = urllib.request.Request(ELEVENLABS_URL, data=body, method="POST", headers={
        "xi-api-key": settings["api_key"], "Content-Type": ctype, "Accept": "application/json"})
    try:
        with opener(request) as response:
            answer = json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read() or b"null")
            detail = detail.get("detail", detail) if isinstance(detail, dict) else detail
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("status") or json.dumps(detail)[:200]
        except (OSError, ValueError):
            detail = None
        words = f" ({str(detail)[:200]})" if detail else ""
        if error.code in (401, 403):
            raise DictationError(502, "provider-key", f"ElevenLabs refused the dictation key ({error.code}){words}")
        if error.code == 429:
            raise DictationError(502, "provider-busy", f"ElevenLabs is rate-limiting or out of credit (429){words}")
        raise DictationError(502, "provider", f"ElevenLabs answered {error.code}{words}")
    except (TimeoutError, OSError) as error:  # urllib.error.URLError is an OSError
        if _is_timeout(error):
            raise DictationError(504, "timeout", "ElevenLabs did not answer in time")
        raise DictationError(502, "provider", f"ElevenLabs could not be reached ({type(error).__name__})")
    except ValueError:
        raise DictationError(502, "provider", "ElevenLabs answered something that is not JSON")
    if not isinstance(answer, dict) or not isinstance(answer.get("text"), str):
        raise DictationError(502, "provider", "ElevenLabs answered without a transcript")
    return {"text": answer["text"].strip(), "model": settings["model_id"],
            "doubted": doubted_spans(answer, _threshold(settings))}


def _is_timeout(error: BaseException | None) -> bool:
    """True when an exception or its wrapped urllib/cause chain is TimeoutError or ETIMEDOUT."""
    seen: set[int] = set()
    cur: object = error
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, TimeoutError) or getattr(cur, "errno", None) == errno.ETIMEDOUT:
            return True
        cur = getattr(cur, "reason", None) if getattr(cur, "reason", None) is not None else getattr(cur, "__cause__", None)
    return False


def _threshold(settings: dict) -> float | None:
    """doubt_logprob from the settings: null turns the doubted words off; anything but a negative number is the default."""
    value = settings.get("doubt_logprob", DEFAULTS["doubt_logprob"])
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not -50 <= value < 0:
        return DEFAULTS["doubt_logprob"]
    return float(value)


def _recorded_at(path: Path) -> float | None:
    """The moment one recording's outcome file recorded when it was written, or None when its time is not recorded.

    The time is read from the recording's own outcome file (`at`, the write-time stamp the recorder stamped into
    both names), never from the file's mtime: a copy, a restore or an rsync moves a file's time and would make an
    old recording look new."""
    try:
        raw = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None
    at = raw.get("at") if isinstance(raw, dict) else None
    if not isinstance(at, str):
        return None
    try:
        return datetime.strptime(at, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _prune(state_dir: Path, keep: int | None = None) -> dict:
    """Keep the newest KEEP recordings by the time each recorded when it was written, never by file time.

    A recording whose outcome file is missing, unreadable or carries no readable recorded time is never deleted:
    it is listed in `unrecorded`, because its age is not known and a prune must not guess. Same-second recordings
    keep their run order (the recorder's own stamp carries the write moment, the name orders one moment's runs).
    A file that cannot be removed is named in `failed` with its error, never dropped silently."""
    keep = KEEP if keep is None else keep
    with _prune_lock:
        recorded, unrecorded = [], []
        for path in sorted(state_dir.glob("*.wav")):
            at = _recorded_at(path)
            if at is None:
                unrecorded.append(path.name)
            else:
                recorded.append((at, path.name, path))
        recorded.sort(key=lambda row: (row[0], row[1]))
        removed, failed = [], []
        overflow = len(recorded) - keep
        for _, name, path in (recorded[:overflow] if overflow > 0 else ()):
            for target in (path, path.with_suffix(".json")):
                try:
                    target.unlink()
                    removed.append(target.name)
                except FileNotFoundError:
                    continue
                except OSError as error:
                    failed.append({"name": target.name, "error": error.strerror or str(error)})
        return {"kept": [name for _, name, _ in recorded[len(recorded) - keep:]] if keep else [],
                "removed": removed, "unrecorded": unrecorded, "failed": failed}


# @beacon[
#   id=opc-pane@dictation.transcribe,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=🎙's server half: save the recording first, then call ElevenLabs Scribe (scribe_v3 with no_verbatim by default, raw 16 kHz PCM where possible, word timestamps, optional keyterms from dictation.json). Returns the text and, beside it, the words Scribe doubted (doubted: spans below doubt_logprob, for ✨ Refine; [] when none or unreadable). Write the outcome beside the audio, with the page recorder's own trace when it sent one (pageTrace: where its chunks went and why; Leg 3, so nobody asks Dan for diagnostics), then prune to the newest KEEP recordings by their own recorded write times, reporting kept/removed/unrecorded/failed. DictationError carries the saved recording's id, not the key.,
# ]
def transcribe(data: bytes, *, config_path: Path | None = None, state_dir: Path | None = None,
               opener=urllib.request.urlopen, clock=time.time, trace: dict | None = None) -> dict:
    """Save one recording and return its Scribe transcript and doubted words, using any configured vocabulary hints.

    trace: the page recorder's own diagnostic rows (draft ids, states, phases; no words or audio), kept in the outcome
    file beside the recording only, never returned."""
    wav = parse_wav(data)
    settings = load_config(config_path)
    state_dir = Path(state_dir or STATE_DIR)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
    saved = f"{stamp}-{uuid.uuid4().hex[:8]}"
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(state_dir, 0o700)
        fd = os.open(state_dir / (saved + ".wav"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except OSError:
        saved = None  # nowhere to keep it: transcribe anyway, the page still holds the recording
    started = time.monotonic()
    outcome = {"provider": "elevenlabs", "audioSeconds": round(wav["seconds"], 2)}
    failure = None
    try:
        outcome.update(elevenlabs(data, wav, settings, opener=opener), status="ok")
    except DictationError as error:
        error.saved = saved
        outcome.update(status=error.status, error=str(error))
        failure = error
    seconds = round(time.monotonic() - started, 2)
    prune = None
    if saved is not None:
        try:
            (state_dir / (saved + ".json")).write_text(json.dumps(
                {**outcome, "seconds": seconds, "at": stamp,
                 **({"pageTrace": trace} if isinstance(trace, dict) else {})}, ensure_ascii=False), encoding="utf-8")
            prune = _prune(state_dir)  # write time: each recording's own recorded moment decides, never its mtime
        except OSError:
            pass
    if failure is not None:
        raise failure
    return {**outcome, "seconds": seconds, "saved": saved, **({"prune": prune} if prune is not None else {})}
