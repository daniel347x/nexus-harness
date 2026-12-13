#!/usr/bin/env python3
"""Transcription pane server: serves the pane, relays which session CodeNomad has open, and proxies OpenCode.

Runs in WSL on 127.0.0.1:9911; Windows reaches it through WSL's localhost forwarding, like CodeNomad (9899).
Open http://127.0.0.1:9911 in a Chrome split view beside CodeNomad.

  GET  /                          the pane (static/)
  ANY  /oc/<path>                 proxied to the OpenCode service with its Basic auth added (the password never
                                  reaches the page); e.g. /oc/api/session, /oc/api/session/<sid>/prompt
  POST /api/active-session        ordered session/model/thinking observations from the CodeNomad watcher, text/plain
                                  (a "simple" request, so no CORS preflight)
  GET  /api/active-session        latest report, selection revision and freshness (memory only)
  POST /api/send                  pane-only JSON Send: validate/switch thinking before prompt; never switch for queue
  POST /api/tool-selection        exact CodeNomad-origin text/plain deliberate click; metadata-only CORS ACK
  GET  /api/tool-selection        pane-only independent inspector epoch/revision/selection (memory only)
  POST /api/tool-selection/clear  pane-only JSON compare-and-clear; retain click ordering watermark
  GET  /api/tool-record           pane-only revision-bound, locally associated selected tool part; bounded read
  POST /api/focus-request         pane-only JSON "Open in CodeNomad" {sessionId, directory, title, parentId, nonce}
  GET  /api/focus-request         the current request and its state (pane, or a CodeNomad page with ?watcherId=)
  POST /api/focus-request/claim   CodeNomad text/plain compare-and-claim {nonce, watcherId, visible}
  POST /api/focus-request/report  CodeNomad text/plain outcome {nonce, watcherId, code done|failed|no-tab, ...}
  GET  /api/usage[?account=LABEL&refresh=1&renew=1] cached allotments; explicit renew alone starts native Claude /context (the
                                  default view and the same named active label share it) beside an
                                  independent GPT cache; named views read only that Claude login;
                                  every answer also carries the one cached Neon account batch
                                  (per-account room, age, next hourly read; a Neon failure is nested);
                                  same origin policy as /m, no account selection or session action
  GET  /api/telemetry?program=CORE | ?sid=ID[&sid=ID…]
                                  oc.sh telemetry's numbers for the program views' session rows (pane_telemetry.py);
                                  same origin policy as /m, read-only, local records only
  GET  /api/pins                  every ★ pin in the one SessionPins store (session and program keys);
                                  same origin policy as /m, read-only
  POST /api/pins                  {schemaVersion 1, key, pinned} or {schemaVersion 1, key, mark keep|null}:
                                  set/clear one ★ pin or its Keep mark and answer the
                                   store's pins; same origin policy as /m
  GET  /api/showcase              every visual-only 📌 pin from the Library's app-marks/sidebar-showcase.json
                                    with its WSL lock (never favorites, cards or Workflowy); same origin policy as /m
  POST /api/showcase             {schemaVersion 1, key, pinned}: set/clear one showcase pin and answer the
                                   store's showcase; same origin policy as /m, no cap or confirmation
  GET  /api/bookmarks             every 🔖 program find-again mark in program-bookmarks.json; same /m origin policy
  POST /api/bookmarks             {schemaVersion 1, key program:CORE, pinned}: set/clear one Bookmarks entry,
                                   shared by live and History; no Cards, live-list or trimming effect
  GET  /api/session-notes         every session note in session-notes.json; same /m origin policy
  POST /api/session-notes         {schemaVersion 1, key session:KEY, note}: set one SessionNotes entry ('' clears it),
                                   shared by live and History; no star, Cards, live-list or trimming effect
  GET  /api/item-stars[?rev=R]    every active ☆ item favorite (message or tool call) from the Manager Library's
                                  item-favorites/index.json; ?key=K one saved copy; same origin policy as /m
  POST /api/item-stars            {schemaVersion 1, key, ref, starred true[, label]} reads the item again by its
                                  permanent key (the ref is a hint; an expired ref is relocated live, then History)
                                  and saves it whole, or labelled partial/preview (body read back first);
                                  {…, key, starred false} unstars (kept, restorable);
                                  {…, key, note} sets the note (multi-line; also an unstarred, retained entry's).
                                  The index replies carry retainedNotes too, and retainedNoted (the retained entries
                                  that carry a note, whole, for the ★ list's 📝 group). No cap, expiry or confirmation
  GET  /api/item-stars/resolve?key=K  where a starred item's conversation is now: live, 📦 History, or neither
  GET  /api/item-stars/note-context?key=K[&ref=R][&subject=whole][&historyMode=whole|budgeted][&budgetBytes=N]  the noted item from its saved
                                  copy (cut head and tail; subject=whole, the reply view's: a message uncut) and its own
                                  conversation before and after it (live, else History), for the Edit Note window's
                                  Refine; key=session:… instead reads that
                                  session's whole conversation for its note's Refine; same origin policy as /m
  POST /api/note-writer           {schemaVersion 1, system, user, model, effort}: Claude writes the note, one sealed
                                  one-shot Claude Code call on the Max login selected for new work (note_writer.py: no
                                  session saved, no tools/MCP, never an API key), answering its text; same origin policy as /m
  GET  /api/dictation             🎙: whether the phone's own-microphone dictation is set up (provider, model; never the key)
  POST /api/dictation             🎙: one audio/wav recording → its words from ElevenLabs Scribe with the key in
                                  dictation.json (dictation.py; the recording kept under the state folder); same origin as /m
   POST /api/boom                 💥 Boom: list/program snapshots, questions/answer history, asynchronous rebuild/ask
                                   and operation observations through fixed oc.sh view routes off the request thread
                                   (boom_bridge.py). Questions go on stdin; exact CLI answers are not re-derived.
                                   Ordinary program reuse lasts 600 s unless refresh; same origin policy as /m
  GET  /api/standing-agents[?refresh=1]  🎛️ 📥 declared roles from AppRoomHub's demand-driven health and holder reading,
                                   projected by standing_agents.py and reused 15 s; no status child or idle SQL poll
  GET  /api/neon/sessions          fresh distinct session and native process counts from `oc.sh neon_switch quiet --json`,
                                   enriched optionally from `health.lifecycle.neon.live` and keyed host cards; no cache or timeout
  GET  /api/claude/open-sessions   a fresh open Claude session count from `oc.sh unbog show --json`;
                                   pages the host's live inventory; no cache, history walk or count timeout
  GET  /api/standing-agents/inbox-log?since=24h|7d|all[&refresh=1]  the inbox's history (`oc.sh inbox_agent log --json`),
                                  its events unchanged; read-only, nothing stored; same origin policy as /m
  GET  /api/desk/history?since=1h|6h|24h|7d|all[&refresh=1]  ⚖️ the Desk's decisions in View: every ruling of every
                                  outcome and state (`oc.sh desk history --json`, a child off the request thread,
                                  desk_history.py), newest first, reused 15 s; read-only, nothing stored; same origin as /m
  POST /api/desk/explain           one fixed explicit-id report request through DeskHistory, same-origin JSON only
  GET  /api/backup/status         💾 the backup warning box's reading: `oc.sh backup status --json` and History's capture
                                  state, read by oc.sh children off the request thread (backup_status.py), reused 45 s
  GET  /api/native/status         🧬 the runtime-compatibility title-bar item's reading: `oc.sh native status --json`
                                  through the newest published scripts/oc.sh off the request thread (native_status.py), reused 45 s
  GET  /api/program-cards          every favorite grouped from Library cards/pins and existing live/seal evidence;
                                    mark locks stay in WSL lock_dir; `pauses` (U03): Program Core's pauses in force
                                    for every program the answer and the rows can show (program_cards.pauses)
  GET  /api/program-cards?core=CORE[&fresh=1] one card, starred or not; fresh heals from Workflowy within ~2 s,
                                  failing soft to the local copy; same origin policy as /m on every card route
  GET  /api/program-cards/progress?cores=A,B  the listed programs' progress lines from local cards (the Running strip); local-only
  GET  /api/program-shape?program=CORE  Meta's program(p, shape=True).shape for a pinned Running card (program_shape.py):
                                  read-only, from Meta's index; on a pin, then only when its listed facts change, never
                                  polled; 404 unknown, 413 past 1 MiB
  POST /api/program-cards/clear    {schemaVersion 1, group forgettable | cores [...]}: unstar, never seal
  POST /api/program-cards/restore  {schemaVersion 1, cleared [...]}: Undo with original pin timestamps/fields
  GET  /api/program-seal           the seal queue (paused, every queued, running and recent entry) and the last
                                   status scan (every unsealed program's status word, 🗄️, and the seal-note check)
  POST /api/program-seal           {schemaVersion 1, action seal | unseal | release | release_revoke | pause |
                                   unpause | cancel | resume | dismiss, …}: queue a Seal (items [{core, outcome,
                                   clear_star}], via, batch), a Release or its Revoke, a ⏸ Pause or ▶ Unpause (one
                                   item [{core}], never a batch), an Unseal/Undo (cores, via), cancel not-started
                                   entries, Resume after the queue's own pause, forget shown rows
  GET  /api/view/roots            View's recent roots (the outer history), shared by the phone and the desktop:
                                  each root's card, most recently used first; same origin policy as /m
  POST /api/view/roots            {schemaVersion 1, op visit|open|save|note|remove|limit, …}: one change, answered
                                  with the list (visit and open also with that root's whole inner history)
  GET|POST /api/marks/<kind>      the marks layer's one route (marks.py KINDS): round-reads, view-saved, and the marks
                                  above as kinds over their unchanged stores (stars, showcase, bookmarks, session-notes,
                                  view-roots), whose own routes above remain as aliases; same origin policy as /m
  GET  /api/opencode/activity      the sidebar's fast busy map (OpenCode's /api/session/active) and every busy
                                  session's still-open tool calls; same origin policy as /m, read-only, cached ~1 s
  GET|HEAD /files/<absolute path> one local file for View's images (/files/mnt/e/…; E:/… is /mnt/e/…), streamed with
                                  ETag/Last-Modified revalidation; same origin policy as /m, no folder allowlist
  POST /api/files/meta            {"paths": [...]} → each file's existence, size, mtime, type and image width/height
  GET  /api/claude/accounts       selected and running accounts, named sign-in health, and the last switch
  POST /api/claude/account-renewal start, paste or close one private named login attempt; no effect on the selector
  POST /api/claude/account-switch one durable, enrolled-label switch {schemaVersion 1, backend, account, operationId},
                                  queued through the existing guarded restart; the same operationId never starts a second
  GET  /api/claude/account-switch[?operationId=…] the operation's phase: waiting → switching → active (or refused/failed)
  POST /api/claude/account-switch/cancel atomically cancel a waiting operation before old-process stopping begins
  GET  /api/read-aloud/context    the conversation's prose before one message (Refine's own context readers, cut at
                                  `before`): backend=claude&targetRef=… or backend=opencode&id=ses_…
  GET  /api/read-aloud/item       a saved read-aloud result for backend/conversation/message/part, with the voice
                                  settings (never the ElevenLabs key)
  POST /api/read-aloud/item       save a rewrite {schemaVersion 1, key, sourceHash, text, meta}; replaces old audio. A
                                  long one arrives pass by pass (+ run, segment, done): segment 0 starts an incomplete
                                  item, later segments of that run append their parts, done completes it
  POST /api/read-aloud/audio      one chunk's MP3 {schemaVersion 1, id, chunk, generation?, voiceId?}: cached, else
                                  synthesized once now; an optional voiceId re-voices this request only
  POST /api/read-aloud/cue        one short clip {schemaVersion 1, text} (at most 240 characters), cached by text/voice
  GET  /api/read-aloud/settings   the 🔊 Read Aloud settings: masked ElevenLabs key, voice, TTS model, the rewrite's
                                  provider/model override, the cached voice/model lists (no ElevenLabs call)
  POST /api/read-aloud/settings   save {schemaVersion 1, apiKey?, voiceId?, voiceName?, modelId?, rewriteProvider?,
                                  rewriteModel?, rewriteThinking?}; the key goes to elevenlabs.json (mode 600) and never comes back
  POST /api/read-aloud/settings/test     {schemaVersion 1}: one subscription read, {ok, message}
  POST /api/read-aloud/settings/catalog  {schemaVersion 1}: read the account's voices and TTS models now, cache them
"""
from __future__ import annotations

import argparse
import ast
import copy
from contextlib import contextmanager, nullcontext
import datetime
from email.header import decode_header, make_header
from email.utils import formatdate, parsedate_to_datetime
import glob
import gzip
import hashlib
import ipaddress
import json
import math
import mimetypes
import os
import pathlib
import re
import select
import signal
import socket
import sqlite3
import stat
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import NamedTuple
from urllib.parse import quote, unquote, urlencode, urlsplit, parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
STATIC = HERE / "static"
sys.path.insert(0, str(HERE))
from claude_reader import ClaudeReader, ReaderError, envelope  # noqa: E402
sys.path.insert(0, str(HERE.parent / "scripts"))
from engine.store import ProgNotMigrated, StaleBuildError  # noqa: E402  (the fail-closed cutover and breaking-epoch gates)
import published_source  # noqa: E402
from oc_client import OPENCODE_BASE, auth_header  # noqa: E402  (the one OpenCode client: base URL + password)
from glimpse_client import GlimpseClient, GlimpseError  # noqa: E402  (oc_view owns daemon URL/token lookup)
import app_metadata
from claude_live import ClaudeFacade, HistoryRequestGone, _card_to_record, host_row_fields, normalize_agy_record  # noqa: E402
import session_card  # noqa: E402
from claude_glance import ClaudeGlance  # noqa: E402
import claude_accounts  # noqa: E402  (the one durable account-switch operation)
import chatgpt_accounts  # noqa: E402  (public native inventory and optional quota bindings)
from chatgpt_switch import ChatGptSwitch  # noqa: E402  (receipts around native activation, not a selector)
import claude_launch  # noqa: E402
import model_catalog  # noqa: E402  (the one models catalog behind GET /api/app/metadata)
from opencode_programs import OpenCodePrograms  # noqa: E402
from opencode_conversation import OpenCodeConversation, PROVIDER_FIELDS, safe_ref  # noqa: E402
from opencode_managers import OpenCodeManagers  # noqa: E402
from tool_diff import opencode_diff  # noqa: E402
from codenomad_focus import FocusRequests  # noqa: E402
from pane_telemetry import MAX_SIDS as TELEMETRY_MAX_SIDS, PaneTelemetry  # noqa: E402
from read_aloud import VOICE_ID, ReadAloudError, ReadAloudSettings, ReadAloudStore  # noqa: E402
from history_archive import HistoryArchive, encode_answer  # noqa: E402
from universe import UniverseEvidence  # noqa: E402  (the one live-universe evidence and its SessionPins)
from program_cards import ProgramCards, core_of as program_card_core  # noqa: E402
import pane_program_cards  # noqa: E402
import oc_seal_ledger  # noqa: E402  (the Library seal index: sealed now, and reopen lines for Seal again)
from seal_queue import SealQueue, SealScan, QueueError  # noqa: E402  (started in main only)
from view_roots import BODY_LIMIT as VIEW_ROOTS_BODY_LIMIT, Missing as ViewRootMissing, ViewRoots, _description as view_root_description  # noqa: E402
from showcase import Showcase  # noqa: E402  (the visual-only 📌 store beside the one ★ store)
from bookmarks import Bookmarks  # noqa: E402  (🔖 find-again programs, independent of live membership)
from session_notes import SessionNotes  # noqa: E402  (session notes, independent of the star store)
import item_keys  # noqa: E402  (the one ☆ item-key grammar the readers stamp)
from item_stars import CaptureError, ItemStars, capture_item, live_snapshot, locate_item  # noqa: E402  (☆ items in the Manager Library)
import note_context  # noqa: E402  (a starred item's note context for the Edit Note window's Refine)
import dictation  # noqa: E402  (🎙: the phone's own recording turned into text by the provider dictation.json names)
import note_saves  # noqa: E402  (C8 field-only saves and exact recovery queries; stores own locks/publication)
import note_writer  # noqa: E402  (Claude writes the note: one sealed one-shot Claude Code call on the subscription)
import marks  # noqa: E402  (the marks layer: one /api/marks/<kind> route for every declared mark kind)
from engine.mark import MarkMigrationPendingError  # noqa: E402  (every live mark path fails closed until the import ran)
from view_writer import resolve_writer, WriterSources  # noqa: E402  (read-only View attribution, request-local)
import boom_bridge  # noqa: E402  (💥 Boom: oc.sh view --json children off the request thread)
import pane_tokens  # noqa: E402  (📊 Tokens: the usage ledger read-only, off the request thread)
import standing_agents  # noqa: E402  (🎛️ 📥 Hub health and the inbox log child)
import backup_status  # noqa: E402  (💾 the backup warning box: oc.sh backup status --json, a child off the request thread)
import native_status  # noqa: E402  (🧬 runtime compatibility: oc.sh native status --json, a child off the request thread)
import desk_history  # noqa: E402  (⚖️ the Desk's decisions: oc.sh desk history --json, a child off the request thread)
import program_shape  # noqa: E402  (a pinned Running card's program shape: Meta's answer, read-only)
from cloudflare_access import AccessDenied, AccessVerifier  # noqa: E402  (the Cloudflare door's own JWT check)
from pane_sampler import PaneSampler  # noqa: E402  (every route timed, stacks past one core; started in main only)

# The ONE live-universe evidence instance: both backends' readers share it, and its
# `pins` is the pane's only ★ pin store (GET/POST /api/pins), never a second copy.
_session_universe = UniverseEvidence()
_program_cards = ProgramCards()
_seal_queue = None  # the one SealQueue; main() creates and starts it, tests attach their own to the server
_seal_scan = None   # the status scan thread (SealScan); main() starts it
# Program Core's pauses (U03 [ap:2UPBBM] §5.4, program_cards.pauses: one read of Meta's index, read-only); main()
# wires it, so a test that imports this module never opens the live store; tests attach server.pause_reader.
_pause_reader = None
# P3 §4.8 / W2.5r: read-only watch queue half of the reaping line; main() wires it so importing this module
# never opens the live engine store; tests attach server.reaping_reader.
_reaping_reader = None
# The visual-only 📌 showcase keeps its own file beside the ★ store; it is never fed
# into favorites, cards or program records, and a ★ pin never reaches it.
_showcase = Showcase()  # its own Library file and WSL lock from the one settings loader
_bookmarks = Bookmarks()  # program-bookmarks.json only; never fed into Cards, universe or trimming
_session_notes = SessionNotes()  # session-notes.json only; never fed into stars, Cards, universe or trimming
# ☆ single messages and tool calls: index + saved bodies in the Manager Library (E:), the lock in WSL state.
_item_stars = ItemStars()

HOST, PORT = "127.0.0.1", 9911
_active: dict = {"sessionId": None, "title": None, "thinking": None, "ts": 0.0, "revision": 0, "watcherId": None}
_lock = threading.Lock()
_send_lock = threading.Lock()  # serialize pane sends, never block incoming watcher reports
_observation = (0, None, 0)
FRESH_SECONDS = 45
CODENOMAD_ORIGINS = ("http://127.0.0.1:9899", "http://localhost:9899")
# Headers Cloudflare's edge adds to what it forwards: such a request is admitted only by the Cloudflare door.
CLOUDFLARE_EDGE_HEADERS = ("Cf-Access-Jwt-Assertion", "Cf-Connecting-Ip", "Cf-Ray", "Cf-Warp-Tag-Id")
# Fixed pages a Cloudflare login's cross-site redirect may land on as a top-level document navigation.
NAVIGATION_PAGES = frozenset(("", "index.html", "m", "m/", "m.html", "sessions",
                              "sessions.html", "glimpse.html", "tokens", "tokens.html", "v2", "v2/"))
V2_BASE = os.environ.get("OC_MANAGER_V2_BASE", "http://127.0.0.1:9912")
TOOL_SELECTION_LIMIT = 32 * 1024
TOOL_UPSTREAM_LIMIT = 16 * 1024 * 1024
TOOL_PART_LIMIT = 8 * 1024 * 1024
CARDS_HOLD_MAX = 25.0
CARDS_IDS_MAX = 200
# The pane's own JSON answers from this size go gzipped to a request that accepts gzip (the program and
# session lists are megabytes, read over a phone's cellular link); never a conversation's event pages.
GZIP_MIN_BYTES = 1024
_opencode_programs = OpenCodePrograms(universe_state=_session_universe)  # the sidebar's read-only OpenCode program rows and glances
_opencode_conversation = OpenCodeConversation()  # the same viewer's GET-only OpenCode row source
_opencode_managers = OpenCodeManagers()  # lazy durable intents; never opens storage until requested
_focus_requests = FocusRequests()  # "Open in CodeNomad": the one pending pane → CodeNomad page request
_first_messages = claude_launch.FirstMessages()  # Dan's default first messages for New Manager / New sub-session
_telemetry = PaneTelemetry()  # the program views' per-session oc.sh telemetry numbers, computed in-process
_history_archive = HistoryArchive()  # 📦 History: opens the archive read-only on the first /api/history/* request
_read_aloud = ReadAloudStore()  # saved read-aloud results and their ElevenLabs audio; touches disk only when used
_read_aloud_settings = ReadAloudSettings(config=_read_aloud.config)  # the 🔊 Read Aloud settings section, server side
_view_roots = ViewRoots()  # View's recent roots (the outer history), one list for the phone and the desktop


def _require_mark_migration():
    """Distinguish an unavailable engine from a genuinely pending marks migration."""
    if not get_hub().require_ready().marks_migrated:
        raise MarkMigrationPendingError("mark migration pending; run oc.sh room mark import-legacy")


def _view_root_metadata(factory):
    """Recent roots' describe reader for one batch: (kind, handle) -> (name, note), cache-only (the root node's scry or
    the slice group's configuration), over one MCP connection made on first use, within a five-second read-start budget."""
    client = None
    deadline = time.monotonic() + 5

    def metadata(kind, handle):
        nonlocal client
        if time.monotonic() >= deadline:
            raise GlimpseError('metadata batch time budget')
        if client is None:
            client = factory()
        client.timeout = max(.1, min(2, deadline - time.monotonic()))
        if kind == 'node':
            reply = client.call('node', 'scry', {'root_handle': handle, 'depth': 0, 'size_limit': 1, 'allow_anchor_dock': True})
        else:
            reply = client.call('slice_group', 'get', {'group_handle': handle})
        data = strict_json(reply) if isinstance(reply, str) else reply
        if not isinstance(data, dict) or data.get('error') or data.get('success') is False:
            raise GlimpseError('root metadata unavailable')
        node = data.get('root' if kind == 'node' else 'slice_group')
        if not isinstance(node, dict) or not isinstance(node.get('name'), str) or (kind == 'node' and not node.get('id')):
            raise GlimpseError('root metadata missing')
        return node['name'], node.get('note' if kind == 'node' else 'description') or ''
    return metadata


# The marks layer's kinds (marks.KINDS), each made on its first request (round-reads/ and view-saved.json in the Library,
# their locks in WSL lock_dir), except the marks that predate it: their kinds wrap the very store instances their own
# routes above use, so both routes write through one store (one thread lock) per file.
_marks = marks.Registry({
    'stars': marks.StarsKind(_session_universe.pins),
    'showcase': marks.ShowcaseKind(_showcase),
    'bookmarks': marks.BookmarksKind(_bookmarks),
    'session-notes': marks.SessionNotesKind(_session_notes),
    'view-roots': marks.ViewRootsKind(_view_roots, metadata=lambda: _view_root_metadata(GlimpseClient)),
    # The same ItemStars the /api/item-stars alias uses. Registry must not construct another.
    'item-favorites': marks.ItemFavoritesKind(_item_stars),
})
FOCUS_BODY_LIMIT = 8 * 1024
FOCUS_PATHS = ("/api/focus-request", "/api/focus-request/claim", "/api/focus-request/report")
# Requests a pane-server restart would cut off mid-way (start.sh restart waits until none runs).
MUTATION_PATHS = ("/api/send", "/api/claude/send", "/api/claude/control", "/api/claude/reconnect",
                  "/api/claude/launch-manager", "/api/claude/account-switch", "/api/claude/resolve-incident",
                  "/api/chatgpt/account-switch",
                  "/api/opencode/intent", "/api/opencode/send", "/api/opencode/control", "/api/opencode/launch-manager",
                  "/api/read-aloud/item", "/api/read-aloud/audio", "/api/read-aloud/cue", "/api/read-aloud/settings",
                  "/api/note-writer")  # a note being written holds start.sh restart until its call ends
MUTATION_PATHS += ("/api/dictation",)  # 🎙: a recording being transcribed holds it too
MUTATION_PATHS += ("/api/desk/explain",)  # a report start holds the same quiet-restart boundary


# @beacon[
#   id=opc-pane@PaneActivity,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=What a pane-server restart would cut off right now, memory only: mutation requests in flight here plus the page's own leases for work the server cannot see (a Refine's provider call, a whole Send or control from journal to receipt); leases expire, so a closed tab never holds a restart. Read by start.sh restart through GET /api/pane-quiet.,
# ]
class PaneActivity:
    LEASE_SECONDS = 180  # a Refine's two-minute deadline plus its +30 s; the page renews while it runs
    KINDS = ("send", "refine", "control", "launch", "resolve", "read-aloud")

    def __init__(self, clock=time.monotonic):
        self.clock, self.lock = clock, threading.Lock()
        self.requests, self.leases = {}, {}

    def begin(self, path):
        with self.lock:
            self.requests[path] = self.requests.get(path, 0) + 1

    def end(self, path):
        with self.lock:
            left = self.requests.get(path, 0) - 1
            if left > 0:
                self.requests[path] = left
            else:
                self.requests.pop(path, None)

    def lease(self, body):
        if (not isinstance(body, dict) or set(body) != {"schemaVersion", "id", "kind", "active"} or body["schemaVersion"] != 1
                or type(body["schemaVersion"]) is not int or not isinstance(body["id"], str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", body["id"]) or body["kind"] not in self.KINDS
                or type(body["active"]) is not bool):
            raise ToolError(400, "pane activity needs exactly schemaVersion 1, id, kind, active")
        with self.lock:
            if body["active"]:
                self.leases[body["id"]] = (body["kind"], self.clock() + self.LEASE_SECONDS)
                while len(self.leases) > 64:
                    self.leases.pop(next(iter(self.leases)))
            else:
                self.leases.pop(body["id"], None)
        return self.snapshot()

    def snapshot(self):
        now = self.clock()
        with self.lock:
            for key in [k for k, (_, until) in self.leases.items() if until <= now]:
                del self.leases[key]
            requests = sorted(self.requests.items())
            leases = sorted(kind for kind, _ in self.leases.values())
        busy = [f"{path} request in flight" + (f" ×{n}" if n > 1 else "") for path, n in requests]
        busy += [f"{kind} in progress in the pane" for kind in leases]
        return {"quiet": not busy, "busy": busy}


_activity = PaneActivity()
from app_room_hub import get_hub, HubUnavailableError, HubRefreshTimeout, thaw
import logging
_hub = get_hub()
_boom = boom_bridge.BoomBridge(activity=_activity)  # 💥 Boom's one owner; a child it runs holds start.sh restart
_boom.hub = _hub
_tokens = pane_tokens.PaneTokens()  # 📊 Tokens' one owner: read-only ledger answers, kept until the next build
_standing = standing_agents.StandingAgents()  # 🎛️ 📥 Hub health and inbox log readings
_backup = backup_status.BackupStatus()  # 💾 the backup warning box's one owner: oc.sh backup status readings
_native = native_status.NativeStatus()  # 🧬 the runtime-compatibility item's one owner: oc.sh native status readings
_desk = desk_history.DeskHistory()  # ⚖️ the Desk's decisions' one owner: oc.sh desk history readings, read-only


# @beacon[
#   id=opc-pane@ReadingCache,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=One provider read cache with real age and shared retry_at. Preserve the view of a queued explicit Claude renewal. Bound all ordinary reads by the same minimum gap and backoff while allowing a caller to omit a reading from an older view.,
# ]
class ReadingCache:
    FRESH_SECONDS = 120  # an ordinary poll refreshes a reading older than this
    FORCE_SECONDS = 30   # a view's own read refreshes a reading older than this
    MIN_GAP = 30         # never start provider reads more often than this, failures included
    TIMEOUT = 90         # one provider read of up to 20 s, plus the CLI's own cross-process wait
    SCRIPT = HERE.parent / "scripts" / "oc_usage.py"

    def __init__(self, clock=time.time, start=None):
        self.clock = clock
        self.start = start or (lambda work: threading.Thread(target=work, name="usage-refresh", daemon=True).start())
        self.lock = threading.Lock()
        self.reading, self.observed_at, self.error = None, None, None
        self.refreshing, self.attempted_at, self.retry_at = False, None, None
        self.renewing, self.renew_pending = False, False

    def _refresh(self):
        raise NotImplementedError

    @staticmethod
    def _provider_age(reading):
        # The provider's own age (its cross-process cache) rides beside the pane's, so a cached
        # endpoint reading never looks fresher than it is.
        age = reading.get('age_seconds') if isinstance(reading, dict) else None
        return float(age) if isinstance(age, (int, float)) and not isinstance(age, bool) else 0.0

    @classmethod
    def _sampled_age(cls, pane_age, reading):
        """The reading's true age; a failure that never observed the provider has no as-of at all."""
        if pane_age is None:
            return None
        if (isinstance(reading, dict) and reading.get('ok') is False
                and reading.get('observed_at') is None and reading.get('age_seconds') is None):
            return None
        return pane_age + cls._provider_age(reading)

    @staticmethod
    def _retry_time(reading):
        # A 429's provider-issued gate: no poll, forced or not, starts a read before it.
        at = reading.get('retry_at') if isinstance(reading, dict) else None
        return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None

    def _publish(self, reading):
        with self.lock:
            self.reading, self.observed_at, self.error = reading, self.clock(), None
            self.retry_at = self._retry_time(reading)

    def _body(self, force=False, renew=False, *, refresh=None, visible=None):
        work = refresh if refresh is not None else self._refresh
        now = self.clock()
        with self.lock:
            age = None if self.observed_at is None else max(0.0, now - self.observed_at)
            sampled = self._sampled_age(age, self.reading) if visible is None or visible() else None
            retry_due = self.retry_at is not None and now >= self.retry_at
            due = renew or retry_due or sampled is None or sampled >= (self.FORCE_SECONDS if force else self.FRESH_SECONDS)
            backoff = self.retry_at is not None and now < self.retry_at
            if renew and self.refreshing and not self.renewing and not backoff:
                self.renew_pending = lambda: work(True, renew=True)  # Preserve the click's own view, not the running job's.
            begin = due and not backoff and not self.refreshing and (
                renew or self.attempted_at is None or now - self.attempted_at >= self.MIN_GAP)
            if begin:
                self.refreshing, self.attempted_at = True, now
                self.renewing = renew
        if begin:
            # A renewal check must reach the CLI even just after a local expiry failure. The CLI
            # still enforces the real request gap and provider backoff; healthy tokens spawn nothing.
            self.start(lambda: work(force, renew=True) if renew else work(force))
        with self.lock:
            show = visible is None or visible()
            observed = self.observed_at if show else None
            age = None if observed is None else max(0.0, now - observed)
            sampled = self._sampled_age(age, self.reading)
            waiting = self.retry_at is not None and now < self.retry_at
            return {"now": now, "ageSeconds": sampled, "observedAt": observed,
                    "error": self.error, "refreshing": self.refreshing,
                    "retryAt": self.retry_at if waiting else None,
                    "reading": copy.deepcopy(self.reading) if show else None}


def _usage_script(*args, timeout=ReadingCache.TIMEOUT):
    """One quota child; explicit native renewal gets its own time inside the existing read budget."""
    result = subprocess.run([sys.executable, str(ReadingCache.SCRIPT), *args, '--json'],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise RuntimeError(f"usage tool exited {result.returncode} without a JSON reading") from None


# @beacon[
#   id=opc-pane@ChatGptUsage,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=One ChatGPT binding's bounded quota cache using the existing named/default Codex reader; checks mapping before and after async reads and publishes only browser-safe quota/provenance (including typed window kind/scope). No foreign late answer paths or private cache keys; GPT reads never touch Claude.,
# ]
class ChatGptUsage(ReadingCache):
    def __init__(self, run=None, clock=time.time, start=None, account=None, binding_reader=None, binding_key=None):
        super().__init__(clock=clock, start=start)
        self.run = run  # an injected reading (tests); production runs the CLI below
        self.account, self.binding_reader, self.binding_key = account, binding_reader, binding_key

    @staticmethod
    def public_reading(reading):
        """Positive projection: quota fields only, never a Codex path/token/cache identity."""
        fields = ('ok', 'plan', 'limit_reached', 'source', 'observed_at', 'age_seconds', 'stale',
                  'error', 'notes', 'note', 'rate_limited', 'retry_at', 'reset_credits_stale',
                  'reset_credits_observed_at', 'reset_credits_age_seconds', 'reset_credits_retry_at',
                  'reset_credits_rate_limited', 'reset_credits_note', 'reset_credits_error')
        def text(value):
            # CLI errors can name a local auth/registry file. Those paths are operator-only.
            if isinstance(value, str):
                return re.sub(r'(?<!\w)(?:/(?:home|mnt|tmp|var|root|Users)/[^\s;,)]+|[A-Za-z]:[\\/][^\s;,)]+)', '[local path]', value)
            if isinstance(value, list):
                return [text(v) for v in value if isinstance(v, str)]
            return value if value is None or isinstance(value, (bool, int, float)) else None
        result = {k: text(reading[k]) for k in fields if k in reading}
        result['windows'] = [{k: text(w[k]) for k in ('label', 'kind', 'scope', 'percent', 'resets_at') if k in w}
                             for w in reading.get('windows', []) if isinstance(w, dict)]
        result['models'] = {name: {k: text(m[k]) for k in ('available', 'available_at') if k in m}
                            for name, m in (reading.get('models') or {}).items() if isinstance(m, dict)}
        credits = reading.get('reset_credits')
        result['reset_credits'] = ([{k: text(c[k]) for k in ('expires_at', 'granted_at', 'title') if k in c}
                                    for c in credits if isinstance(c, dict)] if isinstance(credits, list) else None)
        marker = reading.get('account')
        if isinstance(marker, dict):
            result['account'] = {k: marker.get(k) for k in ('label', 'opencode_credential_id', 'active',
                                                          'active_credential_id', 'active_credential_label', 'active_label')}
            result['account']['binding'] = ('operator-configured Codex → native ID; not an independent provider-identity check'
                                            if marker.get('opencode_credential_id') else 'default Codex login; UNVERIFIED against OpenCode')
        return result

    def _binding_valid(self):
        if self.binding_reader is None:
            return True
        try:
            return self.binding_reader() == self.binding_key
        except Exception:
            return False

    def _refresh(self, force=False):
        try:
            if not self._binding_valid():
                return
            args = ['--provider', 'chatgpt'] + (['--account', self.account.label] if self.account else [])
            data = self.run() if self.run is not None else _usage_script(*args)
            if not isinstance(data, dict) or not isinstance(data.get('chatgpt'), dict):
                raise RuntimeError("usage tool returned an unexpected reading")
            reading = copy.deepcopy(data['chatgpt'])
            if not isinstance(reading.get('ok'), bool):
                raise RuntimeError("usage tool returned an unexpected reading")
            if not self._binding_valid():
                return  # remapped while the provider was reading: not this binding's answer
            if self.account and (reading.get('ok') or reading.get('stale')):
                marker = reading.get('account') or {}
                if (marker.get('label') != self.account.label
                        or marker.get('opencode_credential_id') != self.account.credential_id
                        or marker.get('codex_home') != str(self.account.codex_home)
                        or reading.get('cache_tag', self.account.cache_tag) != self.account.cache_tag):
                    raise RuntimeError('quota reader returned another binding; reading not published')
            self._publish(self.public_reading(reading))
        except Exception as error:  # noqa: BLE001 — the last good reading stays, with the failure beside it
            with self.lock:
                self.error = self.public_reading({'error': str(error) or type(error).__name__})['error'][:300]
        finally:
            with self.lock:
                self.refreshing = False

    def snapshot_body(self, force=False):
        if not self._binding_valid():
            with self.lock:
                self.reading, self.observed_at, self.error, self.retry_at = None, None, 'Quota binding changed; read accounts again.', None
            return {'now': self.clock(), 'ageSeconds': None, 'observedAt': None, 'error': self.error,
                    'refreshing': False, 'retryAt': None, 'chatgpt': None}
        body = self._body(force)
        reading = body.pop("reading")
        return {**body, "chatgpt": reading}


# @beacon[
#   id=opc-pane@AccountUsage,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=One Claude label's shared meter cache: verify stored identity or the public annual revision around the existing CLI read. Bind selector reads to their original epoch and keep annual and monthly clocks distinct. Explicit renew still uses the named monthly route and honors backoff.,
# ]
class AccountUsage(ReadingCache):
    ANNUAL_SOURCE = 'native rate-limit frame · Claude Code annual OAuth'
    MONTHLY_SOURCE = 'api/oauth/usage · Claude Code login'
    ANNUAL_MODE = 'annual_oauth'

    def __init__(self, run=None, account_reader=None, view_account=None, clock=time.time, start=None, *,
                 selector_reader=None, annual_reader=None):
        super().__init__(clock=clock, start=start)
        self.run, self.account_reader, self.view_account = run, account_reader, view_account
        self.selector_reader, self.annual_reader = selector_reader, annual_reader
        self.account_key, self.selection_key = None, None

    def _key(self, selected, revision=None):
        label = self.view_account or selected.get('label')
        return (label, self.ANNUAL_MODE, revision) if revision else (label, 'stored_oauth', selected.get('identity'))

    @staticmethod
    def selector_key(selected):
        # Legacy integrations can lack a public label; in that case the monthly identity still binds.
        label = selected.get('label')
        return label, selected.get('epoch'), None if label else selected.get('identity')

    def _clear(self):
        """Under the cache lock; the existing minimum attempt gap still applies."""
        self.reading, self.observed_at, self.error, self.retry_at = None, None, None, None
        self.account_key, self.selection_key = None, None

    def check_selected(self, selected):
        """Invalidate a changed monthly identity from the existing selector projection."""
        if self.view_account is not None and selected.get('label') != self.view_account:
            return
        with self.lock:
            if self.account_key and self.account_key[1] == 'stored_oauth' and self.account_key != self._key(selected):
                self._clear()

    def _revision(self, label):
        if self.annual_reader is None or not claude_accounts.valid_label(label):
            return None
        try:
            return self.annual_reader(label)
        except (OSError, ValueError, TypeError, AttributeError):
            return None  # Unavailable public evidence is not an annual binding.

    @staticmethod
    def _number(value, low=0, high=math.inf):
        return value if type(value) in (int, float) and low <= value <= high and math.isfinite(value) else None

    # @beacon[
    #   id=opc-pane@AccountUsage._annual_projection,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Project the shared CLI's verified annual meter without host witnesses or private identity. Keep monthly banked resets and their own observation and backoff even when monthly quota history is absent.,
    # ]
    @classmethod
    def _annual_projection(cls, raw, marker, binding):
        """Keep matched meter facts; banked resets have their own clock, not the monthly quota's status."""
        number = cls._number

        def clock(value, prefix=''):
            return {prefix + key: number(value.get(prefix + key)) for key in ('observed_at', 'age_seconds')}

        def window(value, name):
            reset = value.get('resets_at')
            if isinstance(reset, str) and value['kind'] == 'weekly_scoped':
                try:
                    date = datetime.datetime.fromisoformat(reset.replace('Z', '+00:00'))
                    reset = date.timestamp() if date.tzinfo else None
                except (ValueError, OverflowError, OSError):
                    reset = None
            return {'label': name, 'kind': value['kind'], 'percent': number(value.get('percent'), 0, 100),
                    'resets_at': number(reset),
                    **{k: number(value.get(k), 0, 100) for k in ('allowance_percent_of_weekly', 'used_percent_of_weekly')
                       if k in value and value['kind'] == 'weekly_scoped'}}

        native = raw.get('native_quota') or {}
        overage = raw.get('native_overage') or {}
        month = raw.get('monthly') or {}
        monthly_marker = month.get('account')
        if (month.get('source') != cls.MONTHLY_SOURCE
                or (monthly_marker is not None and (not isinstance(monthly_marker, dict)
                    or monthly_marker.get('label') != marker['label']
                    or (marker.get('identity') is not None and monthly_marker.get('identity') not in
                        (None, marker['identity']))))):
            month = {}
        retained = month.get('status') == 'stale' and month.get('stale') is True
        fable = [window(w, 'Fable weekly') for w in month.get('windows') or [] if isinstance(w, dict)
                 and w.get('kind') == 'weekly_scoped' and str(w.get('label')).lower() == 'fable weekly']
        extra = month.get('extra_usage') or {}
        currency, places = extra.get('currency'), extra.get('decimal_places')
        money = {'currency': currency if isinstance(currency, str) and re.fullmatch(r'[A-Z]{3}', currency) else None,
                 'decimal_places': places if type(places) is int and 0 <= places <= 6 else None,
                 **{key: number(extra.get(key)) for key in ('used_credits', 'monthly_limit')}}
        credits = month.get('reset_credits')
        if isinstance(credits, list):
            # These are public reset allotments, not OAuth grants. No provider text enters the pane.
            credits = [{**{k: number(c.get(k)) for k in ('count', 'expires_at', 'granted_at')},
                        'clears': [k for k in c.get('clears') or [] if k in ('seven_day', 'five_hour')],
                        **{k: c[k] for k in ('paused', 'usable_now') if type(c.get(k)) is bool}}
                       for c in credits if isinstance(c, dict)]
            if any(type(c['count']) is not int or c['count'] <= 0 for c in credits) or len(credits) != len(month['reset_credits']):
                credits = None
        else:
            credits = None
        kinds = {'seven_day': 'weekly', 'five_hour': 'five-hour'}
        state = overage.get('state')
        return {'ok': raw['ok'], 'source': cls.ANNUAL_SOURCE, **clock(raw), 'stale': raw.get('stale') is True,
                'credential_binding': binding, 'needs_login': raw.get('needs_login') is True,
                'login': claude_accounts.public_login(raw.get('login'), marker['label']),
                'windows': [window(w, kinds[w['kind']]) for w in raw.get('windows') or []
                            if isinstance(w, dict) and w.get('kind') in kinds],
                'native_quota': {**clock(native), 'stale': native.get('stale') is True},
                'native_overage': {**clock(overage), 'stale': overage.get('stale') is True,
                                   'state': state if state in ('allowed', 'rejected') else 'unknown',
                                   'overageResetsAt': number(overage.get('overageResetsAt')),
                                   'reset_passed': overage.get('reset_passed') is True},
                'monthly': {'source': cls.MONTHLY_SOURCE, 'status': 'stale' if retained else 'unknown',
                            'stale': retained, **clock(month), **clock(month, 'reset_credits_'),
                            'windows': fable if retained else [], 'extra_usage': money if retained else None,
                            'reset_credits': credits, 'reset_credits_stale': month.get('reset_credits_stale') is True,
                            'reset_credits_rate_limited': month.get('reset_credits_rate_limited') is True,
                            'reset_credits_retry_at': number(month.get('reset_credits_retry_at'))},
                'extra_usage': None, 'reset_credits': None}

    @classmethod
    def _annual_now(cls, reading, now):
        """A pane cache hit can age a frame, never give it a new observation or extend a reset."""
        def age(value):
            at = value.get('observed_at')
            return max(now - at, value.get('age_seconds') or 0) if at is not None and 0 < at <= now else None

        def current(value):
            seconds = value.get('age_seconds')
            return seconds is not None and seconds < cls.FRESH_SECONDS and not value.get('stale')

        reading['age_seconds'] = age(reading)
        native = reading['native_quota']
        native['age_seconds'] = age(native)
        fresh = current(reading) and current(native) and native['observed_at'] == reading['observed_at']
        for w in reading['windows']:
            if (not fresh or not reading['ok'] or w['resets_at'] is None or w['resets_at'] <= now):
                w['percent'] = None
        reading['ok'] = any(w['percent'] is not None for w in reading['windows'])
        if not reading['ok']:
            reading['error'] = 'No current account-wide annual quota reading'
        if reading['age_seconds'] is not None and reading['age_seconds'] >= cls.FRESH_SECONDS:
            reading['stale'] = True
        overage = reading['native_overage']
        overage['age_seconds'] = age(overage)
        reset = overage['overageResetsAt']
        if not current(overage) or overage['reset_passed'] or (reset is not None and reset <= now):
            overage['state'] = 'unknown'
        month = reading['monthly']
        month['age_seconds'] = age(month)
        month['reset_credits_age_seconds'] = age({'observed_at': month['reset_credits_observed_at'],
                                                 'age_seconds': month['reset_credits_age_seconds']})

    def _refresh(self, force=False, renew=False, *, selector=None):
        stamp = self.selector_key(selector) if selector is not None else None
        try:
            if stamp is not None and stamp != self.selector_key(self.selector_reader()):
                return  # Selection changed before this queued read even started.
            label = self.view_account or (selector or {}).get('label')
            revision = self._revision(label)
            try:
                selected = selector if selector is not None else self.account_reader()
            except Exception:
                if not revision:
                    raise
                # The existing CLI can still return annual evidence for an enrolled label.
                selected = None
            monthly_key = self._key(selected) if selected is not None else None
            with self.lock:
                if (self.account_key and self.account_key[1] == 'stored_oauth'
                        and monthly_key is not None and self.account_key != monthly_key):
                    self._clear()
            if self.run is not None:
                data = self.run()
            else:
                # Only the unqualified view uses the selector. Named reads, including renewals, never depend on it.
                args = (['--provider', 'claude'] if self.view_account is None or (stamp is not None and not renew)
                        else ['--account', self.view_account])
                options = ['--refresh'] if renew else ['--refresh-only'] if force else []
                data = _usage_script(*args, *options, **({'timeout': self.TIMEOUT + 45} if renew else {}))
            if (not isinstance(data, dict) or not isinstance(data.get('claude'), dict)
                    or not isinstance(data['claude'].get('ok'), bool)):
                raise RuntimeError("usage tool returned an unexpected reading")
            raw = data['claude']
            marker = raw.get('account')
            if stamp is not None and stamp != self.selector_key(self.selector_reader()) and self.view_account is None:
                return  # No named cache can retain this answer.
            if isinstance(marker, dict):
                if label is not None and marker.get('label') != label:
                    raise RuntimeError('usage tool returned another account; reading not published')
                if stamp is not None and stamp[1] is not None and marker.get('epoch') not in (None, stamp[1]):
                    return
            elif label is not None and raw['ok']:
                raise RuntimeError('usage tool did not identify the reading account')
            annual = raw.get('source') == self.ANNUAL_SOURCE
            if annual:
                binding = raw.get('credential_binding')
                exact = {'mode': self.ANNUAL_MODE, 'label': label, 'revision': revision}
                if (not revision or not isinstance(marker, dict) or not isinstance(binding, dict)
                        or any(binding.get(k) != v for k, v in exact.items())):
                    raise RuntimeError('annual quota did not match the enrolled account revision')
                if revision != self._revision(label):
                    with self.lock:
                        if self.account_key == self._key({'label': label}, revision):
                            self._clear()
                    return
                key = self._key({'label': label}, revision)
                claude = self._annual_projection(raw, marker, exact)
                frame = None
            else:
                # A monthly success can carry separate native metadata from the new producer.
                # Only the exact fallback source may put native windows or historical detail on screen.
                if 'monthly' in raw or ('credential_binding' in raw and raw.get('source') != self.MONTHLY_SOURCE):
                    raise RuntimeError('usage tool returned an unknown Claude meter source')
                try:
                    current = self.account_reader() if monthly_key is not None else None
                except Exception:
                    # A rejected monthly renewal can clear its unusable login. Preserve the named failure
                    # and that login's dated history as before, never a numeric success from a lost login.
                    if (raw.get('ok') is False and raw.get('needs_login') and isinstance(marker, dict)
                            and marker.get('label') == label
                            and marker.get('identity') in (None, selected.get('identity'))):
                        current = selected
                    else:
                        raise
                if (raw['ok'] or raw.get('windows')) and (current is None or current.get('label', label) != label
                        or (selected is not None and selected.get('label', label) != label)):
                    raise RuntimeError('monthly quota could not be matched to the named login')
                key = self._key(current or {'label': label})
                if monthly_key is not None and monthly_key != key:
                    with self.lock:
                        if self.account_key == monthly_key:
                            self._clear()
                    return
                if isinstance(marker, dict) and marker.get('identity') not in (None, key[2]):
                    return
                claude = {k: copy.deepcopy(v) for k, v in raw.items()
                          if k not in ('account', 'credential_binding', 'native_quota', 'native_overage')}
                frame = data.get('claude_frame_line')
            if isinstance(marker, dict):
                claude['account'] = {k: marker[k] for k in ('label', 'epoch') if k in marker}
                if annual and type(marker.get('epoch')) is not int:
                    claude['account'].pop('epoch', None)
            elif label is not None:
                claude['account'] = {'label': label}
            with self.lock:
                previous = self.reading
                if (not annual and claude.get('needs_login') and not claude['ok'] and not claude.get('windows')
                        and self.account_key == key and previous and previous.get('windows')):
                    age = None if self.observed_at is None else max(0.0, self.clock() - self.observed_at)
                    claude = {**copy.deepcopy(previous), **claude, 'stale': True,
                              'age_seconds': self._sampled_age(age, previous)}
                claude['_pane_frame'] = re.sub(r'login [a-fA-F0-9]+,?\s*', '', frame) if isinstance(frame, str) else None
                now = self.clock()
                if annual:
                    self._annual_now(claude, now)
                # An exact label can retain its answer for named viewing after a switch, but its
                # former selector epoch can never make that answer a current default reading.
                self.account_key, self.selection_key = key, stamp
                self.reading, self.observed_at, self.error = claude, now, None
                self.retry_at = self._retry_time(claude)
        except Exception as error:  # noqa: BLE001 — the last good reading stays, with the failure beside it
            with self.lock:
                from claude_headless.errors import NATIVE_LOGIN_MISSING, error_code
                detail = str(error) or type(error).__name__
                if self.view_account and error_code(error) == NATIVE_LOGIN_MISSING:
                    detail = f'Claude account {self.view_account} needs login: no usable enrolled native login'
                self.error = detail[:300]
        finally:
            with self.lock:
                backoff = self.retry_at is not None and self.clock() < self.retry_at
                follow = self.renew_pending if not backoff else None
                self.renew_pending = False
                self.refreshing, self.renewing = bool(follow), bool(follow)
                if follow:
                    self.attempted_at = self.clock()
            if follow:
                self.start(follow)

    def snapshot_body(self, force=False, renew=False, *, selector=None):
        with self.lock:
            cached = self.account_key
        if cached and cached[1] == self.ANNUAL_MODE and cached[2] != self._revision(cached[0]):
            with self.lock:
                if self.account_key == cached:
                    self._clear()
        stamp = self.selector_key(selector) if selector is not None else None

        def visible():
            return stamp is None or self.selection_key in (None, stamp)

        body = self._body(force, renew=renew, visible=visible,
                          refresh=lambda force, renew=False: self._refresh(force, renew, selector=selector))
        reading = body.pop("reading")
        frame = reading.pop('_pane_frame', None) if reading else None
        if reading and reading.get('source') == self.ANNUAL_SOURCE:
            body['now'] = self.clock()
            self._annual_now(reading, body['now'])
            body.update(observedAt=reading['observed_at'], ageSeconds=reading['age_seconds'])
        body.update({"status": "ready" if reading else "loading" if body["refreshing"] else "unavailable",
                     "claudeFrameLine": frame})
        if reading is not None:
            body["claude"] = reading
        return body


# @beacon[
#   id=opc-pane@NeonUsage,
#   slice_labels=opc-pane,opc-neon-usage,
#   kind=ast,
#   comment=One Neon account-batch cache shared by every App usage view: the existing subscription reader supplies normalized Neon readings once, and readback re-projects each saved account's own observation clock through oc_usage_neon.project_neon_reading before the public projection runs again at the final browser boundary. That projection is a fixed field whitelist (account, window scalars, last-observed windows, the operator-declared attribution and its clock), and a failed Neon read stays nested without failing Claude or GPT.,
# ]
class NeonUsage(ReadingCache):
    """One shared Neon account batch; the browser sees public quota fields only."""

    WINDOW_FIELDS = ('id', 'label', 'kind', 'seconds', 'unit', 'used', 'limit', 'remaining',
                     'percent_used', 'resets_at', 'reset_semantics', 'scope', 'model')
    MEASUREMENTS = ('native', 'manual', 'pooled_estimate')
    STATES = ('current', 'historical', 'pooled', 'missing')

    def __init__(self, run=None, clock=time.time, start=None, project=None):
        super().__init__(clock=clock, start=start)
        self.run, self.project = run, project

    @staticmethod
    def _text(value):
        """Browser text: no local paths or bearer/credential-shaped tokens (identity labels stay readable)."""
        if not isinstance(value, str):
            return None
        text = re.sub(r'(?<!\w)(?:/(?:home|mnt|tmp|var|root|Users)/[^\s;,)]+|[A-Za-z]:[\\/][^\s;,)]+)',
                      '[local path]', value)
        text = re.sub(r'(?i)\bBearer\s+[^\s,;]+', 'Bearer <redacted>', text)
        text = re.sub(r'(?i)\b(access[_ -]?token|refresh[_ -]?token|api[_ -]?key)=([^\s,;]+)', r'\1=<redacted>', text)
        return text[:400]

    @staticmethod
    def _number(value):
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    @staticmethod
    def _time(value):
        """A source clock as an epoch when it parses, else None; never a fabricated time."""
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value) if math.isfinite(value) else None
        if isinstance(value, str):
            try:
                moment = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
            except ValueError:
                return None
            return moment.timestamp() if moment.tzinfo is not None else None
        return None

    @classmethod
    def _public_windows(cls, rows):
        """Fixed scalar window projection, shared by current and last-observed windows."""
        windows = []
        if not isinstance(rows, list):
            return windows
        for row in rows:
            if not isinstance(row, dict):
                continue
            window = {}
            for key in cls.WINDOW_FIELDS:
                if key not in row:
                    continue
                if key in ('kind', 'unit', 'reset_semantics', 'scope'):
                    window[key] = cls._text(row[key]) if isinstance(row[key], str) else None
                elif key in ('id', 'label', 'model'):
                    window[key] = cls._text(row[key]) if row[key] is not None else None
                else:
                    window[key] = cls._number(row[key])
            windows.append(window)
        return windows

    @classmethod
    def _public_manual(cls, raw):
        """Only the dated hand reading's own clocks, fractions and resets."""
        if not isinstance(raw, dict):
            return None
        source = raw.get('windows') if isinstance(raw.get('windows'), dict) else {}
        windows = {}
        for identifier in ('5h', 'weekly'):
            row = source.get(identifier)
            if not isinstance(row, dict):
                continue
            windows[identifier] = {'remaining_fraction': cls._number(row.get('remaining_fraction')),
                                   'used_fraction': cls._number(row.get('used_fraction')),
                                   'resets_at': cls._time(row.get('resets_at'))}
        return {'taken_at': cls._time(raw.get('taken_at')),
                'observed_at': cls._time(raw.get('observed_at')),
                'taken_by': cls._text(raw.get('taken_by')),
                'source_record': cls._text(raw.get('source_record')),
                'windows': windows}

    @classmethod
    def _public_reset_sources(cls, raw):
        """The two fixed window identifiers' reset evidence only."""
        if not isinstance(raw, dict):
            return None
        return {key: cls._text(raw[key]) for key in ('5h', 'weekly') if isinstance(raw.get(key), str)}

    @classmethod
    def _public_expired(cls, raw):
        """Passed resets are the two fixed window identifiers, never arbitrary objects."""
        if not isinstance(raw, list):
            return []
        return [item for item in raw if item in ('5h', 'weekly')]

    @classmethod
    def public_reading(cls, reading):
        """Positive projection: account, window and fixed typed-provenance scalars only."""
        if not isinstance(reading, dict):
            raise RuntimeError('Neon reader returned an unexpected account')
        account = reading.get('account') if isinstance(reading.get('account'), dict) else {}
        data = reading.get('provider_data') if isinstance(reading.get('provider_data'), dict) else {}
        measurement = data.get('measurement')
        state = data.get('observation_state')
        attribution = data.get('attribution')
        public_attribution = None
        if isinstance(attribution, dict):
            kind = attribution.get('kind')
            public_attribution = {
                'kind': kind if isinstance(kind, str) else 'unknown',
                'label': cls._text(attribution.get('label')) if attribution.get('label') is not None else None,
                'declared_at': cls._time(attribution.get('declared_at')),
                'identity': (cls._text(attribution.get('identity'))
                             if attribution.get('identity') is not None else None),
            }
        return {
            'schemaVersion': 1,
            'id': cls._text(reading.get('id')) or 'neon',
            'provider': 'neon',
            'account': {'label': cls._text(account.get('label')),
                        'identity': cls._text(account.get('identity')),
                        # True/False may reflect the operator's declaration, never native identity
                        # verification; an unknown or absent flag stays null.
                        'active': account.get('active') if isinstance(account.get('active'), bool) else None,
                        'binding': cls._text(account.get('binding')),
                        'plan': cls._text(account.get('plan'))},
            'ok': reading.get('ok') is True,
            'status': cls._text(reading.get('status')),
            'stale': reading.get('stale') is True,
            'source': cls._text(reading.get('source')),
            'observed_at': cls._number(reading.get('observed_at')),
            'age_seconds': cls._number(reading.get('age_seconds')),
            'error': cls._text(reading.get('error')),
            'windows': cls._public_windows(reading.get('windows')),
            'provider_data': {
                'measurement': measurement if measurement in cls.MEASUREMENTS else 'unknown',
                'observation_state': state if state in cls.STATES else 'missing',
                'expired_windows': cls._public_expired(data.get('expired_windows')),
                'observed_windows': cls._public_windows(data.get('observed_windows')),
                'next_read_at': cls._number(data.get('next_read_at')),
                'manual_reading': cls._public_manual(data.get('manual_reading')),
                'reset_sources': cls._public_reset_sources(data.get('reset_sources')),
                'attribution': public_attribution,
            },
        }

    @staticmethod
    def _read():
        """The App's only Neon read: the existing subscription batch, never a renewal."""
        import oc_subscriptions
        return oc_subscriptions.read_all('neon', renew='never')

    def _project(self, reading, now):
        project = self.project
        if project is None:
            from oc_usage_neon import project_neon_reading as project
        return project(reading, now)

    def _refresh(self, force=False):
        # force only re-reads this local batch sooner; the native quota read keeps its own
        # provider-wide hourly gate inside the subscription reader.
        try:
            readings = self.run() if self.run is not None else self._read()
            if not isinstance(readings, list):
                raise RuntimeError('Neon reader returned an unexpected batch')
            accounts = [self.public_reading(row) for row in readings if isinstance(row, dict)]
            next_read = next((row['provider_data'].get('next_read_at') for row in accounts
                              if self._number((row.get('provider_data') or {}).get('next_read_at')) is not None), None)
            self._publish({'accounts': accounts, 'generated_at': self.clock(), 'next_read_at': next_read})
        except Exception as error:  # noqa: BLE001 — the last good batch stays, with the failure beside it
            with self.lock:
                self.error = (self._text(str(error) or type(error).__name__) or 'Neon read failed')[:300]
        finally:
            with self.lock:
                self.refreshing = False

    # @beacon[
    #   id=opc-pane@NeonUsage.snapshot_body,
    #   slice_labels=opc-pane,opc-neon-usage,
    #   kind=ast,
    #   comment=Answer the cached Neon batch immediately: the local batch time stays separate from each account's original observation clock, and a readback refresh of age, staleness and passed resets never becomes a fresh provider observation. Each projected account passes the public projection again at this final browser boundary.,
    # ]
    def snapshot_body(self, force=False):
        body = self._body(force)
        batch = body.pop('reading')
        now = self.clock()
        accounts, generated_at, next_read = [], None, None
        if isinstance(batch, dict):
            generated_at, next_read = batch.get('generated_at'), batch.get('next_read_at')
            for saved in batch.get('accounts') or []:
                try:
                    projected = self.public_reading(self._project(saved, now))
                    if not isinstance(projected, dict):
                        raise RuntimeError('Neon projection returned no reading')
                    accounts.append(projected)
                except Exception:  # noqa: BLE001 — one account's projection never hides the others
                    accounts.append({**saved, 'ok': False, 'status': 'unavailable', 'stale': True,
                                     'error': 'Neon reading could not be refreshed; room is unknown'})
        return {'accounts': accounts, 'generated_at': generated_at,
                'refreshing': body['refreshing'], 'error': body['error'], 'next_read_at': next_read}


# @beacon[
#   id=opc-pane@UsageReadings,
#   slice_labels=opc-pane,opc-neon-usage,
#   kind=ast,
#   comment=Share one cache per Claude label across named and selected views, rechecking the selector only for the unqualified response. An enrolled label can consume the CLI's exact annual fallback even when its monthly login is unavailable. GPT binding and explicit renewal remain independent, and the App route's Neon account batch comes from its own shared cache.,
# ]
class UsageReadings:
    FRESH_SECONDS = ReadingCache.FRESH_SECONDS
    FORCE_SECONDS = ReadingCache.FORCE_SECONDS
    MIN_GAP = ReadingCache.MIN_GAP
    SCRIPT = ReadingCache.SCRIPT

    def __init__(self, run=None, clock=time.time, start=None, account_reader=None, run_account=None,
                  label_reader=None, run_chatgpt=None, chatgpt_registry_reader=None, chatgpt_native_reader=None,
                  run_chatgpt_account=None, annual_reader=None, run_neon=None, neon_project=None):
        from claude_headless.accounts import selected_account
        self.clock, self.start = clock, start
        self.account_reader = account_reader or selected_account
        self.label_reader = label_reader or self._resolve_label
        self.annual_reader = (annual_reader if annual_reader is not None else
                              self._annual_revision if account_reader is None and label_reader is None else None)
        self.run_account = run_account  # an injected named reader (tests); production runs the CLI below
        self.named, self.lock = {}, threading.Lock()
        self.selected = AccountUsage(run, self.account_reader, clock=clock, start=start,
                                     selector_reader=self._selector, annual_reader=self.annual_reader)
        self.chatgpt = ChatGptUsage(run_chatgpt, clock=clock, start=start)
        self.neon = NeonUsage(run_neon, clock=clock, start=start, project=neon_project)
        self.gpt_registry = chatgpt_registry_reader or chatgpt_accounts.load_registry
        self.gpt_native = chatgpt_native_reader or chatgpt_accounts.native_inventory
        self.run_gpt_account, self.run_gpt = run_chatgpt_account, run_chatgpt
        self.gpt_caches = {}
        # Existing injected default-cache tests need no native service. Production always
        # resolves the native/mapping identity before serving the active GPT reading.
        self.managed_gpt = run_chatgpt is None or chatgpt_native_reader is not None

    def chatgpt_snapshot(self, credential_id=None, force=False):
        """One saved native account's quota (or the active/default view), never a selection."""
        if not self.managed_gpt and credential_id is None:
            return {'schemaVersion': 1, 'backend': 'chatgpt-usage', **self.chatgpt.snapshot_body(force)}
        native = self.gpt_native()
        active = native['active']
        selected_id = active.get('credential_id') if active['known'] else None
        target = credential_id if credential_id is not None else selected_id

        def unknown(detail, state='unknown'):
            return {'schemaVersion': 1, 'backend': 'chatgpt-usage', 'credentialId': target,
                    'now': self.clock(), 'observedAt': None, 'ageSeconds': None, 'refreshing': False,
                    'retryAt': None, 'error': None, 'quotaState': state,
                    'chatgpt': {'ok': False, 'error': detail, 'account': {'opencode_credential_id': target,
                                'label': None, 'binding': 'quota unknown; native selection is independent'}}}

        if credential_id is not None and not any(r['id'] == credential_id for r in native['accounts']):
            if not native['available']:
                return unknown(native.get('error') or 'Native account inventory unavailable')
            raise ReaderError(400, 'account', 'credentialId is not a saved OpenAI connection')
        try:
            registry = self.gpt_registry()
        except chatgpt_accounts.RegistryError:
            return unknown('Optional ChatGPT quota mapping is invalid; native switching is still available.', 'invalid')
        account = next((a for a in (registry or {}).values() if a.credential_id == target), None) if target else None
        if account is None and (credential_id is not None or registry is not None):
            return unknown('No Codex quota binding for this saved login. Native switching does not require one.', 'unmapped')
        if account:
            key = ('mapped', account.cache_tag)
            def binding_reader():
                current = (self.gpt_registry() or {}).get(account.label)
                return ('mapped', current.cache_tag) if current else None
            run = (lambda: self.run_gpt_account(account.label)) if self.run_gpt_account else None
        else:
            # Legacy Codex quota is NOT evidence about the active subscription. Bind even
            # that cache to native active metadata, so an old answer cannot cross a switch.
            key = ('legacy', selected_id)
            def binding_reader():
                if self.gpt_registry() is not None:
                    return None
                current = self.gpt_native()['active']
                return ('legacy', current.get('credential_id') if current['known'] else None)
            run = self.run_gpt
        with self.lock:
            cache = self.gpt_caches.get(key)
            if cache is None:
                cache = ChatGptUsage(run, clock=self.clock, start=self.start, account=account,
                                     binding_reader=binding_reader, binding_key=key)
                self.gpt_caches[key] = cache
        body = cache.snapshot_body(force)
        current_active = self.gpt_native()['active']
        if credential_id is None and (active.get('known'), selected_id) != (current_active.get('known'), current_active.get('credential_id')):
            return unknown('Active OpenAI login changed during this read; reading it again, not showing the old account.')
        reading = body.get('chatgpt')
        if isinstance(reading, dict) and account:
            reading['account'] = {'label': account.label, 'opencode_credential_id': account.credential_id,
                                 'active': account.credential_id == current_active['credential_id'] if current_active['known'] else None,
                                 'active_credential_id': current_active.get('credential_id'),
                                 'active_credential_label': current_active.get('credential_label'),
                                 'binding': 'operator-configured Codex → native ID; not an independent provider-identity check'}
        return {'schemaVersion': 1, 'backend': 'chatgpt-usage', 'credentialId': target,
                'quotaState': 'mapped' if account else 'unverified', **body}

    @staticmethod
    def _resolve_label(label):
        from claude_headless.accounts import resolve_account
        return resolve_account(label)

    @staticmethod
    def _annual_revision(label):
        """Reuse enrollment and membership metadata only, never a capture or a host record."""
        from claude_headless import annual_enrollment

        meta = claude_accounts.public_annual(annual_enrollment.status(label), label)
        if meta['phase'] in ('stored', 'expired') and label in claude_accounts.account_labels():
            return meta['revision']
        return None

    def _selector(self):
        try:
            selected = self.account_reader()
        except Exception:
            return {}
        return dict(selected) if isinstance(selected, dict) else {}

    def _account(self, label):
        with self.lock:
            cache = self.named.get(label)
            if cache is None:
                def reader(label=label):
                    # No additional native status command for the label already on the selector.
                    selected = self._selector()
                    if selected.get('label') == label:
                        return selected
                    return self.label_reader(label)
                cache = AccountUsage((lambda label=label: self.run_account(label)) if self.run_account else None,
                                     reader, view_account=label, clock=self.clock, start=self.start,
                                     selector_reader=self._selector, annual_reader=self.annual_reader)
                self.named[label] = cache
            return cache

    # @beacon[
    #   id=opc-pane@UsageReadings.snapshot,
    #   slice_labels=opc-pane,opc-neon-usage,
    #   kind=ast,
    #   comment=Compose cached selected Claude, active GPT and the one shared Neon account batch without changing accounts; named Claude reads remain isolated from the combined response, and a Neon failure stays nested.,
    # ]
    def snapshot(self, force=False, account=None, renew=False):
        selected = self._selector()
        if account is not None:
            if not claude_accounts.valid_label(account):
                raise ReaderError(400, 'schema', 'usage account must be an enrolled lowercase label')
            cache = self._account(account)
            cache.check_selected(selected)
            answer = {"schemaVersion": 1, "backend": "usage", "account": account,
                      **cache.snapshot_body(force=force, renew=renew)}
            answer['neon'] = self.neon.snapshot_body(force=force)
            return answer
        label = selected.get('label')
        cache = self._account(label) if claude_accounts.valid_label(label) else self.selected
        cache.check_selected(selected)
        claude_body = cache.snapshot_body(force=force, renew=renew, selector=selected)
        gpt_body = self.chatgpt_snapshot(force=force)
        claude = claude_body.pop('claude', None)
        current = self._selector()
        if (cache.selector_key(selected) != cache.selector_key(current)
                or (claude and claude.get('source') != cache.ANNUAL_SOURCE and cache._key(selected) != cache._key(current))):
            claude = None
            claude_body.update(observedAt=None, ageSeconds=None, claudeFrameLine=None, error=None, retryAt=None)
        gpt = gpt_body.pop('chatgpt', None)
        status = ('ready' if claude is not None or gpt is not None else
                  'loading' if claude_body['refreshing'] or gpt_body['refreshing'] else 'unavailable')
        answer = {"schemaVersion": 1, "backend": "usage", "now": claude_body["now"],
                  "status": status, "refreshing": claude_body["refreshing"] or gpt_body["refreshing"],
                  "observedAt": claude_body["observedAt"], "ageSeconds": claude_body["ageSeconds"],
                  "error": claude_body["error"] or gpt_body["error"],
                  "chatgptAgeSeconds": gpt_body["ageSeconds"],
                  "claudeFrameLine": claude_body.get("claudeFrameLine"),
                  "retryAt": claude_body.get("retryAt")}
        if claude is not None:
            answer["claude"] = claude
        if gpt is not None:
            answer["chatgpt"] = gpt
        answer['neon'] = self.neon.snapshot_body(force=force)
        return answer


_usage = UsageReadings()
_accounts_switch = claude_accounts.AccountSwitch()  # the one durable Claude account-switch operation
_chatgpt_switch = ChatGptSwitch()  # native activation only; no host/restart machinery


def configured_claude_reader():
    # Startup-only configuration; no request can add a root or name a path.
    stores = [{"id": "native", "root": os.environ.get("CLAUDE_HISTORY_ROOT", "/home/daniel347x/.claude/projects"), "native": True}]
    if os.environ.get("CLAUDE_WINDOWS_HISTORY_ROOT"):
        stores.append({"id": "windows", "root": os.environ["CLAUDE_WINDOWS_HISTORY_ROOT"], "native": False})
    return ClaudeFacade(ClaudeReader(stores), names=claude_launch.SessionNames(),
                        universe_state=_session_universe)


_claude_reader = configured_claude_reader()
_claude_glance = ClaudeGlance(_claude_reader.history)  # expanded sidebar rows' glances: transcript tails only


# @beacon[
#   id=opc-pane@LaunchRows,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The programs pane's role line: each listed session's launch row, read-only and display only, as the listing's additive launchRow {code, label (oc_stamp.ROWS), source stamp|read}. The session's own launch stamp first (a Claude host record's labels in host.sqlite3, an OpenCode session's metadata in opencode.db, both through oc_stamp.read_launch_stamp), else the usage ledger's session_rows view (a stamped or backfilled read row). Never a title or a guess; every source mode=ro with a short busy bound; a missing file, a failed read or an unknown session adds nothing. Known rows are kept, misses read again after MISS_SECONDS. Writes nothing anywhere.,
# ]
class LaunchRows:
    """Launch rows for listed sessions (``cc-…`` host executions, ``ses_…`` OpenCode sessions), from what the
    launch-stamp program recorded: the session's own stamp, else the usage ledger. Never raises into a listing."""
    MISS_SECONDS = 300   # an unknown session is looked up again after five minutes
    BUSY_MS = 400        # each source's SQLite busy bound
    KEEP = 20000         # remembered sessions, oldest dropped first
    IDS = re.compile(r"(?:cc|agy)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|ses_[A-Za-z0-9]{8,64}")

    def __init__(self, host_db=None, opencode_db=None, usage_db=None, clock=time.monotonic):
        self.paths = {"host": host_db, "opencode": opencode_db, "usage": usage_db}
        self.clock, self.lock = clock, threading.Lock()
        self.known, self.missed = {}, {}

    def _path(self, name):
        given = self.paths[name]
        if given is not None:
            return pathlib.Path(given)
        if name == "host":
            return pathlib.Path.home() / ".local/state/opencode-companion/claude-headless/host.sqlite3"
        if name == "opencode":
            return pathlib.Path.home() / ".local/share/opencode/opencode.db"
        from oc_usage_ledger import db_path  # the ledger's one path (OC_USAGE_DB, else its default)
        return db_path()

    def _read(self, name, sql, ids):
        """Rows of one read-only SELECT over ``ids`` (in chunks), or [] when the file is absent."""
        path = self._path(name)
        if not ids or not path.is_file():
            return []
        import pane_room
        db = sqlite3.connect("file:" + quote(str(path)) + "?mode=ro", uri=True, timeout=self.BUSY_MS / 1000,
                             factory=pane_room.SerializedConnection)
        try:
            db.execute(f"PRAGMA busy_timeout = {self.BUSY_MS}")
            rows = []
            for start in range(0, len(ids), 500):
                part = ids[start:start + 500]
                rows += db.execute(sql.format(marks=",".join("?" * len(part))), part).fetchall()
            return rows
        finally:
            db.close()

    @staticmethod
    def answer(code, source):
        import oc_stamp
        code = code.strip()
        return {"code": code, "label": oc_stamp.ROWS.get(code), "source": source}

    def _stamped(self, found, sid, text):
        """The row of one stored launch stamp (labels or metadata JSON), when it has one."""
        import oc_stamp
        try:
            stamp = oc_stamp.read_launch_stamp(json.loads(text) if isinstance(text, str) else None)
        except ValueError:
            return
        row = stamp.get("row") if isinstance(stamp, dict) else None
        if isinstance(row, str) and row.strip():
            found[sid] = self.answer(row, "stamp")

    def _lookup(self, ids):
        """{id: answer} from the sources, and whether every source answered (a failure caches no miss)."""
        found, complete = {}, True
        reads = (("host", "SELECT sid, json_extract(record, '$.labels') FROM sessions WHERE sid IN ({marks})",
                  [i[3:] for i in ids if i.startswith("cc-")], "cc-"),
                 ("host", "SELECT host_uuid, json_extract(value, '$.labels') FROM agy_records "
                          "WHERE kind = 'execution' AND record_key = '' AND host_uuid IN ({marks})",
                  [i[4:] for i in ids if i.startswith("agy-")], "agy-"),
                 ("opencode", "SELECT id, metadata FROM session_v2 WHERE id IN ({marks})",
                  [i for i in ids if i.startswith("ses_")], ""))
        for name, sql, keys, prefix in reads:
            try:
                for sid, text in self._read(name, sql, keys):
                    self._stamped(found, prefix + sid, text)
            except (sqlite3.Error, OSError):
                complete = False
        rest = [i for i in ids if i not in found]
        try:
            for sid, code, source in self._read("usage", "SELECT session_id, row_code, row_source FROM session_rows "
                                                         "WHERE session_id IN ({marks}) AND row_code IS NOT NULL", rest):
                if sid not in found and isinstance(code, str) and code.strip():
                    found[sid] = self.answer(code, "stamp" if source == "stamp" else "read")
        except (sqlite3.Error, OSError):
            complete = False
        return found, complete

    def rows(self, ids):
        """{id: answer} for the listed ids that have a launch row."""
        now = self.clock()
        wanted = [i for i in dict.fromkeys(ids) if isinstance(i, str) and self.IDS.fullmatch(i)]
        with self.lock:
            out = {i: self.known[i] for i in wanted if i in self.known}
            todo = [i for i in wanted if i not in out and now - self.missed.get(i, -math.inf) >= self.MISS_SECONDS]
        if not todo:
            return out
        found, complete = self._lookup(todo)
        with self.lock:
            for i in todo:
                if i in found:
                    self.known[i] = found[i]
                    self.missed.pop(i, None)
                elif complete:
                    self.missed[i] = now
            for kept in (self.known, self.missed):
                for old in list(kept)[:max(0, len(kept) - self.KEEP)]:
                    del kept[old]
        out.update(found)
        return out

    def attach(self, rows, key):
        """``rows`` with ``launchRow`` added to each row that has one (a new dict; rows without one are unchanged).
        Additive only: every existing key stays as it was; a failure returns ``rows`` as given."""
        try:
            if not isinstance(rows, list):
                return rows
            found = self.rows([row.get(key) for row in rows if isinstance(row, dict)])
            return [{**row, "launchRow": dict(found[row[key]])} if isinstance(row, dict) and row.get(key) in found else row
                    for row in rows]
        except Exception:  # noqa: BLE001 — a role line is cosmetic: never fail the listing for it
            return rows


_launch_rows = LaunchRows()  # the programs pane's role line: launch rows read from the stamp and the usage ledger
_claude_reader.list_launch_rows = _launch_rows
_claude_list_log_lock, _claude_full_lists = threading.Lock(), {}


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def structured_http_error(code, payload):
    """Normalize an HTTP failure without discarding its existing status, receipts or diagnostic fields."""
    if not isinstance(payload, dict) or "error" not in payload or (not payload["error"] and code < 400):
        return payload
    error = payload["error"]
    if isinstance(error, dict):
        error = {**error, "code": str(error.get("code") or payload.get("code") or payload.get("status") or f"http_{code}"),
                 "severity": error.get("severity") if error.get("severity") in ("error", "warning") else "error",
                 "message": str(error.get("message") or "Request failed"),
                 "details": error.get("details") if isinstance(error.get("details"), dict) else {}}
    else:
        error = {"code": str(payload.get("code") or payload.get("status") or f"http_{code}"),
                 "severity": "error", "message": str(error or "Request failed"), "details": {}}
    return {**payload, "ok": False, "message": error["message"], "error": error}


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON field")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("non-finite JSON number")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)


class CloudflareDoor(NamedTuple):
    origin: str
    authority: str
    verifier: AccessVerifier


class RemoteOriginPolicy(NamedTuple):
    origin: str | None  # the Tailscale Serve door; all three None when only the Cloudflare door is configured
    authority: str | None
    login: str | None
    cloudflare: CloudflareDoor | None = None


def _https_origin(origin):
    """One configured HTTPS origin's serialized form and Host authority, or ValueError."""
    if any(c.isspace() or ord(c) < 32 for c in origin) or any(c in origin for c in "\\?#"):
        raise ValueError("origin must be an HTTPS origin, without whitespace, query or fragment")
    parsed = urlsplit(origin)
    host, port = parsed.hostname, parsed.port
    if (parsed.scheme != "https" or not host or parsed.username is not None or parsed.password is not None or
            parsed.path not in ("", "/") or parsed.netloc.endswith(":")):
        raise ValueError("origin must be HTTPS with a hostname and optional port, not credentials or a path")
    if ":" in host:
        ipaddress.IPv6Address(host)
        if not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", parsed.netloc):
            raise ValueError("origin has an invalid IPv6 authority")
        authority = "[" + host + "]"
    else:
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.?", host):
            raise ValueError("origin has an invalid hostname")
        authority = host
    if port is not None and port != 443:
        authority += ":" + str(port)
    return "https://" + authority, authority


def _load_cloudflare_door(config, tailscale_authority):
    keys = ("origin", "team_domain", "aud", "email")
    if not isinstance(config, dict) or any(not isinstance(config.get(k), str) or not config[k].strip() for k in keys):
        raise ValueError("expected an object with nonempty origin, team_domain, aud and email strings")
    origin, authority = _https_origin(config["origin"])
    if authority == tailscale_authority:
        raise ValueError("its origin must differ from the Tailscale origin")
    team = config["team_domain"].strip().lower().removeprefix("https://").rstrip("/")
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", team):
        raise ValueError("team_domain must be a hostname such as <team>.cloudflareaccess.com")
    return CloudflareDoor(origin, authority, AccessVerifier(team, config["aud"].strip(), config["email"].strip()))


# @beacon[
#   id=opc-pane@load_remote_policy,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Startup-only opt-in for two independent remote doors: one HTTPS Serve origin with an exact Tailscale login (origin/login), and an optional Cloudflare Access door (cloudflare: origin/team_domain/aud/email); absent or empty configuration is OFF, and each invalid door diagnoses once and stays OFF without disabling the other or loopback startup.,
# ]
def load_remote_policy(path=None):
    """Resolve the WSL pane account's optional remote policy, never write configuration."""
    path = pathlib.Path(path) if path is not None else pathlib.Path.home() / ".config/opencode-companion/pane-remote.json"
    try:
        config = strict_json(path.read_text(encoding="utf-8").strip() or "{}")
        if config == {}:
            return None
        if not isinstance(config, dict):
            raise ValueError("expected an object with nonempty origin and login strings")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, ValueError) as error:
        print(f"pane remote access OFF: {path}: {error}", file=sys.stderr, flush=True)
        return None
    tailscale, cloudflare = (None, None, None), None
    if "cloudflare" not in config or "origin" in config or "login" in config:
        try:
            if (not isinstance(config.get("origin"), str) or not isinstance(config.get("login"), str) or
                    not config["origin"] or not config["login"]):
                raise ValueError("expected an object with nonempty origin and login strings")
            tailscale = (*_https_origin(config["origin"]), config["login"])
        except ValueError as error:
            door = "Tailscale door" if "cloudflare" in config else "remote access"
            print(f"pane {door} OFF: {path}: {error}", file=sys.stderr, flush=True)
    if "cloudflare" in config:
        try:
            cloudflare = _load_cloudflare_door(config["cloudflare"], tailscale[1])
        except (ValueError, ImportError) as error:
            print(f"pane Cloudflare door OFF: {path}: {error}", file=sys.stderr, flush=True)
    if tailscale[0] is None and cloudflare is None:
        return None
    return RemoteOriginPolicy(*tailscale, cloudflare)


NEXUS_MD_FILES = frozenset(("glimpse-md-render.js", "glimpse-md-render.css", "marked.min.js",
                          "marked-katex-init.js", "katex-overrides.css", "katex/katex.min.js", "katex/katex.min.css",
                          # the image lightbox beside the renderer, and its vendored PhotoSwipe 5
                          "glimpse-lightbox.js", "glimpse-lightbox.css", "photoswipe/photoswipe.umd.min.js", "photoswipe/photoswipe.css"))
GLIMPSE_PAGES = ("glimpse.html",)
# 📊 Tokens: its page (also /tokens), behind the same origin policy as the other guarded pages.
TOKENS_PAGES = ("tokens", "tokens.html")
GUARDED_COMPANION_ASSETS = frozenset((
    "sessions.js", "sessions.css", "glimpse.js", "glimpse.css",
    "tokens.js", "tokens-core.js", "tokens.css", "tool-preview-core.js",
))
HTML_ROUTE_MAP = {
    "": "index.html",
    "index.html": "index.html",
    "m": "m.html",
    "m/": "m.html",
    "m.html": "m.html",
    "sessions": "sessions.html",
    "sessions.html": "sessions.html",
    "tokens": "tokens.html",
    "tokens.html": "tokens.html",
    "glimpse.html": "glimpse.html",
}
GUARDED_HTML_ROUTES = frozenset((
    "sessions", "sessions.html", "m", "m/", "m.html",
    "glimpse.html", "tokens", "tokens.html",
))
IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
SHARED_WATCHER_ASSETS = (
    "chrome-extension/codenomad-session-watcher/tool-record-text.js",
    "chrome-extension/codenomad-session-watcher/tool-preview-core.js",
)
_SERVER_COMPAT_CACHE_MAX = 32
_COMPAT_INIT_LOCK = threading.Lock()


class _ServerCompat(NamedTuple):
    compatible: bool
    changed_server_files: tuple[str, ...]
    companion_browser_changed: bool


def _compat_state(httpd):
    """Lazily initialize per-server compatibility locks and bounded caches (works for test servers too)."""
    lock = getattr(httpd, "_compat_lock", None)
    if lock is None:
        with _COMPAT_INIT_LOCK:
            lock = getattr(httpd, "_compat_lock", None)
            if lock is None:
                lock = threading.Lock()
                httpd._compat_lock = lock
                httpd._compat_closure_lock = threading.Lock()
                httpd._compat_compute_lock = threading.Lock()
                httpd._c0_server_closure_cache = {}
                httpd._server_compat_cache = {}
                httpd._nexus_diff_cache = {}
    return lock, httpd._c0_server_closure_cache, httpd._server_compat_cache, httpd._nexus_diff_cache


def _get_server_python_closure(httpd, c0_commit: str | None, c0_root: pathlib.Path) -> frozenset[str]:
    """Singleflight-guarded C0 server Python closure lookup so concurrent requests never stampede ast.parse."""
    lock, closure_cache, _compat_cache, _nexus_cache = _compat_state(httpd)
    with lock:
        cached = closure_cache.get(c0_commit)
        if cached is not None:
            return cached
    closure_lock = getattr(httpd, "_compat_closure_lock", None)
    if closure_lock is None:
        _compat_state(httpd)
        closure_lock = httpd._compat_closure_lock
    with closure_lock:
        with lock:
            cached = closure_cache.get(c0_commit)
            if cached is not None:
                return cached
        computed = _compute_server_python_closure(c0_root)
        with lock:
            closure_cache[c0_commit] = computed
        return computed


def _warm_server_python_closure(httpd, companion_source: dict | None) -> None:
    """Precompute C0's server Python closure off the request path at startup."""
    if not isinstance(companion_source, dict):
        return
    c0_commit = companion_source.get("commit")
    c0_root = companion_source.get("root")
    if not c0_commit or not c0_root:
        return
    try:
        _get_server_python_closure(httpd, c0_commit, pathlib.Path(c0_root))
    except Exception:  # noqa: BLE001
        pass


def _files_equal(a: pathlib.Path, b: pathlib.Path) -> bool:
    """Zero-Git comparison using hard-link (st_dev, st_ino) identity before falling back to size + bytes."""
    try:
        st_a = a.stat()
        a_is_file = stat.S_ISREG(st_a.st_mode)
    except OSError:
        st_a = None
        a_is_file = False
    try:
        st_b = b.stat()
        b_is_file = stat.S_ISREG(st_b.st_mode)
    except OSError:
        st_b = None
        b_is_file = False
    if not a_is_file and not b_is_file:
        return True
    if a_is_file != b_is_file:
        return False
    assert st_a is not None and st_b is not None
    if (st_a.st_dev, st_a.st_ino) == (st_b.st_dev, st_b.st_ino):
        return True
    if st_a.st_size != st_b.st_size:
        return False
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _dir_trees_differ(dir_a: pathlib.Path, dir_b: pathlib.Path) -> bool:
    """Return True iff any regular file under dir_a and dir_b was added, removed, or changed."""
    def _collect(root: pathlib.Path) -> dict[str, pathlib.Path]:
        out: dict[str, pathlib.Path] = {}
        if not root.is_dir():
            return out
        for base, _dirs, filenames in os.walk(root):
            base_path = pathlib.Path(base)
            for name in filenames:
                full = base_path / name
                rel = full.relative_to(root).as_posix()
                out[rel] = full
        return out

    files_a = _collect(dir_a)
    files_b = _collect(dir_b)
    if files_a.keys() != files_b.keys():
        return True
    for rel, path_a in files_a.items():
        if not _files_equal(path_a, files_b[rel]):
            return True
    return False


def _companion_browser_changed(c0_root: pathlib.Path, c1_root: pathlib.Path) -> bool:
    if _dir_trees_differ(c0_root / "transcription-pane" / "static", c1_root / "transcription-pane" / "static"):
        return True
    for rel in SHARED_WATCHER_ASSETS:
        if not _files_equal(c0_root / rel, c1_root / rel):
            return True
    return False


def _resolve_companion_module_files(c0_root: pathlib.Path, top_dir: str, parts: tuple[str, ...]) -> list[str]:
    if not parts:
        return []
    if top_dir == "transcription-pane" and len(parts) != 1:
        return []
    if top_dir not in ("scripts", "transcription-pane"):
        return []
    found: list[str] = []
    base = c0_root / top_dir / pathlib.Path(*parts)
    py_file = base.with_suffix(".py")
    if py_file.is_file():
        found.append(py_file.relative_to(c0_root).as_posix())
    pkg_init = base / "__init__.py"
    if pkg_init.is_file():
        found.append(pkg_init.relative_to(c0_root).as_posix())
    return found


def _compute_server_python_closure(c0_root: pathlib.Path) -> frozenset[str]:
    """Compute the exact server-executing companion Python closure of C0:
    top-level transcription-pane/*.py + transitive eager/lazy AST imports under scripts/**/*.py
    + loaded sys.modules under C0 (explicitly excluding tests, tools, static, agents, docs, config,
    and unimported CLI scripts)."""
    visited: set[str] = set()
    queue: list[str] = []

    def _enqueue(rel: str) -> None:
        if rel not in visited:
            visited.add(rel)
            queue.append(rel)

    pane_dir = c0_root / "transcription-pane"
    if pane_dir.is_dir():
        for entry in sorted(pane_dir.glob("*.py")):
            if entry.is_file():
                _enqueue(f"transcription-pane/{entry.name}")

    while queue:
        rel = queue.pop(0)
        file_path = c0_root / rel
        try:
            src = file_path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src, filename=rel)
        except (OSError, SyntaxError):
            continue

        rel_parts = pathlib.PurePosixPath(rel).parts
        cur_top = rel_parts[0]
        cur_pkg = rel_parts[1:-1]

        def _add_dotted(top_dir: str, parts: tuple[str, ...]) -> None:
            for i in range(1, len(parts) + 1):
                for found_rel in _resolve_companion_module_files(c0_root, top_dir, parts[:i]):
                    _enqueue(found_rel)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = tuple(p for p in alias.name.split(".") if p)
                    _add_dotted("scripts", parts)
                    if len(parts) == 1:
                        _add_dotted("transcription-pane", parts)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0:
                    if not node.module:
                        continue
                    parts = tuple(p for p in node.module.split(".") if p)
                    _add_dotted("scripts", parts)
                    if len(parts) == 1:
                        _add_dotted("transcription-pane", parts)
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            _add_dotted("scripts", parts + (alias.name,))
                else:
                    up = node.level - 1
                    if up > len(cur_pkg):
                        continue
                    base = cur_pkg[: len(cur_pkg) - up] if up else cur_pkg
                    mod_parts = tuple(p for p in (node.module or "").split(".") if p)
                    target = base + mod_parts
                    _add_dotted(cur_top, target)
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            _add_dotted(cur_top, target + (alias.name,))

    try:
        c0_resolved = c0_root.resolve()
    except OSError:
        c0_resolved = c0_root
    for mod in list(sys.modules.values()):
        mod_file = getattr(mod, "__file__", None)
        if not isinstance(mod_file, str) or not mod_file:
            continue
        try:
            rel_path = pathlib.Path(mod_file).resolve().relative_to(c0_resolved)
        except (OSError, ValueError):
            continue
        if rel_path.suffix != ".py":
            continue
        if (len(rel_path.parts) == 2 and rel_path.parts[0] == "transcription-pane") or (
            len(rel_path.parts) >= 2 and rel_path.parts[0] == "scripts"
        ):
            visited.add(rel_path.as_posix())

    return frozenset(visited)


def _server_compat(httpd, c0: dict, c1: dict) -> _ServerCompat:
    """Compare the server-executing Python closure and browser assets between C0 and C1, cached & singleflight per pair."""
    c0_commit = c0.get("commit")
    c1_commit = c1.get("commit")
    if c0_commit == c1_commit:
        return _ServerCompat(True, (), False)
    lock, _closure_cache, compat_cache, _nexus_cache = _compat_state(httpd)
    pair = (c0_commit, c1_commit)
    with lock:
        cached = compat_cache.get(pair)
        if cached is not None:
            return cached

    compute_lock = getattr(httpd, "_compat_compute_lock", None)
    if compute_lock is None:
        _compat_state(httpd)
        compute_lock = httpd._compat_compute_lock
    with compute_lock:
        with lock:
            cached = compat_cache.get(pair)
            if cached is not None:
                return cached

        c0_root = pathlib.Path(c0["root"])
        c1_root = pathlib.Path(c1["root"])
        c0_closure = _get_server_python_closure(httpd, c0_commit, c0_root)

        c1_pane_dir = c1_root / "transcription-pane"
        c1_pane_py = (
            {f"transcription-pane/{entry.name}" for entry in c1_pane_dir.glob("*.py") if entry.is_file()}
            if c1_pane_dir.is_dir()
            else set()
        )
        check_files = sorted(c0_closure | c1_pane_py)
        changed = tuple(rel for rel in check_files if not _files_equal(c0_root / rel, c1_root / rel))
        browser_changed = _companion_browser_changed(c0_root, c1_root) if changed else False
        result = _ServerCompat(not changed, changed, browser_changed)
        with lock:
            if pair not in compat_cache and len(compat_cache) >= _SERVER_COMPAT_CACHE_MAX:
                compat_cache.pop(next(iter(compat_cache)))
            compat_cache[pair] = result
        return result


def _nexus_renderer_changed(httpd, n0: dict, n1: dict) -> bool:
    """Return True iff workflowy-glimpse-cache/** changed between NEXUS snapshots N0 and N1, cached per pair."""
    n0_commit = n0.get("commit")
    n1_commit = n1.get("commit")
    if n0_commit == n1_commit:
        return False
    lock, _closure_cache, _compat_cache, nexus_cache = _compat_state(httpd)
    pair = (n0_commit, n1_commit)
    with lock:
        cached = nexus_cache.get(pair)
        if cached is not None:
            return cached
    differ = _dir_trees_differ(
        pathlib.Path(n0["root"]) / "workflowy-glimpse-cache",
        pathlib.Path(n1["root"]) / "workflowy-glimpse-cache",
    )
    with lock:
        if pair not in nexus_cache and len(nexus_cache) >= _SERVER_COMPAT_CACHE_MAX:
            nexus_cache.pop(next(iter(nexus_cache)))
        nexus_cache[pair] = differ
    return differ
FILE_CHUNK = 256 * 1024          # /files/ streams in chunks, never a whole file in memory
FILES_META_LIMIT = 4096          # paths per /api/files/meta call (one rendered document's images)
FILES_META_BODY = 2 * 1024 * 1024
FILES_LIST_PATHS = 256           # folder/glob lines per /api/files/list call (one rendered document's live gallery lines)
FILES_LIST_LIMIT = 4096          # files listed per call, all its folders and globs together
# What a live gallery line lists: the image files a browser shows (a folder's other files, its README say, are left out).
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".jfif", ".pjpeg", ".gif", ".webp", ".avif", ".apng", ".svg", ".bmp", ".ico",
                  ".heic", ".heif", ".tif", ".tiff")
_image_sizes: dict = {}          # (path, mtime_ns, size) -> (width, height) | None, read once per file version


def files_path(raw: str, *, encoded: bool) -> str:
    """The absolute WSL path a /files/ URL (encoded) or a meta request names: X:/… is /mnt/x/…, nothing relative."""
    path = unquote(raw, errors="strict") if encoded else raw
    path = path.replace("\\", "/")
    drive = re.fullmatch(r"/?([A-Za-z]):/(.*)", path, re.S)
    if drive:
        path = f"/mnt/{drive[1].lower()}/{drive[2]}"
    elif encoded and not path.startswith("/"):
        path = "/" + path  # /files/mnt/e/… carries the path without its leading slash
    if not path.startswith("/") or "\x00" in path:
        raise ValueError("not an absolute path")
    return path


def _exif_orientation(data: bytes):
    """The EXIF orientation (1-8) in a JPEG APP1 segment's body, else None."""
    if data[:6] != b"Exif\x00\x00":
        return None
    tiff = data[6:]
    order = {b"II": "little", b"MM": "big"}.get(tiff[:2])
    if not order or len(tiff) < 8:
        return None
    ifd = int.from_bytes(tiff[4:8], order)
    if ifd + 2 > len(tiff):
        return None
    for i in range(int.from_bytes(tiff[ifd:ifd + 2], order)):
        entry = ifd + 2 + 12 * i
        if entry + 12 > len(tiff):
            break
        if int.from_bytes(tiff[entry:entry + 2], order) == 0x0112:
            return int.from_bytes(tiff[entry + 8:entry + 10], order)
    return None


def _jpeg_size(f):
    """A JPEG's displayed size from its first SOF segment, turned by an EXIF orientation of 5-8 (as browsers show it)."""
    f.seek(2)
    orientation, scanned = 1, 0
    while scanned < 16 * 1024 * 1024:
        marker = f.read(2)
        if len(marker) < 2 or marker[0] != 0xFF:
            return None
        code = marker[1]
        while code == 0xFF:  # fill bytes
            byte = f.read(1)
            if not byte:
                return None
            code = byte[0]
        if code in (0x01, 0xD8) or 0xD0 <= code <= 0xD7:
            continue  # markers without a length
        length = int.from_bytes(f.read(2), "big")
        if length < 2:
            return None
        scanned += length
        if code == 0xE1 and orientation == 1:
            orientation = _exif_orientation(f.read(length - 2)) or 1
            continue
        if 0xC0 <= code <= 0xCF and code not in (0xC4, 0xC8, 0xCC):
            data = f.read(5)
            if len(data) < 5:
                return None
            height, width = int.from_bytes(data[1:3], "big"), int.from_bytes(data[3:5], "big")
            return (height, width) if orientation in (5, 6, 7, 8) else (width, height)
        f.seek(length - 2, 1)
    return None


# @beacon[
#   id=opc-pane@image_size,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=An image file's width and height from its header alone (PNG IHDR, GIF, WebP VP8/VP8L/VP8X, BMP, JPEG SOF turned by its EXIF orientation), standard library only; None for anything else (an SVG: View measures it once loaded).,
# ]
def image_size(path):
    """(width, height) from the file's header, or None."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head.startswith(b"\x89PNG\r\n\x1a\n") and head[12:16] == b"IHDR":
                return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            if head[:6] in (b"GIF87a", b"GIF89a"):
                return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP" and len(head) >= 30:
                chunk = head[12:16]
                if chunk == b"VP8 " and head[23:26] == b"\x9d\x01\x2a":
                    return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF
                if chunk == b"VP8L" and head[20] == 0x2F:
                    bits = int.from_bytes(head[21:25], "little")
                    return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
                if chunk == b"VP8X":
                    return int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1
                return None
            if head[:2] == b"BM" and len(head) >= 26:
                return int.from_bytes(head[18:22], "little", signed=True), abs(int.from_bytes(head[22:26], "little", signed=True))
            if head[:2] == b"\xff\xd8":
                return _jpeg_size(f)
    except (OSError, IndexError, ValueError):
        return None
    return None


def file_meta(path: str) -> dict:
    """One file as View needs it before showing it: exists, bytes, mtime, type, width/height, or why not."""
    entry = {"path": path, "url": "/files" + quote(path), "exists": False}
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return {**entry, "error": "no such file"}
    except OSError as error:
        return {**entry, "error": "not readable: " + (error.strerror or type(error).__name__)}
    if stat.S_ISDIR(st.st_mode):
        return {**entry, "error": "is a directory"}
    if not stat.S_ISREG(st.st_mode):
        return {**entry, "error": "not a regular file"}
    if not os.access(path, os.R_OK):
        return {**entry, "error": "not readable"}
    key = (path, st.st_mtime_ns, st.st_size)
    if key not in _image_sizes:
        if len(_image_sizes) > 20000:
            _image_sizes.clear()
        _image_sizes[key] = image_size(path)
    size = _image_sizes[key]
    entry.update(exists=True, bytes=st.st_size, mtime=st.st_mtime, type=mimetypes.guess_type(path)[0] or "application/octet-stream")
    if size and size[0] > 0 and size[1] > 0:
        entry.update(width=size[0], height=size[1])
    return entry


def natural_key(text: str):
    """Names as people read them: digit runs compare as numbers (shot-2 before shot-10), letters case-folded; exact ties
    then by the name as written."""
    parts = [part for part in re.split(r"([0-9]+)", text) if part]
    return [(0, int(part)) if part[0] in "0123456789" else (1, part.casefold()) for part in parts], text


# @beacon[
#   id=opc-pane@list_images,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The files one live gallery line names: the images directly in a folder (a path ending in /, or naming a folder), or every image a glob matches (* and ? in any segment, ** across folders, [ literal), dot-files left out, in natural name order (shot-2 before shot-10; a glob's by whole path, so by folder); no folder allowlist. Raises ValueError naming why (no such folder, not a folder, not readable, not a folder or a glob).,
# ]
def list_images(path: str):
    """(kind, paths) for a folder or glob path; ValueError with the reason a gallery tile shows."""
    image = lambda name: not name.startswith(".") and name.lower().endswith(IMAGE_SUFFIXES)
    if "*" in path or "?" in path:
        segments = path.split("/")
        fixed = next(i for i, segment in enumerate(segments) if "*" in segment or "?" in segment)
        base = "/".join(segments[:fixed]) or "/"
        if not os.path.isdir(base):
            raise ValueError(("no such folder: " if not os.path.exists(base) else "not a folder: ") + base)
        found = [p for p in glob.glob(path.replace("[", "[[]"), recursive=True) if image(os.path.basename(p)) and os.path.isfile(p)]
        return "glob", sorted(found, key=natural_key)
    if not path.endswith("/") and not os.path.isdir(path):
        raise ValueError(("not a folder or a glob: " if os.path.exists(path) else "no such folder: ") + path)
    try:
        with os.scandir(path) as entries:
            found = [entry.path for entry in entries if image(entry.name) and entry.is_file()]
    except FileNotFoundError:
        raise ValueError("no such folder: " + path) from None
    except NotADirectoryError:
        raise ValueError("not a folder: " + path.rstrip("/")) from None
    except OSError as error:
        raise ValueError("not readable: " + path + (" (" + error.strerror + ")" if error.strerror else "")) from None
    return "folder", sorted(found, key=lambda p: natural_key(os.path.basename(p)))
NO_GLIMPSE_TAB = ("Open a Workflowy tab with the NEXUS extension on the PC; groups/Docks/symbols need its settings. "
                  "Raw node/subtree works without it.")
UNKNOWN_GLIMPSE_TARGET = "The requested Workflowy tab target or alias did not match a connected tab."


def glimpse_options(options):
    """Validate only the public view overrides (plus the row-list and archives opt-ins); never silently drop an option."""
    if not isinstance(options, dict) or set(options) - {"headings_only", "sort_by", "sort_direction", "recent", "recent_by", "ancestor_notes", "include_rows", "include_archives"}:
        raise ToolError(400, "invalid glimpse options")
    for key, value in options.items():
        if key in ("headings_only", "ancestor_notes", "include_rows", "include_archives"):
            valid = isinstance(value, bool)
        elif key == "sort_by":
            valid = value in ("none", "created", "modified")
        elif key == "sort_direction":
            valid = value in ("asc", "desc")
        elif key == "recent_by":
            valid = value in (None, "created", "modified")
        else:
            valid = isinstance(value, str) and bool(value.strip())
        if not valid:
            raise ToolError(400, f"invalid glimpse option: {key}")
    if "sort_direction" in options and options.get("sort_by") not in ("created", "modified"):
        raise ToolError(400, "sort_direction requires explicit created/modified sort_by")
    return options


def validate_glimpse_value(value, *, estate=False):
    """Inspect public parcel/spec structure for read-only scope; daemon composes it.

    JSON-string forms are inspected too, without rewriting the forwarded value.
    This is not a local render-spec interpreter or tree composer.
    """
    forbidden = {"output_file", "push_to_modal", "target_tab", "operation", "operations", "verb", "method", "tool", "tool_name"}

    def inspect(item):
        if isinstance(item, dict):
            for key, child in item.items():
                lens_algebra = (key == "operation" and item.get("kind") == "merge" and
                                child in ("union", "intersection", "difference") and isinstance(item.get("inputs"), list))
                if (key in forbidden and not lens_algebra) or (key == "mode" and child == "tabs"):
                    raise ToolError(400, "write/modal/tool directive is not permitted in a glimpse read")
                if key == "kind" and child in ("dom", "live_dom"):
                    raise ToolError(400, "live-DOM is not an explicit read scope")
                inspect(child)
        elif isinstance(item, list):
            for child in item:
                inspect(child)

    parsed = value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ToolError(400, "value must name an explicit parcel or estate")
        if text == "modal":
            raise ToolError(400, "modal/live-DOM mirror is not an explicit read scope")
        if text.startswith(("{", "[", '"')) and not text.startswith("[ap:"):
            try:
                parsed = strict_json(text)
            except ValueError:
                raise ToolError(400, "invalid JSON render specification") from None
        else:
            return  # A group name or handle; the daemon resolves its identity.
    if isinstance(parsed, str) and parsed.strip():
        validate_glimpse_value(parsed, estate=estate)
        return
    inspect(parsed)
    if isinstance(parsed, list):
        if not estate or not parsed:
            raise ToolError(400, "multiple parcels require kind estate and a nonempty JSON array string")
        for entry in parsed:
            validate_glimpse_value(entry)
        return
    if not isinstance(parsed, dict) or not parsed:
        raise ToolError(400, "value must be a parcel, render specification or estate handle")
    simple = {"group", "dock", "node", "subtree", "tags", "symbols", "lens"}.intersection(parsed)
    if simple:
        if len(simple) != 1:
            raise ToolError(400, "parcel must select exactly one scope")
        key = next(iter(simple))
        allowed = {key, "alias", "title"} | ({"root"} if key in ("tags", "symbols") else set()) | ({"descend", "recursive"} if key == "dock" else set())
        if set(parsed) - allowed:
            raise ToolError(400, "unknown parcel fields")
        if key in ("tags", "symbols"):
            if not isinstance(parsed[key], list) or not parsed[key] or not all(isinstance(v, str) and v for v in parsed[key]) or not isinstance(parsed.get("root"), str) or not parsed["root"]:
                raise ToolError(400, "tags/symbols require a nonempty list and explicit root")
        elif key != "lens" and (not isinstance(parsed[key], str) or not parsed[key].strip()):
            raise ToolError(400, "parcel scope must be a nonempty string")
        for field in ("descend", "recursive"):
            if field in parsed and not isinstance(parsed[field], bool):
                raise ToolError(400, f"{field} must be boolean")
        return
    if "ref" in parsed:
        if (set(parsed) - {"ref", "kind", "how", "descend", "alias", "title"} or
                parsed.get("kind") not in ("dock", "node", "slice_group") or not isinstance(parsed["ref"], str) or not parsed["ref"]):
            raise ToolError(400, "invalid qualified parcel")
        if "descend" in parsed and (parsed["kind"] != "dock" or not isinstance(parsed["descend"], bool)):
            raise ToolError(400, "descend requires a Dock and boolean")
        if "how" in parsed and (parsed["kind"] != "node" or parsed["how"] not in ("note", "subtree")):
            raise ToolError(400, "how requires a node and note/subtree")
        return
    if "spec" in parsed:
        if set(parsed) - {"spec", "alias", "title", "url"}:
            raise ToolError(400, "unknown formal entry fields")
        validate_glimpse_value(parsed["spec"])
        return
    # The authoritative serializer's fields (to_render_spec_blob), so an echoed spec with a row focus round-trips.
    fields = {"kind", "root_uuid", "group_id", "group_name", "lightning", "focus", "match_scope", "descend_policy", "recursive", "sort_by", "sort_direction",
              "since", "recent_by", "headings_only", "ancestor_notes", "full_uuids", "as_markdown", "content_format", "tree_mode"}
    if set(parsed) - fields:
        raise ToolError(400, "unknown render specification fields")
    scoped = bool(parsed.get("root_uuid") or parsed.get("group_id") or parsed.get("group_name") or parsed.get("lightning"))
    if not scoped or parsed.get("kind") not in (None, "raw_root", "slice", "slice_override", "lightning_rod"):
        raise ToolError(400, "render specification requires an explicit scope")


# @beacon[
#   id=opc-pane@dock_depths,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Each listed Dock's depth among the listed Docks, as the extension's Dock tree nests them: dock.list rows come in Workflowy visual (depth-first) order, each with its ancestor path ending in its own name, so a Dock sits under the nearest earlier Dock whose path is a proper prefix of its own; a row without a usable path is a top-level Dock.,
# ]
def dock_depths(items):
    """Depth of each Dock row among the listed Docks, from the rows' visual order and ancestor paths."""
    stack, depths = [], []
    for item in items:
        path = item.get("path") if isinstance(item, dict) else None
        path = tuple(str(part).strip() for part in path) if isinstance(path, list) and path else None
        while stack and not (path and len(stack[-1]) < len(path) and path[:len(stack[-1])] == stack[-1]):
            stack.pop()
        depths.append(len(stack))
        if path:
            stack.append(path)
    return depths


def glimpse_catalog_rows(result, key):
    """Normalize daemon inventories without changing their visual order; a Dock row also carries its depth and its
    favorite/local marks (when the daemon gives them)."""
    if isinstance(result, str):
        result = strict_json(result)
    if isinstance(result, dict) and result.get("success") is False:
        raise GlimpseError(str(result.get("error") or "Workflowy inventory failed"))
    source_key = "slice_groups" if key == "groups" else "docks"
    if not isinstance(result, dict) or not isinstance(result.get(source_key), list):
        raise GlimpseError(f"Workflowy {key} inventory has an unexpected shape")
    rows = []
    for item in result[source_key]:
        if not isinstance(item, dict):
            raise GlimpseError(f"Workflowy {key} inventory row has an unexpected shape")
        handle = item.get("id") or item.get("dock_handle")
        name = item.get("name") or item.get("topic")
        if not isinstance(handle, str) or not isinstance(name, str):
            raise GlimpseError(f"Workflowy {key} inventory row lacks handle/name")
        row = {"handle": handle, "name": name}
        if isinstance(item.get("description"), str):
            row["description"] = view_root_description(item["description"])
        # dock.list detail=full marks each Dock favorite and/or local: the pickers show ⭐ / Ⓛ from these.
        for mark, field in (("favorite", "is_favorite"), ("local", "is_local")):
            if key == "docks" and isinstance(item.get(field), bool):
                row[mark] = item[field]
        rows.append(row)
    if key == "docks":
        for row, depth in zip(rows, dock_depths(result[source_key])):
            row["depth"] = depth
    return rows


def glimpse_notices(reply):
    """Preserve explicit notices plus finalizer status lines beside the exact row-envelope Markdown."""
    lines = list(reply["notices"]) if isinstance(reply.get("notices"), list) else []
    warning = reply.get("archive_warning")
    if isinstance(warning, str):
        lines += [line for line in warning.split("\n") if line.strip()]
    corrections = reply.get("resolved_corrections")
    for entry in corrections if isinstance(corrections, list) else []:
        if isinstance(entry, dict):
            lines.append(f"resolved: {entry.get('short', '')} {entry.get('name', '')} (corrected from {entry.get('supplied', '')})")
    left_out = reply.get("archives_left_out")
    if isinstance(left_out, dict) and isinstance(left_out.get("line"), str) and left_out["line"].strip():
        lines.append(left_out["line"])
    return lines


def glimpse_archives_left_out(reply):
    """How many archived subtrees the daemon left out (a typed count or the row envelope's footer count), else None:
    View offers include_archives in one tap from it."""
    left_out = reply.get("archives_left_out")
    count = left_out.get("count") if isinstance(left_out, dict) else left_out
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else None


def safe_segment(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None


def wire_value_end(text, start):
    """Span scan over validated JSON; no numeric reserialization or guessed prefixes."""
    quoted, depth, i = False, 0, start
    while i < len(text):
        c = text[i]
        if quoted:
            if c == "\\":
                i += 1
            elif c == '"':
                quoted = False
                if not depth:
                    return i + 1
        elif c == '"':
            quoted = True
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
            if depth <= 0:
                return i + 1
        elif not depth and (c == "," or c in " \t\r\n"):
            return i
        i += 1
    return i


def wire_members(text):
    """Direct member spans, only after strict_json has validated the entire response."""
    i, index, fields = 0, 0, {}
    while text[i] in " \t\r\n":
        i += 1
    is_object = text[i] == "{"
    i += 1
    while i < len(text):
        while text[i] in " \t\r\n":
            i += 1
        if text[i] in "}]":
            break
        key = index
        index += 1
        if is_object:
            end = wire_value_end(text, i)
            key = json.loads(text[i:end])
            i = end
            while text[i] in " \t\r\n":
                i += 1
            i += 1  # colon
            while text[i] in " \t\r\n":
                i += 1
        end = wire_value_end(text, i)
        fields[key] = text[i:end]
        i = end
        while text[i] in " \t\r\n":
            i += 1
        if text[i] != ",":
            break
        i += 1
    return fields


class WireRecord(dict):
    """Request-local wire spans; never placed in the mailbox/association cache."""
    def __init__(self, data, wire):
        super().__init__(data)
        self.wire = wire


# @beacon[
#   id=opc-pane@tool_backend_json,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Inspector-only fixed-service bounded GET; retain validated message wire spans for exact snapshots and sizes without redirects or browser URLs.,
# ]
def tool_backend_json(path):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    try:
        req = urllib.request.Request(OPENCODE_BASE + path, method="GET", headers={
            "Authorization": auth_header(), "Accept": "application/json",
        })
        # Do not follow redirects (including same-origin ones): the read must be
        # exactly this service's selected session/message, never another URL.
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=10) as resp:
            length = resp.headers.get("Content-Length")
            if length is not None and int(length) > TOOL_UPSTREAM_LIMIT:
                raise ToolError(413, "OpenCode selected record exceeds the 16 MiB read bound")
            raw = resp.read(TOOL_UPSTREAM_LIMIT + 1)
            if len(raw) > TOOL_UPSTREAM_LIMIT:
                raise ToolError(413, "OpenCode selected record exceeds the 16 MiB read bound")
            try:
                envelope = strict_json(raw)
            except (ValueError, UnicodeError, RecursionError) as e:
                raise ToolError(409, "unsupported OpenCode record JSON") from e
            if not isinstance(envelope, dict) or not isinstance(envelope.get("data"), dict):
                raise ToolError(409, "unsupported OpenCode record envelope (expected data object)")
            if "/message/" in path:
                text = raw.decode("utf-8-sig")
                return WireRecord(envelope["data"], wire_members(text)["data"])
            return envelope["data"]
    except ToolError:
        raise
    except urllib.error.HTTPError as e:
        code = 404 if e.code == 404 else 409 if 300 <= e.code < 400 else 502
        e.close()
        raise ToolError(code, f"OpenCode selected record HTTP {e.code}") from e
    except Exception as e:
        # Do not reflect upstream bodies, URLs, credentials or raw exceptions.
        raise ToolError(502, "OpenCode selected record unavailable or unreadable") from e


# @beacon[
#   id=opc-pane@ToolMailbox,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=One held-call mailbox for CodeNomad and both pane viewers: reader-owned witnesses share click/close revisions; selected-record reads carry normalized diff beside exact raw text/part wire without retaining bodies.,
# ]
class ToolMailbox:
    def __init__(self):
        self.epoch = str(uuid.uuid4())
        self.revision = 0
        self.selection = None
        self.watermark = (0, None, 0)
        self.cleared_at = 0  # native click observed before Close must not arrive later and reopen
        self.lock = threading.Lock()
        self.read_lock = threading.Lock()  # at most one bounded record read at a time
        self.association_cache = None  # (revision, error-or-None), never history/bodies

    def snapshot(self):
        with self.lock:
            return {"epoch": self.epoch, "revision": self.revision,
                    "selection": copy.deepcopy(self.selection)}

    def accept(self, d):
        fields = {"origin", "instanceId", "sessionId", "messageId", "partId", "selectorId",
                  "sequence", "observedAt", "toolName", "sessionTitle", "workspaceName",
                  "association", "sourceError"}
        if not isinstance(d, dict) or set(d) - fields:
            raise ToolError(400, "invalid tool selection object or fields")
        if d.get("origin") not in CODENOMAD_ORIGINS:
            raise ToolError(400, "invalid selection origin")
        for key in ("instanceId", "sessionId", "messageId", "partId", "selectorId"):
            if not safe_segment(d.get(key)) or (key == "sessionId" and
                                                (not d[key].startswith("ses_") or len(d[key]) <= 4)):
                raise ToolError(400, "invalid " + key)
        seq, observed, selector = d.get("sequence"), d.get("observedAt"), d["selectorId"]
        if (type(seq) is not int or not 1 <= seq <= 2**53 - 1 or type(observed) is not int or
                not 0 < observed <= (time.time() + 5) * 1000):
            raise ToolError(400, "invalid tool selection observation")
        for key, limit in (("toolName", 256), ("sessionTitle", 4096),
                           ("workspaceName", 4096), ("sourceError", 4096)):
            if key in d and d[key] is not None and (not isinstance(d[key], str) or len(d[key]) > limit):
                raise ToolError(400, "invalid " + key)
            if key in ("toolName", "sourceError") and key in d and d[key] == "":
                raise ToolError(400, "invalid " + key)
        witness = d.get("association")
        if witness is not None:
            if (not isinstance(witness, dict) or set(witness) != {
                    "sessionCreated", "directory", "messageCreated", "toolName", "callId"} or
                    any(type(witness.get(k)) is not int or not 0 < witness[k] <= 2**53 - 1
                        for k in ("sessionCreated", "messageCreated")) or
                    not isinstance(witness.get("directory"), str) or not 0 < len(witness["directory"]) <= 4096 or
                    not isinstance(witness.get("toolName"), str) or not 0 < len(witness["toolName"]) <= 256 or
                    (witness.get("callId") is not None and not safe_segment(witness["callId"]))):
                raise ToolError(400, "invalid local association witness")
        try:
            serialized = json.dumps(d, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (ValueError, UnicodeError, RecursionError) as e:
            raise ToolError(400, "invalid selection JSON text") from e
        if len(serialized) > TOOL_SELECTION_LIMIT:
            raise ToolError(413, "tool selection exceeds 32 KiB")
        with self.lock:
            old_time, old_selector, old_seq = self.watermark
            if observed < old_time or (observed == old_time and (selector != old_selector or seq <= old_seq)):
                raise ToolError(409, "stale tool selection observation")
            self.watermark = (observed, selector, seq)
            self.selection = copy.deepcopy(d)
            self.revision += 1  # every deliberate click, including the same identity
            self.association_cache = None

    def _check(self, epoch, revision):
        if epoch != self.epoch or type(revision) is not int or revision != self.revision:
            raise ToolError(409, "stale inspector epoch/revision")

    def _claude_witness(self, reader, call_ref, file_epoch):
        """Reader-owned opens/hash/path validation; metadata only survives this call.

        Caller holds facade.history_lock, or reader.lock for a plain ClaudeReader.
        Do not reconstruct native records or retain bodies here: callRef is the
        reader's originating page/path/record/block witness.
        """
        if isinstance(reader, ClaudeFacade):
            witness = reader.witness(call_ref, file_epoch)
            if witness is not None:
                return witness
            reader = reader.history
        identity, uid, number, callid = reader._get(call_ref, "call")
        sid, path, scope, leaf, epoch = identity
        index = reader._index(sid, path)
        if epoch != file_epoch or epoch != index.epoch:
            raise ReaderError(409, "stale-epoch", "call witness changed; reselect")
        selected, _ = reader._path(index, scope, reader._ref("leaf", identity))
        if index.status not in ("complete", "incomplete-tail"):
            raise ReaderError(409, "indexing", "call validation requires complete index")
        matches = [(r, c) for r in selected for c in r.calls
                   if (r.uuid, c["block"], c["id"]) == (uid, number, callid)]
        if len(matches) != 1:
            raise ReaderError(409, "ambiguous", "call witness unavailable")
        record, call = matches[0]
        reader._read(index, record)  # exact source record/hash revalidated by ONE reader
        reader._stable(index)
        config = reader.stores[sid]
        witness = {"storeRef": config["ref"], "sessionRef": reader._ref("session", (sid, path)),
                   "scopeRef": reader._scope_ref(index, scope), "leafRef": reader._ref("leaf", identity),
                   "recordRef": reader._ref("record", (sid, path, scope, epoch, uid, record.offset)),
                   "sessionUuid": index.session, "scope": scope, "leafUuid": leaf,
                   "recordUuid": uid, "recordHash": record.hash, "blockIndex": number,
                   "callId": callid, "callRef": call_ref, "fileEpoch": epoch}
        return {"schemaVersion": 1, "backend": "claude", "identity": witness,
                "callRef": call_ref, "fileEpoch": epoch, "toolName": call["name"],
                "sessionTitle": index.title or index.session,
                "workspaceName": next(iter(index.cwds)) if len(index.cwds) == 1 else "unknown/mixed",
                "source": "native" if config.get("native") else "windows-history"}

    # @beacon[
    #   id=opc-pane@accept_claude,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Deliberate native Inspect validates the originating reader witness on the history lane only before committing into the shared mailbox; Close or replacement during validation wins.,
    # ]
    def accept_claude(self, d, reader):
        fields = {"schemaVersion", "backend", "callRef", "fileEpoch", "selectorId", "sequence", "observedAt"}
        if (not isinstance(d, dict) or set(d) != fields or type(d.get("schemaVersion")) is not int or
                d["schemaVersion"] != 1 or d.get("backend") != "claude" or
                any(not safe_segment(d.get(k)) for k in ("callRef", "fileEpoch", "selectorId"))):
            raise ReaderError(400, "schema", "invalid native Inspect object or fields")
        seq, observed, selector = d["sequence"], d["observedAt"], d["selectorId"]
        if (type(seq) is not int or not 1 <= seq <= 2**53 - 1 or type(observed) is not int or
                not 0 < observed <= (time.time() + 5) * 1000):
            raise ReaderError(400, "schema", "invalid native Inspect observation")
        with self.lock:
            epoch, revision = self.epoch, self.revision
        # Never hold the mailbox lock over reader work. Close/new clicks remain
        # responsive; the captured revision prevents an old validation reopening it.
        with getattr(reader, "history_lock", reader.lock):
            selected = self._claude_witness(reader, d["callRef"], d["fileEpoch"])
            selected.update(selectorId=selector, sequence=seq, observedAt=observed)
            with self.lock:
                self._check(epoch, revision)
                if observed <= self.cleared_at:
                    raise ReaderError(409, "stale", "native Inspect was observed before Close; click again")
                old_time, old_selector, old_seq = self.watermark
                if observed < old_time or (observed == old_time and (selector != old_selector or seq <= old_seq)):
                    raise ReaderError(409, "stale", "stale native Inspect observation")
                self.watermark = (observed, selector, seq)
                self.selection = selected
                self.revision += 1
                self.association_cache = None
                return {"epoch": self.epoch, "revision": self.revision, "selection": copy.deepcopy(selected)}

    # @beacon[
    #   id=opc-pane@ToolMailbox.accept_opencode,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Pane OpenCode Inspect revalidates server-owned session/message/tool facts outside the mailbox lock; shared Close, revision and deliberate-click watermark win over late validation.,
    # ]
    def accept_opencode(self, d, reader):
        fields = {"schemaVersion", "backend", "id", "messageId", "partIndex", "callRef", "fileEpoch",
                  "selectorId", "sequence", "observedAt"}
        from opencode_programs import SESSION_ID
        if (not isinstance(d, dict) or set(d) != fields or type(d.get("schemaVersion")) is not int or
                d["schemaVersion"] != 1 or d.get("backend") != "opencode" or
                not isinstance(d.get("id"), str) or SESSION_ID.fullmatch(d["id"]) is None or
                any(not safe_ref(d.get(k)) for k in ("messageId", "callRef", "fileEpoch", "selectorId")) or
                type(d.get("partIndex")) is not int or not 0 <= d["partIndex"] <= 2**53 - 1):
            raise ReaderError(400, "schema", "invalid OpenCode Inspect object or fields")
        seq, observed, selector = d["sequence"], d["observedAt"], d["selectorId"]
        if (type(seq) is not int or not 1 <= seq <= 2**53 - 1 or type(observed) is not int or
                not 0 < observed <= min(2**53 - 1, (time.time() + 5) * 1000)):
            raise ReaderError(400, "schema", "invalid OpenCode Inspect observation")
        with self.lock:
            epoch, revision = self.epoch, self.revision
        selected = reader.witness(**{k: d[k] for k in ("id", "messageId", "partIndex", "callRef", "fileEpoch")})
        selected.update(selectorId=selector, sequence=seq, observedAt=observed)
        with self.lock:
            self._check(epoch, revision)
            if observed <= self.cleared_at:
                raise ReaderError(409, "stale-epoch", "OpenCode Inspect was observed before Close; click again")
            old_time, old_selector, old_seq = self.watermark
            if observed < old_time or (observed == old_time and (selector != old_selector or seq <= old_seq)):
                raise ReaderError(409, "stale-epoch", "stale OpenCode Inspect observation")
            self.watermark = (observed, selector, seq)
            self.selection = copy.deepcopy(selected)
            self.revision += 1
            self.association_cache = None
            return {"epoch": self.epoch, "revision": self.revision, "selection": copy.deepcopy(selected)}

    def clear(self, epoch, revision):
        with self.lock:
            self._check(epoch, revision)
            self.selection = None
            self.revision += 1
            self.cleared_at = max(self.cleared_at, int(time.time() * 1000))
            self.association_cache = None
            # Keep the ordering watermark: an old delayed click cannot reopen.
            return {"epoch": self.epoch, "revision": self.revision, "selection": None}

    def read_record(self, epoch, revision, request=None, claude_reader=None):
        request = request or tool_backend_json

        def current():
            with self.lock:
                self._check(epoch, revision)

        # Incoming deliberate clicks and Close never wait for a network read.
        with self.read_lock:
            with self.lock:
                self._check(epoch, revision)
                selected = copy.deepcopy(self.selection)
                cached = self.association_cache
            if selected is None:
                raise ToolError(404, "no selected tool call")
            try:
                if selected.get("backend") == "claude":
                    reader = claude_reader if claude_reader is not None else _claude_reader
                    with getattr(reader, "history_lock", reader.lock):
                        native = reader.snapshot(selected["callRef"], selected["fileEpoch"])
                        current()
                        witness = self._claude_witness(reader, selected["callRef"], selected["fileEpoch"])
                        if witness["identity"] != selected["identity"]:
                            raise ReaderError(409, "stale", "selected native call identity changed")
                        current()
                        provenance = (native.get("provenance")
                                      if selected.get("source") == "host" and native.get("provenance") in ("host-durable-feed", "host-agy-stored")
                                      else "host-durable-feed" if selected.get("source") == "host" else "recorded-jsonl")
                        return envelope(epoch=epoch, revision=revision, selection=selected,
                                        identity=selected["identity"], snapshot=native, status=native["status"],
                                        provenance=provenance, fetchedAt=int(time.time() * 1000))
                if selected.get("sourceError"):
                    raise ToolError(409, "CodeNomad source association failed: " + selected["sourceError"])
                witness = selected.get("association")
                if not witness:
                    raise ToolError(409, "local backend association witness unavailable; select the call again")
                path = "/api/session/" + quote(selected["sessionId"], safe="")
                if cached is None or cached[0] != revision:
                    error = None
                    try:
                        session = request(path)
                        current()
                        if (not isinstance(session, dict) or session.get("id") != selected["sessionId"] or
                                not isinstance(session.get("time"), dict) or
                                type(session["time"].get("created")) is not int or
                                session["time"]["created"] != witness["sessionCreated"] or
                                not isinstance(session.get("location"), dict) or
                                session["location"].get("directory") != witness["directory"]):
                            raise ToolError(409, "local backend session association mismatch")
                    except ToolError as e:
                        error = (e.code, str(e))
                    with self.lock:
                        self._check(epoch, revision)
                        # Cache established association/permanent mismatch, not a
                        # transient outage: Refresh/backoff must recover offline reads.
                        if error is None or error[0] != 502:
                            self.association_cache = (revision, error)
                    if error:
                        raise ToolError(*error)
                elif cached[1]:
                    raise ToolError(*cached[1])
                current()
                message = request(path + "/message/" + quote(selected["messageId"], safe=""))
                current()
                if (not isinstance(message, dict) or message.get("id") != selected["messageId"] or
                        ("sessionID" in message and message["sessionID"] != selected["sessionId"]) or
                        not isinstance(message.get("time"), dict) or
                        type(message["time"].get("created")) is not int or
                        message["time"].get("created") != witness["messageCreated"] or
                        not isinstance(message.get("content"), list)):
                    raise ToolError(409, "local backend message association mismatch or unsupported record")
                matches = [p for p in message["content"] if isinstance(p, dict) and p.get("id") == selected["partId"]]
                if not matches:
                    raise ToolError(404, "selected tool part missing")
                if len(matches) != 1 or matches[0].get("type") != "tool":
                    raise ToolError(409, "selected part is ambiguous or not a tool")
                part = matches[0]
                if (part.get("name") != witness["toolName"] or part.get("callID") != witness["callId"] or
                        (selected.get("toolName") is not None and part.get("name") != selected["toolName"])):
                    raise ToolError(409, "local backend tool association mismatch")
                try:
                    # Keep the original validated part span. Python float/string
                    # reserialization would make row sizes disagree with raw Copy.
                    part_wire = (wire_members(wire_members(message.wire)["content"])[message["content"].index(part)]
                                 if isinstance(message, WireRecord) else
                                 json.dumps(part, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
                    serialized = part_wire.encode("utf-8")
                except (ValueError, UnicodeError, RecursionError) as e:
                    raise ToolError(409, "unsupported selected tool part JSON") from e
                if len(serialized) > TOOL_PART_LIMIT:
                    raise ToolError(413, "selected tool part exceeds 8 MiB; not cropped")
                result = {"epoch": epoch, "revision": revision, "selection": selected, "part": part,
                          "diff": opencode_diff(part.get("name"), part.get("state")),
                          "messageCompleted": bool(message["time"].get("completed")),
                          "fetchedAt": int(time.time() * 1000)}
                current()
                return WireRecord(result, part_wire)
            except (ToolError, ReaderError):
                current()  # stale takes precedence even over an in-flight error
                raise
            except (OSError, UnicodeError):
                current()
                if selected.get("backend") == "claude":
                    raise ReaderError(502, "read-failure", "transient native snapshot read failure")
                raise ToolError(502, "local backend read failure")
            except Exception as e:
                current()
                raise ToolError(409, "unsupported local backend record") from e


_tools = ToolMailbox()


class SendError(Exception):
    pass


def active_report():
    with _lock:
        out = dict(_active)
    out["age_s"] = round(time.time() - out["ts"], 1) if out["ts"] else None
    return out


def accept_report(d):
    """Memory-only relay. Heartbeats do not change the selection revision."""
    global _observation
    if not isinstance(d, dict):
        raise ValueError("report must be an object")
    sid, title, thinking = d.get("sessionId"), d.get("title"), d.get("thinking")
    if sid is not None and (not isinstance(sid, str) or not sid.startswith("ses_") or len(sid) > 128):
        raise ValueError("invalid sessionId")
    if title is not None and (not isinstance(title, str) or len(title) > 4096):
        raise ValueError("invalid title")
    if thinking is not None:
        if not isinstance(thinking, dict) or "variant" not in thinking or any(
            not isinstance(thinking.get(k), str) or not thinking[k] or len(thinking[k]) > 256
            for k in ("providerID", "id")
        ) or (thinking["variant"] is not None and (
            not isinstance(thinking["variant"], str) or not thinking["variant"] or len(thinking["variant"]) > 128
        )):
            raise ValueError("invalid thinking selection (null variant means explicit Default)")
        thinking = {k: thinking[k] for k in ("providerID", "id", "variant")}
    wid, seq, observed = d.get("watcherId"), d.get("sequence"), d.get("observedAt")
    modern = wid is not None
    if modern and (not isinstance(wid, str) or not wid or len(wid) > 128 or
                   type(seq) is not int or seq < 1 or type(observed) is not int or
                   observed <= 0 or observed > (time.time() + 5) * 1000):
        raise ValueError("invalid watcher observation")
    with _lock:
        if modern:
            old_time, old_wid, old_seq = _observation
            if observed < old_time or (observed == old_time and (wid != old_wid or seq <= old_seq)):
                return False
            _observation = (observed, wid, seq)
        elif _observation[0]:
            return False  # an old extension cannot overwrite an ordered selection
        else:
            thinking = None  # legacy session-only reports never carry a level
        # If the visible pane disappears, retain the last-known target as stale,
        # but immediately invalidate its selection (not an implicit Default).
        selection = thinking if sid else None
        new_sid = sid or _active["sessionId"]
        if (_active["sessionId"], _active["thinking"], _active["watcherId"]) != (new_sid, selection, wid) or (not sid and _active["ts"]):
            _active["revision"] += 1
        _active.update(sessionId=new_sid, title=title if sid else _active["title"], thinking=selection,
                       watcherId=wid, ts=min(time.time(), observed / 1000) if modern and sid else time.time() if sid else 0)
    return True


def opencode_json(method, path, body=None):
    headers = {"Authorization": auth_header(), "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(OPENCODE_BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
            obj = json.loads(raw) if raw else None
            return obj.get("data") if isinstance(obj, dict) and "data" in obj else obj
    except urllib.error.HTTPError as e:
        raise SendError(f"OpenCode {method} {path}: HTTP {e.code}") from e
    except Exception as e:
        raise SendError(f"OpenCode unreachable or invalid response: {e}") from e


def model_identity(model):
    return (model.get("providerID"), model.get("id")) if isinstance(model, dict) else (None, None)


# @beacon[
#   id=opc-pane@send_prompt,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Validated Send bridge: fresh same-session/model watcher selection, catalog validation, awaited native switch and race rechecks before text prompt; queued/manual sends never switch.,
# ]
def send_prompt(d, request=opencode_json):
    if not isinstance(d, dict) or not isinstance(d.get("text"), str) or not d["text"].strip():
        raise SendError("nothing to send")
    sid = d.get("sessionId")
    if not isinstance(sid, str) or not sid.startswith("ses_") or len(sid) > 128:
        raise SendError("invalid sessionId")
    mode = d.get("targetMode")
    if mode not in ("follow", "manual") or d.get("delivery") not in (None, "queue"):
        raise SendError("invalid Send mode")
    path = "/api/session/" + quote(sid, safe="")

    def check_report():
        report = active_report()
        if mode == "follow" and (report["sessionId"] != sid or report["revision"] != d.get("watcherRevision")):
            raise SendError("CodeNomad target/selection changed; check the target and Send again")
        return report

    with _send_lock:
        report = check_report()
        queued = d.get("delivery") == "queue"
        thinking = report.get("thinking")
        fresh = report["age_s"] is not None and 0 <= report["age_s"] < FRESH_SECONDS
        applicable = mode == "follow" and fresh and thinking is not None and not queued
        note = "thinking unchanged (" + ("queued: selector not applied" if queued else
                 "manual target" if mode == "manual" else "watcher stale/unavailable" if not fresh else "selector unavailable") + ")"
        if applicable:
            current = request("GET", path)
            model = current.get("model") if isinstance(current, dict) else None
            if model_identity(model) != model_identity(thinking):
                raise SendError("CodeNomad selector model differs from the session; wait for it to settle and Send again")
            # Same native catalog that CodeNomad uses. Do not accept arbitrary strings,
            # scraped assistant labels, or a cached catalog from another model.
            directory = current.get("location", {}).get("directory")
            catalog_path = "/api/model" + ("?" + urlencode({"location[directory]": directory}) if directory else "")
            catalog = request("GET", catalog_path)
            matches = [m for m in catalog if model_identity(m) == model_identity(model)] if isinstance(catalog, list) else []
            if len(matches) != 1 or not isinstance(matches[0].get("variants"), list):
                raise SendError("cannot validate thinking selection against the model catalog")
            variant = thinking["variant"]
            if variant is not None and variant not in [v.get("id") for v in matches[0]["variants"] if isinstance(v, dict)]:
                raise SendError("thinking selection is not supported by the current model")
            desired = {"providerID": model["providerID"], "id": model["id"]}
            if variant is not None:
                desired["variant"] = variant

            def recheck(expected):
                latest = check_report()
                if latest["age_s"] is None or not 0 <= latest["age_s"] < FRESH_SECONDS:
                    raise SendError("thinking report expired; Send again after the watcher refreshes")
                session = request("GET", path)
                if not isinstance(session, dict) or session.get("model") != expected or session.get("location") != current.get("location"):
                    raise SendError("session model changed during Send; check it and Send again")
                active = request("GET", "/api/session/active")
                if not isinstance(active, dict):
                    raise SendError("cannot check whether the session is busy")
                if sid in active:
                    raise SendError("session became busy; Send again and confirm queue (thinking will not change)")
                latest = check_report()
                if latest["age_s"] is None or not 0 <= latest["age_s"] < FRESH_SECONDS:
                    raise SendError("thinking report expired; Send again after the watcher refreshes")

            recheck(model)
            if model != desired:
                try:
                    request("POST", path + "/model", {"model": desired})
                except Exception as e:
                    raise SendError(f"thinking switch failed; prompt NOT sent: {e}") from e
            recheck(desired)  # confirm acknowledged level; never prompt after a failed/no-op switch
            note = "thinking " + (variant if variant is not None else "Default")
        check_report()
        body = {"text": d["text"]}
        if queued:
            body.update(delivery="queue", resume=False)  # match CodeNomad; no level change during generation
        result = request("POST", path + "/prompt", body)
        return {"data": result, "thinking": note}


def _reaping_status(server_obj, facade):
    """Project Room's close lists to browser counts beside existing resident and watch facts.

    An unreadable Room remains unavailable and non-green, never an invented clean close census.
    """
    snapshot = getattr(getattr(facade, "claude_list", None), "snapshot", None) if isinstance(facade, ClaudeFacade) else None
    health = snapshot.health if snapshot is not None and isinstance(snapshot.health, dict) else {}
    lifecycle = health.get("lifecycle") if isinstance(health.get("lifecycle"), dict) else None
    reader = getattr(server_obj, "reaping_reader", _reaping_reader)
    queue = None
    if callable(reader):
        try:
            got = reader()
            if isinstance(got, dict):
                queue = got
        except Exception:  # noqa: BLE001
            queue = None
    room_health = {}
    try:
        room_reader = getattr(server_obj, "reaping_health_reader", None)
        if callable(room_reader):
            room_health = room_reader()
        elif _reaping_reader is not None:
            room_health = thaw(get_hub().health_snapshot(max_age=5.0)["health"])
    except Exception:  # noqa: BLE001 — unreadable evidence stays visibly unavailable
        pass
    import oc_managers
    return oc_managers.reaping_health({"reaping": queue or {}}, health=health, room_health=room_health)


def _card_flags_for_row(snapshot, eid):
    """Project cardPhase, closedResumable, gone strictly from card/1 via session_card (no shadow phase)."""
    if snapshot is None or not isinstance(eid, str) or not eid:
        return None
    card = snapshot.cards.get(eid)
    if not isinstance(card, dict) or card.get("format") != session_card.FORMAT:
        rec = snapshot.records.get(eid)
        cand = rec.get("card1") if isinstance(rec, dict) else None
        card = cand if isinstance(cand, dict) and cand.get("format") == session_card.FORMAT else None
    if card is None or "not_found" in (card.get("unknown") or ()):
        return None
    phase = session_card.phase(card)
    send_gate = session_card.may_send(card)
    gone = phase == "gone"
    return {
        "cardPhase": phase,
        "closedResumable": (not gone) and (send_gate.get("resume") is True),
        "gone": gone,
    }


def _project_card_state(facade, sid, card, base=None):
    """Project one card/1 into browser-ready phase/authority/lifecycle fields via session_card only (no shadow phase)."""
    if not isinstance(card, dict):
        return None
    phase = session_card.phase(card)
    reasons = list(session_card.phase_reasons(card))
    send_gate = session_card.may_send(card)
    gone = phase == "gone"
    closed_resumable = (not gone) and (send_gate.get("resume") is True)
    turn = card.get("turn") if isinstance(card.get("turn"), dict) else {}
    turn_in_progress = turn.get("state") == "in_progress"
    runtime = card.get("runtime")
    backend = "antigravity" if runtime == "neon" else "claude" if runtime == "claude" else "opencode"
    out = {
        "id": sid,
        "backend": backend,
        "phase": phase,
        "reasons": reasons,
        "gone": gone,
        "closedResumable": closed_resumable,
        "turnInProgress": turn_in_progress,
        "maySend": bool(send_gate.get("ok")),
        "mayResume": bool(send_gate.get("resume")),
        "sendCode": send_gate.get("code"),
        "generation": card.get("generation") if type(card.get("generation")) is int else None,
    }
    if backend in ("claude", "antigravity") and isinstance(facade, ClaudeFacade):
        record = _card_to_record(card, base=base)
        if isinstance(record, dict):
            out["state"] = record.get("state", "unknown")
            out["liveState"] = facade._live_state(record)
            out["lifecycle"] = facade._lifecycle_word(record)
            out["capabilities"] = facade._capabilities(record)
            out["archived"] = bool(facade._terminal(record))
            out["role"] = record.get("role", "unknown")
            out["openIncidents"] = facade._open_incidents(record) if backend == "claude" else []
    return out


_NEON_EID_RE = re.compile(r"agy-[0-9A-Za-z][0-9A-Za-z-]{0,63}")
_NEON_QUIET_REASON_RE = re.compile(r"(?:proc_hidepid:hidepid=[A-Za-z0-9_.-]{1,24}|[A-Za-z0-9_:,.-]{1,80})")
_NEON_ROLE_LABELS = {
    "inbox": "inbox",
    "desk": "Desk",
    "allocator": "allocator",
    "engine": "engine",
    "wallclock_optimizer": "wall-clock once-over",
    "wall_clock_optimizer": "wall-clock once-over",
    "wallclock_once_over": "wall-clock once-over",
    "optimizer": "optimizer",
    "manager": "Manager",
    "conductor": "Conductor",
}
_NEON_ROW_LABELS = (
    ("MGR_TOOL.inbox", "inbox"),
    ("MGR_TOOL.allocator", "allocator"),
    ("ANALYST.wallclock", "wall-clock once-over"),
)
_NEON_CLASS_LABELS = {
    "manager": "Manager",
    "conductor": "Conductor",
    "standing": "standing session",
    "base": "warm base",
}


def _neon_live_from_health(health) -> dict:
    """Index ``health.lifecycle.neon.live`` by execution_id (optional display/membership metadata only)."""
    live = (((health or {}).get("lifecycle") or {}).get("neon") or {}).get("live") if isinstance(health, dict) else None
    if not isinstance(live, list):
        return {}
    return {
        row["execution_id"]: row
        for row in live
        if isinstance(row, dict) and isinstance(row.get("execution_id"), str) and row["execution_id"]
    }


def _neon_program_core(card) -> str | None:
    """Extract a 6-character program core from a host card or embedded card/1 identity."""
    if not isinstance(card, dict):
        return None
    labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
    card1 = card.get("card1") if isinstance(card.get("card1"), dict) else {}
    identity = card1.get("identity") if isinstance(card1.get("identity"), dict) else {}
    for value in (card.get("program"), labels.get("program"), labels.get("program_core"), identity.get("program")):
        if isinstance(value, str):
            match = re.fullmatch(r"\s*(?:\[ap:)?([A-Za-z0-9]{6})\]?\s*", value)
            if match:
                return match.group(1).upper()
    return None


def _neon_session_name(card, live_row, program_cards) -> tuple[str | None, str]:
    """Derive ``(program, label)`` from typed host facts and local program cards; never guess from titles."""
    cls = None
    if isinstance(card, dict):
        core = _neon_program_core(card)
        if core:
            saved = None
            if program_cards is not None:
                try:
                    saved = get_hub().program_card(core)
                except (OSError, ValueError):
                    saved = None
            title = saved.get("title") if isinstance(saved, dict) and isinstance(saved.get("title"), str) else None
            prog_title = card.get("program_title") if isinstance(card.get("program_title"), str) else None
            return f"[ap:{core}]", title or prog_title or "program title unavailable"
        labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
        for value in (labels.get("standing_role"), labels.get("session_role"), labels.get("seat_role"),
                      labels.get("memory_role"), labels.get("kind"), card.get("role")):
            key = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
            if key in _NEON_ROLE_LABELS:
                return None, _NEON_ROLE_LABELS[key]
        for row_name, label in _NEON_ROW_LABELS:
            if labels.get("row") == row_name:
                return None, label
        card1 = card.get("card1") if isinstance(card.get("card1"), dict) else {}
        if isinstance(card1.get("class"), str):
            cls = card1["class"]
    if cls is None and isinstance(live_row, dict) and isinstance(live_row.get("class"), str):
        cls = live_row["class"]
    if cls in _NEON_CLASS_LABELS:
        return None, _NEON_CLASS_LABELS[cls]
    return None, "quick session"


def _neon_quiet_read_at(quiet: dict, clock=time.time) -> int:
    """Observation completion time in epoch milliseconds from ``neon_switch quiet --json``."""
    obs = quiet.get("observed_at")
    end_ts = obs.get("end") if isinstance(obs, dict) else None
    if type(end_ts) in (int, float) and math.isfinite(end_ts) and end_ts > 0:
        return int(end_ts * 1000)
    return int(clock() * 1000)


def _neon_host_enrichment(eids, *, source=None, enricher=None, facade=None):
    """Read optional ``health.lifecycle.neon.live`` and keyed host cards for live execution ids.

    Never decides process counts or sign-in safety: any host failure degrades to ``namingError``.
    """
    if not eids:
        return {}, {}, None, {}
    if source == "local":
        return {}, {}, "Host names unavailable", {}
    if callable(enricher):
        return enricher(eids)
    if facade is None:
        return {}, {}, None, {}
    snapshot = getattr(getattr(facade, "claude_list", None), "snapshot", None)
    snap_health = snapshot.health if snapshot is not None and isinstance(snapshot.health, dict) else None
    snap_records = snapshot.records if snapshot is not None and isinstance(snapshot.records, dict) else {}
    live_by_eid = _neon_live_from_health(snap_health)
    cards_by_eid = {}
    host_error = None
    per_eid_errors = {}
    if snap_health is None and hasattr(facade, "_inventory_call"):
        try:
            live_by_eid = _neon_live_from_health(facade._inventory_call("health"))
        except Exception as exc:  # noqa: BLE001 — optional host enrichment never hides a completed count
            host_error = f"Host names unavailable ({type(exc).__name__})"
    for eid in eids:
        snap_rec = snap_records.get(eid)
        if isinstance(snap_rec, dict):
            cards_by_eid[eid] = snap_rec
            continue
        if host_error is None and hasattr(facade, "_inventory_call"):
            try:
                answer = facade._inventory_call("antigravity", operation="select", by="execution_id", value=eid)
                rows = answer.get("rows") if isinstance(answer, dict) else None
                cards_by_eid[eid] = next(
                    (normalize_agy_record(r) for r in (rows or ())
                     if isinstance(r, dict) and r.get("execution_id") == eid),
                    None,
                )
            except Exception as exc:  # noqa: BLE001 — naming failure never hides a live process
                per_eid_errors[eid] = f"Session name unavailable ({type(exc).__name__})"
    return live_by_eid, cards_by_eid, host_error, per_eid_errors


def _neon_sessions_from_quiet(code, out, *, enricher=None, facade=None, program_cards=None, clock=time.time) -> dict:
    """Project ``oc.sh neon_switch quiet --json`` into the App UI's ``GET /api/neon/sessions`` schema."""
    try:
        quiet = json.loads(out)
    except (ValueError, TypeError):
        quiet = None
    if not isinstance(quiet, dict):
        raise ToolError(502, "Neon session count unavailable: the quiet reading did not return a complete reading")
    if quiet.get("ok") is False:
        err = quiet.get("error")
        if isinstance(err, str) and err:
            raise ToolError(502, err)
        if isinstance(err, dict) and isinstance(err.get("message"), str) and err["message"]:
            raise ToolError(502, err["message"])
        raise ToolError(502, "Neon session count unavailable: the quiet reading failed")

    verdict = quiet.get("verdict")
    is_quiet = quiet.get("quiet")
    complete = quiet.get("complete")
    processes = quiet.get("processes")
    holders = quiet.get("token_holders")
    comm_errors = quiet.get("comm_errors")
    host_fd_unread = quiet.get("host_fd_unread", 0)
    login_file = quiet.get("login_file")
    login_changed = login_file.get("changed_during_scan") if isinstance(login_file, dict) else None
    login_stat_failed = isinstance(login_file, dict) and login_file.get("exists") is None

    if (type(complete) is not bool or not isinstance(processes, list)
            or (holders is not None and not isinstance(holders, list))
            or (comm_errors is not None and not isinstance(comm_errors, list))
            or type(host_fd_unread) is not int or host_fd_unread < 0):
        raise ToolError(502, "Neon session count unavailable: the quiet reading did not return a complete reading")
    holders = holders or []
    comm_errors = comm_errors or []

    if verdict == "yes":
        if (code != 0 or is_quiet is not True or complete is not True
                or processes or holders or comm_errors or login_changed is True):
            raise ToolError(502, "Neon session count unavailable: the quiet reading was inconsistent")
        return {
            "schemaVersion": 1,
            "ok": True,
            "count": 0,
            "sessionCount": 0,
            "readAt": _neon_quiet_read_at(quiet, clock),
            "sessions": [],
        }

    if verdict == "unknown":
        reason = quiet.get("reason")
        if isinstance(reason, str) and _NEON_QUIET_REASON_RE.fullmatch(reason):
            raise ToolError(502, f"Neon session count unavailable: machine quiet reading incomplete ({reason})")
        raise ToolError(502, "Neon session count unavailable: machine quiet reading incomplete")

    if verdict != "no" or code != 1 or is_quiet is not False:
        raise ToolError(502, "Neon session count unavailable: the quiet reading did not return a complete reading")
    if comm_errors:
        raise ToolError(502, "Neon session count unavailable: machine process scan incomplete (comm_unreadable)")
    if not complete and host_fd_unread == 0 and not login_stat_failed:
        raise ToolError(502, "Neon session count unavailable: machine process scan incomplete")

    seen_pids = set()
    for row in processes:
        if (not isinstance(row, dict)
                or type(row.get("pid")) is not int or row["pid"] <= 0
                or row["pid"] in seen_pids
                or (row.get("session") is not None and not isinstance(row["session"], str))
                or (row.get("known") is not None and type(row["known"]) is not bool)):
            raise ToolError(502, "Neon session count unavailable: the quiet reading did not return a complete reading")
        seen_pids.add(row["pid"])

    if not processes:
        details = []
        if holders:
            holder_bits = []
            for holder in holders[:5]:
                if isinstance(holder, dict) and type(holder.get("pid")) is int and holder["pid"] > 0:
                    comm = holder.get("comm") if isinstance(holder.get("comm"), str) else ""
                    safe_comm = re.sub(r"[^A-Za-z0-9_.()/-]", "", comm)[:32]
                    holder_bits.append(f"PID {holder['pid']}" + (f" ({safe_comm})" if safe_comm else ""))
            suffix = f" ({', '.join(holder_bits)}{', ...' if len(holders) > 5 else ''})" if holder_bits else ""
            noun = "process" if len(holders) == 1 else "processes"
            details.append(f"Neon login file held open by {len(holders)} {noun}{suffix}")
        if login_changed is True:
            details.append("Neon login file changed during scan")
        if not details:
            raise ToolError(502, "Neon session count unavailable: the quiet reading was inconsistent")
        raise ToolError(502, "Not safe to sign in: " + "; ".join(details))

    normalized = []
    eids_to_enrich = []
    seen_eids = set()
    for row in processes:
        raw_session = row.get("session")
        eid = raw_session if isinstance(raw_session, str) and _NEON_EID_RE.fullmatch(raw_session) else None
        normalized.append((row, eid))
        if eid and row.get("known") is not False and eid not in seen_eids:
            seen_eids.add(eid)
            eids_to_enrich.append(eid)

    live_by_eid, cards_by_eid, host_error, per_eid_errors = _neon_host_enrichment(
        eids_to_enrich, source=quiet.get("source"), enricher=enricher, facade=facade,
    )

    sessions = []
    for row, eid in normalized:
        pid = row["pid"]
        known = row.get("known")
        live_row = live_by_eid.get(eid) if eid and known is not False else None
        card = cards_by_eid.get(eid) if eid and known is not False else None
        if eid is None:
            on_host_list = False
        elif type(known) is bool:
            on_host_list = known
        elif live_row is not None or card is not None:
            on_host_list = True
        elif host_error is None and eid not in per_eid_errors and (facade is not None or callable(enricher)):
            on_host_list = False
        else:
            on_host_list = None
        program, label = (
            _neon_session_name(card, live_row, program_cards)
            if eid and known is not False
            else (None, "quick session")
        )
        entry = {
            "pid": pid,
            "execution_id": eid,
            "program": program,
            "label": label,
            "onHostList": on_host_list,
        }
        naming_error = (per_eid_errors.get(eid) or host_error) if eid and known is not False else None
        if naming_error:
            entry["namingError"] = naming_error
        sessions.append(entry)

    session_count = len({row["execution_id"] or row["pid"] for row in sessions})
    return {
        "schemaVersion": 1,
        "ok": True,
        "count": len(sessions),
        "sessionCount": session_count,
        "readAt": _neon_quiet_read_at(quiet, clock),
        "sessions": sessions,
    }


# @beacon[
#   id=opc-pane@PaneHTTPServer,
#   slice_labels=opc-pane,opc-programs,opc-host-callers,
#   kind=ast,
#   comment=ThreadingHTTPServer subclass whose shutdown closes the attached ClaudeList condition before stopping serve_forever so every parked GET /api/cards request wakes at once and answers 503.,
# ]
class PaneHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that wakes parked /api/cards waiters immediately on shutdown (P3 W2.3)."""

    def shutdown(self):
        reader = getattr(self, "claude_reader", _claude_reader)
        claude_list = getattr(reader, "claude_list", None)
        if claude_list is not None:
            claude_list.close()
        super().shutdown()


# @beacon[
#   id=opc-pane@Handler,
#   slice_labels=opc-pane,
#   kind=ast,
    #   comment=Pane HTTP funnel shares the loopback/configured Serve origin decision across the desktop OpenCode proxy, Send and inspector plus conversation viewers, NEXUS View and local stores including independent program bookmarks and session notes; CodeNomad watcher origins stay local and service authentication stays server-side.,
# ]
class Handler(BaseHTTPRequestHandler):
    server_version = "transcription-pane/0.1"

    def log_message(self, fmt, *args):  # quiet: only errors reach the log
        pass

    def log_request(self, code="-", size="-"):  # send_response's hook, quiet: every reply's status for _route's timing
        self._reply_status = int(code) if isinstance(code, int) else None

    # ---- helpers
    # @beacon[
    #   id=opc-pane@Handler._send,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The one response writer keeps existing gzip negotiation and exact decoded bodies, and counts the body bytes it writes for _route's per-route timing. Only a timed View route adds its generated scalar X-View-Trace header; conversation event pages other types and the oc relay retain their existing response behavior.,
    # ]
    def _send(self, code: int, body: bytes, ctype: str = "application/json", cors: bool | str = False,
              cache_control: str = "no-store", headers: dict | None = None):
        gzipped = self._gzip_accepted(ctype, body)
        if gzipped:
            body = gzip.compress(body, compresslevel=6, mtime=0)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        if getattr(self, "_view_timing_trace", None):
            self.send_header("X-View-Trace", self._view_timing_trace)
        if cors:
            self.send_header("Access-Control-Allow-Origin", cors if isinstance(cors, str) else "*")
        vary = ", ".join(name for name, on in (("Origin", bool(cors) and isinstance(cors, str)), ("Accept-Encoding", gzipped)) if on)
        if vary:
            self.send_header("Vary", vary)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
            self._reply_bytes = (getattr(self, "_reply_bytes", None) or 0) + len(body)

    def _gzip_accepted(self, ctype: str, body: bytes) -> bool:
        """An ordinary pane JSON answer worth compressing, to a request whose Accept-Encoding takes gzip."""
        route = urlsplit(getattr(self, "path", "") or "").path
        if (len(body) < GZIP_MIN_BYTES or ctype.split(";")[0].strip().lower() != "application/json"
                or not route.startswith("/api/") or route.endswith("/events")):
            return False
        headers = getattr(self, "headers", None)
        for item in ((headers.get("Accept-Encoding") if headers is not None else None) or "").split(","):
            name, _, params = item.partition(";")
            if name.strip().lower() in ("gzip", "x-gzip"):
                q = re.search(r"\bq\s*=\s*([0-9.]+)", params)
                try:
                    return q is None or float(q.group(1)) > 0
                except ValueError:
                    return False
        return False

    # @beacon[
    #   id=opc-pane@Handler._json,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Serialize JSON and selected OpenCode tool envelopes with separate recorded diff and the final 16 MiB wire bound; escape lone surrogates only for OpenCode selections and forward operational state wire verbatim. Backup, Boom, Send and View HTTP failures share the typed error envelope while retaining existing status and receipt fields.,
    # ]
    def _json(self, code: int, obj, cors: bool | str = False, headers: dict | None = None):
        """Preserve selected OpenCode wire bodies and normalize the App's typed HTTP failures."""
        path = urlsplit(getattr(self, "path", "")).path
        if (path.startswith(("/api/glimpse/", "/api/backup/")) or
                path in ("/api/app/metadata", "/api/boom", "/api/send", "/api/claude/send", "/api/opencode/send")):
            obj = structured_http_error(code, obj)
        if isinstance(obj, WireRecord):
            # One part, not a duplicate escaped copy of its potentially large body.
            # Only the outer envelope is projected: a tool input key/string named
            # providerState is ordinary recorded input and remains byte-identical.
            fields = wire_members(obj.wire)
            part_wire = ("{" + ",".join(json.dumps(k) + ":" + v for k, v in fields.items()
                                         if k not in PROVIDER_FIELDS) + "}"
                         if PROVIDER_FIELDS.intersection(fields) else obj.wire)
            text = json.dumps({k: v for k, v in obj.items() if k != "part"}, ensure_ascii=False, separators=(",", ":"))
            text = text[:-1] + ',"part":' + part_wire + '}'
        else:
            text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        selected = obj.get("selection") if isinstance(obj, dict) else None
        opencode = isinstance(selected, dict) and selected.get("backend") == "opencode"
        body = text.encode("utf-8", "backslashreplace" if opencode else "strict")
        if isinstance(obj, WireRecord) and len(body) > TOOL_UPSTREAM_LIMIT:
            raise ToolError(413, "selected tool response exceeds 16 MiB; not cropped")
        self._send(code, body, cors=cors, headers=headers)

    def _mark_pending(self, error):
        """The one fail-closed answer before the mark import runs: 503 with Retry-After: 5."""
        return self._json(503, {'schemaVersion': 1, 'status': 'mark_migration_pending', 'error': str(error)},
                          headers={'Retry-After': '5'})

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _bounded_json(self, limit):
        length = self.headers.get("Content-Length", "")
        duplicate_lengths = hasattr(self.headers, "get_all") and len(self.headers.get_all("Content-Length", [])) != 1
        if self.headers.get("Transfer-Encoding") or duplicate_lengths or not re.fullmatch(r"[0-9]{1,10}", length):
            raise ToolError(400, "a bounded Content-Length JSON body is required")
        n = int(length)
        if limit is not None and n > limit:
            raise ToolError(413, "request body exceeds size bound")
        raw = self.rfile.read(n)
        if len(raw) != n:
            raise ToolError(400, "incomplete JSON body")
        try:
            return strict_json(raw)
        except (ValueError, UnicodeError, RecursionError) as e:
            raise ToolError(400, "invalid JSON body") from e

    # @beacon[
    #   id=opc-pane@Handler._tool_route,
    #   slice_labels=opc-pane,opc-codenomad-tools,
    #   kind=ast,
    #   comment=Inspector mailbox/read/clear use the shared loopback or configured Serve origin gate for every backend; the CodeNomad text/plain selection POST keeps its exact local-origin CORS ACK.,
    # ]
    def _tool_route(self, path, query):
        origin = self.headers.get("Origin")
        cors = False
        try:
            if path == "/api/tool-selection" and self.command == "POST":
                if origin not in CODENOMAD_ORIGINS:
                    raise ToolError(403, "exact CodeNomad origin required")
                cors = origin  # ACK/error only; never a mailbox or tool body
                if query or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "text/plain":
                    raise ToolError(403, "CodeNomad text/plain selection only")
                d = self._bounded_json(TOOL_SELECTION_LIMIT)
                if not isinstance(d, dict) or d.get("origin") != origin:
                    raise ToolError(400, "selection origin does not match request origin")
                _tools.accept(d)
                return self._json(200, {"ok": True}, cors=cors)
            self._claude_origin()
            if path == "/api/tool-selection" and self.command == "GET":
                if query:
                    raise ToolError(400, "unexpected selection query")
                return self._json(200, _tools.snapshot())
            if path == "/api/tool-selection/clear" and self.command == "POST":
                if query or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                    raise ToolError(403, "pane JSON clear only")
                d = self._bounded_json(TOOL_SELECTION_LIMIT)
                if not isinstance(d, dict) or set(d) != {"epoch", "revision"}:
                    raise ToolError(400, "clear requires epoch and revision only")
                return self._json(200, _tools.clear(d["epoch"], d["revision"]))
            if path == "/api/tool-record" and self.command == "GET":
                try:
                    q = parse_qs(query, strict_parsing=True, keep_blank_values=True)
                    if (set(q) != {"epoch", "revision"} or any(len(v) != 1 for v in q.values()) or
                            not safe_segment(q["epoch"][0]) or not re.fullmatch(r"[0-9]{1,16}", q["revision"][0])):
                        raise ValueError("invalid query")
                    revision = int(q["revision"][0])
                except ValueError as e:
                    raise ToolError(400, "tool-record requires one epoch and revision") from e
                result = _tools.read_record(q["epoch"][0], revision,
                                           claude_reader=getattr(self.server, "claude_reader", _claude_reader))
                if result.get("backend") == "claude":
                    self._claude_origin()
                    body = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    if len(body) > TOOL_UPSTREAM_LIMIT:
                        raise ReaderError(413, "response-limit", "native selected response exceeds 16 MiB; not cropped")
                    return self._send(200, body)
                return self._json(200, result)
            raise ToolError(405, "method not allowed")
        except ToolError as e:
            return self._json(e.code, {"error": str(e)}, cors=cors)
        except ReaderError as e:
            return self._json(e.code, envelope(status=e.status, error=str(e)))

    # @beacon[
    #   id=opc-pane@Handler._claude_origin,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The shared guarded-route decision: unchanged actual-port loopback rules, the Cloudflare door's host (_cloudflare_door), or exactly one configured HTTPS Serve authority/origin with one exact Serve login and the same fetch-site/header rules; forwarded headers grant nothing, and a request carrying Cloudflare edge headers passes only the Cloudflare door.,
    # ]
    def _claude_origin(self, page=False):
        port = self.server.server_address[1]
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        edge = any(self.headers.get(name) is not None for name in CLOUDFLARE_EDGE_HEADERS)
        if host in hosts:
            if edge:  # a tunnel that rewrites Host to loopback must not inherit loopback trust
                raise ReaderError(403, "origin", "a Cloudflare-forwarded request must keep the configured Cloudflare Host")
            if (len(self.headers.get_all("Host", [])) != 1 or
                    origin not in (None, "http://" + host) or
                    len(self.headers.get_all("Origin", [])) > 1 or
                    self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none")):
                raise ReaderError(403, "origin", "fixed loopback same-origin pane only")
            return
        policy = getattr(self.server, "remote_origin_policy", None)
        door = getattr(policy, "cloudflare", None)
        if door is not None and host == door.authority:
            return self._cloudflare_door(door, page)
        login = self.headers.get("Tailscale-User-Login")
        if login is not None:
            try:
                # Serve uses RFC 2047 MIME encoding for non-ASCII identity values.
                login = str(make_header(decode_header(login)))
            except (LookupError, UnicodeError, ValueError):
                login = None
        if (policy is None or edge or policy.authority is None or host != policy.authority or
                len(self.headers.get_all("Host", [])) != 1 or
                origin not in (None, policy.origin) or
                len(self.headers.get_all("Origin", [])) > 1 or
                self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none") or
                len(self.headers.get_all("Tailscale-User-Login", [])) != 1 or login != policy.login):
            raise ReaderError(403, "origin", "configured same-origin pane only")

    # @beacon[
    #   id=opc-pane@Handler._cloudflare_door,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The Cloudflare Access door's admission: one Host, Origin absent or its own, the same fetch-site rule (a GET top-level document navigation to a fixed page may arrive cross-site, as after the Access login redirect), no Tailscale-User-Login, and exactly one Cf-Access-Jwt-Assertion that AccessVerifier accepts.,
    # ]
    def _cloudflare_door(self, door, page):
        origin = self.headers.get("Origin")
        site = self.headers.get("Sec-Fetch-Site")
        tokens = self.headers.get_all("Cf-Access-Jwt-Assertion", [])
        navigation = (page and self.command in ("GET", "HEAD") and origin is None and
                      self.headers.get("Sec-Fetch-Mode") == "navigate" and
                      self.headers.get("Sec-Fetch-Dest") == "document")
        if (len(self.headers.get_all("Host", [])) != 1 or
                origin not in (None, door.origin) or
                len(self.headers.get_all("Origin", [])) > 1 or
                (site not in (None, "same-origin", "none") and not (navigation and site in ("same-site", "cross-site"))) or
                self.headers.get_all("Tailscale-User-Login", []) or len(tokens) != 1):
            raise ReaderError(403, "origin", "configured same-origin pane with one Cloudflare Access token only")
        try:
            door.verifier.verify(tokens[0])
        except AccessDenied as error:
            raise ReaderError(403, "origin", str(error)) from error

    def _cloudflare_bound(self):
        """True for a request on the Cloudflare door's Host or carrying any Cloudflare edge header."""
        door = getattr(getattr(self.server, "remote_origin_policy", None), "cloudflare", None)
        return ((door is not None and door.authority in self.headers.get_all("Host", [])) or
                any(self.headers.get(name) is not None for name in CLOUDFLARE_EDGE_HEADERS))

    def _claude_summary_updates(self, reader, args, result):
        """Append may complete an older visible call. Echo reader-owned metadata only.

        No snapshot/body fetch or new query form: the existing delta cursor pins
        the old path, and the reader alone establishes its unique extension/join.
        The whole envelope still has the ordinary 8 MiB refusal ceiling.
        """
        if isinstance(reader, ClaudeFacade):
            if reader.summary_updates(args, result):
                return
            reader = reader.history
        if result.get("change") != "append" or not args.get("cursor"):
            return
        if result.get("status") in ("indexing", "validating") and not result.get("events"):
            return  # the reader's "nothing new yet" answer while a growing file re-verifies
        with reader.lock:
            identity, start, direction = reader._get(args["cursor"], "event-cursor")[:3]
            if direction != "delta":
                return
            index = reader._index(identity[0], identity[1])
            if index.epoch != result["fileEpoch"] or identity[4] != index.epoch:
                raise ReaderError(409, "stale-epoch", "summary update epoch changed")
            if index.status not in ("complete", "incomplete-tail", "index-limit"):
                raise ReaderError(409, "indexing", "summary update requires a validated index prefix")
            # Pin the already-issued response leaf: another append between the
            # reader call and this lock must not smuggle future results into it.
            selected, _ = reader._path(index, identity[2], result["leafRef"])
            changed = {b["id"] for record in selected[start:] for b in record.results}
            updates = []
            for record in selected[:start]:
                for call in record.calls:
                    if call["id"] not in changed:
                        continue
                    status, joined = reader._join(index, record, call, selected)
                    updates.append({"recordRef": reader._ref("record", (index.store, index.path, record.scope, index.epoch, record.uuid, record.offset)),
                                    "block": call["block"], "id": call["id"], "status": status,
                                    "outputBytes": joined[1]["outputBytes"] if joined else None,
                                    "time": record.time, "resultTime": getattr(joined[0], "time", None) if joined else None})
            reader._stable(index)
            result["summaryUpdates"] = updates

    def _history_connected(self):
        """Nonblocking viewer-only poll/peek at any descriptor; never consumes bytes or cancels native work."""
        try:
            readable = select.POLLIN | select.POLLRDNORM | select.POLLRDBAND | select.POLLHUP | select.POLLERR
            poller = select.poll()
            poller.register(self.connection, readable | select.POLLPRI)
            events = poller.poll(0)
            ready = events[0][1] if events else 0
            if ready & (select.POLLNVAL | select.POLLPRI):
                return False
            return not (ready & readable) or self.connection.recv(1, socket.MSG_PEEK) != b''
        except (OSError, ValueError):
            return False

    # @beacon[
    #   id=opc-pane@Handler._claude_history_read,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The one HTTP start boundary for Claude history and Read Aloud context: a queued read rechecks its connected viewer after the history lock, shared pages retain live waiters, and Manager selection/Send/control never enter this path.,
    # ]
    def _claude_history_read(self, reader, method, *args, **kwargs):
        """The one HTTP start boundary for Claude history, including Read Aloud's context."""
        if not self._history_connected():
            raise HistoryRequestGone()
        if isinstance(reader, ClaudeFacade):
            # Rechecked after the history-lock wait; a shared page may still have a live waiter.
            with reader.history_request(self._history_connected):
                result = method(*args, **kwargs)
        else:
            with getattr(reader, 'lock', None) or nullcontext():
                if not self._history_connected():
                    raise HistoryRequestGone()
                result = method(*args, **kwargs)
        if not self._history_connected():
            raise HistoryRequestGone()
        return result

    @contextmanager
    # @beacon[
    #   id=opc-pane@Handler._observation,
    #   slice_labels=opc-pane,opc-history,
    #   kind=ast,
    #   comment=The OpenCode and History HTTP start boundary: binds the connected-viewer peek without taking the reader lock, so a queued departed viewer is skipped after that reader's own lock and History's non-reentrant lock cannot deadlock.,
    # ]
    def _observation(self, reader):
        """Bind this thread's connected-viewer peek. Does not take reader.lock.

        HistoryArchive.lock is a non-reentrant Lock taken inside route/_read;
        wrapping route in it deadlocks. OpenCode events takes its own RLock and
        checks this peek after acquiring it. A test double with no _operation
        just calls through.
        """
        if not self._history_connected():
            raise HistoryRequestGone()
        operation = getattr(reader, "_operation", None)
        previous = getattr(operation, "start_check", None) if operation is not None else None
        if operation is not None:
            operation.start_check = self._history_connected
        try:
            yield
        finally:
            if operation is not None:
                operation.start_check = previous

    # @beacon[
    #   id=opc-pane@Handler._cards_route,
    #   slice_labels=opc-programs,opc-host-callers,opc-pane,
    #   kind=ast,
    #   comment=GET /api/cards?ids=a,b&since=V&hold=25 over ClaudeList's card map in one <instance>.<rev> revision space across Claude, Neon and OpenCode. Foreign-instance tokens answer at once with every requested card; parked requests wait on ClaudeList.condition and answer 503 immediately on shutdown; projected states come strictly from session_card with zero host state polls.,
    # ]
    def _cards_route(self, query):
        """Held card-change route over the App's follower card map (P3 §5 W2.3)."""
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ReaderError(405, "method", "cards route is GET only")
            if not self._history_connected():
                raise HistoryRequestGone()
            try:
                q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=8)
                if "ids" not in q or set(q) - {"ids", "since", "hold"} or any(len(v) != 1 for v in q.values()):
                    raise ValueError("cards takes ids= and optional since= and hold=")
                raw_ids = q["ids"][0]
                if not raw_ids or len(raw_ids) > 16384:
                    raise ValueError("nonempty ids required")
                parts = raw_ids.split(",")
                ids, seen = [], set()
                for part in parts:
                    if not part or re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", part) is None:
                        raise ValueError("invalid session id in ids")
                    if part not in seen:
                        seen.add(part)
                        ids.append(part)
                if not ids or len(ids) > CARDS_IDS_MAX:
                    raise ValueError(f"cards accepts between 1 and {CARDS_IDS_MAX} ids")
                req_instance, req_rev = None, None
                if "since" in q:
                    match = re.fullmatch(r"([A-Za-z0-9_-]+)\.([0-9]+)", q["since"][0])
                    if match is None:
                        raise ValueError("invalid cards since token")
                    req_instance, req_rev = match[1], int(match[2])
                hold_s = 0.0
                if "hold" in q:
                    hold_s = float(q["hold"][0])
                    if not math.isfinite(hold_s) or hold_s < 0:
                        raise ValueError("hold must be a non-negative number")
                    hold_s = min(hold_s, CARDS_HOLD_MAX)
            except ValueError as error:
                raise ReaderError(400, "schema", str(error)) from None

            reader = getattr(self.server, "claude_reader", _claude_reader)
            if not isinstance(reader, ClaudeFacade):
                raise ReaderError(502, "read-failure", "the App has no card-map reader")
            store = reader.claude_list
            if store.closed:
                raise ReaderError(503, "shutting-down", "the App is shutting down")
            for sid in ids:
                store.watch_card(sid)
            if store.snapshot is None:
                store._wake("Manager")
            if store.closed:
                raise ReaderError(503, "shutting-down", "the App is shutting down")
            snapshot = store.snapshot
            if snapshot is None:
                if store.last_error is not None:
                    raise store.last_error
                raise ReaderError(503, "discovering", "the App is still reading the card map")

            full_fetch = False
            reset = False
            changed_ids = []
            if req_instance is None:
                full_fetch = True
                changed_ids = list(ids)
            elif req_instance != snapshot.instance or req_rev > snapshot.card_rev:
                full_fetch = True
                reset = True
                changed_ids = list(ids)
            else:
                deadline = time.monotonic() + hold_s
                with store.condition:
                    while True:
                        if store.closed:
                            raise ReaderError(503, "shutting-down", "the App is shutting down")
                        snapshot = store.snapshot
                        if snapshot is None:
                            raise ReaderError(503, "discovering", "the App is still reading the card map")
                        if snapshot.instance != req_instance or req_rev > snapshot.card_rev:
                            full_fetch = True
                            reset = True
                            changed_ids = list(ids)
                            break
                        moved = [sid for sid in ids if (snapshot.card_revs.get(sid) or 0) > req_rev]
                        if moved:
                            changed_ids = moved
                            break
                        if not self._history_connected():
                            raise HistoryRequestGone()
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        store.condition.wait(min(remaining, 1.0))

            cards_out, states_out = {}, {}
            if full_fetch:
                for sid in changed_ids:
                    card, base = store.card_for(sid)
                    if isinstance(card, dict) and "not_found" not in (card.get("unknown") or ()):
                        cards_out[sid] = card
                        states_out[sid] = _project_card_state(reader, sid, card, base=base)
                latest = store.snapshot
                if latest is not None:
                    snapshot = latest
            else:
                for sid in changed_ids:
                    card = snapshot.cards.get(sid)
                    base = snapshot.records.get(sid)
                    if isinstance(card, dict) and "not_found" not in (card.get("unknown") or ()):
                        cards_out[sid] = card
                        states_out[sid] = _project_card_state(reader, sid, card, base=base)

            if not self._history_connected():
                raise HistoryRequestGone()
            payload = {
                "schemaVersion": 1,
                "version": snapshot.cards_version,
                "reset": reset,
                "cards": cards_out,
                "states": states_out,
            }
            if full_fetch:
                reaping = _reaping_status(self.server, reader)
                if reaping is not None:
                    payload["reaping"] = reaping
            return self._json(200, payload)
        except HistoryRequestGone:
            self.close_connection = True
            return
        except ReaderError as error:
            if not self._history_connected():
                self.close_connection = True
                return
            try:
                return self._json(error.code, envelope(status=error.status, error=str(error)))
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
                return
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return
        except (OSError, UnicodeError, ValueError):
            return self._json(502, envelope(status="read-failure", error="the App could not finish the cards read"))

    # @beacon[
    #   id=opc-pane@Handler._claude_route,
    #   slice_labels=opc-pane,opc-host-callers,opc-programs,opc-room-api,
    #   kind=ast,
    #   comment=Route accounts controls and viewer reads through the shared origin funnel; warm host lists use ClaudeList snapshots, session-state answers (target incl. on-demand executionId, state, targetInfo, context) read ClaudeList's card map with zero host state polls, and GET /api/claude/turns falls back to read-only Room.turns when no local transcript ledger exists. Inventory diagnostics retain App-only tab attribution bytes host age and timings; client departure is checked before sending and never changes native execution.,
    # ]
    def _claude_route(self, path, query):
        """Share the Claude origin policy across account actions, Manager controls and viewer reads."""
        started = time.monotonic()
        list_request, rows, outcome, client_gone = path == '/api/claude/sessions', 0, 'failed', False
        timing, timed_reader = {'host_ms': 0.0, 'waited_ms': 0.0}, None
        result, args, body = {}, {}, b''
        try:
            self._claude_origin()
            if path in ('/api/claude/accounts', '/api/claude/account-renewal', '/api/claude/account-default',
                        '/api/claude/account-switch', '/api/claude/account-switch/cancel'):
                return self._claude_accounts_route(path, query)
            if path in ('/api/claude/send', '/api/claude/control', '/api/claude/reconnect', '/api/claude/resolve-incident',
                        '/api/claude/state', '/api/claude/receipt', '/api/claude/control-receipt'):
                return self._claude_manager_route(path, query)
            if path in ('/api/claude/launch-manager', '/api/claude/launch-defaults', '/api/claude/rename', '/api/claude/first-messages'):
                return self._claude_launch_route(path, query)
            if path == "/api/claude/inspect":
                if self.command != "POST":
                    raise ReaderError(405, "method", "native Inspect requires POST")
                if query or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                    raise ReaderError(403, "origin", "pane same-origin JSON Inspect only")
                d = self._bounded_json(TOOL_SELECTION_LIMIT)
                reader = getattr(self.server, "claude_reader", _claude_reader)
                return self._json(200, {**envelope(), "ok": True, **_tools.accept_claude(d, reader)})
            if self.command != "GET":
                raise ReaderError(405, "method", "read-only Claude history route")
            if path != '/api/claude/target' and not self._history_connected():
                raise HistoryRequestGone()
            if path == "/api/claude/glance":
                # An expanded sidebar row's glance (ClaudeGlance): one exact session UUID, its folder only as a lookup hint.
                try:
                    q = parse_qs(query, strict_parsing=True, max_num_fields=2)
                except ValueError:
                    q = {}
                if "uuid" not in q or set(q) - {"uuid", "cwd"} or any(len(v) != 1 for v in q.values()):
                    raise ReaderError(400, "schema", "glance needs exactly one uuid (and at most one cwd)")
                try:
                    glance = getattr(self.server, "claude_glance", _claude_glance)
                    return self._json(200, glance.glance(q["uuid"][0], q.get("cwd", [None])[0]))
                except ValueError as e:
                    raise ReaderError(400, "schema", str(e)) from e
            if path == "/api/claude/turns":
                try:
                    q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=2)
                    if ("uuid" not in q or set(q) - {"uuid", "cwd"} or
                            any(len(v) != 1 or not v[0] for v in q.values()) or
                            re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", q["uuid"][0]) is None):
                        raise ValueError()
                except ValueError:
                    raise ReaderError(400, "schema", "turns needs one Claude uuid and optional cwd") from None
                uid = q["uuid"][0]
                reader = getattr(self.server, "claude_reader", _claude_reader)
                native = reader.history if isinstance(reader, ClaudeFacade) else reader
                fork_at = None
                if isinstance(reader, ClaudeFacade):
                    snap = getattr(getattr(reader, "claude_list", None), "snapshot", None)
                    rec = snap.records.get("cc-" + uid) if snap is not None else None
                    if isinstance(rec, dict):
                        from engine.meta.rules import fork_boundary_epoch
                        fork_at = fork_boundary_epoch(rec)
                ledger = native.host_turn_ledger(uid, q.get("cwd", [None])[0], fork_at=fork_at)
                if ledger is not None:
                    turn_facts = ledger.summary()
                else:
                    turn_facts = get_hub().claude_turn_facts(uid, fork_at=fork_at)
                return self._json(200, {"schemaVersion": 1, "backend": "claude", "uuid": uid,
                                       "turnFacts": turn_facts})
            schemas = {
                "/api/claude/sessions": {"cursor", "storeRef", "workspace", "role", "details", "native", "live", "view",
                                         "since", "executionId", "uuid"},
                "/api/claude/subagents": {"sessionRef", "cursor"},
                "/api/claude/events": {"targetRef", "sessionRef", "scopeRef", "leafRef", "fileEpoch", "cursor", "fromSeq", "lean"},
                "/api/claude/target": {"targetRef", "sessionRef", "scopeRef", "executionId"},
                "/api/claude/context": {"targetRef", "targetRevision", "budgetBytes", "historyMode"},
                "/api/claude/artifact": {"artifactRef", "callRef", "fileEpoch"},
                "/api/claude/tool-record": {"callRef", "fileEpoch"},
            }
            if path not in schemas:
                raise ReaderError(404, "missing", "unknown Claude route")
            try:
                q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=16)
                if set(q) - schemas[path] or any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                    raise ValueError("unknown/duplicate/empty field")
                args = {k: v[0] for k, v in q.items()}
                # lean=1 (events only): the page's lean outline for the rounds pop-up (lean_rows), projected after the read.
                lean = args.pop("lean", None)
                if lean not in (None, "1"):
                    raise ValueError("lean must be 1")
                details = args.pop("details", "1")
                if details not in ("0", "1"):
                    raise ValueError("details must be 0 or 1")
                native_history = args.pop("native", "1")
                if native_history not in ("0", "1"):
                    raise ValueError("native must be 0 or 1")
                if "live" in args:
                    if args["live"] not in ("0", "1"):
                        raise ValueError("live must be 0 or 1")
                    args["live"] = args["live"] == "1"
                if "role" in args and args["role"] != "Manager":
                    raise ValueError("unsupported role")
                for key in ("targetRevision", "budgetBytes", "fromSeq"):
                    if key in args:
                        if not re.fullmatch(r"[0-9]{1,16}", args[key]):
                            raise ValueError("invalid integer")
                        args[key] = int(args[key])
                if "historyMode" in args and args["historyMode"] not in ("whole", "budgeted"):
                    raise ValueError("historyMode must be whole or budgeted")
                if "view" in args and args["view"] not in ("week", "month", "all"):
                    raise ValueError("view must be week, month or all")
            except ValueError as e:
                raise ReaderError(400, "schema", "invalid Claude query schema") from e
            reader = getattr(self.server, "claude_reader", _claude_reader)
            if list_request and isinstance(reader, ClaudeFacade):
                timed_reader = reader
                reader._operation.list_timing = timing
                reader.list_launch_rows = getattr(self.server, "launch_rows", _launch_rows)
            if "view" in args and (args.get("role") == "Manager" or args.get("live") is True
                                   or not isinstance(reader, ClaudeFacade)):
                # Only the facade's windowed inventory is view-bound: the Manager picker read,
                # the live poll and a native-only reader keep exactly today's behaviour.
                args.pop("view")
            if not isinstance(reader, ClaudeFacade) and "live" in args:
                if args.pop("live"):
                    raise ReaderError(502, "read-failure", "the App has no Claude host inventory reader")
            if path == "/api/claude/sessions" and native_history == "0":
                if not isinstance(reader, ClaudeFacade):
                    raise ReaderError(502, "read-failure", "the App has no Claude host inventory reader")
                if "storeRef" in args and args["storeRef"] != reader.store_ref:
                    raise ReaderError(400, "schema", "native=0 requires the host store")
                args["storeRef"] = reader.store_ref
            if path == "/api/claude/target":
                # Selection/Send authority from the follower's card map alone, never a host state poll or history page.
                # A native history target (or a pane without the host facade) keeps its history read.
                if not isinstance(reader, ClaudeFacade):
                    raise ReaderError(409, "history-target", "no host reader; the history read validates this target")
                return self._json(200, reader.target_authority(**args))
            method = {"/api/claude/sessions": reader.sessions, "/api/claude/events": reader.events,
                      "/api/claude/subagents": reader.subagents,
                      "/api/claude/context": reader.context, "/api/claude/artifact": reader.artifact,
                      "/api/claude/tool-record": reader.snapshot}[path]
            try:
                result = self._claude_history_read(reader, method, **args)
                if path in ("/api/claude/sessions", "/api/claude/subagents") and isinstance(result.get("sessions"), list):
                    # Display-only sidebar names (Manager-Session-NNN) and the models/thinking
                    # levels each session's turns recorded; never fails the page.
                    native_reader = reader.history if isinstance(reader, ClaudeFacade) else reader
                    try:
                        native_rows = [r for r in result["sessions"] if r.get("source") != "host"]
                        if path == "/api/claude/sessions" and native_rows and hasattr(native_reader, "label_sessions"):
                            native_reader.label_sessions(native_rows)
                        if path == "/api/claude/sessions" and getattr(reader, "names", None) is not None:
                            if native_rows:
                                claude_launch.apply_names(native_rows, reader.names.all())
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        if hasattr(native_reader, "attach_turn_facts"):
                            # Activity/tree summaries must never scan every host transcript. The sidebar
                            # reads these cosmetic facts only for visible rows, through /claude/turns.
                            turn_rows = [r for r in result["sessions"] if r.get("source") != "host"]
                            if turn_rows:
                                native_reader.attach_turn_facts(turn_rows)
                    except Exception:  # noqa: BLE001
                        pass
                    if path == "/api/claude/sessions":
                        # Host launch rows were attached once by the follower, never per page.
                        native_rows = [r for r in result["sessions"] if r.get("source") != "host"]
                        if native_rows:
                            attached = getattr(self.server, "launch_rows", _launch_rows).attach(native_rows, "executionId")
                            replacements = {id(old): new for old, new in zip(native_rows, attached)}
                            result["sessions"] = [replacements.get(id(r), r) for r in result["sessions"]]
                        if isinstance(reader, ClaudeFacade):
                            snap = reader.claude_list.snapshot
                            if snap is not None:
                                for row in result["sessions"]:
                                    if isinstance(row, dict) and row.get("source") == "host":
                                        flags = _card_flags_for_row(snap, row.get("executionId"))
                                        if flags is not None:
                                            row.update(flags)
                            if not args.get("cursor"):
                                reaping = _reaping_status(self.server, reader)
                                if reaping is not None:
                                    result["reaping"] = reaping
                        for row in result["sessions"]:
                            if isinstance(row, dict):
                                live_state = row.get("liveState")
                                if isinstance(live_state, dict):
                                    if "wait" in live_state and "wait" not in row:
                                        row["wait"] = live_state["wait"]
                                    if "wake" in live_state and "wake" not in row:
                                        row["wake"] = live_state["wake"]
                                claude_reader.attach_display_projection(row)
                if path == "/api/claude/events" and not lean:
                    self._claude_summary_updates(reader, args, result)
                if path == "/api/claude/events" and result.get("targetRef") and not lean:
                    # Labels are reader-owned metadata, never supplied by the
                    # history channel. Recheck the target against the follower's
                    # card map (no host state poll) after paging; a replaced
                    # source must not yield an ACK.
                    host_info = reader.target_info(result) if isinstance(reader, ClaudeFacade) else None
                    if host_info is not None:
                        result["targetInfo"] = host_info
                    else:
                        native_reader = reader.history if isinstance(reader, ClaudeFacade) else reader
                        with native_reader.lock:
                            reader = native_reader
                            index, scope, selected, _ = reader._target(result["targetRef"])
                            if index.epoch != result["fileEpoch"]:
                                raise ReaderError(409, "stale-epoch", "target changed during read")
                            summary = reader.inventory.get((index.store, index.path), {})
                            result["targetInfo"] = {
                                "schemaVersion": 1, "backend": "claude", "targetRef": result["targetRef"],
                                "storeRef": reader.stores[index.store]["ref"], "sessionRef": result["sessionRef"],
                                "scopeRef": result["scopeRef"], "leafRef": result["leafRef"], "fileEpoch": index.epoch,
                                "scope": scope,
                                "uuid": reader._session_uuid(index.store, index.path), "leafUuid": selected[-1].uuid if selected else None,
                                "title": summary.get("title") or reader._session_uuid(index.store, index.path),
                                "source": "native" if reader.stores[index.store].get("native") else "windows-history",
                                "role": "history", "executionId": None, "generation": None,
                                "state": "unmanaged-history", "capabilities": {"history": True, "nativeInput": False, "controls": False},
                                "status": "read-only · Send unavailable", "bindingRef": None,
                            }
            except TypeError as e:
                raise ReaderError(400, "schema", "required Claude query fields missing") from e
            if lean:
                from lean_rows import lean_page
                result = lean_page(result)
            body = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if list_request:
                rows = len(result.get('sessions', []))
            # Same selected-snapshot wire allowance as the desktop /api/tool-record:
            # JSON escaping can expand the reader's existing 8 MiB stored-text bound.
            response_limit = TOOL_UPSTREAM_LIMIT if path == "/api/claude/tool-record" else TOOL_PART_LIMIT
            if len(body) > response_limit:
                if path == "/api/claude/tool-record":
                    raise ReaderError(413, "response-limit", "native selected response exceeds 16 MiB; not cropped")
                raise ReaderError(413, "response-limit", "Claude response exceeds 8 MiB; not cropped")
            if path != '/api/claude/target' and not self._history_connected():
                raise HistoryRequestGone()
            self._send(200, body)
            outcome = 'answered'
            return
        except HistoryRequestGone:
            outcome, client_gone = 'client left', True
            self.close_connection = True
            return  # No answer is needed, and no host/history work was started for this viewer.
        except ReaderError as e:
            outcome = f'HTTP {e.code} {e.status}'
            extra = {}
            err_obj = getattr(e, 'error', None)
            if isinstance(err_obj, dict) and isinstance(err_obj.get('code'), str) and err_obj['code']:
                extra['errorCode'] = err_obj['code']
            if list_request and timed_reader is not None:
                store = timed_reader.claude_list
                extra['host'] = store.host_status(store.snapshot) if store.snapshot is not None else dict(store.host)
            if list_request and not self._history_connected():
                outcome, client_gone = 'client left', True
                self.close_connection = True
                return
            try:
                return self._json(e.code, envelope(status=e.status, error=str(e), **extra))
            except (BrokenPipeError, ConnectionResetError):
                outcome, client_gone = 'client left', True
                self.close_connection = True
                return
        except ToolError as e:
            outcome = f'HTTP {e.code}'
            return self._json(e.code, envelope(status={400: "schema", 409: "stale", 413: "body-limit"}.get(e.code, "unsupported"), error=str(e)))
        except (BrokenPipeError, ConnectionResetError):
            outcome, client_gone = 'client left', True
            self.close_connection = True
            return  # The reader left; neither the host nor an App store failed.
        except (OSError, UnicodeError, ValueError) as e:
            outcome = 'App read failed'
            return self._json(502, envelope(status="read-failure", error="the App could not finish the Claude read"))
        finally:
            if list_request:
                elapsed_ms = (time.monotonic() - started) * 1000
                tab = self.headers.get('X-Pane-Tab') or self.headers.get('X-Four-Tab') or 'unknown'
                full = result.get('delta') is False and not any(k in args for k in ('cursor', 'executionId', 'uuid'))
                with _claude_list_log_lock:
                    if full:
                        _claude_full_lists[tab] = _claude_full_lists.get(tab, 0) + 1
                    full_count = _claude_full_lists.get(tab, 0)
                host = result.get('host') or {}
                as_of = host.get('rowsAsOf')
                print('claude list ' + json.dumps({
                    'route': path + ('?' + query if query else ''), 'rows': rows,
                    'view': args.get('role') or args.get('view', 'week'), 'since': args.get('since'),
                    'tab': tab, 'delta': result.get('delta'), 'bytes': len(body),
                    'full_lists': full_count, 'full_list': full,
                    'host_state': host.get('state'),
                    'host_age_ms': round(max(0, time.time() - as_of) * 1000, 1)
                                   if type(as_of) in (int, float) else None,
                    'observed_host_ms': host.get('tookMs'),
                    'host_ms': round(timing['host_ms'], 1),
                    'app_ms': round(max(0, elapsed_ms - timing['host_ms'] - timing['waited_ms']), 1),
                    'waited_ms': round(timing['waited_ms'], 1), 'outcome': outcome,
                    'client_gone': client_gone,
                }), file=sys.stderr, flush=True)
                if timed_reader is not None:
                    timed_reader._operation.list_timing = None

    def _claude_manager_route(self, path, query):
        action = path.rsplit('/', 1)[1]
        mutation = action in ('send', 'control', 'reconnect', 'resolve-incident')
        if self.command != ('POST' if mutation else 'GET'):
            raise ReaderError(405, 'method', 'wrong Manager route method')
        common = {'targetRef', 'executionId', 'generation'}
        if mutation:
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON Manager request only')
            args = self._bounded_json(TOOL_PART_LIMIT)
            if (not isinstance(args, dict) or args.get('schemaVersion') != 1 or type(args.get('schemaVersion')) is not int
                    or args.get('backend') not in ('claude', 'antigravity')):
                raise ReaderError(400, 'schema', 'Manager schemaVersion 1 and backend claude|antigravity required')
            req_backend = args['backend']
            allowed = common | {'schemaVersion', 'backend'}
            if action == 'send':
                allowed |= {'messageUuid', 'original', 'submitted'}
                if 'steer' in args:
                    # Optional: a Send while the Manager is busy goes through the host steer.
                    if type(args['steer']) is not bool:
                        raise ReaderError(400, 'schema', 'steer must be true or false')
                    allowed.add('steer')
            elif action == 'reconnect':
                # A reconnect is identity only: no text, no message UUID and no launch
                # arguments (cwd/model/effort/UUID) ever come from the browser.
                pass
            elif action == 'resolve-incident':
                # Dan's disposition of one open incident, through the host's own resolve verb.
                allowed |= {'incidentId', 'disposition'}
                if any(not isinstance(args.get(k), str) or not args[k] or len(args[k]) > 4096 for k in ('incidentId', 'disposition')):
                    raise ReaderError(400, 'schema', 'incidentId and disposition must be bounded nonempty strings')
            else:
                operation = args.get('operation')
                additions = {'set_model': {'model'}, 'apply_effort': {'effort'}, 'interrupt': set(), 'get_settings': set()}
                if not isinstance(operation, str) or operation not in additions:
                    raise ReaderError(400, 'schema', 'unsupported Manager control')
                allowed |= {'requestId', 'operation'} | additions[operation]
                if operation == 'interrupt' and 'reason' in args:
                    allowed.add('reason')
                if any(not isinstance(args.get(k), str) or not args[k] or len(args[k]) > 4096
                       for k in additions[operation] | ({'reason'} if 'reason' in args else set())):
                    raise ReaderError(400, 'schema', 'control values must be bounded nonempty strings')
            if set(args) != allowed:
                raise ReaderError(400, 'schema', 'unknown/missing Manager request fields')
            if isinstance(args.get('executionId'), str):
                expected_prefix = 'agy-' if req_backend == 'antigravity' else 'cc-'
                if not args['executionId'].startswith(expected_prefix):
                    raise ReaderError(400, 'schema', 'Manager backend does not match executionId')
            args = {k: v for k, v in args.items() if k not in ('schemaVersion', 'backend')}
        else:
            allowed = common | ({'messageUuid'} if action == 'receipt' else
                                {'requestId'} if action == 'control-receipt' else set())
            try:
                q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=8)
                if set(q) != allowed or any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                    raise ValueError('invalid fields')
                args = {k: v[0] for k, v in q.items()}
                if not re.fullmatch(r'[0-9]{1,16}', args['generation']):
                    raise ValueError('invalid generation')
                args['generation'] = int(args['generation'])
            except ValueError as error:
                raise ReaderError(400, 'schema', 'invalid Manager query') from error
        if (any(not isinstance(args.get(k), str) or not args[k] or len(args[k]) > 4096 for k in ('targetRef', 'executionId'))
                or type(args.get('generation')) is not int or not 1 <= args['generation'] <= 2**53 - 1):
            raise ReaderError(400, 'schema', 'exact target/execution/current integer generation required')
        reader = getattr(self.server, 'claude_reader', _claude_reader)
        if not isinstance(reader, ClaudeFacade):
            raise ReaderError(409, 'view-only', 'history is view-only; registered host Manager required')
        result = (reader.reconnect(**args) if action == 'reconnect'
                  else reader.manager_operation(action, **args))
        body = json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(body) > TOOL_PART_LIMIT:
            # A mutation may already be durable. Never label an observation failure a pre-write
            # rejection: callers must query the same ID rather than allocate another Send.
            raise ReaderError(502 if mutation else 413, 'response-limit',
                'receipt exceeds 8 MiB; retained host data is not cropped; query same receipt, never resend')
        return self._send(200, body)

    # @beacon[
    #   id=opc-pane@Handler._claude_launch_route,
    #   slice_labels=opc-pane,opc-manager,opc-app-surface,opc-agents-prompts,
    #   kind=ast,
    #   comment=New Manager and naming routes: GET /api/claude/launch-defaults (next Manager-Session name, typed managerSession number, and claude_launch.launch_defaults_payload() — the one config/models.json catalog's Claude/Antigravity defaults, model suggestions and canonical efforts), POST one named launch with a browser-allocated UUID and optional typed managerSession through the operator launcher, POST a sidebar rename into the same name store (preserving any typed manager_session), GET/POST the saved default first messages (FirstMessages) the launch pages send; no paths, prompt or argv from the browser.,
    # ]
    def _claude_launch_route(self, path, query):
        if path == '/api/claude/first-messages':
            # Dan's default first messages: config only (no reader, host or process); a page fills and sends them.
            store = getattr(self.server, 'first_messages', None) or _first_messages
            if self.command == 'GET' and not query:
                return self._json(200, envelope(**store.get()))
            if self.command != 'POST' or query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON first-message request only')
            args = self._bounded_json(64 * 1024)
            if (not isinstance(args, dict) or args.get('schemaVersion') != 1 or type(args.get('schemaVersion')) is not int
                    or args.get('backend') != 'claude' or not set(args) - {'schemaVersion', 'backend'}):
                raise ReaderError(400, 'schema', 'first messages need schemaVersion, backend and manager and/or subSession')
            try:
                return self._json(200, envelope(**store.set({k: v for k, v in args.items() if k not in ('schemaVersion', 'backend')})))
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
        reader = getattr(self.server, 'claude_reader', _claude_reader)
        names = getattr(reader, 'names', None)
        if not isinstance(reader, ClaudeFacade) or names is None:
            raise ReaderError(409, 'unavailable', 'New Manager needs the host-backed Claude reader')
        if path == '/api/claude/launch-defaults':
            if self.command != 'GET' or query:
                raise ReaderError(405, 'method', 'GET launch defaults takes no query')
            snap = getattr(getattr(reader, 'claude_list', None), 'snapshot', None)
            stamped = []
            if snap is not None:
                for execution in snap.members.get('Manager', ()):
                    rec = snap.records.get(execution)
                    lbls = rec.get('labels') if isinstance(rec, dict) and isinstance(rec.get('labels'), dict) else {}
                    if lbls.get('manager_session'):
                        stamped.append(lbls['manager_session'])
            try:
                stamped.extend(names.manager_sessions().values())
            except MarkMigrationPendingError:
                pass  # Before the mark import, launch defaults show the host's stamps only.
            next_num = claude_launch.next_session_number(stamped=stamped)
            return self._json(200, envelope(name=f'Manager-Session-{next_num}',
                managerSession=str(next_num), **claude_launch.launch_defaults_payload()))
        if self.command != 'POST' or query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise ReaderError(403, 'origin', 'same-origin JSON New Manager request only')
        args = self._bounded_json(64 * 1024)
        if path == '/api/claude/rename':
            # A sidebar rename writes the same display-only store New Manager writes; an empty
            # name forgets the chosen one. Names never touch identity, Send or any process.
            if (not isinstance(args, dict) or args.get('schemaVersion') != 1 or type(args.get('schemaVersion')) is not int
                    or args.get('backend') not in ('claude', 'antigravity')
                    or set(args) != {'schemaVersion', 'backend', 'uuid', 'name'}
                    or not isinstance(args['uuid'], str) or not isinstance(args['name'], str) or len(args['name']) > 256):
                raise ReaderError(400, 'schema', 'rename needs exactly schemaVersion, backend, uuid, name')
            sid = ('agy-' if args['backend'] == 'antigravity' else 'cc-') + args['uuid']
            try:
                if args['name'].strip():
                    name = names.set(sid, args['name'])
                else:
                    name = None
                    names.forget(sid)
            except MarkMigrationPendingError as error:
                return self._mark_pending(error)
            except (ValueError, AttributeError) as error:
                raise ReaderError(400, 'schema', 'a canonical session UUID and a printable name of at most '
                                  f'{claude_launch.NAME_LIMIT} characters are required') from error
            return self._json(200, envelope(backend=args['backend'], uuid=args['uuid'], name=name))
        required = {'schemaVersion', 'backend', 'nativeUuid', 'name', 'model', 'effort'}
        allowed = required | {'managerSession'}
        if (not isinstance(args, dict) or args.get('schemaVersion') != 1 or type(args.get('schemaVersion')) is not int
                or args.get('backend') not in ('claude', 'antigravity')
                or not required <= set(args) or not set(args) <= allowed
                or any(not isinstance(args[k], str) or not args[k] or len(args[k]) > 256 for k in ('nativeUuid', 'name', 'model', 'effort'))
                or ('managerSession' in args and args['managerSession'] is not None
                    and (not isinstance(args['managerSession'], str) or len(args['managerSession']) > 32))):
            raise ReaderError(400, 'schema', 'New Manager needs schemaVersion, backend, nativeUuid, name, model, effort (and optional managerSession)')
        try:
            result = claude_launch.launch_manager(native_uuid=args['nativeUuid'], name=args['name'], model=args['model'],
                effort=args['effort'], manager_session=args.get('managerSession'), backend=args['backend'], names=names,
                client=getattr(self.server, 'claude_launch_client', None) or claude_launch.PaneLaunchClient(),
                start_host=getattr(self.server, 'claude_host_starter', claude_launch.start_host_process),
                run_launch=getattr(self.server, 'claude_run_launch', None))
        except MarkMigrationPendingError as error:
            return self._mark_pending(error)
        return self._json(200, envelope(**result))

    # @beacon[
    #   id=opc-pane@Handler._pins_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET/POST /api/pins behind the /m origin guard: replies contain ACTIVE stars only; program off/on restores the exact retained entry through SessionPins and Keep never invents a star. Exact schema, no query, no cap and no second store.,
    # ]
    def _pins_route(self, query):
        """Active ★ replies; SessionPins owns lossless program off/on and active-only Keep."""
        store = getattr(self.server, 'session_pins', None) or _session_universe.pins
        try:
            self._claude_origin()
            _require_mark_migration()
            if self.command == 'GET':
                if query:
                    raise ReaderError(400, 'schema', 'pins takes no query')
                return self._json(200, {'schemaVersion': 1, 'pins': get_hub().marks_document("stars")["entries"]})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'pins is GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON pin request only')
            args = self._bounded_json(64 * 1024)
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)
                    or not ((set(args) == {'schemaVersion', 'key', 'pinned'} and type(args['pinned']) is bool)
                            or (set(args) == {'schemaVersion', 'key', 'mark'} and args['mark'] in ('keep', None)))):
                raise ReaderError(400, 'schema', 'a pin needs schemaVersion 1, key and pinned true|false or mark keep|null')
            try:
                if 'mark' in args:
                    store.mark(args['key'], args['mark'])
                else:
                    store.set(args['key'], args['pinned'])
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            self._committed_event_id = store.last_event_id
            get_hub().refresh_domain_sync(self._committed_event_id)
            return self._json(200, {'schemaVersion': 1, 'pins': get_hub().marks_document("stars")["entries"]})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except MarkMigrationPendingError as error:
            return self._mark_pending(error)
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'pin store write failed'})

    # @beacon[
    #   id=opc-pane@Handler._showcase_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET/POST /api/showcase behind the unchanged /m origin guard: the visual-only 📌 store in the Library's app-marks/sidebar-showcase.json with its WSL lock, never favorites, cards or Workflowy. GET answers every showcase pin; POST sets/clears exactly {schemaVersion 1, key, pinned true|false}; no query, cap, expiry or confirmation.,
    # ]
    def _showcase_route(self, query):
        """Set/unset a visual-only 📌 pin in the Library showcase store with its WSL lock."""
        store = getattr(self.server, 'showcase', None) or _showcase
        try:
            self._claude_origin()
            if self.command == 'GET':
                if query:
                    raise ReaderError(400, 'schema', 'showcase takes no query')
                return self._json(200, {'schemaVersion': 1, 'showcase': store.all()})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'showcase is GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON showcase request only')
            args = self._bounded_json(64 * 1024)
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)
                    or set(args) != {'schemaVersion', 'key', 'pinned'} or type(args['pinned']) is not bool):
                raise ReaderError(400, 'schema', 'a showcase pin needs exactly schemaVersion 1, key and pinned true|false')
            try:
                store.set(args['key'], args['pinned'])
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            return self._json(200, {'schemaVersion': 1, 'showcase': store.all()})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except MarkMigrationPendingError as error:
            return self._mark_pending(error)
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'showcase store write failed'})

    # @beacon[
    #   id=opc-pane@Handler._bookmarks_route,
    #   slice_labels=opc-pane,opc-history,
    #   kind=ast,
    #   comment=GET/POST /api/bookmarks behind the shared /m origin guard: Bookmarks alone reads or toggles program:CORE find-again marks in program-bookmarks.json. Exact showcase-shaped schema; no liveness pruning and no star Cards universe or trim effects.,
    # ]
    def _bookmarks_route(self, query):
        """Shared live/History 🔖 marks; all persistence belongs to Bookmarks."""
        store = getattr(self.server, 'bookmarks', None) or _bookmarks
        try:
            self._claude_origin()
            if self.command == 'GET':
                if query:
                    raise ReaderError(400, 'schema', 'bookmarks takes no query')
                return self._json(200, {'schemaVersion': 1, 'bookmarks': store.all()})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'bookmarks is GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON bookmark request only')
            args = self._bounded_json(64 * 1024)
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)
                    or set(args) != {'schemaVersion', 'key', 'pinned'} or type(args['pinned']) is not bool):
                raise ReaderError(400, 'schema', 'a bookmark needs exactly schemaVersion 1, key and pinned true|false')
            try:
                store.set(args['key'], args['pinned'])
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            return self._json(200, {'schemaVersion': 1, 'bookmarks': store.all()})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except MarkMigrationPendingError as error:
            return self._mark_pending(error)
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'bookmark store write failed'})

    # @beacon[
    #   id=opc-pane@Handler._session_notes_route,
    #   slice_labels=opc-pane,opc-history,
    #   kind=ast,
    #   comment=The guarded session-notes alias accepts C8 field-only and legacy note bodies through SessionNotes.save_note with its locked compatible envelope; GET key and versions=1 reads exact versions on demand. Empty notes clear only the session note and no star Cards universe or trim state changes.,
    # ]
    def _session_notes_route(self, query):
        """Shared live/History session notes; all persistence belongs to SessionNotes."""
        store = getattr(self.server, 'session_notes', None) or _session_notes
        try:
            self._claude_origin()
            if self.command == 'GET':
                if query:
                    try:
                        q = parse_qs(query, strict_parsing=True, keep_blank_values=True)
                        if set(q) != {'key', 'versions'} or q['versions'] != ['1'] or len(q['key']) != 1:
                            raise ValueError('session notes take no query, or key= with versions=1')
                        return self._json(200, store.note_versions(q['key'][0]))
                    except ValueError as error:
                        raise ReaderError(400, 'schema', str(error)) from None
                return self._json(200, {'schemaVersion': 1, 'notes': store.all()})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'session notes are GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON session note request only')
            args = self._bounded_json(128 * 1024)
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)):
                raise ReaderError(400, 'schema', 'a session note needs schemaVersion 1, key and note or text')
            try:
                reply = store.save_note(args['key'], {f: v for f, v in args.items() if f not in ('schemaVersion', 'key')})
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            return self._json(200, reply)
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except MarkMigrationPendingError as error:
            return self._mark_pending(error)
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'session note store write failed'})

    def _item_favorites(self):
        """The one item-favorites kind this server writes through. Never constructs a second ItemStars."""
        injected = getattr(self.server, 'item_stars', None)
        registry = getattr(self.server, 'marks', None) or _marks
        kind = None
        try:
            kind = registry.kind('item-favorites')
        except marks.MarkError:
            kind = None
        if injected is not None and (kind is None or kind.store is not injected):
            bound = getattr(self.server, '_item_favorites_bound', None)
            if bound is None or bound.store is not injected:
                bound = marks.ItemFavoritesKind(injected)
                self.server._item_favorites_bound = bound
            return bound
        if kind is not None:
            return kind
        return marks.ItemFavoritesKind(_item_stars)

    def _labelled_live(self, key):
        """A read-only live copy for a missing saved body, or None. Never written as the saved copy."""
        try:
            import item_reader
            live = self._item_live_reader(key)
            if not live:
                return None
            ref = item_keys.make_ref(live[0], live[1], 0)
            item = item_reader.read_item(key, self._item_read_page, hint=ref)
        except Exception:
            return None
        if not isinstance(item, dict):
            return None
        text = item.get('text') if isinstance(item.get('text'), str) else ''
        call = item.get('call') if isinstance(item.get('call'), dict) else {}
        return {'label': 'Live copy, not the saved one', 'kind': item.get('kind'),
                'text': text[:2000], 'tool': call.get('name')}

    # @beacon[
    #   id=opc-pane@Handler._item_stars_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Alias of the one item-favorites kind and its ItemStars instance. List reads pair entries and revision under both locks; a malformed index is 502, never an empty list. Star, restore, unstar and C8 notes stay the existing grammar. A missing saved body says so, and a live copy is only a labelled extra, never a replacement.,
    # ]
    def _item_stars_route(self, path, query):
        """☆ items: one saved copy and star/unstar/note (including atomic unstar + empty note), plus read-only lookup."""
        store = self._item_favorites().store
        try:
            self._claude_origin()
            if self.command == 'GET' and path.endswith('/note-context'):
                return self._item_note_context(store, query)
            if self.command == 'GET':
                try:
                    q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True)
                    allowed = ({'key'}, {'key', 'reader'}) if path.endswith('/resolve') else (
                        {'key'}, {'key', 'versions'}, {'rev'}, {'uncached'}, {'rev', 'uncached'}, set())
                    if set(q) not in allowed or any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                        raise ValueError()
                    if 'key' in q:
                        item_keys.parse(q['key'][0])
                    if 'versions' in q and q['versions'] != ['1']:
                        raise ValueError()
                    reader = json.loads(q['reader'][0]) if 'reader' in q else None
                    if reader is not None:
                        if not isinstance(reader, dict) or set(reader) != {'backend', 'address'}:
                            raise ValueError()
                        backend, address = reader['backend'], reader['address']
                        if not isinstance(address, list):
                            raise ValueError()
                        item_keys.read_ref(item_keys.make_ref(backend, address, 0))
                        if len(address) != (2 if backend in ('claude', 'antigravity') else 1):
                            raise ValueError()
                except (ValueError, TypeError):
                    raise ReaderError(400, 'schema', 'item stars take one key=, one rev= or no query; resolve also takes a destination reader') from None
                if path.endswith('/resolve'):
                    return self._json(200, self._item_resolve(store, q['key'][0], reader))
                if 'versions' in q:
                    return self._json(200, store.note_versions(q['key'][0]))
                if 'key' in q:
                    entry, state = store.get(q['key'][0])
                    if entry is None:
                        raise ReaderError(404, 'missing', 'no saved item for that key')
                    try:
                        saved = store.body(q['key'][0])
                    except CaptureError as error:
                        payload = {'schemaVersion': 1, 'status': error.status, 'error': str(error)}
                        live = self._labelled_live(q['key'][0])
                        if live:
                            payload['liveCopy'] = live
                        return self._json(error.code, payload)
                    return self._json(200, {'schemaVersion': 1, 'key': q['key'][0], 'starred': state == 'active',
                                            'entry': entry, 'body': saved})
                try:
                    revision, stars, notes, noted = store.snapshot(uncached=q.get('uncached') == ['1'])
                except OSError as error:
                    raise ReaderError(502, 'read-failure', str(error)) from None
                if q.get('uncached') != ['1'] and q.get('rev') == [revision]:
                    return self._json(200, {'schemaVersion': 1, 'revision': revision, 'unchanged': True})
                return self._json(200, {'schemaVersion': 1, 'revision': revision, 'stars': stars,
                                        'retainedNotes': notes, 'retainedNoted': noted})
            if self.command != 'POST' or path.endswith(('/resolve', '/note-context')):
                raise ReaderError(405, 'method', 'item stars is GET or POST only; resolve and note-context are GET only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON item-star request only')
            args = self._bounded_json(128 * 1024)  # a 16,000-character note, whatever its script
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)):
                raise ReaderError(400, 'schema', 'an item star needs schemaVersion 1 and key')
            fields = set(args) - {'schemaVersion', 'key'}
            try:
                if fields in ({'ref', 'starred'}, {'ref', 'starred', 'label'}) and args['starred'] is True and isinstance(args['ref'], str):
                    entry, saved = store.star(args['key'], lambda: self._item_capture(args['key'], args['ref'], args.get('label')))
                    reply = {'entry': entry, 'saved': saved}
                elif fields == {'starred'} and args['starred'] is True:
                    # The ★ list's Star again: no row to read, so only a retained (or active) star comes back.
                    def never_saved():
                        raise CaptureError(404, 'missing', 'that item is not in the ★ history; star it in its conversation')
                    entry, saved = store.star(args['key'], never_saved)
                    reply = {'entry': entry, 'saved': saved}
                elif fields in ({'starred'}, {'ref', 'starred'}, {'starred', 'note'}) and args['starred'] is False:
                    if 'note' in fields and args['note'] != '':
                        raise ValueError('combined unstar only takes an empty note')
                    if 'note' in fields:
                        reply = store.unstar(args['key'], delete_note=True, snapshot=True)
                        reply['entry'] = None  # the established combined-unstar envelope
                        return self._json(200, reply)
                    store.unstar(args['key'])
                    reply = {'entry': None}
                elif fields & {'note', 'text'} and fields <= note_saves.FIELDS:
                    # An active or a retained (unstarred) entry; a key never saved needs its star first.
                    return self._json(200, store.save_note(args['key'], {f: args[f] for f in fields}))
                else:
                    raise ValueError('an item star is {key, ref, starred: true[, label]}, {key, starred: true} (restore), '
                                     '{key, starred: false[, note: ""]} or {key, note}')
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            return self._json(200, {'schemaVersion': 1, 'key': args['key'], **reply,
                                    'revision': store.revision(), 'stars': store.all(),
                                    'retainedNotes': store.retained_notes(), 'retainedNoted': store.retained_noted()})
        except CaptureError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except MarkMigrationPendingError as error:
            return self._mark_pending(error)
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'item store write failed'})

    # @beacon[
    #   id=opc-pane@Handler._marks_route,
    #   slice_labels=opc-pane,opc-marks,opc-app-surface,
    #   kind=ast,
    #   comment=The one guarded marks route retains kind schemas aliases body limits and failure envelopes; item-favorites reads the shared ItemStars by revision and at most 200 entries per page with after and limit kept separate from its shard. GET uncached=1 rereads past a matching stamp. Promised-batch POST replies retain their operationId receipt and a MarkError payload merges into the same failure envelope. Note-capable kinds keep C8 and the on-demand key plus versions=1 query; stores own every fresh read lock and publication. No bespoke note route replay authority or second item store.,
    # ]
    def _marks_route(self, kind, query):
        """One route for every mark kind; the kind (marks.py) addresses, reads, validates and writes its documents."""
        registry = getattr(self.server, 'marks', None) or _marks
        try:
            self._claude_origin()
            handler = self._item_favorites() if kind == 'item-favorites' else registry.kind(kind)
            if self.command == 'GET':
                try:
                    q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True)
                    if any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                        raise ValueError()
                except ValueError:
                    raise ReaderError(400, 'schema', 'marks take single-valued query fields') from None
                args = marks.Query({name: values[0] for name, values in q.items()})
                if 'versions' in args:
                    if set(args) != {'key', 'versions'} or args['versions'] != '1' or not hasattr(handler, 'note_versions'):
                        raise ReaderError(400, 'schema', 'note versions take exactly key= and versions=1 on a note kind')
                    return self._json(200, handler.note_versions(args['key']))
                uncached = args.get('uncached') == '1'
                paging = {name: args[name] for name in ('after', 'limit') if name in args} if kind == 'item-favorites' else {}
                revision = args.get('rev') if kind == 'item-favorites' or not uncached else None
                return self._json(200, handler.read(handler.shard_of(args), revision,
                                                    uncached=uncached, **paging))
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'marks are GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON mark request only')
            body = self._bounded_json(handler.body_limit)
            if kind == 'item-favorites':
                marks.bind_item_capture(lambda key, ref, label: self._item_capture(key, ref, label))
            try:
                return self._json(200, handler.write(handler.shard_of(body), body))
            finally:
                if kind == 'item-favorites':
                    marks.bind_item_capture(None)
        except marks.MarkError as error:
            body = {'schemaVersion': 1, 'status': error.status, 'error': str(error)}
            extra = getattr(error, 'payload', None)
            if extra:
                body.update(extra)
            headers = {'Retry-After': '5'} if error.status == 'mark_migration_pending' else None
            return self._json(error.code, body, headers=headers)
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except MarkMigrationPendingError as error:
            return self._mark_pending(error)
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': f'{kind} store write failed'})

    # @beacon[
    #   id=opc-pane@Handler._note_writer_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=POST /api/note-writer behind the /m origin guard, same-origin JSON only, exactly {schemaVersion 1, system, user, model, effort} within 8 MiB: Claude writes the note, ONE sealed one-shot Claude Code call on Dan's Max subscription (note_writer.write: the login selected for new work under the switch gate, no session persistence, no tools or MCP, never an API key), answering {schemaVersion 1, text, model, effort, account, seconds, usage, route} or {status, error} in plain words (409 a switch in progress, 504 past the time limit, 502 a CLI or route failure). The page going away (its Cancel, a closed window) ends the request's connection, and _client_gone then stops the call. Counted in MUTATION_PATHS, so start.sh restart waits for it. Tests inject server.note_writer.,
    # ]
    def _note_writer_route(self, query):
        """Claude writes the note: the page's prompt through one sealed subscription call; never writes a store."""
        try:
            self._claude_origin()
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'the note writer is POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON note-writer request only')
            args = self._bounded_json(note_writer.BODY_LIMIT)
            if (not isinstance(args, dict) or set(args) != {'schemaVersion', 'system', 'user', 'model', 'effort'}
                    or type(args['schemaVersion']) is not int or args['schemaVersion'] != 1
                    or not all(isinstance(args[k], str) for k in ('system', 'user', 'model', 'effort'))):
                raise ReaderError(400, 'schema', 'the note writer takes exactly schemaVersion 1, system, user, model and effort')
            write = getattr(self.server, 'note_writer', None) or note_writer.write
            reply = write(args['system'], args['user'], args['model'], args['effort'], gone=self._client_gone)
            return self._json(200, {'schemaVersion': 1, **reply})
        except note_writer.WriterError as error:
            if error.status == 'gone':
                return None  # nobody is listening any more
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})

    def _dictation_trace(self):
        """The page recorder's own trace riding on a chunk (X-Dictation-Trace: URI-encoded JSON object, at most 16 KiB),
        or None. Diagnostics only (Leg 3: the recorder writes its own trace to the server, Dan is never asked): an absent,
        oversized or unreadable one is ignored and never stops a transcription."""
        raw = self.headers.get('X-Dictation-Trace')
        if not raw or len(raw) > 16384:
            return None
        try:
            value = json.loads(unquote(raw))
        except (ValueError, TypeError):
            return None
        return value if isinstance(value, dict) else None

    # @beacon[
    #   id=opc-pane@Handler._dictation_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=🎙 behind the /m origin guard. GET /api/dictation answers whether dictation is set up (provider and model, never the key). POST takes one same-origin audio/wav recording within dictation.BODY_LIMIT (a strict Content-Length, no chunked body, no query) and answers {schemaVersion 1, text, provider, model, seconds, audioSeconds, saved} or {status, error, saved} in plain words (503 not set up, 400 not a usable WAV, 413 too long, 502 ElevenLabs, 504 its time). The page recorder's own trace may ride along in X-Dictation-Trace (_dictation_trace: kept beside the recording as pageTrace, ignored when unreadable, never a refusal). Counted in MUTATION_PATHS, so start.sh restart waits for it. Tests inject server.dictation.,
    # ]
    def _dictation_route(self, query):
        """🎙: the page's recording in, its words out; ElevenLabs and its key belong to dictation.py."""
        engine = getattr(self.server, 'dictation', None) or dictation
        try:
            self._claude_origin()
            if query:
                raise ReaderError(400, 'schema', '/api/dictation takes no query')
            if self.command == 'GET':
                return self._json(200, {'schemaVersion': 1, **engine.status()})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'dictation is GET or POST only')
            if self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'audio/wav':
                raise ReaderError(403, 'origin', 'same-origin audio/wav dictation only')
            length = self.headers.get('Content-Length', '')
            if (self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1
                    or not re.fullmatch(r'[0-9]{1,10}', length)):
                raise ReaderError(400, 'schema', 'a bounded Content-Length audio body is required')
            if int(length) > engine.BODY_LIMIT:
                raise ReaderError(413, 'body-limit', 'the recording is too large to transcribe in one go')
            data = self.rfile.read(int(length))
            if len(data) != int(length):
                raise ReaderError(400, 'schema', 'incomplete audio body')
            trace = self._dictation_trace()
            return self._json(200, {'schemaVersion': 1, **engine.transcribe(data, **({'trace': trace} if trace else {}))})
        except dictation.DictationError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error),
                                           'saved': error.saved})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error), 'saved': None})

    # @beacon[
    #   id=opc-pane@Handler._boom_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=POST /api/boom behind the shared origin guard retains the bridge's migration gate, read-only Room reads, fixed CLI routes and 202 receipts. Failures use structured error objects; migration pending retains HTTP 503 with Retry-After: 5. A gone page stops waiting without cancelling its child.,
    # ]
    def _boom_route(self, query):
        """💥 Boom keeps its bridge ownership and returns the shared structured HTTP failure envelope."""
        try:
            self._claude_origin()
            if self.command != 'POST':
                raise ToolError(405, 'Boom is POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ToolError(403, 'same-origin JSON Boom request only')
            bridge = getattr(self.server, 'boom', None) or _boom
            reply = bridge.answer(self._bounded_json(boom_bridge.BODY_LIMIT), gone=self._client_gone)
            if reply is None:
                return None  # nobody is listening any more; the child keeps its payload for the next ask
            return self._glimpse_json(*reply)
        except boom_bridge.BoomMigrationPending as error:
            # Retain Retry-After through the shared serializer: the migration refusal is not a lost operation.
            return self._json(503, {'schemaVersion': 1, 'status': 'error', 'code': error.detail_code,
                                    'error': str(error)}, headers={'Retry-After': '5'})
        except boom_bridge.BoomError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'error', 'error': str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'error', 'error': str(error)})

    # @beacon[
    #   id=opc-pane@Handler._tokens_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=POST /api/tokens behind the shared loopback/Serve origin guard, same-origin JSON only within pane_tokens.BODY_LIMIT: PaneTokens (server.tokens in tests, else the one _tokens) reads the usage ledger read-only off the request thread and the answer goes out under the 16 MiB final-wire convention (200 the answer plus servedAt/cacheHit; 502 a plain error; 400 a bad body). A page gone while waiting gets no answer. It never writes, and the existing GET /api/telemetry is another route.,
    # ]
    def _tokens_route(self, query):
        """📊 Tokens: the browser's body only; the ledger, its path and every query belong to pane_tokens."""
        try:
            self._claude_origin()
            if self.command != 'POST':
                raise ToolError(405, 'Tokens is POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ToolError(403, 'same-origin JSON Tokens request only')
            owner = getattr(self.server, 'tokens', None) or _tokens
            reply = owner.answer(self._bounded_json(pane_tokens.BODY_LIMIT), gone=self._client_gone)
            if reply is None:
                return None  # nobody is listening any more; the read finishes and is kept for the next ask
            return self._glimpse_json(*reply)
        except pane_tokens.TokensError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'error', 'error': str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'error', 'error': str(error)})

    # @beacon[
    #   id=opc-pane@Handler._standing_agents_route,
    #   slice_labels=opc-pane,opc-app-surface,
    #   kind=ast,
    #   comment=Guarded standing-role status from AppRoomHub health and holder RAM, plus the independent inbox-log child; GET and optional refresh preserve existing envelopes and final wire bounds. Status never launches an oc.sh child or an engine reader here; unreadable health remains unavailable. A departed page gets no answer.,
    # ]
    def _standing_agents_route(self, path, query):
        """🎛️ 📥 Standing agents: fixed readings only; the commands and children belong to standing_agents."""
        try:
            self._claude_origin()
            log = path == "/api/standing-agents/inbox-log"
            if path != "/api/standing-agents" and not log:
                raise ToolError(404, "unknown standing-agents route")
            if self.command != "GET":
                raise ToolError(405, "standing agents are GET only")
            try:
                q = parse_qs(query, strict_parsing=True, max_num_fields=4) if query else {}
            except ValueError:
                raise ToolError(400, "invalid standing-agents query") from None
            allowed = {"refresh", "since"} if log else {"refresh"}
            if set(q) - allowed or any(len(v) != 1 for v in q.values()) or q.get("refresh", ["1"]) != ["1"]:
                raise ToolError(400, "standing agents take only refresh=1" + (" and since=24h|7d|all" if log else ""))
            owner = getattr(self.server, "standing_agents", None) or _standing
            if log:
                reply = owner.inbox_log(q.get("since", ["24h"])[0], refresh="refresh" in q, gone=self._client_gone)
            else:
                reply = owner.status(refresh="refresh" in q, gone=self._client_gone)
            if reply is None:
                return None  # nobody is listening any more; the reading is kept for the next ask
            return self._glimpse_json(*reply)
        except standing_agents.StandingError as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})

    # @beacon[
    #   id=opc-pane@Handler._desk_history_route,
    #   slice_labels=opc-pane,opc-memory,
    #   kind=ast,
    #   comment=GET /api/desk/history with since=1h|6h|24h|7d|all or id=DR-YYYYMMDD-NNN and optional refresh=1 for View's Desk decisions. The id branch reads only that ruling; window reads retain their owner. Keeps the shared loopback/Serve origin guard, GET-only handling and 16 MiB final-wire convention; 200 the rulings, 502 a plain error, 400 a bad query, 405 another method. Never writes a ruling; a gone page gets no answer.,
    # ]
    def _desk_history_route(self, query):
        """⚖️ The Desk's decisions: one window or one ruling; the child belongs to desk_history."""
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ToolError(405, "the Desk's history is GET only")
            try:
                q = parse_qs(query, strict_parsing=True, max_num_fields=4) if query else {}
            except ValueError:
                raise ToolError(400, "invalid Desk history query") from None
            if (set(q) - {"since", "id", "refresh"} or any(len(v) != 1 for v in q.values())
                    or q.get("refresh", ["1"]) != ["1"] or ("id" in q and "since" in q)):
                raise ToolError(400, "the Desk's history takes since=1h|6h|24h|7d|all or id=DR-YYYYMMDD-NNN, and refresh=1")
            owner = getattr(self.server, "desk_history", None) or _desk
            if "id" in q:
                reply = owner.history(id=q["id"][0], refresh="refresh" in q, gone=self._client_gone)
            else:
                reply = owner.history(q.get("since", ["24h"])[0], refresh="refresh" in q, gone=self._client_gone)
            if reply is None:
                return None  # nobody is listening any more; the reading is kept for the next ask
            return self._glimpse_json(*reply)
        except desk_history.DeskHistoryError as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})

    # @beacon[
    #   id=opc-pane@Handler._desk_explain_route,
    #   slice_labels=opc-pane,opc-memory,
    #   kind=ast,
    #   comment=POST /api/desk/explain behind the shared origin and same-origin JSON guards. Exactly schemaVersion 1 and one id go to the existing DeskHistory owner and fixed report command; no extra body limit or deadline. CLI exit-1 refusals remain readable 200 replies; a gone page stops waiting without cancelling the start. The route holds the existing quiet-restart boundary.,
    # ]
    def _desk_explain_route(self, query):
        """Ask the Desk for a report, never for an arbitrary command or a ruling change."""
        try:
            self._claude_origin()
            if self.command != 'POST':
                raise ToolError(405, "the Desk's report action is POST only")
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ToolError(403, "same-origin JSON Desk report request only")
            body = self._bounded_json(None)
            if (not isinstance(body, dict) or set(body) != {'schemaVersion', 'id'}
                    or type(body.get('schemaVersion')) is not int or body['schemaVersion'] != 1
                    or not isinstance(body.get('id'), str)):
                raise ToolError(400, "the Desk's report action takes schemaVersion 1 and one ruling id")
            owner = getattr(self.server, 'desk_history', None) or _desk
            reply = owner.explain(body['id'], gone=self._client_gone)
            if reply is None:
                return None  # the command continues; the page no longer waits for it
            return self._glimpse_json(*reply)
        except desk_history.DeskHistoryError as error:
            return self._json(error.code, {'schemaVersion': 1, 'ok': False, 'error': str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {'schemaVersion': 1, 'ok': False, 'error': str(error)})

    # @beacon[
    #   id=opc-pane@Handler._backup_status_route,
    #   slice_labels=opc-pane,opc-backup,
    #   kind=ast,
    #   comment=GET /api/backup/status (the 💾 backup warning box's reading) behind the shared loopback/Serve origin guard, GET only, no query: backup_status.BackupStatus (server.backup_status in tests, else the one _backup) reads oc.sh backup status --json and History's capture state through children off the request thread; 200 with the reading (ok false when it could not be read), 400 a query, 405 another method. A page gone while waiting gets no answer.,
    # ]
    def _backup_status_route(self, query):
        """💾 The backup's state for the warning box: one fixed reading; the children belong to backup_status."""
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ToolError(405, "the backup status is GET only")
            if query:
                raise ToolError(400, "the backup status takes no query")
            owner = getattr(self.server, "backup_status", None) or _backup
            reply = owner.status(gone=self._client_gone)
            if reply is None:
                return None  # nobody is listening any more; a good reading is kept for the next ask
            return self._json(*reply)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})

    # @beacon[
    #   id=opc-pane@Handler._native_status_route,
    #   slice_labels=opc-pane,opc-runtime-compat,
    #   kind=ast,
    #   comment=GET /api/native/status (the 🧬 runtime-compatibility title-bar item's reading) beside /api/backup/status, behind the same loopback/Serve origin guard, GET only, no query: native_status.NativeStatus (server.native_status in tests, else the one _native) runs oc.sh native status --json through the newest published scripts/oc.sh off the request thread; 200 with the reading (ok false when it could not be read), 400 a query, 405 another method. A page gone while waiting gets no answer.,
    # ]
    def _native_status_route(self, query):
        """🧬 Runtime compatibility for the title-bar item: one fixed reading; the child belongs to native_status."""
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ToolError(405, "the native status is GET only")
            if query:
                raise ToolError(400, "the native status takes no query")
            owner = getattr(self.server, "native_status", None) or _native
            reply = owner.status(gone=self._client_gone)
            if reply is None:
                return None  # nobody is listening any more; a good reading is kept for the next ask
            return self._json(*reply)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})

    # @beacon[
    #   id=opc-pane@Handler._neon_sessions_route,
    #   slice_labels=opc-pane,opc-neon-host,
    #   kind=ast,
    #   comment=GET /api/neon/sessions runs oc.sh neon_switch quiet --json through the shared child runner without cache or timeout and projects the machine quiet reading (optionally enriched from health.lifecycle.neon.live, ClaudeList snapshot or keyed host select, and local program cards, which never decide counts or sign-in safety) into the App UI's Neon sign-in counter schema. Distinct live execution ids count sessions with each unidentified process counted separately; safe to sign in requires verdict yes (zero agy processes, zero login holders, complete scan); incomplete or non-process-quiet readings return 502 unavailable, never zero.,
    # ]
    def _neon_sessions_route(self, query):
        """One deliberate machine quiet reading: sessions count identities, while sign-in requires quiet yes."""
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ToolError(405, "Neon session counts are GET only")
            if query:
                raise ToolError(400, "Neon session counts take no query")
            runner = getattr(self.server, "neon_sessions_runner", standing_agents.run_child)
            code, out, _ = runner(["bash", str(HERE.parent / "scripts" / "oc.sh"),
                                   "neon_switch", "quiet", "--json"], HERE.parent, timeout=None)
            # Production uses _claude_reader; unit tests injecting neon_sessions_runner without claude_reader stay offline.
            if hasattr(self.server, "claude_reader"):
                facade = self.server.claude_reader
            elif hasattr(self.server, "neon_sessions_runner"):
                facade = None
            else:
                facade = _claude_reader
            reading = _neon_sessions_from_quiet(
                code, out,
                enricher=getattr(self.server, "neon_sessions_enricher", None),
                facade=facade,
                program_cards=getattr(self.server, "program_cards", _program_cards),
            )
            return self._glimpse_json(200, reading)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})
        except OSError:
            return self._json(502, {"schemaVersion": 1, "ok": False, "error": "Neon session count unavailable: the census could not run"})

    # @beacon[
    #   id=opc-pane@Handler._claude_open_sessions_route,
    #   slice_labels=opc-pane,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=GET /api/claude/open-sessions runs unbog show --json through the existing child runner for each deliberate title-bar press, without cache or timeout. It reuses the host's paged live inventory, never a new host API or process census; origin and complete-reading checks preserve unavailable rather than an invented zero.,
    # ]
    def _claude_open_sessions_route(self, query):
        """Fresh public Claude census, separate from the cached conversation list and all controls."""
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ToolError(405, "Claude session counts are GET only")
            if query:
                raise ToolError(400, "Claude session counts take no query")
            runner = getattr(self.server, "claude_sessions_runner", standing_agents.run_child)
            code, out, _ = runner(["bash", str(HERE.parent / "scripts" / "oc.sh"),
                                   "unbog", "show", "--json"], HERE.parent, timeout=None)
            try:
                reading = json.loads(out)
            except (ValueError, TypeError):
                reading = None
            if (code != 0 or not isinstance(reading, dict) or reading.get("schemaVersion") != 1
                    or reading.get("ok") is not True or type(reading.get("count")) is not int
                    or reading["count"] < 0 or not isinstance(reading.get("sessions"), list)
                    or len(reading["sessions"]) != reading["count"]
                    or not all(isinstance(row, dict) and isinstance(row.get("execution_id"), str)
                               and isinstance(row.get("label"), str) for row in reading["sessions"])
                    or len({row["execution_id"] for row in reading["sessions"]}) != reading["count"]):
                raise ToolError(502, "Claude session count unavailable: the census did not return a complete reading")
            return self._glimpse_json(200, reading)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})
        except OSError:
            return self._json(502, {"schemaVersion": 1, "ok": False, "error": "Claude session count unavailable: the census could not run"})

    # @beacon[
    #   id=opc-pane@_program_shape_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET /api/program-shape?program=CORE (spec VXED27 §25 MA, on Conversation view's terms WYIEQK): one program's shape for a pinned Running card, Meta's program(p, shape=True).shape through program_shape.read (the server's program_shape in tests); same origin, GET only, one six-character core; 404 no such program, 413 past its bound (never cropped), 503 Meta unreadable. Read-only: no store write, no timer, no inventory walk.,
    # ]
    def _program_shape_route(self, query):
        """A pinned Running card's program shape: Meta's answer for one program core, read-only (program_shape)."""
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ToolError(405, "the program shape is GET only")
            try:
                q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=1) if query else {}
            except ValueError:
                q = None
            core = (q or {}).get("program") or []
            if not q or set(q) != {"program"} or len(core) != 1 or not re.fullmatch(r"[A-Z0-9]{6}", core[0]):
                raise ToolError(400, "the program shape takes one program=CORE (six capitals or digits)")
            from engine.meta import NoSuchProgram
            reader = getattr(self.server, "program_shape", None) or program_shape.read
            try:
                shape = reader(core[0])
            except NoSuchProgram as error:
                return self._json(404, {"schemaVersion": 1, "status": "missing", "error": str(error)})
            except program_shape.TooLarge as error:
                return self._json(413, {"schemaVersion": 1, "status": "response-limit", "error": str(error)})
            except Exception as error:  # noqa: BLE001 — Meta unreadable: said, never an empty shape
                return self._json(503, {"schemaVersion": 1, "status": "unavailable",
                                        "error": f"Meta could not answer: {type(error).__name__}"})
            return self._json(200, shape)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "status": "error", "error": str(error)})

    def _client_gone(self):
        """Nonblocking poll/peek at any descriptor: True if the page's connection has EOF or the check fails."""
        try:
            readable = select.POLLIN | select.POLLRDNORM | select.POLLRDBAND | select.POLLHUP | select.POLLERR
            poller = select.poll()
            poller.register(self.connection, readable)
            events = poller.poll(0)
            ready = events[0][1] if events else 0
            if ready & select.POLLNVAL:
                return True
            return bool(ready & readable) and self.connection.recv(1, socket.MSG_PEEK) == b''
        except (OSError, ValueError):
            return True

    def _command_read(self, reader, method, *args, **kwargs):
        """Run one item read as a command, not an observation (CV-150).

        Binds start_check to stay, so a departed viewer does not skip a star (its pages and a
        Claude call's snapshot), a note-context read or a Show locate. Does not take reader.lock:
        History's lock is non-reentrant and is taken inside the read. Ordinary viewer routes
        still use _observation.
        """
        operation = getattr(reader, '_operation', None)
        previous = getattr(operation, 'start_check', None) if operation is not None else None
        if operation is not None:
            operation.start_check = lambda: True
        try:
            return method(*args, **kwargs)
        finally:
            if operation is not None:
                operation.start_check = previous

    # @beacon[
    #   id=opc-pane@Handler._item_read_page,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Command read for star capture, note-context and Show-locate. A departed viewer is not skipped (CV-150); ordinary viewer page routes still use the observation skip. No snapshots or writes.,
    # ]
    def _item_read_page(self, backend, address, start=None, *, cursor=None, file_epoch=None):
        """Addressed events for a star, a note context or a Show locate: a command, not an observation."""
        params = {'cursor': cursor, 'fileEpoch': file_epoch} if cursor else {'fromSeq': start}
        if backend in ('claude', 'antigravity'):
            claude = getattr(self.server, 'claude_reader', _claude_reader)
            return self._command_read(claude, claude.events, sessionRef=address[0], scopeRef=address[1], **params)
        if backend == 'opencode':
            reader = getattr(self.server, 'opencode_conversation', _opencode_conversation)
            return self._command_read(reader, reader.events, id=address[0], **params)
        archive = getattr(self.server, 'history_archive', _history_archive)
        return self._command_read(archive, archive.route, '/api/history/events', urlencode({'key': address[0], **params}))

    # @beacon[
    #   id=opc-pane@Handler._item_capture,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Reads one newly starred item through item_reader (capture_item adapts the Library body). The ref is a hint: an expired handle is relocated through the live reader, then History, before any failure. A call starred from a History row still takes the live snapshot while one exists, else the labelled preview. Its pages and a live Claude call's snapshot are command reads (_command_read), so a star that reached the server survives its page leaving.,
    # ]
    def _item_capture(self, key, ref, label):
        """Read one starred item by its key. The ref only says where to look first."""
        claude = getattr(self.server, 'claude_reader', _claude_reader)
        opencode = getattr(self.server, 'opencode_conversation', _opencode_conversation)

        def read_snapshot(backend, address, page, call):
            if backend == 'history':
                # History holds an archived call's one-line preview: the live copy holds the whole call while it exists.
                live = self._item_live_reader(key)
                try:
                    return live_snapshot(key, *live, self._item_read_page, read_snapshot) if live else None
                except ReaderError:
                    return None
            try:
                if backend in ('claude', 'antigravity'):
                    # A command like the item page read (CV-150): a departed page does not skip a delivered star's snapshot.
                    return self._command_read(claude, claude.snapshot, call['callRef'], page['fileEpoch'])
                return opencode.snapshot(id=address[0], callRef=call['callRef'], fileEpoch=page['fileEpoch'])
            except ReaderError as error:
                if error.code == 413:
                    raise CaptureError(413, 'body-limit', str(error)) from error
                raise

        backend, address, _seq = item_keys.read_ref(ref)
        session = item_keys.parse(key)[0]
        candidates = []
        live = self._item_live_reader(key)
        if live and (live[0], tuple(live[1])) != (backend, tuple(address)):
            candidates.append(live)
        history = ('history', [session])
        if (history[0], tuple(history[1])) != (backend, tuple(address)):
            candidates.append(history)
        try:
            return capture_item(key, ref, self._item_read_page, read_snapshot, label=label, candidates=candidates)
        except ValueError as error:
            raise CaptureError(400, 'schema', str(error)) from error
        except HistoryRequestGone:
            raise CaptureError(409, 'stale', 'the request ended before the item was read') from None
        except ReaderError as error:
            raise CaptureError(409 if error.code in (404, 409) else error.code, error.status,
                               'the item could not be read again (' + str(error) + '); reopen its conversation and star it there') from error

    # @beacon[
    #   id=opc-pane@Handler._item_note_context,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET /api/item-stars/note-context: one read-only source for notes and Replies. A starred key uses its saved first copy; an unstarred ref uses _item_capture with relocation and no store write. Live first, else History. subject=whole keeps the message whole; surroundings=whole also reads the complete later prose for a Reply sent to the current Manager. The source is still the replied-in conversation. Session notes and ordinary item context keep their existing read modes.,
    # ]
    def _item_note_context(self, store, query):
        """The noted item and its own conversation around it, or a noted session's whole conversation, cut for a note's
        Refine; never writes."""
        try:
            q = parse_qs(query, strict_parsing=True, keep_blank_values=True)
            if 'key' not in q or not set(q) <= {'key', 'ref', 'subject', 'historyMode', 'budgetBytes', 'surroundings'} or \
                    any(len(v) != 1 or not v[0] or len(v[0]) > 12000 for v in q.values()) or q.get('subject', ['whole'])[0] != 'whole':
                raise ValueError()
            key, mode, budget = q['key'][0], q.get('historyMode', ['whole'])[0], q.get('budgetBytes', ['51200'])[0]
            ref, whole = q.get('ref', [None])[0], 'subject' in q
            session = key[len('session:'):] if key.startswith('session:') else None
            whole_conversation = 'surroundings' in q
            if whole_conversation and (q['surroundings'] != ['whole'] or not whole or session is not None or mode != 'whole'):
                raise ValueError()
            if session is None:
                item_keys.parse(key)
            elif not item_keys.SESSION.fullmatch(session):
                raise ValueError()
            if mode not in ('whole', 'budgeted') or not re.fullmatch(r'[0-9]{4,6}', budget) or not 5 * 1024 <= int(budget) <= 400 * 1024:
                raise ValueError()
        except (ValueError, TypeError):
            raise ReaderError(400, 'schema', 'note-context takes key (item:… or session:…), ref (an unstarred item), subject whole (a message uncut), historyMode whole|budgeted and budgetBytes 5–400 KiB; surroundings whole requires a whole item and whole history') from None
        if session is not None:
            live = self._session_live_reader(session)
            candidates = ([live] if live else []) + [('history', [session])]
            try:
                reply = note_context.session(candidates, self._item_read_page, mode, int(budget))
            except HistoryRequestGone:
                raise ReaderError(409, 'stale', 'the request ended before the conversation was read') from None
            return self._note_context_reply(key, reply)
        entry, _ = store.get(key)
        if entry is not None:
            body = store.body(key)
        elif ref is None:
            raise ReaderError(404, 'missing', 'no saved item for that key')
        else:
            # A turn that was never starred (a reply): read it fresh through its row's ref, as a star would, and store nothing.
            try:
                entry, body = self._item_capture(key, ref, None)
            except CaptureError as error:
                raise ReaderError(error.code, error.status, str(error)) from error
        live = self._item_live_reader(key)
        candidates = ([live] if live else []) + [('history', [item_keys.parse(key)[0]])]
        try:
            reply = note_context.build(key, entry, body, candidates, self._item_read_page, mode, int(budget), whole,
                                       whole_conversation=whole_conversation)
        except HistoryRequestGone:
            raise ReaderError(409, 'stale', 'the request ended before the conversation was read') from None
        return self._note_context_reply(key, reply)

    def _note_context_reply(self, key, reply):
        data = json.dumps({'schemaVersion': 1, 'key': key, **reply, 'readAt': int(time.time() * 1000)},
                          ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(data) > TOOL_UPSTREAM_LIMIT:
            raise ReaderError(413, 'response-limit', "this note's conversation exceeds 16 MiB; choose Budgeted history")
        return self._send(200, data)

    def _item_live_reader(self, key):
        """(backend, address) of an item's live conversation, or None: OpenCode by session id, Claude by its transcript file."""
        return self._session_live_reader(item_keys.parse(key)[0])

    def _session_live_reader(self, session):
        """(backend, address) of a session's live conversation (its canonical session key), or None."""
        if session.startswith('opencode:'):
            return 'opencode', [session.split(':', 1)[1]]
        if session.startswith('antigravity:agy-'):
            uid = session[len('antigravity:agy-'):]
            reader = getattr(self.server, 'claude_reader', _claude_reader)
            address = reader.live_address(uid, None, backend='antigravity') if isinstance(reader, ClaudeFacade) else None
            return ('antigravity', address) if address else None
        uuid, _, agent = session[len('claude:cc-'):].partition('/agent-')
        address = getattr(self.server, 'claude_reader', _claude_reader).live_address(uuid, agent or None)
        return ('claude', address) if address else None

    # @beacon[
    #   id=opc-pane@Handler._item_resolve,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Read-only Show-in-conversation resolver: discover live and History copies (a Claude forget tombstone is not live), or locate the stamped key through every page of the exact destination reader and return its own seq and epoch. History discovery also projects the archived row's recorded role and known program, never a Send claim. Saved positions are never transferred between reader addresses; stars and stores stay untouched.,
    # ]
    def _item_resolve(self, store, key, reader=None):
        """Discover the conversation's copies, or find its exact item in the page's chosen destination reader.

        A key-only request retains the existing discovery envelope; its seq is historical evidence only.
        With reader={backend,address}, seq is freshly located in that reader, never borrowed from the star.
        """
        session, _, _ = item_keys.parse(key)
        claude = getattr(self.server, 'claude_reader', _claude_reader)
        trimmed = False
        if session.startswith('claude:') and (reader is None or reader['backend'] == 'claude'):
            execution = session[len('claude:'):].split('/agent-', 1)[0]
            try:
                records = claude._inventory_call('list', execution_ids=[execution], summary=True)
                trimmed = any(r.get('execution_id') == execution and (r.get('archived') or {}).get('by') == 'forget'
                              for r in records)
            except ReaderError:
                pass  # A host outage does not make an independently readable native transcript unavailable.
        if reader is not None:
            answer = {'schemaVersion': 1, 'key': key, 'session': session, 'reader': reader, 'seq': None,
                      'available': False, 'complete': False, 'trimmed': trimmed}
            if trimmed and reader['backend'] == 'claude':
                return answer  # The host retains this row for 14 days, after deleting its transcript and run folder.
            try:
                answer.update(locate_item(key, reader['backend'], reader['address'], self._item_read_page), available=True)
            except HistoryRequestGone:
                answer.update(available=False, status='stale', error='the request ended before the item was located')
            except ReaderError as error:
                answer.update(status=error.status, error=str(error))
            return answer
        entry, _ = store.get(key)
        answer = {'schemaVersion': 1, 'key': key, 'session': session, 'seq': entry.get('seq') if entry else None,
                  'live': None, 'history': None, 'trimmed': trimmed}
        if session.startswith('opencode:'):
            sid = session.split(':', 1)[1]
            try:
                getattr(self.server, 'opencode_conversation', _opencode_conversation)._metadata(sid)
                answer['live'] = {'backend': 'opencode', 'id': sid}
            except ReaderError:
                pass
        elif session.startswith('antigravity:agy-'):
            uid = session[len('antigravity:agy-'):]
            answer['live'] = {'backend': 'antigravity', 'executionId': 'agy-' + uid, 'uuid': uid,
                              'agentId': None, 'verified': False}
        elif not trimmed:
            uuid, _, agent = session[len('claude:cc-'):].partition('/agent-')
            answer['live'] = {'backend': 'claude', 'executionId': 'cc-' + uuid, 'uuid': uuid, 'agentId': agent or None,
                              'verified': False}
        try:
            answer['history'] = self._history_copy(session)
        except ReaderError:
            pass
        return answer

    def _seal_block(self):
        """Delegate the unchanged seal block to its owner, shared with the snapshot builder."""
        return pane_program_cards.seal_block(self.server, default_queue=_seal_queue, default_scan=_seal_scan)

    def _pauses(self, cards, pins, evidence, core=None):
        """Delegate the unchanged Program Core pause read to the builder's shared input owner."""
        return pane_program_cards.pauses(self.server, cards, pins, evidence, core,
                                         default_reader=_pause_reader, default_scan=_seal_scan)

    def _prog_migration_pending(self, error):
        """The one cutover refusal: HTTP 503 + Retry-After 5, never an empty cards/queue/sealed answer."""
        body = json.dumps(
            {'schemaVersion': 1, 'status': 'prog_migration_pending',
             'error': {'code': 'prog_migration_pending', 'message': str(error)}},
            ensure_ascii=False, separators=(',', ':'),
        ).encode('utf-8')
        self.send_response(503)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Retry-After', '5')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)
            self._reply_bytes = (getattr(self, '_reply_bytes', None) or 0) + len(body)

    # @beacon[
    #   id=opc-pane@Handler._program_seal_route,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=The /m-guarded seal route: GET the queue from prog_records(kind='seal_request') via the SQLite SealQueue; POST queues Seal, Release or Revoke release (single or batch), ⏸ Pause or ▶ Unpause (U03: one program, never a batch), an Unseal/Undo (a still-queued seal of the core cancels out), cancels not-started entries, resumes after the queue's own pause or forgets shown rows. ProgNotMigrated before records_migrated_at answers HTTP 503 prog_migration_pending with Retry-After: 5 and zero cards/queue/sealed keys, never an empty queue. It never runs a script itself: the one SealQueue worker does.,
    # ]
    def _program_seal_route(self, query):
        """Seal, Release, Pause, their Undo, Cancel, Resume and Dismiss through the one queue; same-origin JSON only."""
        try:
            self._claude_origin()
            queue = getattr(self.server, 'seal_queue', None) or _seal_queue
            if queue is None:
                raise ReaderError(503, 'unavailable', 'the seal queue is not running')
            if self.command == 'GET':
                if query:
                    raise ReaderError(400, 'schema', 'the seal queue takes no query')
                scan = getattr(self.server, 'seal_scan', None) or _seal_scan
                return self._json(200, {'schemaVersion': 1, **self._seal_block(),
                                        'scan': scan.status() if scan else None})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'program seal is GET or POST')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON seal request only')
            args = self._bounded_json(TOOL_UPSTREAM_LIMIT)
            if not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1:
                raise ReaderError(400, 'schema', 'a seal request needs schemaVersion 1')
            action = args.get('action')
            try:
                if action in ('seal', 'release', 'release_revoke', 'pause', 'unpause'):
                    items = args.get('items')
                    if not isinstance(items, list) or not items or len(items) > 1000:
                        raise ValueError(f'{action} needs 1-1000 items')
                    result = {'queued': queue.submit(items, via=args.get('via'), batch=bool(args.get('batch')),
                                                     action=action)}
                elif action == 'unseal':
                    cores = args.get('cores')
                    if not isinstance(cores, list) or not cores or len(cores) > 1000:
                        raise ValueError('unseal needs 1-1000 cores')
                    result = {'unseal': queue.unseal([program_card_core(core) for core in cores], via=args.get('via'))}
                elif action == 'cancel':
                    ids, batch = args.get('ids') or [], args.get('batch')
                    if not isinstance(ids, list) or (batch is not None and not isinstance(batch, str)):
                        raise ValueError('cancel needs ids or a batch')
                    result = {'cancelled': queue.cancel(set(map(str, ids)), batch)}
                elif action == 'resume':
                    result = {'resumed': queue.resume()}
                elif action == 'dismiss':
                    ids = args.get('ids')
                    if not isinstance(ids, list):
                        raise ValueError('dismiss needs ids')
                    result = {'dismissed': queue.dismiss(set(map(str, ids)))}
                else:
                    raise ValueError('action must be seal, unseal, release, release_revoke, pause, unpause, cancel, '
                                     'resume or dismiss')
            except (ValueError, TypeError, QueueError) as error:
                raise ReaderError(400, 'schema', str(error)) from error
            self._committed_event_id = queue.last_committed_event_id
            get_hub().refresh_domain_sync(self._committed_event_id)
            return self._json(200, {'schemaVersion': 1, **result, **self._seal_block()})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'request', 'error': str(error)})
        except ProgNotMigrated as error:
            return self._prog_migration_pending(error)
        except OSError:
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'seal queue unavailable'})

    # @beacon[
    #   id=opc-pane@Handler._program_cards_route,
    #   slice_labels=opc-pane,opc-marks,opc-programs,
    #   kind=ast,
    #   comment=The guarded local card API reads the one builder publication by revision and at most 100 cores per page; its seals share that revision and no request joins evidence. Before any read (including ?core= and /progress) require_prog_migrated proves prog_meta['records_migrated_at'], and ProgNotMigrated answers HTTP 503 prog_migration_pending with Retry-After: 5, never the builder's initial empty publication. Clear all uses the published group and never clears a paused program. Deliberate fresh alone heals through Workflowy and wakes the same builder; progress stays local. Lossless Clear/restar and full-entry Undo retain operationId reconciliation and never seal. A departed response client is not a store failure.,
    # ]
    def _program_cards_route(self, path, query):
        """Revisioned card pages, local progress, one bounded fresh read, and lossless Clear/Undo."""
        try:
            self._claude_origin()
            evidence = getattr(self.server, 'session_universe', _session_universe)
            pins = getattr(self.server, 'session_pins', None) or evidence.pins
            cards = getattr(self.server, 'program_cards', _program_cards)
            if path == '/api/program-cards':
                if self.command != 'GET':
                    raise ReaderError(405, 'method', 'program cards is GET only')
                try:
                    q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True)
                    if any(len(v) != 1 or not v[0] for v in q.values()):
                        raise ValueError('card query fields must have one nonempty value')
                    if 'core' in q:
                        if set(q) - {'core', 'fresh'}:
                            raise ValueError('one core and optional fresh=1')
                        core = program_card_core(q['core'][0])
                    else:
                        if set(q) - {'rev', 'after', 'limit'}:
                            raise ValueError('cards take rev=, after= and limit=, or one core and optional fresh=1')
                        core = None
                    if 'fresh' in q and q['fresh'] != ['1']:
                        raise ValueError('fresh must be 1')
                    builder = self.server.program_card_snapshot
                    page = {name: q[name][0] for name in ('rev', 'after', 'limit') if name in q}
                    if 'limit' in page and (not page['limit'].isascii() or not page['limit'].isdigit() or int(page['limit']) < 1):
                        raise ValueError('limit must be a positive integer')
                except ValueError as error:
                    raise ReaderError(400, 'schema', str(error)) from error
                pane_program_cards.require_prog_migrated(
                    getattr(getattr(self.server, 'seal_queue', None), '_store', None))
                checked = None
                if 'fresh' in q:
                    checked = pane_program_cards.fresh(cards, core,
                                getattr(self.server, 'glimpse_client_factory', GlimpseClient))
                    if checked == 'checked':
                        get_hub().refresh_cards_sync()
                        builder.refresh(wait=True)
                answer = builder.read(core=core, **page)
                if checked is not None:
                    answer['fresh_status'] = checked
                return self._json(200, answer)
            if path == '/api/program-cards/progress':
                if self.command != 'GET':
                    raise ReaderError(405, 'method', 'program progress is GET only')
                try:
                    q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True)
                    if set(q) != {'cores'} or len(q['cores']) != 1:
                        raise ValueError('one cores value is required')
                    cores = list(dict.fromkeys(program_card_core(core) for core in q['cores'][0].split(','))) if q['cores'][0] else []
                    if len(cores) > 64:
                        raise ValueError('at most 64 cores')
                except ValueError as error:
                    raise ReaderError(400, 'schema', str(error)) from error
                pane_program_cards.require_prog_migrated(
                    getattr(getattr(self.server, 'seal_queue', None), '_store', None))
                return self._json(200, pane_program_cards.progress(cards, cores))
            if path not in ('/api/program-cards/clear', '/api/program-cards/restore'):
                raise ReaderError(404, 'missing', 'unknown card route')
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'clear and restore are POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON card change only')
            args = self._bounded_json(TOOL_UPSTREAM_LIMIT)
            if not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1:
                raise ReaderError(400, 'schema', 'a card change needs schemaVersion 1')
            try:
                given = args.pop('operationId', None)
                if given is not None and (not isinstance(given, str) or not given or len(given) > 4096):
                    raise ValueError('operationId is nonempty text of at most 4096 characters')
                operation = given or uuid.uuid4().hex
                if path.endswith('/clear'):
                    if set(args) == {'schemaVersion', 'group'} and args['group'] == 'forgettable':
                        # The same publication as the cards answer, its pauses included; no second join.
                        cores = self.server.program_card_snapshot.forgettable()
                    elif set(args) == {'schemaVersion', 'cores'} and isinstance(args['cores'], list):
                        cores = [program_card_core(core) for core in args['cores']]
                    else:
                        raise ValueError('clear needs group forgettable or cores')
                    removed = pins.remove_many('program:' + core for core in cores)
                    self._committed_event_id = pins.last_event_id
                    get_hub().refresh_domain_sync(self._committed_event_id)
                    # A lost reply's evidence: requested cores this call did not remove because an earlier
                    # clear or unstar had already made them inactive; their whole retained entries still
                    # serve an exact Undo. Repeating the operationId reconciles against that same evidence.
                    held = get_hub().retained_program_stars(['program:' + core for core in cores
                                                            if 'program:' + core not in removed])
                    result = {'operationId': operation,
                              'cleared': [{'core': key[len('program:'):], **entry} for key, entry in removed.items()],
                              'reconciled': [{'core': key[len('program:'):], **entry} for key, entry in held.items()]}
                else:
                    if set(args) != {'schemaVersion', 'cleared'} or not isinstance(args['cleared'], list):
                        raise ValueError('restore needs the cleared list')
                    entries = {}
                    for entry in args['cleared']:
                        if not isinstance(entry, dict) or 'core' not in entry:
                            raise ValueError('a cleared entry needs core and pinned_at')
                        core = program_card_core(entry['core'])
                        entries['program:' + core] = {key: value for key, value in entry.items() if key != 'core'}
                    restored = pins.restore(entries)
                    result = {'operationId': operation,
                              'restored': [{'core': key[len('program:'):], **entry} for key, entry in restored.items()]}
                self._committed_event_id = pins.last_event_id
                get_hub().refresh_domain_sync(self._committed_event_id)
                self.server.program_card_snapshot.refresh()
                return self._json(200, {'schemaVersion': 1, **result,
                                       'pins': get_hub().marks_document("stars")["entries"]})
            except (ValueError, TypeError) as error:
                raise ReaderError(400, 'schema', str(error)) from error
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'request', 'error': str(error)})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return  # The answer's client left; do not relabel it as a store failure.
        except ProgNotMigrated as error:
            return self._prog_migration_pending(error)
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'card or pin store unavailable'})

    # @beacon[
    #   id=opc-pane@Handler._view_roots_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The guarded Recent-roots alias keeps store-only GET and history metadata operations; C8 note/removal writes preserve exact versions without touching trails or use clocks. GET key with versions=1 queries recovery without a visit. Describe keeps its cache-only request-local metadata reader and never changes note state.,
    # ]
    def _view_roots_route(self, query):
        """View's recent roots: one shared list for every View page, read whole, changed one op at a time."""
        store = getattr(self.server, 'view_roots', None) or _view_roots
        try:
            self._claude_origin()
            if self.command == 'GET' and query:
                try:
                    q = parse_qs(query, strict_parsing=True, keep_blank_values=True)
                    if set(q) not in ({'key'}, {'key', 'versions'}) or len(q['key']) != 1 or ('versions' in q and q['versions'] != ['1']):
                        raise ValueError()
                except ValueError:
                    raise ReaderError(400, 'schema', 'recent roots take no query, or one key=<root key>') from None
                try:
                    if 'versions' in q:
                        return self._json(200, store.note_versions(q['key'][0]))
                    return self._json(200, store.read(q['key'][0]))
                except ViewRootMissing as error:
                    return self._json(404, {**store.read(), 'status': 'missing', 'error': str(error)})
                except ValueError as error:
                    raise ReaderError(400, 'schema', str(error)) from error
            if query:
                raise ReaderError(400, 'schema', 'recent roots take no query')
            if self.command == 'GET':
                return self._json(200, store.read())
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'recent roots are GET or POST only')
            if self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON change only')
            args = self._bounded_json(VIEW_ROOTS_BODY_LIMIT)
            try:
                if isinstance(args, dict) and args.get('op') == 'describe':
                    metadata = _view_root_metadata(getattr(self.server, 'glimpse_client_factory', GlimpseClient))
                    return self._json(200, store.describe(args, metadata))
                return self._json(200, store.apply(args))
            except ViewRootMissing as error:
                return self._json(404, {**store.read(), 'status': 'missing', 'error': str(error)})
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except MarkMigrationPendingError as error:
            return self._mark_pending(error)
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'write-failure', 'error': 'recent roots could not be saved'})

    # @beacon[
    #   id=opc-pane@Handler._claude_accounts_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Public selector and login health reads. Strict same-origin JSON carries a private renewal paste only on the independent renewal route; default selection and restart or cancel keep their existing schemas.,
    # ]
    def _claude_accounts_route(self, path, query):
        accounts = getattr(self.server, 'claude_accounts', _accounts_switch)
        if path == '/api/claude/accounts':
            if self.command != 'GET':
                raise ReaderError(405, 'method', 'the account status is read-only')
            if query not in ('', 'refresh=1'):
                raise ReaderError(400, 'schema', 'the account status takes no query, or refresh=1')
            return self._json(200, accounts.status(force=query == 'refresh=1'))
        if self.command == 'POST':
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'pane same-origin JSON account action only')
            args = self._bounded_json(4096)
            if path == '/api/claude/account-renewal':
                return self._json(200, accounts.renewals.request(args))
            if path == '/api/claude/account-default':
                if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int
                        or args.get('schemaVersion') != 1 or args.get('backend') != 'claude'
                        or set(args) != {'schemaVersion', 'backend', 'account'}):
                    raise ReaderError(400, 'schema', 'default selection needs exactly schemaVersion, backend, account')
                return self._json(200, accounts.use(args['account']))
            if path == '/api/claude/account-switch/cancel':
                if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int
                        or args.get('schemaVersion') != 1 or args.get('backend') != 'claude'
                        or set(args) != {'schemaVersion', 'backend', 'operationId'}):
                    raise ReaderError(400, 'schema', 'cancel needs exactly schemaVersion, backend, operationId')
                return self._json(200, accounts.cancel(args['operationId']))
            if (not isinstance(args, dict) or args.get('schemaVersion') != 1 or type(args.get('schemaVersion')) is not int
                    or args.get('backend') != 'claude'
                    or set(args) != {'schemaVersion', 'backend', 'account', 'operationId'}):
                raise ReaderError(400, 'schema', 'a switch needs exactly schemaVersion, backend, account, operationId')
            body, code = accounts.switch(args['account'], args['operationId'],
                                         reader=getattr(self.server, 'claude_reader', _claude_reader))
            return self._json(code, body)
        if self.command == 'GET' and path == '/api/claude/account-switch':
            try:
                q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True, max_num_fields=2)
                if query and (set(q) != {'operationId'} or len(q['operationId']) != 1 or not q['operationId'][0]):
                    raise ValueError('invalid query')
            except ValueError as error:
                raise ReaderError(400, 'schema', 'the switch status takes at most one operationId') from error
            return self._json(200, accounts.operation(q['operationId'][0] if query else None))
        raise ReaderError(405, 'method', 'wrong account route method')

    # @beacon[
    #   id=opc-pane@Handler._chatgpt_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Fixed OpenAI saved-account inventory quota and explicit native switch routes under the unchanged loopback/Serve guard; strict IDs and immutable intent only no arbitrary provider URL CLI or credentials. Lost replies query receipts without replay.,
    # ]
    def _chatgpt_route(self, path, query):
        try:
            self._claude_origin()
            switch = getattr(self.server, 'chatgpt_switch', _chatgpt_switch)
            if path == '/api/chatgpt/accounts':
                if self.command != 'GET':
                    raise ReaderError(405, 'method', 'account inventory is GET only')
                if query:
                    raise ReaderError(400, 'schema', 'account inventory takes no query')
                return self._json(200, switch.status())
            if path == '/api/chatgpt/account-switch' and self.command == 'POST':
                if (query or len(self.headers.get_all('Content-Type', [])) != 1
                        or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json'):
                    raise ReaderError(400, 'schema', 'switch takes same-origin JSON only, without a query')
                data = self._bounded_json(4096)
                if (not isinstance(data, dict) or type(data.get('schemaVersion')) is not int or data.get('schemaVersion') != 1
                        or data.get('backend') != 'chatgpt'
                        or set(data) != {'schemaVersion', 'backend', 'credentialId', 'operationId', 'expectedActiveCredentialId'}):
                    raise ReaderError(400, 'schema', 'switch needs exactly schemaVersion 1, backend chatgpt, credentialId, operationId, expectedActiveCredentialId')
                result, code = switch.switch(data['credentialId'], data['operationId'], data['expectedActiveCredentialId'])
                return self._json(code, result)
            if path not in ('/api/chatgpt/account-switch', '/api/chatgpt/usage'):
                raise ReaderError(404, 'route', 'unknown GPT account route')
            if self.command != 'GET':
                raise ReaderError(405, 'method', 'account receipt and quota reads are GET only')
            try:
                q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True, max_num_fields=2)
                if any(len(v) != 1 or not v[0] for v in q.values()):
                    raise ValueError()
                if path.endswith('/account-switch'):
                    if set(q) - {'operationId'}:
                        raise ValueError()
                    return self._json(200, switch.status(q.get('operationId', [None])[0]))
                if (set(q) - {'credentialId', 'refresh'} or 'credentialId' not in q
                        or ('refresh' in q and q['refresh'] != ['1'])):
                    raise ValueError()
            except ValueError:
                raise ReaderError(400, 'schema', 'receipt takes optional operationId; quota takes credentialId and optional refresh=1') from None
            return self._json(200, getattr(self.server, 'usage_readings', _usage).chatgpt_snapshot(
                credential_id=q['credentialId'][0], force=q.get('refresh') == ['1']))
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'backend': 'chatgpt-accounts', 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1, 'backend': 'chatgpt-accounts', 'status': 'schema', 'error': str(error)})
        except (OSError, sqlite3.Error) as error:
            return self._json(503, {'schemaVersion': 1, 'backend': 'chatgpt-accounts', 'status': 'unavailable',
                                    'error': 'GPT operation storage unavailable (' + type(error).__name__ + ')'})

    # @beacon[
    #   id=opc-pane@Handler._opencode_route,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=The /m origin funnel for OpenCode reads and finite root-Manager intents: durable launch/Send/control, query-only receipts and paged Refine. Programs takes view week/month/all (no view keeps the full Manager picker) and an additive role=Manager that answers the same payload with only its Manager rows (the Manager pickers' small read), and returns stored session titles without Workflowy reads; each row gains an additive launchRow (LaunchRows: the programs pane's role line). Activity/Inspect retain their own lanes and witnesses; no generic proxy or browser credentials. Events take lean=1 after the read, and a queued departed events viewer is skipped with no answer. Send/control never waits on an observation. The context route's plain session form (id with optional historyMode/budgetBytes, no witness) answers the same one history loop without a Manager target, for the desktop's OpenCode-mode target; the Manager form (id + witness) keeps its target and whole-text hash as before.,
    # ]
    def _opencode_route(self, path, query):
        """One guarded OpenCode funnel with stored-label inventory, no Workflowy reads or legacy Manager Send bridge."""
        try:
            self._claude_origin()
            reader = getattr(self.server, "opencode_conversation", _opencode_conversation)
            manager_paths = {"/api/opencode/launch-defaults", "/api/opencode/manager", "/api/opencode/manager-models",
                             "/api/opencode/intent", "/api/opencode/send", "/api/opencode/launch-manager",
                             "/api/opencode/control", "/api/opencode/receipt", "/api/opencode/context"}
            if path in manager_paths:
                from opencode_conversation import encoded
                managers = getattr(self.server, "opencode_managers", _opencode_managers)
                if self.command == "POST":
                    if path not in {"/api/opencode/intent", "/api/opencode/send", "/api/opencode/launch-manager", "/api/opencode/control"}:
                        raise ReaderError(405, "method", "read-only Manager route")
                    if query or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                        raise ReaderError(403, "origin", "same-origin JSON Manager intent only")
                    args = self._bounded_json(None)  # full dictation, never a message-length cap or crop
                    if path == "/api/opencode/intent":
                        result = managers.prepare(args)
                    else:
                        if (not isinstance(args, dict) or set(args) != {"schemaVersion", "backend", "operationId"}
                                or type(args.get("schemaVersion")) is not int or args["schemaVersion"] != 1 or args["backend"] != "opencode"):
                            raise ReaderError(400, "schema", "execute needs exactly schemaVersion, backend, operationId")
                        kind = {"/api/opencode/send": "send", "/api/opencode/launch-manager": "launch", "/api/opencode/control": "control"}[path]
                        result = managers.execute(args["operationId"], kind)
                    return self._send(200, encoded(result))
                if self.command != "GET":
                    raise ReaderError(405, "method", "Manager route method not supported")
                try:
                    q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True, max_num_fields=8)
                    if any(len(v) != 1 or not v[0] for v in q.values()):
                        raise ValueError()
                    q = {k: v[0] for k, v in q.items()}
                except ValueError:
                    raise ReaderError(400, "schema", "invalid Manager read query") from None
                if path == "/api/opencode/launch-defaults" and not q:
                    return self._send(200, encoded(managers.defaults()))
                if path == "/api/opencode/manager" and set(q) == {"id"}:
                    return self._send(200, encoded(managers.state(q["id"])))
                if path == "/api/opencode/manager-models" and set(q) == {"id"}:
                    return self._send(200, encoded(managers.models(q["id"])))
                if path == "/api/opencode/receipt" and set(q) == {"operationId"}:
                    return self._send(200, encoded(managers.receipt(q["operationId"])))
                if path == "/api/opencode/context" and {"id", "witness"} <= set(q) and not set(q) - {"id", "witness", "historyMode", "budgetBytes"}:
                    if "budgetBytes" in q:
                        if not re.fullmatch(r"[0-9]+", q["budgetBytes"]):
                            raise ReaderError(400, "schema", "invalid history budget")
                        q["budgetBytes"] = int(q["budgetBytes"])
                    sid = q.pop("id")
                    return self._send(200, encoded(managers.context(sid, **q)))
                if path == "/api/opencode/context" and "id" in q and "witness" not in q and not set(q) - {"id", "historyMode", "budgetBytes"}:
                    if "budgetBytes" in q:
                        if not re.fullmatch(r"[0-9]+", q["budgetBytes"]):
                            raise ReaderError(400, "schema", "invalid history budget")
                        q["budgetBytes"] = int(q["budgetBytes"])
                    sid = q.pop("id")
                    return self._send(200, encoded(managers.session_context(sid, **q)))
                raise ReaderError(400, "schema", "invalid finite Manager route/query")
            if path == "/api/opencode/inspect":
                if self.command != "POST":
                    raise ReaderError(405, "method", "OpenCode Inspect requires POST")
                if query or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                    raise ReaderError(403, "origin", "pane same-origin JSON Inspect only")
                d = self._bounded_json(TOOL_SELECTION_LIMIT)
                return self._json(200, {"schemaVersion": 1, "backend": "opencode", "ok": True,
                                        **_tools.accept_opencode(d, reader)})
            if self.command != "GET":
                raise ReaderError(405, "method", "read-only OpenCode route")
            if path == "/api/opencode/events":
                try:
                    q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=8)
                    if (set(q) - {"id", "fileEpoch", "cursor", "fromSeq", "lean"} or "id" not in q or
                            any(len(v) != 1 or not v[0] for v in q.values())):
                        raise ValueError()
                    args = {k: v[0] for k, v in q.items()}
                    # lean=1: the page's lean outline for the rounds pop-up (lean_rows), projected after the read.
                    lean = args.pop("lean", None)
                    if lean not in (None, "1"):
                        raise ValueError()
                    if "fromSeq" in args:
                        if re.fullmatch(r"[0-9]{1,16}", args["fromSeq"]) is None:
                            raise ValueError()
                        args["fromSeq"] = int(args["fromSeq"])
                except ValueError:
                    raise ReaderError(400, "schema", "invalid OpenCode events query schema") from None
                try:
                    with self._observation(reader):
                        result = reader.events(**args)
                    if not self._history_connected():
                        raise HistoryRequestGone()
                except HistoryRequestGone:
                    self.close_connection = True
                    return
                if lean:
                    from lean_rows import lean_page
                    result = lean_page(result)
                from opencode_conversation import encoded
                body = encoded(result)
                if len(body) > TOOL_PART_LIMIT:
                    raise ReaderError(413, "response-limit", "OpenCode events exceed 8 MiB; not cropped")
                return self._send(200, body)
            if path == "/api/opencode/tool-record":
                # The phone's tool body read: one call by its row's callRef, never the inspector mailbox.
                try:
                    q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=4)
                    if set(q) != {"id", "callRef", "fileEpoch"} or any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                        raise ValueError()
                except ValueError:
                    raise ReaderError(400, "schema", "tool-record needs exactly id, callRef and fileEpoch") from None
                from opencode_conversation import encoded
                body = encoded(reader.snapshot(**{k: v[0] for k, v in q.items()}))
                # The Claude tool-record's wire allowance: JSON escaping can expand the 8 MiB stored text.
                if len(body) > TOOL_UPSTREAM_LIMIT:
                    raise ReaderError(413, "response-limit", "OpenCode tool snapshot exceeds 16 MiB; not cropped")
                return self._send(200, body)
            programs = getattr(self.server, "opencode_programs", _opencode_programs)
            if path == "/api/opencode/programs":
                # The inventory's one selector value. No view (the phone's Manager chip strip,
                # a Manager picker) keeps the reader's own default, all, so the picker is unchanged.
                # role=Manager (additive) answers the same payload with only its Manager rows, so a
                # Manager picker no longer carries the whole list.
                try:
                    q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True, max_num_fields=2)
                    if (set(q) - {"view", "role"} or any(len(v) != 1 for v in q.values())
                            or q.get("view", ["all"])[0] not in ("week", "month", "all")
                            or q.get("role", ["Manager"])[0] != "Manager"):
                        raise ValueError()
                except ValueError:
                    raise ReaderError(400, "schema", "programs takes at most view=week|month|all and role=Manager") from None
                result = programs.programs(**({"view": q["view"][0]} if "view" in q else {}))
                if "role" in q and isinstance(result.get("sessions"), list):
                    result = {**result, "sessions": [row for row in result["sessions"] if isinstance(row, dict) and (
                        row.get("kind") == "manager" or row.get("manager") is True or row.get("role") == "Manager")]}
                if isinstance(result.get("sessions"), list):
                    # The programs pane's role line: each row's launch row (LaunchRows), additive and read-only.
                    attached = getattr(self.server, "launch_rows", _launch_rows).attach(result["sessions"], "id")
                    result = {**result, "sessions": [claude_reader.attach_display_projection(dict(r)) if isinstance(r, dict) else r for r in attached]}
                return self._json(200, result)
            if path == "/api/opencode/activity":
                if query:
                    raise ReaderError(400, "schema", "activity takes no query")
                from opencode_conversation import encoded
                return self._send(200, encoded(programs.activity()))
            if path in ("/api/opencode/glance", "/api/opencode/turns"):
                try:
                    q = parse_qs(query, strict_parsing=True, max_num_fields=2)
                except ValueError:
                    q = {}
                if set(q) != {"id"} or len(q["id"]) != 1:
                    raise ReaderError(400, "schema", path.rsplit("/", 1)[1] + " needs exactly one id")
                try:
                    read = programs.glance if path == "/api/opencode/glance" else programs.turns
                    return self._json(200, read(q["id"][0]))
                except ValueError as e:
                    raise ReaderError(400, "schema", str(e)) from e
            raise ReaderError(404, "missing", "unknown OpenCode sidebar route")
        except ReaderError as e:
            return self._json(e.code, {"schemaVersion": 1, "backend": "opencode", "status": e.status, "error": str(e)})
        except ToolError as e:
            return self._json(e.code, {"schemaVersion": 1, "backend": "opencode",
                                     "status": {400: "schema", 403: "origin", 404: "missing", 409: "stale-epoch", 413: "response-limit"}.get(e.code, "read-failure"),
                                     "error": str(e)})
        except sqlite3.Error:
            return self._json(507, {"schemaVersion": 1, "backend": "opencode", "status": "storage",
                                    "error": "OpenCode intent journal unavailable; full draft retained, nothing repeated"})
        except (OSError, ValueError, UnicodeError):
            return self._json(502, {"schemaVersion": 1, "backend": "opencode", "status": "read-failure",
                                    "error": "OpenCode conversation unavailable or unreadable"})

    # @beacon[
    #   id=opc-pane@Handler._usage_route,
    #   slice_labels=opc-pane,opc-neon-usage,
    #   kind=ast,
    #   comment=Cached usage under the same origin policy: a named Claude view can show verified annual fallback without switching or reading GPT, and both named and combined answers carry the one shared Neon account batch. The unqualified view rechecks selection. Only explicit renew=1 with refresh=1 asks for the monthly renewal; existing provider backoff still wins, and renew never reaches Neon.,
    # ]
    def _usage_route(self, query):
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ReaderError(405, "method", "usage route requires GET")
            try:
                q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True, max_num_fields=3)
                if (set(q) - {'refresh', 'account', 'renew'} or any(len(v) != 1 for v in q.values())
                        or ('refresh' in q and q['refresh'] != ['1'])
                        or ('renew' in q and (q['renew'] != ['1'] or q.get('refresh') != ['1']))
                        or ('account' in q and not claude_accounts.valid_label(q['account'][0]))):
                    raise ValueError()
            except ValueError:
                raise ReaderError(400, 'schema', 'usage takes optional account=LABEL, refresh=1, and deliberate renew=1 with refresh=1') from None
            args = {'force': q.get('refresh') == ['1']}
            if 'renew' in q:
                args['renew'] = True
            if 'account' in q:
                args['account'] = q['account'][0]
            return self._json(200, getattr(self.server, 'usage_readings', _usage).snapshot(**args))
        except ReaderError as e:
            return self._json(e.code, {"schemaVersion": 1, "backend": "usage", "status": e.status, "error": str(e)})

    # @beacon[
    #   id=opc-pane@Handler._telemetry_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET /api/telemetry for the desktop sidebar and phone Programs rows: the /m origin policy (_claude_origin), exactly one program=CORE or 1–40 exact sid= ids; PaneTelemetry answers its last memo with computedAt immediately or computing when cold. All telemetry reads and computation run in its one niced pane-batch child, never on an App thread.,
    # ]
    def _telemetry_route(self, query):
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ReaderError(405, "method", "read-only telemetry route")
            try:
                q = parse_qs(query, strict_parsing=True, max_num_fields=TELEMETRY_MAX_SIDS + 1)
            except ValueError:
                q = {}
            telemetry = getattr(self.server, "pane_telemetry", _telemetry)
            if set(q) == {"program"} and len(q["program"]) == 1 and re.fullmatch(r"[A-Z0-9]{6}", q["program"][0]):
                return self._json(200, telemetry.program(q["program"][0]))
            if (set(q) == {"sid"} and 1 <= len(q["sid"]) <= TELEMETRY_MAX_SIDS and len(set(q["sid"])) == len(q["sid"])
                    and all(re.fullmatch(r"ses_[A-Za-z0-9]{8,64}|cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", v)
                            for v in q["sid"])):
                return self._json(200, telemetry.sessions(q["sid"]))
            raise ReaderError(400, "schema", f"telemetry needs exactly one program=CORE or 1–{TELEMETRY_MAX_SIDS} distinct exact sid= ids")
        except ReaderError as e:
            return self._json(e.code, {"schemaVersion": 1, "backend": "telemetry", "status": e.status, "error": str(e)})

    # @beacon[
    #   id=opc-pane@Handler._history_copy,
    #   slice_labels=opc-history,
    #   kind=ast,
    #   comment=The archived row's recorded role and known program, from HistoryArchive.sessions(keys=). None when the key is absent.,
    # ]
    def _history_copy(self, session):
        """The archived row's recorded role and known program, from HistoryArchive.sessions(keys=). None when the key is absent."""
        found = getattr(self.server, 'history_archive', _history_archive).sessions(keys=[session])
        rows = [r for r in (found.get('claude') or []) + (found.get('opencode') or [])
                if isinstance(r, dict) and (r.get('archived') or {}).get('key') == session]
        if not rows:
            return None
        row = rows[0]
        lineage = row.get('lineage') if isinstance(row.get('lineage'), dict) else {}
        program = row.get('program') if isinstance(row.get('program'), str) else lineage.get('program')
        if not (isinstance(program, str) and len(program) == 6 and program.isalnum() and program == program.upper()):
            program = None

        def recorded(name):
            value = row.get(name)
            return value if isinstance(value, str) and value else None

        return {'key': session, 'sessionRef': row.get('sessionRef'),
                'scopeRef': ((row.get('scopes') or [{}])[0]).get('scopeRef'),
                'fileEpoch': recorded('fileEpoch'), 'title': row.get('title'), 'program': program,
                'role': recorded('role'), 'displayRole': recorded('displayRole'),
                'roleSource': recorded('roleSource'), 'kind': recorded('kind'),
                'ocRole': recorded('ocRole'),
                'archivedBackend': 'opencode' if session.startswith('opencode:') else 'claude'}

    @staticmethod
    def _known_program(value):
        if not isinstance(value, str):
            return None
        text = value.strip()
        if re.fullmatch(r'[A-Z0-9]{6}', text):
            return text
        prefixed = re.fullmatch(r'program:([A-Z0-9]{6})', text)
        if prefixed:
            return prefixed.group(1)
        bracket = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', text)
        return bracket.group(1) if bracket else None

    @staticmethod
    def _binding_identity(session):
        if not item_keys.SESSION.fullmatch(session):
            return None
        if session.startswith('opencode:'):
            return {'kind': 'opencode', 'id': session.split(':', 1)[1]}
        if session.startswith('antigravity:agy-'):
            uid = session[len('antigravity:agy-'):]
            return {'kind': 'antigravity', 'uuid': uid, 'execution': 'agy-' + uid, 'agent': None}
        uuid, _, agent = session[len('claude:cc-'):].partition('/agent-')
        return {'kind': 'claude', 'uuid': uuid, 'execution': 'cc-' + uuid, 'agent': agent or None}

    def _binding_reply(self, code, outcome, descriptor=None, binding=None, error=None, status=None):
        return self._json(code, {'schemaVersion': 1, 'backend': 'conversation', 'outcome': outcome,
                                  'descriptor': descriptor, 'binding': binding, 'error': error,
                                  'status': status or outcome})

    # @beacon[
    #   id=opc-pane@Handler._conversation_binding,
    #   slice_labels=opc-conversation,opc-pane,
    #   kind=ast,
    #   comment=GET /api/conversation/binding: one exact read-only identity to binding, behind the /m origin guard. Host takes a Claude or Antigravity key; native takes a Claude key; OpenCode takes an opencode:ses_ key; History takes an archived key and reads HistoryArchive.sessions(keys=). No sidebar list, no process wake, no Send validation. A projection never cross-addresses the other backend. Unknown role is not Manager; program only as a known program:CORE.,
    # ]
    def _conversation_binding(self, query):
        try:
            self._claude_origin()
            if self.command != 'GET':
                raise ReaderError(405, 'method', 'read-only binding route')
            try:
                parsed = parse_qs(query, strict_parsing=True, keep_blank_values=False, max_num_fields=8)
            except ValueError:
                raise ReaderError(400, 'schema', 'binding query is malformed') from None
            if set(parsed) - {'projection', 'sessionKey', 'scope', 'leaf', 'fileEpoch'} or \
                    any(len(v) != 1 or not v[0] or len(v[0]) > 512 for v in parsed.values()) or \
                    'projection' not in parsed or 'sessionKey' not in parsed:
                raise ReaderError(400, 'schema', 'binding takes projection, sessionKey, and optional scope, leaf, fileEpoch')
            projection, session = parsed['projection'][0], parsed['sessionKey'][0]
            scope = parsed.get('scope', [None])[0]
            leaf = parsed.get('leaf', [None])[0]
            file_epoch = parsed.get('fileEpoch', [None])[0]
            if projection not in ('host', 'native', 'opencode', 'history'):
                raise ReaderError(400, 'schema', 'projection must be host, native, opencode or history')
            identity = self._binding_identity(session)
            if (identity is None
                    or (projection == 'opencode' and identity['kind'] != 'opencode')
                    or (projection == 'native' and identity['kind'] != 'claude')
                    or (projection == 'host' and identity['kind'] not in ('claude', 'antigravity'))):
                raise ReaderError(400, 'schema', 'projection does not match that session key')
            if projection == 'history':
                return self._binding_history(session, scope, leaf, file_epoch)
            if projection == 'opencode':
                return self._binding_opencode(session, identity['id'], scope, leaf)
            if projection == 'native':
                return self._binding_native(session, identity, scope, leaf)
            return self._binding_host(session, identity, scope, leaf)
        except ReaderError as error:
            outcome = 'missing' if error.code == 404 or error.status == 'missing' else \
                'changedBinding' if error.code == 409 or error.status in ('stale', 'stale-epoch', 'changed-index') else 'unavailable'
            return self._binding_reply(error.code, outcome, error=str(error), status=error.status)

    def _binding_descriptor(self, projection, session, scope, leaf, role, provenance, program, title, is_main):
        role = role if isinstance(role, str) and role else 'unknown'
        return {'viewId': projection + ':' + session + ':' + (scope or '') + ':' + (leaf or ''),
                'sessionKey': session,
                'roleFacts': {'role': role, 'provenance': provenance, 'isManager': role.lower() == 'manager', 'isMain': bool(is_main)},
                'program': self._known_program(program), 'title': title if isinstance(title, str) else None,
                'label': title if isinstance(title, str) else None}

    def _binding_history(self, session, scope, leaf, file_epoch):
        copy = self._history_copy(session)
        if copy is None:
            return self._binding_reply(404, 'missing', error='no archived conversation for that key', status='missing')
        if file_epoch and copy.get('fileEpoch') and file_epoch != copy['fileEpoch']:
            return self._binding_reply(409, 'changedBinding', error='epoch does not match this archived conversation', status='stale-epoch')
        descriptor = self._binding_descriptor('history', session, scope, leaf, copy.get('role'), copy.get('roleSource'),
                                              copy.get('program'), copy.get('title'), scope in (None, 'main'))
        binding = {'projection': 'history', 'sessionKey': session, 'sessionRef': copy.get('sessionRef'),
                   'scopeRef': copy.get('scopeRef'), 'fileEpoch': copy.get('fileEpoch'), 'leaf': leaf}
        return self._binding_reply(200, 'ok', descriptor, binding)

    def _binding_opencode(self, session, sid, scope, leaf):
        try:
            meta, _bytes = getattr(self.server, 'opencode_conversation', _opencode_conversation)._metadata(sid)
        except ReaderError as error:
            if error.code == 404 or error.status == 'missing':
                return self._binding_reply(404, 'missing', error=str(error), status='missing')
            return self._binding_reply(error.code, 'unavailable', error=str(error), status=error.status)
        title = meta.get('title') if isinstance(meta.get('title'), str) else sid
        descriptor = self._binding_descriptor('opencode', session, scope or 'main', leaf, 'unknown', 'opencode',
                                              meta.get('program'), title, scope in (None, 'main'))
        binding = {'projection': 'opencode', 'sessionKey': session, 'sessionRef': sid, 'scopeRef': scope or 'main',
                   'fileEpoch': None, 'leaf': leaf}
        return self._binding_reply(200, 'ok', descriptor, binding)

    def _binding_native(self, session, identity, scope, leaf):
        address = getattr(self.server, 'claude_reader', _claude_reader).live_address(identity['uuid'], identity['agent'])
        if not address:
            return self._binding_reply(404, 'missing', error='no native transcript for that identity', status='missing')
        descriptor = self._binding_descriptor('native', session, scope, leaf, 'unknown', 'native', None, identity['uuid'],
                                              identity['agent'] is None and scope in (None, 'main'))
        binding = {'projection': 'native', 'sessionKey': session, 'sessionRef': address[0], 'scopeRef': address[1],
                   'fileEpoch': None, 'leaf': leaf}
        return self._binding_reply(200, 'ok', descriptor, binding)

    # @beacon[
    #   id=opc-host-callers@Handler._binding_host,
    #   slice_labels=opc-host-callers,
    #   kind=ast,
    #   comment=Resolve one permanent host identity through exact Claude list or Neon select on each binding request then mint generation-bound view handles; no sidebar scan or native wake.,
    # ]
    def _binding_host(self, session, identity, scope, leaf):
        claude = getattr(self.server, 'claude_reader', _claude_reader)
        is_agy = identity['kind'] == 'antigravity'
        try:
            if is_agy:
                answer = claude._inventory_call('antigravity', operation='select',
                                                by='execution_id', value=identity['execution'])
                records = [normalize_agy_record(r) for r in (answer.get('rows') or ())] if isinstance(answer, dict) else []
            else:
                records = claude._inventory_call('list', execution_ids=[identity['execution']], summary=True)
        except ReaderError as error:
            return self._binding_reply(error.code if error.code in (502, 503) else 503, 'unavailable', error=str(error), status=error.status)
        record = next((r for r in records if isinstance(r, dict) and r.get('execution_id') == identity['execution']), None)
        if record is None or (record.get('archived') or {}).get('by') == 'forget':
            return self._binding_reply(404, 'missing', error='no live host conversation for that identity', status='missing')
        fields = host_row_fields(record)
        generation = fields.get('generation')
        if not isinstance(generation, int):
            return self._binding_reply(503, 'unavailable', error='host record has no generation', status='unavailable')
        semantic = scope or ('agent:' + identity['agent'] if identity['agent'] else 'main')
        descriptor = self._binding_descriptor('host', session, semantic, leaf, fields.get('role'), fields.get('roleSource') or 'host',
                                              (fields.get('lineage') or {}).get('program'), fields.get('title'), semantic == 'main')
        binding = {'projection': 'host', 'sessionKey': session,
                   'sessionRef': claude._ref('session', (identity['execution'], generation)),
                   'scopeRef': claude._ref('scope', (identity['execution'], generation, semantic)),
                   'executionId': identity['execution'], 'generation': generation, 'fileEpoch': None, 'leaf': leaf,
                   **({'backend': 'antigravity'} if is_agy else {})}
        return self._binding_reply(200, 'ok', descriptor, binding)

    # @beacon[
    #   id=opc-pane@Handler._history_route,
    #   slice_labels=opc-pane,opc-history,
    #   kind=ast,
    #   comment=GET /api/history/ routes (📦 History) behind the /m origin guard (_claude_origin), GET only (405), answered by HistoryArchive.route, which opens the archive read-only on the first such request, and encoded by encode_answer (stored telemetry spliced in undecoded); a queued departed viewer is skipped before the archive open. Errors keep §3.8's statuses (400 bad-request, 404 missing, 409 stale-epoch, 413 response-limit, 503 unavailable).,
    # ]
    def _history_route(self, path, query):
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ReaderError(405, "method", "read-only History route")
            archive = getattr(self.server, "history_archive", _history_archive)
            try:
                with self._observation(archive):
                    answer = archive.route(path, query)
                if not self._history_connected():
                    raise HistoryRequestGone()
            except HistoryRequestGone:
                self.close_connection = True
                return
            body = encode_answer(answer)
            if path == "/api/history/events" and len(body) > TOOL_PART_LIMIT:
                raise ReaderError(413, "response-limit", "History events exceed 8 MiB; not cropped")
            return self._send(200, body)
        except ReaderError as e:
            return self._json(e.code, {"schemaVersion": 1, "backend": "history", "status": e.status, "error": str(e)})

    # @beacon[
    #   id=opc-pane@Handler._focus_route,
    #   slice_labels=opc-pane,opc-codenomad-tools,
    #   kind=ast,
    #   comment="Open in CodeNomad" routes: the pane (same-origin JSON) posts and polls one request; a CodeNomad page (exact origin, text/plain simple requests, CORS to that origin only) polls with its watcherId, claims and reports. Bounded bodies, strict fields, memory only.,
    # ]
    def _focus_route(self, path, query):
        origin = self.headers.get("Origin")
        watcher = origin in CODENOMAD_ORIGINS and len(self.headers.get_all("Origin", [])) == 1
        cors = origin if watcher else False
        focus = getattr(self.server, "focus_requests", _focus_requests)
        try:
            ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if path == "/api/focus-request" and self.command == "GET":
                try:
                    q = parse_qs(query, strict_parsing=bool(query), max_num_fields=2)
                except ValueError:
                    q = None
                if watcher:
                    if q is None or set(q) != {"watcherId"} or len(q["watcherId"]) != 1:
                        raise ToolError(400, "a CodeNomad page polls with exactly one watcherId")
                    return self._json(200, focus.snapshot(q["watcherId"][0]), cors=cors)
                self._claude_origin()
                if q:
                    raise ToolError(400, "the pane polls without a query")
                return self._json(200, focus.snapshot())
            if path == "/api/focus-request" and self.command == "POST":
                self._claude_origin()
                if query or ctype != "application/json":
                    raise ToolError(403, "pane JSON request only")
                return self._json(200, focus.request(self._bounded_json(FOCUS_BODY_LIMIT)))
            if path in ("/api/focus-request/claim", "/api/focus-request/report") and self.command == "POST":
                if not watcher:
                    raise ToolError(403, "exact CodeNomad origin required")
                if query or ctype != "text/plain":
                    raise ToolError(403, "CodeNomad text/plain only")
                d = self._bounded_json(FOCUS_BODY_LIMIT)
                return self._json(200, focus.claim(d) if path.endswith("/claim") else focus.report(d), cors=cors)
            raise ToolError(405, "method not allowed")
        except ToolError as e:
            return self._json(e.code, {"error": str(e)}, cors=cors)
        except ValueError as e:
            return self._json(400, {"error": str(e)}, cors=cors)
        except ReaderError as e:
            return self._json(e.code, {"error": str(e)})

    # ---- Manager App v2 thin reverse proxy (stateless pass-through to 127.0.0.1:9912)
    # @beacon[
    #   id=opc-v2@Handler._v2_proxy,
    #   slice_labels=opc-pane,opc-v2,opc-v2-toggle,
    #   kind=ast,
    #   comment=Stateless HTTP reverse-proxy pass-through from V1 (:9911) to V2 (:9912) for /v2/* and /api/v2/* behind V1's _claude_origin auth gate: GET/HEAD everywhere and bounded JSON POST/PUT/DELETE for /api/v2/* strictly behind _claude_origin + Content-Type: application/json CSRF checks (zero V2 logic in V1; clean 503 JSON when V2 is stopped).,
    # ]
    def _v2_proxy(self, parsed):
        import http.client
        is_api = parsed.path.startswith("/api/v2/")
        is_write = self.command in ("POST", "PUT", "DELETE")
        if self.command not in ("GET", "HEAD") and not (is_api and is_write):
            return self._json(405, {"ok": False, "error": "Manager v2 route method not allowed"})
        try:
            self._claude_origin(page=(parsed.path in ("/v2", "/v2/")))
        except ReaderError as e:
            return self._json(e.code, envelope(status=e.status, error=str(e)))
        if parsed.path == "/v2":
            loc = "/v2/" + (f"?{parsed.query}" if parsed.query else "")
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
            self._reply_status, self._reply_bytes = 302, 0
            return
        req_body = None
        fwd_headers = {}
        if is_write:
            ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                return self._json(403, envelope(status="origin", error="same-origin JSON v2 write only"))
            length_str = self.headers.get("Content-Length", "")
            dup_len = hasattr(self.headers, "get_all") and len(self.headers.get_all("Content-Length", [])) != 1
            if self.headers.get("Transfer-Encoding") or dup_len or not re.fullmatch(r"[0-9]{1,10}", length_str):
                return self._json(400, {"ok": False, "status": "schema", "error": "a bounded Content-Length JSON body is required"})
            n = int(length_str)
            if n > 512 * 1024:
                return self._json(413, {"ok": False, "status": "body-limit", "error": "request body exceeds size bound"})
            req_body = self.rfile.read(n) if n else b""
            if len(req_body) != n:
                return self._json(400, {"ok": False, "status": "schema", "error": "incomplete request body"})
            fwd_headers["Content-Type"] = self.headers.get("Content-Type") or "application/json"
            fwd_headers["Content-Length"] = str(len(req_body))
        base = urlsplit(getattr(self.server, "v2_base", None) or V2_BASE)
        target_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        for name in ("Accept", "Accept-Encoding"):
            val = self.headers.get(name)
            if val:
                fwd_headers[name] = val
        conn = None
        try:
            conn = http.client.HTTPConnection(base.hostname or "127.0.0.1", base.port or 9912, timeout=10)
            conn.request(self.command, target_path, body=req_body, headers=fwd_headers)
            resp = conn.getresponse()
            body = b"" if self.command == "HEAD" else resp.read()
            self.send_response(resp.status)
            for hdr in ("Content-Type", "Cache-Control", "Content-Encoding", "Vary", "Location", "X-Content-Type-Options"):
                val = resp.getheader(hdr)
                if val is not None:
                    self.send_header(hdr, val)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            self._reply_status, self._reply_bytes = resp.status, len(body)
        except Exception as e:  # noqa: BLE001
            self._json(503, {"ok": False, "error": "Manager App v2 unavailable", "detail": str(e)})
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    # ---- OpenCode proxy
    def _proxy(self):
        path = self.path[len("/oc"):] or "/"
        data = self._body() if self.command in ("POST", "PUT", "PATCH") else None
        headers = {"Authorization": auth_header(), "Accept": self.headers.get("Accept") or "application/json"}
        if data is not None:
            headers["Content-Type"] = self.headers.get("Content-Type") or "application/json"
        req = urllib.request.Request(OPENCODE_BASE + path, data=data, method=self.command, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                self._send(resp.status, resp.read(), resp.headers.get("Content-Type") or "application/json")
        except urllib.error.HTTPError as e:
            self._send(e.code, e.read(), e.headers.get("Content-Type") or "application/json")
        except Exception as e:  # noqa: BLE001
            self._json(502, {"error": f"OpenCode unreachable: {e}"})

    # ---- routes
    # @beacon[
    #   id=opc-pane@Handler._route,
    #   slice_labels=opc-pane,opc-host-callers,
    #   kind=ast,
    #   comment=Every request's entry records route timing and quiet-restart activity; Hub failures become honest no-store HTTP 503 replies, with committed event receipts when a write succeeded but its snapshot did not catch up, and a breaking-epoch StaleBuildError becomes a 503 stale_build reply, never an empty page.,
    # ]
    def _route(self):
        started, cpu = time.monotonic(), time.thread_time()
        self._reply_status = self._reply_bytes = None
        self._committed_event_id = None
        path = urlsplit(self.path).path
        try:
            if self._cloudflare_bound():
                # The Cloudflare door is an all-path gate: nothing on its Host, generic static files
                # included, is served without a verified Access token, whatever Cloudflare's own setup.
                try:
                    self._claude_origin(page=path.lstrip("/") in NAVIGATION_PAGES)
                except ReaderError as e:
                    return self._json(e.code, envelope(status=e.status, error=str(e)))
            counted = (
                (self.command == "POST" and (path in MUTATION_PATHS or path.startswith("/oc/")))
                or (self.command in ("POST", "PUT", "DELETE") and path.startswith("/api/v2/"))
            )
            if counted:
                _activity.begin(path)
            try:
                return self._dispatch()
            finally:
                if counted:
                    _activity.end(path)
        except HubUnavailableError as error:
            event_id = error.committed_event_id or self._committed_event_id
            payload = {"schemaVersion": 1, "ok": False, "status": "unavailable",
                       "error": error.code, "detail": str(error)}
            if event_id is not None:
                payload.update(committed=True, snapshot_fresh=False, committed_event_id=event_id)
                logging.getLogger(__name__).warning("committed App write has no fresh Hub snapshot",
                    extra={"committed_event_id": event_id, "hub_error": error.code, "route": path})
            return self._json(503, payload, headers={"Cache-Control": "no-store"})
        except StaleBuildError as error:
            # W5-B.6: this App build is older than a breaking epoch the store records. Say so honestly (503, the
            # cutover order restarts V1 first), never an empty or half-read page.
            return self._json(503, {"schemaVersion": 1, "ok": False, "status": "stale_build",
                                    "error": "stale_build", "detail": str(error)},
                              headers={"Cache-Control": "no-store"})
        finally:
            sampler = getattr(getattr(self, "server", None), "pane_sampler", None)
            if sampler is not None:  # the reply is written: the witness costs the request nothing it waits for
                sampler.record(path, self.command, self._reply_status, time.monotonic() - started,
                               time.thread_time() - cpu, self._reply_bytes,
                               self.headers.get("X-Pane-Tab") or self.headers.get("X-Four-Tab"),
                               threading.active_count())

    def _activity_route(self, path, query):
        """GET /api/pane-quiet (loopback; start.sh restart) and POST /api/pane-activity (the page's leases)."""
        try:
            self._claude_origin()
            if query:
                raise ToolError(400, "no query")
            if path == "/api/pane-quiet" and self.command == "GET":
                payload = {
                    **_activity.snapshot(),
                    "companion_source": getattr(self.server, "companion_source", None),
                    "nexus_source": getattr(self.server, "nexus_source", None),
                }
                store = getattr(self.server, "source_store", None)
                if callable(getattr(store, "latest_published", None)):
                    try:
                        plan = self._page_source_plan()
                        payload["page_source"] = {
                            "served_companion_commit": plan["served_companion"]["commit"],
                            "latest_companion_commit": plan["latest_companion"]["commit"],
                            "served_nexus_commit": plan["served_nexus"]["commit"],
                            "latest_nexus_commit": plan["latest_nexus"]["commit"],
                            "restart_required": plan["restart_required"],
                            "changed_server_files": list(plan["changed_server_files"]),
                        }
                    except published_source.SourceError as error:
                        payload["page_source"] = {"error": str(error), "code": error.code}
                return self._json(200, payload)
            if path == "/api/pane-activity" and self.command == "POST":
                # The page's sendBeacon posts text/plain (a simple request); _claude_origin keeps it same-origin.
                if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() not in ("application/json", "text/plain"):
                    raise ToolError(403, "pane same-origin JSON only")
                return self._json(200, _activity.lease(self._bounded_json(1024)))
            raise ToolError(405, "method not allowed")
        except ToolError as e:
            return self._json(e.code, {"error": str(e)})
        except ReaderError as e:
            return self._json(e.code, {"error": str(e)})

    # @beacon[
    #   id=opc-pane@Handler._app_metadata_route,
    #   slice_labels=opc-pane,opc-agents-prompts,
    #   kind=ast,
    #   comment=GET /api/app/metadata: the browser's whole model catalog (efforts, claude_max, antigravity, refine, read_aloud) projected by model_catalog.app_metadata_projection() as {schema_version 1, models}, with an ETag hashed from those exact serialized bytes plus the companion commit so a live models.json edit changes it, If-None-Match answered 304, and an absent, unreadable or invalid catalog answered 503 models_catalog_unavailable with Cache-Control no-store and no models key at all (never an empty fake catalog).,
    # ]
    def _app_metadata_route(self, query):
        """The one browser model catalog: content-pinned 200/304, fail-closed 503, never a second route."""
        try:
            if self.command not in ("GET", "HEAD"):
                raise ReaderError(405, "method", "GET /api/app/metadata is read-only")
        except ReaderError as error:
            return self._json(error.code, {"schema_version": 1, "status": error.status, "error": str(error)})
        try:
            models = model_catalog.app_metadata_projection()
        except model_catalog.InvalidModelsConfig as error:
            failure = json.dumps({"schema_version": 1,
                                  "error": {"code": "models_catalog_unavailable", "message": str(error)}},
                                 ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return self._send(503, failure, cache_control="no-store")
        body = json.dumps({"schema_version": 1, "models": models},
                          ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        source = getattr(self.server, "companion_source", None)
        commit = source.get("commit") if isinstance(source, dict) else None
        etag = '"' + hashlib.sha256(str(commit or "").encode("utf-8") + b"\n" + body).hexdigest() + '"'
        match = self.headers.get("If-None-Match")
        if match is not None:
            tags = {tag.strip() for tag in match.split(",")}
            if "*" in tags or etag in tags or "W/" + etag in tags:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
        return self._send(200, body, cache_control="no-cache", headers={"ETag": etag})

    # @beacon[
    #   id=opc-pane@Handler._read_aloud_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Read Aloud behind the /m origin guard: GET context uses Refine's before-cut readers (queued Claude reads skip a departed viewer); GET/POST item keeps View keys and optional since deltas; POST audio optionally pins captured createdAt/sourceHash and takes an optional voiceId (VOICE_ID) that re-voices this request only through the existing store while old unpinned callers and MP3 headers remain compatible. POST cue caches short text by synthesis voice; settings/test/catalog keep the ElevenLabs key write-only. No native Send or control is cancelled.,
    # ]
    def _read_aloud_route(self, path, query):
        def fail(code, status, error):
            return self._json(code, {"schemaVersion": 1, "backend": "read-aloud", "status": status, "error": error})
        try:
            self._claude_origin()
            store = getattr(self.server, "read_aloud", _read_aloud)
            settings = getattr(self.server, "read_aloud_settings", _read_aloud_settings)
            if self.command == "GET" and path == "/api/read-aloud/settings":
                if query:
                    return fail(400, "schema", "settings takes no query")
                return self._json(200, {"schemaVersion": 1, "backend": "read-aloud", **settings.view()})
            if self.command == "GET" and path in ("/api/read-aloud/context", "/api/read-aloud/item"):
                try:
                    q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=8)
                    if any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                        raise ValueError()
                    q = {k: v[0] for k, v in q.items()}
                except ValueError:
                    return fail(400, "schema", "one value per read-aloud query field")
                if path == "/api/read-aloud/item":
                    since = q.pop("since", None)
                    if since is not None and not re.fullmatch(r"[0-9]+", since):
                        return fail(400, "schema", "since must be a nonnegative integer part count")
                    if set(q) != {"backend", "conversation", "message", "part"}:
                        return fail(400, "schema", "item needs backend, conversation, message and part")
                    return self._json(200, {"schemaVersion": 1, "backend": "read-aloud",
                                            **store.get(q, since=int(since) if since is not None else None)})
                mode = q.get("historyMode", "whole")
                budget = q.get("budgetBytes", "51200")
                if mode not in ("whole", "budgeted") or not re.fullmatch(r"[0-9]{1,7}", budget):
                    return fail(400, "schema", "historyMode whole|budgeted and an integer budgetBytes")
                budget = int(budget)
                if q.get("backend") == "claude" and set(q) <= {"backend", "targetRef", "before", "historyMode", "budgetBytes"} and \
                        {"targetRef", "before"} <= set(q):
                    reader = getattr(self.server, "claude_reader", _claude_reader)
                    ctx = self._claude_history_read(reader, reader.context,
                        q["targetRef"], 0, budget, mode, before=q["before"])
                    text, boundaries, users = ctx["text"], ctx["historyBoundaries"], ctx["users"]
                    excluded = len(ctx.get("exclusions") or [])
                elif q.get("backend") == "opencode" and set(q) <= {"backend", "id", "before", "historyMode", "budgetBytes"} and \
                        {"id", "before"} <= set(q):
                    managers = getattr(self.server, "opencode_managers", _opencode_managers)
                    text, boundaries, users = managers.history(q["id"], mode, budget, before=q["before"])
                    excluded = 0
                else:
                    return fail(400, "schema", "context needs backend=claude&targetRef or backend=opencode&id, and before")
                body = json.dumps({"schemaVersion": 1, "backend": "read-aloud", "source": q["backend"], "status": "stored",
                                   "text": text, "historyBoundaries": boundaries, "turns": len(boundaries), "users": users,
                                   "bytes": len(text.encode("utf-8")), "historyMode": mode, "excluded": excluded,
                                   "readAt": int(time.time() * 1000)}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if len(body) > TOOL_UPSTREAM_LIMIT:
                    return fail(413, "response-limit", "this conversation's context exceeds 16 MiB; not cropped")
                return self._send(200, body)
            posts = ("/api/read-aloud/item", "/api/read-aloud/audio", "/api/read-aloud/cue", "/api/read-aloud/settings",
                     "/api/read-aloud/settings/test", "/api/read-aloud/settings/catalog")
            if self.command != "POST" or path not in posts:
                return fail(405 if path in posts + ("/api/read-aloud/context",) else 404,
                            "method", "read aloud: GET context/item/settings, POST item/audio/cue/settings[/test|/catalog]")
            if query or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                return fail(403, "origin", "same-origin JSON read-aloud request only")
            body = self._bounded_json(2 * 1024 * 1024)
            if not isinstance(body, dict) or body.get("schemaVersion") != 1 or type(body.get("schemaVersion")) is not int:
                return fail(400, "schema", "schemaVersion 1 required")
            if path == "/api/read-aloud/settings":
                if not set(body) - {"schemaVersion"} or set(body) - {"schemaVersion", "apiKey", "voiceId", "voiceName", "modelId",
                                                                    "rewriteProvider", "rewriteModel", "rewriteThinking"}:
                    return fail(400, "schema", "settings saves apiKey, voiceId (+voiceName), modelId, rewriteProvider (+rewriteModel) or rewriteThinking")
                return self._json(200, {"schemaVersion": 1, "backend": "read-aloud", **settings.update(body)})
            if path in ("/api/read-aloud/settings/test", "/api/read-aloud/settings/catalog"):
                if set(body) != {"schemaVersion"}:
                    return fail(400, "schema", "test and catalog take only schemaVersion")
                result = settings.test() if path.endswith("/test") else settings.refresh()
                return self._json(200, {"schemaVersion": 1, "backend": "read-aloud", **result})
            if path == "/api/read-aloud/item":
                if set(body) - {"schemaVersion", "key", "sourceHash", "text", "meta", "run", "segment", "done", "since"} or \
                        not {"key", "sourceHash", "text"} <= set(body):
                    return fail(400, "schema", "save needs key, sourceHash, text, optional meta, and run/segment/done for one pass")
                return self._json(200, {"schemaVersion": 1, "backend": "read-aloud",
                                        **store.save(body["key"], body["sourceHash"], body["text"], body.get("meta"),
                                                     run=body.get("run"), segment=body.get("segment"),
                                                      done=body.get("done", True), since=body.get("since"))})
            if path == "/api/read-aloud/cue":
                if set(body) != {"schemaVersion", "text"}:
                    return fail(400, "schema", "cue needs exactly schemaVersion and text (at most 240 characters)")
                data, cached, seconds = store.cue(body["text"])
            else:
                if set(body) - {"schemaVersion", "id", "chunk", "generation", "voiceId"} or not {"id", "chunk"} <= set(body):
                    return fail(400, "schema", "audio needs schemaVersion, id, chunk and optional generation or voiceId")
                if "voiceId" in body and (not isinstance(body["voiceId"], str) or not VOICE_ID.fullmatch(body["voiceId"])):
                    return fail(400, "schema", "audio voiceId is an ElevenLabs voice id")
                if "generation" in body:
                    if not isinstance(body["generation"], dict):
                        return fail(400, "schema", "audio generation needs createdAt and sourceHash")
                    data, cached, seconds = store.audio(body["id"], body["chunk"], generation=body["generation"],
                                                        voice_id=body.get("voiceId"))
                else:
                    data, cached, seconds = store.audio(body["id"], body["chunk"], voice_id=body.get("voiceId"))
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Read-Aloud-Cached", "1" if cached else "0")
            self.send_header("X-Read-Aloud-Seconds", str(seconds))
            self.end_headers()
            self.wfile.write(data)
        except HistoryRequestGone:
            self.close_connection = True
            return
        except ReadAloudError as e:
            return fail(e.code, e.status, str(e))
        except ReaderError as e:
            return fail(e.code, e.status, str(e))
        except ToolError as e:
            return fail(e.code, "schema", str(e))
        except (OSError, ValueError, UnicodeError) as e:
            return fail(502, "read-failure", "read aloud failed: " + type(e).__name__)

    # @beacon[
    #   id=opc-pane@Handler._app_metadata_route,
    #   slice_labels=opc-app-surface,opc-pane,opc-marks,
    #   kind=ast,
    #   comment=The one same-origin GET metadata surface builds all twelve registry families fail-closed, preserves the model projection and sends commit-pinned strong ETags with empty conditional 304 replies. Bare test servers resolve HEAD through the builder; no duplicate route or fallback registry exists.,
    # ]
    def _app_metadata_route(self, query):
        """Serve the authoritative metadata representation, or a source-specific structured failure."""
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ToolError(405, "App metadata is GET only")
            if query:
                raise ToolError(400, "App metadata takes no query parameters")
            source = getattr(self.server, "companion_source", None)
            commit = source.get("commit") if isinstance(source, dict) else None
            payload = app_metadata.build_metadata(commit=commit)
            etag = app_metadata.etag_for(payload)
            validators = [value.strip().removeprefix("W/").strip()
                          for value in self.headers.get("If-None-Match", "").split(",")]
            headers = {"ETag": etag}
            if etag in validators or "*" in validators:
                return self._send(304, b"", cache_control="no-cache", headers=headers)
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return self._send(200, body, cache_control="no-cache", headers=headers)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, structured_http_error(error.code, {
                "status": getattr(error, "status", "request"), "error": str(error)}))
        except Exception as error:
            return self._json(500, {"ok": False, "error": {
                "code": "metadata_unavailable", "severity": "error", "message": str(error),
                "details": {"source": getattr(error, "source", "app_metadata"),
                            "reason": getattr(error, "reason", str(error))}}})

    # @beacon[
    #   id=opc-pane@Handler._glimpse_route,
    #   slice_labels=opc-pane,opc-view,opc-app-surface,
    #   kind=ast,
    #   comment=The guarded View funnel validates discriminated render requests, returns typed resolutions and notices, and shares structured HTTP failures. Legacy parcel callers retain their exact reads. Catalog supports the injected owner and request-local factory; independent refresh observation still bypasses MCP initialization without a cache or rendering gate.,
    # ]
    def _glimpse_route(self, path, query):
        """Typed View reads retain the existing render owner and independent broker observation."""
        from glimpse_client import (view_timing, advance_refresh_activity, unavailable_refresh_activity,
                                    validate_render_request, normalize_view_resolution)

        timing = view_timing(path)
        self._view_timing_trace = timing.__enter__()
        try:
            self._claude_origin()
            methods = {"/api/glimpse/render": "POST", "/api/glimpse/catalog": "GET", "/api/glimpse/cache-refresh": "POST",
                       "/api/glimpse/docks": "POST", "/api/glimpse/ancestors": "POST", "/api/glimpse/writer": "POST",
                       "/api/glimpse/refresh-activity": "GET"}
            if path not in methods:
                raise ToolError(404, "unknown glimpse route")
            if self.command != methods[path]:
                raise ToolError(405, "method not allowed for glimpse route")
            if query:
                raise ToolError(400, "glimpse routes take no query parameters")
            factory = getattr(self.server, "glimpse_client_factory", GlimpseClient)
            glimpse_override = getattr(self.server, "glimpse", None)
            if path == "/api/glimpse/refresh-activity":
                try:
                    response, point = factory().read_refresh_activity()
                    response, _ = advance_refresh_activity(response, point)
                except (GlimpseError, OSError, ValueError, TypeError):
                    response = unavailable_refresh_activity()
                return self._glimpse_json(200, response)
            now = lambda: datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
            if path.endswith("catalog"):
                if glimpse_override is not None:
                    return self._glimpse_json(200, glimpse_override.catalog())
                response = {"schemaVersion": 1, "ok": True, "groups": [], "docks": [], "errors": [], "notices": []}
                for key, family, verb, params in (("groups", "slice_group", "list", {"detail": "full"}),
                                                 ("docks", "anchor", "dock.list", {"detail": "full", "favorites_only": True})):
                    try:
                        if "client" not in locals():
                            client = factory()
                        response[key] = glimpse_catalog_rows(client.call(family, verb, params), key)
                    except (GlimpseError, ValueError, TypeError) as error:
                        detail = str(error) if isinstance(error, GlimpseError) else "Malformed Workflowy inventory reply"
                        if "client" in locals() and hasattr(client, "safe_error"):
                            detail = client.safe_error(detail)
                        response["errors"].append({"source": key, "error": NO_GLIMPSE_TAB + " " + detail})
                        response["notices"].append({"code": "catalog_unavailable", "severity": "warning",
                                                    "message": NO_GLIMPSE_TAB + " " + detail})
                response["readAt"] = now()
                return self._glimpse_json(200, response)
            if self.headers.get_content_type() != "application/json":
                raise ToolError(400, "glimpse POST requires application/json")
            data = self._bounded_json(TOOL_PART_LIMIT)
            render_request = None
            if path.endswith("/render") and isinstance(data, dict) and "render_request" in data:
                if set(data) != {"render_request"}:
                    raise ToolError(400, "render takes one render_request")
                render_request = validate_render_request(data["render_request"])
                options = glimpse_options(render_request.get("options", {}))
                if glimpse_override is not None:
                    return self._glimpse_json(200, glimpse_override.render(render_request))
                kind = render_request["kind"]
                if kind == "estate":
                    # A single parcel is also an estate. include_rows selects its existing run funnel,
                    # preserving formal specs and focused row occurrences without a second wire grammar.
                    data = {"kind": "parcel" if options.get("include_rows") else "estate",
                            "value": render_request["ref"], "options": options}
                elif kind in ("tags", "symbols"):
                    data = {"kind": "parcel", "value": {kind: render_request[kind], "root": render_request["root"]},
                            "options": options}
                else:
                    value = "modal" if kind == "modal" else {kind: render_request["ref"]}
                    data = {"kind": "parcel", "value": value, "options": options}
            if path.endswith("cache-refresh"):
                if data != {}:
                    raise ToolError(400, "cache-refresh requires an empty JSON object")
                monotonic = time.monotonic()
                last = getattr(self.server, "glimpse_refresh_attempt", None)
                if last is not None and monotonic - last < 30:
                    return self._glimpse_json(429, {"schemaVersion": 1, "status": "throttled", "error": "Cache refresh was attempted within the last 30 seconds", "retryAfterSeconds": math.ceil(30 - (monotonic - last))})
                self.server.glimpse_refresh_attempt = monotonic
                attempted = now()
                try:
                    factory().call("system", "cache.refresh", {})
                except GlimpseError as error:
                    return self._glimpse_json(502, {"schemaVersion": 1, "status": "daemon", "error": str(error), "attemptedAt": attempted})
                return self._glimpse_json(200, {"schemaVersion": 1, "attemptedAt": attempted, "completedAt": now()})
            if path.endswith("/docks"):
                # View's Dock picker: every Dock (not just favorites) and/or the local Docks, as dock.list lists them;
                # {} is exactly the catalog's favorites call. A failure is reported beside an empty list, never a 5xx.
                if not isinstance(data, dict) or set(data) - {"all", "local"} or not all(isinstance(v, bool) for v in data.values()):
                    raise ToolError(400, "docks takes only boolean all and local")
                params = {"detail": "full", "favorites_only": not data.get("all", False)}
                if data.get("local"):
                    params["include_local"] = True
                response = {"schemaVersion": 1, "all": data.get("all", False), "local": data.get("local", False), "docks": [], "errors": []}
                client = None
                try:
                    client = factory()
                    response["docks"] = glimpse_catalog_rows(client.call("anchor", "dock.list", params), "docks")
                except (GlimpseError, ValueError, TypeError) as error:
                    detail = str(error) if isinstance(error, GlimpseError) else "Malformed Workflowy inventory reply"
                    if client is not None and hasattr(client, "safe_error"):
                        detail = client.safe_error(detail)
                    response["errors"].append({"source": "docks", "error": NO_GLIMPSE_TAB + " " + detail})
                response["readAt"] = now()
                return self._glimpse_json(200, response)
            if path.endswith("/writer"):
                if (not isinstance(data, dict) or set(data) - {"handle", "candidate", "call"} or
                        not isinstance(data.get("handle"), str) or
                        any(not isinstance(data[k], str) or not data[k].strip() or len(data[k]) > 512 for k in ("candidate", "call") if k in data) or
                        ("call" in data and "candidate" not in data)):
                    raise ToolError(400, "writer takes a handle, optional candidate id and optional call key for that candidate")
                handle = data['handle'].strip()
                if not handle or len(handle) > 200 or '\n' in handle or '\r' in handle:
                    raise ToolError(400, "writer needs one handle")
                sources = getattr(self.server, 'view_writer_sources', None)
                sources = sources() if sources else WriterSources(getattr(self.server, 'claude_reader', _claude_reader),
                                                                  getattr(self.server, 'history_archive', _history_archive))
                return self._glimpse_json(200, resolve_writer(handle, factory(), sources, data.get('candidate'), data.get('call')))
            if path.endswith("ancestors"):
                # Where one node lives: the daemon's own F3 ancestor chain (H1 = root, ⚓ ⭐ Ⓛ 🗺️ 📄 markers), as Markdown.
                if not isinstance(data, dict) or set(data) - {"handle", "uuids"} or not isinstance(data.get("handle"), str):
                    raise ToolError(400, "ancestors takes a handle and optional uuids")
                handle, uuids = data["handle"].strip(), data.get("uuids", "leaf")
                if not handle or len(handle) > 200 or "\n" in handle or "\r" in handle or uuids not in ("leaf", "every-level", "none"):
                    raise ToolError(400, "ancestors needs one handle and uuids leaf, every-level or none")
                markdown = factory().call("node", "ancestors", {"node_handle": handle, "uuids": uuids})
                if not isinstance(markdown, str):
                    raise GlimpseError("Workflowy ancestors did not return Markdown text")
                return self._glimpse_json(200, {"schemaVersion": 1, "handle": handle, "uuids": uuids, "markdown": markdown,
                                                "bytes": len(markdown.encode("utf-8")), "renderedAt": now()})
            if not isinstance(data, dict) or set(data) - {"kind", "value", "options"} or data.get("kind") not in ("parcel", "estate") or "value" not in data:
                raise ToolError(400, "expected kind parcel/estate, value, and optional options")
            options = glimpse_options(data.get("options", {}))
            value = data["value"]
            if not isinstance(value, (str, dict)):
                raise ToolError(400, "value must be a string or object; estate arrays use a JSON string")
            if not (render_request is not None and render_request["kind"] == "modal"):
                validate_glimpse_value(value, estate=data["kind"] == "estate")
            # Arrays are an estate JSON-string form in the daemon's public handle grammar.
            if data["kind"] == "estate":
                if "include_rows" in options:
                    raise ToolError(400, "include_rows applies to parcel renders only, never an estate")
                family, verb = "glimpse", "estate"
                params = {"handle": value, "mode": "output", "as_markdown": True, **options}
            else:
                parcel = value
                if isinstance(value, str) and value.lstrip().startswith("{"):
                    parcel = strict_json(value)
                explicit_dock = isinstance(parcel, dict) and ("dock" in parcel or (parcel.get("kind") == "dock" and "ref" in parcel))
                if explicit_dock:
                    family, verb = "anchor", "dock.render"
                    params = {"dock_handle": parcel.get("dock", parcel.get("ref")), "as_markdown": True,
                              "descend_policy": "all" if parcel.get("descend", False) else "stop_at_child_anchors", **options}
                    if "recursive" in parcel:
                        params["recursive"] = parcel["recursive"]
                else:
                    family, verb = "glimpse", "run"
                    params = {"render_spec": value, "as_markdown": True, **options}
            try:
                client = factory()
                try:
                    reply = client.call(family, verb, params)
                except GlimpseError as error:
                    # A daemon that refuses include_rows reports structured code forbidden_parameter with
                    # extra.parameters naming it: render once more without only it. Any other error stays an error.
                    fault = getattr(error, "error", None) or {}
                    extra = fault.get("extra") if isinstance(fault, dict) else None
                    forbidden = extra.get("parameters") if isinstance(extra, dict) else None
                    if not ("include_rows" in params and isinstance(fault, dict)
                            and fault.get("code") == "forbidden_parameter"
                            and isinstance(forbidden, list) and "include_rows" in forbidden):
                        raise
                    params = {key: item for key, item in params.items() if key != "include_rows"}
                    reply = client.call(family, verb, params)
            except GlimpseError as error:
                from workflowy_invocation import tool_error_code
                message = str(error)
                code = tool_error_code(error)
                if code in ("no_live_workflowy_tab", "no_browser_connected"):
                    message = NO_GLIMPSE_TAB + " " + message
                elif code == "unknown_target_tab":
                    message = UNKNOWN_GLIMPSE_TARGET + " " + message
                raise GlimpseError(message, getattr(error, "error", None)) from None
            rows = spec = left_out = None
            notices = []
            if params.get("include_rows") is True and isinstance(reply, dict):
                # The daemon's {markdown, rows, render_spec?} envelope: rows and spec are forwarded as they came, and the
                # finalizer's status lines beside them as notices (never spliced into the Markdown).
                markdown, rows, spec = reply.get("markdown"), reply.get("rows"), reply.get("render_spec")
                if not isinstance(rows, list) or not (spec is None or isinstance(spec, dict)):
                    raise GlimpseError("Workflowy render returned a malformed row-list envelope")
                notices = glimpse_notices(reply)
                left_out = glimpse_archives_left_out(reply)
            else:
                markdown = reply
            if not isinstance(markdown, str):
                raise GlimpseError("Workflowy render did not return Markdown text")
            response = {"schemaVersion": 1, "markdown": markdown, "bytes": len(markdown.encode("utf-8")),
                        "renderedAt": now(), "request": {"kind": data["kind"], "value": value, "options": options}}
            if rows is not None:
                response["rows"] = rows
            if spec is not None:
                response["render_spec"] = spec
            if notices:
                response["notices"] = notices
            if left_out:
                response["archivesLeftOut"] = left_out
            if render_request is not None:
                response.update(ok=True, view_resolution=normalize_view_resolution(render_request, reply),
                                rows=rows, root_summary=reply.get("root_summary", rows[0] if rows else None)
                                if isinstance(reply, dict) else None,
                                archives_left_out=left_out or 0,
                                notices=[line if isinstance(line, dict) else {
                                            "code": "render_notice", "severity": "warning", "message": line}
                                         for line in notices])
            return self._glimpse_json(200, response)
        except ReaderError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": "request", "error": str(error)})
        except GlimpseError as error:
            return self._glimpse_json(502, {"schemaVersion": 1, "status": "daemon", "error": str(error)})
        except (ValueError, TypeError, UnicodeError, RecursionError) as error:
            return self._glimpse_json(400, {"schemaVersion": 1, "status": "request",
                                          "error": str(error) or "invalid glimpse request or UTF-8 text"})
        finally:
            timing.__exit__(*sys.exc_info())
            self._view_timing_trace = None

    def _glimpse_json(self, code, response):
        """Apply typed failures and the existing 16 MiB final-wire convention without altering _json's splice."""
        from glimpse_client import _view_timing_event

        _view_timing_event("App response encoding start", status=code)
        path = urlsplit(getattr(self, "path", "")).path
        if path.startswith("/api/glimpse/") or path == "/api/boom":
            response = structured_http_error(code, response)
        raw = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _view_timing_event("App response encoding end", status=code, wire_bytes=len(raw))
        if len(raw) > TOOL_UPSTREAM_LIMIT:
            return self._json(413, {"schemaVersion": 1, "status": "size", "error": "glimpse response exceeds 16 MiB wire limit"})
        return self._send(code, raw)

    # @beacon[
    #   id=opc-pane@Handler._page_source_plan,
    #   slice_labels=opc-pane,opc-runtime-code,
    #   kind=ast,
    #   comment=Selects the companion and NEXUS snapshots for HTML routes and /api/pane-quiet readback: resolves newest locally published (C1, N1) via source_store.latest_published, compares running C0's server-executing Python closure (transcription-pane/*.py + transitive scripts/**/*.py + loaded sys.modules) against C1, serves (C1, N1) when unchanged or holds paired (C0, N0) with restart-required meta tags when server and browser/NEXUS assets both changed, and honors materialized server-compatible ?_c=&_n= iframe pins without Git I/O.,
    # ]
    def _page_source_plan(self, query: str = "") -> dict:
        store = getattr(self.server, "source_store", None)
        c0 = getattr(self.server, "companion_source", None)
        n0 = getattr(self.server, "nexus_source", None)
        if not callable(getattr(store, "latest_published", None)):
            raise ValueError("SourceStore with latest_published is required")
        if not isinstance(c0, dict) or not isinstance(n0, dict) or not c0.get("commit") or not n0.get("commit"):
            raise ValueError("companion_source and nexus_source must be bound dicts")

        c1 = store.latest_published("opencode-companion").to_dict()
        n1 = store.latest_published("workflowy-nexus-mcp-tools").to_dict()
        compat = _server_compat(self.server, c0, c1)

        if compat.compatible:
            served_companion = c1
            served_nexus = n1
            restart_required = False
            extra_meta: dict[str, str] | None = None
        else:
            nexus_changed = _nexus_renderer_changed(self.server, n0, n1)
            served_companion = c0
            served_nexus = n0
            restart_required = bool(compat.companion_browser_changed or nexus_changed)
            if restart_required:
                extra_meta = {
                    "opc-page-restart-required": "1",
                    "opc-latest-companion-commit": c1["commit"],
                    "opc-changed-server-files": ",".join(compat.changed_server_files),
                }
                if n1["commit"] != n0["commit"]:
                    extra_meta["opc-latest-nexus-commit"] = n1["commit"]
            else:
                extra_meta = None

        if query:
            qs = parse_qs(query, keep_blank_values=False)
            raw_c = (qs.get("_c") or [None])[0]
            raw_n = (qs.get("_n") or [None])[0]
            pin_c = raw_c if isinstance(raw_c, str) and re.fullmatch(r"[0-9a-f]{40}", raw_c) else None
            pin_n = raw_n if isinstance(raw_n, str) and re.fullmatch(r"[0-9a-f]{40}", raw_n) else None
            if pin_c is not None:
                pin_c_root = self._resolve_commit_root("opencode-companion", pin_c, "companion_source", rematerialize=False)
                if pin_c_root is not None:
                    pin_c_dict = c0 if pin_c == c0["commit"] else {"commit": pin_c, "root": str(pin_c_root)}
                    if _server_compat(self.server, c0, pin_c_dict).compatible:
                        served_companion = pin_c_dict
                        if pin_n is not None:
                            pin_n_root = self._resolve_commit_root("workflowy-nexus-mcp-tools", pin_n, "nexus_source", rematerialize=False)
                            if pin_n_root is not None:
                                served_nexus = n0 if pin_n == n0["commit"] else {"commit": pin_n, "root": str(pin_n_root)}
                            elif pin_c == c0["commit"] and not compat.compatible:
                                served_nexus = n0
                        elif pin_c == c0["commit"] and not compat.compatible:
                            served_nexus = n0

        return {
            "served_companion": served_companion,
            "served_nexus": served_nexus,
            "latest_companion": c1,
            "latest_nexus": n1,
            "restart_required": restart_required,
            "changed_server_files": compat.changed_server_files,
            "extra_meta": extra_meta,
        }

    def _is_on_origin_main(self, store, repository: str, commit: str) -> bool:
        """Return True iff *commit* is an ancestor of local refs/remotes/origin/main for *repository*."""
        repos = getattr(store, "repositories", None)
        checkout = repos.get(repository) if isinstance(repos, dict) else None
        if checkout is None:
            return False
        cmd = ["git", "-C", str(checkout), "merge-base", "--is-ancestor", commit, "refs/remotes/origin/main"]
        runner = getattr(store, "_runner", subprocess.run)
        try:
            if runner is subprocess.run:
                result = subprocess.run(cmd, capture_output=True, check=False, timeout=15)
            else:
                result = runner(cmd, capture_output=True, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
        return getattr(result, "returncode", 1) == 0

    def _tree_vanished(self, repository: str, commit: str, repo_root: pathlib.Path) -> bool:
        """True when a resolved commit tree was pruned (removed or lost its manifest) before file open."""
        if not repo_root.is_dir():
            return True
        store = getattr(self.server, "source_store", None)
        if store is not None and callable(getattr(store, "materialized_root", None)):
            store_root = getattr(store, "root", None)
            if store_root is not None:
                try:
                    resolved_store = pathlib.Path(store_root).resolve()
                    if resolved_store in repo_root.parents:
                        return store.materialized_root(repository, commit) is None
                except OSError:
                    pass
        return False

    # @beacon[
    #   id=opc-pane@Handler._resolve_commit_root,
    #   slice_labels=opc-pane,opc-runtime-code,
    #   kind=ast,
    #   comment=Resolves a 40-hex commit root for companion or NEXUS commit-addressed assets from the startup-pinned source dict or SourceStore; when rematerialize is true and the tree is absent (or vanished before open), checks local origin/main ancestry via git merge-base --is-ancestor and rematerializes pruned commits on origin/main history via SourceStore.materialize (returning None for any commit off origin/main).,
    # ]
    def _resolve_commit_root(
        self,
        repository: str,
        commit: str,
        pinned_attr: str,
        *,
        rematerialize: bool = True,
    ) -> pathlib.Path | None:
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            return None
        pinned = getattr(self.server, pinned_attr, None)
        if isinstance(pinned, dict) and pinned.get("commit") == commit and pinned.get("root"):
            candidate = pathlib.Path(pinned["root"]).resolve()
            if candidate.is_dir():
                return candidate
        store = getattr(self.server, "source_store", None)
        if store is None:
            return None
        existing = store.materialized_root(repository, commit)
        if existing is not None:
            return existing
        if not rematerialize:
            return None
        materialize = getattr(store, "materialize", None)
        if not callable(materialize) or not self._is_on_origin_main(store, repository, commit):
            return None
        try:
            published = materialize(repository, commit)
        except (published_source.SourceError, OSError):
            return None
        root = getattr(published, "root", None)
        if root is None:
            return None
        resolved = pathlib.Path(root).resolve()
        return resolved if resolved.is_dir() else None

    # @beacon[
    #   id=opc-pane@Handler._nexus_md_file,
    #   slice_labels=opc-pane,opc-runtime-code,
    #   kind=ast,
    #   comment=Serves allowlisted NEXUS renderer assets strictly from commit-addressed /src/nexus paths via _resolve_commit_root, rematerializing pruned commits on local origin/main history (with one retry if pruned mid-open) and returning 404 for commits off origin/main; retains origin guard and containment.,
    # ]
    def _nexus_md_file(self, path):
        try:
            self._claude_origin()
            if self.command != "GET":
                raise ToolError(405, "NEXUS files are GET only")
            rest = path.removeprefix("/src/nexus/")
            commit, sep, rel = rest.partition("/")
            if not sep or not re.fullmatch(r"[0-9a-f]{40}", commit) or not rel:
                raise ToolError(404, "NEXUS commit asset path not found")
            font = re.fullmatch(r"katex/fonts/[^/\\%]+", rel)
            if rel not in NEXUS_MD_FILES and not font:
                raise ToolError(404, "NEXUS file not allowlisted")
            for attempt in range(2):
                repo_root = self._resolve_commit_root("workflowy-nexus-mcp-tools", commit, "nexus_source")
                if repo_root is None:
                    raise ToolError(404, f"NEXUS commit {commit} is not materialized")
                root = (repo_root / "workflowy-glimpse-cache").resolve()
                file = (root / rel).resolve()
                if root not in file.parents:
                    raise ToolError(404, "NEXUS file outside configured renderer root")
                try:
                    data = file.read_bytes()
                except FileNotFoundError:
                    if attempt == 0 and (
                        self._tree_vanished("workflowy-nexus-mcp-tools", commit, repo_root) or file.is_file()
                    ):
                        continue
                    raise ToolError(404, f"Missing NEXUS asset {rel} in commit {commit}")
                except IsADirectoryError:
                    raise ToolError(404, f"Missing NEXUS asset {rel} in commit {commit}")
                ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype.endswith("javascript"):
                    ctype += "; charset=utf-8"
                return self._send(200, data, ctype, cache_control=IMMUTABLE_CACHE_CONTROL)
            raise ToolError(404, f"Missing NEXUS asset {rel} in commit {commit}")
        except ReaderError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": "request", "error": str(error)})
        except OSError:
            return self._glimpse_json(404, {"schemaVersion": 1, "status": "file", "error": "Cannot read NEXUS asset from published snapshot"})

    # @beacon[
    #   id=opc-pane@Handler._companion_asset_file,
    #   slice_labels=opc-pane,opc-runtime-code,
    #   kind=ast,
    #   comment=Serves companion browser assets (transcription-pane/static files and shared watcher JS) from commit-addressed /src/companion paths via _resolve_commit_root, rematerializing pruned commits on local origin/main history (with one retry if pruned mid-open) and returning 404 for commits off origin/main, with immutable caching and origin guard on guarded assets.,
    # ]
    def _companion_asset_file(self, path):
        if self.command != "GET":
            return self._json(405, {"error": "method not allowed"})
        rest = path.removeprefix("/src/companion/")
        commit, sep, rel = rest.partition("/")
        if not sep or not re.fullmatch(r"[0-9a-f]{40}", commit) or not rel:
            return self._json(404, {"error": "not found"})
        if rel in GUARDED_COMPANION_ASSETS:
            try:
                self._claude_origin()
            except ReaderError as e:
                return self._json(e.code, envelope(status=e.status, error=str(e)))
        is_shared = rel in ("tool-record-text.js", "tool-preview-core.js")
        for attempt in range(2):
            repo_root = self._resolve_commit_root("opencode-companion", commit, "companion_source")
            if repo_root is None:
                return self._json(404, {"error": f"companion commit {commit} not found"})
            if is_shared:
                base_root = (repo_root / "chrome-extension" / "codenomad-session-watcher").resolve()
                target = (base_root / rel).resolve()
                if base_root not in target.parents:
                    return self._json(404, {"error": "not found"})
            else:
                base_root = (repo_root / "transcription-pane" / "static").resolve()
                target = (base_root / rel).resolve()
                if base_root not in target.parents or target.suffix.lower() == ".html":
                    return self._json(404, {"error": "not found"})
            try:
                data = target.read_bytes()
            except FileNotFoundError:
                if attempt == 0 and (
                    self._tree_vanished("opencode-companion", commit, repo_root) or target.is_file()
                ):
                    continue
                return self._json(404, {"error": "not found"})
            except OSError:
                return self._json(404, {"error": "not found"})
            if is_shared:
                ctype = "text/javascript; charset=utf-8"
            else:
                ctype = mimetypes.guess_type(target.name)[0]
                if ctype is None and target.suffix.lower() == ".webmanifest":
                    ctype = "application/manifest+json"
                ctype = ctype or "application/octet-stream"
                if ctype.startswith("text/") or ctype.endswith("javascript"):
                    ctype += "; charset=utf-8"
            return self._send(200, data, ctype, cache_control=IMMUTABLE_CACHE_CONTROL)
        return self._json(404, {"error": "not found"})

    def _not_modified(self, etag, mtime):
        """A conditional GET this file version already answers: If-None-Match first, else If-Modified-Since."""
        match = self.headers.get("If-None-Match")
        if match is not None:
            tags = {tag.strip() for tag in match.split(",")}
            return "*" in tags or etag in tags or "W/" + etag in tags
        since = self.headers.get("If-Modified-Since")
        if since:
            try:
                return int(mtime) <= parsedate_to_datetime(since).timestamp()
            except (TypeError, ValueError, IndexError, OverflowError):
                return False
        return False

    # @beacon[
    #   id=opc-pane@Handler._files_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET|HEAD /files/‹absolute path›: one local file for View's images (and the Markdown modal later) behind the same origin guard as /m and /api/glimpse; the path percent-decoded, X:/ meaning /mnt/x/, no folder allowlist or type filter (NOTHING FOR DAN'S OWN GOOD); streamed in chunks with its mimetypes type, Cache-Control no-cache, an mtime+size ETag and Last-Modified, a matching If-None-Match/If-Modified-Since answered 304; a missing, directory or unreadable path is a 404 naming it.,
    # ]
    def _files_route(self, path):
        try:
            self._claude_origin()
            if self.command not in ("GET", "HEAD"):
                raise ToolError(405, "files are GET or HEAD only")
            try:
                target = files_path(path.removeprefix("/files/"), encoded=True)
            except (ValueError, UnicodeError):
                raise ToolError(400, "invalid file path") from None
            try:
                st = os.stat(target)
            except FileNotFoundError:
                raise ToolError(404, f"no such file: {target}") from None
            except OSError:
                raise ToolError(404, f"not readable: {target}") from None
            if stat.S_ISDIR(st.st_mode):
                raise ToolError(404, f"is a directory: {target}")
            if not stat.S_ISREG(st.st_mode):
                raise ToolError(404, f"not a regular file: {target}")
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
            headers = {"ETag": etag, "Last-Modified": formatdate(st.st_mtime, usegmt=True), "Cache-Control": "no-cache"}
            if self._not_modified(etag, st.st_mtime):
                self.send_response(304)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                return
            try:
                handle = open(target, "rb")
            except OSError:
                raise ToolError(404, f"not readable: {target}") from None
            with handle:
                ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype.endswith("javascript"):
                    ctype += "; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(st.st_size))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                if self.command == "HEAD":
                    return
                remaining = st.st_size
                while remaining > 0:
                    chunk = handle.read(min(FILE_CHUNK, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except ReaderError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": "file", "error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            return  # the page went on (a swipe past the image) mid-stream

    # @beacon[
    #   id=opc-pane@Handler._files_api_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=POST /api/files/meta {paths: up to 4096 absolute paths (/mnt/…, or X:/…)} behind the /files/ guard: one file_meta row per path in order (path as sent, its /files/ url, exists, bytes, mtime, type, width and height from the header, or the error: no such file, is a directory, not readable), so View sizes the lightbox before a slide opens and shows a missing file as a labelled tile; POST /api/files/list (the live gallery lines' folders and globs) goes to _files_list_route behind the same guard.,
    # ]
    def _files_api_route(self, path, query):
        try:
            self._claude_origin()
            if path not in ("/api/files/meta", "/api/files/list"):
                raise ToolError(404, "unknown files route")
            if self.command != "POST":
                raise ToolError(405, "files routes are POST only")
            if query:
                raise ToolError(400, "files routes take no query parameters")
            if self.headers.get_content_type() != "application/json":
                raise ToolError(400, "files POST requires application/json")
            data = self._bounded_json(FILES_META_BODY)
            if path == "/api/files/list":
                return self._files_list_route(data)
            paths = data.get("paths") if isinstance(data, dict) and set(data) == {"paths"} else None
            if not isinstance(paths, list) or len(paths) > FILES_META_LIMIT or not all(isinstance(p, str) and p for p in paths):
                raise ToolError(400, f"meta takes paths: a list of up to {FILES_META_LIMIT} absolute paths")
            files = []
            for raw in paths:
                try:
                    target = files_path(raw, encoded=False)
                except ValueError:
                    files.append({"path": raw, "exists": False, "error": "not an absolute path"})
                    continue
                files.append({**file_meta(target), "path": raw})
            return self._glimpse_json(200, {"schemaVersion": 1, "files": files})
        except ReaderError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": "request", "error": str(error)})

    # @beacon[
    #   id=opc-pane@Handler._files_list_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=POST /api/files/list {paths: up to 256 folder or glob paths (/mnt/…/shots/, …/*.png, or X:/…)}, behind the /files/ guard (_files_api_route): one row per path in order (path as sent, kind folder|glob, total, the image files list_images finds in natural name order as file_meta rows with their /files/ url and size, or the error a tile shows: no such folder, not a folder, not readable); at most 4096 files a call, a cut-off row says truncated. View expands a live gallery line with it at render time; no folder allowlist.,
    # ]
    def _files_list_route(self, data):
        paths = data.get("paths") if isinstance(data, dict) and set(data) == {"paths"} else None
        if not isinstance(paths, list) or len(paths) > FILES_LIST_PATHS or not all(isinstance(p, str) and p for p in paths):
            raise ToolError(400, f"list takes paths: a list of up to {FILES_LIST_PATHS} folder or glob paths")
        budget, lists = FILES_LIST_LIMIT, []
        for raw in paths:
            try:
                kind, found = list_images(files_path(raw, encoded=False))
            except ValueError as error:
                lists.append({"path": raw, "files": [], "total": 0, "error": str(error)})
                continue
            shown = found[:budget]
            budget -= len(shown)
            row = {"path": raw, "kind": kind, "total": len(found), "files": [file_meta(p) for p in shown]}
            if len(shown) < len(found):
                row["truncated"] = True
            lists.append(row)
        return self._glimpse_json(200, {"schemaVersion": 1, "lists": lists})

    # @beacon[
    #   id=opc-pane@Handler._dispatch,
    #   slice_labels=opc-pane,opc-runtime-code,opc-v2,opc-v2-toggle,
    #   kind=ast,
    #   comment=Desktop HTTP dispatch preserves origin policy for /oc/ v2 and JSON Send, routes /api/app/metadata to the sole catalog projection, and forwards v2 statelessly to 9912. HTML uses the newest compatible published snapshot through _page_source_plan, preserving paired C0/N0 restart notices and compatible iframe pins, then stamps commit-addressed assets. Startup and page-source identities remain on /api/pane-quiet; census and specialized routes retain their own funnels and the CodeNomad watcher stays local.,
    # ]
    def _dispatch(self):
        """Route the one metadata surface without changing the v2 proxy or published-page selection."""
        parsed = urlsplit(self.path)
        if parsed.path == "/v2" or parsed.path.startswith(("/v2/", "/api/v2/")):
            return self._v2_proxy(parsed)
        if parsed.path == "/api/app/metadata":
            return self._app_metadata_route(parsed.query)
        if parsed.path.startswith("/api/glimpse/"):
            return self._glimpse_route(parsed.path, parsed.query)
        if parsed.path.startswith("/src/nexus/"):
            return self._nexus_md_file(parsed.path)
        if parsed.path.startswith("/src/companion/"):
            return self._companion_asset_file(parsed.path)
        if parsed.path.startswith("/files/"):
            return self._files_route(parsed.path)
        if parsed.path.startswith("/api/files/"):
            return self._files_api_route(parsed.path, parsed.query)
        if parsed.path.lstrip("/") in GLIMPSE_PAGES and self.command != "GET":
            try:
                self._claude_origin()
            except ReaderError as error:
                return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
            return self._json(405, {"schemaVersion": 1, "status": "request", "error": "glimpse pages are GET only"})
        if parsed.path in ("/api/pane-quiet", "/api/pane-activity"):
            return self._activity_route(parsed.path, parsed.query)
        if parsed.path == "/api/app/metadata":
            return self._app_metadata_route(parsed.query)
        if parsed.path.startswith("/api/read-aloud/"):
            return self._read_aloud_route(parsed.path, parsed.query)
        if parsed.path == "/api/pins":
            return self._pins_route(parsed.query)
        if parsed.path == "/api/showcase":
            return self._showcase_route(parsed.query)
        if parsed.path == "/api/bookmarks":
            return self._bookmarks_route(parsed.query)
        if parsed.path == "/api/session-notes":
            return self._session_notes_route(parsed.query)
        if parsed.path in ("/api/item-stars", "/api/item-stars/resolve", "/api/item-stars/note-context"):
            return self._item_stars_route(parsed.path, parsed.query)
        if parsed.path.startswith("/api/marks/"):
            return self._marks_route(parsed.path[len("/api/marks/"):], parsed.query)
        if parsed.path == "/api/note-writer":
            return self._note_writer_route(parsed.query)
        if parsed.path == "/api/dictation":
            return self._dictation_route(parsed.query)
        if parsed.path == "/api/boom":
            return self._boom_route(parsed.query)
        if parsed.path == "/api/tokens":
            return self._tokens_route(parsed.query)
        if parsed.path == "/api/standing-agents" or parsed.path.startswith("/api/standing-agents/"):
            return self._standing_agents_route(parsed.path, parsed.query)
        if parsed.path == "/api/backup/status":
            return self._backup_status_route(parsed.query)
        if parsed.path == "/api/native/status":
            return self._native_status_route(parsed.query)
        if parsed.path == "/api/neon/sessions":
            return self._neon_sessions_route(parsed.query)
        if parsed.path == "/api/claude/open-sessions":
            return self._claude_open_sessions_route(parsed.query)
        if parsed.path == "/api/desk/history":
            return self._desk_history_route(parsed.query)
        if parsed.path == "/api/desk/explain":
            return self._desk_explain_route(parsed.query)
        if parsed.path == '/api/program-cards' or parsed.path.startswith('/api/program-cards/'):
            return self._program_cards_route(parsed.path, parsed.query)
        if parsed.path == '/api/program-seal':
            return self._program_seal_route(parsed.query)
        if parsed.path == '/api/program-shape':
            return self._program_shape_route(parsed.query)
        if parsed.path == "/api/view/roots":
            return self._view_roots_route(parsed.query)
        if parsed.path == "/api/cards":
            return self._cards_route(parsed.query)
        if parsed.path.startswith("/api/claude/"):
            return self._claude_route(parsed.path, parsed.query)
        if parsed.path in ("/api/tool-selection", "/api/tool-selection/clear", "/api/tool-record"):
            return self._tool_route(parsed.path, parsed.query)
        if parsed.path.startswith("/api/opencode/"):
            return self._opencode_route(parsed.path, parsed.query)
        if parsed.path == "/api/conversation/binding":
            return self._conversation_binding(parsed.query)
        if parsed.path.startswith("/api/history/"):
            return self._history_route(parsed.path, parsed.query)
        if parsed.path.startswith("/api/chatgpt/"):
            return self._chatgpt_route(parsed.path, parsed.query)
        if parsed.path == "/api/usage":
            return self._usage_route(parsed.query)
        if parsed.path == "/api/telemetry":
            return self._telemetry_route(parsed.query)
        if parsed.path in FOCUS_PATHS:
            return self._focus_route(parsed.path, parsed.query)
        if self.path == "/api/send":
            # Only the pane submits here, not the cross-origin watcher. No CORS
            # grant and no arbitrary browser-control/model mutation endpoint.
            if self.command != "POST":
                return self._json(405, {"error": "method not allowed"})
            try:
                self._claude_origin()
            except ReaderError as e:
                return self._json(e.code, {"error": str(e)})
            if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
                return self._json(403, {"error": "pane JSON Send only"})
            try:
                return self._json(200, send_prompt(json.loads(self._body())))
            except (ValueError, SendError) as e:
                return self._json(409, {"error": str(e)})
            except Exception as e:
                return self._json(502, {"error": f"Send failed: {e}"})
        if self.path.startswith("/oc/"):
            # The desktop proxy shares /m's existing loopback/opt-in Serve policy.
            try:
                self._claude_origin()
            except ReaderError as e:
                return self._json(e.code, {"error": str(e)})
            return self._proxy()
        if self.path.startswith("/api/active-session"):
            if self.command == "POST":
                if self.headers.get("Origin") not in (None, "http://127.0.0.1:9899", "http://localhost:9899"):
                    return self._json(403, {"error": "CodeNomad watcher origin only"})
                try:
                    accept_report(json.loads(self._body() or b"{}"))
                except ValueError as e:
                    return self._json(400, {"error": str(e)}, cors=True)
                return self._json(200, {"ok": True}, cors=True)
            return self._json(200, active_report(), cors=True)
        if self.command != "GET":
            return self._json(405, {"error": "method not allowed"})
        rel_raw = self.path.split("?", 1)[0].lstrip("/")
        if rel_raw not in HTML_ROUTE_MAP:
            return self._json(404, {"error": "not found"})
        if rel_raw in GUARDED_HTML_ROUTES:
            try:
                self._claude_origin(page=rel_raw in NAVIGATION_PAGES)
            except ReaderError as e:
                return self._json(e.code, envelope(status=e.status, error=str(e)))
        html_name = HTML_ROUTE_MAP[rel_raw]
        store = getattr(self.server, "source_store", None)
        extra_meta: dict[str, str] | None = None
        if callable(getattr(store, "latest_published", None)):
            try:
                plan = self._page_source_plan(parsed.query)
            except published_source.SourceError as error:
                return self._json(503, {"error": str(error), "code": error.code})
            except ValueError as error:
                return self._json(503, {"error": str(error)})
            companion_source = plan["served_companion"]
            nexus_source = plan["served_nexus"]
            extra_meta = plan["extra_meta"]
            static_base = (pathlib.Path(companion_source["root"]) / "transcription-pane" / "static").resolve()
        else:
            companion_source = getattr(self.server, "companion_source", None)
            nexus_source = getattr(self.server, "nexus_source", None)
            static_base = STATIC
            if isinstance(companion_source, dict) and companion_source.get("root"):
                candidate_static = (pathlib.Path(companion_source["root"]) / "transcription-pane" / "static").resolve()
                if (candidate_static / html_name).is_file():
                    static_base = candidate_static
        f = (static_base / html_name).resolve()
        if static_base not in f.parents or not f.is_file():
            return self._json(404, {"error": "not found"})
        try:
            stamped = published_source.asset_document(
                f.read_bytes(), companion_source, nexus_source, extra_meta=extra_meta
            )
        except ValueError as error:
            return self._json(503, {"error": str(error)})
        self._send(200, stamped, "text/html; charset=utf-8")

    def do_OPTIONS(self):
        path = urlsplit(self.path).path
        if path == "/api/app/metadata":
            return self._json(403, structured_http_error(403, {"status": "origin",
                               "error": "App metadata grants no cross-origin preflight"}))
        if self._cloudflare_bound():
            return self._json(403, envelope(status="origin", error="the Cloudflare door grants no cross-origin preflight"))
        if path == "/v2" or path.startswith(("/v2/", "/api/v2/")):
            return self._json(403, {"ok": False, "error": "Manager v2 routes grant no cross-origin preflight"})
        if path.startswith(("/api/glimpse/", "/src/nexus/")) or path.lstrip("/") in GLIMPSE_PAGES:
            return self._json(403, {"schemaVersion": 1, "status": "origin", "error": "glimpse grants no cross-origin preflight"})
        if path.startswith("/src/companion/"):
            return self._json(403, {"schemaVersion": 1, "status": "origin", "error": "companion assets grant no cross-origin preflight"})
        if path.startswith(("/files/", "/api/files/")):
            return self._json(403, {"schemaVersion": 1, "status": "origin", "error": "files grant no cross-origin preflight"})
        if path.startswith("/api/read-aloud/"):
            return self._json(403, {"schemaVersion": 1, "status": "origin", "error": "read aloud grants no cross-origin preflight"})
        if urlsplit(self.path).path in ("/sessions", "/sessions.html", "/sessions.js", "/sessions.css"):
            return self._json(403, {"error": "history page grants no cross-origin preflight"})
        if urlsplit(self.path).path == "/tool-preview-core.js":
            return self._json(403, {"error": "preview core grants no cross-origin preflight"})
        if urlsplit(self.path).path.startswith("/oc/"):
            return self._json(403, {"error": "OpenCode proxy grants no cross-origin preflight"})
        if path == "/api/cards":
            return self._json(403, envelope(status="origin", error="cards route grants no cross-origin preflight"))
        if urlsplit(self.path).path.startswith("/api/claude/"):
            return self._json(403, envelope(status="origin", error="Claude routes grant no cross-origin preflight"))
        if urlsplit(self.path).path.startswith("/api/opencode/"):
            return self._json(403, {"error": "OpenCode sidebar routes grant no cross-origin preflight"})
        if path.startswith('/api/chatgpt/'):
            return self._json(403, {'schemaVersion': 1, 'backend': 'chatgpt-accounts', 'status': 'origin',
                                    'error': 'GPT account routes grant no cross-origin preflight'})
        if urlsplit(self.path).path == "/api/usage":
            return self._json(403, {"error": "usage route grants no cross-origin preflight"})
        if urlsplit(self.path).path == "/api/telemetry":
            return self._json(403, {"error": "telemetry route grants no cross-origin preflight"})
        if path.startswith("/api/history/"):
            return self._json(403, {"schemaVersion": 1, "backend": "history", "status": "origin",
                                    "error": "History routes grant no cross-origin preflight"})
        if path == "/api/pins":
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "pins grant no cross-origin preflight"})
        if path == "/api/showcase":
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "showcase grants no cross-origin preflight"})
        if path == "/api/bookmarks":
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "bookmarks grant no cross-origin preflight"})
        if path == "/api/session-notes":
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "session notes grant no cross-origin preflight"})
        if path in ("/api/item-stars", "/api/item-stars/resolve", "/api/item-stars/note-context"):
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "item stars grant no cross-origin preflight"})
        if path.startswith("/api/marks/"):
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "marks grant no cross-origin preflight"})
        if path == "/api/note-writer":
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "the note writer grants no cross-origin preflight"})
        if path == "/api/dictation":
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "dictation grants no cross-origin preflight"})
        if path == "/api/boom":
            return self._json(403, {"schemaVersion": 1, "status": "error",
                                    "error": "Boom grants no cross-origin preflight"})
        if path == "/api/tokens" or path.lstrip("/") in TOKENS_PAGES:
            return self._json(403, {"schemaVersion": 1, "status": "error",
                                    "error": "Tokens grants no cross-origin preflight"})
        if path == "/api/standing-agents" or path.startswith("/api/standing-agents/"):
            return self._json(403, {"schemaVersion": 1, "ok": False,
                                    "error": "standing agents grant no cross-origin preflight"})
        if path == "/api/backup/status":
            return self._json(403, {"schemaVersion": 1, "ok": False,
                                    "error": "the backup status grants no cross-origin preflight"})
        if path == "/api/native/status":
            return self._json(403, {"schemaVersion": 1, "ok": False,
                                    "error": "the native status grants no cross-origin preflight"})
        if path == "/api/desk/history":
            return self._json(403, {"schemaVersion": 1, "ok": False,
                                    "error": "the Desk's history grants no cross-origin preflight"})
        if path == "/api/desk/explain":
            return self._json(403, {"schemaVersion": 1, "ok": False,
                                    "error": "the Desk's report action grants no cross-origin preflight"})
        if path == '/api/program-cards' or path.startswith('/api/program-cards/'):
            return self._json(403, {'schemaVersion': 1, 'status': 'origin',
                                    'error': 'program cards grant no cross-origin preflight'})
        if path == '/api/program-seal':
            return self._json(403, {'schemaVersion': 1, 'status': 'origin',
                                    'error': 'the seal queue grants no cross-origin preflight'})
        if path == '/api/program-shape':
            return self._json(403, {'schemaVersion': 1, 'status': 'origin',
                                    'error': 'the program shape grants no cross-origin preflight'})
        if path == "/api/view/roots":
            return self._json(403, {"schemaVersion": 1, "status": "origin",
                                    "error": "recent roots grant no cross-origin preflight"})
        if urlsplit(self.path).path in ("/api/tool-selection", "/api/tool-selection/clear", "/api/tool-record"):
            return self._json(403, {"error": "inspector does not grant cross-origin preflight"})
        if urlsplit(self.path).path in FOCUS_PATHS:
            return self._json(403, {"error": "Open in CodeNomad grants no cross-origin preflight"})
        if self.path == "/api/send":
            return self._json(403, {"error": "pane same-origin Send only"})
        if urlsplit(self.path).path in ("/api/pane-quiet", "/api/pane-activity"):
            return self._json(403, {"error": "pane activity grants no cross-origin preflight"})
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = do_HEAD = _route


class _TimestampedDiagnosticStream:
    """Line-buffered, pipe-safe text stream that timestamps every line and writes via DiagnosticLog.

    Replaces transcription-pane/start.sh's external awk + diagnostic_log.py process substitutions so
    V1 runs with zero pipe helper subprocesses, zero leaked caller binding env vars or FDs, and
    identical %Y-%m-%dT%H:%M:%S%z timestamps + 4 MiB / 2 MiB bounded tails.
    """

    encoding = "utf-8"

    def __init__(self, diag_log, *, lock: threading.Lock | None = None, clock=time.localtime) -> None:
        self._diag = diag_log
        self._lock = lock or threading.Lock()
        self._clock = clock
        self._pending = ""

    def isatty(self) -> bool:
        return False

    def _stamp(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S%z", self._clock())

    def _emit_lines(self, lines: list[str]) -> None:
        if not lines:
            return
        stamp = self._stamp()
        payload = "".join(f"{stamp} {line}\n" for line in lines)
        try:
            self._diag.write(payload)
        except OSError:
            pass

    def write(self, data: str) -> int:
        if not data:
            return 0
        text = str(data)
        with self._lock:
            combined = self._pending + text
            parts = combined.split("\n")
            self._pending = parts.pop()
            if parts:
                self._emit_lines(parts)
        return len(text)

    def flush(self) -> None:
        with self._lock:
            if self._pending:
                pending = self._pending
                self._pending = ""
                self._emit_lines([pending])


def _install_diagnostic_log(log_path: str | pathlib.Path) -> _TimestampedDiagnosticStream:
    """Route stdout, stderr, and stdout/stderr logging StreamHandlers through bounded timestamped DiagnosticLog."""
    import logging
    import diagnostic_log  # type: ignore[import-not-found]
    diag = diagnostic_log.DiagnosticLog(pathlib.Path(log_path))
    shared_lock = threading.Lock()
    old_out, old_err = sys.stdout, sys.stderr
    out_stream = _TimestampedDiagnosticStream(diag, lock=shared_lock)
    err_stream = _TimestampedDiagnosticStream(diag, lock=shared_lock)
    sys.stdout = out_stream  # type: ignore[assignment]
    sys.stderr = err_stream  # type: ignore[assignment]
    for h in list(logging.getLogger().handlers):
        if isinstance(h, logging.StreamHandler) and getattr(h, "stream", None) in (old_out, old_err):
            h.stream = err_stream
    return err_stream


# @beacon[
#   id=opc-pane@main,
#   slice_labels=opc-runtime-code,opc-pane,opc-view,
#   kind=ast,
#   comment=Starts PaneHTTPServer (whose shutdown wakes parked /api/cards requests with 503), optional pipe-free --log-file timestamped DiagnosticLog redirection, resident readers, the pane-sampler, background C0 server-Python-closure precomputation (preventing post-push ast.parse request stampedes) and the one program-cards-builder from the bound companion snapshot; card routes read only that builder publication. Each waiting View owns one request thread. Startup companion_source (C0) and nexus_source (N0, honoring --nexus-commit) remain the running-code identities on /api/pane-quiet while HTML routes follow the newest server-compatible published snapshot via _page_source_plan; activation retains the quiet restart.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Transcription pane HTTP server")
    parser.add_argument("--nexus-commit", default=None, help="Pinned 40-hex NEXUS commit materialized before restart")
    parser.add_argument("--log-file", default=None, help="Bounded timestamped diagnostic log path (pipe-free)")
    args = parser.parse_args(argv)

    if args.log_file:
        _install_diagnostic_log(args.log_file)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)

    store = published_source.SourceStore()
    companion_source = published_source.identity_from_file(__file__)
    if companion_source is None:
        print(
            "transcription-pane: refusing unbound startup outside a published companion snapshot; "
            "launch via transcription-pane/start.sh",
            file=sys.stderr,
            flush=True,
        )
        return 1
    try:
        if args.nexus_commit:
            nexus_source = store.materialize("workflowy-nexus-mcp-tools", args.nexus_commit).to_dict()
        else:
            nexus_source = store.select_published("workflowy-nexus-mcp-tools", refresh=False).to_dict()
    except published_source.SourceError as error:
        print(
            f"transcription-pane: published NEXUS renderer selection failed ({error.code}): {error}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    httpd = PaneHTTPServer((HOST, PORT), Handler)
    httpd.remote_origin_policy = load_remote_policy()
    door = getattr(httpd.remote_origin_policy, "cloudflare", None)
    if door is not None:  # fetch the Access keys now, off the request path; a failure prints one line
        threading.Thread(target=door.verifier.warm, name="cloudflare-access-keys", daemon=True).start()
    httpd.source_store = store
    httpd.companion_source = companion_source
    httpd.nexus_source = nexus_source
    # Warm C0's server Python closure off the request path so post-push HTML requests never stampede ast.parse.
    threading.Thread(
        target=_warm_server_python_closure,
        args=(httpd, companion_source),
        name="server-closure-warm",
        daemon=True,
    ).start()
    # The sidebar tree asks Meta (spec VXED27 §5 M13): one batch read of its index a read, wired here only, so a test
    # that imports this module never opens the live store.
    _hub.cards = _program_cards
    _hub.start()
    httpd.room_hub = _hub
    _opencode_programs.places = _claude_reader.places = _hub.places
    global _seal_queue, _seal_scan, _pause_reader, _reaping_reader
    _pause_reader = lambda: thaw(_hub.require_ready().pauses_by_program)
    _reaping_reader = lambda: thaw(_hub.health_snapshot(max_age=5.0)["reaping_queue"])
    _seal_queue = SealQueue().start()  # the one seal worker: a part-run queue is picked up again after a restart
    _seal_scan = SealScan().start()    # the status scan: a minute after start, then every universe_idle_scan_minutes
    httpd.program_card_snapshot = pane_program_cards.SnapshotBuilder(
        _program_cards, _session_universe.pins, _session_universe,
        pauses=None,  # the builder's own incremental Room program snapshot carries every canonical pause
        seals=lambda: pane_program_cards.seal_block(httpd, default_queue=_seal_queue, default_scan=_seal_scan)).start()
    httpd.pane_sampler = PaneSampler().start()  # the pane-sampler thread: every route timed, stacks past one core
    print(f"transcription pane on http://{HOST}:{PORT}  (OpenCode: {OPENCODE_BASE})", flush=True)
    def _on_sigterm(_signum, _frame):
        threading.Thread(target=httpd.shutdown, daemon=True, name="pane-shutdown").start()
    previous_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        _claude_reader.claude_list.close()
        httpd.program_card_snapshot.close()
        _opencode_programs.close()
        _hub.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
