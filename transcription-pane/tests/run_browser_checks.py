"""Actual-markup checks with inert IO, isolated headless Chromium and ephemeral loopback HTTP.

HTTP supplies real same-origin postMessage semantics (unlike file://).
No production pane, native host, credentials or browser profile is used.
Native-dialog phone fixtures use real frames and retain their completion-marker requirement.
Browser and Node are one Linux pair: scripts/headless_chrome.sh (--full-chrome, private /tmp/oc-chrome-* profile,
--headless=new) and WSL Linux Node (/home/daniel347x/.local/bin/node or explicit absolute --node / OC_BROWSER_NODE),
never Windows chrome.exe/node.exe and never found by bare PATH name. provenance.json in the receipt names the pair and trees.
"""
import argparse
import functools
import html
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import unquote, urlsplit

from browser_scratch import chrome_profile, receipt_dir, sweep_profiles

FIXTURE_ALIASES = {'phone-storage': 'phone-manager.html?storage=1',
                   'phone-storage-baseline': 'phone-manager.html?storage=1&baseline=1', 'phone-journal': 'phone-manager.html?journal=1',
                   # U23: each query flag builds an existing fixture's real frame(s) and runs only that piece's checks; without
                   # the flag those fixtures' URLs, drivers, check sets and results are unchanged.
                   'u23-p5-history': 'history.html?u23=p5', 'u23-p6-history': 'history.html?u23=p6',
                   'u23-p7-item-stars': 'item-stars.html?u23=p7',
                   'u23-p9-phone-opencode-managers': 'phone-opencode-managers.html?u23=p9',
                   'u23-p10-phone-viewer': 'phone-viewer.html?u23=p10', 'u23-p11-phone-viewer': 'phone-viewer.html?u23=p11',
                   'u23-p12-storage': 'history.html?u23=p12'}
FIXTURE_ALIASES['starred-hide-witness-no-anchor'] = 'starred-hide-witness.html?anchor=none'
# U23's seven query-isolated acceptance suites (each an alias above); each runs only its piece's checks, through the
# real-frame CDP driver, and reports a non-empty result.
U23_SUITES = ('u23-p5-history', 'u23-p6-history', 'u23-p7-item-stars', 'u23-p9-phone-opencode-managers',
              'u23-p10-phone-viewer', 'u23-p11-phone-viewer', 'u23-p12-storage')
BASELINE_SUITES = {f'conversation-baseline-{source}-{rows}': f'conversation-baseline.html?source={source}&rows={rows}'
                   for source in ('host-stored', 'host-replay', 'opencode', 'history') for rows in (531, 965, 1290)}
BASELINE_SUITES['u25-p55-piece-check-390'] = 'u25-p55-piece-check.html?width=390&settled=1'
BASELINE_SUITES['u25-p55-piece-control'] = 'u25-p55-piece-check.html?control=1'
BASELINE_SUITES['u25-p55-piece-narrow'] = 'u25-p55-piece-check.html?control=1&width=390'
BASELINE_SUITES['u25-p55-piece-narrow-tool'] = 'u25-p55-piece-check.html?control=1&width=390&settled=1&only=tool%20row%20empty'
# The original class-restoration controls and the native-anchor ablation are opt-in evidence, never default acceptance.
EVIDENCE_SUITES = ('u25-p55-piece-control', 'u25-p55-piece-narrow', 'u25-p55-piece-narrow-tool', 'phone-storage-baseline', 'starred-hide-witness-no-anchor')
SUITES = ('elevenlabs-refine-scopes', 'mobile-reply-dictation', 'model-picker', 'claude-live-sessions', 'claude-manager', 'claude-sessions', 'claude-mode', 'phone-storage', 'phone-journal',
          'claude-voice', 'tool-inspector', 'claude-target-stability', 'claude-login-renewal', 'message-markdown', 'phone-table-widths', 'view-table-widths', 'conversation-status-line',
          'claude-follow', 'refine-context', 'refine-edited', 'chatgpt-accounts', 'phone-manager', 'phone-programs', 'phone-viewer', 'phone-paging', 'phone-paging-fling', 'phone-quiet-hold', 'phone-thinking', 'phone-glare', 'help-modal', 'opencode-conversations',
          'teams-break', 'paste-markdown', 'diff-view', 'glimpse-view', 'boom-view', 'tokens-view', 'handle-links', 'view-history', 'view-saved', 'desktop-view', 'phone-caret', 'glimpse-lightbox', 'glimpse-lightbox-sheet', 'glimpse-lightbox-desktop',
          'standing-agents', 'backup-warning',
          'glimpse-lightbox-live', 'glimpse-lightbox-compare', 'phone-composer', 'desktop-toast',
          'opencode-managers', 'phone-opencode-managers', 'held-send', 'phone-keyboard-reading', 'phone-wispr-first-tap', 'phone-shell-lifetime', 'history', 'ribbon-sidebar', 'phone-programs-max',
          'pane-toggles', 'programs-return', 'empty-manager-offer', 'new-session-buttons', 'session-family-dropdown', 'sidebar-folds', 'sidebar-shell-waits', 'sidebar-pinned', 'sidebar-manager-rows', 'sidebar-sections', 'sidebar-compact-header', 'sidebar-favorites', 'history-marks', 'history-paths', 'sidebar-click-press', 'program-cards', 'phone-program-cards', 'programs-bulk-select', 'phone-programs-bulk-select',
            'refine-and-send', 'u08-chain-focus', 'rounds-pill', 'rounds-map', 'rounds-pane', 'round-reads', 'captured-read-operations', 'rounds-list', 'rounds-messages', 'assistant-colors', 'read-aloud-next', 'desktop-item-stars', 'item-stars', 'starred-todo', 'item-stars-hold', 'item-stars-wheel', 'note-editor', 'note-writer', 'reply', 'reply-desktop', 'reply-send-hosts', 'reply-send-activity', 'message-in-view', 'conversation-notes', 'conversation-width',
          'phone-send-reading', 'phone-send-state', 'older-manager', 'phone-older-manager', 'phone-rotation', 'phone-rounds-timing', 'view-size-source', 'old-program-menus', 'conversation-harness', 'conversation-faults', 'conversation-local-state', 'conversation-device', 'conversation-double-tap', 'phone-plus-during-wait') + tuple(name for name in BASELINE_SUITES if name not in EVIDENCE_SUITES)
MEASUREMENT_SUITES = {f'conversation-window-scale-{rows}': f'conversation-window-scale.html?rows={rows}'
                      for rows in (5700, 8700)}
SUITES += ('read-dot-boundaries',)
SUITES += ('u25-p55-piece-check',)
# The Starred hide/show witness counts geometry reads of note bodies inside closed folds on the real desktop panes and
# the actual /m page; its access count is the assertion (timings are evidence only), so it runs by default.
SUITES += ('starred-hide-witness',)
# The ★ list's tags (item-tags.js over the item-tags marks kind) on a real Starred host of each device: the tag bar, a
# row's chips, the item's and the manage panel, the filter, tag-all-shown and Undo.
SUITES += ('starred-tags',)
SUITES += ('rounds-tags',)
SUITES += ('view-tags',)
SUITES += ('v2-tag-close',)
SUITES += ('desktop-draft-delete',)
SUITES += ('desktop-draft-memory',)
FIXTURE_ALIASES['desktop-draft-memory'] = 'desktop-draft-delete.html?memory=1'
FIXTURE_ALIASES['desktop-draft-delete-baseline'] = 'desktop-draft-delete.html?baseline=1'
EVIDENCE_SUITES += ('desktop-draft-delete-baseline',)
SUITES += ('tag-filter-and',)
MEASUREMENT_SUITES['rounds-tags-scale'] = 'rounds-tags.html?scale=1'
MEASUREMENT_SUITES['view-tags-scale-3000'] = 'view-tags.html?scale=3000'
SUITES += ('phone-first-dictated-send',)
# Neon (Antigravity) Managers on the actual editor/sessions and phone pages: the New Manager runtime choice and its
# typed launch, the adopted host identity, ordered conversation rows, no native runtime controls while idle Send is
# available, and a busy Send that keeps its draft. Inert host/provider transport; never native execution or an iPhone.
SUITES += ('neon-manager',)
SUITES += ('neon-header',)
MEASUREMENT_SUITES['neon-header-measure'] = 'neon-header.html?measure=1'
FIXTURE_ALIASES.update({f'phone-draft-storage-{case}': f'phone-draft-storage.html?case={case}'
                        for case in ('index', 'mirror', 'visible', 'migration')})
SUITES += tuple(f'phone-draft-storage-{case}' for case in ('index', 'mirror', 'visible', 'migration'))
# Leg 7 evidence: Dan's long dictation (about 20 KB, many paused chunks, an idle structure pass after each, 📤 at the
# end and the bottom Send when nothing was sent), on the same real /m modules and inert transport.
SUITES += ('phone-long-dictated-flow',)
FIXTURE_ALIASES.update({f'phone-draft-storage-{case}': f'phone-draft-storage.html?case={case}'
                        for case in ('diagnostics', 'dismiss')})
SUITES += ('phone-draft-storage-diagnostics', 'phone-draft-storage-dismiss')
# Leg 9: a delivered draft whose local cleanup or receipt save failed never looks sendable; an ordinary Send of
# those exact unchanged words asks once before any second POST (Dan's no-duplicate rule), the cleanup is retried
# when storage allows, and a post-ACK local save failure is shown delivered, never uncertain.
FIXTURE_ALIASES.update({f'phone-draft-storage-{case}': f'phone-draft-storage.html?case={case}'
                        for case in ('leg9-ack-cleanup', 'leg9-retry', 'leg9-edited', 'leg9-save-failure')})
SUITES += tuple(f'phone-draft-storage-{case}' for case in ('leg9-ack-cleanup', 'leg9-retry', 'leg9-edited', 'leg9-save-failure'))
FIXTURE_ALIASES['phone-draft-storage-mirror-busy'] = 'phone-draft-storage.html?case=mirror-busy'
SUITES += ('phone-draft-storage-mirror-busy',)
SUITES += ('view-frame-back',)
SUITES += ('phone-warning-stack',)
SUITES += ('away-mode',)
SUITES += ('phone-top-row',)
SUITES += ('phone-space-savers',)
FIXTURE_ALIASES['phone-space-savers'] = 'phone-top-row.html?space=1'
# ⚖️ The Desk's decisions (desk-history.js): alone, and in View's actual sheet on the phone and the desktop.
SUITES += ('desk-history',)
SUITES += ('desk-explain',)
SUITES += ('desk-conversation',)
SUITES += ('desk-one',)
SUITES += ('desk-window',)
SUITES += ('desk-surfaces',)
SUITES += ('desk-rounds',)
# U23's suites join SUITES so the Conductor's full event runs them; the done-when `run` lines name them.
SUITES += U23_SUITES
SUITES += ('u31-p8-refine-context', 'u31-p10-note-editor')
SUITES += ('u41-handshake', 'u41-send-binds')
SUITES += ('u29-phone-window', 'u29-phone-renewal', 'u29-viewer-renewal', 'u29-phone-renewal-geometry')
FIXTURE_ALIASES['u29-phone-renewal-geometry'] = 'u29-phone-renewal.html?case=geometry'
# Suites that need real frames or trusted events run through Linux Node + scripts/headless_chrome.sh CDP: run_tap_browser.cjs.
# Conversation notes also measures scrolling immediately after focus/close and a star's layout change. Real frames
# settle those browser effects; virtual time can run the next scroll before Chrome has finished the preceding one.
# Pane width changes are restored by ResizeObserver before paint; virtual time supplies no reliable observer frame.
# Following observes row ends; round-reads measures the same row before and after a marks repaint, not before a queued
# browser layout restore. Real frames settle those effects without relaxing either fixture's strict pixel assertions.
# The phone Manager fixtures await the native dialog close notification before checked release settles. Virtual time
# can exhaust their unchanged wait before Chrome delivers that event; the existing real-frame driver observes it.
NATIVE_DIALOG_SUITES = ('phone-manager', 'phone-opencode-managers', 'phone-storage', 'phone-storage-baseline', 'phone-journal',
                        'u23-p9-phone-opencode-managers')
CDP_SUITES = ('phone-caret', 'desktop-toast', 'conversation-notes', 'desktop-view', 'pane-toggles', 'claude-follow', 'round-reads', 'captured-read-operations', 'conversation-harness', 'conversation-faults', 'conversation-local-state', 'u08-chain-focus', 'conversation-status-line', 'refine-edited') + NATIVE_DIALOG_SUITES + tuple(BASELINE_SUITES) + tuple(MEASUREMENT_SUITES)
CDP_SUITES += ('read-dot-boundaries',)
CDP_SUITES += tuple(f'phone-draft-storage-{case}' for case in ('index', 'mirror', 'visible', 'migration'))
CDP_SUITES += ('phone-draft-storage-diagnostics', 'phone-draft-storage-dismiss')
CDP_SUITES += ('phone-draft-storage-mirror-busy',)
CDP_SUITES += tuple(f'phone-draft-storage-{case}' for case in ('leg9-ack-cleanup', 'leg9-retry', 'leg9-edited', 'leg9-save-failure'))
CDP_SUITES += ('rounds-tags', 'rounds-list')
CDP_SUITES += ('view-tags',)
CDP_SUITES += ('desktop-draft-delete', 'desktop-draft-delete-baseline')
CDP_SUITES += ('desktop-draft-memory',)
CDP_SUITES += ('u25-p55-piece-check',)
CDP_SUITES += ('phone-glare',)
# Item-stars needs real frames for native note visibility and phone keyboard focus delivery; its assertions and waits stay unchanged.
CDP_SUITES += ('item-stars',)
CDP_SUITES += ('view-frame-back',)
CDP_SUITES += ('phone-warning-stack',)
CDP_SUITES += ('away-mode',)
CDP_SUITES += ('phone-top-row',)
CDP_SUITES += ('phone-space-savers',)
# The Starred hide witness needs real frames: a folded note body's geometry is real layout, and hide/show and
# leave/return must settle across actual frames before the next action.
CDP_SUITES += ('starred-hide-witness', 'starred-hide-witness-no-anchor')
# Opt-in measurements of the tagged ★ list at 3,000 and 10,000 fixture items on both hosts (mount, one tag change, a lit
# chip, the text filter): real frames, observations only, never a pass threshold or part of the default run.
STARRED_TAGS_SCALE = {f'starred-tags-scale-{items}': f'starred-tags.html?scale={items}' for items in (3000, 10000)}
# The same measurements with content-visibility:auto injected on the fixture's rows: evidence for a recommendation only.
STARRED_TAGS_SCALE.update({f'starred-tags-scale-{items}-cv': f'starred-tags.html?scale={items}&cv=1' for items in (3000, 10000)})
MEASUREMENT_SUITES.update(STARRED_TAGS_SCALE)
CDP_SUITES += tuple(STARRED_TAGS_SCALE)
# U23's suites all build real frames and trust real CDP events; u23-p9-phone-opencode-managers is already in via the native-dialog rule.
CDP_SUITES += tuple(suite for suite in U23_SUITES if suite not in NATIVE_DIALOG_SUITES)
CDP_SUITES += ('u31-p8-refine-context', 'u31-p10-note-editor')
# Each case runs both shells, including 10k-item repaint and First/Latest probes. Retained 1290-row
# traces spent 86–88 s in desktop Latest alone and were still progressing at the old 120 s cut.
# Give those cases collection room; this is not an application timeout or latency pass threshold.
CDP_OBSERVER_MS = {suite: 240000 if suite.endswith('-1290') else 120000 for suite in BASELINE_SUITES}
CDP_OBSERVER_MS.update(dict.fromkeys(MEASUREMENT_SUITES, 240000))
# U23's gated branch runs one piece's checks on real frames; this is collection room, not a product timeout.
CDP_OBSERVER_MS.update(dict.fromkeys(U23_SUITES, 60000))
# With the real chronological native start, three Following presenters still made native-outline
# progress at the former 30 s cut (retained phase/requests/timings). Collect the unchanged fault trace.
CDP_OBSERVER_MS['conversation-faults'] = 180000
CDP_OBSERVER_MS['rounds-pane'] = 90000
CDP_OBSERVER_MS['phone-top-row'] = 60000
CDP_OBSERVER_MS['phone-space-savers'] = 60000
# The rounds fixtures traverse both hosts and native popovers. Real frames retain the desktop
# half after the phone sequence; the old virtual-time horizon could end between their asset reads.
CDP_OBSERVER_MS['rounds-list'] = 90000
CDP_OBSERVER_MS['rounds-tags'] = 90000
CDP_OBSERVER_MS['view-tags'] = 90000
CDP_OBSERVER_MS['tag-filter-and'] = 120000
# U08 chain focus boots several actual editor documents and holds reads; the budget is collection room, not a product timeout.
CDP_OBSERVER_MS['u08-chain-focus'] = 90000
# Item-stars runs its full phone/desktop sequence with native focus/visibility; this is collection room, not a product timeout.
CDP_OBSERVER_MS['item-stars'] = 90000
# Complete phone Manager run measured at about 26 s; allow collection room, not a product timeout.
CDP_OBSERVER_MS['phone-manager'] = 90000
# The Starred hide witness runs three desktop hide/show and three phone leave/return cycles over a few hundred folded
# notes; on a regression such as the removed capture the hide handler alone can take tens of seconds. Collection room
# so the failing witness trail lands in the receipt; never a pass threshold.
CDP_OBSERVER_MS['starred-hide-witness'] = 180000
CDP_OBSERVER_MS.update(dict.fromkeys(STARRED_TAGS_SCALE, 240000))
# The focused U10 matrix mounts two actual desktop editor/viewer pairs and a phone, then remounts one pane.
CDP_OBSERVER_MS['captured-read-operations'] = 90000
# This native 10k-item case already approached the old horizon before its previously
# unobserved phone Following-to-end leg; collect that leg, not a faster API-return sample.
CDP_OBSERVER_MS['conversation-baseline-host-replay-965'] = 180000
# Suites with their own trusted-input CDP driver (a real mouse press held across a background redraw; a real divider drag
# with real frames, which a ResizeObserver needs and virtual time does not give; View's table grips, which only a real
# mouse drags: a scripted event never moves Chrome's resizer).
CDP_DRIVERS = {'sidebar-click-press': 'run_sidebar_click_browser.cjs', 'empty-manager-offer': 'run_sidebar_click_browser.cjs', 'new-session-buttons': 'run_sidebar_click_browser.cjs', 'session-family-dropdown': 'run_sidebar_click_browser.cjs', 'conversation-width': 'run_sidebar_click_browser.cjs', 'rounds-pane': 'run_sidebar_click_browser.cjs', 'old-program-menus': 'run_sidebar_click_browser.cjs', 'view-table-widths': 'run_sidebar_click_browser.cjs', 'assistant-colors': 'run_sidebar_click_browser.cjs'}
CDP_DRIVERS.update(dict.fromkeys(('neon-header', 'neon-header-measure'), 'run_sidebar_click_browser.cjs'))
CDP_DRIVERS.update({'desk-conversation': 'run_sidebar_click_browser.cjs'})
# U41 observes real click tasks and native same-origin frame messages.
CDP_DRIVERS.update(dict.fromkeys(('u41-handshake', 'u41-send-binds'), 'run_sidebar_click_browser.cjs'))
# Match the existing trusted-input driver's observation room, not an application deadline.
CDP_OBSERVER_MS.update(dict.fromkeys(('u41-handshake', 'u41-send-binds'), 90000))
CDP_SUITES += ('u29-phone-window', 'u29-phone-renewal', 'u29-viewer-renewal')
CDP_OBSERVER_MS.update(dict.fromkeys(('u29-phone-window', 'u29-phone-renewal', 'u29-viewer-renewal'), 240000))
# Six real grip drags of seven mouse steps each, besides the width checks: collection room, not a product timeout.
CDP_OBSERVER_MS['view-table-widths'] = 60000
# Reply Activity on real frames ([ap:KDOJKQ], Conversation view (BJ) 3b): a 180 s collection horizon, never a product timeout; its DOM/partial evidence is retained.
CDP_SUITES += ('reply-send-activity',); CDP_OBSERVER_MS['reply-send-activity'] = 180000
# Note editor/writer load a distinct http://localhost OOPIF in composer-note-browser.js ([ap:688SIN] CV-B5); real frames avoid virtual-time OOPIF exit.
CDP_SUITES += ('note-editor', 'note-writer')
CDP_OBSERVER_MS.update({'note-editor': 60000, 'note-writer': 60000})
# Virtual time (ms) for a suite that waits longer than the default 16 s: read-aloud-next waits out auto-play's real
# 5 s countdowns and its slow first syntheses on both devices; item-stars holds a finger down on ★ entries, half a
# second a press; rounds-list holds on rows and their ⋯ menus on both devices; rounds-map reads a 660-row conversation
# from ⤒ First down to its newest on both devices and waits out the phone's polls there; boom-view loads Boom alone and
# View's actual page twice, then resizes the phone frame through four ⋯ geometries; phone-viewer keeps Programs hidden
# behind Chat for 12 s, then waits out the frame's 15 s list cadence on its return.
VIRTUAL_MS = {'read-aloud-next': 200000, 'older-manager': 150000, 'boom-view': 40000, 'desk-history': 40000, 'tokens-view': 40000,
             'round-reads': 30000, 'phone-programs': 60000, 'item-stars': 45000, 'rounds-list': 30000, 'rounds-map': 45000,
              'phone-viewer': 60000, 'phone-plus-during-wait': 150000}
VIRTUAL_MS['phone-first-dictated-send'] = 60000
VIRTUAL_MS['desk-explain'] = 40000
# The phone pills (2026-12-03, Dan's Manager-Session-355 report): a live recording follows the box, the ✕ asks first,
# the row never slides under a finger, the Send line clears with its wait, an old finished record reads as history.
SUITES += ('phone-pills',)
VIRTUAL_MS['phone-pills'] = 150000
# Leg 3 (Dan's follow-up, 12-03 ~07:50 EST): the same page driven only by the taps Dan makes, each as the phone sends it
# (pointerdown, pointerup, click; touch): plain dictation lands in the box; paused, ＋, ▶ lands in the new pill.
SUITES += ('phone-dictation-taps',)
VIRTUAL_MS['phone-dictation-taps'] = 150000
# A real document reload must retain the session-start words and their Undo alternate in the same tab.
SUITES += ('phone-session-start-storage',)
CDP_SUITES += ('phone-session-start-storage',)
# Suites that need REAL device metrics / touch emulation run through Linux Node + scripts/headless_chrome.sh CDP: run_phone_device_browser.cjs.
DEVICE_SUITES = ('mobile-reply-dictation', 'phone-composer', 'phone-keyboard-reading', 'phone-wispr-first-tap', 'phone-shell-lifetime', 'phone-thinking', 'phone-programs-max',
                 'phone-paging-fling', 'phone-quiet-hold', 'refine-and-send', 'phone-send-reading', 'phone-send-state', 'phone-older-manager', 'message-in-view', 'phone-rotation',
                   'item-stars-hold', 'item-stars-wheel', 'conversation-device', 'conversation-double-tap', 'held-send', 'phone-rounds-timing')
DEVICE_SUITES += ('u29-phone-renewal-geometry',)
# The actual main-phone composer, with trusted taps and the accepted retained-id reload boundary.
SUITES += ('composer-phone',)
DEVICE_SUITES += ('composer-phone',)


def nexus_md_root():
    """Test-only: the NEXUS checkout whose workflowy-glimpse-cache/ the fixture server serves at /nexus-md/.

    NEXUS_MD_CHECKOUT overrides; otherwise the sibling workflowy-nexus-mcp-tools checkout (or NEXUS main).
    """
    checkout = os.environ.get('NEXUS_MD_CHECKOUT')
    if not checkout:
        sibling = Path(__file__).resolve().parents[3] / 'workflowy-nexus-mcp-tools'
        if (sibling / 'workflowy-glimpse-cache' / 'glimpse-md-render.js').is_file():
            checkout = str(sibling)
        else:
            checkout = '/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools'
    return (Path(checkout) / 'workflowy-glimpse-cache').resolve()


def check_nexus_md():
    """Say loudly when the shared renderer is absent: glimpse-view then fails on its asset checks, never on a copy."""
    root = nexus_md_root()
    if not (root / 'glimpse-md-render.js').is_file():
        print(f'NEXUS renderer missing: {root}/glimpse-md-render.js; set NEXUS_MD_CHECKOUT to a checkout that has it '
              '(glimpse-view and the glimpse shots will fail)', file=sys.stderr, flush=True)
    return root


LIGHTBOX_FILES = Path(__file__).resolve().parent / 'fixtures' / 'lightbox'
LIGHTBOX_ROOT = '/files/mnt/z/lightbox-fixture/'  # the lightbox fixture's images, as the pane's /files/ route names them


class NexusMdAlias:
    """Serve /nexus-md/<file> as the exact bytes of the configured NEXUS checkout (never a checked-in copy), and the
    lightbox fixture's images at /files/mnt/z/lightbox-fixture/… (test-only: the pane's real /files/ route is server.py's)."""
    def translate_path(self, path):
        clean = urlsplit(path).path
        # The V2 asset route serves the same source file as View, not a copied filter.
        if clean in ('/tag-filter.js', '/v2/tag-filter.js', '/manager-v2/static/tag-filter.js'):
            return str(Path(__file__).resolve().parents[1] / 'static' / 'tag-filter.js')
        if clean in ('/tool-record-text.js', '/tool-preview-core.js'):
            return str(Path(__file__).resolve().parents[1] / 'static' / clean[1:])
        if clean.startswith('/nexus-md/'):
            root = nexus_md_root()
            target = (root / unquote(clean[len('/nexus-md/'):])).resolve()
            return str(target) if root in target.parents else str(root / 'not-allowed')
        if clean.startswith(LIGHTBOX_ROOT):
            target = (LIGHTBOX_FILES / unquote(clean[len(LIGHTBOX_ROOT):])).resolve()
            return str(target) if LIGHTBOX_FILES in target.parents else str(LIGHTBOX_FILES / 'not-allowed')
        return super().translate_path(path)


class FixtureFiles(NexusMdAlias, http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if urlsplit(self.path).path in ('/api/app/metadata', '/transcription-pane/tests/v2-tag-close-metadata.json'):
            # Build only when a real fixture requests it. Runner unit tests mock the HTTP server and stay offline.
            repo = Path(__file__).resolve().parents[2]
            metadata = subprocess.check_output(
                [sys.executable, '-c', 'import json, app_metadata; print(json.dumps(app_metadata.build_metadata()))'],
                cwd=repo, env={**os.environ, 'PYTHONPATH': os.pathsep.join((str(repo / 'transcription-pane'), str(repo / 'scripts')))},
                timeout=60,
            )
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(metadata)
            return
        if self.path.startswith('/sessions'):
            self.send_response(204)  # Initial lazy navigation; fixture replaces it.
            self.end_headers()
            return
        try:
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            pass


REPO_ROOT = Path(__file__).resolve().parents[2]
HEADLESS_CHROME_WRAPPER = str(REPO_ROOT / 'scripts/headless_chrome.sh')
DEFAULT_LINUX_NODE = (
    '/home/daniel347x/.local/bin/node'
    if os.path.isfile('/home/daniel347x/.local/bin/node') and os.access('/home/daniel347x/.local/bin/node', os.X_OK)
    else (shutil.which('node') or '/home/daniel347x/.local/bin/node')
)


def add_browser_options(parser):
    """--chrome and --node: an explicit Linux pair defaulting to scripts/headless_chrome.sh and Linux node."""
    parser.add_argument('--chrome', default=os.environ.get('OC_BROWSER_CHROME') or HEADLESS_CHROME_WRAPPER,
                        help='Browser wrapper or Linux binary by absolute path (setting OC_BROWSER_CHROME); default: scripts/headless_chrome.sh')
    parser.add_argument('--node', default=os.environ.get('OC_BROWSER_NODE') or DEFAULT_LINUX_NODE,
                        help='Linux Node for the CDP drivers by absolute path (setting OC_BROWSER_NODE); default: WSL Linux node')


# @beacon[
#   id=opc-pane-tests@browser_pair,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Checks the explicit Linux browser/node pair (absolute paths only, refusing Windows .exe binaries and PATH lookups; defaults to scripts/headless_chrome.sh and Linux node) and returns native Linux path formatting.,
# ]
def browser_pair(parser, args):
    """Refuse a PATH name or Windows .exe binary; return native Linux str path formatting."""
    named = (('--chrome/OC_BROWSER_CHROME', args.chrome), ('--node/OC_BROWSER_NODE', args.node))
    for name, value in named:
        if not os.path.isabs(value):
            parser.error(f'{name} needs an absolute path, never a PATH lookup: {value}')
        if value.lower().endswith('.exe'):
            parser.error(f'{name} refuses Windows .exe binaries; use scripts/headless_chrome.sh and Linux node: {value}')
    if not os.path.isfile(args.chrome):
        parser.error(f'--chrome/OC_BROWSER_CHROME does not exist: {args.chrome}')
    if Path(args.chrome).name != 'headless_chrome.sh' and not os.access(args.chrome, os.X_OK):
        parser.error(f'--chrome/OC_BROWSER_CHROME is not an executable file: {args.chrome}')
    if not (os.path.isfile(args.node) and os.access(args.node, os.X_OK)):
        parser.error(f'--node/OC_BROWSER_NODE is not an executable file: {args.node}')
    return str


def headless_wrapper_call(repo, chrome_path, extra_args):
    """Build a bash scripts/headless_chrome.sh --full-chrome command and optional OC_CHROME_BIN env."""
    if Path(chrome_path).name == 'headless_chrome.sh':
        return ['bash', chrome_path, '--full-chrome', *extra_args], None
    return ['bash', str(repo / 'scripts/headless_chrome.sh'), '--full-chrome', *extra_args], {
        **os.environ, 'OC_CHROME_BIN': chrome_path,
    }


def write_provenance(receipt, args, repo, runner):
    """Name the browser, node and served asset trees beside browser.json, whose rows stay unchanged."""
    (receipt / 'provenance.json').write_text(json.dumps(dict(
        runner=runner, browser=args.chrome, node=args.node, assets=str(repo), nexus_md=str(nexus_md_root())), indent=2) + '\n')


# @beacon[
#   id=opc-pane-tests@run_browser_checks.main,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Runs actual markup on ephemeral HTTP with isolated profiles and receipts. Every browser launch — both non-CDP --dump-dom suites and CDP drivers (run_tap/run_sidebar_click/run_markdown/run_phone_device_browser.cjs) — routes strictly through scripts/headless_chrome.sh (--full-chrome, private /tmp/oc-chrome-* profile, --headless=new) with Linux Node and refuses Windows .exe binaries. Layout and native dialog checks use real frames where required. The phone storage and journal aliases share the finite current-shell fixture; retired V1 delivery journals are not executed. Class-restoration controls are opt-in evidence only. Each opt-in desktop scale case selects one size and records a collection timeout as a non-run. Observer budgets are not product thresholds. The Starred hide witness counts geometry reads of folded note bodies on desktop hide/show and phone leave/return. U23's seven query-isolated suites are aliases onto existing fixtures that build that fixture's real frames and run only their piece's checks. FixtureFiles serves the real declarative App metadata on demand for desktop, phone, Rounds and Saved views without runner-start IO. provenance.json in the receipt names the Linux wrapper/node pair and served asset trees.,
# ]
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt-dir', type=Path, required=True)
    add_browser_options(parser)
    parser.add_argument('--real-time-markdown', action='store_true',
                        help='Run Markdown via the selected Node/Chrome over CDP without virtual time for real timing receipts')
    parser.add_argument('--suite', action='append', choices=SUITES + EVIDENCE_SUITES + tuple(MEASUREMENT_SUITES),
                        help='Run only this suite (repeatable); default: regression suites, without opt-in measurements')
    args = parser.parse_args()
    native = browser_pair(parser, args)
    suites = tuple(args.suite or SUITES)
    repo = Path(__file__).resolve().parents[2]
    receipt = receipt_dir(args.receipt_dir)
    write_provenance(receipt, args, repo, Path(__file__).name)
    sweep_profiles()
    check_nexus_md()
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(FixtureFiles, directory=str(repo)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(2)  # Fixture-only: WSL's Windows loopback port forwarding startup.
    results = []
    try:
        for suite in suites:
            fixture = FIXTURE_ALIASES.get(suite, MEASUREMENT_SUITES.get(suite, BASELINE_SUITES.get(suite, suite + '.html')))
            with chrome_profile('chrome-pane-check-') as profile:
                if suite in DEVICE_SUITES:
                    process = subprocess.run([args.node,
                        native(repo / 'transcription-pane/tests' / 'run_phone_device_browser.cjs'),
                        f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/{fixture}',
                        native(receipt), native(profile), native(args.chrome), suite], capture_output=True, timeout=150)
                    (receipt / (suite + '.stderr')).write_bytes(process.stderr)
                    checks_file = receipt / (suite + '.json')
                    _raw = checks_file.read_text().strip() if checks_file.is_file() else ''
                    try: checks = json.loads(_raw) if _raw else {}
                    except json.JSONDecodeError: checks = {}
                    ok = process.returncode == 0 and checks.get('failed') == 0 and (checks.get('passed') or 0) > 0
                    results.append(dict(suite=suite, exit=process.returncode, passed=ok,
                                        checks=checks.get('passed'), failures=checks.get('failed'), profile=str(profile)))
                    print(json.dumps(results[-1]), flush=True)
                    (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
                    continue
                if suite in CDP_DRIVERS or suite == 'message-markdown' and args.real_time_markdown or suite in CDP_SUITES:
                    driver = CDP_DRIVERS.get(suite) or ('run_tap_browser.cjs' if suite in CDP_SUITES else 'run_markdown_browser.cjs')
                    observer_ms = CDP_OBSERVER_MS.get(suite, 30000)
                    try:
                        process = subprocess.run([args.node,
                            native(repo / 'transcription-pane/tests' / driver),
                            f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/{fixture}',
                            native(receipt), native(profile), native(args.chrome), suite,
                            str(observer_ms)], capture_output=True, timeout=observer_ms / 1000 + 15)
                    except subprocess.TimeoutExpired as error:
                        if suite not in MEASUREMENT_SUITES:
                            raise
                        reason = f'outer collection timeout after {error.timeout:g} s'
                        (receipt / (suite + '.stderr')).write_bytes((error.stderr or b'') + (reason + '\n').encode())
                        results.append(dict(suite=suite, exit=None, passed=False, checks=None, failures=None,
                                            non_run=True, reason=reason, profile=str(profile)))
                        print(json.dumps(results[-1]), flush=True)
                        (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
                        continue
                    (receipt / (suite + '.stderr')).write_bytes(process.stderr)
                    checks_file = receipt / (suite + '.json')
                    _raw = checks_file.read_text().strip() if checks_file.is_file() else ''
                    try: checks = json.loads(_raw) if _raw else {}
                    except json.JSONDecodeError: checks = {}
                    ok = process.returncode == 0 and checks.get('failed') == 0 and (checks.get('passed') or 0) > 0
                    if suite in NATIVE_DIALOG_SUITES:
                        # Preserve their virtual-path rule: a caught wait exception can have zero false assertions.
                        dom_file = receipt / (suite + '.dom')
                        dom = dom_file.read_text(errors='replace') if dom_file.is_file() else ''
                        ok = ok and 'data-test-passed="true"' in dom and 'data-test-passed="false"' not in dom
                    row = dict(suite=suite, exit=process.returncode, passed=ok,
                               checks=checks.get('passed'), failures=checks.get('failed'),
                               timings=checks.get('timings'), profile=str(profile))
                    if suite in MEASUREMENT_SUITES and not checks and b'Error: fixture observer timeout' in process.stderr:
                        row.update(non_run=True, reason='fixture observer timeout')
                    results.append(row)
                    print(json.dumps(results[-1]), flush=True)
                    (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
                    continue
                dump_cmd, dump_env = headless_wrapper_call(repo, args.chrome, [
                    '--disable-gpu', '--no-first-run', '--no-default-browser-check',
                    f'--virtual-time-budget={VIRTUAL_MS.get(suite, 16000)}', '--window-size=1400,1000',
                    '--dump-dom',
                    f'http://127.0.0.1:{server.server_port}/transcription-pane/tests/{fixture}',
                ])
                run_kwargs = dict(capture_output=True, timeout=45)
                if dump_env is not None:
                    run_kwargs['env'] = dump_env
                process = subprocess.run(dump_cmd, **run_kwargs)
                (receipt / (suite + '.dom')).write_bytes(process.stdout)
                (receipt / (suite + '.stderr')).write_bytes(process.stderr)
                dom = process.stdout.decode('utf-8', errors='replace')
                match = re.search(r'<pre id="results">(.*?)</pre>', dom, re.S)
                try: checks = json.loads(html.unescape(match[1])) if match else {}
                except json.JSONDecodeError: checks = {}
                if isinstance(checks, list):
                    checks = dict(passed=sum(c.get('passed') is True for c in checks),
                                  failed=sum(c.get('passed') is not True for c in checks))
                ok = (process.returncode == 0 and 'data-test-passed="true"' in dom and
                      'data-test-passed="false"' not in dom and checks.get('failed') == 0)
                results.append(dict(suite=suite, exit=process.returncode, passed=ok,
                                    checks=checks.get('passed'), failures=checks.get('failed'), profile=str(profile)))
                print(json.dumps(results[-1]), flush=True)
                (receipt / 'browser.json').write_text(json.dumps(results, indent=2) + '\n')
    finally:
        server.shutdown()
        server.server_close()
    return 0 if len(results) == len(suites) and all(r['passed'] for r in results) else 1


# U28 actual desktop entry points and four-source traces. Additive beside U29.
SUITES += ('u28-desktop-routes', 'u28-desktop-traces', 'view-writer')
CDP_DRIVERS.update(dict.fromkeys(('u28-desktop-routes',), 'run_sidebar_click_browser.cjs'))
CDP_DRIVERS['v2-tag-close'] = 'run_sidebar_click_browser.cjs'
CDP_DRIVERS['tag-filter-and'] = 'run_tap_browser.cjs'
CDP_SUITES += ('u28-desktop-traces',)
CDP_OBSERVER_MS.update(dict.fromkeys(('u28-desktop-routes', 'u28-desktop-traces'), 240000))

if __name__ == '__main__':
    raise SystemExit(main())
