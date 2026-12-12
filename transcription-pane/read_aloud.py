"""Read Aloud's server half: the ElevenLabs settings, the saved results and their audio.

A conversation turn rewritten for listening (the browser runs the rewrite with Dan's own Refine provider, the way
Refine runs) is saved here, keyed to its conversation and message, split into paragraph-sized tap blocks (each also
one synthesis part), and synthesized through ElevenLabs on demand. Each part's MP3 is cached beside its item, so
the next click on the same turn replays at once. A long turn's rewrite arrives in passes and is saved as each lands
(an incomplete item that grows), so its first parts play while the rest is rewritten. The ElevenLabs key lives only in Dan's local config
(~/.config/opencode-companion/elevenlabs.json, mode 600): it never reaches the browser, a response or a log.

Storage: ~/.local/state/opencode-companion/read-aloud/items/<id>.json (the text, its chunks, the voice it was
saved with) and audio/<id>/<n>.mp3; a per-request voice is cached beside it at audio/<id>/v/<voice key>/<n>.mp3, so
a live switch never changes the saved reading. Bounded: least recently used items lose their audio first once the
audio passes the configured ceiling (cache_max_mb, default 2048), and the oldest items go once there are MAX_ITEMS.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
import model_catalog  # noqa: E402  (the one models catalog: no TTS, effort or provider list lives here)

CONFIG_PATH = Path.home() / ".config" / "opencode-companion" / "elevenlabs.json"
STATE_DIR = Path.home() / ".local" / "state" / "opencode-companion" / "read-aloud"
ENDPOINT = "https://api.elevenlabs.io/v1/text-to-speech/"
MAX_ITEMS = 3000
TEXT_LIMIT = 400_000          # one rewritten turn; the widget had no length limit either
KEY_PART = re.compile(r"[A-Za-z0-9_.:-]{1,200}")
RUN_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")  # one multi-pass rewrite (the browser's random id); a pass appends only to its run
BLOCK_CHARS = 600  # a long paragraph becomes several thumb-sized parts, never a third seek/alignment layer
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
BACKENDS = ("claude", "opencode", "view")
TOUCH_SECONDS = 60
CUE_CHARS = 240
RETRY_DELAYS = (0.5, 1, 2, 4, 8)  # the widget's elevenFetchChunk backoff, transient failures only
# The settings section (ReadAloudSettings): the rewrite's own provider/model, beside elevenlabs.json.
SETTINGS_PATH = CONFIG_PATH.parent / "read-aloud.json"
API = "https://api.elevenlabs.io"
REWRITE_MODEL = re.compile(r"[A-Za-z0-9_.:/@-]{1,200}")
VOICE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
TTS_MODEL = re.compile(r"[a-z0-9_.-]{1,80}")


def _catalog():
    """The Read-Aloud slice of the one models catalog, read fresh so a live models.json edit needs no restart."""
    return model_catalog.read_aloud_descriptor()


class ReadAloudError(Exception):
    """An error with an HTTP code and a plain-words message for the player's status line."""

    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


def split_chunks(text, limit):
    """The widget's elevenBuildChunks: paragraph (blank-line) chunks, consecutive paragraphs merged while they fit
    under `limit`, an over-long paragraph split at its last sentence end (else space) inside each window."""
    chunks, current = [], None
    for paragraph in re.split(r"\n[ \t]*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) > limit:
            if current is not None:
                chunks.append(current)
                current = None
            start = 0
            while start < len(paragraph):
                end = min(start + limit, len(paragraph))
                if end < len(paragraph):
                    window = paragraph[start:end]
                    cut = max(window.rfind(". "), window.rfind(".\n"), window.rfind("! "), window.rfind("? "))
                    if cut < limit * 0.5:
                        cut = window.rfind(" ")
                    if cut > 0:
                        end = start + cut + 1
                piece = paragraph[start:end].strip()
                if piece:
                    chunks.append(piece)
                start = end
        elif current is None:
            current = paragraph
        elif len(current) + 2 + len(paragraph) <= limit:
            current += "\n\n" + paragraph
        else:
            chunks.append(current)
            current = paragraph
    if current is not None:
        chunks.append(current)
    return chunks


def quick_start(chunks, first, *, force=False):
    """Split a long first chunk at its last sentence end (or paragraph break) within `first` characters, so playback
    can start on a short part. `force` retains this short start after paragraph separation removed the old merged
    chunk's tail; short messages and unbreakable openings stay as they are."""
    if not first or not chunks or (not force and len(chunks[0]) <= first * 1.5):
        return chunks
    head = chunks[0]
    window = head[:first]
    cut = max(window.rfind(". "), window.rfind(".\n"), window.rfind("! "), window.rfind("? "), window.rfind("\n\n"))
    if cut < first * 0.4:
        return chunks
    return [piece for piece in [head[:cut + 1].strip(), head[cut + 1:].strip()] if piece] + chunks[1:]


# @beacon[
#   id=opc-pane@listening_chunks,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=New readings use paragraph-sized tap blocks as synthesis parts: never merge paragraphs; split a long one at sentence/word boundaries up to 600 characters or chunk_chars, keep headings with the following prose, and retain the short first-audio part for each rewrite pass. Saved legacy parts are never rechunked.,
# ]
def listening_chunks(text, limit, first):
    """One tap = one exact synthesis start; heading labels stay attached to their first paragraph."""
    chunks, headings, lines = [], [], []

    def flush():
        if not lines:
            return
        paragraph = "\n".join(lines).strip()
        prefix = "\n\n".join(headings)
        room = max(1, min(limit, BLOCK_CHARS) - (len(prefix) + 2 if prefix else 0))
        pieces = split_chunks(paragraph, room)
        if not chunks:
            # Cut the prose, not the heading's blank line: a title must never become a tiny orphan part.
            opening = max(1, first - (len(prefix) + 2 if prefix else 0)) if first else 0
            pieces = quick_start(pieces, opening, force=bool(first and len(text) > first * 1.5))
        if prefix:
            pieces[0] = prefix + "\n\n" + pieces[0]
        chunks.extend(pieces)
        headings.clear()
        lines.clear()

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if HEADING.fullmatch(line):
            flush()
            headings.append(line.strip())
        elif not line.strip():
            flush()
        else:
            lines.append(line)
    flush()
    if headings:
        chunks.append("\n\n".join(headings))
    return chunks


def speech_text(text):
    """Voice a heading's title once, with a pause; formatting never goes to ElevenLabs, including its neighbours."""
    text = html.unescape(text)
    lines = []
    for line in text.splitlines():
        heading = HEADING.fullmatch(line)
        if heading:
            title = heading[2].strip()
            line = title + ("" if title.endswith((".", "!", "?", ":", "…")) else ".")
        elif re.match(r"^\s*(?:`{3,}|~{3,}|[-*_]{3,}\s*$)", line):
            continue
        else:
            line = re.sub(r"^\s*(?:>\s*|[-*+]\s+)", "", line)
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"!?\[([^\]]*)\]\([^\n)]*\)", r"\1", text)
    text = re.sub(r"</?[A-Za-z][^>]*>", "", text)
    text = re.sub(r"[`*~#]", "", text)
    text = re.sub(r"(?<!\w)_+|_+(?!\w)", "", text)
    return text.strip()


def check_key(key):
    """A turn's unchanged identity, or a content-addressed View document section (doc-16 / sec-24 hex)."""
    if (not isinstance(key, dict) or set(key) != {"backend", "conversation", "message", "part"}
            or key["backend"] not in BACKENDS
            or any(not isinstance(key[k], str) or not KEY_PART.fullmatch(key[k]) for k in ("conversation", "message", "part"))
            or not re.fullmatch(r"text|thinking:[0-9]{1,6}", key["part"])):
        raise ReadAloudError(400, "schema", "a read-aloud key needs backend, conversation, message and part (text or thinking:N)")
    if key["backend"] == "view" and (not re.fullmatch(r"doc-[0-9a-f]{16}", key["conversation"])
                                     or not re.fullmatch(r"sec-[0-9a-f]{24}", key["message"]) or key["part"] != "text"):
        raise ReadAloudError(400, "schema", "a View key needs conversation doc-16 hex, message sec-24 hex and part text")
    return {k: key[k] for k in ("backend", "conversation", "message", "part")}


def check_since(since):
    """Optional number of parts already held by the caller; absent keeps the original full reply."""
    if since is not None and (type(since) is not int or since < 0):
        raise ReadAloudError(400, "schema", "since must be a nonnegative integer part count")
    return since


def item_id(key):
    key = check_key(key)
    return hashlib.sha256(json.dumps([key[k] for k in ("backend", "conversation", "message", "part")]).encode()).hexdigest()[:32]


# @beacon[
#   id=opc-pane@ReadAloudConfig,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Reads local ElevenLabs overrides over the live models catalog defaults and bitrate table, invalidating the merged cache when either source changes; public() never carries the key.,
# ]
class ReadAloudConfig:
    def __init__(self, path=CONFIG_PATH):
        self.path, self.lock = Path(path), threading.Lock()
        self._stamp, self._data, self._error = None, None, None

    def load(self):
        """The merged settings, or raise a plain-words error naming the file when the key is missing."""
        with self.lock:
            try:
                stat = self.path.stat()
                stamp = (stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                self._stamp, self._data, self._error = None, None, "not-configured"
                raise ReadAloudError(503, "not-configured", "ElevenLabs is not set up: add your key in 🔊 Read Aloud settings "
                                     f"(⚙ here, Refine setup on the phone, ⚙ Refine settings on the desktop; it is kept in {self.path}), "
                                     "then click again") from None
            # The catalog loader is stat-cached; include its descriptor in the merge key so default edits
            # propagate without an unrelated elevenlabs.json write. Never blame catalog errors on that file.
            catalog = _catalog()
            stamp = (*stamp, catalog)
            if stamp != self._stamp:
                defaults = catalog["defaults"]
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        raise ValueError("not an object")
                    data = {**defaults, **{k: v for k, v in raw.items() if k in defaults or k == "api_key"}}
                    data["voice_settings"] = {**defaults["voice_settings"], **(raw.get("voice_settings") or {})}
                    if not isinstance(data.get("api_key"), str) or not data["api_key"].strip():
                        raise ValueError("api_key missing")
                    if data["output_format"] not in catalog["mp3_bitrate"]:
                        raise ValueError("output_format must be an mp3_* format")
                    data["chunk_chars"] = min(9500, max(300, int(data["chunk_chars"])))
                    data["continuity_chars"] = min(2000, max(0, int(data["continuity_chars"])))
                    data["first_chunk_chars"] = min(data["chunk_chars"], max(0, int(data["first_chunk_chars"])))
                    self._data, self._error = data, None
                except (OSError, ValueError, TypeError) as e:
                    self._data, self._error = None, f"{self.path} is unreadable or incomplete ({e})"
                self._stamp = stamp
            if self._data is None:
                raise ReadAloudError(503, "not-configured", "ElevenLabs settings: " + (self._error or "missing"))
            return dict(self._data)

    def public(self):
        try:
            data = self.load()
        except ReadAloudError as e:
            return {"configured": False, "error": str(e)}
        return {"configured": True, "voiceId": data["voice_id"], "voiceName": data.get("voice_name"),
                "modelId": data["model_id"], "playbackRate": data["playback_rate"], "chunkChars": data["chunk_chars"]}


# @beacon[
#   id=opc-pane@ElevenLabsVoice.synthesize,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=One chunk through ElevenLabs text-to-speech (the widget's request: voice, Multilingual v2, stability 0.5 / similarity 0.75 / speed 1.2) plus free previous/next text for an even voice across seams; the widget's backoff on network/429/5xx only, plain-words errors for a bad key, voice or quota.,
# ]
class ElevenLabsVoice:
    def __init__(self, opener=urllib.request.urlopen, sleep=time.sleep):
        self.opener, self.sleep = opener, sleep

    def synthesize(self, config, voice, text, previous_text="", next_text=""):
        body = {"text": text, "model_id": voice["model_id"], "voice_settings": voice["voice_settings"]}
        if previous_text:
            body["previous_text"] = previous_text
        if next_text:
            body["next_text"] = next_text
        url = ENDPOINT + urllib.parse.quote(voice["voice_id"], safe="") + "?output_format=" + voice["output_format"]
        last = None
        for attempt in range(len(RETRY_DELAYS) + 1):
            request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
                "xi-api-key": config["api_key"], "Content-Type": "application/json", "Accept": "audio/mpeg"})
            try:
                with self.opener(request, timeout=90) as response:
                    audio = response.read()
                    cost = response.headers.get("character-cost")
                if not audio:
                    raise ReadAloudError(502, "tts-empty", "ElevenLabs returned no audio for this part")
                return audio, int(cost) if cost and cost.isdigit() else None
            except urllib.error.HTTPError as e:
                status, detail = "", ""
                try:
                    payload = json.loads(e.read() or b"{}")
                    d = payload.get("detail") if isinstance(payload, dict) else None
                    if isinstance(d, dict):
                        status = str(d.get("status") or "")
                        detail = str(d.get("message") or status or "")
                    else:
                        detail = str(d or "")
                except (ValueError, OSError):
                    pass
                if e.code == 401:
                    raise ReadAloudError(502, "tts-key", "ElevenLabs rejected the API key (401). Check api_key in "
                                         + str(CONFIG_PATH)) from None
                if e.code in (404, 422):
                    raise ReadAloudError(502, "tts-voice", f"ElevenLabs could not use that voice or model ({e.code}"
                                         + (": " + detail if detail else "") + ")") from None
                if e.code == 429 and status == "quota_exceeded":
                    raise ReadAloudError(502, "tts-quota", "ElevenLabs quota exceeded: " + detail) from None
                if e.code != 429 and not 500 <= e.code <= 599:
                    raise ReadAloudError(502, "tts-refused", f"ElevenLabs refused this part (HTTP {e.code}"
                                         + (": " + detail if detail else "") + ")") from None
                last = f"HTTP {e.code}" + (": " + detail if detail else "")
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = "network: " + str(getattr(e, "reason", e))
            if attempt < len(RETRY_DELAYS):
                self.sleep(RETRY_DELAYS[attempt])
        raise ReadAloudError(502, "tts-unavailable", "ElevenLabs did not answer after retries (" + str(last) + ")")


def write_private_json(path, data):
    """Write a settings file atomically, owner-only (mode 600) from its first byte."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def mask_key(key):
    """What the browser may see of a key: its last four characters."""
    return "…" + key[-4:] if isinstance(key, str) and len(key) >= 8 else ("set" if key else None)


def key_print(key):
    """A short fingerprint that ties a cached voice list to the key that read it (never the key itself)."""
    return hashlib.sha256(("read-aloud:" + key).encode()).hexdigest()[:16]


class ElevenLabsAccount:
    """Read-only calls on Dan's ElevenLabs account, made only on an explicit settings action: the voices, the
    text-to-speech models and the subscription (the key test; it costs no characters)."""

    def __init__(self, opener=urllib.request.urlopen):
        self.opener = opener

    def _get(self, key, path):
        request = urllib.request.Request(API + path, method="GET", headers={"xi-api-key": key, "Accept": "application/json"})
        try:
            with self.opener(request, timeout=20) as response:
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as e:
            status, detail = "", ""
            try:
                d = json.loads(e.read() or b"{}").get("detail")
                status, detail = (d.get("status") or "", d.get("message") or "") if isinstance(d, dict) else ("", str(d or ""))
            except (ValueError, OSError, AttributeError):
                pass
            if e.code == 401 and status == "missing_permissions":
                raise ReadAloudError(502, "tts-permission", "the key works but lacks a permission ElevenLabs needs for this"
                                     + (": " + detail if detail else "")) from None
            if e.code == 401:
                raise ReadAloudError(502, "tts-key", "ElevenLabs rejected the API key (401)"
                                     + (": " + detail if detail else "")) from None
            raise ReadAloudError(502, "tts-refused", f"ElevenLabs answered HTTP {e.code}" + (": " + detail if detail else "")) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ReadAloudError(502, "tts-unavailable", "ElevenLabs could not be reached (" + str(getattr(e, "reason", e)) + ")") from None
        except ValueError:
            raise ReadAloudError(502, "tts-refused", "ElevenLabs answered something that is not JSON") from None

    def voices(self, key):
        data = self._get(key, "/v1/voices")
        rows = data.get("voices") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ReadAloudError(502, "tts-refused", "ElevenLabs answered no voice list")
        out = [{"id": v["voice_id"], "name": str(v.get("name") or v["voice_id"])[:120], "category": str(v.get("category") or "")[:40]}
               for v in rows if isinstance(v, dict) and isinstance(v.get("voice_id"), str) and VOICE_ID.fullmatch(v["voice_id"])]
        return sorted(out, key=lambda v: v["name"].lower())

    def models(self, key):
        data = self._get(key, "/v1/models")
        if not isinstance(data, list):
            raise ReadAloudError(502, "tts-refused", "ElevenLabs answered no model list")
        return [{"id": m["model_id"], "name": str(m.get("name") or m["model_id"])[:120]} for m in data
                if isinstance(m, dict) and isinstance(m.get("model_id"), str) and TTS_MODEL.fullmatch(m["model_id"])
                and m.get("can_do_text_to_speech", True)]

    def subscription(self, key):
        data = self._get(key, "/v1/user/subscription")
        return data if isinstance(data, dict) else {}


# @beacon[
#   id=opc-pane@ReadAloudSettings,
#   slice_labels=opc-pane,opc-agents-prompts,
#   kind=ast,
#   comment=The Read Aloud settings section's server half shared by phone and desktop: ElevenLabs key (elevenlabs.json, mode 600; masked in responses), voice, and the one config/models.json Read-Aloud descriptor (defaults, MP3 bitrates, fallback TTS models) plus rewrite provider/model/thinking overrides validated against its rewrite_providers and rewrite_thinking (read-aloud.json; none follows Refine). ElevenLabs is called only on test and catalog refresh; voice/model lists are cached on disk per key.,
# ]
class ReadAloudSettings:
    def __init__(self, config=None, account=None, path=SETTINGS_PATH, catalog_path=STATE_DIR / "elevenlabs-catalog.json",
                 *, config_path=None, settings_path=None):
        self.config = config if config is not None else ReadAloudConfig(config_path if config_path is not None else CONFIG_PATH)
        self.account = account or ElevenLabsAccount()
        self.path = Path(settings_path if settings_path is not None else path)
        self.catalog_path = Path(catalog_path)
        self.lock = threading.Lock()

    @staticmethod
    def _json(path, strict):
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            if strict:
                raise ReadAloudError(409, "unreadable", f"{path} is not valid JSON; fix or remove it by hand first") from None
            return {}
        if not isinstance(raw, dict):
            if strict:
                raise ReadAloudError(409, "unreadable", f"{path} is not a JSON object; fix or remove it by hand first")
            return {}
        return raw

    def _key(self, raw):
        key = raw.get("api_key")
        return key.strip() if isinstance(key, str) and key.strip() else None

    def rewrite(self):
        raw = self._json(self.path, False)
        catalog = _catalog()
        provider = raw.get("rewrite_provider") if raw.get("rewrite_provider") in catalog["rewrite_providers"] else None
        model = raw.get("rewrite_model") if provider and isinstance(raw.get("rewrite_model"), str) and REWRITE_MODEL.fullmatch(raw["rewrite_model"]) else None
        thinking = raw.get("rewrite_thinking") if raw.get("rewrite_thinking") in catalog["rewrite_thinking"] else None
        return {"provider": provider, "model": model, "thinking": thinking}

    def view(self):
        """The section's whole state: never the key, and no ElevenLabs call (the lists come from the last refresh)."""
        raw = self._json(self.config.path, False)
        key = self._key(raw)
        catalog = self._json(self.catalog_path, False)
        if not key or catalog.get("key") != key_print(key):
            catalog = {}
        descriptor = _catalog()
        defaults = descriptor["defaults"]
        public = self.config.public()
        return {"configured": public["configured"], "error": public.get("error"),
                "key": {"set": bool(key), "masked": mask_key(key)},
                "voiceId": raw.get("voice_id") if isinstance(raw.get("voice_id"), str) else defaults["voice_id"],
                "voiceName": raw.get("voice_name") if isinstance(raw.get("voice_name"), str) else None,
                "modelId": raw.get("model_id") if isinstance(raw.get("model_id"), str) else defaults["model_id"],
                "defaultModelId": defaults["model_id"], "rewrite": self.rewrite(),
                "voices": catalog.get("voices"), "models": catalog.get("models") or descriptor["fallback_tts_models"],
                "modelsFromAccount": bool(catalog.get("models")), "catalogAt": catalog.get("at"),
                "configPath": str(self.config.path)}

    def save(self, changes):
        """Save the section from the nested shape view() answers (``rewrite`` holds provider/model/thinking).

        The pane route keeps its flat camelCase fields on update(); this is the same one writer, so a caller
        holding a settings document can save exactly what it read back."""
        if not isinstance(changes, dict):
            raise ReadAloudError(400, "schema", "settings are an object")
        mapped = {key: value for key, value in changes.items() if key != "rewrite"}
        rewrite = changes.get("rewrite")
        if rewrite is not None:
            if not isinstance(rewrite, dict) or set(rewrite) - {"provider", "model", "thinking"}:
                raise ReadAloudError(400, "schema", "rewrite carries provider, model and/or thinking")
            if "provider" in rewrite:
                mapped["rewriteProvider"] = rewrite["provider"]
            if "model" in rewrite:
                mapped["rewriteModel"] = rewrite["model"]
            if "thinking" in rewrite:
                mapped["rewriteThinking"] = rewrite["thinking"]
        return self.update(mapped)

    def update(self, changes):
        """Save the fields given; an unreadable elevenlabs.json is never overwritten."""
        eleven, rewrite = {}, None
        catalog = _catalog()
        if "apiKey" in changes:
            key = changes["apiKey"]
            if not isinstance(key, str) or not re.fullmatch(r"[\x21-\x7e]{16,256}", key.strip()):
                raise ReadAloudError(400, "schema", "an ElevenLabs API key is 16 to 256 visible characters with no spaces")
            eleven["api_key"] = key.strip()
        if "voiceId" in changes:
            if not isinstance(changes["voiceId"], str) or not VOICE_ID.fullmatch(changes["voiceId"]):
                raise ReadAloudError(400, "schema", "voiceId is an ElevenLabs voice id")
            name = changes.get("voiceName")
            if name is not None and (not isinstance(name, str) or len(name) > 200):
                raise ReadAloudError(400, "schema", "voiceName is a short text")
            eleven["voice_id"], eleven["voice_name"] = changes["voiceId"], name or None
        if "modelId" in changes:
            if not isinstance(changes["modelId"], str) or not TTS_MODEL.fullmatch(changes["modelId"]):
                raise ReadAloudError(400, "schema", "modelId is an ElevenLabs model id")
            eleven["model_id"] = changes["modelId"]
        if "rewriteProvider" in changes:
            provider, model = changes["rewriteProvider"] or None, changes.get("rewriteModel") or None
            if provider is not None and provider not in catalog["rewrite_providers"]:
                raise ReadAloudError(400, "schema", "rewriteProvider is " + ", ".join(catalog["rewrite_providers"]) + " or empty (Refine's)")
            if model is not None and (provider is None or not isinstance(model, str) or not REWRITE_MODEL.fullmatch(model)):
                raise ReadAloudError(400, "schema", "rewriteModel is a model id, with a rewriteProvider")
            rewrite = {"rewrite_provider": provider, "rewrite_model": model}
        if "rewriteThinking" in changes:
            # Independent of the model: None (or empty) follows Refine's thinking level.
            thinking = changes["rewriteThinking"] or None
            if thinking is not None and thinking not in catalog["rewrite_thinking"]:
                raise ReadAloudError(400, "schema", "rewriteThinking is " + ", ".join(catalog["rewrite_thinking"]) + " or empty (Refine's)")
            rewrite = {**(rewrite or {}), "rewrite_thinking": thinking}
        with self.lock:
            if eleven:
                raw = self._json(self.config.path, True)
                write_private_json(self.config.path, {**raw, **eleven})
            if rewrite is not None:
                write_private_json(self.path, {**self._json(self.path, False), **rewrite})
        return self.view()

    def _need_key(self):
        key = self._key(self._json(self.config.path, False))
        if not key:
            raise ReadAloudError(409, "not-configured", "no ElevenLabs API key yet: paste one and save it first")
        return key

    def test(self):
        """One cheap ElevenLabs call (the subscription read, no characters billed): OK with the usage, or why not."""
        key = self._need_key()
        try:
            sub = self.account.subscription(key)
        except ReadAloudError as e:
            if e.status == "tts-permission":
                return {"ok": True, "message": "ElevenLabs accepted the key (it may not read account details: " + str(e) + ")"}
            return {"ok": False, "message": str(e)}
        bits = ["ElevenLabs accepted the key"]
        if sub.get("tier"):
            bits.append("plan " + str(sub["tier"]))
        if isinstance(sub.get("character_count"), int) and isinstance(sub.get("character_limit"), int):
            bits.append(f"{sub['character_count']:,} of {sub['character_limit']:,} characters used")
        return {"ok": True, "message": " · ".join(bits)}

    def refresh(self):
        """Read the account's voices (and its TTS models, else the fixed list) once, and cache them for this key."""
        key = self._need_key()
        voices = self.account.voices(key)
        try:
            models = self.account.models(key) or None
        except ReadAloudError:
            models = None
        with self.lock:
            write_private_json(self.catalog_path, {"key": key_print(key), "at": int(time.time() * 1000),
                                                   "voices": voices, "models": models})
        return self.view()


def voice_of(config):
    """The voice a saved item keeps, so a replay sounds like its first play even if the config changes later.

    An explicit in-player switch overrides only this voice's `voice_id` per request: the captured `model_id`,
    `voice_settings` and `output_format` still decide the sound, and the item keeps the voice above.
    """
    return {k: config[k] for k in ("voice_id", "voice_name", "model_id", "voice_settings", "output_format")}


def synthesis_identity(voice):
    """What decides one part's audio: everything about a captured voice except its display name."""
    return {k: voice.get(k) for k in ("voice_id", "model_id", "voice_settings", "output_format")}


def synthesis_digest(voice):
    """A stable key for one synthesis identity: the variant cache's directory and in-flight lock component."""
    return hashlib.sha256(json.dumps(synthesis_identity(voice), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


def mp3_seconds(size, output_format, bitrate=None):
    """A constant-bitrate MP3's length from its size: what the seek bar needs before the browser loads a chunk.

    A caller reading many parts passes the catalog's bitrate table once, so a long item view costs one read."""
    catalog = None if bitrate is not None else _catalog()
    table = bitrate if bitrate is not None else catalog["mp3_bitrate"]
    rate = table.get(output_format)
    if rate is None:
        descriptor = catalog if catalog is not None else _catalog()
        rate = table[descriptor["defaults"]["output_format"]]
    return round(size * 8 / rate, 2)


# @beacon[
#   id=opc-pane@ReadAloudStore,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Saved readings and View sections retain exact parts and MP3s; passes append stable parts with optional since replies. Defaults bitrates and cache ceiling come from the shared models catalog. A lazy item/audio-size index avoids rescanning per synthesis and counts every voice variant; cache-use timestamps persist at most once a minute. Parts keep continuity and saved synthesis choices; explicit voiceId caches a variant beside the part. Short cues share this cache by text and synthesis voice.,
# ]
class ReadAloudStore:
    def __init__(self, root=STATE_DIR, config=None, voice=None, clock=time.time):
        self.root = Path(root)
        self.config = config or ReadAloudConfig()
        self.voice = voice or ElevenLabsVoice()
        self.clock = clock
        self.lock = threading.RLock()
        self.flights: dict = {}
        self.items = None  # lazy metadata only: never retain every reading's text in memory
        self.audio_bytes = 0

    # ---- files
    def _item_path(self, ident):
        return self.root / "items" / (ident + ".json")

    def _audio_dir(self, ident):
        return self.root / "audio" / ident

    def _read(self, ident):
        try:
            data = json.loads(self._item_path(ident).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return None  # an unreadable item is treated as absent; saving again replaces it
        return data if isinstance(data, dict) and data.get("id") == ident else None

    def _write(self, item):
        path = self._item_path(item["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        if self.items is not None:
            entry = self.items.setdefault(item["id"], {"audio": {}})
            entry.update(usedAt=item.get("usedAt", 0), writtenAt=item.get("usedAt", 0))

    def _ensure_index(self):
        """One disk inventory on first use; subsequent saves/syntheses update only the affected entry.

        Every MP3 under an item counts, a per-voice variant too, so the cache ceiling covers both."""
        if self.items is not None:
            return
        items, total = {}, 0
        for path in (self.root / "items").glob("*.json"):
            item = self._read(path.stem)
            if item is None:
                continue
            audio = {}
            for f in self._audio_dir(item["id"]).rglob("*.mp3"):
                slot = self._audio_slot(f, item["id"])
                if slot is not None and f.is_file():
                    audio[slot] = f.stat().st_size
            items[item["id"]] = {"usedAt": item.get("usedAt", 0), "writtenAt": item.get("usedAt", 0), "audio": audio}
            total += sum(audio.values())
        self.items, self.audio_bytes = items, total

    def _audio_slot(self, path, ident):
        """The cache slot one MP3 on disk belongs to: its part number, or (voice key, part) for a variant."""
        parts = path.relative_to(self._audio_dir(ident)).parts
        if len(parts) == 1 and path.stem.isdecimal():
            return int(path.stem)
        if len(parts) == 3 and parts[0] == "v" and re.fullmatch(r"[0-9a-f]{32}", parts[1]) and path.stem.isdecimal():
            return (parts[1], int(path.stem))
        return None

    def _audio_path(self, ident, slot):
        """A saved part's own MP3, or one lazy per-voice variant keyed by synthesis identity."""
        if isinstance(slot, int):
            return self._audio_dir(ident) / f"{slot}.mp3"
        return self._audio_dir(ident) / "v" / slot[0] / f"{slot[1]}.mp3"

    def _audio_size(self, ident, slot, size):
        """Keep byte totals and per-part display metadata in step with one written or removed MP3."""
        audio = self.items[ident]["audio"]
        self.audio_bytes -= audio.pop(slot, 0)
        if size is not None:
            audio[slot] = size
            self.audio_bytes += size

    def _view(self, item, since=None):
        """Original full reply, or only parts at/after since, with absolute indexes and no repeated text body."""
        self._ensure_index()
        catalog = _catalog()
        voice = item.get("voice") or {}
        fmt = voice.get("output_format", catalog["defaults"]["output_format"])
        chunks = []
        start = since if since is not None and since <= len(item["chunks"]) else 0
        for index in range(start, len(item["chunks"])):
            chunk = item["chunks"][index]
            size = self.items[item["id"]]["audio"].get(index)
            spoken = item.get("speech", item["chunks"])[index]
            chunks.append({"index": index, "text": chunk, "chars": len(spoken), "cached": size is not None,
                           "bytes": size, "seconds": mp3_seconds(size, fmt, catalog["mp3_bitrate"]) if size else None})
        result = {"id": item["id"], "key": item["key"], "sourceHash": item["sourceHash"], "text": item["text"],
                "chunks": chunks, "meta": item.get("meta") or {}, "createdAt": item["createdAt"],
                "complete": item.get("complete", True),
                "voice": {"voiceId": voice["voice_id"], "modelId": voice["model_id"],
                          "voiceName": voice.get("voice_name")} if voice else None,
                "characterCost": sum(item.get("costs", {}).values()) if item.get("costs") else None}
        if since is not None:
            del result["text"]
            result.update(since=start, chunkCount=len(item["chunks"]))
        return result

    # ---- operations
    def get(self, key, since=None):
        since = check_since(since)
        ident = item_id(key)
        with self.lock:
            self._ensure_index()
            item = self._read(ident)
            if item is None:
                return {"found": False, "id": ident, "config": self.config.public()}
            self._touch(ident)
            return {"found": True, "id": ident, "item": self._view(item, since), "config": self.config.public()}

    def save(self, key, source_hash, text, meta=None, run=None, segment=None, done=True, since=None):
        """Replace this turn's saved result (its old audio goes with it) and answer the new item.

        A long message's rewrite arrives in passes, saved as each lands so its audio can start: segment 0 of a run
        starts a new, incomplete item; each later segment of the same run appends its text and its own parts (each
        pass split on its own into paragraph-sized tap/synthesis parts, with its first part short), so the parts
        already handed to the voice never move and a replay reuses every MP3; `done` on the last completes it.
        Headings remain in display text; the separately saved speech has no Markdown. Old items are read as-is.
        Optional since returns only the new parts (no full text); a replacement always starts that delta at zero."""
        key = check_key(key)
        since = check_since(since)
        if not isinstance(source_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", source_hash):
            raise ReadAloudError(400, "schema", "sourceHash must be the message text's SHA-256 (64 hex)")
        if not isinstance(text, str) or not text.strip():
            raise ReadAloudError(400, "schema", "nothing to save: the rewritten text is empty")
        if len(text) > TEXT_LIMIT:
            raise ReadAloudError(413, "too-large", "the rewritten text is too long to save")
        meta = meta if isinstance(meta, dict) else {}
        if len(json.dumps(meta)) > 16 * 1024:
            raise ReadAloudError(400, "schema", "meta is too large")
        if segment is None:
            if run is not None or done is not True:
                raise ReadAloudError(400, "schema", "run and done belong to a pass (with its segment)")
        elif (not isinstance(run, str) or not RUN_ID.fullmatch(run) or type(segment) is not int or not 0 <= segment < 1000
              or type(done) is not bool):
            raise ReadAloudError(400, "schema", "a pass needs run (8-64 letters, digits, - or _), segment 0-999 and done true|false")
        try:
            config = self.config.load()
        except ReadAloudError:
            config = None  # the rewrite is kept anyway; its voice is chosen when ElevenLabs is set up
        ident = item_id(key)
        defaults = config or _catalog()["defaults"]
        chunks = listening_chunks(text, defaults["chunk_chars"], defaults["first_chunk_chars"])
        speech = [speech_text(chunk) for chunk in chunks]
        if not chunks or not all(speech):
            raise ReadAloudError(400, "schema", "nothing to read: the rewritten text has no words")
        if segment:
            with self.lock:
                self._ensure_index()
                item = self._read(ident)
                if (item is None or item.get("run") != run or item.get("complete", True) or item["sourceHash"] != source_hash
                        or len(item.get("segments") or []) != segment):
                    raise ReadAloudError(409, "replaced", "this reading was restarted meanwhile (another tab or device); "
                                         "what was already rewritten stays in this player")
                if len(item["text"]) + 2 + len(text) > TEXT_LIMIT:
                    raise ReadAloudError(413, "too-large", "the rewritten text is too long to save")
                item["text"] += "\n\n" + text
                # An in-flight rewrite begun by the previous server may still append after activation.
                # Its existing speech is its original chunk text; never rechunk or invalidate cached audio.
                item["speech"] = item.get("speech", item["chunks"]).copy() + speech
                item["chunks"] += chunks
                item["segments"].append(len(chunks))
                item["complete"] = done
                item["meta"] = meta or item.get("meta") or {}
                item["usedAt"] = self.clock()
                self._write(item)
                return {"found": True, "id": ident, "item": self._view(item, since), "config": self.config.public()}
        now = self.clock()
        item = {"schemaVersion": 1, "id": ident, "key": key, "sourceHash": source_hash, "text": text, "chunks": chunks, "speech": speech,
                "voice": voice_of(config) if config else None,
                "continuity": defaults["continuity_chars"], "meta": meta, "createdAt": now, "usedAt": now, "costs": {}}
        if segment is not None:
            item.update(run=run, segments=[len(chunks)], complete=done)
        with self.lock:
            self._ensure_index()
            shutil.rmtree(self._audio_dir(ident), ignore_errors=True)
            if ident in self.items:
                self.audio_bytes -= sum(self.items.pop(ident)["audio"].values())
            self._write(item)
            self._prune(keep=ident)
            return {"found": True, "id": ident, "item": self._view(item, 0 if since is not None else None),
                    "config": self.config.public()}

    # @beacon[
    #   id=opc-pane@ReadAloudStore.cue,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=POST /api/read-aloud/cue's short plain-text clip: at most 240 characters; text plus voice/model/settings/format address one ordinary cached item and one independently deduplicated audio part. Voice renames and API-key changes reuse it; synthesis voice changes do not. Existing Auto-play CUE_KEY items stay untouched.,
    # ]
    def cue(self, text):
        """One short lead-in, cached across devices by exact text and current synthesis voice, not the API key."""
        if not isinstance(text, str) or not text.strip() or len(text) > CUE_CHARS:
            raise ReadAloudError(400, "schema", "a cue needs nonempty text of at most 240 characters")
        config = self.config.load()
        voice = voice_of(config)
        sound = {k: v for k, v in voice.items() if k != "voice_name"}
        digest = hashlib.sha256(json.dumps([text, sound], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        key = {"backend": "claude", "conversation": "read-aloud-cue", "message": "cue-" + digest[:24], "part": "text"}
        ident = item_id(key)
        with self.lock:
            self._ensure_index()
            if self._read(ident) is None:
                now = self.clock()
                self._write({"schemaVersion": 1, "id": ident, "key": key,
                             "sourceHash": hashlib.sha256(text.encode()).hexdigest(), "text": text,
                             "chunks": [text], "speech": [text], "voice": voice, "continuity": 0,
                             "meta": {"cue": True}, "createdAt": now, "usedAt": now, "costs": {}})
                self._prune(keep=ident)
        return self.audio(ident, 0)

    # @beacon[
    #   id=opc-pane@ReadAloudStore.audio,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=One independently deduplicated MP3 part using catalog-owned defaults and bitrate metadata: optional captured createdAt/sourceHash is checked before acquisition and cached return; replacement across synthesis is rejected too. A per-request voiceId changes only the saved voice id and caches its own synthesis variant, preserving captured model settings format and all other devices. Unpinned and cue callers retain their interface.,
    # ]
    def audio(self, ident, index, generation=None, voice_id=None):
        """One part, optionally pinned to captured createdAt/sourceHash, never a replacement's cached or fresh speech.

        `voice_id` re-voices this request only: the item's captured model, voice settings and output format still
        decide the sound, and its audio goes in a lazy per-voice variant (keyed by synthesis identity, so identical
        requests share one flight and one file) instead of the saved part. Saved words, parts, captured voice and text
        generation stay unchanged; use/cost metadata still records the request.
        Matching generations use the existing per-part flight/cache; unpinned callers (including cue) are unchanged.
        New items voice saved speech, legacy items their original text. No old-generation MP3 retention is promised.
        """
        if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}", ident) or type(index) is not int or index < 0:
            raise ReadAloudError(400, "schema", "audio needs an item id and a chunk number")
        if voice_id is not None and (not isinstance(voice_id, str) or not VOICE_ID.fullmatch(voice_id)):
            raise ReadAloudError(400, "schema", "an audio voiceId is an ElevenLabs voice id")
        if generation is not None and (not isinstance(generation, dict) or set(generation) != {"createdAt", "sourceHash"}
                or type(generation["createdAt"]) not in (int, float)
                or not -float("inf") < generation["createdAt"] < float("inf")
                or not isinstance(generation["sourceHash"], str) or not re.fullmatch(r"[0-9a-f]{64}", generation["sourceHash"])):
            raise ReadAloudError(400, "schema", "audio generation needs createdAt (finite number) and sourceHash (64 hex)")
        requested = (generation["createdAt"], generation["sourceHash"]) if generation is not None else None
        with self.lock:
            self._ensure_index()
            item = self._read(ident)
            if item is None:
                raise ReadAloudError(404, "missing", "this read-aloud result is no longer saved; regenerate it")
            captured = (item["createdAt"], item["sourceHash"])
            if requested is not None and requested != captured:
                raise ReadAloudError(409, "replaced", "this result was regenerated meanwhile; what was already loaded stays in this player")
            if index >= len(item["chunks"]):
                raise ReadAloudError(400, "schema", "no such part")
            override = None
            if voice_id is None:
                slot, flight_key = index, (ident, index)
            else:
                base = item.get("voice")
                if base is None:
                    base = voice_of(self.config.load())  # saved before setup: today's capture, never a second one
                override = {**base, "voice_id": voice_id, "voice_name": None}
                digest = synthesis_digest(override)
                slot = index if digest == synthesis_digest(base) else (digest, index)
                flight_key = (ident, index) if isinstance(slot, int) else (ident, index, digest)
            flight = self.flights.setdefault(flight_key, threading.Lock())
        path = self._audio_path(ident, slot)
        with flight:  # the player's fetch and its prefetch of the same part never pay twice
            with self.lock:
                current = self._read(ident)
                if current is None or (current["createdAt"], current["sourceHash"]) != captured:
                    raise ReadAloudError(409, "replaced", "this result was regenerated meanwhile; play it again")
                if override is not None:
                    # A legacy caller may have fixed a previously unset captured voice while we waited for its
                    # base-part flight. Re-evaluate before a cache hit too, never return that caller's other voice.
                    base_now = current.get("voice") or base
                    slot = index if synthesis_digest(override) == synthesis_digest(base_now) else (digest, index)
                    path = self._audio_path(ident, slot)
                if path.is_file():
                    data = path.read_bytes()
                    self._audio_size(ident, slot, len(data))
                    self._touch(ident)
                    fmt = (override or current.get("voice") or _catalog()["defaults"])["output_format"]
                    return data, True, mp3_seconds(len(data), fmt)
                self._audio_size(ident, slot, None)
                item = current
            config = self.config.load()  # no key: a plain-words "set it up" error, the saved text untouched
            voice = override or item.get("voice") or voice_of(config)
            chunks, keep = item.get("speech", item["chunks"]), int(item.get("continuity", 0))
            previous = "\n\n".join(chunks[:index])[-keep:] if keep and index else ""
            following = "\n\n".join(chunks[index + 1:])[:keep] if keep else ""
            data, cost = self.voice.synthesize(config, voice, chunks[index], previous, following)
            with self.lock:
                current = self._read(ident)
                if current is None or (current["createdAt"], current["sourceHash"]) != captured:
                    # Regenerated or evicted while this part was synthesized: never mix voices or texts.
                    raise ReadAloudError(409, "replaced", "this result was regenerated meanwhile; play it again")
                if override is None:
                    if current.get("voice") not in (None, voice):
                        raise ReadAloudError(409, "replaced", "this result's voice changed meanwhile; play it again")
                    cost_key = str(index)
                else:
                    # Another device may have fixed the captured voice while this part synthesized: write where
                    # that identity belongs now, never over the reading's own part.
                    base_now = current.get("voice") or voice_of(config)
                    slot = index if synthesis_digest(override) == synthesis_digest(base_now) else (digest, index)
                    cost_key = str(index) if isinstance(slot, int) else f"v:{slot[0]}:{slot[1]}"
                path = self._audio_path(ident, slot)
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, path)
                if override is None or (isinstance(slot, int) and current.get("voice") is None):
                    current["voice"] = voice  # the first base synthesis fixes the voice of an item saved before setup
                current.setdefault("costs", {})[cost_key] = cost if cost is not None else len(chunks[index])
                current["usedAt"] = self.clock()
                self._audio_size(ident, slot, len(data))
                self._write(current)
                self._prune(keep=ident)
            return data, False, mp3_seconds(len(data), voice["output_format"])

    def _touch(self, ident):
        """Always update the in-memory LRU; write a use-only timestamp at most once a minute per item."""
        with self.lock:
            self._ensure_index()
            entry = self.items.get(ident)
            if entry is not None:
                now = self.clock()
                entry["usedAt"] = now
                if now - entry["writtenAt"] >= TOUCH_SECONDS:
                    item = self._read(ident)
                    if item is not None:
                        item["usedAt"] = now
                        self._write(item)

    def _prune(self, keep=None):
        """Indexed LRU eviction: no disk inventory after first use, and no sort while both ceilings fit."""
        self._ensure_index()
        defaults = _catalog()["defaults"]
        try:
            limit = int(self.config.load().get("cache_max_mb", defaults["cache_max_mb"])) * 1024 * 1024
        except ReadAloudError:
            limit = defaults["cache_max_mb"] * 1024 * 1024
        if len(self.items) <= MAX_ITEMS and self.audio_bytes <= limit:
            return
        for ident in sorted(self.items, key=lambda ident: (self.items[ident]["usedAt"], ident)):
            if len(self.items) <= MAX_ITEMS and self.audio_bytes <= limit:
                break
            if ident == keep:
                continue
            entry = self.items[ident]
            if len(self.items) > MAX_ITEMS or entry["audio"]:
                shutil.rmtree(self._audio_dir(ident), ignore_errors=True)
                self.audio_bytes -= sum(entry["audio"].values())
                entry["audio"].clear()
            if len(self.items) > MAX_ITEMS:
                self._item_path(ident).unlink(missing_ok=True)
                del self.items[ident]
