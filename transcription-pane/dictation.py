"""🎙 Dictation through the App's own microphone (POST /api/dictation): the phone records, this server transcribes.

Since 2026-11-23 Wispr Flow's iPhone keyboard records inside itself, so it hears nothing while it is hidden. The phone
page records instead, through the browser's microphone, only between two taps of its 🎙, and posts the recording here
as 16 kHz mono 16-bit WAV. ElevenLabs Scribe turns it into text with the key in
~/.config/opencode-companion/dictation.json (mode 600); the key never reaches the browser, a response or a log.

    {"provider": "elevenlabs", "elevenlabs": {"api_key": "sk_…", "model_id": "scribe_v3", "language_code": "en",
                                              "no_verbatim": true, "keyterms": ["live resume"]}}

Everything but the key is optional (the defaults below); the file is read on every request, so config edits need no
restart. Keyterms are billed by ElevenLabs and bias recognition toward those words or phrases, not a replacement rule.
Use a short list of terms relevant to the current dictation; omit it or set it to [] for unprompted transcription.
The batch API takes keyterms but no free-text chat history. Every
recording is written under ~/.local/state/opencode-companion/dictation/ before ElevenLabs is called, with its outcome
beside it, so a failed transcription loses nothing; the newest KEEP recordings stay.
"""
from __future__ import annotations

import json
import os
import struct
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

CONFIG_PATH = Path.home() / ".config" / "opencode-companion" / "dictation.json"
STATE_DIR = Path.home() / ".local" / "state" / "opencode-companion" / "dictation"
BODY_LIMIT = 40 * 1024 * 1024   # about 21 minutes of 16 kHz mono 16-bit audio
MAX_SECONDS = 20 * 60           # the page stops a recording at 20 minutes
MIN_SECONDS = 0.3
KEEP = 40
ELEVENLABS_URL = "https://api.elevenlabs.io/v1/speech-to-text"
# scribe_v3, no_verbatim: ElevenLabs drops filler words and false starts, as Wispr did; Refine does the rest.
DEFAULTS = {"model_id": "scribe_v3", "language_code": "en", "no_verbatim": True}
_prune_lock = threading.Lock()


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


def elevenlabs(data: bytes, wav: dict, settings: dict, *, opener=urllib.request.urlopen) -> dict:
    """Send one Scribe batch request with configured keyterms and raw 16 kHz mono PCM where possible.

    Other audio goes as the WAV itself. Failures come back as DictationError in plain words, without the key.
    """
    fields = [("model_id", settings["model_id"]), ("tag_audio_events", "false"),
              ("timestamps_granularity", "none")]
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
        with opener(request, timeout=min(300, 30 + wav["seconds"])) as response:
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
        if isinstance(error, TimeoutError) or "timed out" in str(error):
            raise DictationError(504, "timeout", "ElevenLabs did not answer in time")
        raise DictationError(502, "provider", f"ElevenLabs could not be reached ({type(error).__name__})")
    except ValueError:
        raise DictationError(502, "provider", "ElevenLabs answered something that is not JSON")
    if not isinstance(answer, dict) or not isinstance(answer.get("text"), str):
        raise DictationError(502, "provider", "ElevenLabs answered without a transcript")
    return {"text": answer["text"].strip(), "model": settings["model_id"]}


def _prune(state_dir: Path, keep: int | None = None):
    keep = KEEP if keep is None else keep
    with _prune_lock:
        recordings = sorted(state_dir.glob("*.wav"))
        for old in recordings[:-keep] if len(recordings) > keep else []:
            for path in (old, old.with_suffix(".json")):
                try:
                    path.unlink()
                except OSError:
                    pass


# @beacon[
#   id=opc-pane@dictation.transcribe,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=🎙's server half: save the recording first, then call ElevenLabs Scribe (scribe_v3 with no_verbatim by default, raw 16 kHz PCM where possible, optional keyterms from dictation.json). Write the outcome beside the audio and keep the newest KEEP recordings. DictationError carries the saved recording's id, not the key.,
# ]
def transcribe(data: bytes, *, config_path: Path | None = None, state_dir: Path | None = None,
               opener=urllib.request.urlopen, clock=time.time) -> dict:
    """Save one recording and return its Scribe transcript, using any configured vocabulary hints."""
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
    try:
        outcome.update(elevenlabs(data, wav, settings, opener=opener), status="ok")
        return {**outcome, "seconds": round(time.monotonic() - started, 2), "saved": saved}
    except DictationError as error:
        error.saved = saved
        outcome.update(status=error.status, error=str(error))
        raise
    finally:
        if saved is not None:
            try:
                (state_dir / (saved + ".json")).write_text(json.dumps(
                    {**outcome, "seconds": round(time.monotonic() - started, 2), "at": stamp}, ensure_ascii=False), encoding="utf-8")
                _prune(state_dir)
            except OSError:
                pass
