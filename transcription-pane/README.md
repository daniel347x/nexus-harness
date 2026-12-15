# transcription-pane: Transcription Control for OpenCode / Claude

> **Activation & live-snapshot verification:**
> The Manager App server executes loaded Python from the published `origin/main` snapshot bound at
> startup (`companion_source` `C0`, `nexus_source` `N0`; `docs/architecture/opc-runtime-code.md`),
> while HTML routes and their commit-addressed `/src/companion/<C>/` and `/src/nexus/<N>/` assets
> follow the **newest locally published `refs/remotes/origin/main` snapshot** whenever server-executing
> Python is unchanged between `C0` and `C1`.
> - **Browser-only changes** (`transcription-pane/static/*`, Help content, shared watcher JS, or
>   already-local NEXUS `workflowy-glimpse-cache/*`): push to `origin/main`, then **reload** the
>   desktop App and `/m` — no server restart needed. (A merge made directly on GitHub reaches local
>   `refs/remotes/origin/main` at the next `--refresh` activation fetch.)
> - **Server-executing Python changes** (`transcription-pane/*.py` or imported `scripts/**/*.py`),
>   and any browser/NEXUS change paired with them: the server holds the startup `(C0, N0)` pair and
>   shows a compact expandable amber title-bar notice (`↻ App restart needed ▾`, or a warning row on
>   `/m`) until `bash transcription-pane/start.sh restart --max 1800` runs, followed by a desktop
>   and `/m` reload.
> - **Verification:** never accept a landed change as live until confirming
>   `git merge-base --is-ancestor <commit> <active_commit>` against `GET /api/pane-quiet`
>   (`companion_source.commit` / `nexus_source.commit` for server restarts;
>   `page_source.served_companion_commit` / `served_nexus_commit` with `restart_required: false`
>   for browser-only reloads).

## Claude Manager / live history — the terminal cockpit is gone

Choose **Claude / live and history** on the same pane origin. In a full-width tab
(leave Chrome's CodeNomad split view for Claude), dictation and the existing
inspector stay on the left; the **existing `/sessions` component** is embedded on
the right, not a second viewer or editor. At narrow widths it stacks below the
editor. OpenCode mode hides the embed and preserves the original split-view route.
Switches retain drafts, provider settings, the held inspector and browser scroll;
CodeNomad heartbeats never retarget Claude. The embed is lazy and its hidden polls
pause. `/sessions` remains an optional standalone read-only convenience.
**Layout (round 5):** `[transcription column | tool column] | conversation`. One draggable
divider sets the transcription/conversation split, another the tool column's width (pointer or
Left/Right arrows, Home/End; both remembered in this browser). The outer divider can shrink below the old 20%
limit to a pixel floor: 86 CSS px with Tool hidden, 230px with Dictation + Tool (72px Dictation, 14px divider,
144px Tool), or 144px for Tool alone, even on a wide desktop. Its 40% default and 80% maximum are unchanged;
old saved widths remain draggable and new narrower widths survive reload. The inner divider can give Tool up
to 85% of their combined width, subject to those pixel floors; Dictation's controls and help wrap rather than
holding the width. Seven header toggles
(**✎ Dictation · ⚙ Tool · ☰ Programs · 💬 Conversation · 🔔 Rounds · ★ Starred · 📄 View**, Claude mode, in their order on screen; in OpenCode
mode all but 📄 View are disabled and 📄 View opens View's sheet over the pane) show or hide those panes in any combination, remembered in this
browser: a hidden pane is hidden by CSS, never reloaded, its divider goes with it and the visible panes take its
room (all off leaves only the header). The seven buttons wrap in a narrow split, all still available, without widening the page.
**🔔 Rounds**, **★ Starred** (☆ Starred items, below) and **📄 View** are panes of their own, in that
order right of the conversation, each with its own divider, and start hidden (a layout saved before them keeps them hidden;
one saved while View stood left of ★ Starred keeps its keys, choices and widths in the new order); a handle opened in View
shows View, and View's Show in conversation shows a hidden conversation again. Every pane opens with its title,
**DICTATION · TOOL · PROGRAMS · CONVERSATION · ROUNDS · STARRED · VIEW**: small bold capitals in one bright amber (`#ffbb00`, a colour
nothing else uses) over a thin rule across the pane, all seven in one line (`.pane-title`, the same in `style.css` and
`sessions.css`; the sessions frame starts at its top for it; Rounds and ★ Starred's lists keep their own headings off there).
**agy acp --login (WSL)**, under the desktop header's title and always visible, copies the Neon sign-in command
in one click; paste it in a WSL terminal. Reading the existing cached Neon account batch (no extra poll), it turns
orange on a gradient—growing slightly larger and glowing brighter, and pulsing at ≥90% used with ≥50% shortfall—when
the active Neon account's weekly use is ≥60% and its week-average pace would run out before the deterministic weekly
reset; safe pace, brief spikes, unknown, stale and erroring readings stay quiet, and the hover text reports room left,
reset, pace run-out, the 5h window, or why no warning is shown (browser-only; activate with a guarded pane-server restart, then a desktop page reload). The separate
**#** button immediately to its left reads open Neon and Claude sessions together, with independent results and
reading times together above collapsed session details in one popover. Neither reads until clicked; each press reads again without a cache or timeout,
shows **Checking…** while waiting and **unavailable** on failure, never an invented zero. The button keeps its
original title-bar slot, without moving the panes. Neon reuses `oc.sh neon_switch quiet --json`:
the session figure counts distinct execution ids among exact live `agy` processes; each process with an
unreadable id counts separately. The raw process count remains secondary detail, with each session's PIDs,
program phrase or standing role and any **not on the host's list** warning. Host records (`health.lifecycle.neon.live`,
the snapshot or keyed `select`) enrich names but never decide either Neon count. **Safe to sign in** means
`verdict: "yes"` (a complete scan with zero live `agy` processes, zero open login-file holders and no login-file
change during the scan), not zero host records or readable ids; non-process quiet failures or incomplete scans
report **unavailable**, and live processes say **not safe to sign in**. Claude reuses `oc.sh unbog show --json`, paging the existing live
host list and counting sessions not proved closed, including idle sessions; unknown ownership stays labelled.
No new host API or automatic closer is involved. Copy remains separate and ungated.
Activate with the guarded pane-server restart after publication, then desktop and `/m` page reloads.
**Usage**, right of the header's **Status**, shows or hides the Claude
and GPT account widgets as a group: collapsed by default and remembered; hidden, they keep polling and switching, and a
Claude switch in progress marks the button (**· switching…**). **❓ Help**, the header's last button (on `/m`, **?** after ☀
at the end of the top row), opens one wide modal (`static/help.js`, `help.css`); its content is data, `static/help-content.js`.
At its top, always, the organizing table (*At a glance*): the selected tab's own `glance`, or the shared
`window.opcHelpContent.glance` when it has none. It folds into the bar; each tab remembers its own open or folded
choice in this browser across closes and page reloads (`pane_help_glance_v1`), on desktop and `/m`.
Untouched tabs start unfolded; separate browsers keep separate choices.
Seven tabs follow, all in `window.opcHelpContent.tabs` in `static/help-content.js`:
- **Jobs · Questions · Messages** (`id: 'kinds'`, `sections`): a table of contents beside one section (Jobs, Questions or
  looks, Messages, The boom, stage by stage, then Doorbells and Edge cases). Its rows answer *the prompt goes in · the long
  answer lives · what comes back* and open to reasons, the command, labelled details and fine print; a colour names each
  category. Its shared organizing table sets out the three kinds and why each rule holds; that table also shows above the Glossary.
- **The allocator** (`id: 'allocator'`, `sections`): the allocator as it runs today, walked down from the human level:
  how it works (the five steps, each linking down), what you say, the reading (each formula exact, with its code), your
  windows question answered literally, a worked example recomputed from real meter rows, what it decides, what it sends,
  how programs obey, covered and not covered, and where it stands (*Today*, *Not yet*, *Not settled*); then old and new,
  commands and files, and where its pages differ from the code. Its own `glance` sets out the five steps from your words
  to a Conductor's next worker; its row `columns` are *In plain words · Exactly · Who works it out*.
- **📥 Inbox · batched Manager messages** (`id: 'inbox'`, `sections`): the inbox agent, a short guide: how it works (with
  one message's path, start to end), what reaches it (every program's stop, through its bell; its hourly check-in's
  findings while it is the watch), what it settles (bookkeeping, and the halts its halt bar clearly answers) and leaves to
  the primary, the batch, how the primary answers (the batch-id grammar and its guard), what each program receives (the
  relay labels), when it is not covering, starting and checking it (its history in Programs → Standing agents too), and
  where it stands; then commands, pages and code. Its own `glance` sets out five steps from a program's message to its
  answer; its row `columns` are *In plain words · Exactly · Who does it*.
- **🧭 Program shapes** (`id: 'shapes'`, `sections`): the program shapes as the Toolkit runs them: the full program with
  pre-passes and frontier implementers, the same with DeepSeek implementers and every DeepSeek guardrail, the relay
  series, and the older full program without pre-passes; then where each seat is set. Each shape has a plain-text flow
  sketch (a `code` item) and names every agent at its front end, its legs and its back end, support included. Its own
  `glance` sets out the four shapes by front end · legs · back end; its row `columns` are *What it does · Its default
  seat · Where that is set*. Its categories borrow the inbox's colour names.
- **🎼 Conductors** (`id: 'conductors'`, `sections`): how a Conductor works, for its human: the big picture (what a
  Conductor does and never does, one quick program start to finish, who does what), then seven questions, each answered
  for a quick program, a full program and both: two modes and promotion; how it starts (the start message word for word,
  then its reads); how it continues (it seats its own successor, or the Manager starts one; the baton); reaching it
  (Briefs, steers and their labels, follow-ups, how it asks back); who writes the prompts (the pre-pass and its forks);
  the next worker (resume or fresh, and a worker that fills up); context (`context_status`, the targets, the handoff);
  then one shape start to finish (an implementation sequence), and an aside of pages, commands, where each number lives,
  and code. Its own `glance` is those seven questions, a quick program beside a full one; its row `columns` are *In plain
  words · Exactly · Who does it*; an entry's colour names its mode, and its last field is always *Where it is written*.
  It is a pass of its own: it links into the first three tabs, never into Program shapes.
- **🗄️ Archiving and backups** (`id: 'archiving'`, `sections`): every layer that keeps the work safe and keeps Workflowy
  small, as it runs: the big picture (a day on this machine, a map of where everything is kept with the line where our
  system ends, who does what), then eight layers, one section each: where our system ends (our copies on E:; an
  off-machine backup is the user's, the developer's SyncBack Pro and Backblaze shown only as an example); the timers
  (the timetable, and installing and checking each layer on a new machine); file backups (the complete list A to K,
  snapshots, the Library set, Git and the files Git ignores, restoring, checking); the delete guard; the sentinel
  tripwire; how problems surface (who is told of what, and Dan's two standing rulings); conversations (the compact
  history, the full copy, trimming); Workflowy (the cut, the export, the delete, the daily run, sealed programs, old
  Manager Sessions, the file count); then an aside of pages, commands, where each number lives, and code. Its own
  `glance` is those eight layers by *in plain words · when · what stays yours*; its row `columns` are *In plain words ·
  Exactly · When, and who*; a colour says what kind of thing a row is, orange (and a note's `Yours` mark) what the system
  leaves to the user; an entry's last field is always *Where it is written*.
- **Glossary** (`id: 'glossary'`, `glossary`): grouped terms for every tab, with a box that narrows them. A `[[term]]`
  anywhere in the content is dotted and shows its definition on hover or tap. No key or alias may name two terms.

Add a tab as another data object in `tabs`: `id`, `title`, and either `sections` with three `columns` or grouped `glossary`
terms; an optional four-column `glance` replaces the shared table while that tab is open. Keep tab, section and entry ids
unique across tabs. `managerHelp.show(sectionId, entryId)` finds the section's tab, so a second tab of sections needs no
renderer change. Section items may include `{code: [...]}` worked examples and `{note, mark}` notes, whose `mark` shows
as a badge and sets the note apart; an entry's `runLabel` names its command or example block. Text may link to a
section, or to one entry in it, with `{{id|words}}` or `{{id/entry|words}}`: an arrow-marked link that opens it in
whichever tab holds it (the test fails a link whose target is missing). A tab's `jump: true` gives
each section with several group headings a row of chips that jump to them: under the section's definition, and on the
phone a second row that stays in view under the tabs.
A short or narrow window scrolls the whole Help as one; the phone gets one column and sideways-scrolling tabs.
When a work, question or message mode changes, update the content and its `checked` line with the other documentation.
The allocator tab describes the allocator agent and `oc.sh posture` as built (rewritten by [ap:E74ZGR] when the agent
went live; the old solver's build, [ap:MDQ6N8], is closed). A change to the allocator's code or its pages keeps that tab,
its Glossary terms and `checked` current too. The inbox tab describes the inbox agent (`oc_inbox_agent.py`, its routing in
`oc_steer.py` and `oc_managers.py`, its doorbell registration in `oc_launch.py` and `oc_seat.py`, its job page [ap:Z08PJ3],
its Standing agents history) the same way. The program shapes tab describes the shapes as installed: a change to the
Universal Brief Template [ap:CDRDBM], its DeepSeek variant [ap:64LSA4], RELAY SERIES [ap:L3WEGW] and its guidance,
PRE-PASS AND FORKS, READINESS READING, CAST, the seat ladders or the relay's code (`oc_relay.py`) updates that tab, its
Glossary terms and `checked` too. The Conductors tab describes how a Conductor is started, continued, reached and
handed off as built: a change to ⚡ QUICK PROGRAM [ap:XUWU84], INIT [ap:QE4RXD], the Handoff module [ap:Q7LJJB], the
Program Interface [ap:O2QNOF] (the registry, Briefs), CONTEXT REGIME [ap:EZ6JGQ], SEATS §4c, the prompt-author guidance
[ap:24DKOF] or BOOM-FED AUTHOR [ap:A1WY8J], or to the code behind them (`oc_launch.py`'s start messages, `oc_seat.py`'s
dispatch, fork, quick and follow-up messages and its resume check, `oc_self_resume.sh`, `plugins/context-status.ts`),
updates that tab, its Glossary terms and `checked` too; the test pins its start messages to the launcher's own words.
The Archiving and backups tab describes the backups, the delete guard, the tripwire, History and the Workflowy archive
as built and installed: a change to `oc_backup.py` or `config/backup.json`, `oc_tripwire.py`, the delete guard, `oc_history.py`
or `config/session-history.json`, the archive scripts (`oc_archive_daily.py`, `oc_archive_cut.py`, `oc_archive_sealed.py`,
`oc_archive_schedule.py`, `oc_carry_forward.py`), a unit file in `scripts/systemd/`, or to 🛡️ THE SAFETY NET [ap:SDSOWU]
and 📦 ARCHIVING [ap:8AWIWO], updates that tab, its Glossary terms and `checked` too; the test reads the unit files and
the three config files, so a changed schedule or limit fails it until the tab says the same.
Maintainer guide: ❓ IN-APP HELP [ap:41RJSJ].
Activation for Help content: once pushed to `origin/main`, reload the desktop App and `/m` (Help content is a browser-only static asset and follows the newest compatible published snapshot without a server restart; if server-executing Python also changed, run `transcription-pane/start.sh restart --max 1800` first). The tool inspector lives in
its own full-height column right of the transcription column, present from page load (round 9a:
"No tool call selected" until a tool is clicked; input above output) and moves back under
dictation in OpenCode mode, keeping its reading position. Its top is one thin row, the tool name
and the call's own date and time (the record time the conversation shows); clicking it unfolds
the source details, the read status and **refresh**. A read error always shows. There is no
Close or Collapse: the pane cannot be hidden. It holds the call you last inspected only while
its conversation is on screen: opening a different conversation clears it by itself (re-opening,
reloading or reconnecting the same one does not), and **✕ clear** at the right end of its head
row empties it at once; both compare-and-clear the call on the pane server (its epoch and
revision), so the pane empties in every tab and a newer click is never cleared. A call held from
elsewhere (CodeNomad, another tab) clears on a switch when it is OpenCode and its session is not
the one showing, and a Claude one only against an OpenCode or History conversation. A pane-server
restart keeps the last snapshot, labelled, until the next click. Above the edit area (2026-11-26) one
**details** expander, closed by default and remembered, shows two lines: the selected Manager's model and thinking
and whether they are applied (its status line's words; a green edge when applied, amber while pending or unverified),
then **Send →** the conversation Send goes to. Open, it holds the backend, the session badge (role and name only,
its status text only while not plain "Ready", UUID/source on hover), the model/thinking pill, Manager
model/thinking/Apply with Re-check settings, and the context line, in smaller type; the OpenCode session dropdown is
hidden. The draft chips stay above the box, outside it; Refine without conversation context is in ⚙ Refine settings.
There are no receipts or status lines over the box (the Status history keeps the messages). **＋ New Manager** sits at the top of the
conversation view's session list in its normal header (round 6), and as a small ＋ at the right of
the conversation's top row. The only Interrupt is the
one in ⋯ under the box. The context **view** dialog opens scrolled to the newest context; Escape
closes it (native dialog). The buttons under the editor (Refine, Send, RA&S, ⋯) are compact
single-line buttons; the cost totals wrap to their own line when narrow.
A status set while a Send or control is uncertain names its
subject; the confirming receipt replaces it (accepted, then delivered, saying whether the
retained draft was sent) unless a newer line already did.
**No status note ever pops up**, on either editor page (`static/status-toast.js/.css`; Dan, 2026-11-18:
no toast, no fading note, no badge, nothing at the upper left over the Programs button). The page's
status node is held out of the page, and every note (Refine and Send progress, a Manager switch or
reselection, a caveat, a settings warning, an error) goes to the page-local **Status messages** log:
**Status** in the desktop header, **⋯ → Status messages** on the phone. The routine Refine and Send
progress notes are still marked quiet (`data-toast="quiet"`), which no longer changes what shows; the
text box shows a Send's state. From the press until the Manager's acknowledgement (or a busy Manager's
queued steer) light dashes march along the box's inner bottom edge; then the edge turns solid green for
two seconds; then nothing (the host's answer that the Send was not delivered, or may not have reached the
Manager, stops them at once, with no green; `sendCue`, following Send's own hold and its receipts, never a
timer, on both backends; still dashes with reduced motion). It is a background layer inside the border, so the draft's
colour ring and its refining pulse are untouched and nothing moves. **An error turns Status red** (on the
phone, the ⋯ that holds Status messages too): a refused, failed, uncertain, released or cancelled Send, a
cancelled or failed Refine, every RA&S stop. The mark covers nothing and stays, whatever notes follow,
until Status messages is opened. The costly-thinking reminder (xhigh/max) is logged with the note it sits
beneath. This changes presentation only, not receipt ownership, draft clearing or Send/Refine behavior.
Tap a message's text, or its **Copy** button, to copy that full message; **Copying…**, **Copied** or a
manual-selection fallback appears beside it. Entries stay mounted through polling, and a new message
does not move the log while you are selecting text or reading above the end. Copy never writes into the draft.
**No confirmation toast anywhere (Dan, 2026-11-21):** star/unstar on messages and in the ★ list, Copy for a
Manager and every other ordinary success show no toast — the ☆/★, the note's presence and the clipboard are the
feedback, and a failure goes to the same Status messages (the red mark) or the owning surface's line, never a floating
pop-up. The Undo actions that remain live inline in the surface that owns them: Mark all read's beside its button in
the rounds sheet/panel (left open for it, about 10 s), Cards' clear in the 📍 Cards overlay's own top; the Edit Note
window's background failures keep the note's row outlined red until it is opened.

Host-registered Manager/Conductor/worker/helper/base sessions use the independent
headless host's **durable conversation rows** through `claude_live.py` when complete; missing,
building or unreadable rows (and an older host) automatically use today's durable-event replay.
When the host explicitly reports unreadable stored rows, only that conversation adds one quiet line:
*stored rows for this conversation are damaged; showing what the raw log allows*.
The raw path, messages already on screen, Send and controls are unchanged; ordinary conversations
and older hosts show no new line.
The page's diagnostic `rowSource` is `host` or `fallback`; the browser does not branch on it. Unmanaged sessions
still use contained JSONL history through `claude_reader.py`. Source, role,
generation and capabilities are explicit, with honest incidents,
native retries, silence, background tasks and unknown ownership—not inferred
busy/idle or task acceptance. Browsing cannot launch/resume/control a process; only an
Send reconnects a collected/ended registered Manager conversation.
The desktop ribbon names the **conversation being viewed** immediately after its context pie,
in blue, with a maximum width, ellipsis and the whole name on hover. From any live conversation, the name's
drop-down offers the current Manager's family (the newest primary and its sub-sessions, both backends), in Programs'
order. An older Manager's own family follows below a divider; the current family's view is unchanged.
Choosing the checked entry just closes the menu, keeping the reading place and Send/Refine target.
Choosing another uses the same conversation / validated Send and Refine selection as its Programs row,
without opening Programs or changing pane sizes. Archived names stay plain; the phone is unchanged. The open menu
stays mounted through clock and list repaints and uses the summaries already loaded. Its entries keep their nodes
through a repaint or a name update, so the entry a press is holding is never replaced; a window resize closes the menu;
same-name members show their backend after the name. It keeps the ticking
last-event age (OpenCode: read age), context and as-of time, without activity words or
background counts. Offline/observation failures, sleeping/ended states and settings-unverified
warnings remain because they describe a real limitation, not routine activity. The phone's
Chat status has its own disclosure (see *Phone Manager page* below). The desktop ribbon's activity
text stays on one line, with the full line and the existing evidence on hover.
**With no conversation selected**, this long top bar has a dashed blue
outline and offers **Click here to select Manager-Session-NNN**, naming the same newest Manager as
the top of Programs, even with Programs hidden. Click (or focus it and press Enter/Space) takes the
Manager row's existing conversation/validated Send and Refine selection path, with no confirmation.
Before a Manager is known it keeps **Choose a session**; selecting a conversation restores the ordinary
bar, and losing the selection brings the offer back. The phone already has its newest-first Manager
chips and is unchanged. Activate this browser-only change with a guarded pane-server restart, then a desktop page reload.
It is the only status line always shown: the
session details, scope/leaf, target, paging controls, Tools only, preview lines, status
lines and evidence sit under the tiny **more info & options** expander (a red dot on it
means one of those lines reports a problem). **⛔ Usage-limit halt** (`static/quota-halt.js`, the host's `quota_halt` of the session's own generation): a red line under that banner (and under the phone Chat's state line) reads *⛔ Halted: Max usage limit reached (weekly), resets 14:50.* No interrupted turn is replayed; recovery is manual. Send/account switching and resume remain available. The row (desktop sidebar, phone Programs, the phone's Manager chips) carries a ⛔ with that text on hover and in its glance; the next accepted input clears it. A thin ribbon above the conversation holds
the **Following / Paused** toggle, **⤒ First** (the conversation's very first message), jumps
between your messages and between final answers, a thinking open/close switch, Tools only, Subagents,
**★ Starred**, then **Reload** (the same newest-turn reload) and, at its right end,
**⟳ Reconnect** (round 9b, below).
"Earlier" is one mechanism (round 6): scrolling to the top, ↑ past the oldest message on screen and
**Load earlier messages** all load the page before the oldest one shown, above a stable reading
position, and ↑ keeps loading until it finds the previous message or reaches the session's start;
the same holds forward (scrolling to the bottom, ↓, **Load later messages**). ↑/↓ clicks queue:
five quick clicks are five moves, in order. ⤒ First lands on the conversation's first message (paused): in place when
its first row is still loaded, otherwise by loading the missing pages above it without reopening. First and the
other deliberate jumps replace the remembered width-reading position when they land, so a pending resize cannot return
to the place before the jump. Latest and the Following toggle extend the same run to the true newest turn before Following resumes. **Following lit always means pinned to
the last pixel**: every growth path pins, and a one-second check re-pins anything else.
**A change of the conversation column's width keeps what was being read:** a pane closed or opened, a divider dragged, the window
resized and the column shown again are one event. Not Following, the line in the middle of the view stays in the middle
(`readingPoint`, on the Programs list's rule: remembered on every scroll and content change, put back by the ResizeObserver
before paint, when the width changed and only then). The middle because going wider everything on screen still fits around
it, going narrower it is what stays, and it is where Show in conversation centres a row; the row's innermost block and how far
down it the middle falls, so a row taller than the view keeps its line. The very top stays the top and the very end the end.
The restore is the viewer's own scroll: it never pauses or resumes Following and never loads a page. Following is untouched.
**One contiguous run, never a silent gap (round 9b).** Every page row carries its position (`seq`) and
the viewer keeps exactly one contiguous run of rows: a row is mounted only where it extends either end,
and what has been loaded stays while the conversation is open (so a round tapped in the rounds panel, or ⤒ First, scrolls
to it in place, with no history read or mark write). An unloaded destination extends that same run to the exact row or item;
a previous jump cannot land after a newer choice. The shared conversation model owns the desktop run, checkpoints and accounting. Its sole retention bound,
16 MiB with no row limit, only stops a runaway (Manager conversations measured 531–1,290 rows,
≤2.2 MiB); over it rows leave from an end only (following: the oldest; paused: the oldest above
the reading position, else the newest, and the view is then *behind*). It used to keep the row being read
as an island above the live tail, which is how Dan read a 16:18 message directly above 17:47 with nothing
marked between. A line under the newest message says what is pending: *Loading older messages above …*
for an older read, *Loading newer messages …* only for rows ahead (never metadata-only paging),
or *Still loading. Feel free to send messages while the load completes.* for a writable Manager's first
page/indexing wait (*Still loading …* for view-only history), with the known MB source progress.
Transient failures during that wait stay calm, with the actual retry delay. **A slow or failed read never
blanks the rows on screen (U1.1), and stays silent:** a read still unanswered after 4 s, or one that timed out or failed
without a refusal (a 5xx, the 12 s observer deadline, the network), retries on the usual backoff with nothing new on
screen (the line coming and going under the rows every few seconds moved the whole conversation). Only a
conversation that has not caught up after 30 s reads *Catching up … the rows on screen
stay; newer messages follow by themselves.* (plus *Feel free to send messages meanwhile.* for a writable
Manager), which clears itself with the next good read; the detail status line
keeps its T5.6 wording. A failed or stalled navigation keeps the last visible rows and reports that it did not reach the destination.
If the newest turn is already loaded, an unrelated Earlier failure does not stop Latest from following it. The phone's `/m` chat keeps the same rule (silent for 30 s, then *Catching up … the messages on screen
stay; newer ones follow by themselves.*), and its renewal (void handles, `stale-epoch`; also the same Manager
rebound at a new generation, as after a Send reconnects a sleeping one) renews the same chat in place: the messages on
screen and the reading place stay, every loaded row kept, the rows going back where they were on screen once the scroll is still,
not Following, and the Rounds pill offers what is new; while
Following it stays at the end. A conversation chosen anew (a chip) opens at its newest; ⤒ First and ↓ Latest keep every loaded row. Otherwise it reads
*Newer messages are not loaded below this point · ↓ Load them · Jump to latest* (the toggle
reads *Paused · newer below*), *Later history is not indexed* (native transcripts only), or **⚠ Not updating since ‹time›: ‹reason›**
with Reconnect; a view that stopped updating shows **Not updating** on the toggle (never a lit Following)
and clicking it reconnects. **⟳ Reconnect** (always available) re-acquires the selected conversation with no list walk:
a Claude conversation by its exact binding (fresh handles, found by its stable identity — host execution, a newer
generation included; else the transcript; a subagent through its parent), an OpenCode one by its `ses_` id and a History
one by its archived key; only a host main-scope Manager's Send target asks the inventory once for its `targetRef` in the
same pass. With nothing selected it reads the list once and takes the newest Manager (a live one first). It clears the
fold's stale Inspect line and renews the shown conversation in place: the loaded rows stay and
the binding is renewed, then Following to its newest turn. A failed renewal keeps the place, and **⟳ Reload**
in the ribbon remains the one control that reopens a view fresh. It takes its press before the first
read: if another conversation is chosen while a Reconnect is still opening, that Reconnect stops, and it never reopens
the first one over the one chosen. The orange
"Subagent discovery unavailable …" line stays until its discovery succeeds again. Handles are tokens in the
pane server's memory: every pane-server restart re-issues them all; the sidebar keeps the selected row
highlighted by identity.
**Resync in place (FMPZO7).** When a read is refused because its handles no longer name anything (a
pane-server restart, an evicted or rebuilt index, a newer generation: statuses `stale`, `stale-epoch`,
`stale-generation`, `gap`, `reload-required`, `changed-index`), the view does not stop: the one model owner
re-reads the conversation's exact identity through the binding route (no session list at any point), re-reads the rows
on screen, and matches them by their stable
row identity. Each survivor takes the fresh handle in place, so a reply cut off mid-stream completes;
nothing is lost or doubled, Following and the reading position stay as they were, and the wait reads
*Reconnecting … the rows on screen stay.* (the toggle reads *Following · reconnecting*, also while the restarted server rebuilds its index). Survivors keep their place;
new rows join; a row leaves only when the fresh source proves it gone; a failed repair keeps the rows
and retries by itself. The renewed view takes the binding answer's recorded title, program and role provenance; its identity and role never change, and a fact the answer does not carry keeps its old value. The orange **⚠ Not updating …** line appears only when re-acquiring really fails
(the server says the conversation is missing, or about 30 s of failed repair reads); a resync whose reads are only slow or unanswered (a slow host's
read deadline included) stays *Reconnecting …* however long it
takes, never ⚠. It keeps retrying by itself and clears on success. "Load earlier" reaches back by
position once the old checkpoints are gone.
Selecting text in the conversation pauses it visibly (**Paused · text selected**); clearing the
selection or leaving the conversation frame resumes it (a selection used to hold the view
silently behind a lit Following). While a selection holds a row, that row's facts still update at once: its kind, receipt and availability, its turn label, and the item and call stars the inspector and the rounds list read. Its head (time, model caption, ☆, 📝, ●, 🔊), note line and tool bars also repaint at once from the newest version; only its words and thinking wait, as do a tool preview whose words are selected and a focused tool that is leaving, and the latest version paints when the selection is released. Copy text, 🔊 and Read & next read the message's current words through `rowSource` (`sessions.js`), and the whole-message reader reads the row's current version, never the held words on screen. Opening a different conversation lands Following.
Every message head is its role, model and time, then one fixed rail of six equal slots, **↩ · 🔊 · ● · 📝 · ☆ · ⋯**
(`conversation-presenter.js`): the role, model and time shorten with an ellipsis rather than push the rail, and a control that
does not apply keeps its empty slot, so the head never grows or shifts when a message settles, gains its ● or ☆, or opens its
menu. The controls show on hover or focus (a lit ★, an unread ● and a waiting ↩ always). **Copy text** in a message's **⋯**
copies only that message's own Markdown source (no thinking or tools); the head has no ⧉, and rendered code blocks keep their
own ⧉. A recorded metadata row is shown as labelled plain text, without Markdown and without Copy text. **☆ item stars
(desktop):** in the ☆ slot of every settled user and assistant message's rail (both backends, Managers and viewed
sessions), and in the ☆ slot of the rail beside every tool bar whose input is final (a sibling of the bar, never inside its
Inspect target), so the stars stand in one column at the right. One click
saves that exact item whole in the ★ Starred store (`/api/item-stars`, `static/item-stars.js`), with no
confirmation and nothing else moving; the ☆ shows on hover, a lit ★ always. A row still streaming has
none until its id settles; a failed save puts the ☆ back and says why on the page's status line (no toast: Dan, 2026-11-21 — success is silent, the ★ itself is the feedback). A star made here
carries the conversation's name, role, program and Manager-Session as display labels. A small
**context pie** at the left of the status bar shows the share of the window used by the
session's last completed call — for Managers, every subagent (its own sidechain calls from
its own transcript) and ended sessions — green, then orange, then red by the thresholds in
the `sessions.css` theme block, exact figures on hover; an unknown newer read keeps the last
known figure for the same conversation even when a reconnect or pane-server restart reissues
its handles. The hover keeps that figure's as-of time and says why the newest read is unknown;
it never borrows another session's or subagent's figure. Following (the default) lands a
selection on the newest turn (it traverses later pages like Jump to latest) and pins
every arrival or growth into view (new rows, streaming rows, subagent groups gaining entries);
scrolling up by hand pauses it, and scrolling back to the
bottom resumes it. Paused never moves the reading position and counts new turns.
A round is **each assistant message with visible text**, even when it also makes tool calls. There is no length
filter; tool-only and thinking-only messages add no reply row. Each message has its own ☆, notes, read mark and jump.
A floating **Rounds** pill sits at the bottom right of the conversation at all times (grey "Rounds" while
nothing is new; the conversation ends in room for it, so at the newest turn it covers nothing), as on
the phone (the same rounds, read/unread rule and states, and the same yellow **📝 notes badge** left of it, below). With **🔔 Rounds** hidden, clicking it opens the rounds panel
filling the conversation pane down to just above it, the phone's rounds sheet as a panel (`roundsPanel` in `sessions.js`: every round of the
conversation, each of your messages its own row above its round's reply row and every row previewing its
message's start and end, the rounds above the loaded rows read from its lean outline (in a Manager conversation in
the background as it opens, so the pill counts them too; 📦 History uses ordinary archive pages when the panel opens,
none under way), `historyOutline`; in a Manager conversation each finished reply row's read dot in a left gutter
(● unread, ○ read, a click toggles it) and an unread round ringed red as on the phone, the head counting the panel's own
list as on the phone (↑N ●N ↓N, below) and a click target bringing the first unread one into view; the round you last jumped to marked ↩; opened, and placed again at a ★
click, as on the phone: at the earliest unread round while any is unread, else where you are in the conversation (the row
nearest at or above the one across the middle of the viewport, else the first below), the placed row focused, else at
its newest; a ☆ per row and the ★ filter as on the phone, which
never hides an unread round; each row's item note under it with its ✎, and a starred item's 📝 under its ☆, as on the
phone): a row jumps straight to its message or round (`showTurn`, an instant scroll, no read state changed), a handle in
its preview included; a **press-and-hold or right-click** on a row opens that whole message in the ★ list's large reader
over the viewer (`roundWhole`, as on the phone, below), the panel left open under it; each readable row's **🔊** (just
before its ⋯, or where the ⋯ would sit) and its **⋯ → 🔊 Read aloud** open that exact message without jumping, holding or
marking; its **↓ Latest** does what the toggle does (the newest turn, Following; ⟳ Reconnect on a view that
stopped updating); **🔊 Play unread** in the head reads the earliest unread completed reply, then Next unread (nothing
unread: it opens and writes nothing); **Mark all read** (a Manager conversation) acts from the tap — it marks the unread
rounds the ledger already knows at once, then finds the older unread rounds up to the newest round it knew, a batch at
a time, leaving later rounds unread — and leaves the panel open with its **Undo** — an inline control beside the button
while the operation can still change marks and about 10 s after its last change (no toast: Dan, 2026-11-21);
✕, Escape or a click outside only close it.
**🔔 Rounds** in the desktop header re-hosts this very same list beside the conversation (`roundsHost`), not a second list:
the pane has the same stars, notes, ⋯ menus (🔊 Read aloud first), row 🔊s, head Play unread, ★ filter, dots, whole-message reader, Mark all read / Undo and Latest / Reconnect.
A round tapped leaves it open, keeps its list scroll and rows, and moves ↩ last opened without writing a read mark;
even a jump that must read a window around an older round keeps the pane's place. Neither scroll follows the other.
The pill stays: while the pane shows, it brings the first unread round into view there; with nothing unread, it places the
list at the conversation's reading place by the ordinary opening rule. Toggle-on, another conversation and a page/frame reload
use that same rule (earliest unread, else reading place, else newest), aiming at an earlier unread outline arrival until
the list is touched. Only the header toggle hides the pane: no ✕, and Escape/outside press, Latest, Mark all read, the notes
badge and a same-conversation reset leave it open. Its toggle and width divider are remembered in this browser, off by default;
no new polling, store or frame message. It is only in the editor's desktop sessions frame, never `/m`, phone Programs or a
standalone sessions page. 📦 History uses the same host and its ordinary archived pages, read-only as before.
The rounds' membership, outline and totals have one owner, `conversation-rounds.js` (`createConversationRounds`,
`toRoundItem`). It feeds the desktop pill, dots and list and both Programs shells' counts from the rows' C2 facts. Its outline
joins only contiguous coverage of one projection and epoch, falls back to ordinary pages when lean pages are refused, keeps
its progress on a failure and retries at the next list opening. A count reaches Programs only when it is complete.
The Paused label carries the same
counts (*Paused · ↑1 ↓2*). In a Manager conversation every finished text reply, including one beside tool calls,
also carries its round's **●** in its rail's read slot, between 🔊 and 📝/☆ (`paintReadSlot` in `conversation-presenter.js`,
reached through `sessions.js` `paintRead`: red while unread, always shown; ○ on hover while read; a click toggles it). The slot
is kept from the moment the row is drawn and stays empty until the row's round is known, so a ● that arrives late never makes
the head taller or moves the words, and the ★ column at the far right never moves; the same ● sits again at the reply's
bottom right, in the free space at the end of its last line (`placeReadEnd`, as on the phone, below), toggling the same round.
**Assistant message colors (desktop and `/m`):** unread, unstarred replies keep the existing red.
Read replies use a lesser saturated red, never faded text or a disabled look. A starred reply mixes
red with indigo, with a violet left bar when read and a redder rose bar and background when unread.
The Rounds list uses the same idea from its stronger red; its unread rings stay. The existing read
dots and star icons are unchanged, notes add no color state, and both views repaint from the same
read and item-star marks immediately on a toggle. Prose beside tools uses the tint too; tool bodies
stay blue. Activate with a guarded pane-server restart, then reload the desktop App and `/m`.
Turns are told apart: your messages green, final answers (assistant prose with no tool
call before the next user turn) red, prose inside a tool-using round an orange bar on a
dim red ground, tool calls a gentle blue. Hovering a block lights its left bar bright blue. Claude Code stores every tool result as a `user` record whose
content is already shown under its call; those records fold away. Other records without
prose (meta messages, attachments, system records) collapse to a one-line flag whose
disclosure lists their metadata; native task observations (a background command finished) are such
one-line flags too. A turn's colour comes from its stored facts (its role, and whether it has prose of its own),
never from the words the page happens to hold, so a message whose body is too large to show keeps its colour beside
its *Stored body unavailable* line. While a selection holds a row, a newer version that would fold it to a flag,
hide its words or change its turn's colour and spacing waits for the release, as the words do; its label updates at
once. A page re-colours only its own rows and their round, from the
change to the nearest round boundary (your message or a turn's end receipt). Every
turn's header is always shown (a little fainter on tool and thinking
turns) with its full **date and time** (`Mon, Dec 4th, 2026 3:07 PM ET`, browser time zone)
where its UUID used to be; the UUID stays on hover. Every Claude block's header names, right after its role and
dimmer, the **model and thinking level recorded on that message** — `Claude · answer (Opus 5.5 · high)`, or
`(Opus 5.5)` when no level is recorded for it, nothing when no model is. The model is the message's own `message.model`
(host stream or transcript); the level is its transcript record's `effort` / `perTurnEffort` (the request's
`output_config.effort`; two different values mean none), joined to a host block by its exact record UUID and message
id, and a level that lands after its stream frame follows as a display update. Never a session default, an agent
name or a guess; the raw id and level are on hover. **Next/previous** in You and Answers walk every
message (next used to stick on the first). **Subagent activity** in a host Manager's view: between two
primary turns (your message, an assistant message or a Manager tool call) each subagent's work is one
tiny group in that subagent's own color (index among the Manager's subagents, ten colors cycling):
a header row (marker, the run's description, number of calls, time span), expanded by default
(a group you fold or reopen by hand keeps that choice in this browser), and one
row per call (time, tool, one-line preview), text or background command. Clicking a call opens it in
the tool inspector. The ribbon's **Subagents** chip folds every group to its header row (this page view
only; a reload starts expanded). The data is the host's own stream: forwarded child frames (`parent_tool_use_id`) and
native task events attributed by `tool_use_id` / `owned_by_subagent` + `parent_task_id`; never main
rows, leaf, cursor or Refine context. **Running now** (host signals only): the live Manager's
result-less call in its still-open turn and a running subagent's result-less calls are yellow; the
sidebar row of a working Manager (its own turn open, however it started, or a Send unanswered) and of a
running subagent (in the Manager's native background-task registry) gets a yellow spinner; pending
background tasks show as a secondary `◌ N in background` on the sidebar row, not the desktop ribbon. Missing evidence/history/offline is explicitly unknown in the detailed evidence; silence
never triggers an action. Host assistant text and tool starts update the same keyed
rows until their final replacements. A complete stored conversation opens at its newest ≤100 rows;
scrolling up, Load earlier and ⤒ First still reach position zero. Its epoch survives a pane-server restart;
process-local handles are renewed in place by the one model owner. Row bodies, tool witnesses,
subagent groups and Refine exclusions use the same renderer as replay. Activity is observed through a
throwaway shared-projector tail starting at the newest main row under schema-1 activity replay coverage,
within the existing two-second budget; a permission request predating that row, an older-generation seed,
an uncovered gap or an unfinished tail may stay unknown. Finalized streams keep their starts/stops, finals
and origins after tick collection; an obsolete partial-fragment request answers typed `event_not_retained`
(`409 stale-epoch`) for ordinary reselect without fallback loops, missing raw surfaces `raw_unavailable`
(`502`), and source-loss diagnostics expose `sourceComplete: false` alongside `status: 'complete'`.
The fallback alone drains 500 raw events per host
page within a two-second refresh budget; tail-only indexing continuations follow
back to back with UI yields and a neutral loading/event-count label. They automatically
finish scanning the indexed tail, including an already-completed last reply on
first opening; later pages carry replacements for earlier streaming rows too.
While paused, later history loads as you scroll down (or with ↓ / Jump to latest). Thinking summaries are separate safe-text
disclosures above the reply, initially expanded while streaming and collapsed for
stored history; updates retain your disclosure state, selection and viewport.
Omitted/redacted/body-limit summaries are a small dim parenthetical on the header, not reconstructed. Summaries are
display-only and never enter assistant prose, Refine or conversation context.
User messages and final assistant reply text render as Markdown by default:
headings, emphasis, lists, tables, code, links and blockquotes. Streaming replies
stay complete plain text until final. Locally vendored Marked + DOMPurify escape
source HTML and sanitize rendered markup; images stay text and links open in a
new tab with noopener/noreferrer. Thinking and tool previews are unchanged; the
inspector's own Markdown reading view is described with Readable text below. Display formatting never changes stored text or Refine context.
Phone Markdown table cells keep a font-relative minimum width (8ch), so long identifiers beside prose wrap in readable
chunks instead of stacked letters. Notes and Starred/whole-message readers share that floor; genuinely wide tables still
scroll sideways inside their own box, never widening the page. No setting is needed; a guarded pane-server restart followed by a page reload loads the CSS.
**Game boards:** a fenced block in the language `fen` (one FEN line; an optional second line is
the last move, e.g. `e7e5`, which is highlighted) renders as a static chessboard, White at the
bottom, with a "Black to move" caption, in the desktop viewer and on the phone alike. The board is
built after sanitization from DOM nodes and text only (CSS grid, Unicode pieces, no library); a
block that does not parse stays the ordinary code block. Another game is one more renderer in the
`boards` map of `message-markdown.js` (e.g. `sgf` for Go); a `pgn` block would need a move
generator and is not drawn.
Unchanged prose is not reparsed on polling/metadata updates. Activate with a guarded pane-server
restart (`start.sh restart --max 1800`), then a pane page reload (save unsaved dictation first); no Claude host restart.
The same banner carries the session's context figure as of the **last completed model
call** — its input only (`input_tokens + cache_read_input_tokens + cache_creation_input_tokens`;
output is never occupancy) with an honest time, e.g. `context 348K / 1M (35%) · as of 15:29`.
It rides the first events page (read-only; no separate request), from the host-recorded
completed call when this generation has one and otherwise from a bounded tail scan of the
session's native transcript — never after the whole viewer index. A resumed generation
never borrows the call before its start: the exact cutoff is the record's launch stamp or
`launch.json`'s mtime (never the run directory's st_ctime), and an unknown cutoff says why.
The window is the CLI's own `modelUsage[contextWindow]` (a host-recorded `context_windows`
entry first); without one the measured tokens still show, without a fraction. Absent,
foreign-UUID, sidechain, unterminated and no-stop_reason records never answer, and only
the shared `scripts/claude_headless/context.py` report is used — no local arithmetic.
The window line also reports the viewer's source progress (`indexed X MB / Y MB`, decimal MB)
so a slow first load explains itself, and the footer's resident-row accounting is relabeled
**viewer memory** — bytes of mounted rows, explicitly not context.
Activating the readout needs a pane server stop/start (server-side Python) and a pane page
reload; the live Claude host needs no fresh launch, because a record without the new fields
falls back to the native transcript and the raw stream's result tail.
Native result receipts are small end-of-turn markers (outcome, available token
usage/permission denials and **list-price estimated cost, not billed Max/API
spend**), never a second copy of the final reply. Selected host views observe at
600ms cadence; stored history retains 3s, hidden views pause, and failures retain
the existing 3–15s backoff and no-overlap/read limits; indexing retries remain
neutral and capped at three seconds. A streaming `not-final-fragment` call is
labeled streaming; unknown cosmetic statuses/counts/disclosures are labeled
unknown rather than rejecting a whole page. Identity/epoch/schema and resource
boundaries still refuse. The shared model reconciles rows by their exact `rowId` or `recordRef`, or by UUID plus scope.
An incoming alias can link to an established exact name, but a shared alias alone does not merge rows:
split 📦 History turns keep their own positions and words even when they share a stored native turn ID.
Native tasks use their exact refs and generation-qualified UUIDs, not the reused bare task ID.
Replayed prose UUIDs still deduplicate across generations; no text-only deduplication.
Only an explicitly **host-registered Manager** can Send or change native model/thinking/interrupt
from the editor. Selecting its live, sleeping or reconnectable ended row in the integrated viewer
targets that exact conversation automatically, replacing the previous editor target;
**Use as Send / Refine target** remains a fallback. Browsing never wakes it: only Send reconnects.
Validation runs alongside the history load;
the server checks role, exact UUID and current generation.
While the Claude host is down for a restart, a Send, steer or control waits for it with no time limit.
The page repeats its read-only state check with the draft kept and nothing journaled (changing the draft
or target cancels); a request already at the pane server holds no lane and spends no observer budget, then
runs once with its same ID, receipt first, and a page that stopped watching reads that same receipt.
Reconnect, ＋ New Manager and an incident's Resolve carry no browser timer, for the same wait. A POST is
never repeated. Polling, state and receipt reads stay fast and report the host unavailable.
A **collected** (settled, closed on purpose) or proved-ended registered Manager keeps a
read-only archived authority for Refine and stays selectable as a Send target: the row reads
**sleeping (reconnects on Send)**, and Send reconnects that exact conversation first (one
idempotent host reconnect, no browser launch arguments) and then delivers one new journaled
Send to the reborn generation. Nothing is lost by the close; a resume restores the
conversation exactly.
Workers, Conductors and unmanaged history remain view-only, including direct hotkeys/API calls,
and **never fall through to OpenCode Send** or provider context. All OpenCode
Send/Refine/inspection behavior in this pane is unchanged.

Native Claude subagents appear nested under their parent session in the same list.
On desktop, clicking the parent row opens or closes its known children; on the phone the
native ▸/▾ toggle remains **only when children are known to exist**, never for the capability alone.
Visible capable rows discover their children once through the optional-detail queue; the
selected primary session expands and discovers new
children every three seconds (paused while hidden), each shown as its description
(bright) over its agent type (the `.meta.json` `agentType`, e.g. `manager-quick-high`) with the model and level its own
turns recorded (dim: `manager-quick · Opus 5.5 · high`; the type's level suffix is dropped only when it is exactly the
one level recorded; nothing recorded yet: the type alone; the full `Manager-Session-181 ▸ manager-quick · description` on hover);
expanding another session reads its children once.
Click a child's **▤** conversation icon on desktop (**⋯ → Read ›** on the phone) to follow its recorded messages, thinking summaries and tool calls at
600ms cadence. This is the contained JSONL reader, not another process or viewer;
native transcripts record completed message blocks, not every streaming token.
More subagents pages through every discovered child; a later page stays put until
Refresh subagents rather than being replaced by the automatic first-page watch. **More** sits
at the start of the parent's metadata line only when another page exists; **Refresh** appears
there after paging or a discovery failure (return to page one/resume polling, or retry).
Ordinary first-page polling needs neither a Refresh button nor a footer. Empty discovery
draws no “No subagents yet · view-only” line; a genuine failed discovery keeps its warning.
Child browsing cannot change the editor's existing Manager target, grant Send or
controls, or supply Refine context. Parent history/leaf/context and child tool
snapshots remain file-and-scope isolated, even when native tool IDs are reused.
The Manager view retains its Agent call; the subagent's own start/finish, its forwarded calls and
its background commands appear as that subagent's activity group (above), display-only, not parent
prose or context, and completion is not task acceptance. Native 2.1.299 writes parallel tool calls
as one record per call with each result parented on its own call, so a transcript has dead-end
"plumbing" side chains: they join the conversation path (they are not branches), so long
subagents no longer open empty. A growing transcript larger than one scan step re-verifies its
prefix over a few reads (further growth continues that check, never restarts it); meanwhile the
viewer gets "nothing new yet" with the same cursor instead of an identity refusal.

Claude Code's native serializer (read on 2.1.299; unchanged on 2.1.300) places children at
`<projects>/<project>/<parentUUID>/subagents/agent-<agentID>.jsonl`, carrying the
parent `sessionId`, child `agentId` and `isSidechain:true`. Optional adjacent
`agent-<agentID>.meta.json` supplies only `agentType`/`description` labels (bounded
16 KiB, contained/no symlinks); missing metadata falls back to the agent ID.
This layout and metadata contract were checked read-only in the installed CLI, not by
submitting a live job. Offline Python/Node/actual-markup browser fixtures
cover discovery, append, paging, labels, messages/thinking/tools and authority
isolation; next fresh Manager launch remains the production proof. Activate with
an idle pane-server stop/start and page reload; do not restart a running Claude
host for the viewer change, and save unsaved dictation before reloading.

The terminal cockpit remains removed—controller, tmux launch, Arm/Send/control,
qualification and generation-specific hooks. The headless host is separate;
Manager launch/resume remains an explicit operator action. Refine's Claude calls run on the native Max
subscription through the pane server's note writer; OpenRouter and DeepInfra keep their independent keyed API billing.

Transcripts of **any Claude Code version** are read by each record's own shape, never by a
list of releases, so an update never switches history, prose or Refine context off. Fixtures:
Windows `2.1.185`, the synthetic policy shape `synthetic-v1`, native `2.1.296` and headless
`2.1.299`; the installed `2.1.300` was checked on real transcripts. A record that departs from
the shape (an unknown block kind, an unknown record kind carrying conversation identity, a
missing or malformed `version` string) is refused alone: it shows its reason in the block's
meta line and the diagnostics, and stays out of prose/context. Exact independently sourced
fixture hashes and sanitization are in `tests/fixtures/claude/provenance.json`. Absent-origin
external SDK string inputs (headless Sends, seen on 2.1.299 and 2.1.300) require the observed
`promptSource: sdk`, `turnOrigin: sdk`, `entrypoint: sdk-cli`, `userType: external`
combination; unknown/mixed provenance and tool results are not user context. A pasted prompt stored as
`<pasted_content id=X>`…`</pasted_content id=X>` is unwrapped exactly
(`unwrap_paste`) when the prompt is exactly one wrapper; session bookkeeping
records with no conversation identity (`agent-name`, `atis-latch`, `cost-state`)
are ignored, while an unknown record carrying a uuid, parentUuid or message is
still refused. Claude Code 2.1.300's `api-request-blob` records (hash-addressed copies of each API
request, no uuid or parent) are counted in one diagnostics line per page, never listed one row each.
A message of yours is left out of Refine context only when it is a slash command (`/compact`,
`/model opus`); one that starts with a path (`/mnt/e/…`) or `!` is prose and stays.

`CLAUDE_HISTORY_ROOT` defaults to `/home/daniel347x/.claude/projects`;
`CLAUDE_WINDOWS_HISTORY_ROOT` is history-only. No browser request adds roots or
file paths. Handles are opaque (`storeRef`, `sessionRef`, `scopeRef`, `leafRef`,
`recordRef`, `callRef`, `targetRef`, `artifactRef`, plus `fileEpoch`); UUID/cwd/
title/source are labels, not routing handles. Known empty is zero;
missing/unavailable is unknown (`—`), never a fabricated zero.

### History page and API

`sessions.html`/`sessions.js` are same-origin, no-store, shared by the
embedded and standalone views. Conversation browsing is read-only; stars, Keep, Clear and Undo change only the shared
★ store, program bookmarks change only the separate 🔖 store, and session notes only their own 📝 store.
**Sidebar:** opening reads the bounded **host summary** inventory, not native transcripts.
The server's one universe keeps whole programs (both backends) and freestanding sessions with
their children: live/waiting, starred, active within the view window, or an unsealed program
not truly idle for `idle_unsealed_days` (90 by default). Managers never enter by that last rule.
Busy/waiting sessions and their launch ancestors lead the host pages;
the OpenCode inventory is read alongside it.
One App follower reads the host's `changes` at most once a second while a list was asked
for in the last minute. It builds each changed display row once and publishes an immutable
snapshot; list requests do not call the host, build rows or take the conversation lock.
Initial fills read Managers before the week. A warm host restart keeps the last list visible
while the follower refills and diffs it; only a new App process, host store or reversed host
version changes the App's token instance.
Each host view is read once through its byte-bounded pages, painting the first page immediately.
Then the browser follows `since=version` every three seconds, merging changed `executionId`s and
removing rows that left that view. A foreign/expired version or an oversized delta becomes a full
answer; its cursor pages send no `since`, and the final page supplies the next version.
An expired cursor restarts at the next ordinary poll, never immediately. Everything live selects all ages.
**Last 7 days · 30 days · Everything live** selects the live scope, desktop and phone Programs.
On desktop (embedded or `/sessions`), **⤢** immediately right of **Show** toggles a compact Programs header: only the Show row remains above the list, hiding New Manager/sub-session and their forms/status, quota, live-scope selector, host/activity captions, list info and stored native history; a nonempty notice still shows, and every list section, filter and fold works as before. The conversation top row's ＋ and ↳, and the box opened from them, are outside it.
Press **⤡** to restore the header with open forms and drafts untouched; the desktop choice is remembered in this browser across reloads.
Phone Programs has the same button at the right end of **Show**: it maximizes the pane, hiding the
live-scope row and other header extras, leaving Show and the tiny activity/updated line. Press it
again to restore. The pinned Manager family remains its own foldable list section.
The same sidebar top bar has one quiet host caption while work is behind: **host catching up · N conversations**
for queued/running row sets, otherwise **host busy · lag X s** when the host's last-60-second maximum
one-second wake-up lag exceeds one second. It disappears on the next clear inventory answer
or in 📦 History. Unreadable sets do not keep the catch-up count on forever; their
per-conversation damaged-rows line stays. Every list answer's optional `hostLoad` forwards only
`rows_behind_sets` and `loop_lag_ms_max_60s` from the follower's ten-second health observation.
Directly beside it in desktop and phone Programs, `#sessions-reaping` paints the reaping line
(`Reaping: resident N · past grace N · watch items N · oldest …`) combining cached host
`health.lifecycle` with read-only watch-queue counts (`Meta.reaping`), hiding in 📦 History.
Closed resumable host sessions read `closed · resumable`, apart from forgotten (`gone`) sessions.
Each desktop and phone page holds one `GET /api/cards?ids=…&since=V&hold=25` request against
`ClaudeList`'s card map instead of polling `/api/claude/state` on a 2 s / 1 s clock; conversation
events read on their 600 ms / 1 s clocks only while `card.turn` is in progress, otherwise once
when the card's version moves and then stop. Parked card requests answer `503` immediately on
server shutdown and answer at once with every requested card on a foreign instance token.
`host.rowsAsOf` dates the last complete follow. A reader behind by more than ten seconds says
`stalled`, an App observation, not a claim that the host is down.
An older host/server without load simply shows no caption. Host and pane activate independently:
a guarded host restart, then the guarded pane-server restart and a desktop/phone page reload.
`/api/claude/sessions` without `since` pages a full snapshot, in current-work-first order,
at 200 rows or 4 MiB of encoded rows per page. Its cursors pin that snapshot for 120 seconds
from last use, independently of other tabs. `since=instance.seq` returns only changed rows
and removed execution ids from the App's ten-minute change log; a foreign or expired token,
or a delta above 500 rows or 4 MiB, returns a full list instead. Exact `executionId` or `uuid`
lookups return one row or an empty list, never a whole-list walk. A row not yet in the snapshot
(a just-launched Manager) is read by the asking request itself (the lookup lane: one stored read,
one per id at a time, at most four across the App), never by waiting on the follower's lap; the
follower's next lap takes it into the snapshot. A lap of 30 s or more logs its wall and its own CPU time.
Host row builds and labels never take the conversation's `history_lock`.
Host `createdAt` uses `first_launched_at`, then `context_generation_started_at`, then `last_activity_at`,
not a transcript lookup. Transcript-derived Manager letters remain: found labels are cached, and the
display-head caches use only their own short map lock, never held across file IO or conversation reads.
An already labelled or non-Manager host row never locates a native transcript for cosmetic metadata.
Host turn details come only from the existing visible-row `/api/claude/turns` read,
not from list replies, including a legacy request with `details=1`. Native history keeps its
own explicit path. Browser reads retain their twelve-second observation budget and no
half-second retry burst. A view's first fill waits at most ten seconds; a sleeping follower's
first request waits at most two seconds for one follow, then receives the snapshot and its time.
Aborting that HTTP request does not cancel native execution; no execution timeout policy is added.
There is no separate Claude activity read, browser health poll, setting, dialog or work gate.
Desktop Manager family follows `role=Manager&since=version` on its separate ten-second cycle;
the `/m` Claude Manager strip follows every three seconds. Cards and trimmed counts stay on
the separate ten-second sidebar cycle, with trimmed's existing minute/five-minute gate.
The editor's target recovery, launch adoption, phone session finder and Standing agents read
one `executionId` or `uuid`; a native-only UUID uses the existing exact binding route.
Each host-list lane skips an in-flight read and waits three seconds after its answer or failure;
there is no half-second retry burst. The browser keeps its 12 s per-read abort and its 8 MiB page limit.
Last-good rows stay: **Claude host not answering since HH:MM:SS (a restart takes about 10 s) ·
showing the list as of HH:MM:SS**, **re-reading the Claude list · showing the list as of HH:MM:SS**,
or **list as of HH:MM:SS · the App's reader is behind**. A non-`ok` host state makes running
claims unknown; an App transport failure never invents a host outage.
Stored native history is a separate, deliberate scan: host deltas continue while it reads,
and its late answer adds native rows without replacing current host facts.
Every Claude list GET carries a stable page-local `X-Pane-Tab` for diagnostics only, never stored.
The ＋ New Manager OpenCode picker shows **Loading OpenCode models…** immediately. Its catalog
GET has a 12 s browser signal and says **OpenCode catalog: the App did not answer in 12 s**
if that expires; no model catalog is saved on the device, and journaled Send POSTs are unchanged.
The live-scope selector is page-local (no URL/storage preference); reloading returns to 7 days. **⋯ → Star / Unstar** on a session
and the unchanged program-header **☆/★** keep that whole unit in the live universe, without a confirmation,
limit or expiry; it is distinct from the selected Manager's placement at the top.
In the whole-tree live view, a **program header's ★** also puts it in **Favorite programs**,
the expandable section directly below **Running now**, above Manager Sessions and the other homes,
on desktop and phone Programs. It is one flat list: most recent activity first, full and quick
programs together, a time not known below the ones that have one, with every favorite shown (no Show more). The ★ store's program key (`SessionPins`, read and written
by the page through the marks layer's `stars` kind) is the only favorite store; session, worker and helper stars keep their existing meaning and never
add favorites here. Every new program is starred automatically at birth: `oc.sh quick` stars its root
as soon as its AP-ID is assigned (fork, fresh or scouted, forklifted or not); a full program's first
`oc.sh launch --seeded` stars it when reserving or adopting row 001. The scripts write this same
`SessionPins` store directly, without a running Manager App. A failed write warns and the launch
continues; `--dry-run` only says it would star. Unstarring is Dan's alone: resumes, continuation legs,
promotions, re-launches and seals never re-star, and nothing automatically unstars a program.
Program ★ off/on restores the exact star entry: Keep, original `pinned_at` and all
other per-favorite fields. While off, the full entry is remembered under `retained`
in that same JSON file, not in active `pins`: no favorite, Cards membership,
live-list star inclusion or history-trim protection. Session stars and the separate
visual 📌 store keep deleting outright.
A running favorite's full tree stays in Running now, with its yellow stub in Favorite programs
in that same activity order, not forced above a more recently active favorite; an idle favorite's full tree is in Favorite programs. Both leave a
yellow stub at home in their newest-created position (starred programs do not get the live-first
boost there); an idle stub says **in Favorite programs**. Home paging still applies to positional
stubs. Unstar returns the program to the ordinary home/Running now rule. Favorite programs remembers
its fold and uses the same active-only and global fold controls as the other home sections; the
role filter stays flattened and 📦 History stays unchanged.

**Show: sections or roles.** Desktop and phone offer **Section: Full programs**, **Quick programs**,
**Quick workers and helpers**, **Forklifts**, **Favorite programs**, **Manager Sessions**,
**manager-sessions folder (not Managers)** and **Other**, grouped apart from the role choices.
A section choice is the every-session view restricted to that section's entries, not a flattened
list: its own heading and normal home order stay, with only its members in **Running now**, **📌 Pinned**
or **Favorite programs**, and the same yellow stubs at home. An ordinary running program's stub leads
its home list; a starred program's home stub stays in its chronological position, even in the middle.
Favorite programs selects starred programs of either kind, retaining their related home stub sections.
Manager Sessions keeps its numbered family and trees; **Managers only** remains the flat role view.
Section folds, active-only, Show more, program/session controls, cards and one-line headings are the
same shared choices as in every-session view. Role choices still flatten matches with breadcrumbs.

**📌 Pinned is separate from ★.** Every top-level program and freestanding entry has **📌** in
its **⋯** menu. Click once to pin, again to unpin: visual only,
never a favorite, card, Workflowy or program-record change. Pinned entries draw once in **📌 Pinned**,
below the sticky Manager family and above Running now, running, idle or done, all without Show more;
their homes and Favorite programs keep stubs saying **shown in Pinned**. Normal tree expanders,
◉, ⊟, ⊞ and auto still work. There is no active-only filter on Pinned. The **Show → 📌 Pinned only**
choice restricts this same whole-tree view to visually pinned entries, with **📌 Pinned** and their
favorite/home stub sections, retaining the usual section folds. A running pin stays fully in Pinned,
not duplicated into Running now; its yellow stubs still say **shown in Pinned**. No unrelated Manager
family or running entry appears. An empty selection quietly explains how to pin; with no pins the
ordinary view needs no empty section. Choose **Show: every session**, a section or a role to switch
the selection without changing saved folds. Desktop and phone Programs use this same code. The independent
`showcase.py` store is `app-marks/sidebar-showcase.json` in the Manager Library, with its lock in WSL `lock_dir`, shared by both devices
and retained across pane restarts. It keeps pinned whole units available outside the live age window,
without starring them or changing lifecycle. Other devices pick up changes on the marks layer's ten-second cadence (its `showcase` kind).
**🔖 Program bookmarks mean “find this again”.** Every program's **⋯ → Bookmark / Remove bookmark** works in
the live list and 📦 History, desktop and phone Programs; a bookmarked row carries a small 🔖. The independent
`Bookmarks` store writes only the Library's `app-marks/program-bookmarks.json`, keys `program:CORE`, with its
WSL lock. It never changes program ★, 📇 Cards, live-list inclusion (`universe`) or trimming. No confirmation,
cap or expiry; a second tap removes the bookmark. Both sources read this same store through the marks layer's `bookmarks` kind.
**📝 Session notes say why a session matters, on the session.** A note shows under its row in yellow, whole, rendered as
Markdown with its line breaks kept (`opcItemStars.renderNote`, below), wherever the row appears in Programs: desktop and phone, live and 📦 History, Claude rows, OpenCode rows
and native subagents alike (`noteBlock`, for all three row builders). It sits outside the row's tap target, so a tap on
it opens nothing and its text can be selected; selected text in the list holds background redraws for up to a minute.
**A session with a note never folds into a quiet bar**, and neither does a row with a noted session or native subagent
under it; a closed parent still hides what is under it, as does a closed section, Show more or a filter. A note does
not keep a session in the live list the way a star does. The independent `SessionNotes` store writes only the Library's
`app-marks/session-notes.json`, keyed by the same permanent `session:` key as the star, with its WSL lock, so a note
outlives an unstar and needs no star; trimming, archiving and rebuilding never touch it, and the key lines up again
after a restore. Both sources read it through the marks layer's `session-notes` kind. **⋯ → 📝 Note** (beside Star, on every row with a
permanent key, live and History) and the note's **✎** open the Edit Note window (*The Edit Note window* below); Save writes
the `session-notes` kind (`saveSessionNote`, an empty note clears it), shown on the row at once, and a read already under
way cannot bring the old note back.
**Self-explaining stars:** each program ★ is red for **Needs you**, green for **Finished and
forgettable**, grey for **Not yet judged**, and ordinary gold for **Running**. A program heading
with a local card has **📇** in its **⋯** menu: one click opens its short **Purpose · Progress · Result · Reports · Owed**
without switching the conversation or opening View or its history. Desktop uses a pop-over (Esc or
click outside to close); phone Programs uses a full-screen sheet, restoring the normal layout on
close only if the sheet maximized it. **📇 Cards** in the global **⋯** opens every favorite, tucked
away ones included: Needs you as whole cards, Running with purpose and progress, the other two groups as
one-line cards that expand on a tap. Desktop uses two or three columns; phone uses one.
**📑 HTML reports**, beside the program title's bookmark, opens the card's complete report list on desktop and
phone, live and History, including unstarred programs. Hover for about 120 ms or tap the icon: a report's name
opens its exact stored Tailscale address in a new external browser tab, in one click or tap (`target="_blank"`,
`rel="noopener"`). **View** beside it opens the report's Anchor Point through the existing handle bridge;
its visible identifier copies on tap. A report without an address stays visible with **Address unavailable**
and its start time when recorded; View and copying still work, and no address is guessed. `+N earlier` and
hand-edited lines stay text. The card's Reports section uses the same list. View shows the report's record,
not an embedded HTML page; it is an alternative, not a step on the external-tab path.
The pop-up grows to 720 px when space permits, otherwise fits the viewport; every full report name gets
its own wrapping row, with no ellipsis or line clamp. The phone list scrolls with Close kept reachable.
The card retains up to ten reports, newest known creation first, then its earlier count; old undated
entries retain their relative order after dated entries. Each report shows its actual creation date and
time in America/New_York, labelled **ET** and correct across daylight-saving time, or **Creation time
unavailable**. The optional `created_at` comes from the report Anchor Point's own metadata through the
existing card projection, never from publication or file clocks. Reports already folded into an earlier
count are not automatically restored; a single-card heal can enrich the retained direct report children.
Every card has **Keep** (tap again to remove the mark) and **Clear** (unstar, never seal).
The same **✓ Keep / ↩ Remove Keep** is in a starred program's **⋯** menu in Programs and Running,
desktop and phone, and in the selection bar's **Actions ▾** with eligible counts. This is the card's existing
active-star mark: an otherwise finished card stays in Needs you, and the daily archive skips automatic sealing
of a done quick program. It does not pin Workflowy pages or block a manual Seal or Release. Remove Keep leaves
the star and its original fields alone. Unstarred programs offer Star first; History stays read-only. Keep does
not depend on the seal queue: its existing `changeProgramCards('keep', [core])` owner writes the stars mark,
also once per eligible core in bulk, with no new route or store.
**Sealing from the Manager App.** Every card also has **Seal & clear** (sealed `completed` when its card says done
with nothing owed, else `stopped`, then unstarred); a card with Owed lines offers **Accept it** (`completed`) or **Just
stop it** (`stopped`) instead, and the *Finished and forgettable* group has **Seal & clear all N** beside *Clear all N
forgettable*. A press is queued on the server (*Queued*, with Cancel, then *Sealing…*) and runs `oc.sh seal` there,
one program at a time. Nothing pops up when it finishes (Dan, 2026-11-18): the row says *Queued*, then *Sealing…*, then
the program shows **🔒 sealed Oct 28 · stopped · trims from Nov 4** on its heading and card. The seal's Undo is the row's
**⋯ → 🔓 Unseal**: when that seal cleared the program's ★ (Seal & clear, Accept it, Just stop it, Seal & clear all),
the item reads **Unseal and restore ★** and puts the star back once the unseal is saved (a program whose ★ is gone is
listed under **Show → 🔒 Sealed**). A refusal stays on its program's row in plain words (*Running: … Can't seal while it runs.
Ask a Manager to stop it.*; *This seal was archived with the program and can't be changed. Star it to keep its
conversations.*) until its ✕. A Workflowy account refusal, two seals in a row past their 10-minute deadline, or two
refusals from an unwritable seals Dock pause every seal, with one bar and **Resume**. 📦 History shows the 🔒 marker
but never Seal or Unseal; to unseal a trimmed program, ask a Manager. While a program keeps its ★ the marker shows
no trim date, since a program ★ holds trimming.
**Show's three seal filters** (live list) cover every program the app knows, whatever the time window: the live
program rows plus the server's status scan (every unsealed program's root, read by handle every ten minutes,
archived roots included), minus the sealed ones. **⏳ Not finished** lists *Running* (from live evidence), *Halted*,
*Stopped midway*, *No result recorded*, *Status unknown* and *Root unreadable*, ★ programs included, sealed one at a
time (`stopped`). **🔓 Finished, not sealed** hides ★ programs (*N shown · M starred hidden*, with a toggle) and offers
**Seal all shown**: one preview line, *Seal 114: 3 accepted, 111 stopped · 6 carry session stars*, then **Seal 114**
or Cancel; the header follows the run (*Sealing 12 of 114*, Cancel for the rest) and refusals land on their own rows.
A session ★ does not hold trimming, which is why the preview counts them. **🔒 Sealed** lists the sealed programs in
the live list and counts the rest. Under Last 7 days or 30 days the count offers **Show everything live**: one tap, and a
sealed program whose conversations are still live (an archived one just sealed from 🔓, say) shows with ⋯ → **🔓 Unseal**.
Under Everything live, once both lists have loaded, the count names only programs with no live conversations, only in
📦 History: to unseal one, ask a Manager. Each row says its status word and
*as of*, its Owed lines, and **🗄️ record archived** when its root is Workflowy-archived (such a program can still be
sealed, never resumed). A root that still points at a seal with no index line says *sealed in Workflowy · index line
missing* and offers **Finish**; the hourly seal-note check adds *🔒 seal record missing · Ask a Manager*, *🔒 seal
record lost · Seal again*, and *Archived with the program: can't be unsealed. ★ keeps its conversations.* 📦 History
offers only **🔒 Sealed**, read-only. Conversations trimmed after a seal can be restored (`oc.sh history restore`),
Claude and OpenCode alike.
**Clear all N forgettable** clears exactly the cores shown in that rendered group, even if a
recommendation changes before the press arrives. Clear → ordinary ★ on restores the
same whole star entry as ★ off/on. **Undo** also restores their original fields without
overwriting an active entry or a newer Keep edit; it is one inline row in the Cards overlay's own top (Dan, 2026-11-21:
no bottom toast) and survives the overlay being closed — reopening 📍 Cards shows it again. Cards and `oc.sh starred`, including its offline fallback, use original
star chronology within each group (equal timestamps break by pin key). Card text
and execution never change from these actions; real progress can still change the
group and star colour. No confirmation, favorite cap or expiry.
The pane reads the Library's `app-marks/program-cards/CORE.json`, written by `oc.sh card`, with per-core locks in WSL `lock_dir`;
`scripts/program_cards.py` supplies the one shared grouping rule over existing live/seal evidence.
The sidebar's existing ten-second list cycle refreshes local cards only, including an open pop-up,
without Workflowy reads or a redraw under a finger; the reading position stays put. Opening one
card paints local text first, then re-checks only that card in Workflowy within about two seconds,
failing soft to the visible local copy and its **from Workflowy** stamp. This heal uses the shared
per-program lock and never replaces a newer local file with older Workflowy data. The pane never
writes card text. Activate the API with the guarded pane-server restart, then reload desktop and `/m`.
The lossless star-store change alone needs that restart but **no page reload**:
open tabs resync themselves. Until the restart, the old pane still loses metadata
on unstar and any of its star-store writes drops the new `retained` section.
Fresh CLI processes use the change after integration; a reload alone cannot load
the server's new Python.
An old pane server's `view` 400 retries the legacy list; its pins 404 simply hides stars.
**📦 History**, the selector's fourth entry, is the permanent log: every archived conversation (the daily sweep's
archive, below), whole programs newest first, drawn by the same tree, rows and glances. Nothing reads the archive
until it is picked, and while it is shown no live list, activity, glance, turns or telemetry read runs; each pick
reads page 1 again, *Show more* loads the next page of whole units until the whole archive is listed, and any other
entry (or a reload) returns to the live list. An archived conversation opens read-only in the same viewer (desktop)
or in Chat through Read › (phone): its prompts, answers and a one-line preview of each tool call (no thinking), its
older turns as Dan scrolls, a call's **↳ Open child conversation** opening the archived child; it is never a Send,
Refine, Inspect or context target. Before the first sweep the list says the archive is empty.
History session rows show the same lit **★** margin mark and **⋯ → Star / Unstar** as their live counterparts,
trimmed or not: one conversation, one `session:` + `archived.key` in `SessionPins` through the `stars` kind.
The per-program **★ Starred sessions** and global button work across the whole archive, not just loaded pages:
they reveal the minimal paths to every starred session (the per-program one collapses an open program first). The existing
`/api/history/sessions?keys=` reads (at most 80 keys and 4096 query characters per batch), then whole-unit reads,
bring unpaged units and ancestors in first without moving the ordinary Show more cursor. A key not archived yet
is quietly absent. Globally, bookmarked programs also appear as collapsed roots with their small 🔖, even with no
starred session; a bookmark does not change its own program's session-star fold.
History keeps program **☆/★**, **📌**, Rename, Keep/Clear, Undo and card editing unpressable; their write paths
stay inert there too. Read ›, glances, Copy, folds, filters and Show more remain available.
Live 📌 pins never place archived copies in Pinned; Pinned-only is hidden in History (a prior selection returns to every session).
Each program with a local 📇 card can open its current Purpose, Progress, Result and Owed read-only (not an archived snapshot),
using the same pop-over/phone sheet, with no Keep, Clear, Undo, editing or fresh Workflowy heal. Local card metadata
refreshes on the existing ten-second sidebar cadence and the shared ★/🔖/📝 marks on the marks layer's, so a mark set in
the other view appears without reloading. No mark is pruned because its conversation or program is no longer live. A quiet **also live** marks an archived unit seen in this browser's last
loaded live list, frozen when entering History; it makes no extra live read. An absent mark does not mean trimmed.
The bookmark route needs the guarded pane-server restart; then reload desktop and phone pages for these controls.
Activate with the Manager's guarded host restart (`program_activity` in health `implemented`),
`transcription-pane/start.sh restart` (view/pins routes and independent caches), then a desktop
and phone page reload. Before the host restart, a slow settings-window list supplies idle
program evidence and members; neither the list nor Send waits for a missing new verb.
**Stored native history** is collapsed above the list:
opening it (or its Load / refresh button) reads unmanaged transcripts once, retaining them through
later host refreshes. It never starts a repeating history walk. A refresh swaps the finished host
list at once; a refused read keeps the last list. Groups are **Manager Sessions** first among the home groups (true Managers only), then
**Full programs** and **Quick programs** (round 7, below), then **Quick workers and helpers · quick-worker**,
**manager-sessions folder · not Managers**, and one **Other** for all remaining non-program sessions,
without per-folder subsections. The role decides a home section (Manager → Manager Sessions; quick worker or
helper → Quick workers and helpers); the working folder only places a session with no such role (label-less
history in the quick-worker folder, the manager-sessions folder, else Other). Their larger blue-purple section headers keep the same expanders
and active-only controls (program headers and the rows inside are unchanged). These home sections stay in that order, each listing every
session of the group, newest created first (`createdAt`: the host's first launch, then generation start or activity;
native history keeps its own transcript's first record), 30 at a
time behind a **Show N more** at the bottom of that group. **Manager Sessions** alone is ordered by its names
(`static/manager-order.js`, shared with the phone's chips): by Manager-Session number, highest first,
Claude Code and OpenCode together, live or not (liveness never moves a row), each primary followed by its sub-sessions, `a` first
(`218`, `218-a`, `218-b`, `218-c`). The number is read from the label, else the title, anywhere in the name
(`Manager Session 157-a Setup` counts); a name without one goes to the bottom, newest first, as do two
rows with the same name. The name only orders: it never makes a session a Manager. A Claude Manager row carries a small **context gauge** where the green live dot was (`managerGauge`): while live, the status bar's pie in a green ring (a plain green dot until a share is known); once closed, a gray ring, filled gray with its last share when the list row already carries it (`lastContext`: the host record's last completed call of that generation over its window, computed with the list, never a transcript read).
In the every-session view, selecting any Manager pins its **whole numbered family** above the scrolling list:
the primary first, then `a`, `b`, `c` …, Claude and OpenCode together, every closed sibling included.
Desktop list refreshes read the existing unwindowed Manager summaries so a sibling outside the view's age window
is not lost; phone Programs uses `/m`'s already-read full Manager picker. With no chosen family (including a fresh
page load), the highest Manager-Session index's whole group is pinned; if no name is numbered, the newest Manager
is used. On desktop the newest Manager's whole family **always** stays in this always-visible section, ahead of Running
now and home: open an older Manager and its family draws beneath the newest one, the opened row visibly selected, and
each Manager here leaves its stub in Manager Sessions. Phone Programs pins the selected family alone: the phone reaches a
Manager through the `/m` chip strip, whose first chip is always the newest. Native subagent expanders stay with their
rows; only the clicked conversation is selected, and drafts, stars and saved folds are unchanged. Selecting a
non-Manager conversation **keeps the last chosen Manager family at the top**, on desktop and phone.
Only choosing another Manager or one of its sub-sessions swaps that family; the previous group returns to its normal
home/Running now placement, unless it is the newest. This is list placement only, never a Send target change. Line 1 of every row starts with the session's real
**role word** (`displayRole`: Manager · Conductor · Lead seat · Quick worker · Helper · Worker ·
History), then its name on the same line (desktop ellipsis; phone names continue beside the label and wrap naturally, using every line's remaining space; the whole name, UUID, folder and role source on
hover); the host registry role, refined by the oc_* seat labels — `labels.quick` → quick worker,
`seat_role lead` (or, before it was stamped, a fresh `kind seat`) → lead seat, `kind`/role helper → helper; a host
session's native transcript takes its host row's role and is shown as **↳ its native transcript**
under that row; a transcript with no host record: quick-worker folder → quick worker,
manager-sessions folder + a Manager-Session label → Manager, otherwise History). A name that
mentions a Manager Session never makes a session a Manager; a worker or Conductor shows its seat
title (without the scripts' `[ap:CORE]-001 ▸ ⚡ quick worker ·` prefix) and, outside a program,
"for Manager-Session-NNN". A Claude row's status line ends with the models and thinking levels its own turns
recorded, e.g. `(Opus 5.5 · high)` or `(Opus 5.5, Fable 5.1 · medium, high)` (up to three models, else
`multiple models`; levels only when every turn recorded one), from `turnFacts`. Host inventory/activity
requests use `details=0`: only a row in the viewport asks `/api/claude/turns` for its own incremental
native-transcript ledger (`ClaudeReader.turn_ledger`, 32 MiB per request), shown only once read to its end.
Unseen rows' facts and aggregates that need them remain unknown rather than scanning hidden transcripts.
Every row (Claude rows, native subagents, OpenCode rows; desktop and phone Programs) also shows its first and
latest turn as a second parenthetical right of the models (an OpenCode row: right of its status; a subagent: its own
line), `(first 2026-10-08 21:14 ET · last 2026-10-18 23:52 ET)`, 24-hour Eastern time (DST-correct). It wraps
only between its two halves, so a narrow list moves it down rather than cutting the models or a time; an end not
known yet reads `—`, and nothing is shown while neither is known.
Hovering any row shows the same two times on two lines,
with `First: Thu Oct 15, 7:02 PM ET` on line 1 and `Last: Thu Oct 15, 9:48 PM ET` on line 2, before all the existing details (DST-correct; a past year is named). A turn is
any own user or assistant record (prompt, answer, tool call or result). Claude rows take them from the same ledger
(`turnFacts.firstAt`/`lastAt`, lazily read for visible host rows); OpenCode rows read `/api/opencode/turns`
when the row enters the viewport. Turn facts and telemetry share **two optional reads at most**, with active
work and newest activity first; a collapse or redraw drops queued hidden rows. Closed programs, offscreen and
unpaged rows read nothing. Times are kept while the row's updated/idle stamps stand (a busy row re-reads after 10 s, a failed
read after 30 s). Forks exclude copied base turns from these times and Claude's session-wide model/level facts;
their own launch message names the boundary (OpenCode also uses launch metadata and creation time).
An end not recorded, not read yet, or behind an unreadable record says `unknown`.
**Telemetry** (`oc.sh telemetry`) starts on its own line directly under that times line on every program-tree row and
every freestanding quick worker or helper, both backends, desktop and phone, in the same gray and size: **one line per
run** (job segment: the fresh start, then each follow-up message that resumed the session), oldest first, so the live
run is last; each line opens with its mark in one cell, `▶️` the first run, `↪️` a resumed one. An implementer run shows the chain
`50.3 (0) → 57.2 (0) → 427 (96) → 481 KT (14 min) ⚑2` (`oc_telemetry.pane_chain`; pane only): context in KT at the
first source read, first edit, first own-socket write after the last edit and end; column k always carries phase k's
minutes in brackets (loading, reading the code, making the changes, writing the report) and the last bracket carries
`min`. A live run's running phase is one parenthesized cell, its context and minutes so far, with a dash for the end
(`343 (0) → 376 (3) → (419 KT, 8 min) → —`: making changes for 8 minutes, at 419 KT, no report yet); a finished run's
moment that never happened is a dash with its stretch's minutes beside it (`62 (0) → — (11 min) → — → 186 KT`: read
code, never edited or reported); ⚑ review flags. A resumed run's moments
are its own, its first bracket the time from the follow-up's arrival to its first source read. **A row's lines line up
in columns:** its runs are one CSS grid (`teleSpan`: a column for the mark, each moment, each arrow and the ⚑, tabular
figures), each column as wide as its widest cell in whatever font the device uses. A row too narrow for its grid wraps
instead (`teleFit`, on every redraw and whenever the list's width changes; a list drawn while hidden, the phone's
Programs frame behind Chat, is fitted on its first frame on screen): each run's moments flow onto the lines they need,
between moments, never inside one and never dropping a bracket, every cell keeping its column's width, so the runs
still line up. Any other role (Conductor,
helper, recon, auditor, or a session whose records name no role) shows `context 35.6 → 522 KT · 126 min` per run, its
context at the run's first and last model response and its wall clock: phases are never guessed for a role the script
does not classify. Forks start at their own launch message (or original launch time): copied base history contributes
neither runs nor minutes. Their first context includes the inherited material already in memory; their growth and
phases describe only their own work. Missing fork provenance keeps the legacy calculation. **A GPT session**
(OpenCode, model `openai/…`/`…gpt…`, else a Sol/Astra agent name; `oc_telemetry.is_gpt`), whatever its role, has a
second line under each run: where that run's time went, `wall · wait 2.4m 7% · think 1.6m 5% · write 2.5m 8% · tools 1.4m 4% · helpers 24m 75%`
(minutes, shares of wall: first-output wait, thinking, writing tool calls, own tool execution, helper waits).
Helpers separate pure foreground seat waits and idle gaps tied by shell ID to a successful background seat-wait
completion; concurrent own work never becomes helper idle. Unmatched gaps stay `idle`; `idle`/`other` (inside-step
text, tails, unknown time) show from 5%. Mixed wait/work commands stay tools with a flag, not a guessed split.
Hover/tap adds shares of **active** time (wall minus helpers and idle, including inside-step other), the
blocking/background split and the exact CLI command. These are
the run's own `oc.sh telemetry --sid … --phases` totals (`oc_telemetry.pane_stream_phases`, the CLI's own selection over
the run's window; the hover/tap view adds the long form, step counts and the exact command). It spans from the moments'
column (`.tele-phases`), wrapping between its parts. A step still running is not extrapolated; a matched background
completion can add observed helper idle through its notification even after the last completed step, so a live
run's line grows with each telemetry refresh. **A Claude session** has the same second line, measured from the host's
retained stream records (`host.sqlite3`'s `events` and the `stdout.bin` byte ranges they name) over that run's own
window, through the same `pane_stream_phases` funnel: **wait** is each attempt's own first output (`message_start`
`ttft_ms`, retries kept apart), **think** is the native thinking window between a thinking block's open and close
(narration blocks excluded, so it is a span and not pure compute), **write** is observed `tool_use` block start to
input stop (a buffered burst can hide earlier generation, and is flagged rather than guessed), **tools** is
permission-reply dispatch to result, with a flagged arguments-complete fallback when no dispatch witness exists—not
tool-body-only. Helpers/idle/other and active time follow the GPT rules above. Where a clock is buffered, missing,
collected (`stream_deltas_collected`: fragment stats unknown, boundary clocks and final tool-input
classification preserved, cached by own-session `working_store` revision), or the native thinking
duration disagrees with its host-arrival span, the hover/tap view names it rather
than guessing, and a transcript-only run (no host recording) shows
`phases unavailable · no host stream recording` in place of its line. Fork generations count only their own events;
resume generations have individual phase lines even inside one job-context segment, each with its own CLI window.
On **both** backends (and OpenCode helper rows on any model), tools retain their total and add
`(tests …m; refresh …m; other …m)`: tests are blocking pure executed test-runner calls; refresh is blocking map
refresh wrappers/direct launches/job-status calls. Only executed argv count; quoted mentions do not.
Test/work mixtures stay wholly in other tools with `mixed_test_work`; refresh/work mixtures do too, with `mixed_refresh_work`.
Tests own concurrent test/other elapsed time (the hover discloses the overlap), so the sub-buckets sum to the tools
union, not CPU/process time (tests + refresh + other). Helper waits remain separate. Paired runs add
`tests in background …m concurrent` and `refreshes in background …m concurrent`, separate from blocking cost.
Explicit task joins/pure identified output polls move just their waited portion back into blocking tools; mixed
polls stay other with a flag. Tests use dispatch→completion notification (including red exits); daemon refreshes
use created→terminal updated UTC timestamps, not poll arrival or the wrapper's own timeout. These are elapsed,
not CPU, clocks. Hover discloses overlap with own steps/tools and unmatched runs; JSON includes per-run witnesses. Nothing is
extrapolated for unfinished/missing completions. Raw `&`/`nohup … &` without a runner finish witness stays flagged,
not timed from a later poll/log read or the enclosing shell's exit. Helper suites count on their own session.
Other models' non-helper sessions still show none. `so far` ends the live run's line alone (after the ⚑, in the running color), while the row is busy or waiting or the session was
active in the last 15 minutes. Hover (desktop) or a tap on it (phone) gives every run's labelled long form, the CLI's
own fields (`start-up 50.3 KT · edit@57.2 KT · … · 0/0/96/14 min · ⚑2`; a follow-up's `carried … · src@…`), with its ⚑
flags and notes. Each page's collapsed **list info · key to the telemetry** block (top of the list) holds a
plain-words key to all of this (`TELE_KEY` in `sessions.js`). Viewport rows read `GET /api/telemetry?program=CORE` (one per program with a visible row) or `?sid=…`
(one per freestanding tree, up to 40): again when the drawn rows' own stamps move, every 15 s while something in it is
busy or waiting, 5 s after `computing`, 30 s after a failure (the last numbers stay). The server
(`pane_telemetry.PaneTelemetry`) answers its last memo with `computedAt` immediately, or `computing` when cold;
the answer path opens no file or database. One niced `oc.sh telemetry --pane-batch --json` child runs at most
once a minute for programs and session groups asked within the last 120 s. It reads one inventory, probes and
skips unchanged signatures, computes changed answers with the CLI's own rules and streams one JSON line per key.
A child still running at 120 s gets SIGTERM, then SIGKILL 10 s later; finished lines remain published, old memos
for unfinished keys carry the failure, and those keys lead the next run. No in-process computation remains.
The App and its child use the same published snapshot, loaded at the App's next restart.

The regenerable disk parses in `~/.local/state/opencode-companion/telemetry/` are collected silently on CLI
startup and by the pane's batch child after its requested keys finish, at most once every six hours across processes.
Superseded extractor versions, archived/removed sources and entries unused for seven days go; recent
reads/publications and in-flight cache operations are spared. A miss reparses authoritative records.
`bash scripts/oc.sh telemetry --sweep-cache` runs the same collection once without printing a success message.

**History sweep.** One more background thread (`history_sweep.HistorySweep`, started by `server.main`) runs the
archiver: it waits `sweep_start_delay_minutes` after a pane start, then every `sweep_check_minutes` runs
`bash scripts/oc.sh history sweep` as a child at `nice 19` (`ionice -c3` when present) whenever the archive is absent
or its `meta.last_sweep_at` is older than `sweep_every_hours`; the child's output appends to
`dirname(archive_path)/history.log`, and no request thread waits on it. That diagnostic log is trimmed at pane
startup and bounded at every write to 4 MiB, keeping about 2 MiB of recent lines on overflow. Structured
archive and operation receipts are not rotated: `oc_history.history_log` writes complete records to
`history-operations.log`. Before the first diagnostic trim, the old mixed `history.log` is preserved
byte-for-byte in one fixed `history-operations-legacy.log.gz`; no old restore/prune receipt is thrown away.
Seal-triggered archive children drain their output through the same bounded diagnostic sink.

The **Show** filter covers the whole list. `live`/`sleeping
(reconnects on Send)`/`ended` labels stay. A session is named by its chosen name (New Manager or a
sidebar rename), else the `Manager-Session-NNN` (or `-NNN-a`) token in its first human messages
(Managers and unknown-role history only; a display-only bounded head read of its transcript),
otherwise its recorded or seat title, otherwise a short UUID; the full UUID is on hover and behind a
small copy button (desktop: its ID, name, status/models/times and displayed telemetry; phone: the ID alone). **✎ Rename** (on hover and on the selected row) turns the name into an input:
Enter or leaving it saves, Escape cancels, an empty name restores the automatic one; it writes the
same display-only `session-names.json` as New Manager. Every row's name line (its role word) starts at one left edge for
Claude and OpenCode rows, with a common left gutter; every line of the entry under it (metadata, telemetry, note, waits,
twin, glance) starts `--row-cont-indent` (16px) further right, just past a child session's name, so an entry's details
read as its own. The second line is one point larger and a little brighter
(phone Programs and glare follow). Only starred sessions show a lit **★**, hung in the left margin so names still line up;
**⋯ → Star / Unstar** uses the same session star on desktop and phone, in the live list and 📦 History. A starred session's whole row wears a small yellow border wherever the row is drawn.
The desktop **▤** conversation opener stays exposed; on phone, use **⋯ → Read ›**. The right-hand **⋯** also holds **✎ Rename** (desktop Claude only),
**⧉ Copy**, **💬 Glance**, and **◉ · ⊞** on every row with sessions beneath it (both backends,
programs and freestanding trees). The row's **◉** first
collapses everything beneath it if anything is open; otherwise it opens only the minimal path to
every busy or waiting descendant, leaving a quiet subtree collapsed. **⊞** opens everything beneath
that row, including quiet bars and native lists, without moving its row or changing siblings.
Their tooltips name the next action. There is no session auto toggle; leaves get neither control.
On desktop **clicking a session row toggles its immediate children**, never its conversation;
with no children, that click does nothing. There are no per-session chevrons. **▤**, always visible
at the right, opens the conversation and selects that session (a Manager follows the existing Send-target
validation). Every open (▤, a Manager row, a family-menu choice, a phone chip) is the one selection owner's
(`conversation-selection.js`): it takes the press before its first read and publishes only while that press is still
the newest, so a slow lookup for one conversation never reopens it — or puts its rows under another's title — after a
later choice, and a failed binding read keeps the conversation on screen and says so on the existing status line.
Reselecting the conversation already shown attaches it where it is on the desktop (no reset, no drop to latest); on the
phone a chip tap keeps its deliberate rebind at the newest. **⋯ → 💬** still opens/closes only the inline glance. Phone row taps keep their tree/glance meaning.
**A Manager entry alone is the reverse**, on either backend and wherever it is drawn (the top section, Running now,
Manager Sessions, a role filter): a click anywhere on its row does what **▤** does (conversation, Send-target validation,
the top section), and a small **▸ / ▾** beside **▤**, drawn only when it has children, opens and closes them. **▤** itself
still works there. A Manager's forks, workers and subagents are not Manager entries and keep the ordinary click. A 📦
History Manager row opens on a click too, read-only, as its **▤** does, and folds from the same **▸ / ▾**.
A thin outline marks the entry (session or
subagent) whose conversation is on screen. Background list redraws wait through a desktop mouse
press, in the scrolling list and sticky Manager family, so replacing the pressed node cannot swallow
its click. Document-capture release/cancel settles the deferred redraw after the click; the existing
touch/scroll guard and lost-release timeout remain unchanged. After its initial walk, the host list
and Claude running/waiting facts follow the same transcript-free `since` answer every three seconds
while visible, and after an observed launch/readiness transition. Changed rows replace the same
execution, new work joins immediately, and `removed` drops sessions that left the view.
OpenCode activity retains its two-second lane; neither uses the optional-detail queue. A visible caption
says **Updating current activity…** until both sources have been checked, then **Current activity checked**.
A slow scan finishing later cannot overwrite newer activity. Failed, missing or older-than-15-second
observations say **activity unknown**, never idle or a still-current running mark. This is shared by the
desktop sidebar and phone Programs view. A **divider** between the list and the
conversation sets the list's width (drag it, or focus it and use Left/Right, Home/End; 16–70 % of
the page, default 34 %, remembered in this browser).

Fresh worker and seat launches (`oc_seat quick`, `dispatch`, and worker/lead forks) append **` · #2`,
` · #3`, … per socket** to the stored title; the first run stays unnumbered. OpenCode and Claude runs
share the series across Conductors. The launcher takes the highest stored suffix, counting legacy
unnumbered runs in creation order, from both all-time histories—not the sidebar's age-filtered rows.
It prefetches during existing launch preparation and never waits or retries for numbering: an unreadable
or still-pending history warns and launches unnumbered. Helpers and warm bases are unchanged. Existing
titles are not backfilled or renamed; same-session follow-ups and Claude process resumes keep their title.
Both the desktop sidebar and phone Programs show the stored suffix without new browser/server code;
no restart or page reload is needed for future launches. This is best-effort sequential-launch numbering,
not a reservation registry for concurrent forced launches or completely deleted history.

**Programs nested (round 7).** Every program session sits in one tree per program: the program row
(its newest Conductor's stored label; `[ap:CORE] · from
Manager-Session-NNN · N sessions`; a green dot while any member runs) → its Conductor sessions by
registry number (`-001`, `-002 · resumed` …) → the seats each one started (workers, lead seats, quick
workers) → their helpers. The tree nests by three facts each row carries, Meta's answers (engine unit 2 §5 M13:
`oc_meta.places`, one batch read of Meta's index per inventory read): its **program**, its **Conductor number** (a
Conductor's own registry tenure, else the number its start stamped, else its stamped Conductor's tenure) and its
**parent** (who started it: a helper's lead, an OpenCode child's parent, else the Conductor its start named). A session
Meta's index does not hold yet (the keeper's next pass, about five seconds), and every 📦 History row, reads the same three
from its immutable launch labels by Meta's rules (`ClaudeFacade._lineage`, `opencode_row`; the `[ap:CORE]-NNN` title prefix
only when no number was stamped); so does each of the three that Meta's answer leaves empty, field by field, so a session
Meta indexes but cannot place stays where its labels put it. A row sits under its parent when that is listed, else under its Conductor's slot by
number; with neither it sits at the program's level, noted *Conductor number not recorded*, never placed by a guess (the
old 120-second rule that put an unnumbered oc_quick worker under row 001 is gone). **A session whose parent is not
listed sits one level higher with a dim "started by …, not listed" note: never hidden, never under the wrong parent.**

**Full program names:** program headers use the newest Conductor's stored session label directly, without
a Workflowy lookup, name cache or delayed enrichment. The launcher stores the full program name; the pane
strips its launch prefix, not its length. A different explicit Conductor name stays as chosen; older cut
labels stay cut until their stored titles are corrected. An unlisted Conductor keeps the existing orphan
session-label/core fallback. Desktop keeps the exact one-line layout: the name uses the available width,
busy/waiting beside it, existing widgets on the right, ellipsis only when space runs out. Phone Programs
wraps the whole name onto as many lines as needed. Activate with the guarded pane-server restart, then
reload desktop and `/m`; no host/OpenCode/daemon restart.
Each program root's **⋯ → ↔ One-line sticky heading** makes just its sticky heading one line, with a middle ellipsis
keeping both ends of its name and the smaller metadata/meters hidden; press again for the full
heading. This is remembered per program in the existing browser fold preferences, independently
of its session tree. Desktop and phone share it; sessions and global controls never get it.

**Role line and entry frames.** Every worker, lead seat, helper and quick-worker entry shows its **launch row** on
the line right under its name (`IMPL.primary · builds something new`: the code in its own colour, the meaning only
where it says more than the code). The server adds `launchRow {code, label, source}` to the listed rows
(`server.LaunchRows`, read-only: the session's own launch stamp, host labels or OpenCode metadata, else the usage
ledger's `session_rows` view, so backfilled history has it too); no recorded row shows nothing. Conductors and
Managers have none. Every entry, program rows and nested entries alike, sits in a thin orange frame on a slightly
lighter shade, a little apart; ★, selection and an active program's flattened rows recolour the frame. Desktop and
phone alike; activate with a guarded pane-server restart, then a desktop and `/m` page reload.

**Freestanding quick workers.** A quick worker a Manager starts outside any program (`oc_seat quick` without
`--program`), and its helpers, on either backend, sit in **Quick workers and helpers** as one forest built by
the same `lineageTree`: each helper under its lead by its immutable `parent_seat` (a Claude lead's OpenCode
helpers too), its subagents under it, the same never-hide rule (a helper whose lead is not listed stays at
section level with the dim note). Edges come from the stamped launch facts only: a Claude row's `lineage` without a
`program` (`labels.quick`, no program), an OpenCode row without `program` (metadata `quick`, `kind` seat or helper);
no title is parsed. Trees and the label-less history rows of that section are ordered together, newest created
first (a tree by its root); rows carry their backend flag and, having no program row above them, "for
Manager-Session-NNN". A busy or waiting tree moves to Running now whole, with a stub at home, like a program; the
role filter flattens it with a `Quick workers ▸ …` breadcrumb; selecting a session opens its lead.

**Standing agents.** At the top of the list, above every section, **Standing agents** holds Dan's two standing
operational sessions, 🎛️ the allocator agent and 📥 the inbox agent, on the desktop and phone Programs alike
(`static/standing-agents.js` and `.css`, in its own `<section>` of the scroller). Folded, its heading shows both statuses
(`🎛️ covering · 📥 stopped`, red while one is overdue); a tap opens it, remembered on this device. Each row is its agent's
own `oc.sh allocator_agent status --json` / `oc.sh inbox_agent status --json`, read through `GET /api/standing-agents`
every 20 s while Programs shows (↻ reads again): the status word, its Allocator-NNN or Inbox-NNN title, what it is doing in
Eastern time (the allocator's last and next wake; the inbox's batch out with the primary, held items and when the batch is
due, items still waiting for a disposition), its session page, and, when it is not covering, the CLI's own reason.
**▤** (phone **Chat ›**) opens its conversation as its Programs row does: the desktop through `opcSidebar.openRunning`,
the phone as Read › (an OpenCode inbox by its `ses_` id, a Claude allocator through the live host listing's handles).
**📜 History** (phone **History ›**): the inbox's opens a sheet over Programs (a pop-over on the desktop, the whole frame
on the phone) from `GET /api/standing-agents/inbox-log` (24 h · 7 days · All): **Items** (one card per item, newest
first: what came in, then held, settled or answered by the inbox, batched, answered by the primary, relayed), **Batches**
(each batch as the primary read it, its reply, its relays) and **Log** (every event). The allocator keeps no message log:
its 📜 opens its Dock [ap:5HJ140] in 📄 View, read as a Dock (each Allocator-NNN page with its ⏱️ wake records). The
server side is `standing_agents.StandingAgents`: one `bash scripts/oc.sh … --json` child per reading in its own process
group off the request thread, its object unchanged, a status reused 15 s and a log window 10 s, stopped after 60 s;
nothing is stored, and the two sessions stay in Quick workers and helpers as before. Activation: the guarded pane-server
restart (the two routes), then a desktop and `/m` reload; until then the group says it needs that restart, and the
allocator's Dock still opens.

Every full/quick program root, in Running now or its home section, also has three fixed-width,
right-aligned cells: blue count blocks (1–3 / 4–7 / 8–15 / 16–31 / 32–63 / 64+) plus the same session
count, a yellow duration bar (square-root scale capped at four days, at least 2px of the 18px track
for a known duration) with a short label (`40m`, `9.3h`, `1.6d`), and age from the start (`today`,
`1d`–`6d`, then whole weeks; Eastern calendar days). The root name fades linearly with the Eastern days since
the program's **last activity** (any member's latest known moment: a Claude row's host activity or last turn, an
OpenCode row's update or idle time, else a member's start; a program busy or waiting now is active today), from
today's title colour to the dim gray `#7d8594` (`--program-name-faded`; the second line
itself is a step brighter, `#9ba3b1`) at the host's list window
(`health.list_window_days`, carried on every list/delta answer as `listWindowDays`); it stays at
that readable floor beyond the window, so a month-old program still at work stays bright. A missing/invalid window,
or no known time at all, leaves the name's original colour. The age label still counts from the first turn. The dim second line ends with the program's first/latest
times in the session rows' parenthetical, `(first … ET · last … ET)`, wrapping the same way (desktop and
phone; nothing while neither is known), and the root hover starts with them on two lines, keeping its
old text below. These are recomputed
once per inventory render from listed members: Claude's own `turnFacts.firstAt`/`lastAt`, read
only for visible details through `/api/claude/turns`, not attached to host list rows (creation stamp
estimates a missing first), and OpenCode's session `createdAt` to `max(updatedAt,idleAt)` as a turn-time
estimate, disclosed on the meters. Any member's unknown/unread endpoint keeps that program endpoint
and duration unknown (`—`), including a still-scanning Claude transcript; no partial prefix is presented
as a short run. Duration ends at the latest turn, never the seal or now, and a later follow-up does
not reset age (it brightens the name). The App follower supplies health, never a browser read per
program or continuation; an older/unavailable health reply disables fading without blocking rows.
No browser request, timer or cache is added. Activate with a pane-server restart and page reload.

Open/closed choices per program, Conductor and seat use this browser's existing fold store
(`pane_lineage_open`, keyed by AP core and session id). **A page load starts collapsed**, as the top
Collapse toggle does: top-level trees and home sections closed, Pinned and Running now open, inner
folds retained. Returning after **ten continuous minutes off screen** does the same; a shorter trip
(Programs → View for 30 seconds, for example) keeps the exact folds. Hidden panes and browser
background time count together, on desktop and phone; time with Programs visible does not reset it.
Newly arriving roots also start collapsed, without reclosing roots already opened during a paged load.
One top-toggle tap still opens the minimal busy/waiting paths. Selecting a session opens its ancestors. The **Show role**
choices flatten the programs into one list with a one-line breadcrumb (`[ap:CORE] ▸ -001 ▸ Lead seat
…`) under each match; a program group's "Show more" counts programs (12 at a time). **Live programs
first** (round 8): within a home group unstarred live programs lead, then newest;
starred programs keep their chronological stub positions. **Running now** (round 9b) leads the whole list, with **Favorite programs** immediately after it:
every *active* root entry — full or quick program, Manager Session or other session — except the Managers in the top section. A session is active while its turn is open (the spinner:
`primary_turn_open` or an unanswered Send) or while it is **waiting** (turn closed, a background task still
open in `background_tasks`: it is woken when one completes); a program is active when any session in it is,
so the whole program moves there. Each lifted or pinned entry leaves a dim, non-clickable stub in its home group,
under that group's normal paging; home counts still include it. Running now lists Managers first, then programs,
then other sessions. While the pointer is over the list, lifted entries stay there until it leaves; new activity
still appears. A program's header sticks at the top of the scrolling list while its tree is on screen.
The list holds the row being read through late sibling/descendant arrivals, telemetry growth and refreshes,
including inside a saved-expanded program or one reopened mid-load. Its explicit `listAnchor` prefers row
starts **below the sticky header**, not an earlier row partly hidden behind it: pinning that predecessor's
top did not prevent its growing bottom from pushing the reader away. A tapped row/head still stays under
the finger. The anchor is captured before a redraw's layout changes and also around asynchronous turn-time
updates; it does not rely on CSS scroll anchoring. Whole-pixel positions and carried rounding slack prevent
WebKit creep. Every active program carries one complete tan rectangle, including its own root row when
collapsed or expanded; it paints above the sticky header, so an old dim name still visibly runs
(the row outlines when a Show role choice flattens the tree are unchanged). Waiting Claude rows, Managers included, show a small **waiting** flag:
hover for each background task's shared compact command preview and “waiting, not blocked”. Recorded
`oc_seat.sh wait` / `oc.sh seat wait` commands show **🔔 Doorbell** (target name, role, program and socket;
“not blocking: wakes when that session stops”); `oc_map_refresh.sh` shows **🗺️ Map refresh** (folder's first
eight characters and observed start time). Mixed waits keep **waiting**; missing commands or provenance
say not recorded / not listed. Commands begin with tasks started after the host's guarded activation restart.
**OpenCode waits:** every two seconds while Programs is on screen (desktop pane shown, phone Programs view),
`/api/opencode/activity` reads busy/idle, running
tools and the live `/api/shell` registry independently of the slower inventory. Shell lists are
location-scoped: `GET /api/debug/location` lists the locations currently loaded in OpenCode without
booting an evicted folder, then each distinct loaded directory is read once, shared across rows,
with the existing fanout/deadline and single-flight cache. Stored session directories are not scanned;
there is no unconditional default-directory fallback. Idle shell owners in loaded locations remain
visible even before the session inventory arrives. A failed/unreadable location list is activity unknown,
not an empty scan or an inventory-wide retry.
Hiding desktop Programs stops its scheduled activity reads, not the selected conversation or Send authority.
Showing it resumes on the next poll tick; activity can be unknown/partial while the server warms old locations.
Explicit Refresh still requests activity. Other shown tabs and phone OpenCode Chat can continue polling.
An idle session owning a running shell shows **waiting** (its command preview and start time on hover),
including a background timer or SSH/remote-job watcher. A background `oc_seat.sh wait SID` /
`oc.sh seat wait SID` shows **🔔 Doorbell**, with the target's details and conversation link.
The shell registry itself includes foreground and background shells; idle-owner waiting does not
claim it records an explicit background flag. A busy owner keeps its spinner, counted once, even
when it also owns a shell. A running foreground `oc_seat.sh wait SID` / `oc.sh seat wait SID`
(quoted paths/IDs included; OpenCode or Claude target) shows **🔔 Waiting on helper** beside the busy
spinner, with each helper's name, role, program and socket on hover and a read-only conversation link
below the row. This is a **blocking foreground wait**, not a nonblocking background **Doorbell**.
Map-refresh commands have their own flag. Successful empty shell lists clear waits; missing, failed
or older-than-15-second shell observations say **shell activity unavailable/unknown**, not idle or a
still-current wait. Busy evidence has its own clock; a conversation read cannot erase an independent
shell observation. OpenCode's in-memory shell registry is lost on a server/location restart; retained
output files never prove a command still runs. The pane only observes: shell-tool completion wakes
its owner through OpenCode's existing notification mechanism. A detached remote job with no owned
watcher cannot be discovered or made waitable by this display.
Failed activity reads or observations older than 15 seconds say **activity unknown**, never idle or
an indefinitely spinning old fact. Refresh asks for this fast
activity read immediately (and repeats a click made during an in-flight read); it need not wait for the
full inventory refresh. A known-idle OpenCode ancestor with busy or waiting descendants is
flagged waiting as a best guess (not an explicit join), and its tooltip says so. Shell waits feed
the same Running now, active-only, ◉, auto and collapsed counts as other waits; a fresh owned-shell
wait also keeps the whole program in the live age-window view. A collapsed program or session shows a small dim
busy/waiting count for hidden activity, including a Claude row's collapsed native-subagent list.
**⊟** beside Show (phone **Collapse / Show running**) keeps its existing two-state behavior: collapse
top-level trees and home sections, retaining inner folds and Running now; otherwise open minimal busy/waiting
paths and the sections drawing them. The phone steps by tap count; desktop reads what is open.
Global **⋯** holds **⟳ Refresh** and **📇 Cards**; there is no global expand-all.
Each program keeps **◉** exposed: close everything, then open only the paths to busy or waiting sessions.
Its right-side **⋯** holds **⊟ Collapse everything**, **⊞ Expand everything**, **auto**, its durable program
**☆/★**, **📌**, **🔖 Bookmark / Remove bookmark**, the one-line heading toggle, **📇** where a card exists, and the seal
items: **🔒 Seal** (recorded `stopped`), **✓ Seal and accept** (`completed`, only when its card says done with nothing
owed), **🔒 Seal again** for a reopened program, or **🔓 Unseal** for a sealed one (*Sealing from the Manager App*,
under Cards below), and **☑ Select**. The same menus work on desktop
and phone; phone targets are at least 44 px high.
**☑ Selecting several programs** (live list, desktop and phone Programs alike; also hosted by the shared Running list below): global **⋯ → ☑ Select programs**, or a
program's **⋯ → ☑ Select** (it starts ticked). Each program head then draws a tick box, and each program section's
heading (Favorite programs, 📌 Pinned, Running now, Full and Quick programs, a seal filter) offers **Select all N shown**
for the program rows it draws, not its stubs. Ticks are program cores, so a repaint, a program moving section or a fold
keeps them. One bar above the list says **N selected** (and how many are not shown here) and holds **Actions ▾**, **Select
none** and **Done** (which clears the ticks). Each action says how many of the selection it changes, and acts through
the single items' own paths: **☆ Unstar** (the cards' Clear of exactly the starred ones; **Undo** in the bar puts every
star back whole), **★ Star**, **📌 Pin** and **📌 Unpin** (a mixed selection offers both, e.g. *Pin 5 of 8* and *Unpin 3 of 8*;
one marks write each), **🔒 Seal** (`stopped`) and **✓ Seal and accept** (`completed`, only where the row's ⋯ offers it), each
one batch on the seal queue, followed in the bar (*Queued N*, *Sealing X of N* with Cancel, *Sealed X of N* with refusals
on their own rows). No confirmation; the ticks stay for the next action; a seal's Undo is each row's ⋯ → 🔓 Unseal. Choices close the menu; Escape or a tap outside dismisses
it, arrow keys move between its actions, and background list replacement waits while it is open,
including a hover exit when a menu near the list's bottom fits upward over its own button.
**⊟** closes every expander and quiet bar; reopening shows only the first level. **⊞** opens every descendant
and bar without a cap or confirmation, paging native lists through the existing detail queue. In-page choices
remain exact beyond the unchanged 1,000-key remembered-preference store.
**auto** is off by default, remembered per program and lit yellow while on. Turning it on is one ◉;
subsequent activity changes alone open new busy/waiting paths, close paths whose last work went quiet and
refold quiet runs. Auto pauses off screen and takes a new baseline on load/return, so it cannot undo
a fresh collapse or a quick flip; its remembered per-program choice stays on. Hand folds/⊞ stand until their own next activity change. Nothing auto-closes under the
pointer or over the selected conversation; loading/stale/failed activity moves nothing.
At every tree level, two or more consecutive quiet children fold into one bright bar: **▸ Conductors
-001 – -025** (blocks of 25) or **▸ 6 inactive quick workers** (*agents* for a mix). A closed bar (▸) is a framed
button; an open one (▾) drops its frame and fill and turns a plain light header colour, so a run already open never
looks like something to tap open (a tap still folds it). Bars sit one level
out from their rows, 4px left of the parent name. Active paths, selected/pointer-held rows, rows holding a session
note and explicit ⊞ roots stay between them; open bars remain available to close. A row with children shows the muted-yellow
**▸ children/descendants** (`3/41`) tight after its name, inline rather than right-aligned (wrapping as ordinary text on the phone), display only and left out of Copy. Section headings still toggle their
group; **active only** keeps busy/waiting entries minimally open through its page-only overlay, leaving saved
folds untouched. Section choices survive reloads. **OpenCode
sessions** of a program (Conductors, seats, helpers, and the subagent children under them) join the
same tree, and freestanding ones the quick-worker forest, with an **OpenCode** flag (Claude rows in a tree say **Claude Code**), a busy spinner,
outcome, model and cost. On the desktop, its **▤** icon opens its **whole conversation** in the same
viewer as a Claude session, at its newest rows, Following: prompts, reasoning, each tool call with its
preview and In/Out sizes, prose and end-of-turn receipts (outcome, the turn's cost, the last step's
tokens including reasoning); empty or encrypted reasoning is one quiet line, and unusual rows
(synthetic, system, skill, shell, an unknown type) are labelled, never hidden. Text and reasoning
follow per stored block (no token streaming) and tool states live, about every second while busy and
every 3 s idle. **Running tools** above the history on desktop and phone lists every current open call,
even an earlier parallel call above the reading window while the last sibling has finished. Each has its
preview and a live `12s so far` timer. Tool rows also tick in place once a second; completion freezes their
stored duration. The strip and busy banner also read the fast activity snapshot independently, so a slow
or failed history-index read cannot hide current tools on either page. Failed/stale/idle activity evidence
stops the running claim. This is a display clock, not telemetry.
On desktop, ⤒ First loads only the missing pages above the current run and keeps the pages already loaded below it. This conversation is view only: never a
Send, Refine or control target, and a tool click uses the shared inspector. A `subagent` call's **Open
child conversation** link opens that child the same way, listed or not. The conversation's header
shows OpenCode, its title (else the bare id), the `ses_…` id with copy and **Open in CodeNomad**. The
row's **💬** chip alone opens a **glance** under the row — busy/idle, outcome, model,
cost, its last five text messages (each clipped), then its **tool call**, and its `ses_…` id with a copy button — and never
selects, browses or targets anything in the conversation view. On the phone's Programs page a row tap
is still the glance and no conversation opens there. **Claude rows have the same glance** (their 💬 sits beside
the row's ✎ and ⧉; on the phone a Claude row with nothing under it also opens it with a tap on the row): the same five newest text
messages by the same rule (`opencode_programs.glance_messages`, over what the conversation view calls a record's prose:
human prompts and assistant text, never tool results, reminders, meta or subagent records), the row's busy/idle,
model and newest record, its UUID with copy, and on the phone **Read conversation ›**. The server reads only the
transcript's **tail** (`claude_glance.ClaudeGlance`, `/api/claude/glance`): the last MiB first, earlier MiBs only while
too few messages were found (at most 8 MiB and 1.5 s), then only what the file grew by (its identity, offset and a
witness of the bytes before it); never the history reader's lock and never the inventory's history walk, so a glance
cannot slow the list. An OpenCode glance shows **all current running calls**, using the fast activity
observation when available; once none are open it shows the latest call. The **tool call** on Claude is its running call if one is running, else its
latest (the newest step's call still without a result, else its last call): its name, the conversation tool row's
own compact preview (`opcToolPreview`) and its time as the row says it (`opcToolReading.callDuration`): the total for
a finished call, `… so far` for one running now (no result yet while the session is busy), `no result yet` when the
session is not busy. A glance is read when it opens and again every 5 s while it stays open (at most eight open
glances, one read at a time, the list redrawn only when what a glance shows changed); a closed glance is never read,
and no glance is ever part of the inventory, activity or telemetry reads. The glance's (and the header's) **Open in CodeNomad** (round 8) shows that session in the CodeNomad page
beside the pane: the pane server holds one request (`codenomad_focus.FocusRequests`), and our Chrome
extension (`session-focus.js`, 0.1.13) on the page whose workspace tab holds the session's folder
claims it, clicks that tab and the session's row, and reports back. The button reads pending →
"✓ shown in CodeNomad" or "✗ ‹what was missing›". With no tab for that folder it says "Open the
CodeNomad tab for ‹folder›", and the request waits up to a minute, completing by itself once the tab
is open. With no CodeNomad page answering, it says so. OpenCode uses the same whole-unit universe as Claude;
Everything live lists every nonparked session without an age or row cap. OpenCode is read by the pane server (below), beside the
Claude list and never in front of it: OpenCode down or slow leaves the Claude rows as they are,
with an "OpenCode unavailable" line in the program sections and Quick workers and helpers (and earlier OpenCode rows marked "last known").
An ended Manager identifies and links the newest ready Manager in the same workspace, and a
sleeping one says nothing is lost: Send reconnects it. Selecting a live or initializing Manager targets only the integrated panel's actual parent;
history/subagent browsing and Inspect never retarget it. **Use as Send / Refine target** addresses only the integrated panel's
actual same-origin parent editor: a Manager choice calls the editor's `opcTargetIntent` in the
click's own task, which records the choice, retires the previous Manager for new Sends at once and
grants no authority. The frame's `target` goes on the first direct parent `presence`, and the
editor posts one start-up `presence`; there is no 1.5 s discovery wait. With no bridge the presence
alone delivers the target. A Send while a choice is pending waits for that choice's validation and
goes there, keeping its words with the existing status if it fails. BroadcastChannel discovers
other pane tabs but never carries target authority; multiple answers produce
**another pane tab is open; target applied here only** only when another tab actually answers.
Otherwise the plain confirmation is **Ready: sending to …**. A standalone `/sessions`
view explicitly refuses targeting. Absent parent says not applied; timeout
withholds an applied claim. Manual target actions do not retry automatically; automatic live-row
selection retries only validation of that same deliberate choice, neutrally, never Send/control.
While connecting, the old destination cannot receive a hotkey Send. Paging: complete host rows open at
the tail; native history and the replay fallback start chronologically. On desktop, later pages continue their cursor,
and earlier pages use a checkpoint or an epoch-qualified position to prepend above a stable reading point.
First, Latest and Show extend the loaded run at its ends; none reopens the same conversation to reach an unloaded row.
A unique append while scrolled up retains the viewport. A
unique append may update earlier tool status/counts through reader-owned
`summaryUpdates` metadata only — no body/snapshot fetch to update a bar.

Viewport limits: 16 MiB view accounting with no row limit (a runaway stop; a whole conversation stays loaded),
256 page checkpoints, pages ≤8 MiB/100 events, 12 s read deadline, no overlapping reads, 3–15 s transient backoff.
The shared conversation model accounts for twice the UTF-8 row JSON, including any held previous payload.
Fixtures inject limits at the model factory rather than rewriting production source.
When host health advertises `raw_frames`, page bodies, changed/late-label rows, child activity,
Refine context and selected tool snapshots prefetch whole raw frames in byte-bounded batches
(≤4 MiB per host call, with continuations until every requested frame is considered). The same
renderer/parser and exact raw hash witnesses still read every body; nothing is cropped and whole
Refine context is unchanged. Bytes live only for this reader operation. An older host is never sent
the verb; a refusal, skipped large frame or incomplete hint uses the existing paged per-frame `raw`
path, so the pane works before the host's next guarded restart too.
A transport read deadline returns 502 `read-failure` (*the App did not answer in 12 s*,
with the host's answer time when already observed):
it publishes nothing, discards no stored row set and never starts replay from event zero. Last-good
history stays on screen with the quiet catching-up line; the next poll tries stored rows again.
Only a genuine rows availability/integrity failure keeps the one replay retry with a renewed
observer budget. A completed answer is returned even if the App finished it after that budget;
there is no after-the-fact deadline discard, including after the replay retry.
Neither path changes native execution or Refine's frozen-prose checks.
The browser's own abort names the App too, never a host outage. An explicit host gap keeps the last
list with *Claude host not answering since HH:MM:SS (a restart takes about 10 s)* and its list-as-of
time; a network or App error alone does not claim the host is down. A departed card reader is not a
broken card store. New Manager shows *Loading OpenCode models…* while the catalog is pending and
the actual request error on failure, with no added timeout.
Every new App log line, including printed diagnostics and traceback continuations, carries a local
ISO timestamp and UTC offset at the existing startup log pipe. Each Claude list request writes one
`claude list` line with its route, rows, `host_ms`, `app_ms`, `waited_ms`, outcome and `client_gone`.
`host_ms` measures observed host IPC calls, including transport and response decoding, not host CPU;
`waited_ms` is the Programs projection's history-lock wait, and `app_ms` is the remaining request time.
Manager lists take no history-lock wait. Existing log retention and restart policy are unchanged.
History has its own lane, separate from Manager Send, state, selection and controls. Each operation
owns its observer deadline and row/frame staging; the host transport receives a per-call budget,
never shared mutable deadline state. Shared handle/index maps use only short sections, never IPC.
Inventory and target metadata hold neither lane across host calls. Identical in-flight events pages
share one host read sequence, with a separate answer for each caller (no answer cache or expiry).
OpenCode and History event reads share that same coalescer: one whole-source OpenCode acquisition
per logical traversal (same reader, session, epoch and revision), reused for that traversal's
continuation pages until the traversal ends, the binding changes, the epoch or revision changes,
the cache evicts the index or the pane restarts. A queued viewer whose client has disconnected
is skipped before its Claude history, OpenCode or History-archive work starts; no native
Send or control is ever cancelled to retire a viewer. A star, a note-context read or a Show locate is a command,
not a viewer: its item pages and a Claude call's snapshot still run after its page has gone.
The sidebar has no inventory page or row cap; its existing 12-program/30-entry DOM pages bound what is drawn.
Whole far-edge events are evicted; earlier history stays reachable by checkpoint
reload or an explicit forward traversal. Branch/FileEpoch/stale/unsupported
boundaries are visible and require Reload/reselect, never spliced offsets.

Endpoints (fixed listener-port loopback or configured Tailscale Serve same-origin policy; strict query/method
handling; no cross-origin OPTIONS grant; no-store). Every pane `/api/` JSON answer of 1 KB or more goes gzipped
to a request that accepts gzip (`Handler._send`; the same bytes once decoded, about 7× smaller for the lists);
the conversation event pages (`/events`), other types and the `/oc/` relay stay uncompressed:

- `GET /api/claude/sessions` — `cursor`, `storeRef`, `workspace`, optional `native=0` (host only),
  `details=0` (no host transcript ledger), `live=1` (nonterminal host records only, before paging),
  `view=week|month|all` (default `week`; settings windows 7/30 days, or no rule).
  `role=Manager` and `live=1` ignore the view. Cursors bind it; `hasMore`/`nextCursor`
  reaches every member with no first-N cutoff. Week/month read the host window separately
  from exact-id/program selectors, never `all`. `listWindowDays` is the view's days or null.
  Rows carry display-only
  `displayRole`/`roleSource`, `managerSession`, `hostTwin`, a chosen name's `nameSource` and, where one is
  recorded, a host row's `launchRow` (`{code, label, source}`, the role line).
  Program rows also carry `lineage` (program core, kind, `conductorN`, `conductorId`, `parentSeat`,
  `seatRole`, quick/fresh/quickProgram, `entryAction`, `managerSession`, label title); a freestanding quick
  worker or helper carries the same `lineage` without `program`. Rows here and from
  `/api/claude/subagents` carry display-only `turnFacts` (`status`, `records`, first-use `models`/`levels`,
  `modelsComplete`, `levelsComplete`; `firstAt`/`lastAt` epoch seconds of its own first and last turn
  record, `lastAt` only once read to its end; absent when unknown).
- `GET /api/claude/turns` — one canonical `uuid`, optional `cwd` lookup hint (same contained
  transcript roots as the glance); the visible host row's `turnFacts`, or null when none is recorded.
  This cosmetic read never confers conversation, Send or control authority.
- `GET /api/opencode/programs` — only optional `view=week|month|all` and `role=Manager`; **no query means all**.
  A row with a recorded launch row carries the additive `launchRow` (as on the Claude list).
  `role=Manager` answers the same payload with only its Manager rows (a few KB, not the multi-megabyte list):
  the phone's Manager chip picker (every few seconds on Chat) and the desktop's Manager-family read use it, and
  read the whole list only when a pane server from before it answers 400. OpenCode's session list and busy map read server-side
  (Basic auth stays in the server), cached 8 s, returned as tree rows (`opencode_programs.program_rows`):
  whole program sessions with their `program`, freestanding sessions and children without one,
  and display-only `socket` where stamped. No age filter or row cap remains in `program_rows`;
  the unpaged inventory response has no conversation-page byte ceiling either.
  Incremental reads stop at a page containing an unchanged `time.updated`; a full uncapped
  enumeration every `universe_idle_scan_minutes` (10 by default) catches deletions and old members.
  Universe activity is `max(time.updated, time.idle)` in ms; existing display-row clocks stay seconds.
  Past 8 s the last answer is served at once while one background
  refresh (up to 120 s) runs; `observedAt` stays the original busy-read timestamp, never the cache's
  delivery time, so stale running state cannot look current. Only the very first read waits
  (10 s): it publishes the first source page and catches up old members in the background.
  Neither backend waits on the other's cold read. OpenCode down answers `status:"unavailable"` with the reason.
- `GET /api/opencode/activity` — no query; independent fast `active` session IDs, source `observedAt`
  (epoch seconds), and each active session's `runningCalls` plus `toolStatus`. `sessions` also includes
  idle shell owners with `runningShells` (`id`, `status`, full `command`, start `time` in seconds) and
  `shellObservedAt`. `shellLocations` reports each currently loaded directory's separate observation clock/status;
  a failed directory is unavailable, not a verified empty shell list. No shell outputs or PIDs travel.
  One-second cache, single
  refresh in flight; cached replies disclose `refreshing`/`stale`, never reset the observation clock.
  An active-map failure is unavailable, not an empty/idle map; a tool-detail failure keeps busy known
  and labels the details unavailable. Details read newest message pages, paging past notifications to
  the latest assistant/idle boundary, eight reads in parallel within one nine-second observer deadline.
  The location shell-list reads share those same slots and deadline, not the history/detail queue.
  Full shell commands reach the wait recogniser (not cropped preview strings); no tool output does.
  This read never waits for the full inventory. It neither controls a session nor changes telemetry.
- `GET /api/opencode/glance` — exactly one `id=ses_…`; one session's status, outcome, model, cost,
  its last five text messages (text parts only, 1200 characters each) and `call` (its running or latest
  tool call: `name`, `status`, `previewData`, `time`, `resultTime`, `open`, as its conversation row has them;
  `null` when none), plus `runningCalls`/`toolStatus`, all from one page of its newest 24 messages; never a write. Rows and
  glances carry the session's `directory` (OpenCode's `location.directory`).
- `GET /api/claude/glance` — exactly one `uuid` (a Claude session UUID) and optionally one absolute `cwd`
  (only a hint for finding the transcript); the same glance for a Claude session: `messages`, `call`,
  `model`, `lastAt` (its newest record), `partial` (fewer messages than a glance shows, and the read did not
  reach the transcript's start) and `read` (mode `tail` / `growth` / `unchanged`, bytes, ms), from the
  transcript's tail only (bounded, incremental, display only); no transcript yet answers `status:"unavailable"`.
- `GET /api/opencode/turns` — exactly one `id=ses_…`; the session's `firstAt` (its oldest own user/assistant/
  synthetic message's `created`) and `lastAt` (its newest such message's latest stamp), idle and switch markers
  skipped. A fork's own launch message starts its span; otherwise a labelled fork starts at its first turn at/after
  creation (creation itself while only the copied prefix is on the oldest page). A copied-only tail has no own
  `lastAt` yet; missing fork provenance keeps the legacy times. `null` when unknown; cached 8 s;
  OpenCode down answers `status:"unavailable"`.
- `GET /api/opencode/events` — `id=ses_…`, optional `fileEpoch`, and either a server `cursor` (needs the
  epoch) or `fromSeq` (a position; `0` is the first row); neither reads the newest ≤100 rows. Schema-1
  pages of whole rows (≤100 events, 8 MiB) with `busy`, `observedAt`, `runningCalls` and `sessionInfo`; the
  current-tool summary is independent of the requested history window. A larger page or session is a
  visible 413 (`response-limit` / `session-limit`), an oversized row a placeholder at its own position
  that keeps every available identity and boundary fact (uuid, kind, scope, time, model, its calls'
  identity and ☆, receipt, `textBytes`) and drops only the bodies (`conversation_rows.limit_row`,
  the one substitution every reader shares).
  The epoch is index-local: after a pane-server restart or cache eviction an old epoch answers 409
  `stale-epoch` and the viewer re-reads the same `ses_…` by position (rows that no longer match reload that
  conversation's tail with a notice); 502 `read-failure` retries with the usual backoff.
  One logical traversal acquires the message source once and reuses those indexed rows for its
  continuation pages. A forward or delta continuation still re-checks the tail. A middle edit outside
  that tail is seen at the next acquisition, not by a per-page whole-source rescan. Identical in-flight
  event reads share one acquisition; a queued viewer that has already disconnected gets no answer.
- `POST /api/opencode/inspect` — same-origin JSON naming exactly one viewer call (`id`, `messageId`,
  `partIndex`, `callRef`, `fileEpoch`, selector, sequence); the server checks that part against its own read
  and admits it to the shared `/api/tool-selection` mailbox (below); never Send or control.
- `POST /api/focus-request` — same-origin JSON only: `sessionId` (`ses_…`), absolute `directory`,
  optional `title`/`parentId`, a fresh `nonce`; replaces any earlier request (`superseded`).
  `GET /api/focus-request` returns it (`pending` → `claimed` → `done`/`failed`; `expired` after 60 s
  unclaimed or 25 s claimed but silent; `missingTab`, `noPage`). The CodeNomad page polls the same GET
  with `?watcherId=` (exact CodeNomad origin; CORS to that origin only) and posts text/plain
  `/api/focus-request/claim` (nonce + watcherId compare-and-claim; a hidden page waits 1.5 s for a
  visible one) and `/api/focus-request/report` (`done`/`failed` from the claimer only; `no-tab` from any
  page, without claiming). Memory only, 8 KiB bodies, no preflight; no prompt, model or OpenCode call.
- `POST /api/claude/rename` — exactly `schemaVersion` 1, `backend:"claude"`, canonical `uuid`,
  `name` (≤80 printable characters; empty forgets the chosen name); same-origin JSON; writes the
  display-only name store, never identity, Send or a process.
- `GET /api/pins` — `{schemaVersion:1,pins:{key:{pinned_at:<epoch seconds>,…}}}` from the one
  `SessionPins` store (the Library's `app-marks/session-pins.json`); a missing file displays empty. `POST /api/pins` takes
  exactly `{schemaVersion:1,key,pinned:<Boolean>}` or `{schemaVersion:1,key,mark:"keep"|null}`, same-origin JSON under rename's origin rules,
  and returns the same envelope. Keys are `program:CORE` or `session:claude:cc-UUID`, its
  `/agent-ID` subagent, or `session:opencode:ses_…`. A malformed key is 400. Mark changes only an
  existing active star; a missing star is not created. Replies contain active stars only;
  program off/on restores the whole retained entry, session off deletes outright. No cap or expiry.
- `GET /api/showcase` — `{schemaVersion:1,showcase:{key:{pinned_at:<epoch seconds>}}}` from the
  independent `sidebar-showcase.json`. `POST /api/showcase` takes exactly
  `{schemaVersion:1,key,pinned:<Boolean>}` and returns the same envelope. Same canonical
  program/session keys and `/m` origin policy as stars, but never the ★ file or card API.
  No cap, expiry or confirmation. Missing file means empty; repeated pin keeps its timestamp.
- `GET /api/bookmarks` — `{schemaVersion:1,bookmarks:{"program:CORE":{pinned_at:<epoch seconds>}}}` from
  `Bookmarks` in the Library's `app-marks/program-bookmarks.json`, with its WSL lock. `POST /api/bookmarks`
  takes exactly `{schemaVersion:1,key,pinned:<Boolean>}`; only `program:CORE` keys are valid. Same `/m`
  origin policy as stars; no query, cap, expiry or confirmation. A repeat set keeps its timestamp; unset deletes
  outright. Both views use this one store, with no Cards, live-universe or trim effect and no liveness pruning.
- `GET /api/session-notes` — `{schemaVersion:1,notes:{"session:KEY":{pinned_at:<epoch seconds>,note:<text>}}}` from
  `SessionNotes` in the Library's `app-marks/session-notes.json`, with its WSL lock. `POST /api/session-notes` takes
  `{schemaVersion:1,key,note:<text>}` or the field-only note-save grammar below; only `session:` keys are valid; legacy notes are at most 16,000 characters, line breaks
  kept (CRLF stored as LF), outer whitespace trimmed. An edit keeps the first `pinned_at`; an empty note deletes the
  entry. Same `/m` origin policy as stars; no query or confirmation. No star, Cards, live-universe or trim effect and
  no liveness pruning.
- `GET /api/item-stars` — `{schemaVersion:1,revision,stars:{key:entry},retainedNotes:{key:note}}`, the active ☆ item
  favorites (single messages and tool calls), plus the notes of unstarred (retained) entries, from
  `item-favorites/index.json` in the Manager Library (settings `library_dir`; the
  lock file stays in WSL `lock_dir`). `?rev=R` answers `{unchanged:true}` while the index is the same;
  `?key=K` answers one star's `entry` and its saved `body`. An entry holds `pinned_at`, `kind` (message|call),
  `session`, `role`, `tool`, `status`, `time`, a 200-character `excerpt`, `availability`
  (full|partial|preview|oversize) and, beside it, `completeness` (`full`, `preview`, or `{status:partial, reason}`), `seq`, `backend`, the display `label` (title, role, program, managerSession),
  `body` `{file,sha256,bytes}` and an optional `note`. `POST` takes exactly `{schemaVersion:1,key,ref,starred:true}`
  (optional `label`): the server reads the item again by its permanent key (`item_reader.py`). The stamped `ref` is only where to look first; an expired ref is found again in the live conversation, then in 📦 History, before any failure. A key no reader holds is 409 `changed`, never a neighbour. The save is the whole span, or labelled partial (with a reason) or preview — never `full` for a bounded subset. The body is `bodies/<sha256 of key>.json`, read back before the
  ACK, and the reply is the index; an already starred key keeps its first copy, a retained one is restored exactly.
  `{schemaVersion:1,key,starred:true}` with no `ref` (the ★ list's Star again) only restores a retained star (404
  `missing` for a key never saved; nothing is read). `{schemaVersion:1,key,starred:false}` moves the entry and body to
  `retained`; adding `note:""` to that unstar clears its note and `noted` in the same locked index publication, including
  when already retained. Its saved body, original star time and other metadata stay; this is one request, not two calls.
  `{schemaVersion:1,key,note}` or the field-only note-save grammar below sets the note of an active or a retained entry (legacy multi-line notes have CRLF stored as LF,
  outer whitespace trimmed, at most 16,000 characters; `""` clears; 404 `missing` for a key never starred; the entry's
  `noted` is stamped whenever the note's text changes and goes with it). Every index reply (GET and POST) carries `stars`,
  `retainedNotes` and, additively, `retainedNoted`: the retained entries that carry a note, whole index entries as
  `stars` holds them (the ★ list's 📝 group). `GET /api/item-stars/note-context?key=K[&historyMode=whole|budgeted]
  [&budgetBytes=5120–409600]` (default whole, 50 KiB) is the Edit Note window's Refine context, read-only (`note_context.py`)
  and read afresh for every job — no window and no Reply keeps a copy, so a conversation that has grown, or one that
  once answered unavailable, is read again:
  the item from its saved copy (`item`, cut head and tail), its OWN conversation before it (`history`,
  `historyBoundaries`: Refine's `[USER]`/`[ASSISTANT]` prose, whole or 80% of the budget) and a little after it (`after`:
  20% of the budget, at most 10 KiB), read through the star readers, the live copy first, else 📦 History
  (`conversation`); a conversation that cannot be read answers 200 with the item alone and `unavailable` saying why; 404 for
  a key never saved. With `ref`, a turn never starred is read fresh by key (an expired ref is relocated the same way) and nothing is stored. With `key=session:<session key>` (a session's note, starred, noted or neither) the same route answers
  that session's WHOLE conversation as `history` (`kind:'session'`, no item, nothing after; Refine's own history choice and
  the whole budget, user and assistant prose only), read the same way, live first, else 📦 History (`note_context.session`).
  `GET /api/item-stars/resolve?key=K` answers where the item's conversation is now
  (`live`: an OpenCode session that still answers, or a Claude identity for the page's own list; `history`: its
  📦 archived copy; neither: only the saved copy remains). A Claude host's `forget` tombstone is not live, even
  before History records `prunedAt`. With `reader=` (JSON `{backend,address}`, where `address` is
  `[sessionRef,scopeRef]` for Claude, `[id]` for OpenCode or `[key]` for History), the same route scans that exact reader from the first page through
  every continuation by stamped key and returns `available`, its own `seq`, `fileEpoch` and `complete`.
  A null `seq` after a complete scan means absent; an unavailable or incomplete reader is not proof of absence.
  The key-only reply's saved `seq` is evidence, never a destination coordinate. Same `/m` origin policy as stars; no cap, expiry,
  rate limit or confirmation. Keys come only from the readers: every events page stamps `star:{key,ref}` on each
  settled prose row and each call with final input (`item_keys.py`); see ☆ Starred items below.
- `GET|POST /api/marks/<kind>` — the marks layer's one route: every kind `marks.py` declares (`KINDS`) is served here
  under the same `/m` origin policy and envelopes as stars, so a new mark is a declaration, not a route (unknown kind
  404 `missing`, 405 `method`, 413 `body-limit`, 502 `read-failure`). U1 serves **`round-reads`**, Dan's explicit
  read/unread per round (`round_reads.py`): `GET ?of=<any stamped item key of the conversation>[&rev=R]` answers
  `{schemaVersion:1,kind,session,since,revision,reads:{"<reply item key>":{read,at}}}` (`{…,revision,unchanged:true}`
  while R matches); `GET ?session=<session key>[&rev=R]` answers the same for a conversation not on screen (the Programs
  rows' unread counts, `marks.js` `peek`; exactly one of `of` and `session`); `POST {schemaVersion:1,session,set:{"<item key>":true|false|null}}` (1–2000 keys of that session,
  `null` removes the entry: Undo; body ≤ 512 KiB) answers the same reply. `?uncached=1` on any kind re-reads past a matching stamp, so a same-size restore is visible; a normal poll still sends only `rev`. One Library file per conversation,
  `app-marks/round-reads/<sha256 of session key>.json`, plus `since.json`, the baseline written once on first
  installation (a round whose reply is older counts as read); locks in WSL `lock_dir/round-reads/`. Baseline loss
  recovers existing last-good or readable preserved evidence, never a recreation-time baseline; genuinely unknown
  `since` stays `null` with the existing page default. Replies capture entries, baseline and revision together under
  the existing locks. An unreadable or unparseable shard answers a GET 502 (the page keeps its state); a write fails
  on unreadable bytes and requires a verified exact copy of malformed or wrong-root bytes before replacement.
  Copy failure is an I/O failure, not a saved write. Copies have unique `.unreadable-…` names and use the shared
  fsync/replace/read-back publication discipline. No cap, expiry or confirmation; never read by trimming, Cards or the universe.
  The second shape, **single-document kinds** (`marks.DocumentKind` over `mark_document.MarkDocument`; contract in the
  marks spec's §16): one permanent Library document per kind, `GET [?rev=R]` answering
  `{schemaVersion:1,kind,revision,entries:{"<entity key>":<value>}}` (or `unchanged`), `POST {schemaVersion:1,set:{"<entity
   key>":<value>|null}}` (1–100 keys; ordinary values replace their entries, `null` removes them) answering the same; keys from
  the one entity grammar (`marks.ENTITY`: `program:`, `session:`, `item:`, `view:<root key>`). The first is
  **`view-saved`**, View's saved views (`app-marks/view-saved.json`, lock `view-saved.json.lock`): `view:<root key>` →
   `{entries, cursor, note, device, saved, noted}`, with field-only note values also accepted; `whole:true` in a submitted value explicitly requests a whole Save again or Undo and is never stored. The trail is checked as Recent roots checks one, the note ≤ 16,000
  characters, `saved`/`noted` stamped by the server when the trail or the note changes (see *View history* below).
  **Item favorites** (`item-favorites`, over the one `ItemStars` store the `/api/item-stars` alias uses) are a kind on
  the same client: capture, restore-only Star again, unstar and the item note. A list read pairs the entries with the
  revision under both store locks. `GET /api/marks/item-favorites[?rev=R&after=K&limit=N]` keeps
  `{schemaVersion:1,kind:"item-favorites",revision:R,unchanged:true}` for a matching revision, without parsing
  or copying the index. First and changed full reads page at most 200 entry keys, with page-scoped
  `retainedNotes` and `retainedNoted` and `nextAfter` (the last key, or `null`). A changed revision restarts
  at the first current page; the client adopts only the complete single-revision document. Pages use
  `ItemStars`' existing cache and revision, never a second document cache; POST replies stay whole.
  A changed or uncached malformed index is 502, not an empty list. **Item tags** (`item-tags`,
  `marks.ItemTagsKind`: `app-marks/item-tags.json`, lock `item-tags.json.lock`) share one colour-tag vocabulary across
  chat items and saved views. Three key forms in that same single document: `tag:<id>` → `{name, color, created}` (the id
  opaque and permanent, `[a-z0-9]{4,24}`, so a rename or recolour is one entry; `name` at most 40 printable characters
  on one line; `color` one of red, orange, amber, green, teal, cyan, blue, purple, pink, gray) and `item:<item key>` →
  `{tags:[<id>…]}` (no tag-count cap), keyed by the reader's permanent item key; `view:<root key>` uses the marks layer's
  existing view grammar for that same assignment shape. Neither is a copy of the entity. Commands
  are partial and merge into the entry a fresh locked read yields, so two devices keep each other's changes: a tag takes
  `{name}` and/or `{color}`; an item or view `{add:[ids]}` and/or `{remove:[ids]}`, or `{tags:[ids]}` to set its list whole
  (an explicit whole-list restore). The tagging panel's bulk Undo uses inverse partial commands for the intended tag
  on the operation's attempted keys, preserving unrelated device edits. An item left with no tag has no entry; `null` removes an entry, and
  removing a tag takes its id off known item and view assignments in that same publication. An id no tag defines is ignored by readers, so
  a stale page cannot fail on another device's delete. The kind never reads or writes the item index, a star, a note
  saved copy or saved-view note/version. No migration of existing tag or item entries is needed, and an older chat-only
  page's partial writes retain view assignments on the updated server. **The marks that predate the layer are kinds on it too** (U2: `marks.LegacyKind`), each over its existing store with no
  change to its file, format or lock, answering the same envelope (revision = the legacy file's `mtime_ns-size`; an
  unreadable or unparseable file answers a GET 502 instead of reading as empty): **`stars`** (★, `SessionPins`,
  `session-pins.json`: `{}` stars and a program's retained entry comes back whole, `{mark:"keep"|null}` sets or clears Keep
  on an active star only, `null` unstars), **`showcase`** (📌, `{}` / `null`), **`bookmarks`** (🔖, `program:` keys only),
  **`session-notes`** (`session:` keys, `{note}`, the store stamping `noted` when the text changes; `{note:""}` or `null`
  removes it) and **`view-roots`** (Recent roots:
  every listed root's card keyed `view:<root key>`, most recently used first, beside `limit`, `limits` and `notedMax`;
  `?key=<root key>` adds that root's `opened` inner history; `set` notes (`{note}`) or removes (`null`) a root, and the
  list's own changes keep its op grammar, `{schemaVersion:1,op:visit|open|save|note|remove|limit|describe,…}`). Keys are
  checked by the kind's forms and the store's own key check, every value before anything is written; a `stars`,
  `showcase` or `bookmarks` set is then **one promised batch**: the store's batch callback
  (`SessionPins.apply_batch`, shared by all three stores) applies every per-key change and publishes **once** under its
  existing locks (a no-effect set on a damaged file answers 502 `read-failure`, as a GET does, and publishes nothing), and the reply carries an `operation` receipt — the operation's `id` (an optional `operationId` in the
  body, else a server name), the captured kind, `confirmed` or `uncertain`, and per key the `prior` entry and, when
  confirmed, the `result` entry (`null` an absent entry; an uncertain key carries no `result`: unknown is never spelled
  as absent). A failed publication answers 502 `unconfirmed` (the store could not confirm the save; nothing was half-applied) with the `uncertain` receipt — pre-batch priors, no invented result — and an honest fresh read when that read works, so today's client shows the save was not confirmed. Whether the document was replaced whole stays unknown; a fresh read that proves every key's result committed answers 200 `confirmed` instead. Repeating an
  `operationId` reconciles against what actually committed. `session-notes` and `view-roots` keep their own per-key
  locked replies (their note paths above). The Programs rows (desktop and phone, live and 📦 History) read and write ★, 📌, 🔖 and
  📝 only through these kinds (`sessions.js` `adoptMarks`, one cadence for all four), and View its Recent roots. The routes
  above (`/api/pins`, `/api/showcase`, `/api/bookmarks`, `/api/session-notes`, `/api/view/roots`) still answer exactly as
   before, as aliases: a page not yet reloaded still uses them, and `oc.sh human` writes Recent roots' visits.
  Note saves accept `{base?,text,operationId?,retry?}` beside the existing alias key/schema fields, as a marks `set` value,
  or beside Recent roots' `op:'note',key`. They answer `outcome` (`applied`, `merged` or `keptBoth`), `current`, optional
  `keptVersionId` and a locked `snapshotRevision`, plus the existing envelope (multi-key sets carry per-key `noteSaves`).
  Modern `text`/`base` strings are exact, with the existing 16,000-character current-note allowance; legacy `{note}` keeps
  its normalization (item/session CRLF/CR to LF and outer trim; Recent roots outer trim; saved views exact). Equality
  writes nothing; an unchanged base applies directly. Otherwise an explicit retry keeps current, while an ordinary
  divergent or missing-base save preserves displaced words before applying incoming or an unambiguous non-overlap line
  merge. Overlap, ambiguous alignment, delete versus edit or a merge over the allowance keeps exact versions separately.
  Recovery uses `app-marks/recovery/<kind>/<sha256(entityKey)>/<percent-encoded operationId>.json` under the existing store
  lock (`kind`: `item`, `session`, `view-saved`, `view-roots`); missing IDs are server-allocated. It contains exact submitted,
  displaced and base evidence, never cropped or expired, and never authorizes replay. Publication/read-back failure is
  reported, even if canonical replacement may have happened. `GET ?key=K&versions=1` on these same aliases or note kinds
  reads exact distinct versions and `evidence` on demand, with `versionCount` and `snapshotRevision`; no polling or extra
  per-entry request. K is the existing item/session key, a `view:` entity key for saved views, or the native Recent-root key.
  Distinct current/submitted/displaced/base strings count once each. The shared Edit Note window's versions browser is deferred;
  it keeps the original base and retained operation id in the core instead. Desktop Recent-root notes and a View page with no
  shared editor retain their inline versions list, Use this version and Keep both joined. Those ordinary saves omit base,
  so the prior current stays as displaced evidence and a distinct unsent buffer stays for the next Save. A failed versions
  read does not block Save. A join over 16,000 characters stays whole on screen and is not stored as the current note.
- `GET /api/program-cards[?rev=R&after=CORE&limit=N]` — one immutable builder publication,
  schema 1, `revision`, epoch-seconds `as_of`, and `groups` in order
  `needs_you`, `running`, `paused`, `forgettable`, `unjudged`, each with the page's favorites' local Purpose,
  Progress, Result, Reports, Owed, title, group/reason, live/sealed/mark, card/root and `from_workflowy_at`.
  `card_cores` names the page's available local cards (starred or not), so only those headings show 📇.
  The same page carries `reports:{CORE:[items]}` for its loaded local cards; the complete walk includes unstarred
  and History programs. This reuses the builder's card read rather than fetching their cards separately. Each program's `reports`
  part retains `{items,at,by}` from the shared card projection; the App never parses the note.
  `GET /api/program-cards?core=CORE` returns one `program`, including `starred`, even when not a
  favorite, from that same publication. `&fresh=1` requests the bounded single-card heal, refreshes
  the same builder after a successful heal and adds `fresh_status` (`checked`
  or `unavailable`); failure keeps the last local card. A matching `rev` without `after` answers only
  `{schemaVersion:1,revision:R,unchanged:true}`. Full reads default to at most 100 cores per page,
  including each core's reports, pauses and seals; `nextAfter` is the last core or `null` at the end.
  A changed revision restarts at the first current page. The browser sends its held revision and
  adopts only a complete single-revision walk. One `program-cards-builder` thread joins local
  evidence and rebuilds changed cores; no request performs that join. Same `/m` origin policy, including
  loopback callers without Origin; no CORS preflight.
- `GET /api/program-shape?program=CORE` — one program's shape for a pinned Running card (engine unit 2 §25 MA): Meta's
  `program(p, shape=True).shape` (lines → legs, Conductor tenures, support, markers, `shape_version`), read-only from Meta's
  index (`program_shape.py`); 400 a bad core, 404 no such program, 413 past 1 MiB (never cropped), 503 Meta unreadable.
  Same origin, GET only, no CORS preflight; asked when a card is pinned and again only when that program's listed facts
  change while it stays pinned (one at a time), never polled.
- `GET /api/program-cards/progress?cores=A,B,…` — the Running strip's progress lines and report items, from local cards
  only: `{schemaVersion:1, as_of, progress:{CORE:{text,at,by}}, reports:{CORE:[items]}}`; each map omits a missing part. A core with no card or no progress is
  absent, an empty `cores` is an empty map. At most 64 cores, an optional `[ap:]` prefix; a bad core or any
  other query key is 400, a non-GET 405, under the same `/m` policy.
- `POST /api/program-cards/clear` — `{schemaVersion:1,group:"forgettable"}` or
  `{schemaVersion:1,cores:[…]}` unstars through `SessionPins.remove_many`, never seals. Returns
  `cleared:[{core,pinned_at,…original pin fields}]` and active `pins`, retaining whole program
  entries in the same store so ordinary ★ on also restores them. The browser sends the exact
  rendered `cores`, not the group selector. `POST /api/program-cards/restore` takes
  `{schemaVersion:1,cleared:[…]}` and returns `restored` plus `pins`, restoring original fields
  only where no star is currently active (never clobbering newer active edits), and removing
  the restored retained copies. Both use the same-origin JSON policy, and both take an optional
  `operationId` (echoed in the reply, else a server name): repeating a clear after a lost reply answers
  `reconciled` — the whole retained entries of requested cores an earlier clear or unstar had already made
  inactive — beside an empty `cleared`, so Undo keeps its exact entries either way (the page pushes `cleared` and
  `reconciled` together; restoring `reconciled` entries is the same exact Undo).
- `GET /api/program-cards` also carries the page's `seals`: `{sealed: {CORE: {sealed_at, seal, via, outcome}}, reopened: [CORE…],
  queue, scan_as_of}`, from the Library seal index and the seal queue, never Workflowy, on the same revision as its cards.
  `GET /api/program-seal` answers
  the same block plus `scan` (the last status scan: every unsealed program's status word, 🗄️ `archived`, `accepts`,
  `session_stars`, and the hourly `seal_notes` check). `POST /api/program-seal` (same-origin JSON, schema 1) takes
  `{action:"seal", via:"app:phone"|"app:desktop", items:[{core, outcome:"auto"|"completed"|"stopped", clear_star}],
  batch?}`, `{action:"unseal", via, cores}` (a seal of that core still queued is cancelled instead),
  `{action:"cancel", ids | batch}` (entries not yet started), `{action:"resume"}` and `{action:"dismiss", ids}`, and
  answers the `seals` block. The route never runs the seal script itself: one `SealQueue` worker (`seal_queue.py`)
  does, one `oc.sh seal … --via app:… --json` child at a time, two seconds apart, each with a 10-minute
  process-group deadline. On Linux, seal and status-scan children die with the pane thread that
  started them; a deadline or abandoned read kills and reaps only that child's process group.
  The queue lives in the Library (`app-marks/seal-queue.json`, lock
  `seal-queue.json.lock` under `lock_dir`) and survives a restart: an entry that was running is looked at again ten
  minutes later (the script looks before it writes). An `account` refusal pauses everything until Resume and nothing
  is re-sent; two deadlines, or two unwritable-seals-Dock refusals, in a row pause too; an `uncertain` reply runs
  again after ten minutes; every other refusal stays on its row. A Seal all leaves the History copy to the daily
  sweep (`--no-archive`). `SealScan` runs `oc.sh seal --unsealed --json --root-cache PATH` (nice 19) a minute
  after start and every 30 minutes, independently of `universe_idle_scan_minutes`, with a five-minute
  process-group deadline and `--seal-notes` hourly, keeping the last answer when one fails. It passes the last
  `--changed-since MARK` between full scans at start and every 24 hours. The child alone reads and replaces
  `$XDG_STATE_HOME/opencode-companion/pane/seal-roots.json` (the usual `~/.local/state` when unset):
  `{CORE: {version, root, read_at}}`. Only unchanged Workflowy root reads are reused; cards, seal lines, session
  stars and every status judgment are refreshed each scan. Missing cache entries and unindexed programs are read;
  an unreadable root file or Program Core makes the whole scan full. The pane retains MARK, never the root file's
  contents. The child's JSON returns the next MARK under `changed_since` (URL-safe base64 of the JSON
  `{CORE: version}` map, or `null` without readable Program Core); an unreadable MARK also scans fully.
  Without the new flags, CLI callers keep the existing listing output and exit codes.
- **Release uses that same queue and route**, not a release store or another poll. In Programs and the shared Running
  strip (desktop and phone), an unsealed program's ⋯ offers **📤 Release** beside Seal; the selection bar's
  **Actions ▾** offers it for the same eligible programs. A half-written seal that offers Finish, a sealed program,
  an already-queued program and 📦 History offer no Release. It records Dan's word, with the device and reason
  `pressed Release in the Manager App`: for full programs, already-frozen finished pages may leave at the daily archive
  after the two-day grace; unfinished and pinned pages stay, and later work cancels the release. The shared tooltip
  explains that Release moves no quick-program pages at the daily archive: those programs leave whole when sealed,
  and Keep, not Release, prevents their automatic seal. A manual archive cut can still use a quick program's release. POST uses
  `{action:"release"|"release_revoke", via, items:[{core}], batch?}`. The worker runs `oc.sh release … --by Dan --via
  app:… --reason … --json` (`--revoke` for Undo) with the seal script's reply contract. **Revoke release** uses only
  the last successful Release receipt retained in this queue, not a fresh claim that the release is still in force.
  The CLI remains the Undo for releases made elsewhere or whose receipts have aged out. Card buttons and the seal
  filters' Seal N buttons are unchanged.
- `GET /api/pane-quiet` (loopback, no query) — `{quiet, busy}`: mutation requests in flight here (Send,
  control, reconnect, launch, resolve, OpenCode prompt) and the page's leases. `POST /api/pane-activity` —
  same-origin JSON `{schemaVersion:1, id, kind, active}`: the editor holds a lease (180 s, renewed) while a
  Send, Refine, control, launch or incident resolve runs, so `start.sh restart` waits for it. Memory only.
- `POST /api/boom` — same-origin JSON, the U56-Boom-v1 body only (below, under *💥 Boom in View*); while one of its
  `oc.sh view --json` children runs, `/api/pane-quiet` says `/api/boom request in flight`, so `start.sh restart` waits for it.
- `GET /api/claude/subagents` — required opaque primary/child `sessionRef`, optional
  `cursor`; parent-scoped discovery independent of the main inventory's cursors.
  Eight child summaries/index refreshes and 1000 directory entries per page, up to
  eight resident directory continuations; stale/replayed cursors require Refresh.
  Browser paths, roots, titles and process control are never accepted.
- `GET /api/claude/events` — `sessionRef`+`scopeRef` plus optional `leafRef`,
  `fileEpoch`, `cursor` or `fromSeq` (a first page starting at that row position with fresh cursors; never
  with `cursor`, `leafRef` or `targetRef`; past the end an empty page), or `targetRef`+optional cursor (never mixed with session/scope); every event
  carries `seq`, its position in the scope's rows (host) or on the selected path (native), and every assistant
  event the display-only `model` and `effort` recorded for that message (null when not recorded);
  every event also carries the shared semantic record beside these legacy fields — `rowId` (its own
  native identity), `semanticKind` (`user | assistant | toolCarrier | receipt | task | meta | system |
  shell | unknown`) and `prose {availability, hasProse}` — built by the one owner `conversation_rows.py`
  for all four readers (History forwards a stored native turn id as `aliases`, never an invented id);
  host target reads may additionally pin `leafRef`+`fileEpoch` for frozen Refine context; explicit
  leaves, separate trace labels, chronological supported prose and bounded call
  summaries, with server/reader-owned `targetInfo`. Host pages also carry Boolean `rowsUnreadable`:
  only an explicit host `rows` status of `unreadable` sets it, and the existing raw fallback still reads
  the conversation; desktop and phone show its one quiet damaged-rows line beside any catching-up note.
- `GET /api/claude/target` — a host target's **authority without its history**: `targetRef`, or
  `sessionRef`+`scopeRef` (main only; the answer mints the live or archived target ref the fresh state
  proves). One exact host `state` read, never a page of rows: `status:"authority"` and a `targetInfo`
  with the same identity, role, capabilities, lifecycle and refs as a history read's, its `leafRef`,
  `fileEpoch`, `leafUuid` and `contextIdentity` null. A handle the host facade does not own answers 409
  `history-target`, and the editor validates that native target through `GET /api/claude/events` as before.
- `GET /api/claude/context` — `targetRef` plus required integer `targetRevision`,
  optional `historyMode=whole|budgeted` and `budgetBytes`. Refine explicitly requests
  `whole` by default: every eligible main-path prose turn, without a byte crop.
  Omitting `historyMode` retains the legacy `budgeted` API behaviour (5–400 KiB,
  default 50 KiB, newest-first selection with a UTF-8-safe oldest tail). Both modes
  preserve the same prose exclusions and return `historyMode` plus `historyBoundaries`:
  stable message IDs and cumulative UTF-16 end offsets in `text`, excluding the following separator.
- `GET /api/claude/artifact` — `artifactRef` plus originating `callRef`,
  `fileEpoch`; contained explicit saved view, never replacing recorded-stub
  Copy/count.
- `POST /api/claude/inspect` — exactly `schemaVersion` 1, `backend:"claude"`,
  `callRef`, `fileEpoch`, `selectorId`, positive `sequence`, `observedAt`; bounded
  same-origin JSON (32 KiB, no CORS), validated against the reader's original
  page/path/record/block/call/hash witness — never browser bodies or fake OpenCode
  IDs.

`/api/tool-selection` and `/api/tool-record` dispatch by source; the OpenCode
legacy schema/wire witnesses stay separate and intact. Native raw strings/counts
come only from the reader; display options never reserialize them.

Host pages use these same endpoints and opaque handles; labels are not routing
authority. Inventory/target metadata adds `source:"host"`, `role`, `executionId`
(`cc-<native-uuid>`), integer `generation`, role-bound `capabilities` (including
`reconnect`: a registered Manager whose Send may wake the conversation), `lifecycle`
(`live` / `sleeping` / `ended` / `pending`), and
`liveState` observations (`close_reason` is the host's durable reason, e.g. `collected`;
the Manager's **own turn** — `native_session_state` `running`/`requires_action` while
`primary_turn_open` is not false, an unknown required state, `native_queued_turns` or a Manager
(not subagent, `agent_id`) permission request — visibly blocks an ordinary Send just as the host's
gate does, with a plain-words reason. Native state stays `running` after the primary `result` while
background agents/tasks work; the host's `primary_turn_open` (primary `system/init` opens a turn, its
`result` closes it) tells them apart, so a background subagent never blocks Send).
Pages add resident-only `eventUpdates` for stable
partial→final replacements alongside legacy `summaryUpdates`, and bounded
incident evidence. Reconnect cursors are opaque server witnesses to the durable
host cursor; gap, generation or epoch boundaries refuse rather than splice.
The selected host call alone may refresh until explicit settlement; unmanaged
history still stops automatic inspection reads. Neither missing output nor a
successful result/exit proves task acceptance or an idle process.

History/live overlap is conservative: a complete supported native main path is
hidden as a mirror only when **every** conversation record matches a durable
UUID/scope/kind/exact lexical-content witness and a freshly verified prefix within
the reader's scan budget. Larger prefixes or unproved overlap remain explicitly
labeled **Native history boundary**, not another live target. Native-only prior
history is not guessed into the host's Refine context; select that history source
deliberately if needed. No text-only or provider-message-ID-only deduplication.

### 📦 History archive API (`/api/history/*`)

`history_archive.py` (`HistoryArchive`) reads the session archive (MasterSpec §3; written only by
`scripts/oc_history.py`) behind `server.py`'s `_history_route`: GET only (405), the same origin guard as
`/api/claude/*` (so the Tailscale Serve policy covers it), no cross-origin preflight (403). The archive path comes
from `oc_history_settings.load().archive_path` at every request; the file is opened read-only (`mode=ro`, one
connection behind one lock, one read transaction per answer) by the first `/api/history/*` request and never before.
An absent file is a 200 with `status: "empty"` and empty lists, checked again by the next request; a file that cannot
be read or lacks §3.3's tables is 503 `unavailable`. No live route ever reads it (the live Programs list asks
`trimmed` below through its own History request). Every answer carries
`schemaVersion: 1, backend: "history"`; times are epoch seconds (the archive stores milliseconds). Each parameter at
most once, non-empty, ≤ 4096 characters; an unknown or malformed one is 400 `bad-request`.

Neon conversations use `antigravity:agy-<host UUID>` and the existing host-shaped
`claude` response lane, not a second viewer or a third list protocol. Their rows
retain `backend: "antigravity"`, native message UUIDs and the same permanent item
keys as live Neon. Programs, sessions, glance and events remain archive-only.
Neon is explicitly exempt from live pruning until full originals and native
restore are implemented; this does not limit archived viewing.

- **`programs?before=&limit=`** (`limit` 1–100, default 24): `{units, claude, opencode, hasMore, nextBefore, total,
  archive: {lastSweepAt}}`. Units newest first by `last_at`, ties by unit key descending, whole: every drawn member of
  each unit is in `claude` or `opencode`. A unit holding only parked warm forks is skipped and the page still fills.
  Each unit is `{unit, kind, program, firstAt, lastAt, sessions, sealedAt, costUsd, telemetry: null}`: its member rows
  carry their own telemetry, so the page never carries a second copy. `nextBefore` is an opaque keyset cursor (`[A-Za-z0-9_-]`); a page followed by more is full. `total` counts the rows
  of the `units` and `sessions` tables (warm forks and warm-only units included).
- **`sessions?unit=` or `?keys=k1,…`** (exactly one; at most 80 distinct keys): `{claude, opencode, missing}`. A key
  read alone keeps the attribution its unit gives it. `missing` lists keys (or the unit) the archive lacks; a parked
  warm fork has no row and is not missing.
- **`trimmed`** (no parameters): `{trimmed: {core: count}}`, how many of each program core's archived sessions
  History's trim removed from the live stores (`sessions.pruned_at` set; both backends, any age; a restored session
  no longer counts). The live Programs list reads it at most once a minute on its list cycle (`loadTrimmed`, never in
  📦 History; a 404 is asked again after five minutes) and shows `N sessions (M trimmed into 📦 History)` on the
  program row's meta line, desktop and phone. A host tombstone still listed live carries `trimmed: true` on its
  `/api/claude/sessions` row: its line reads `host · trimmed into 📦 History`, and it is never sleeping and never
  offers Send-reconnects (the host refuses an archived record).
- **`glance?key=`**: `/api/claude/glance`'s shape, `{key, messages, call, lastAt, model, partial: false}`: the newest
  five turns with text (the live glance rule, 1,200 characters each), the last tool of the newest assistant turn that
  made calls (`ok → stored`, `error → error`, `unknown → pending-or-missing`). An unknown key is 404 `missing`.
- **`GET /api/conversation/binding?projection=history&sessionKey=`** (also `host`, `native` or `opencode`; optional
  `scope`, `leaf`, `fileEpoch`): one exact read-only identity → `{descriptor, binding}`. History uses
  `HistoryArchive.sessions(keys=)`, not a sidebar list. A missing key is 404 `missing`; a `fileEpoch` other than the
  body's is 409 `changedBinding`. The descriptor keeps the archived row's recorded role (unknown is not Manager) and
  a known program core only. Same origin guard and GET-only rule as the routes below.
- **`events?key=[&fileEpoch=][&fromSeq=|&cursor=]`**: a schema-1 page shaped like `/api/opencode/events`
  (`source: "history"`, `deltaCursor: null`, `busy: false`, `sessionInfo`), one row per turn, dense `seq`, at most 100
  rows and 8 MiB (a turn too large is 413 `response-limit`, never cropped). No position = the newest page
  (`hasMore: false`); that is the end of the conversation. `deltaCursor` stays null and is not a live tail, so
  reaching that end is not a reason to rebind or reopen it. `fromSeq` reads forward from that row; `cursor` (needs `fileEpoch`, excludes `fromSeq`)
  continues forward from where the previous page ended. A `fileEpoch` other than the body's is 409 `stale-epoch`.
  Rows are read-only: `thinking: []`, no Inspect; each call carries `previewData` built from the archived
  120-character preview (a cut preview shows its whole members and the cut string ending in `…`) and `childKey`, the
  archived key of the conversation it started. A turn and a call archived with their native `id` (archive version 2,
  `docs/session-history.md`) carry `star:{key,ref}` with the same key the live readers stamp, so the desktop ☆ shows on
  them; one archived before ids has none. Archive version 3's turns: a Claude message delivered mid-turn is a `user`
  row whose `originKind` is `queued`, `steer` or `relay` (a queued task notification a `task` row), an OpenCode notice
  the live notice row (`kind: "synthetic"`, `OpenCode · synthetic` text, meta, no ☆), and an OpenCode turn's stored
  end-of-turn marker the row's `turnEnd` (its outcome; retained run metadata, not a filter on message rounds).
  Every row also carries the shared semantic record built by `conversation_rows.py` — `rowId` (here the
  archive's own stable address), `semanticKind` and `prose {availability, hasProse}` — and a turn archived
  with its native id forwards that id as the row's `aliases` (a turn archived before ids has none; no id
  is ever invented).

Member rows keep the live shapes, so the sidebar's renderers draw them unchanged: a host session through
`host_row_fields` (`/api/claude/sessions`' row), an unmanaged transcript as a native row, a subagent as a
native-subagent row, an OpenCode session through `opencode_row` with `busy: false`. Every row adds History's fixed
values: `storeRef: "history"`, `sessionRef: "h_" + b64u(key)`, `scopes: [{label: "main", scopeRef: "h_" +
b64u(key + ":main")}]`, `fileEpoch: "h_" + body_sha256[:16]`, `targetRef`, `liveState`, `lastContext` and `successor`
null, `lifecycle: "ended"`, history-only `capabilities` (`subagents` when archived children exist), and
`archived: {key, archivedAt, prunedAt}` and `telemetry` (stored at archive time). `sessionLabel`/`nameSource` come
from the stored chosen name, `turnFacts` from `turn_facts_json`. `programs` and `sessions` never decode a
conversation body; `glance` and `events` parse only the turns they show.
Session ★ keys remain `session:` + `archived.key` for Claude main/subagent and OpenCode main/child rows alike;
the archive stores no second star, bookmark or note state. Session notes use that same key. Reading any source never
prunes any of these mark stores by liveness.

### Reader and index limits

Read record 16 MiB; combined selected input/output and prose/page bodies 8 MiB;
pages ≤100 whole events; a row over the page bound is substituted by the one shared limit
row (`conversation_rows.limit_row`) that keeps every available identity and boundary fact — uuid,
refs, kind, scope, time, model/effort, `isMeta`, `partial`, the row's and each call's ☆ star,
receipt, `runId`, `turnEnd`, `textBytes` — and removes only the unavailable bodies (text, call
previews and inputs, thinking text), each leaving its byte count behind;
scan 1 MiB/1000 lines per refresh (one whole bounded
record may cross scan bytes); per-file 100,000 records; aggregate 256 MiB
summary-accounting units across ≤32 resident indexes; 50,000 opaque handles;
native inventory 4096 summaries with ≤8 newly discovered files/index refreshes per page;
discovery 1000 directory entries per call; one page performs ≤8 bounded scan
operations. Every fresh native inventory read walks the folders as its own scan (up to 8 at once), so two
readers (a second tab or another deliberate native scan) never reset each other's cursor.
The host inventory has no record cap: the App's one follower fills summary selections once,
then follows changes. Full App lists page its built snapshot at 200 rows or 4 MiB; deltas
read only the change-log tail. Deltas are not paged; over 500 rows or 4 MiB they become full answers.
Held list refs remain usable while their rows or cursors are held,
outside the ordinary 50,000-handle LRU. Complete host conversation rows read the addressed page
plus its activity window and metadata, looking up each missing activity anchor at most once per read. A host
conversation's **replay fallback** drains forward from event zero without an event, row-count or
per-conversation summary-byte refusal. Its existing two-second budget and continuations stay;
the 32-index LRU and aggregate summary-byte eviction bound total pane memory, not one conversation.
Refine waits within its existing observer budget for a complete fallback index, refusing with
`indexing` if it is still catching up. Native transcripts retain their own per-file limits and
visible later-history warning. Activation and rollback: `docs/claude-headless-host.md` §Verification and activation.
Detected rewrite/append validates old-prefix witnesses (including same-length
rewrites) and each referenced record hash at open: one full re-hash of the indexed prefix,
one scan step per read, which growth continues (only a new file, a shrink or a new offset
restarts it); a passed check counts only as of its start, so a change during it is checked
again. A read addressed to a target (Refine's context and its frozen pin) finishes the check
in that read (`ClaudeReader._settle`, bounded by the file's bytes, no timer); viewer pages take
one step per read. Index eviction invalidates
epoch refs; oversize lines drain to their newline in bounded continuations; an
incomplete final UTF-8/JSONL record waits for newline. Bodies are released after
indexing and reread only for returned prose or deliberately selected bodies.

Shared previews: `/tool-preview-core.js` serves the packaged extension's pure
preview module — the single crop/short-first renderer; the reader supplies
`calls[].previewData` descriptors (ordered values, literal numeric tokens, original
string code-point/JSON-rendered lengths, first/last-128-code-point transport edges)
and never sorts or renders. Descriptor ceilings: 64 KiB per call, 2048 value
nodes, depth 32, keys ≤4096 UTF-8 bytes, numeric lexemes ≤128 chars; missing or
over-bound descriptors are labeled unavailable, never arbitrary first-N
substitutes.

An ended host Manager has separate **archived Refine authority**, never Send/control authority.
Its fully witnessed main prose can still be read and revalidated; an incomplete index still refuses
context. A replay diagnostic (an unknown block, an overlapping stream, a skipped or oversized frame)
leaves out only the rows its frame touched, listed in the context's `exclusions` and counted on the
context line ("N left out (replay diagnostic)"); it never refuses the conversation, and never
removes an otherwise writable session's Send target. Inspector, subagent and context-readout notices are independent observations, not Send gates.
A collected/ended registered Manager additionally carries **reconnect authority**: the row stays
selectable as a Send target and Send reconnects the conversation (see below). Ownership-unknown
records carry neither, and no reconnect is offered while the old owner is unproved.

### History Refine

Select a validated main history target (the backend/target pill is routing
authority; saved targets are revalidated on reload and never trusted). ✨ Refine
(Alt+R) uses the reader's genuine human/assistant prose with your saved
provider, model and prompts — never tools or thinking text. Claude runs on the Max subscription with no browser
key; OpenRouter and DeepInfra keep their API key. Native Claude
targets never borrow OpenCode records. Backend, full target/main path, FileEpoch, target/draft/page
revisions and selection are frozen before awaits and revalidated before the
provider call, after inference and after clipboard completion; a file replacement
or edit/restore/retarget-away-and-back cancels application even when the final
bytes match. **Refine without conversation context** is an explicit, reload-stable
choice (`pane_claude_no_context_v1`, default OFF); a failed required read never
switches it ON. Explicit no-context Refine does not read or revalidate any conversation target.
Refine context defaults to **Whole conversation**. The desktop settings' **Refine context** selector
can switch to **Budgeted history**, which retains the saved 5–400 KiB budget (default 50 KiB;
outside values are refused, never clamped). Whole mode does not consult that budget.
The native conversation cache row is `—`, not OpenCode tokens; Refine's own per-call cache
counts appear beside it, with no dollar estimate on the subscription route. Refine/provider settings and OpenCode routing are independent. Historical/worker targets
stay view-only; registered Manager Send is the separately guarded native path below.
Host sessions freeze Refine's own context path at the context read, separately
from Send authority; `leafRef`/`fileEpoch`/`contextIdentity` pin that path during provider/clipboard
awaits. **A Manager mid-turn never blocks Refine:** later transcript growth is excluded from that
frozen context and tolerated without any bound (new rows after it, tool calls and results, intermediate
and final assistant text, the reply that was still streaming at the read and sent nothing, a message
that was read gaining further blocks), during the read itself and at the pinned re-checks
after inference (desktop and phone) and after clipboard (desktop) (`ClaudeFacade._frozen_changes`: the read remembers the prose each row
sent, per frozen leaf). Refine still refuses, with `changed-context`, a message it read being
**rewritten** rather than appended (its prose no longer begins with what was sent), and as before a
different conversation (another execution, target or session), a new generation (`stale-generation`:
the Manager's process was replaced; reselect), a changed epoch (`stale-epoch`) or an incomplete index.
The desktop's pinned re-check, and the phone's, do not compare `leafUuid`, because the frozen path's last row can
be the reply still in flight, which takes a record UUID as each block lands. Native/windows-history
retain their strict selected-path behavior.

### OpenCode Managers on desktop and phone

In the desktop **Managers · Claude / OpenCode** surface, or directly on the phone **`/m`**,
**＋ New Manager → OpenCode** offers the real workspace catalog (provider/model and that model's
thinking variants) and the installed `manager` or `manager-gpt` persona. The chosen model is
explicitly pinned; changing models never secretly changes persona. Native Claude remains the
default runtime with its existing launch defaults. **Launch & select / Start** creates a named
conversation in the existing `manager-sessions` workspace; once it is selected, its first message
goes out (*New Manager, way-out controls and honest refusals*). Its MCP
connection status is information, not a launch gate or proof that a first turn has its tools ready.
No CodeNomad tab, extension, PC visit or TUI is needed on the phone.

The OpenCode model picker shared by **＋ New Manager** and **↳ Sub-session**, on desktop and `/m`,
has **Filter** (case-insensitive, matching provider, model id/name and route label) and **☆ Save / ★ Saved**.
Saved models lead permanently, followed by the twelve most recently started models, then **ChatGPT subscription**,
other subscription routes and the remaining models grouped by provider. An `openai` model says **ChatGPT subscription**;
the same name on `openrouter` says **API / cash**. Kimi Code, z.ai GLM, Grok, OpenCode Go, Ollama Cloud,
Command Code and Open Design routes are labelled too. These identify routes, not entitlement on every login.
Every enabled model OpenCode exposes is admitted, including new GPT releases and local catalog definitions;
the picker has no exclusive list of GPT ids. A filter never changes provider/model identity or silently chooses
another model, and thinking stays coupled to the chosen catalog model. A recent model recalls its last valid
thinking level. The phone's hold-chip tune panel and desktop's existing Manager model controls use the same filter
and order. Changing a picker never changes a running Manager until the existing Apply or launch action.

Pins and successful launch choices are shared between desktop and phone through the existing marks layer's
`model-choices` kind (`app-marks/model-choices.json` in the Manager Library, WSL lock, the same ten-second refresh
cadence). They survive reloads and restarts, with no age expiry or automatic deletion; only the top recent group
is limited to twelve. Pinning and recording a use update independent fields under the store's existing lock.
A failed preference save never holds a launch or changes its receipt. **Activation:** guarded pane-server
restart (`start.sh restart --max 1800`), then reload desktop and `/m` (for both the shared marks kind and the
browser filtering/label assets). No OpenCode or Claude-host restart is needed for this picker.

Existing genuine OpenCode Managers share **Manager Sessions** on desktop and the phone's chip
strip with Claude Managers. Select one to read and target that same Manager. Selection is GET-only:
it never sends, resumes or wakes a process, and keeps your draft. A sleeping/ended native Claude
Manager with reconnect authority also replaces the previous editor target when selected; only its
later Send reconnects it. OpenCode Manager identity is its full `ses_` id plus the server-observed
creation/folder witness. Actual root position, Manager agent and non-seat ownership decide authority,
never a title or folder name. The Manager chip picker is unaffected by the sidebar's view selector;
a saved full id can always be revalidated directly after reload. Workers, Conductors and subagents remain
read-only in the same viewer (including Programs → Read on the phone).

**Send** goes directly through the guarded pane OpenCode routes. While the Manager is busy it is
a native **steer**, taken at its next step boundary; no confirmation or idle-only refusal is added.
The browser persists and reads back the complete original, exact boundary-trimmed submitted text,
backend-qualified target and operation before requesting its one execution. The pane durably binds
that intent to a server-clock native `msg_` id before its one upstream POST. Browser/phone clock skew
cannot change native message ordering. A native id is not by itself an ACK: the pane compares the
actual first-admitted target/type/text (and inbox delivery), since OpenCode's first admission wins
without body equality.

The receipt keeps **pane accepted**, **durable inbox pending**, **history delivered**, native turn
**completed/failed**, and **uncertain/conflict** distinct. A pending inbox is not yet history delivery;
a completed turn is not task acceptance or proof that every background effect stopped. Reply loss,
page reload or pane restart only queries that same intent/id, never posts it again. A missing native
receipt stays uncertain. If the pane's own journal explicitly answers that a **launch** receipt is absent
(HTTP 404 `missing`), the browser stops watching that operation, including after reload. Creation is
still unknown, not failed: its saved opening returns to the empty editor or a separate draft chip,
with one nonpersistent note to check Manager Sessions before sending it or starting another Manager.
The full launch record and any earlier evidence stay retained; no create or Send is repeated.
Offline, authentication and server/read errors keep the same query-only observation.
While a Send is held, **Release held Send…** is immediately clickable beside Send (on the phone,
directly below its action row), including after reload. It opens an explanation naming the exact
operation/message, why it is held, and what release means; **I checked — release it** records your
deliberate disposition after looking at the conversation. It removes only this browser's hold, does
not cancel host work or resend anything, and keeps the exact original and receipts. Checked
release also retires that operation's page-local Send/RA&S hold while its HTTP observation
is still outstanding, including the first message after New Manager adoption. A new ordinary Send
or staged Reply owns its own in-flight state; the released request's late response, error or completion
cannot retire it, replace its progress or clear the released words. A proven local
failure before the execute transport is invoked is instead recorded as **not sent**, with its reason;
the draft/original stay and no unresolved hold returns on reload. Preparation's `/intent` request is
not a Send. Exact native evidence can clear only the
unchanged same target/draft and persisted original on the deferred desktop path. Its reload keeps its draft;
edits, retargets and away-and-back changes invalidate older work monotonically. Another target's receipt
cannot clear or hold the current draft. The phone core instead retains each failed pill's id and captured
destination; explicit retry uses that id, and only its adapter acknowledgement removes that pill.

**Deferred desktop browser storage:** a Send keeps its complete text and exact draft witness; it is never cropped to fit.
Finished history has a **512 KiB / 50 whole-record budget per journal family**. The desktop's native journal keeps one
slot per execution/generation, not one per Send, and applies the same finished-history budget.
Pending, uncertain and accepted operations, unreadable records, and ACKs still needing draft handling
are never collected. On a quota error, the owning page frees finished journals oldest first and retries
the exact write once; drafts, Last original and note recovery are untouched. If it still fails, Send
does not POST and Status messages keeps the copy-your-draft guidance plus sizes by storage kind
(UTF-16 key + value estimates, not message text). No new Send limit or confirmation is added.
Browser assets activate after a guarded pane-server restart (which refreshes the immutable `/src/companion/<C>/` snapshot), then a desktop and `/m` reload. The phone core uses only `pane_composer_v1`
for its words and Undo, leaves old storage untouched, and never collects finished phone journals.
Snapshot failure stays visible without blocking typing or Send; if a delivered id was not saved, reload
can restore old words without it and a later explicit Send can duplicate them. No site-storage clear is a recovery step.
The deferred desktop's OpenCode browser slots are `pane_manager_v1:opencode:*`; retired phone slots
`pane_m_v1:manager:opencode:*` are neither imported nor rewritten. The pane's private durable journal is
`~/.local/state/opencode-companion/transcription-pane/opencode-managers.sqlite3`.

**Refine** and **What Refine sends** use the selected OpenCode Manager's genuine main user/assistant
prose through a guarded server read, on both devices. Whole mode pages to exhaustion; Budgeted
history explicitly takes the tail. The desktop's OpenCode-mode target reads the same server loop through the route's
**plain-session form** (`GET /api/opencode/context?id=…[&historyMode=…][&budgetBytes=…]`, no Manager witness): it
answers the session id and the one history loop, with no target and no whole-text hash, so no client prose loop
remains. Tools, reasoning, synthetic/system text, glance clips and only-loaded
viewer rows are never substituted. Explicit no-context Refine reads no conversation. Refine's own
provider, key, model and billing are unchanged; it does not run through Manager inference.

Desktop model/thinking controls and the phone's **hold-chip** sheet use the real per-Manager catalog
and native session readback. They work while busy and affect **future calls**, not a call already
running. **■ Interrupt / ⋯ → Interrupt** records one intent and makes one native interrupt; a lost
reply reads back state and never repeats that interrupt against a later turn. Acceptance is not cleanup
settlement. Unknown settings/context never block Send. OpenCode context is the **newest measured
assistant call's input + cache read + cache write + output + reasoning**, labelled with model window,
basis and as-of time; native Claude's existing input-only figure and global account quota are separate.
A missing measured call/window stays unknown, not zero and not an assumed million-token window.

The new finite `/api/opencode/{manager,manager-models,launch-defaults,intent,launch-manager,send,
control,receipt,context}` routes reuse `/m`'s exact origin/Tailscale-login guard. OpenCode's service
password stays on the server. `/oc/*` and the original desktop follow/manual/queue/thinking bridge
`/api/send` use that same origin policy; their transport and Send behavior are unchanged. New intents and browser leases participate in
the existing pane restart quiet check.

**Activation checklist (operator work, not performed by this build):**
1. Integrate the reviewed update with other pending changes and run the combined-tree checks,
   preserving draft-safe selection of sleeping/reconnectable native Managers.
2. Save any unsaved dictation externally. Dan or his Manager runs the existing guarded pane-only
   `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh restart`
   (background it from a Manager's own turn). No OpenCode, proxy or Claude-host restart is expected.
3. Reload desktop and phone `/m` pages. On `/m` alone choose ＋ → OpenCode, choose model/thinking
   and persona, Start, then supply the usual opening Manager prompt yourself. Try Send/steer, Refine,
   hold-chip model/thinking, Interrupt and Context. Reopen that same Manager after reload; retain
   browser recovery keys. Check native Claude and the old desktop follow/manual workflow too.

### Native Claude Manager Send and controls (U06 prepared; production activation pending)

The editor's ordinary Send button/hotkeys dispatch by backend; no native identifier enters
OpenCode. For a registered Manager, Send first observes state and freezes UUID/generation plus
target/draft/page revisions. **Send while the Manager is busy with its own turn** goes through the
host's steer (`steer: true` on `POST /api/claude/send`): a steer reaches a busy Claude session at its
next tool step; one long-running command delays it until that command ends. The status and receipt
line say **queued** (Claude Code holds it; the unchanged draft clears then) and **delivered** (its
replay echo: the Manager has it). One steer is in flight at a time: a second Send waits until the
first is delivered, draft kept. A native retry inside the turn is no blocker (the steer is queued
through it). Neither is a scheduled automatic recovery (after a capacity/quota error or a crash; a
capacity wait can be an hour): the panel says so, and your Send replaces its `continue` (the host
cancels it). Only while a recovery is sending its `continue` right now does the host refuse, in its
own words, with the draft kept. **■ Interrupt** is in ⋯ under the box for a live Manager (lit while
its own turn runs, ⋯ then amber too; also under the Manager controls); interrupt never rolls back tool effects. A host
started before the steer refuses it in plain words until its guarded restart. `priority: "now"`
(which ends the turn and cancels a pending permission request) is not used.

Host Send binds to the registered **executionId + generation, role and current
capabilities**, not a selection-time history leaf. New records and per-block
partial→final replacements cannot invalidate it; incomplete/bounded history may
block Refine, not session Send authority. **Selecting a Manager never reads its history:** the
editor validates the target (and the reconnect, reselect and New Manager adoption paths validate their
row) through `GET /api/claude/target`, one host `state` read, independent of completing the conversation
history or its lock: target authority uses the independent control lane. Refine's frozen pin stays each source's own
witness, judged by `validateSnapshot` on both devices: a host target's context read mints
`leafRef`/`fileEpoch`/`contextIdentity`, and its pinned re-checks read the history with them
(the reader's prefix check still refuses a rewritten message, while append growth answers; an index still
verifying answers *still being verified*, never *changed*); a desktop native target keeps its
exact twelve-field match; OpenCode keeps its target witness, and its whole-text hash is never a gate. After pane reconstruction, handle expiry, transient
validation errors or a generation change, the same registered execution is automatically
rediscovered and validated; frozen work is cancelled and drafts/old receipts are retained.
A Refine (main box, session-start box or structure pass) whose Claude read meets an expired handle or a
replaced generation starts this same recovery at once and says so (*the Manager's handle expired after a
server restart · reconnecting… · Refine again in a moment*), text retained; it never re-runs itself. The
rediscovery reads that one Manager (`executionId=`), never a Manager or whole-inventory walk.
A selection during initialization is polled until writable. An ended or **sleeping** Manager
stays selectable as a Send target with a named live successor offered explicitly; it can
separately supply archived Refine context. No automatic recovery picks another execution,
launches/resumes a process or repeats an intent.

**Reconnect on Send.** When the selected target is a registered Manager with no live process —
a collected conversation (**sleeping (reconnects on Send)**) or a proved-ended one — Send first
calls `POST /api/claude/reconnect` with the exact identity (`targetRef`, `executionId`,
expected old `generation`) and nothing else: no text, no message UUID, no model/CWD/UUID launch
arguments. The server refuses every other role, unregistered history and unproved ownership.
The host reuses a live generation and launches at most one replacement generation, only when
the old owner is proved gone and its UUID lock is free; ten concurrent reconnects (tabs, races)
still produce one process, because the operation is idempotent and **not a Send**. The pane then
observes readiness through the ordinary `state` read, rebinds the editor to the returned
generation (a fresh target ref), and only then writes one **new** journaled Send (`messageUuid`,
exact original/submitted) to that generation. A reconnect alone never carries a message; a lost
reconnect reply is idempotent (re-read state or Send again), never an uncertain Send retry. The
pane passes the **original expected generation** through: a live newer owner is reused for it,
while a stale expectation whose transport already ended refuses with the host's own reason
instead of resuming behind the pane's back. An earlier unacknowledged Send on the **same
conversation** (any generation) is never repeated by a new UUID: the reconnect may stand, but
the pane first queries that exact receipt — the generation it was sitting on needs the exact
replay ACK, an earlier one its exact durable receipt — and only then sends; a different
conversation's journal stays independent, and the earlier generation's receipt stays visible
and query-only. Every await around the reconnect, readiness and the new Send is bracketed by
the frozen-then-rebound target revision, so an edit, retarget or away/back retarget cancels
with the draft retained. The visible status reads **Reconnecting to ‹name› …**.

Before one POST, the full untrimmed original is saved/read back in existing browser recovery, then
an exact operation journal (original, submitted boundary-trimmed text, caller UUID, frozen identity)
is saved/read back. The host journals both strings/UUID durably before stdin. Browser quota,
corrupt recovery or oversize storage can legitimately refuse; save externally, never accept a crop.
A journal this browser cannot read holds Send and the controls and shows **Export & clear journal**:
every journal key (originals included) is downloaded as a file and kept in this browser as
`pane_claude_journal_quarantine_v1:‹time›` when there is room, the disposition is recorded in
`pane_claude_journal_disposition_v1`, and only then is the journal cleared; with no copy possible it
refuses. Nothing is resent.
Each execution+generation has its own journal bounded to 4 MiB serialized UTF-16, with space
reserved for compact receipt metadata; origin-wide reference indexes merge other same-profile tabs' stored slots. Receipt text is
referenced, not duplicated. Legacy single-operation journals are preserved/migrated, not cleared.
The existing originals bound remains 2 MiB.

**Accepted, exact replay-acknowledged, started, completed and uncertain are separate labels.**
POST success or pipe write never clears the editor. Only the exact durable UUID/text/original
replay ACK (for a steer: its durable native `queued` receipt) can clear the unchanged draft on the
same target/revisions/page. An edit (even away
and back), retarget, backend change or reload keeps it. Last-sent/full originals remain available.
Send flushes this tab's pending draft save before journaling; a failed flush retains the box without blocking Send.
Draft clear requires the stored draft still to equal the sent original, and is itself persisted/read back before clearing the visible box. Completion is a turn
receipt, not task acceptance or proof that background tools stopped.

A failure proven before the Send transport is invoked (including a changed final draft/target
witness after journal preparation, draft marking or request serialization) is recorded as **not sent**
with its reason. It keeps the current draft and exact original and does not hold Send through reload.
Transport invocation is only a possibly-posted boundary, never proof that the host received it.
A lost response, invalid reply or observation timeout queries the **same receipt** only, never
repeats Send. Reload recovers its UUID, but cannot clear the new page's draft. A missing receipt
stays uncertain for that execution+generation, not permission to resend it. The host's own answer
reads plainly, as an error, on both pages: **not delivered** when it withheld the Send (it wrote nothing
to the Manager, after a host crash or a storage failure, and never sends it later) and **may not have
reached the Manager** when it is uncertain (it cannot tell); the box's Send cue stops, nothing is resent,
and the hold stays: check the conversation, release it, and send again. While it holds the next
Send, **Release held Send…** is immediately clickable beside Send, without waiting for a timer or the
outstanding request to finish. Its pop-up names the exact message/Manager, reason and consequence,
then offers **I checked — release it**: your deliberate disposition after looking at the conversation,
recorded on the journal entry (`released`). It removes only the local hold, never cancels host work
or resends; the original stays in ↩ originals and its receipt line, and the next deliberate Send is a
new message. Late receipt evidence stays retained without clearing a released draft; receipt handlers
reconcile the stored same-UUID disposition before draft handling, including a release from another tab.
An explanation or receipt for an older UUID cannot replace a newer Send in the generation slot;
staged Reply continues through the ordinary receipt/release repaint, without waiting for the explanation.
Old-target receipts remain visible and query-only, but never block a deliberate Send or Interrupt to a new Manager.
Use the host receipt/incident/raw log review in
`docs/claude-headless-manager.md`. Preserve browser keys; no blanket storage clear or blind resend.

Native model/thinking controls are separate from Refine provider/model/settings. They affect
subsequent turns of this Manager only, with caller-allocated durable control IDs and native
`get_settings.applied` readback. Requested/replied is not applied. Pending or positively mismatched
settings block host Send. **Settings the host cannot verify** (`settings_unverified`: a readback that names
no usable model/effort, nothing naming a different one) leave Send open: the badge reads **⚠ settings
unverified** (orange, the host's disclosure on hover), the conversation banner says
so, and a Send's status line adds the warning; Re-check settings verifies. Effective values and the
correlated control receipt are shown.
The model/thinking badge says **applied** only when `controls_effective` and
`setting_control_state: applied` agree with a verified observation; otherwise it
says **pending**, never treating the dropdown's requested selection as applied. Idle dropdowns follow changed
verified applied readbacks; an unapplied local choice or in-flight/unsettled control is preserved across polls.
Model switches can invalidate cache; no simulated TUI dialog/global default writes. Polls only observe
host state/receipts; their 12 s observer budget never cancels host work or native control waits.
Measured previous-call context is available under supervision; unattended seats remain later work.

Fixed same-origin JSON mutations: `POST /api/claude/send` requires schemaVersion:1, backend:'claude',
targetRef, executionId, generation, messageUuid, original, submitted; `POST /api/claude/control`
uses the same identity plus requestId, operation (`set_model`+model, `apply_effort`+effort, or
`interrupt`+optional reason); `POST /api/claude/reconnect` carries the identity alone
(targetRef, executionId, expected generation) — never text, a message UUID or launch arguments —
and answers the current generation with a fresh target reference for the rebind. Read-only GET `state`, `receipt` (+messageUuid), `control-receipt`
(+requestId) take exact targetRef/executionId/generation. Receipts can reconcile their safely
scoped original generation; mutations always require current registration. No browser launch,
path/argv/CWD/endpoint control. Strict schemas/origin checks; 8 MiB request bound, never cropping.

The pre-removal U1–U3 milestone records live in Git history; this README states
current behavior only.

### New Manager, way-out controls and honest refusals (guard sweep)

* **＋ New Manager** (Manager surface, at the top of the conversation view's session list in the normal
  header; the editor drives its form in the same-origin frame): name (default one above the highest
  `Manager-Session-NNN` the pane knows: `scripts/.oc_config.json`, earlier pane names, transcript
  labels), **runtime** (Native Claude, the default; Neon / Antigravity, sharing the host bridge with
  idle-only Send `only_if_idle=true`, explicit reconnect via Host `resume`, `controls: false` without
  revoking idle Send, stored prose-only Refine context, and permanent `antigravity:agy-<UUID>` keys;
  or catalog-backed OpenCode as above), model (for Native Claude or Neon, free entry with suggestions:
  any model the host's own launch rule accepts, so a new release needs no pane change; paid-context/provider
  routes stay refused by the host; `GET /api/claude/launch-defaults` exposes additive `antigravity`
  defaults beside Claude's) and thinking
  (default Opus 5.5 / xhigh for Claude, `gemini-4-neon` / `xhigh` for Neon; an explicit choice is kept). An accepted **Launch & select** or sub-session **Send**
  closes its box immediately, with status still visible; a refusal reopens the draft, but a waiting launch
  stays closed. **Launch & select** posts
  `POST /api/claude/launch-manager` `{schemaVersion, backend, nativeUuid, name, model, effort, managerSession?}`
  (forwarding the typed `managerSession` from `GET /api/claude/launch-defaults` or `↳ Sub-session`'s `next.id`);
  the server (`claude_launch.py`) runs the operator launcher's exact `run_launch` (compose, publish,
  one host `launch` with role Manager, nothing sent), starting a stopped host first with
  `claude_host.py start` (its own lock refuses a second host) only when nobody owns it. During a
  recorded restart, or while a live process holds `host.lock`, the request starts nothing and waits
  for that host with no time limit, then launches the same UUID. The browser allocates the UUID, so a
  repeat or lost reply answers the first launch, never a second conversation. The current Manager
  is never touched; the new one becomes the Send target when ready (Dan picking another target
  first wins) and the right pane shows it. A reload keeps watching for it. Names live in
  `app-marks/session-names.json` in the Manager Library (display names plus optional typed `manager_session`; lock in WSL `lock_dir`).
* **The first message.** Once the new Manager is the Send target, the pane sends it Dan's default
  first message (his Manager Sessions opener, `Manager-Session-{N}` filled in from the name) as one
  journaled Send, exactly as Send journals one (OpenCode: one journaled intent), never the draft; its
  ACK clears, copies and records nothing. An OpenCode first message uses the same checked local
  release as ordinary Send: it opens Send/RA&S and wakes a waiting Reply before the old HTTP
  response settles, without clearing an unrelated main draft. If the launch never appears, ends or fails, or another
  Manager is chosen first, its unsent text returns to the desktop's empty editor or a separate draft chip
  when that editor already holds words. On `/m` it becomes a core pill without replacing the box in front;
  the status names that pill for recovery. Waiting native
  launches keep their UUID and edited first message across desktop and phone reloads, through
  readiness until the desktop Send journal or phone core pill owns it. A failed phone Send never
  retries itself. Untick *send its first message* in the form to
  launch without one. **Your own paragraphs** (the box under that checkbox, with the same Refine, After ---, ⋯ and
  RA&S as ↳'s reason box below; RA&S's choices end *then Launch*, *then Start* on the phone) go after the default first
  message, a blank line between ("What I'd like to do in this session is …"); unticked, they go alone; an empty box
  sends exactly today's first message. An accepted launch empties the box; a refusal reopens the form with it kept.
  On `/m`, the reason, paragraphs and their single Undo survive reloads in `pane_composer_v1`.
  Only a launch acknowledgement that holds the exact opening removes its input pill; a failed or
  uncertain launch keeps the words and retained id. The closed view clears on that acknowledgement,
  never by clearing a later pill shown in the same box.
  **Default first messages** (folded in the form; the phone's New Manager form
  has the same) edits the two templates, one saved copy for desktop and phone (`GET`/`POST
  /api/claude/first-messages`, the Library's `app-marks/first-messages.json`, with its lock in WSL `lock_dir`; an empty box or
  **Restore defaults** returns to the built-in text): `{N}` is the Manager-Session number as written,
  `{letter}` the sub-session letter, `{name}` the whole name. A saved default that arrives after that
   box is already open does not replace words typed into it meanwhile; an untouched box still receives the saved text,
   and reopening a sub-session keeps text already in its opening box.
* **↳ Sub-session** (beside ＋ New Manager; on the phone ⋯ → ↳ New sub-session, under ＋) starts the next
  sub-session of the newest primary in Manager Sessions: its number is the highest listed, its
  letter the one after the highest letter that number already has (`a` when none; a skipped letter
  stays skipped; `static/manager-order.js` `nextSub`). It opens a box with the sub-session default
  filled in (`sub-session 219-b of Manager-Session-219`, the [ap:M8T0EO] instruction and the
  `oc.sh session sub --parent 219 --letter b` line), ending `Reason for this sub-session:`, still
  editable, and under it **the reason's own box** (focused on open) with the main box's **Refine**,
  **After ---**, **⋯** (📄 Paste MD on the desktop, Paste on the phone; ↶ Undo Refine, with the desktop's
  ✨ Use Refine result where applicable) and **RA&S** (*Refine, then Send* / *After ---, then Send*: it refines, and
  only once that Refine applied starts the sub-session; any stop starts nothing). Desktop keys there:
  Alt+R Refine, Ctrl+Alt+Shift+R RA&S's Refine, then Send, the main box's Send keys Send. It is one
  more ordinary Refine host (desktop `app.js` `refineAdded` / `refineAddedAndSend`; phone core views
  and `phoneComposerPorts`): the shared passage rule, the selected Manager's conversation as context
  (or the explicit no-context choice; the phone box re-checks that read's frozen pin at both
  checkpoints, the same rule as the main phone box) and the same request and provider settings as the main box;
  the first message itself never goes to Refine, and the main draft, its chips and Send are untouched.
  A result applies only to an unchanged box (the words before it stay as Undo Refine and, on the
  desktop, in ↩ Originals); an edit meanwhile keeps the edit and drops the phone result, while the
  deferred desktop still parks it in ⋯. Send's first
  message is the opening box, then the reason (`manager-order.js` `firstMessage`): a one-line reason
  right after the colon, anything longer (paragraphs, a heading, a list) after a blank line; an empty
  reason box sends the opening exactly as before. Under the boxes sit **New Manager's own runtime, model and thinking controls** (one set of controls that
  moves into whichever box is open, desktop and phone alike, so the two never differ; Native Claude
  and Opus 5.5 / xhigh by default). Dan says the reason, picks the runtime if Claude is
  not the one that works (OpenCode → persona, catalog model such as `openai/gpt-6.1-sol-fast`,
  thinking such as `xhigh`), and presses **Send**, which launches `Manager-Session-219-b` through
  New Manager's own path and sends that text as its first message (an OpenCode sub-session gets
  the same journaled first-message intent an OpenCode New Manager gets). The OpenCode route never
  touches the Claude host, so it is the crisis route while that host is down. The pane never runs
  `oc.sh session sub` itself: the new sub-session does, per [ap:M8T0EO], and stamps
  `--session 219-b` from then on.
* **＋ and ↳ in the conversation's top row** (desktop): the same two buttons as glyphs, the words in
  their tooltips, at the very right of `#history-topbar`, siblings of the ribbon and never inside it
  (`activity()` rewrites the ribbon every second). `renderNewManager` hides and disables them on
  Programs' own rule, so they are off when the backend is not Claude and on `/sessions` alone; they
  stay there whatever conversation is shown, and with nothing selected. A click runs Programs' own
  opener with the one box moved under the row: `placeNewBox` (`app.js`) moves `#claude-new-box`, both
  forms and the status line, into `#history-new-slot`, and back when opened from Programs, as it
  moves `#manager-new-choices` between the two forms. So every control, handler and launch path is
  the one above, nothing is duplicated, and opening from either place fetches the box, which can
  never be left in a hidden pane; a second click on the glyph closes it. It lies over the conversation,
  hung from the row whatever the row wraps to and fitted to the frame with its own scroll (CSS alone:
  on this absolute box `100%` is the row's height), so opening it changes no height and Following and
  the reading place never notice. **Launch & select** or **Send** closes it as
  above and only the status line stays under the row, so no pane opens or closes. Under the row that
  line lasts until its work is done: it goes when the launch is adopted (the conversation is on the
  new session by then, and the editor's own status says Ready), on Close, or on its ✕; a refusal
  reopens the box here with the words kept, and a failure after the box closed stays in red until
  dismissed. In Programs the line stays as it always has. The phone has both under ⋯ in Chat's row,
  two taps, and its row has no room: `/m` is unchanged.
* **Quota row** (desktop sidebar only, under ＋ New Manager, above the Show filter; `static/sessions-quota.js`,
  never loaded by `/m` or `/m-programs.html`): one small gauge per allotment window the phone's Context
  view shows (Claude `wk`, `Fable`; every ChatGPT window), each a pie, short label and
  the share **used** with the time until that window resets in brackets (`(4h 50m)` under a day,
  `(5d 3h)` beyond; nothing once passed or unknown), turning green → orange → red (`--quota-*` thresholds in the `sessions.css`
  theme block); hover gives left/used, reset time, freshness (Fable's weekly share, ChatGPT model
  availability). No reading, a failed provider without a last-good reading, a missing figure or a window that reset after the
  reading is a grey `?`, never zero; a reading over 5 minutes old stays visible, dimmed, and Claude's or
  ChatGPT's own stale last-good snapshot stays visible too, marked stale with its provider age; a Claude
  rate-limit backoff is a quiet countdown in the tooltip and no click reads before its `retry_at`. It
  polls the same cached `GET /api/usage` every 60 s while the page is
  visible (5 s while the server refreshes, 20 s after a failure); a click asks `refresh=1`, still
  bounded by the server. Narrow lists shorten the brackets to `(4h)`/`(5d)`, then drop them, then the
  provider words, then the window names (container widths 490/405/320/255 px, measured).
* **Re-check settings** asks Claude Code for the applied model/thinking (one read-only
  `get_settings`): a matching readback clears a stale settings hold; nothing is set or sent.
  Apply model/thinking can also supersede an uncertain setter or one from an ended process.
* **Reconnect refusals say why.** The pane offers Send-reconnect exactly when the answering host
  would accept it (`reconnect_blockers`, under the host's stamped `reconnect_policy`); otherwise the
  ended row and status line show the host's reason in plain words plus the way out (usually ＋ New
  Manager). A refused reconnect keeps that reason on screen and never marks the target broken.
* **Spinner.** A Manager's sidebar spinner means its **own turn** is running: the host's
  `primary_turn_open` (primary `system/init` opens a turn, its primary `result` closes it, so a turn
  started by a background-task notification counts too) or a Send still unanswered, read from the
  newer of the listed and the selected view's polled host record. Streamed activity (thinking,
  writing, tool) never lights it, so the selected and listed rows always agree; a running background
  subagent spins on its own row and never on the Manager's. A task-notification `result` also
  returns the activity line to Idle.
* A completed native result for an earlier Send settles it for the next Send even when its echo
  never matched byte for byte (it is still never resent).
* **Open incidents, each with Resolve.** The Manager panel lists the targeted Manager's open incidents
  (escalations addressed to Dan: category, time, what happened, from held `/api/cards` or `GET /api/claude/state`'s
  `openIncidents`) always in view, each with **Resolve…**: Dan's typed disposition goes through
  `POST /api/claude/resolve-incident` (`targetRef`, `executionId`, `generation`, `incidentId`, `disposition`)
  to the host's own `resolve_incident` verb, which records it on the incident and closes it. Never a Send or
  a native control.

### Removed transport and old private receipts

`POST /api/claude/send` now targets the independent host's registered Manager only; browsing
cannot start/resume a Manager. The old binding/delivery/Arm/Release terminal routes
and `CLAUDE_CONTROLLER_RUN` adoption no longer exist. The interim interactive WSL
launcher (`scripts/claude_manager_interim.sh`) and independent Windows launcher
remain; the replacement headless host is an independent component under `scripts/`
(see `docs/claude-headless-host.md`), never started or stopped by this viewer.

Local cleanup is held for two unresolved preflight receipts in old runs
`Manager-20261013-174727-ee1f86-exit` and `Manager-20261013-180029-b87f2e-exit`.
All original run/hook/socket state and transcripts remain in place, with privately
verified preserved originals/ownership ledger; Dan must disposition uncertainty
before cleanup. Old browser receipt keys can also contain originals: do not clear
site storage or blindly resend. Save unsaved dictation before an idle pane-only
stop/start and same-origin reload; no OpenCode/proxy/Workflowy restart is needed.

## The pane

Dan's dictation pane, beside CodeNomad in a Chrome **split view** (right-click the CodeNomad tab → New split
view → open `http://127.0.0.1:9911` on the other side). He works only in this pane:

1. **Dictate** into the box. Wispr Flow still types into whatever box has focus. **🎙** also records through the page's
   own microphone on desktop and phone, with ordered chunk Refine and a final structure pass (*Refine*, below).
2. **✨ Refine** (Alt+R) cleans the selection, or everything, with a frontier model, using the open
   conversation as context.
3. **📤 Send** (Ctrl+Enter · Ctrl+Alt+Shift+Enter · Shift+F11 · F4) posts it to the OpenCode session, and
   CodeNomad shows it. Nothing is typed into CodeNomad.

**✨📤 RA&S** (Refine or After ---, then Send), beside Send, does both for when you will send as soon as Refine
returns. A click opens a small menu above it with two choices; a click outside, Escape or RA&S again closes it.
**Refine, then Send** refines exactly as ✨ Refine does (the selection, or everything); **After ---, then Send**
refines the selection, else only the text after the last line that is just `---`, `...` or `…` (outside code fences; everything
above goes as draft-before context), else everything. Either runs at once (⏹ Cancel and +30s in Refine's place),
and only once Refine has applied its result does the ordinary Send send the whole box, to whatever Send would send it
to: the Manager selected when it was pressed (*Bound to where it started*, below). A failed or canceled Refine, or text
edited meanwhile, sends nothing and keeps the text; the status line then ends *Refine & Send: nothing sent*. It adds no question of its own (the legacy CodeNomad target keeps
Send's own existing prompts), is available whenever Send is (a click on it while a Refine runs cancels that Refine),
and holds one pane-activity lease across both steps. A field chosen while Refine waits keeps its words and caret:
the following Send does not treat that field as permission to focus the main draft. An ordinary uncovered RA&S or
Send still returns focus as before. Native Claude and integrated OpenCode Send do not gain a focus return.
On the phone, since 2026-11-24 ([ap:66SFR3], landed by [ap:3WS19Q]), RA&S's two choices live in one **Refine…** menu: the bottom row is
**Refine… · ⋯ · Send** and the maximize toggle, and Refine… opens six choices, each action alone and then Send: Refine ·
Refine, then Send · After --- · After ---, then Send · Structure pass (one pass over the whole draft now) · Structure pass,
then Send (the pass, then Send, through the structure gate with Send now and ✕ Cancel send). Refine… reads Cancel while a
Refine runs on that draft (a tap cancels it); the then Send choices follow Send's hold (`m.js` `setRefineMenu`,
`structurePassNow`; see *Phone Manager page*). The desktop's row is unchanged. **Ctrl+Alt+Shift+R** is RA&S's *Refine, then Send* from the
keyboard: the menu item's own action (`rasChoice`), so it runs only while RA&S is available; Alt+R (Alt+Shift+R too) stays
✨ Refine. Not Alt+Shift+R: Chrome gives an extension's shortcut its key before the page (the Obsidian Web Clipper's reader
holds Alt+Shift+R in Dan's profile), and no extension may take a Ctrl+Alt key. In a Reply or Edit Note window it is that
window's ✨ Refine, never the main box's RA&S.

**⋯ under the box** holds the rarer controls, each its own button with its own handler and visibility rule as before:
**📄 Paste MD**, **🗨 Teams break** (Ctrl+M), **↩ Last sent**, **↩ Originals** and, last, **■ Interrupt** (shown for a
Manager target, lit while its turn runs; ⋯ itself wears its amber meanwhile). It is RA&S's kind of pop-up
(`setMoreMenu`): above the button, closed by a choice, a click outside, Escape or ⋯ again, one of the two at a time.

**📄 Paste MD** (`static/paste-markdown.js`, ported from the TypingMind widget's button) pastes the clipboard at the
cursor, replacing a selection, as Markdown: the clipboard's `text/html` (`navigator.clipboard.read`; Chrome asks once
to allow clipboard access for the page) becomes `- ` / `1. ` lists nested four spaces a level (a list inside an item, or
straight inside the parent list as Teams' editor writes it), `**bold**` and `*italic*` from the tags and from the inline
`font-weight`/`font-style` a browser copy carries (600 and up is bold; Google Docs' `<b style="font-weight:normal">` stays
plain), `~~strike~~`, `` `code` ``, `[text](url)` links (Outlook Safe Links opened to their address; a link that is its
own address pastes as the address), `#` headings, `>` quotes, fenced `<pre>`, simple tables, `---` and an emoji image's
alt text; head, style and script never paste, and a Windows CF_HTML header is stripped. Line spacing follows the copy:
where blank lines are empty paragraphs (`<p>&nbsp;</p>`, `<div><br></div>`, as Teams writes them) each paragraph is one
line and those are the blank lines; otherwise paragraphs get a blank line between. No HTML on the clipboard pastes the
plain text; so does a conversion that lost half the plain text's letters (a safety net; the status line says which).
The insertion is the box's ordinary input (`execCommand('insertText')`, undoable), so draft saving, Refine/Send state
and size checks run as for typing. Ctrl+V still pastes plain text. A copy that pastes oddly: in DevTools on the pane,
`copy(opcPasteMarkdown.last().html)` copies the raw clipboard HTML of the last Paste MD, ready to become a
`paste-markdown.html` fixture case. Activation: a guarded pane-server restart, then a page reload.

### Several drafts, each refining in the background (desktop and phone)

One page owns every unsent word. On `/m` the main composer (with the ↳ reason and ＋ New Manager
paragraphs), ↩ Reply's instruction, blocks and meanwhile words, and every shared note window and Boom
question are views of one composer: `static/composer-core.js` (the pure state and its effects),
`static/composer.js` (the page shell), `static/composer-view.js` (one box: its textarea, strip, recorder
controls and status) and `static/composer-delivery.js` (the Send adapters the phone boxes and the desktop
Reply call). Its one snapshot is `pane_composer_v1`. A box never holds words of its own; it shows the pill
the composer gives it.

**A pill is one unsent message.** The strip above the box holds that box's pills in a stable order, eight
fixed colours cycling from yellow, each showing its first words. The box shows exactly one pill; a tap
moves it, and the strip scrolls only when the box itself moves. **＋** opens a fresh pill. An empty pill
that is not shown goes; an empty pill that is shown stays. **✕** asks once when the pill holds words;
the labelled **Delete draft** on `/m`, and Reply's **Delete pill**, delete without asking. **Restore
deleted draft** brings back the one bin slot. A pill that is waiting to send or is on its way cannot be
deleted. There is no hold menu, whole-reply delete, parked "Use Refine result" or expiry in the core; the
deferral of each is named below.

**Send freezes its pill.** The tap captures the destination (the selected Manager for the main box, the
box's own choice for Reply, Save, Start or Answer) and saves a send id before the first adapter call, then
the box shows a fresh pill and the right to type moves there. A second Send says it waits: one Send at a
time per page. Typing into a pill clears its id, so a changed message is a new message. A failed or
uncertain Send keeps the words, the destination and the id; Send again reuses that id, and the Claude host
answers a repeated id with the receipt it already has. Only the adapter's explicit acknowledgement removes
the words and the pill. The guarantee is per retained id, never content. A Manager reconnected meanwhile is
adopted by the real `targetRef`, `lifecycle` or `sessionRef` change with a non-decreasing `generation`
(never a bare local generation bump), on the phone and on the desktop, so a waiting Send follows the
Manager's new identity when it is the same Manager.

**Refine, the structure pass and Undo run on the pill's one work list**, one job at a time, in the order
they were asked for: a chunk landing and its cleanup, Refine, the structure pass, a Reply or note writer,
then the Send. A Refine applies its result only if the text is still the text it was given; an edit made
while it ran drops the result and keeps the words, with a note, never a parked copy. **Cancel** stops a
manual Refine and keeps the words; a dictated chunk still landing is not a manual Refine and does not put
Cancel on the box. The one **Undo** holds the complete text from before the last applied Refine or
structure pass on that pill. The structure pass runs at Finish (or an explicit Structure choice), not on a
timer.

**Chunks are cut, not copied.** The one recorder belongs to the page and holds no pill. At every cut
(⏎, ⏸, 📤, or a change of the pill or box in front) it asks the composer which pill is shown right now and
stamps that chunk to it; a change of front cuts first, so words land where they were said. Chunks are
transcribed side by side but land strictly in order. A chunk that does not come back holds that pill's
later jobs until **↻** (hold ↻ to discard it, audio kept on the server); a cleanup that fails keeps the raw
words and makes **Finish and send** a plain Finish. The phone's Finish and send captures the Manager at the
tap and keeps it while the remaining chunks drain.

**One tab owns the snapshot.** Another tab offers **Take the pills back**: it loads the latest snapshot
and keeps only the boxes still open, never a merge. An explicit take-back reads the current words even
before a storage event arrives. **A reload** restores the words and nothing else: a pill that was waiting
comes back as writing with *It was waiting when the page reloaded. Tap Send again.*; a pill that was
sending comes back failed with *It may have arrived. Send again uses the same saved id.*; a chunk still on
its way does not land. Nothing runs, re-sends or re-POSTs by itself.

**Storage failure never gates the words.** A snapshot write that fails says so once (the page's problem
notice and `opcComposer.get().storageError()`), and typing, Refine and Send stay usable in memory. The
accepted limitation: if every write fails through an acknowledged delivery and a reload restores old words
without that id, a later explicit Send mints a new id and can duplicate the message. There is no
persistence gate and no alternate unsent-words store ([ap:JTKCJ5]).

**↩ Reply** opens a box per turn and holds its instruction, the blocks Claude writes and any words said
meanwhile as separate pills. Starting a writer advances the box to a fresh pill, so meanwhile words never
join the frozen instruction. The block writer is a job on the instruction's list; its blocks become pills,
several on the existing checkbox sheet, and each related pill's words are its own. **Send** joins the
ticked, read pills into one message with `---` between sections, freezes it and sends it with one retained
id, through the desktop's direct adapter (`deliverCoreReply`) or the phone's `composer-delivery.js`. On the
desktop, a Reply waits while an earlier main-box Send is still unresolved, through the one admission port
(`wireReplyAdmission`); a steer the host has already confirmed as queued to Claude no longer holds it. The
main Send keeps its own call and promise, and both it and Refine-and-Send are disabled while a core Reply
owns the page's Send slot. While a dictated chunk is still on its way the RA&B and Refine menus stay open
(only a manual Refine shows Cancel). There is no whole-reply Delete; pills are deleted one at a time and
the bin holds the last one.

**📝 Note windows, 💥 Boom, ↳ and ＋** use the same pills. A note's **Save** is its Send: it closes at once
and queues behind the pill's work, and only the note saver's acknowledgement removes it, runs `afterSave`
and lets the next note open. A pill keeps its own `afterSave` and its done status across a reopen. **Delete
note** is an empty Save (it asks once); **Cancel** closes and puts changed words in the bin (an unchanged
Cancel discards nothing); **✕ Close** and Escape keep the words. RA&S and ✍️ Short / Full, then Save queue
on the same list; a failed writer, a stopped Refine & Save and a reply that did not arrive each say so in
plain words, and a lost reply is named as not having arrived rather than as a refusal. A Boom answer and a
↳ or ＋ launch use their existing bridges as adapters, and a launch is acknowledged only once it holds its
captured opening. The phone's launch box closes synchronously.

**The desktop main box is deferred.** `drafts.js` and its versioned store (`pane_drafts_v1:<id>~<owner>~<rev>`)
still own the desktop main draft and the desktop session-start boxes, with `dictation-flow.js`; they do not
write `pane_composer_v1`, have no retained send id and keep their text-only delivery. A desktop background
Refine is still bound at submit time to the Manager selected then, and waits for an earlier unresolved Send
to that Manager instead of stopping. Until that migration, a desktop Reply to a non-Manager OpenCode
follow/manual session transfers its joined words to the legacy owner after accepted staging, with no
retained-id guarantee, and the desktop Recent-root inline note keeps its old owner. The phone writes none of
the old `pane_m_v1:drafts` keys. Activation for every composer surface: a guarded pane-server restart, then a desktop and `/m` page reload. The ElevenLabs Scribe tooltip is kept on the Reply and launch microphones.

Desktop Delete also clears an identical stored copy from another tab; an idle tab no longer writes its
deleted active pill back. Actual local Refine jobs, recordings and unsaved words keep their words during
storage sync; a stored `refining` mark alone holds nothing and is repaired on reload and sync, with the
words kept. An old deletion's Restore slot has no draft id, so reload cannot identify a previously
deleted draft from similar words, colour or time. Independently changed words are not that deletion.
After a failed version write or readback, Delete also settles the draft's own memory-only edit tuples
through that same recovery hand-off, so publishing the replacement empty draft cannot save them back.

### The banner on an older Manager (desktop and phone)

An older Manager conversation looks just like the current one, so Dan could dictate to it by mistake. When the Manager
a Send would reach is older than the current one, an amber bar right above the text box says so, naming both: **Send goes
to Manager-Session-246. The current Manager is Manager-Session-247.** It is a warning, never a refusal: Send to the older
Manager works exactly as before, with no confirmation and no extra tap.

- **Current** is the top of Programs: `newestManagerRow` on the desktop (through `opcCurrentManager.read`), the first of
  `state.managers` on the phone, both by `opcManagerOrder` across both backends. **Older** is a lower Manager-Session number
  (`opcOlderManager.judge`): the current Manager and its sub-sessions (`247-a`) get no bar, a sub-session of an older primary
  (`246-a`) does, and a name with no number is never judged.
- **It follows Send's target, never the screen.** The desktop reads the editor's validated target and the phone the selected
  Manager, so a live or sleeping (reconnects on Send) older Manager on either backend gets it, even with a worker on screen. No
  bar for an older Manager opened view-only (★ Show, the phone's Read ›), an ended Manager Send cannot reconnect, 📦 History,
  Conductors, workers, seats and helpers, or the legacy CodeNomad surface. With Programs on 📦 History the desktop has no live
  list: the warning stands on the last word, without the button.
- **The one tap** (`moveToCurrentManager` in `app.js`, `phoneMoveToCurrent` in `m.js`) says what it will do, and adds no Send route,
  journal or receipt. **Go to 247** with an empty box only selects the current Manager, even immediately after a delivered
  Send: it never re-sends that message or stages a copy. **Send to 247** with an unsent draft selects the current Manager
  by its row's own path (`openManagerRow`; the phone's `selectManager`), then calls the ordinary Send. The draft keeps its
  colour and clears on its own receipt.
- **Nothing is offered while a Send, Refine, control or selection is on its way:** a Send's text stays in its draft until
  its receipt, so moving it then would send it twice. A second tap is nothing (`state.managerMove`), and on the desktop
  the tap's choice retires the older target for new Sends at once (`opcTargetIntent`), so a stray Send waits for the
  current Manager instead of landing there. Any stop keeps the words and says so; text edited while moving is not sent.
- **Phone:** the bar sits in the composer, above the draft chips, so it shows under every view and above the maximized box.
  Its button acts on the touch's lift (`LIFT_CONTROLS`, with the action row) and keeps the keyboard up. **Desktop:** in the
  dictation column, above the draft chips; a column under 420 px uses the short numbers, and the button drops under the words.

Code: `static/older-manager.js` (the decisions and the paint), `older-manager.css`, `olderManagerView`/`renderOlderManager`
(`app.js`), `olderView`/`renderOlder` (`m.js`), `currentManager`/`openCurrentManager` (`sessions.js`). Activation: a guarded pane-server restart, then a desktop and `/m` page reload.
Checks: `older-manager.test.cjs`, and the `older-manager` and `phone-older-manager` suites.

### ▾ Running: what is running, at the top of the dictation pane (desktop and `/m`)

What is running, without opening Programs (Dan, Manager-Session-305): a small section of its own at the very top of the
dictation column, under its title, apart from the box. Its header, **▾ Running · N**, folds it to that one line (▸, with
the counts by kind; remembered in this browser). Under it, one small entry per running item, by name, each a small rounded
box (a program with a progress line gets a second line for it, below): **full
programs** (orange), then **quick programs** (yellow), then freestanding **quick workers** and **fork workers** (blue) and
**forklifts** (violet). Managers are never listed, nor Other rows. **Running** is Programs' own *Running now*: at least one
session busy or waiting (a background wait on a worker or a shell, an OpenCode Conductor's own shell included), in it or
under it. New entries append at once; an entry absent from live reads for 30 seconds drops off. Existing entries keep their
place, including one that returns during the hold, and take their latest data while listed. On desktop, the right of each entry's first
line says *busy*, *waiting* or the counts. On `/m`, the name fills the width beside the spark bar; the activity span,
status, marks, reports and **⋯** sit together below it, followed by any progress and note. The section has a
height of its own (2026-11-26, Manager-Session-331): a draggable bar under it sets it (remembered), the lines scroll inside
it, and the strip emptying, refilling or hiding never moves the box below; folded, it is its header line and the bar goes.

- **Hover the time widget** just left of a desktop entry's name for its Programs details: the name, handle, kind,
  Manager Session and session count, first and last turn, then each active session and what it waits on. The widget
  highlights on hover; crossing the row's name or body opens nothing. The spark gauge keeps its own rollover.
- **Click** a line to open its one active session in the Conversation pane (shown if it was hidden), or the Conductor when
  several are active (a freestanding tree: its lead). An entry gone idle meanwhile says so on the header.
- **★ / 📌**, beside an entry's activity status, show its current program or freestanding-session star and pin, in both
  lists. An existing session note has one yellow, ellipsized preview line below progress; no note means no extra line.
- **📑 HTML reports**, beside those marks, appears only when the program's card has report items. Hover on desktop
  or tap on touch for the same report list as Programs and the card's Reports section (above). Its pop-up is separate
  from the row's Details card, in the visible document even when its inventory frame is hidden. Opening it never
  opens the row's conversation. Reports ride the existing card snapshot and progress requests, with no new poll or store.
- **⋯**, always visible on every Running and Recently finished entry, opens the same menu on the desktop and phone:
  **Details**, **View session**, **Star / Unstar**, **Pin / Unpin**, **Show in Programs**, and **View note** for an existing
  session note. Programs also offer their Programs pane's own **Seal**, **Seal and accept** where its record says finished,
  **Seal again**, **Finish** or **Unseal**, as applicable. The same queue, availability rules and Unseal / restore-star
  behavior apply; a freestanding worker has no seal. Queued, Cancel, Sealing and refusals use the program's original status
  line under the entry. A choice, Escape or an outside press closes the menu; arrow keys move through it. The phone's
  press-and-hold opens this same menu, not another one. It opens just below its own ⋯, right-aligned and kept inside the
  pane and viewport (above the button when there is no room below). Its width is capped at 360 px or the available pane
  width, whichever is smaller; a long title wraps. Items highlight on hover and keyboard focus.
- **☑ Select** in a program's menu starts bulk selection with that program ticked. Tick other program entries in either
  list (or tap their main area while selecting), then use **Actions ▾** above the list: **Star**, **Unstar**, **Pin**,
  **Unpin**, **Seal** or **Seal and accept**, each counting just the programs it applies to. These are the Programs pane's
  existing selection, checkboxes and action bar, hosted here, not another implementation: Unstar has its exact **Undo**,
  and a seal batch has its queue progress and **Cancel**. **Select none** keeps the mode; **Done** clears it. Selection
  survives repaints, folds and an entry moving between Running and Recently finished; a count names selected programs
  not currently shown. Bulk selection is program-only; freestanding workers keep their individual Star and Pin actions.
- **Token gauges (2026-11-26, Manager-Session-332):** at the left of every line, a tiny bar chart of that entry's tokens over
  one range: a bar per time bucket, stacked by seat role, **every running gauge on one vertical scale** (the largest bar of any running entry
  listed is the full height, so a bar a tenth as tall is a tenth of the tokens; tokens with cache reads, as the Tokens pane
  counts them). Over the list, their **key**, one line that never takes the list's room: a swatch per seat role that has a
  pixel in some gauge, the most drawn first, as many as fit and *+N* for the rest (the Tokens palette, pinned per role so a
  role keeps its colour; the pane's own red-brown for *role unknown*), then the **range**: 1 h, 6 h, 24 h (default), 7 d or
  30 d, remembered (`pane_running_gauge_range_v1`). **Hover the key** for every role drawn with its colour and tokens, and
  the scale (*full bar = 657 K / 1 h*). The bucket is automatic: the widest that still
  gives twelve bars (5 min, 15 min, 1 h, 6 h, a day). **Hover a gauge** for its numbers (the entry, the range, the largest
  bar, the total by seat role and, beside each role in the card's free room, a bar of its tokens split by model, as long as
  its share of the largest role, with the models' key under them; a pane server from before models shows the roles alone); the time widget keeps the Programs rollover. A program is matched by its handle and is the
  Tokens pane's own program row; a freestanding entry (a quick worker or fork with everything under it) by its sessions; a
  standing agent (the inbox agent, the allocator) is its whole lane, every session of it in the range. No tokens in the
  range is an empty gauge (its baseline alone), never a bar; an entry the ledger does not hold has a dashed baseline and says
  why on hover (*not in the ledger yet*: it started after the ledger's edge; or *not matched*). It is not a histogram: it is
  a bar chart over time. One request serves every running gauge (`POST /api/tokens` asked with `gauges`, `pane_tokens._gauges`: the
  view's own fold by program and seat role, given whole, about 20 to 60 KB, kept until the next ledger build) and it follows
  the ledger as the Tokens band does (`tokens-core.js` `nextCheck` on `PROBE`: a small check when one is due, the gauges read
  again only when the build changed). It has no timer of its own (the strip's tick drives it), so folded, empty, hidden or
  with the tab away it asks nothing. A pane server from before the flag: the key says it needs its restart.
- **First to latest activity:** between the sparkline and the name on desktop, or below the name on `/m`, a smaller time span shows how long the entry
  has been going, or how long it took: `2w 3d`, `3d 7h`, `7h 30m`. It floors both units and always keeps the second unit at
  or above an hour (`2w 0d`, `3d 0h`, `1h 0m`); under an hour, whole minutes (`30m`), under a minute, `<1m`.
  The time is right-aligned in a fixed `9ch` box, wide enough for practical spans such as `88w 6d` and `23h 59m`.
  Each number and unit share a distinct theme-relative tone: weeks in brighter soft red, days neutral gray at full opacity, hours softer, and minutes (including `<1m`) clearly fainter.
  Unknown endpoints keep that box empty, so names still line up. The gauge column reserves the widest current canvas
  across running and finished entries, including rows without a gauge; the finished section's rows share the running
  rows' left edge. It uses the listed sessions' existing `programFacts`: first activity
  (creation when the first is unknown) to latest activity, never a clock ticking to now or a seal time. A freestanding
  worker includes its subtree. The sparkline stays at the far left, and progress still starts under the name.
- **Where it reads:** nothing of its own. Once a second it reads the sessions frame's Programs list
  (`opcSidebar.running`, `sessions.js` `runningItems`: the same rows, reads and activity map as Running now) and repaints
  only on a change. After the first live read, missing or loading reads keep the displayed list and its gauges; only a live
  read can remove an entry after the hold. While it reads, OpenCode's two-second activity lane keeps running even with Programs
  hidden. The desktop strip is Claude mode only; it hides itself on the legacy OpenCode surface, before the first live read,
  and says *paused* while Programs shows 📦 History. The phone's **Running** view reuses this same component and data below.
- **Under a program's name** (after the controls on `/m`): its Conductor's rough progress from the program's 📇 Card, written at each
  worker return, as wide as the entry so the name and the progress each have the whole width: a small bar and the number when the line starts with a percentage, else the line's words, ellipsized, then
  how old it is (`· 40m`); hover for the whole line, its writer and its age. It comes from the card's `progress` through
  `GET /api/program-cards/progress?cores=…` (`sessions.js` `loadProgramProgress`), asked on the sidebar's ten-second clock
  only while the strip has read this list within fifteen seconds and only for the active programs; a pane server without
  the route answers 404 and is asked again in five minutes. Nothing computes or interpolates it.
- **A program's shape, in its pinned card** (a tap on `/m`, **Details** on the desktop; never a hover): its lines as rows,
  each leg a bar coloured by its status (done green, continues blue, partial orange, failed red, superseded grey, running
  violet, dispatched light grey), its Conductors' tenures as dashed ticks, a time axis in local time, and one line naming
  what is open now; hover or long-press a bar for its leg, socket, status and times. Its head line ends `as of HH:MM`, the
  time of Meta's answer, so a slow or failed re-read shows. `static/program-shape.js` draws it by hand as SVG (no library)
  from `GET /api/program-shape`, which the sessions frame reads (`opcSidebar.programShape`) when the card is pinned and,
  while it stays pinned, again from the strip's own repaint of that card only when the program's facts changed in that
  Programs list read: never on the strip's one-second tick, one read at a time, the drawing replaced in place (a failed
  re-read keeps the last one). The strip itself still reads no server, and closing the card forgets it.
- **▾ Recently finished, under the entries past a dotted line:** full and quick programs and freestanding quick workers,
  forks and forklifts, with nothing busy or waiting now, last active within the window chosen at its right (1 h, 3 h, 6 h, **1 d**
  default, 3 d; remembered, `pane_running_recent_range`), newest last activity first, as many as the *show* choice left of the window (1, 3, **5** default, 10, 30, 50, 100; remembered,
  `pane_running_recent_count`; *5 of 41 in 3d* when more fall in the window), so an entry that drops off the list is still
  there to find, while the running count stays plain. The section sits well apart from the entries on a very mild red. Each is a dashed box: the same first-to-latest activity span before the name, how long
  ago it was last active, and for a program on a second line its card's last progress line (often a final *100% · waiting on Dan*). At its
  left, the same token gauge uses the **range selected in the gauges' key**, ending at **that entry's last activity**,
  not now: choosing 1 h shows its final hour. Finished gauges share their **own** vertical scale, separate from running,
  so a large finished program cannot flatten the live charts. The shared role key includes both lists; hover a finished
  gauge for its exact end time, tokens by seat role and per-model bars, as for a running gauge. The route already accepts
  fixed windows (`gauges: true`, `from`, `to`, `bucket`): one cached answer per distinct end and range, read serially with
  the existing running request, revisited on a new ledger build, only while the finished rows show. A failed or unsupported
  read leaves a baseline (or the last good numbers); it never substitutes the live window or breaks the strip. Hover
  and click as for a running entry (its newest Conductor, or the freestanding worker). It folds on its own (remembered,
  `pane_running_recent_open`), appears only when an entry was last active within three days, and never repeats an entry
  the list still shows, its 30-second hold included. From `opcSidebar.recent` (`sessions.js` `recentItems` /
  `recentPrograms`: the already loaded finished programs by `programFacts.activityAt`, merged with quiet freestanding trees and flat quick
  rows from the same loaded inventory). An unknown last activity is omitted. All kinds share one newest-first order and
  the same show count: with All selected, five newer workers can occupy the default five ahead of an older program.
  Program progress lines are asked with the running programs'; workers need no new read, poll or server source, and the
  existing finished-gauge matching already handles their `ledger.sessions` trees.
  The kind button immediately left of Hide sealed cycles **Programs → Pinned → Favorites → All → Programs**,
  on desktop and phone. Programs keeps full and quick programs; Pinned reads the existing 📌 Pin mark and Favorites the
  existing ★ star, including marked freestanding workers, not just programs. The choice is remembered on this device
  in the same `pane_running_recent_programs_only` preference (old `true` stays Programs; old `false` or no choice stays All).
  **Hide sealed**, between that button and the count dropdown, is off by default and remembered on this device
  (`pane_running_recent_hide_sealed`). It hides programs with the existing sealed marker, including lost or missing seal
  records, before the show count is applied; the summary counts only matching rows. The header can wrap on a narrow pane.
  Marks are read before filtering, then the window and show count apply, so newer unmarked entries cannot hide older
  matches. An empty filter keeps the section and button available, with a line saying what has no matches; its hover
  and accessible label name the current filter and the next click. Mark changes and late-loading marks follow the
  existing repaint. Cycling never clears bulk selections; hidden picks stay counted. Running itself is never filtered.

Code: `static/running-strip.js` (`mount`, `spanText`, `progressParts`, `ageText`, `recentView`), `running-strip.css`,
`runningItems`/`openRunning`/`recentItems`/`loadProgramProgress` (`sessions.js`; each item's
`ledger` and `started` are the gauges' keys, `firstAt` and `lastAt` are the activity span's seconds, and `progress` is the card's line), the progress route
`GET /api/program-cards/progress` (`pane_program_cards.progress`), the bar `columnDivider` (`app.js`); the gauges are `static/running-gauges.js`
(`matchEntry`, `gaugeBars`, `sharedScale`, `barPixels`, `roleColor`, `finishedRequest`, `mount` with `fit` and `keyCard`) on `tokens-core.js`. Activation: one guarded pane-server restart, then a desktop and `/m` page reload. Checks: `tests/running-strip.test.cjs`, `tests/running-gauges.test.cjs`, the
progress route's cases in `tests/test_program_cards_routes.py`, the
`Running strip:` cases in `tests/claude-live-sessions.test.cjs`, the gauges cases of `test_pane_tokens.py`, the Running
section's checks in the `claude-manager` suite and `--suite running-gauges` (the page's own markup and styles: every bar
pixel for pixel, the key, the range, the hover, and that nothing below the section moves).
The finished gauges, activity spans, entry menus and hosted bulk selection use the existing routes unchanged; they still require a guarded pane-server restart followed by a page reload to serve the updated static snapshot. `node --test transcription-pane/tests/running-menu.test.cjs` checks the adapter's
delegation, and browser `--suite running-menu` drives both device layouts against the real Programs and marks owners:
single actions, shared selection, exact mark batches, Clear / Undo, the seal queue's progress / Cancel / refusals, and
menus in the visible document while their source frame has no size.

### Claude accounts: new-work default and separate full restart

**Renew a Claude sign-in.** An amber warning flashes in the desktop title bar and phone header from
three days before the named login's unchanged earliest cutoff, even with Usage closed or Chat showing.
The warning shows the early cutoff and final date in UTC and links the
[renewal steps](https://workflowy.com/#/a1b2c3d4e5f6).
Tap **Renew ‹label›**. The form and **Open authorization for** link show that label's email when
available, so you can open the link in the intended Claude account before pasting the code into
the private field. The same flow signs an already signed-out account back in; no account switch
is needed first. Closing the form, an unknown reading or a successful reply on its own
does not clear the warning: a fresh, verified date for that login must move outside the warning
window. With reduced motion the warning stays bright without flashing. Send, drafts, the new-work
default and running sessions are unaffected.

The same headers show a separate violet warning starting fourteen days before the annual token's
**estimated deadline** (365 days after the recorded mint, not a provider expiry reading). Its faint
glow grows each day and turns into violet flashing in the final 48 hours, or stays bright and still
with reduced motion. The account, credential type, dates and actions are named in each warning.
Tap **Renew annual token** beside the named warning. Only a fresh reading of a newer annual
revision for that label, outside the warning window, clears it. Closing the form or renewing the
monthly sign-in cannot clear it. With no warning, choose the label in desktop **Usage** or phone
**Context → Claude Max** and tap **Renew sign-in** or **Set up annual token**. **Stored locally**
confirms capture, not account identity or working model access, and does not renew the monthly sign-in.

**A revoked annual token** — the provider no longer accepts the stored token — shows a bright, steady violet
warning in the same headers **at once**, with no five-minute wait and regardless of its estimated deadline.
It names the label, says new work uses that account's verified monthly sign-in, and gives the re-mint command
`oc.sh claude_accounts setup-token ‹label›`; **Renew annual token** opens the same browser link and private
paste flow, never a second one. The label's **Usage** / **Context → Claude Max** status line says the same, in
place of **Stored locally**. Closing the form, renewing the monthly sign-in, or another reading of the same
annual revision cannot clear it: only a fresh, newer annual revision clears it, and an older one cannot rearm
it. `annual_enrollment.status` supplies the `revoked` phase with the unchanged revision, mint and estimated
deadline, plus that warning prose. Code: `static/claude-renewal.js`.

**Five minutes first (Dan, 2026-11-23).** Every one of these boxes, monthly and annual, desktop and phone,
including **sign-in health unknown** and **annual token status unknown**, appears only once its condition
has held for five minutes without a break, and goes as soon as it clears. One failed, slow or stale
account read (a pane or Claude host restart, a phone network gap) shows nothing. A fresh reading that a
login is already signed out or ended, that an annual token was revoked, or that an annual token is past its
estimated deadline, shows at once. The wait belongs to the page, so a reload starts it again.
`oc.sh claude_accounts status` gives
the Claude host 5 s for its running-account counts; a slower host reads as *Running accounts unavailable*,
never as unknown sign-ins. Code: `GRACE_MS` in `static/claude-renewal.js`, `HOST_STATUS_BUDGET` in
`scripts/oc_claude_accounts.py`.

**💾 The backup box.** On desktop, a compact one-line amber **💾 Backup needs attention ▾** item appears
in the title bar to the right of the pane toggles—taking no vertical space and never pushing the panes
down—when `oc.sh backup status` has been red, or History's 15-minute capture failed or stale, for five
minutes without a break; clicking it expands the full amber **WSL backup needs attention** details
(the problem lines, "and N more", and `oc.sh backup status`) in a fixed overlay over the panes, and
clicking again, clicking away or pressing Escape closes it. On the phone (`/m`), it joins the one-line
**⚠️ N warnings ▾** strip under the header, even when it is the only warning. Tap for the original
cards in a scrollable overlay over the panes; tap again, tap outside or press Escape to close. Either way it
reports no good run since a time, an alarm latched (check the sources, then `oc.sh backup ack`), a verify
that failed or is overdue, or a Library copy missing, names the one command `oc.sh backup status`, and
goes at the first good reading. A failed or late reading shows nothing; the Windows watchdog covers WSL
itself being down (`docs/backup.md`). The page reads `GET /api/backup/status` once a minute
(`backup_status.py`: the two `oc.sh` children, bounded to 60 s, a good reading reused 45 s); code:
`static/backup-warning.js`; checks: `node --test transcription-pane/tests/backup-warning.test.cjs`,
browser `--suite backup-warning`, `tests/test_backup_status.py`.

**🧬 The runtime-compatibility item.** The third compact title-bar item (all three mount through
`static/titlebar-item.js`): on desktop a one-line amber **🧬 Runtime compatibility needs review ▾** button to the
right of the 💾 backup item, taking no vertical space; on the phone (`/m`) one more row in the
**⚠️ N warnings ▾** strip. It appears as soon as `oc.sh native status` has anything open—an unknown native item,
a service holding names its declaration does not account for, or an installed runtime binary with no conclusive
check—and clicking it expands one line per item (four at most, then "and N more") plus the one command
`oc.sh native status` in the same fixed overlay. The page reads `GET /api/native/status` once a minute
(`native_status.py`: one `oc.sh native status --json` child off the request thread, run through the newest
published `scripts/oc.sh` so the inventory is the newest one, a good reading reused 45 s). It shows at the first
good reading with items, keeps showing through a failed read, and hides on a good empty reading or after three
missed polls in a row, because unknown is not a problem. It informs and never acts: no button, link or form of
its own, and nothing is refused for it. Code: `static/native-warning.js`; checks:
`node --test transcription-pane/tests/titlebar-item.test.cjs transcription-pane/tests/native-warning.test.cjs`,
`tests/test_native_status.py`, browser `--suite backup-warning`.

`GET /api/claude/accounts` includes both separate readings. One guarded JSON `POST` route
(`/api/claude/account-renewal`) carries each explicit start, paste or close. Pending flows live on
the server in memory. The browser does not store or redisplay the paste or receive the annual token.
No host restart is required for this pane feature; after approval, activate with the usual quiet
pane restart and page reload.

**Use ‹label› for new work** changes only the default for new native generations, immediately,
without waiting or restarting. Running processes keep their actual login. The account ring is labelled
**default for new work**, and **Still running on …** reports the host's actual process-account counts.
Session rows and phone Manager-chip hover show their recorded generation login, never the selector.
Quota viewing is independent. A pending or historical full-restart receipt does not disable Use.
`POST /api/claude/account-default` takes exactly `{schemaVersion:1,backend:"claude",account:"‹label›"}`;
it runs `oc.sh claude_accounts use LABEL --json` once. Lost replies read status only, never resend.
An older host requires activation; this action never falls back to restart.

Dan's Claude Max accounts live in native login folders — the default `~/.claude` plus one
`~/.claude-‹label›` per enrolled extra label; `scripts/oc.sh claude_accounts` owns the
label → folder mapping and the selector (its `status --json` supplies the active label, the epoch and the
public identity). The app offers every label that status reports and one durable operation:

- **Phone → Context → Claude Max:** tap any enrolled label (**Personal**, **Work**, a third label …) to
  view that account's own weekly and Fable-weekly percentages
  used (a missing weekly window shows as unknown) and the countdown/time to each
  reset, plus its banked reset count, next expiry and banked list's as-of time. Desktop and phone
  show these for the viewed label, including either inactive account; viewing adds no provider poll.
  The button, viewed heading and switch actions show that label's own email when available.
  The **green ring** stays on the default for new work. Viewing another account gives its
  button an **orange outline** and a large orange **NOT the default for new work** heading above its quota.
  A changed default (from the app, CLI or Manager) moves the quota view to it on the next status read;
  ordinary polls preserve a deliberate comparison. Viewing never switches, even while another switch waits.
  Both providers' stale readings have a separate boxed **18px orange warning** above their numbers,
  using the same orange as an inactive comparison; both notices remain readable together. GPT's foot also says stale.
- **Desktop header:** the same active label/email and read-only account buttons, behind the header's **Usage**
  (collapsed by default). Tapping an account opens **Quota & switching**, with that account's readings and the
  separate action buttons. The same Usage group carries a read-only **Neon** block, painted from the same
  already-fetched named-Claude quota response with no request of its own: each Neon account's room left with
  its source and age — a native last reading, a dated hand reading, the pooled estimate (marked as not cash
  and not one account's balance), historical, or unknown — plus its reset and the next hourly native read.
  An operator-declared attribution is shown with its label and declaration time, marked as not native
  identity verification, and the block shows the explicit operator steps (`agy acp --login` to sign in,
  then `oc.sh subscriptions use neon:‹label› --mode record` to record that label). A historical or
  passed-reset window keeps its last observed percentage and time, marked as such, never as current room.
  Missing or old-server data stays visibly unknown.
- **Move everything now (restart) · ‹label›** is the separate full-restart action, including when that
  label is already the default but older processes still use another login. No
  confirmation dialog. It restarts the host once genuine Claude work is quiet. Proven observation-only
  timers, quota sleeps and session/socket doorbells are listed durably and ended rather than waiting
  out their deadlines.
  Unknown/mixed tasks, real commands/tests/exports/edits/Agent work and input/ownership ambiguity
  remain holds; the waiting detail names the actual owner/task/reason.
- **Cancel switch** is available throughout the wait, including after a page reload. It ends that
  queued operation as **cancelled**, leaves the login unchanged and immediately re-enables Switch.
  Once old-process stopping/closing begins, cancellation is unavailable and the UI says it is too late.
   Running Claude sessions retain their original login until the explicit full restart. Historical restart
   receipts describe that operation only, never the current default or proof of fleet migration.

The explicit Switch posts `{schemaVersion: 1, backend: "claude", account: "‹label›", operationId}` to
`POST /api/claude/account-switch` — a label and this tab's operation id, never a path, credential or
command. The pane starts the existing queued guarded restart
(`oc_claude_restart.py --_worker --account ‹label› --close-idle --resume ‹current Manager UUID›`) and
reports the canonical `claude-restart/1` receipt: **waiting** for work to settle (only typed pre-stop
transients retry every 15 s) → **switching** → **starting**/**recovering** → **‹label› active** only
with the requested destination and exact ready service. **Restored** means failed switch/verified
old service; **recovery_required** gives `claude_restart.sh --recover ID`; refused/failed/cancelled
retain their real partial effects. A label, exit code or log alone never proves success. The selected
ring, usable host, Manager readiness and notice delivery are separate. Already selected is a
zero-spawn shortcut with service unchecked, not a healthy restart receipt. The newest host-registered Manager
receives one exact-receipt recovery-index notice after a verified switch, reconnecting if needed. The index
has one report per affected program with current-Conductor routing on either backend, plus separate Manager,
standalone and unresolved sections. Watched workers are untouched; waiter exit0/idle is not accepted completion.
Missing Manager or Workflowy publication never holds switching: the local queue/notice retains pending versus
confirmed status and stable page/message identities. No leaf is independently resumed. Partial stop/failure
receipts survive timeout/reload/retry. Post-stop failure notices become due only after service is
verified back; pending is not delivered. Plain successful restart/resume sends no turn by default.

The operation is written to
`~/.local/state/opencode-companion/transcription-pane/claude-account-switch.json`, so a lost reply, a second
tab or a pane-server restart reads that same operation instead of starting another. Lifecycle truth
stays in the engine's existing `observer_recoveries` row, not this pane projection. Unknown evidence
remains query-only/reconcilable even if the pane died after spawn before saving its PID. GET never
starts recovery, selection or retry; CLI recovery by the displayed ID is supported, with no new
recovery button or confirmation. Earlier IDs retain
their receipts after subsequent switches, so an old retry cannot create another restart.
`GET /api/claude/accounts` reports the labels, the public identity (email/plan) and the operation;
`GET /api/claude/account-switch[?operationId=…]` reads it. Cancel posts
`{schemaVersion:1, backend:"claude", operationId}` to `/api/claude/account-switch/cancel`.
A per-operation durable gate and interprocess lock arbitrate **cancelled** versus **stopping** before
the first old-process close/stop; cancellation does not race a process signal inferred from log text.
The waiting worker observes cancellation and exits quietly. Earlier operation IDs cannot cancel a
newer operation. All routes use the same origin policy as the
rest of the pane (`_claude_origin`), so the phone through the Tailscale Serve origin and the desktop on
loopback behave the same, and no login-folder path or secret ever reaches a browser. The phases are also
dispatched as a `oc-account-switch` document event for a page that wants to refresh its Claude rows.

`GET /api/usage?account=‹label›[&refresh=1]` reads any enrolled label's own quota without selecting it
or reading/renewing GPT credentials. Only the account panel's deliberate **Refresh** adds `&renew=1`:
when the token is expired or within five minutes of expiry, `oc_usage.py` runs that account's native
Claude Code `-p /context` with sanitized account-local auth, safe mode, no MCP/tools and no saved session.
It uses Claude Code's own renewal lock/CAS, not our own credential writer or OAuth POST. This local command
uses **zero model turns/quota** (verified on 2.1.300); missing/failed renewal says **LABEL needs login**, never
opens a login or changes the default/running sessions. Opening, account taps, polling and `refresh=1` alone
never start it. There is **one bounded background cache per Claude login**: the
default `/api/usage` of the active label and that label's named view share it, so the active account's
endpoint is read once, while GPT has its own independent cache (a Claude backoff never holds GPT back,
and a GPT read never reads Claude). A primary quota 429 keeps the last good windows visible with their
provider age, a quiet note and `retry_at`; no poll — `refresh=1` included — starts a read before that time.
A banked-only 429 has its own shared retry time: the last banked list stays labelled historical while
healthy quota can still refresh. The
browser preloads every enrolled label without forcing, labels the age and rejects another account's
response. Missing windows/reset times stay unknown; a passed reset does not show an old percentage as
current. Phone banked Claude resets are explicitly labelled **active account**, independent of the
quota view toggle.

Every `/api/usage` answer — a named label's view and the default view alike — also carries an additive
`neon` block: `{accounts, generated_at, refreshing, error, next_read_at}`. Each account reading has its
operator label/identity, an `active` that may reflect the operator's own declaration but never a native
identity check (unknown stays `null`), binding, plan,
`ok/status/stale/source/observed_at/age_seconds/error`, its normalized
windows, and typed `provider_data` (`measurement` native | manual | pooled_estimate | unknown,
`observation_state` current | historical | pooled | missing, `expired_windows`, `observed_windows` with
the original normalized windows before passed resets are cleared, `manual_reading` with the
original source clocks, `reset_sources`, `next_read_at`, and `attribution`
`{kind: operator_declared | native_verified | unknown, label, declared_at, identity}`). One shared batch
serves every view; `generated_at`
dates that local batch and never a quota observation, and a readback re-projects each account's own clock
so a cache refresh cannot make an old reading look current. A historical or passed-reset window keeps
its last observed percentage with its own time, marked historical and current room unknown; it is never
relabelled current or assumed refilled. `renew=1` never reaches Neon; a Neon failure
is nested in `neon.error` and never fails Claude or GPT. Registry paths, transcripts, credentials and
provider tokens are not browser fields.

When the shared usage reader supplies an annual fallback for that label and enrolled revision, desktop
**Quota & switching** and phone **Context → Claude Max** identify the Claude Code rate-limit frame and its
actual observation time. A valid frame shows weekly use and reset, and a short window only if supplied.
After 120 seconds or the window's reset, that figure is unknown. Fable, spend, caps and banked resets
are monthly details: retained figures keep their own observation times, or show unknown if absent.
Banked resets show their count and next expiry on the banked list's own clock, independently of
the monthly quota status; a retained, hour-old or rate-limited banked list is labelled stale.
Expired grants no longer count, and a missing list is unknown, not zero.
Native overage is provider state, not a dollar balance. The monthly sign-in warning
and its private action still apply. This changes neither the default for new work nor the measured
session context gauge.

`scripts/oc_usage.py` also shares that endpoint snapshot/backoff with CLI readers under an identity-keyed
interprocess lock (`$XDG_STATE_HOME/opencode-companion/claude-usage/`, default `~/.local/state/…`). Ordinary
quota TTL is 120 s, banked resets 1 h (their own age is shown); deliberate Refresh / `oc.sh usage --account LABEL --refresh`
can renew the due login and refresh both. Automatic force reads use `--refresh-only`, keeping the existing 30 s
request minimum without a native spawn. A local expiry check never stamps a request attempt, and a renewed login
is read immediately rather than replaying that error through the 120/30 s gates. A 429 honours `Retry-After` (seconds or HTTP date), else
waits 2 min, growing to 30 min on repeats; no reader bypasses the failing endpoint's gate. Quota is read
first, so banked-reset throttling cannot starve it. `requests.jsonl` there records actual
endpoint attempts, account label, parent caller and status only (bounded 1 MiB, no credentials or bodies).
Activation: guarded pane-only restart, then reload desktop and phone pages. No Claude host restart
is needed for view/cancel controls alone. Observer retirement/recovery notices require a separately authorized
guarded Claude-host restart to load the new host Python; these repository changes do not activate it themselves.

## Teams message breaks (Ctrl+M)

Ported from the TypingMind widget, for marking pasted or dictated Teams messages before Refine and Send.
**Ctrl+M** anywhere on the desktop pane, not only in the box (or ⋯ → **🗨 Teams break** under it; on the phone page,
⋯ → **Teams message break**) opens a small popover over the box with the speaker already chosen; **Enter** inserts, at
the box's cursor (never for a box a Reply or Edit Note window covers):

    ===MESSAGE_BREAK===
    Speaker: ‹name›
    Date: ‹date›
    Comment: ‹one line›          (only with a comment; several lines: "Comment:", then each line indented four spaces)
    ===END_BREAK===

No newline is added before or after it; the cursor lands just after it, and Ctrl+Z takes it back. With two
active speakers the popover preselects the one **not** used last, so a two-person thread is Ctrl+M, Enter each
time; with three or more, the first whose name contains "dan". **1–9** or the arrows pick another speaker,
**Ctrl+Enter** inserts from the comment (plain Enter is a new line there), **Esc**/Cancel closes without
inserting; while the popover is open no key reaches Send or Refine. The comment always starts empty; the date
persists (today when unset). **Speakers** (in the popover, open by itself while none is active): ten slots, each
a checkbox (active in this thread) and a dropdown of known names with **＋ Add new…**; × deletes a known name.
Settings are browser-local under the widget's key names (`teams_message_speakers`, `teams_message_active_speakers`,
`teams_message_date`, `teams_message_last_speaker_index`, `teams_message_known_speakers`), per origin (the phone
over Tailscale keeps its own). Refine's default system prompt keeps these
blocks verbatim; a saved system-prompt override needs **Restore default** (or the same rule) to get it.

`static/teams-break.js` / `teams-break.css` are self-contained: they attach to any `data-teams-break` box and
`data-teams-break-for="‹box id›"` opener, and insert as the box's ordinary input, so the page's own draft
saving runs. Activation: a guarded pane-server restart, then a page reload.

## Which session

The **CodeNomad Session Watcher** extension (`../chrome-extension/codenomad-session-watcher/`) reports which
session CodeNomad has open; the pane follows it (green). Pick a session by hand from the dropdown to pin it
(amber). If the watcher goes quiet for 45 s, the pane keeps the last known session and shows it red, and Send
asks first. A session whose agent isn't `manager` also asks first.

## Persistent selected-tool inspector

With CodeNomad Session Watcher **0.1.11**, click a CodeNomad tool header/argument preview to inspect it;
the separate **Toggle** keeps native expand/collapse independent. Right-side **In / Out** labels also show
raw stored snapshot sizes for unselected rows.
The pane shows the latest deliberately selected call while CodeNomad's live history stays visible. Full
available stored input is above output, with two independent scrollers and a movable internal divider.
Drag the separators, or focus one and use Up/Down (5% steps), Home/End. The outer separator shares height with
dictation. The inspector appears with the first deliberate click and is never collapsed (round 9a):
the next click replaces the call; **✕ clear**, or opening a different conversation, empties it (Claude mode keeps the empty column). Left of
✕ clear, a **☆** stars the held call: the same star as its bar's ☆ in the conversation beside it (the frame's
`opcDesktopView.starOf` by the held callRef, set through that frame's item-stars client), so the two light together;
a call held from CodeNomad or another tab that the conversation does not show has none. Its thin head row names the tool and the call's start time in Eastern time,
`2026-10-18 23:52:07 ET` (OpenCode `state.time.start`, Claude record time), then `· took 1m 23s` when the
stored records carry its end too (OpenCode `state.time.end`; Claude: its result's record time, on the host
feed the arrival of the frame carrying its result, so measured from the call's shown time, which on the host is
its message's start); an unsettled selected call shows a ticking `… since call · no result recorded`
instead (stored state alone is not proof that its process still runs). The stored duration
(`opcToolReading.callDuration`) stands on every completed collapsed tool bar, desktop and phone, just left of
its In/Out sizes: each call in a conversation page carries `time`/`resultTime` exactly as its snapshot states
them (Claude reader, host feed from the rows in hand, OpenCode part times), so no bar reads a snapshot for it.
Unfolding it shows the source details, read status and **refresh**.
On small windows the page can scroll rather than squash dictation or the reading regions to nothing.
No incoming selection steals focus.

**Diff.** A held source edit (Claude Edit/Write/MultiEdit, OpenCode edit/patch/write) opens on its recorded
change, above Input and Output, in the shared IDE-style diff reader (`static/diff-view.js` with the vendored
highlight.js; the phone uses the same one): line numbers exactly as recorded, red/green −/+ rows, syntax colors
within the recorded hunks, each file's path, status and +N −N. Its own controls carry **Layout** (Auto is side by
side when the Diff is at least 900 px wide, inline when narrower; Inline and Side-by-side override it until the next
deliberate Inspect) and, past the first 2,000 lines, **Show all**. The data is the snapshot's own `diff` field,
normalized by the pane server from what the backend recorded (Claude `structuredPatch`, OpenCode
`metadata.files[].patch`; on the OpenCode mailbox read it sits beside the raw part): the browser parses nothing,
adds no request and costs no tokens. Instead of a diff it says what is true: a pending, failed or unreadable record
is labelled; an OpenCode write shows its new content under *new content; previous content not recorded*; a shell
call says *Shell command; no structured edit diff recorded (it may have edited files).* (alone: a diff with no files
shows no Layout/Wrap/count row); other tools show no Diff
region. Raw Input/Output, their Copy and sizes are unchanged. The Diff scrolls inside its own share of the panel
(at most 55%); a changed diff waits while text in it is selected. It arrives after a guarded pane-server restart and a page reload once the running snapshot contains the commit.

Raw OpenCode V2 results are stored in `state.content`, not CodeNomad's normalized `state.output` field.
The reader preserves text blocks in order as plain text, retains non-text blocks as readable JSON,
distinguishes empty content from unavailable output, and uses legacy `output` only when `content` is absent.
Browser-reader updates activate with a guarded pane-server restart, then a pane page reload; they do not require an OpenCode or extension restart.

New calls, native row remounts, virtual scrolling, completion, heartbeats and followed/manual session changes
do **not** close or retarget it. Only another deliberate Inspect click replaces the held identity. It retains
origin, workspace/instance, session, message and part IDs separately from Send's target. Inspection never
changes model/thinking, transcript/draft/originals, Refine prompts or conversation context. Send/Refine hotkeys
are suppressed while focus is in the inspector or its outer divider: return to dictation for hotkeys, or
use the deliberate Refine/Send buttons. **Pretty JSON** is independent for input/output and defaults ON
after each page reload; preferences are page-local and survive new selections. OFF shows the exact held raw
text. **copy raw input/output** always copies that original snapshot, not display formatting (even while a
text selection defers repaint). Manual browser selection/copy uses the displayed text.

Input/output also have independent **Readable text** checkboxes, default ON after every reload (page-local,
never saved) and enabled only while that region's **Pretty JSON** is ON. Clear multiline/tabbed JSON string **values** become bordered,
lightly shaded, pre-wrapped plain-text document blocks at any nesting depth, with array indexes shown.
All keys, structure, duplicate keys, ordinary scalars, numeric lexemes and exact trailing prose remain;
keys/simple strings are not decoded. Exactly one string layer is decoded: an intentional literal `\\n` after
decoding stays literal. The caption visibly says **reading view (not JSON)**. Empty or unavailable text gets
no reading caption. Raw snapshots/Copy never change. Toggling either option restores pretty/raw without
fetching or retargeting.

Readable text also renders **Markdown**, display only, through the same local Marked + DOMPurify path as the
history viewer (source HTML escaped, images as text, safe links). Three places qualify: a decoded JSON string
value, the prose suffix after a leading JSON value, and a whole non-JSON input/output (e.g. a Workflowy node
read or Dock render). A Workflowy read with numbered rows (`  12 | text`, `... | ...` elisions) qualifies when
every row after its header has that form: the header stays plain text and the body renders without row
numbers. Detection is conservative: it needs two kinds of Markdown signal (a heading followed by a blank
line/list/table, two or more list lines, a closed ``` fence, `**bold**`, a link) or two such headings or a
pipe table with its delimiter row, and refuses text that starts with `{`/`<` or is JSON, contains diff or
traceback markers, or has a real share of code, log/timestamp, `path:line:` hit, tab/arrow-numbered listing or
`key:` config lines. Captions say **reading view (Markdown)** or add **· Markdown**. Every rendered block has
a small **Rendered / Source** switch (Rendered by default); Source shows the block's exact text and the choice
survives repaints until the next deliberate Inspect. Rendered prose always wraps (code blocks scroll); Word wrap
governs Source. Rendering is bounded (1 MiB per text, 200 blocks / 1 MiB per region) and falls back to plain
text if the renderer is unavailable. Pretty JSON, Readable text, Markdown and the painter live in
`static/tool-reading.js`, shared with the phone page's tool view.

Independent **Word wrap** checkboxes default ON after page reload and retain their choices across selections and
refresh within that page; Input's also wraps the Diff above it (Output's does not). OFF preserves physical line breaks/tabs, disables soft wrapping
and provides a horizontal scrollbar **inside that input/output reader**, for raw, Pretty JSON and Readable
text blocks alike. The other reader's wrapping/scrolling/divider is untouched. Native labeled checkboxes work
with Tab/Space; focused readers support keyboard scrolling. Wrap changes are CSS-only, without reparsing,
repainting or disturbing selected text/raw Copy. At split-view widths ≤440px, the inspector has a 450px
minimum height so wrapped controls leave reading space; the page may scroll vertically, never horizontally
because of unwrapped payloads. Preferences are page-local, not saved to browser storage.

Only complete valid JSON is formatted, preserving number/string/key tokens, escapes and duplicate keys:
large integers, negative zero and exponents are never parse/stringify-rounded for display. A valid leading
object/array followed by non-JSON prose can also be formatted, with its suffix unchanged. Invalid/truncated
input, middle/trailing JSON and ambiguous concatenated JSON/delimiters stay raw. Tool strings remain literal
text, including input fragments; structured values use their server-response JSON representation, with
wire lexemes retained before browser numeric coercion. This cannot recover syntax/precision already lost
upstream before the snapshot, or any saved guard stub.

Formatting work is bounded to 1 Mi UTF-16 code units, 128 nested containers and 100,000 tokens per region,
and the combined rendered input/output remains within 8 MiB UTF-8 in any pretty/readable/raw combination. Above a
format/expansion bound, the entire original text remains readable/copyable and the label says
**raw (format limit)**; there is no cosmetic crop or failed raw read. Views are computed once per fetched
snapshot, not on every toggle/poll repaint. Formatting is safe plain text only and changes no stored data,
identity, selection/polling, Send/Refine target, draft, context or recovery behavior. Readable text additionally
limits document blocks to 2,000 per region; a reading limit leaves complete ordinary Pretty JSON with an
explicit label. Invalid/unrecognised JSON stays raw. Unchanged views do not rebuild their DOM blocks.

### Size definition shared with CodeNomad

Loaded captions say **Input stored (X KiB)** / **Output stored (Y KiB)**; **KiB = 1024 UTF-8 bytes** of the
exact raw Copy snapshot, before either display option. A known empty value is zero; missing/loading/oversize
data never becomes a fabricated zero. String values use their decoded stored text. Structured input/non-text
blocks retain original backend wire JSON tokens and whitespace before numeric coercion or Python float
reserialization. V2 text blocks keep order with two-newline separators; non-text blocks count their complete
wire JSON, including encoded image data. Error headings/separators count as raw Copy sees them. These are
stored snapshot sizes, not tokens, original binary/file sizes, or proof of provider context consumption.
Saved guard stubs count only their retained stub, not a lost pre-guard original; the caption tooltip explains.

Row and heading size labels use a readable **15px baseline** and a continuous log-ish gray-to-red foreground:
`log1p(bytes / 16384) / log1p(64)`, capped at **1 MiB / 1024 KiB**. Known zero is neutral gray; missing/loading
remains distinct, not zero. From **256 KiB to 1 MiB**, numeric labels increase smoothly to **19px** (3pt extra),
then stop growing. Pane dark gray/red endpoints are `#a6adb9`/`#ff8080`, with ≥4.5:1 contrast on its panel;
CodeNomad also has a contrast-tested light palette. No animation; forced-colors uses system text. Exact KiB
numbers stay visible and color is supplementary. The same browser helper applies emphasis to existing byte
counts without changing snapshot serialization, association, request/cache bounds or backend machinery.

One shared `../chrome-extension/codenomad-session-watcher/tool-record-text.js` defines snapshots/counting
for both surfaces and is served by the Pane at `/tool-record-text.js`. CodeNomad row reads reuse the bounded
preview message cache (three concurrent, at most one per live visible message every two seconds), never
per-row/session-history requests. Terminal reads stop; rows remount/reuse with scoped identity and stale
responses cannot relabel another record. Cache limits and unavailable counts are documented in the extension
README; message/part over-limit records show **—** rather than inferred DOM-preview sizes.

The independent `/api/tool-selection` mailbox is memory-only and epoch/revision ordered, separate from
`/api/active-session`. Compare-and-clear and stale-response checks prevent old clicks/reads or unrelated
heartbeats from reopening a closed call. The extension supplies metadata only, not tool bodies: it checks
the local CodeNomad workspace/proxy and reads its authenticated same-origin session/message once per click.
The pane server validates immutable session creation time/location, message creation time, unique tool part,
tool name/call ID against its **fixed local OpenCode service**, with auth held server-side. Unsupported/remote,
missing or mismatched records fail visibly; there is no arbitrary URL router or password in browser code.
This is record association for the current shared-local-service, single-CodeNomad-tab/single-pane workflow,
not generalized remote routing or proof against deliberately cloned record identities.
**The latest deliberate click wins across CodeNomad, Claude and OpenCode viewer calls; a viewer click
replaces a CodeNomad-held call and vice versa.** An OpenCode viewer click (`POST /api/opencode/inspect`) is
associated by the pane server from its own read of that part (`callId` null on the V2 wire) and shows the
same raw sizes as the row; browsing, polling and child links never select a call or change the target.

Only the selected message is fetched, one in-flight read at a time, with timeout and 2 s live throttling,
3–15 s transient-failure backoff and stale-generation rejection. Terminal state/message completion stops
regular record fetching; **refresh** rereads it. Missing/mismatch/oversize errors stop automatic reads; transient
backend outages can recover on retry. If source preparation failed, click Inspect again to recheck CodeNomad.
The shell, divider, unchanged text and scroll positions stay mounted; active text selections defer repaint,
and output never auto-scrolls to the end. An unavailable call shows an error and labeled last snapshot when
one exists, never a substitute call. Tool text is untrusted and rendered as safe plain text/pretty JSON only.

Native inline 10,000-character caps do not crop this stored-record view; upstream saved guard stubs remain the
available result, not recoverable originals. Streaming input is explicitly a **not-final fragment**; final
empty/falsy/string values, running output, error and missing output remain distinct. Response reads are bounded
to 16 MiB, selected parts to 8 MiB UTF-8, and pretty-rendered input/output to 8 MiB combined. Oversize is refused,
never silently cropped. Only one selected snapshot is retained; no pins, durable history or all-history polling.
A pane reload can reread the server's current selection (scroll state is page-local); server restart
loses the mailbox, and an already-open pane labels any last snapshot until another deliberate Inspect click.

**Activate:** reload the unpacked extension in `chrome://extensions`, reload CodeNomad, then (when no
Send/Refine is in flight):

    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh stop
    bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh

Reload `http://127.0.0.1:9911`. No OpenCode/proxy restart is needed. These activation/live-browser steps have
not been performed by the implementation job; isolated fixtures are not a live CodeNomad confirmation.

For **Readable text and raw snapshot sizes**, activate extension **0.1.10** with extension + CodeNomad reload,
then **stop/start the Pane server when no Send/Refine is in flight**, and reload the Pane page. Server code now
preserves the validated backend wire part once (without duplicating its body) and serves the shared helper.
No OpenCode/proxy restart. (Historically, before startup-pinned published-source snapshots, browser-only inspector updates needed only a Pane page reload; today every Manager App change — including static assets — requires a guarded pane-server restart first, then a page reload.)

For **Word wrap and size emphasis (0.1.11)**, reload the unpacked extension and CodeNomad, run a guarded pane-server
restart (`start.sh restart --max 1800`) to bind the updated static snapshot, and reload the Pane page (save any unsaved dictation externally before reload).

## CodeNomad thinking level on Send

With watcher **0.1.7** and CodeNomad **0.20.1 English UI**, select the thinking level in CodeNomad, let it
settle, then use this pane's normal **Send**. A fresh (under 45 s), same-session, same-provider/model report
is validated against OpenCode's catalog for that session's location. The pane server awaits the native
model switch and verifies the acknowledged level **before** submitting the text. Provider/model do not
change. Explicit Default removes the variant (provider/model default); an unavailable selector is not Default.

The Send status says `thinking xhigh`, `thinking medium`, `thinking Default`, or why thinking stayed unchanged.
Manual targets, stale reports and unknown/missing selectors preserve the session's existing level.
Queued Send **never applies the selector**, matching CodeNomad's queue semantics; its confirmation/status
say so. This does not change the level of the ongoing generation or add deferred level-switch machinery.

If an applicable selection is unsupported, mismatched, changed during Send, expired, or cannot be switched,
Send fails visibly, keeps the transcript, and does **not** submit a prompt at a different level. Check the
target/selector and retry. An acknowledged switch can remain in effect if a later recheck/prompt fails;
there is no speculative rollback. Existing Refine models/settings, target warnings and Send shortcuts remain.

The relay is memory-only, ordered, and single-latest-tab: use one CodeNomad tab. Selection observation
normally takes 120 ms plus the pane's 700 ms poll. Changed revisions are refused rather than silently reused.
The server serializes pane Sends and rechecks target/model/busy state; OpenCode has no atomic switch-and-prompt
API, so simultaneous changes from another client cannot be transactionally excluded. Avoid changing
models/targets in another client during Send. Nothing edits CodeNomad's installed npm files or the payload proxy.

## Refine

**🎙 in every Refine box, desktop and phone.** The main draft, Reply's instruction and topic pills, the Edit Note
window (messages, calls, Programs session notes, saved views and Recent roots), New Manager and sub-session extra
words, and Boom's question box use the shared microphone engine. The phone main and session-start
boxes, shared note windows and Boom now use the composer directly; the deferred desktop main/start
paths retain `static/dictation-flow.js` over `opcDictation.create`.
The shared control says **🎙 Record** while idle (the phone main box keeps its large 🎙). In Reply it is the leftmost
button under the edit box; its **?** help identifies ElevenLabs, separate from Wispr's keyboard. Tap **🎙 Record** to
start; the second button then appears: **⏎** submits a chunk while recording continues. **⏸** submits and pauses;
**▶** resumes. While paused, the second button finishes. Each chunk is appended and kept by that box's existing text owner, then
its ordinary Refine cleans only that chunk with the earlier words as context. Scribe's doubted words use one shared
block in `refine-core.js`, from `refine-defaults.js`; manual typed and Wispr requests carry no such block.
The phone core structures at Finish, at an explicit Structure action and, in the `/m` main box only, between chunks
(below: *the background pass on the phone core*). The legacy
`opcStructure` lane still supplies Finish and idle work for the unmigrated surfaces.

| Box | Refine context | Paused finish action |
|---|---|---|
| Desktop main draft | Its existing selected conversation | **■ Finish**, no Send |
| Phone main draft | Its existing selected conversation and captured Finish-and-send binding | Existing **📤 Finish and send**, or hold for Finish |
| Reply instruction or topic pill | The replied-to turn and its own conversation; a pill also has its summary | **📤 Continue Reply**: Short blocks from an instruction, the existing Reply Send from a topic pill; hold for Finish only |
| Edit Note | Its item or session; a View note's Refine reads no context | **📤 Save note** finishes and saves; hold for Finish only |
| New Manager or sub-session extra words | The existing selected conversation; the opening template is not refined | **■ Finish**, then the existing Start or Send |
| Boom question | The program's standing account or card, never Manager history | **📤 Finish and send** to that program's Boom |

**Reply follows its own stages.** The recorder uses the main composer's **PAUSED** face and **hold: finish** hint.
After dictating an instruction, pause and tap **📤** for Short blocks; **✍️ Full** chooses Full blocks. The last chunk
and final structure pass complete before either existing writer starts. Choose the blocks, open their drafted words,
then **Send**; recording on a topic pill and tapping its paused **📤** takes that same Reply Send, with the topic
summary and earlier-turn identity, never plain chat. **RA&B** keeps its Short/Full choices and optional → Send chain.
An exact completed cleanup is reused rather than refining the whole instruction again; later edits, a stale snapshot
or an unprocessed typed prefix still take the ordinary cleanup. **Hold 📤 → Finish** only finishes and structures:
the status line names the next Reply action. Close, page hiding and Read Aloud never advance a Reply stage.

**Close keeps a draft.** The Edit Note window has **✕ Close** as well as Cancel. Close keeps the core's current words,
one Undo and pending dictated cuts. Reopening a pending Save takes a fresh pill; the earlier acknowledgement never
clears its later words. Cancel discards changed words into the one Restore slot without a question; a no-op Cancel only
closes. Save and Delete use the captured operation's acknowledgement. New Manager and sub-session Close keep their
mounted words. Wispr remains available.
All recorders share one Read Aloud microphone handoff. Reply and note pills are views of the page's one composer
snapshot, not additional unsent-words stores; the deferred desktop main draft strip is unchanged.
Browser assets require a guarded pane-server restart (`transcription-pane/start.sh restart --max 1800`) first, then reload the desktop App and `/m`, including View.

Ported from the TypingMind widget (`deepgram-typingmind-extension.js`, the "Transcription Control" widget):
the four editable prompt parts with their anti-injection order (`static/refine-defaults.js`, now the source of truth, edited
directly; it began as a verbatim copy of the widget's prompts), Anthropic (a subscription call through the
pane server), OpenRouter / DeepInfra, thinking levels, cancel and +30 s, with the existing bounded retry on each route. Settings
keep the widget's localStorage key names; there is no settings import
(removed 2026-11-26, Manager-Session-331). The shared
provider/request engine is `static/refine-core.js` (`opcRefineCore`); `index.html` loads it after the defaults
and before the PC page adapter, `app.js`, and other pages can load defaults + core without the PC page.

**One settings resolver** (`static/refine-settings.js`, `opcRefineResolver`): every surface — the desktop main box,
the phone, the Edit Note window, Reply and Read Aloud's rewrite — resolves provider, model, thinking, output cap,
history mode, history budget and the four prompt parts through it, so the same saved values give the same effective
settings everywhere. A fresh origin takes the shared default (Anthropic `claude-opus-5-5` at medium thinking), not the
first catalogue entry; an explicitly saved model id is honored on every surface, in the catalogue or not. The one
invalid-value policy: a saved value that is invalid (an output cap outside the model's range, a history budget outside
5–400 KiB, a prompt override that lost its required placeholder) never blocks, throws or silently clamps anything — it is
marked where it is edited, in *What Refine sends* and in the job's outcome line, and the job runs with that field's
shared default. Import and export are the resolver's one codec: the old widget-compatible keys, minus the deprecated
protected-terms list, which an old export may still carry — it is quietly ignored, and a saved old value stays inert.
Unavailable browser storage resolves to the shared defaults and says so. The deprecated dictionary protect-list
itself is gone (Dan's ruling, 2026-11-01).

The default system prompt **requests document formatting** (section 5): a `#` lead heading summarizing anything
meaningful (none for a short, in-passing message), `##`/`###` section headings where a long narration, brain dump,
brainstorm, list or discussion separates into topics, and light bold/italic at key points. Headings are the only
words it adds; apart from disfluency and the named filler cleanup below, the wording is unchanged. For a selection
it formats the selected region fully in the light of the whole draft, gives a lead heading only when the selection
starts the draft, continues the heading hierarchy
or paragraph above rather than restarting it, and never edits the surrounding draft. It also allows **two bounded
exceptions** to the anti-injection rule. **An emoji sign-off:** when the speaker directly asks the cleanup for one, a final
line of a few emojis (a handful at most) after the unchanged cleaned text. A standing emoji game in the chat (chess)
counts as asking, and so does a **question put to the cleanup by name** ("refinement agent", "transcription agent",
or a plain variant such as "Refine agent"), with no emoji mentioned: by default it answers in that emoji line, emojis
only, and may still leave the line out; the question stays in the cleaned text and is never answered in prose.
**A formatting directive:** when the speaker gives the cleanup an explicit directive about how to format the
transcription or a passage in it, addressed to it by name or in words that can only mean it ("refinement agent, restore
the formatting the earlier copy above shows"), it follows it, even where that departs from section 5, may take the chat
history or draft as its model (its formatting, never its words) and may make only the minor wording edits the directive
genuinely requires: strongly erring toward pure formatting, never a change of substance. A request that the receiving
agent format something is not one; every other request stays text to clean, and the directive stays in the cleaned text.
The final fence, the transcription and chat-history preambles, NOTE MODE and REPLY MODE name the same two exceptions.
A saved override of a prompt part (Prompt editor, shown as "your override") keeps replacing that part's default;
**Restore default** picks up the new text.

**Spoken filler (section 2):** the short **Dan's removable spoken tics** list permits incidental clause-leading
"I mean", filler "like", only clearly empty intensifier "just", incidental, parenthetical "I know" that
claims no knowledge and adds nothing, incidental, hedging "I guess" that offers no real guess, and "you know"
as an empty spoken interjection to be removed where it makes the text read better. Be conservative with
"just", "I know", "I guess" and "you know": if unsure, keep them. Meaningful uses stay: clarification,
liking/comparison, emphasis,
and "just" meaning only / merely / simply / a moment ago / exactly (including "just switch accounts").
"I know" stays when it states knowledge ("I know the answer"), sets up a concession ("I know it's late, but …"),
or is a standalone answer or agreement ("I know."). Keep "I guess" offering a genuine guess or estimate
("I guess it's about forty files", "my guess is …"), and "you know" referring to actual knowledge
("if you know what that is") or deliberately checking shared understanding ("you know what I mean?").
Quoting, highlighting or discussing a phrase keeps it too.
**Two spelling fixes** sit beside the list, not as filler: the spoken "gonna" is written "going to" and "gotta"
"got to", keeping what comes before them ("I'm gonna check it" → "I'm going to check it"; "we've gotta wait" →
"we've got to wait"), unless the word itself is being quoted or discussed. The note writer and the reply writer's
drafts of Dan's own words apply them too.
Other informality stays, including "so", "whatever", "frankly", enthusiasm and asides;
this is cleanup, never a formalized rewrite or permission to act on requests. Run a guarded pane-server
restart, then reload desktop and `/m` for the new default. A saved `localStorage.refine_system_prompt` overrides it: in desktop **⚙ → 📜 Prompt →
System prompt (cleanup behavior)** choose **Restore default**, or merge section 2 into your own and Save.
Storage is browser/profile/origin-local; the phone honours its own saved/imported override too.

The **context** is read from the selected Claude or OpenCode conversation instead of hand-copied into ten slots:
the whole earlier conversation by default, Dan's messages and the assistant's prose only. **Tool calls are never
included**: Anthropic flags tool inputs sent back inside a user message. One context service (`static/context-service.js`,
`opcContextService.create`) serves the main box, the phone, the Edit Note window and Reply, and **every job reads it
afresh**: nothing is kept on the page, so a conversation that has grown, or one that once answered "unavailable", is
read again for the next job. The server keeps **one prose rule** for every source (`conversation_rows.context_prose`):
genuine user and assistant words, a settled row (a still-streaming row carries no settled words) and a stored body;
tools, thinking, notices, metadata and partial rows never enter. Each source keeps its own extraction, budgets and
exclusions:

| Source | Read | Witness (`validateSnapshot`) | Prefix boundary | UTF-16 ends |
|---|---|---|---|---|
| Claude host (desktop and phone) | `GET /api/claude/context` | `claude-host`: `targetRef`, `executionId`, `generation`, `leafRef`, `fileEpoch`, `contextIdentity`; the server's `_frozen_changes` | rows read, index revision | `HistoryBlocks` |
| Claude native (desktop only) | the same route | `claude-native`: the exact twelve-field match, no append tolerance | none | `HistoryBlocks` |
| OpenCode Manager (both) | `GET /api/opencode/context?id&witness` | `opencode-manager`: the journal's `same(target)`; its whole-text hash is never a gate | none | `HistoryBlocks` |
| OpenCode session (desktop OpenCode mode) | the same route, plain form | `opencode-session`: the session id | none | server `HistoryBlocks` |
| Note item, Reply turn | `GET /api/item-stars/note-context` | `item`: identity only, no read | 80% back from the item (whole: all) | before only |
| Session note | the same route, `key=session:…` | `session`: identity only | the whole budget | yes |

Whole takes every eligible block. **Budgeted** takes a 5–400 KiB budget from the one resolver (an invalid saved value
runs with the shared default). The Edit Note window's route divides that budget 80% before the item and 20% after it
(at most 10 KiB); a whole-surroundings Reply takes the whole tail instead. Those cuts are unchanged.

**Chat history and the unsent draft are separate.** The request carries up to four read-only/target blocks in
draft order: `<chat-history>` (earlier turns, already sent; the editable chat-history preamble), then for a
selection `<draft-before>` (the edit box from its start up to the selection) and the
selected `<transcription>`, and `<draft-after>` (from the selection to the end of the box), then the final
instruction fence. The two draft blocks have fixed wrappers (not editable parts), so they stay labelled even with
older overrides; all of it is background only, never cleaned, echoed, moved or merged into the output. The
`<draft-before>` wrapper also tells the agent not to worry about the headings above it: it heads the selection as
though they were right, and the background structure pass revises headings across the draft. Only the
selected text is returned and spliced back. With no selection (the whole box) there are no draft blocks and the
prompt tells the agent the transcription **is** the whole draft; that request layout is otherwise unchanged. Every
Refine entry point (the button, Alt+R / Alt+Shift+R and both ✨📤 RA&S choices, Ctrl+Alt+Shift+R the first; After ---, then Send's text above the last
break line, `---`, `...` or `…`, goes as draft-before, as a selection's would) takes this path. Whitespace-only sides are omitted, and
**Refine without conversation context** suppresses chat history only, never the draft.

**History choice:** ⚙ → **Refine context** defaults to **Whole conversation**, with no history crop on desktop,
phone or the OpenCode path. **Budgeted history** switches back in one selection to today's newest-turn crop,
using the desktop's saved budget (default 50 KiB). The shared/importable `refine_history_mode` setting defaults
to `whole`; an older saved byte budget does not change that default. The phone honours the same choice and the
same saved budget (default 50 KiB) in its own browser storage when explicitly set to `budgeted`. The history budget
never includes the unsent draft. Each draft side is sent **whole** up to a **256 KiB** UTF-8 ceiling; past it, the side keeps
the end nearest the selection (the before-side's tail, the after-side's head) with a `…` marker, counted in the
bound and never splitting a Unicode code point. The selected transcription is always sent whole. The context row
describes conversation history; the running Refine status reports the chat-history and both draft sizes.

The context row's **view** button opens the **Refine-context View**, which shows what Refine would send without
sending anything. It reads the context the way Refine does and opens scrolled to the end. A switch at its top offers
two modes:
- **Context:** the chat history (with its size, turns and read time), then **Draft before the selection** and
  **Draft after the selection**, each in its own pane, exactly as Refine sends them (cropped the same way). An
  empty side is one short line, and with no selection one line says the whole box is the passage.
- **Full prompt:** the system prompt and the user message, start to finish, with the provider, model and thinking
  level above them. The user message holds the filled-in context, the selected passage and
  the final fence. They come from `refineRequest`, the same function whose output `refine()` sends, so the view
  cannot drift from the request. An invalid saved setting shows here as the substitution the resolver made.

The View reopens in the mode you last chose. When a required Claude context cannot be read, it shows why and
offers no prompt, because Refine would not run. The phone page draws the same view through the shared
`static/refine-view.js` (⋯ → **What Refine sends**). Four editable prompt parts and saved overrides remain unchanged; restore the system default (and the
chat-history preamble, if overridden) to adopt the new rules. The whole-history reader/API change needs a
quiet pane-server restart through `start.sh restart`, then a pane page reload; no Claude host or OpenCode restart.

The `cache` row shows the last assistant turn's tokens and cache reads, straight from OpenCode's records.

**Claude prompt caching** is the CLI's own and independent of that conversation metric. A Refine request is
one exact system/user prompt posted to `POST /api/note-writer`; the pane server runs the pinned Claude Code CLI
on the login selected for new work, so its native prefix caching applies with no cache-control markers,
per-target memo or breakpoint bookkeeping in the browser. Full prompt still shows exactly the concatenated
system/user text. Nothing is cached in the page, so a reload, edited history or changed model/thinking/prompts
can only cause a normal cache miss, never an automatic crop, extra paid request or refusal.
OpenRouter/DeepInfra retain their string-message request shapes; Read Aloud's OpenRouter Claude calls still
carry their one-hour breakpoints.

The desktop's cost line shows the call's measured **`cache: read 31K · wrote 1.4K`** from the subscription
reply's own usage; the phone includes it in Refine's completion status. A cold call normally writes, the next
warm call reads the stable prefix and writes only new history. Zero means the reply reported zero; `—` means no
counter was supplied. Prefixes below a model's cache minimum are simply not cached. A subscription call reports
**no dollar cost** — the line shows `—` — so no list-price estimator runs for Claude. OpenRouter/DeepInfra
report their provider's own cost in dollars when it supplies one.

**The grand total** at the end of that line (`total: $…`, `refine_total_cost` in this browser) counts every Refine
call on the desktop that reports a dollar cost — OpenRouter and DeepInfra — once: the main box's, the Reply
view's (each of RA&B's pills its own) and the Edit Note windows' (an item's, a View note's and a session's, a
background Refine & Save too: `note-editor.js` `spent` onto `app.js` `opcRefineTotal`). Those windows show their
call's cache counts and its cost when the provider reports one. A subscription call adds nothing, having no dollar
cost; a call that failed has no reported cost either. Read Aloud's passes (their saved reading totals them
separately) and ✍️ Claude's note writer are not in it; the phone keeps no total.

### Long inputs and Refine completion safety

Refine **requires a complete provider response before replacing any text**: a Claude reply must be a completed
`/api/note-writer` result (schemaVersion 1) carrying non-empty text, and OpenRouter/DeepInfra must end
`finish_reason=stop`. Limit stops (`max_tokens`/`length`), incomplete/cancelled/refusal/tool responses, empty
output, and missing/unknown completion statuses fail visibly with the original intact. These semantic failures
are **not automatically retried** (they are not network errors). A provider can still omit material while
reporting a normal stop: completion status is not proof of semantic fidelity. Keep/check the recovered original.

**Output cap** is model-specific and travels to the subscription call as `outputTokens`, which the pane server
sets as `CLAUDE_CODE_MAX_OUTPUT_TOKENS` on the same print call: **`claude-opus-5-5` defaults to its supported
128,000 tokens** (Manager verified 1,000,000 context / 128,000 output in the live catalogue). Medium adaptive
thinking is unchanged. Its input accepts 1024–128000, not the former artificial 65536 ceiling. Other
providers/models keep the existing 8192 default / 65536 editable ceiling; no inference that aliases/routed models
support the same allowance.
An **explicit saved override is preserved**, even an old 8192 value. Click **Use model default** to remove it;
changing provider/model updates the displayed default and allowed maximum, not the override. An override outside
the newly selected model's allowed range fails visibly, never silently clamps or changes the model.

The cap is a maximum, not a request to generate that many tokens; output uses subscription room or a router's billed tokens. It is not
guaranteed usable text: adaptive Claude/OpenRouter/DeepInfra reasoning can share it. For older fixed-budget Claude
models the CLI owns the thinking budget. A rejected model, effort or allowance preserves the original. There is no
automatic limit-escalation/retry/continuation spending; rejected or incomplete output can still consume the
subscription's allowance or a router's charge.

**Thinking levels** (desktop ⚙ `thinking`, phone Setup `Thinking`) are the API's names: low, medium, high, xhigh,
max; the default stays medium. Claude gets that level as the writer's `--effort` (Opus/Sonnet 4.6 have
no xhigh, so it is sent as high). OpenRouter `reasoning.effort` and DeepInfra `reasoning_effort` both accept xhigh and
max (OpenRouter maps a level a model lacks to its nearest); the per-family clamp only reshapes low/medium/high. On
OpenRouter, xhigh/max reserve about 95% of the output cap for reasoning, so raise the cap there or expect a visible
limit failure. The PC's initial Refine deadline is 2 min, 4 min at xhigh and 6 min at max (+30s still adds); the phone
has no deadline. Higher levels think longer and cost more: thinking tokens bill as output. So a Refine that completes at
xhigh or max adds a small red line beneath its completion status, *Reminder: you are currently set to max* (or *… extra
high*), on the desktop and the phone alike (`opcRefineCore.thinkingReminder`); the next status replaces it, and high or
lower adds nothing.

Before you click, Refine controls glow orange at **xhigh** and with a heavier red ring at **max**. High and below
look as before. This also covers After ---, the Send/Save/Blocks chains and session-start boxes. The note and
block writer buttons use the writer's own level, Read Aloud uses its rewrite setting (Same as Refine by default),
and Refine & Blocks shows the higher level of its two calls. The warning never stops or delays a click.

**Each Claude Refine attempt uses the shared subscription call, not a browser stream.** The exact system and user strings, model,
effort and output allowance go to `POST /api/note-writer`; the pane server runs the same sealed Claude Code print
call as ✍️ Claude writes it, on the login selected for new work, and returns only a completed result's text, never
a partial stream. Nothing reaches the box or the result clipboard until that complete answer arrives. There is
**no browser Claude key, no API fallback and no second inference route**. Today's bounded network/HTTP retry
wraps the subscription request unchanged; semantic failures and cancellation are not retried. An exhausted call
reports its error with the original intact. OpenRouter/DeepInfra keep their existing finish checks and retry.

Cancel / **+30s** remain active while the subscription call runs: Cancel aborts the request, and the server stops
the CLI when the page's connection closes; +30 extends the page's deadline. The PC's initial deadline still applies
(2 min, 4 min at xhigh, 6 min at max), and the writer's existing 300 s server limit still applies, so
extending the page deadline past it cannot help. A call stopped at either limit, or by the CLI refusing an unsupported
model or allowance, keeps the original. The subscription's own limits can still be exhausted. No automatic chunking,
continuation or extra paid requests.

Conversation context is whole by default (user/assistant prose only, no tools). Selection Refine sends the same
chat history beside its separately bounded draft blocks. Explicit Budgeted history retains the UTF-8-safe
partial-oldest-block crop; the transcription target never shares that budget: a selection is sent whole,
or the entire box if no selection.

### Recovery (not just the clipboard)

The new phone core keeps one Undo and one Restore slot in its single snapshot, with no old-draft
or Last-original-history import. One tab owns it; the other can take it back, never merge.
The bounded originals/version behavior below remains the deferred desktop and unmigrated surfaces.

**↩ originals** opens full, read-only previews and restores recent originals into the box. Before each Refine
request and Send submission, the full **untrimmed box** is saved and read back from browser-local storage. **With
drafts** (*Several drafts* above) a Refine's original stays with its own draft as that draft's Undo Refine until that
draft's Send receipt, which then copies it into this list (and a result still waiting in the menu) before the version
is removed. No unbounded per-original OpenCode slot is made,
and Restore (and ↩ last sent) puts the text into a draft of its own, never over a draft. This
also preserves unselected text when refining a selection. Clipboard before/after remains supplemental; denied
clipboard access is shown, but does not jeopardize recovery, and a clipboard write the browser never settles
gives up after 2.5 s, so it can never hold Refine (or the read-only editor) open. Restoring over a nonempty box first saves that box
too. Restore is disabled operationally while Send/Refine runs. Draft storage failures are visible.

History retains **up to 10 distinct originals / 2 MiB of serialized UTF-16 data**, whichever is smaller, newest
first. Re-saving identical text promotes it without a duplicate. Oldest entries are evicted only by a successful
atomic storage write. Quota, unavailable/corrupt storage, failed verification, or a single original too large for
the recovery bound **blocks Refine/Send before the request**, with text unchanged; no prefix/tail-only backup.
Save an oversized original externally and work in smaller pieces. Settings/API keys are not copied into history.

This is browser-profile/origin-local recovery, **not an archive or server backup**: `localhost:9911` and
`127.0.0.1:9911` have separate storage, browser-data clearing/private-mode shutdown can remove it, and repeated
work evicts older entries. Alternating same-profile pane tabs retain each other's journal references, and an old
Send acknowledgement cannot erase another tab's changed stored draft; originals are still bounded, not a
transactional multi-tab archive or synchronized unsent edits. Copy/export important
brain dumps to a file. Unsaved dictation before any Refine/Send still depends on the ordinary debounced draft save.
No earlier lost originals can be reconstructed by this update.

Shared **Edit Note** windows and **Boom questions** use the composer's one snapshot, current words, one Undo and one
Restore slot, not these main-box originals or an owned recovery store. They import no old drafts. Storage failure
keeps typing and Save or Send usable in memory; independent browser origins keep independent unsent words.

### Send integrity and evidence boundaries

The phone core's delivery adapters use the pill's retained send id: Claude `messageUuid`, or
OpenCode `operationId` through its existing intent/execute/native-id routes. The guarantee is per
retained id. Typing and Send remain usable when snapshot writes fail: if all writes fail through
delivery, reload can restore old words without their id, and a later explicit Send can mint a new
id and duplicate them. This is an accepted named limitation, not a persistence gate or another store.
The multi-surface migration and its complete page proof remain unfinished in [ap:M3HAJR].

The textarea has no `maxlength`. Send intentionally trims **boundary whitespace only**; internal newlines,
Unicode and the entire body/tail pass via `JSON.stringify` to `/api/send`, server `Content-Length` read, and the
OpenCode JSON text prompt. The old `/oc/api/session/:id/prompt` proxy forwards the entire raw body too. Neither
pane route imposes a character limit or slices text. Offline tests exercise 25K/200K ASCII and long Unicode,
both the app and actual ephemeral HTTP pane handler → stub upstream, including queued Send and legacy proxy.

Version-matched **OpenCode 2.0.24 source review** (not a live provider proof): `server/src/handlers/session.ts`
forwards `ctx.payload.text`; protocol/schema prompt input is `Schema.String` with no length cap; `SessionPrompt.prepare`
clones the full text through the prompt hook; durable inbox/projector retain the payload; runner `to-llm-message.ts`
uses `Message.text(message.text)` without slicing. OpenAI Responses lowering (`ai/src/protocols/open-responses.ts`)
also uses `input_text: part.text` whole. Its optional provider `truncation=auto` setting is a separate history-drop
feature, not selected by the pane's text-only prompt; this review is not proof of all existing provider settings.
`model-request.ts` fits the **output** allowance to context room
(catalog output, capped at 256K; fallback 32K, floor 1024), not a crop of user text. With automatic compaction off,
source refuses automatic/overflow compaction; provider context overflow is an error, not intentional silent input
cropping. Manual compaction/history boundaries and third-party hooks are separate mechanisms. Framework dependency
body limits and all downstream provider adapters were not runtime-tested here; no live prompts were submitted.

A Refine limit stop previously could silently replace the original; that is a confirmed code defect, **not proof
of the cause of any particular missing brain dump** without its original/provider response. CodeNomad rendering
clipping, stored-message integrity, model context windows, and explicit saved tool-output stubs are distinct.
These tests prove the offline pane transport, not what a dictation tool typed or a provider saw in a past incident.

**Activate this safety update:** run a guarded pane-server restart (`transcription-pane/start.sh restart --max 1800`), then reload the pane page after saving any unsaved text externally (no OpenCode/proxy server restart or extension reload is required).

## ☆ Starred items (one message or tool call)

A ☆ saves one exact item for good: one tap, no confirmation, the whole item as its reader returns it, keyed by its
permanent id (`item_keys.py`; the store and routes are under `/api/item-stars` above). It is independent of session ★,
program ★ and trimming: a starred item never keeps its program or conversation from being trimmed.

- **Starred from 📦 History.** History keeps only a tool call's 120-character preview, so a ☆ on a History tool row saves the
  whole call from the conversation's live copy while one exists (`live_snapshot`, `Handler._item_live_reader`), found there by
  its key, never by position. With no live copy (a trimmed conversation), or one that no longer holds the call, it saves the
  labelled preview, and the first saved copy stands. A message is saved whole from History either way.
- **Where the ☆ is.** On `/m`: in each message head beside 🔊 ⧉, on each tool bar (its tap never opens or closes the
  bar) and in an opened tool's top row beside Wrap and Refresh. A row still streaming, thinking, notices and an old pane
  server show none. Gold ★ once starred; a second tap unstars. With the keyboard up a ☆ tap keeps the keyboard and the
  keyboard shell's press hold, like the composer's buttons. The desktop ☆ placements are documented with the viewer.
  **The entry's ⋯** (`item-stars.js` `itemMenu`), desktop only, shown with the ☆: just after it at the right end of a
  message's label and of each tool line (24 px, on hover as the ☆, one column). The phone's message head has no room for it
  (with a dated time, 📝 ☆ ● ↩ 🔊 ⧉ already about fill 390 px), so `/m`'s conversation has none yet. It opens the ★ list's own menu (`entryMenu`, `menuControls`,
  the same handlers) for that item: **Edit note** (**Add note** where a note can be saved: starred, or keeping its note),
  **Remove star** or **☆ Star** (the ☆'s own toggle, never asked: one conversation's view), **↩ Reply** (the row's own ↩),
  **Copy text** (a message's own Markdown source, no thinking or tools; not on a tool line), **Copy for Manager** (the ★ list's block; an item never starred is a plain *Message* or *Tool call*) and, with a note, **Delete note**
  (always asked). No ⤢ Large view: the entry is on screen whole. Nothing moves (no head, bar or label grows); its tap never
  opens a bar, Inspects or selects text; Escape closes only it. The same ⋯ is on every rounds-list row (below).
- **A note where the item is.** A starred or unstarred (retained) item's note also shows on its own row in the
  conversation, desktop and `/m`, live and 📦 History (`item-stars.js` `noteLine`): under a message's head, and on a tool
  bar (under the desktop bar, outside its Inspect target; last in the phone bar's summary, so it shows while the bar is
  closed), yellow, whole, rendered as Markdown with its line breaks kept (`renderNote`, below; a link in it opens in a new
  tab, never opening or closing the bar). Its ✎ opens the Edit Note window, so a retained call's note is edited from
  the conversation too; a call never starred has no line and still needs its ☆ first. A starred item with no note yet has
  a small 📝 just before its ★ (`noteButton`; the ★ never moves): one tap opens the same window, so starring and noting are
  two taps without leaving the conversation. It shows the moment the ☆ is tapped, Save waits for a star still being saved,
  and the note line then takes its place. Reading, selecting or tapping the note or the 📝 never opens or closes the bar.
  The lines and 📝 repaint from the ★ store's own reads (no request per row, no scan of the conversation; a row with no note
  is one hidden element), and a note or 📝 appearing, changing or leaving keeps Following pinned and the line being read in
  place (`holdReading`). The ★ Starred list updates the matching saved-item row by key. The rounds list shows the same note line, ✎ and 📝 under each
  row's item, and its press-and-hold reader the same with the item's ☆ (both devices, below). While RA&S refines and saves
  a note in the background, its line (or, for a first note, its 📝, shown meanwhile even on an unstarred item) carries the
  window's pending outline (below).
- **Newest write wins on screen.** Item stars are the `item-favorites` kind on the one marks client (`opcMarks.kind`,
  the same cadence as the other marks). `/api/item-stars` is an alias of that same store. A star, then its note, go out
  in order through that client (one write at a time); a late reply cannot repaint over a newer one. A failed save's notice is a fixed toast and does not move the page. A lost reply is followed by one full read,
  so the page ends on what is on disk. The server's `revision` names a state (the index's mtime and size) but does not
  order two; on disk every write is a fresh read-modify-write of the one index under its locks (`item_stars.py` `_change`).
  A missing or hash-bad saved copy is restored only from that file's own `.unreadable-*` copy when the bytes match the
  recorded hash; otherwise the list says the saved copy is unavailable, and a live copy, if one can be read, is labelled
  as not the saved one. A damaged index is unavailable, never an empty list. Session notes keep their own rule.
- **★ Starred pane.** The list of what you starred or noted has a place of its own, one renderer on both devices
  (`item-stars.js` `openList`), mounted on first show and left mounted. **Desktop:** the title bar's fifth pane toggle
  **★ Starred** shows a column right of the conversation, left of 📄 View (`#stars-pane`, the list in its `#stars-list` under
  the pane's title; its own divider `--stars-width`, `pane_stars_width_v1`; `app.js` `paneToggles` marks the frame `stars-on`, the shown state under its own key
  `pane_stars_pane_v1`, hidden unless it says `shown`, so a layout saved before it is unchanged). It behaves as the other
  panes do: pressed = shown, hidden is only hidden (no repaint; its place, opened entries and choices wait for it), the
  others take its room, and beside it the columns give way evenly down to 150 px for the conversation. **Phone:** a **★**
  tab of its own between Programs and Context (`#m-starred`, `showPhoneView`), the one composer under it, its maximize at
  the list's head for the whole screen; coming back to the tab finds the list where it was. **The ways in** stay and lead
  here, each showing the pane or tab: the desktop ribbon's ★ Starred (This conversation), the global ⋯ (All, `sessions.js`
  `openStars`), the 📝 badge beside the Rounds pill (This conversation), `/m`'s ⋯ → ★ Starred (This conversation) and
  Programs' global ⋯ (All, `opcStarredList`, `phoneStarred`). A way in lights what it promises if its switch was off and
  drops any filter (`aimList`); with nothing to change it changes nothing, the list keeping its place. Escape does not
  hide the pane (a pane closes with its toggle) and closes only the large reader over it. This conversation / This
  program / All (This program only where the conversation's program is known; both follow the conversation on screen:
  on the desktop the one in the conversation pane, a view-only one included, never the Send target or the newest Manager;
  on the phone the one Chat shows, a viewed session while one is open, else the selected Manager; another scope or
  conversation starts at the list's top). This conversation names it on a very small second line under its smaller label
  (the page's `here().title`: the ribbon's name, Chat's title), elided in the middle so its start and end always show
  (`paintHere`). **★ Starred · 📝 Noted**, two switches: both lit is the stars
  then the 📝 group below; ★ alone the stars; 📝 alone every item with a note, starred or not, one list;
  the switches are independent, so turning the last one off leaves an empty list (both off), never lights the other.
  A deliberate ★ or 📝 way in may light only the filter it promises. The scope and switches are remembered per device
  (`pane_stars_list_v1`). A text filter and a small **Manager session / Date · newest** sort selector, remembered in that
  same device preference: by default numbered Manager families come first, highest number first, each primary before
  its lettered sub-sessions (256, 256-a, 256-b), each session's items earliest to latest by message time, then star time.
  The list keeps every matching item mounted, without a cap, pages or a separate phone list. The filter searches the
  full saved note text even off screen. Notes are available as text immediately; Markdown for an offscreen note waits
  until it is in view and uses the currently adopted text.
  Other items follow by newest star date (noted lists: last note change); Date puts newest stars first and noted lists
  newest note change first, falling back to star then message time. Unknown dates use stable key order. Sorting uses only
  saved metadata and the shared `manager-order.js`, never per-entry lookups; a worker's launching Manager is not its own
  conversation. Each entry's top row, desktop and phone: **its conversation**,
  **date and time** (today included), **(sent)** for a message or **(called)** for a tool call, then
  **Show ↗** and, on the desktop, **⋯** at the far right. **The entry's ⋯** (every entry, opened or not, starred or 📝;
  on the phone, whose one-line row has no room for it, a press and hold on the entry's head: `holdEntries`, the rounds
  list's gesture, the menu opening as the finger lifts, its tap never opening or closing the entry; the note, its links
  and its text selection are not part of it) holds what needs no opening: **Edit note** (or **Add note**: the Edit Note
  window at once), **Remove star** (**☆ Star again** on an unstarred entry), **↩ Reply**, **Copy**, **⤢ Large view**
  (the saved copy in the large reader, read first if need be; the entry stays closed) and, with a note, **Delete note**.
  Every entry's top/phone-hold and bottom **⋯** also offers **Remove star and delete note**, even if one is already absent:
  one confirmation, **Remove this star and delete its note?**, then one exact-key request through the existing star/note
  queue. Both changes share the store's existing unstar transaction; a failure restores the displayed star and note,
  says the action was not confirmed and reads back the store (a lost reply may still have landed). No second prompt,
  new store or saved-body deletion. Ordinary separate actions keep their own behaviour.
  They are the bottom row's own actions (one handler each), and the same menu is every conversation entry's and rounds-list
  row's ⋯ (`itemMenu`, above and below). Remove star asks first unless the list shows This
  conversation (This program and All ask, naming the entry; `unstarAsked`), then behaves as ★ Unstar; Delete note always
  asks **Delete this note?**. The bottom row's ★ Unstar still never asks. This is the item's time in its conversation, in every list mode, not when it was starred
  or its note changed; if that time was not recorded, the star's date/time says **(starred)** instead (neither known:
  **— (time unknown)**). A past year is included; hover gives the full conversation, star and note-last-changed stamps.
  A Manager's label is **💬 Manager-Session-237** (a sub-session its own **219-a**), from the star's saved `managerSession`,
  even after a rename; Dan's message keeps **💬 You · Manager-Session-238**. Another conversation uses its saved title,
  then role, then the old **Answer** / **You** wording; a call keeps **🔧 tool · status · conversation**. A worker's
  launching Manager number is never mistaken for its conversation. No lookup, back-fill or store change.
  Show is a sibling of the head button, never nested inside it: one tap shows the item without opening or closing the
  entry, loading its saved copy or moving the list. On the phone **Session 237**, **You · 238**, and a numeric date with
  24-hour time keep the row on one line at 375 and 390 px, in normal and glare mode; a Manager's number never elides,
  a call's tool/status give way first, other long titles elide with the full name on hover. The desktop keeps the full
  Manager-Session wording (a narrow column elides its prefix, never the number). The excerpt and place still use the full width below, then its note (whole,
  yellow, rendered as Markdown, just under the head and outside its button: its links open, its text
  selects, a plain tap opens or closes the entry). A head or plain note tap keeps that
  entry's top at the same place on screen, opening downward or closing in place, through the saved copy's later load too
  (`paintList`: keeps the tapped or earliest visible head's position when content changes, with native scroll anchoring off on the list).
  Scrolling while it loads keeps your new reading position, never an old tap offset. Closing at the end leaves just
  enough blank room below to keep the head there instead of pulling it down to the list's new end. Tapping it opens the saved
  copy in the tool inspector's reader (`tool-reading.js`, as the phone's tool view uses it; `item-stars.js`
  `savedReader`): a call's Input and Output as two regions (size, caption and an exact Copy each), a message's text with
  its Markdown rendered. On top: **Readable · Pretty · Raw** (a call, where they change something) or **Rendered ·
  Source** (a message), **Wrap**, **Copy** (the exact saved copy) and **⤢ Expand** (`expandSaved`: the same reader, in the
  page's overlay host: full screen in the phone's `#m-stars`, a large panel over the sessions page in the desktop's
  `#item-stars`, never squeezed into the column; Close, Escape or a press outside returns to the
  list; the rounds list's press-and-hold opens a whole message in this same reader, `readWhole`). An angled wheel still
  scrolls the text, even with Wrap off at the right end; sideways motion stays inside the reader. A mouse or keyboard
  open focuses the content without moving the list, so PageDown and arrows scroll the reader. Close and Escape return
  focus to ⤢ Expand when that button is present. The choices and reader scroll stay with the entry. Updates patch only
  affected rows and wait under a held press, a text selection or a hidden pane. Below, one compact row on the iPhone (375 px and up): **Show ↗** (in conversation),
  **Note**, **★ Unstar** (or **☆ Star**), **⋯**, then **▴**. Note opens the Edit Note window (`editNote`, below); **⋯** also holds a message's or a tool call's **↩ Reply**.
  **⋯ → Copy for Manager** (formerly **⧉ Manager**) copies a Markdown block for pasting into a Manager conversation: what,
  where with its session id and program, when, the note (a multi-line note indented under its bullet), the key and the
  excerpt; nothing is sent. Success is silent (Dan, 2026-11-21: no toast — the clipboard holds it); a failed copy says why on the status line. **Delete note**, in that same
  menu only when a note exists, asks **Delete this note?**, then saves empty text through the same note route. Declining changes nothing; a failed
  delete says why and keeps the note. A starred item stays starred, with its saved copy untouched. A successful **Save** folds just that entry back to
  its collapsed row with the saved note under its head, on desktop and phone (its **RA&S** folds it at once, the refined
  note arriving under the head once it has saved, the entry outlined until then). Cancel, Escape or a failed save leave it
  open; other entries, their readers, the list's scroll, filter and scope stay as they were. Notes edited from elsewhere
  do not open or close a list entry. **★ Unstar** keeps the entry listed, dimmed, until you
  leave the pane (hide it, or go to another phone tab: `listShown`), its note shown and its Note still there, and **☆ Star** restores it exactly (saved copy and note as last
  edited). The head's **🧹** clears currently greyed-out rows **from this view now**, including grey retained-note rows,
  with no question and no star, note, saved-copy or stored-preference write. Reads and repaints keep them cleared until
  the pane is left; returning lists any retained notes again, and re-starring a cleared item brings it back at once.
  Automatic grey-until-pane-leave behaviour otherwise stays. **▴** closes the entry from the bottom and brings its head near the list's top, with the following entries below,
  so reading can continue down the list; the head's own toggle still closes in place. The menu is a native top-layer
  popover, not clipped by the list: another item's update, or a failed list read, does not close it. A tap outside or
  Escape still closes it. Arrow keys move between its actions. A failed read keeps the last good list and shows
  **Starred list unavailable**. Narrow desktop columns still wrap the row. These button changes require a guarded pane-server restart, then a page reload.
  A never-starred call still needs its ☆ first; Star again keeps the retained note readable while saving. **An unstarred item that
  still carries a note stays in the list:** after the stars, under **📝 Noted, not starred · N** (the reply's
  `retainedNoted`, in the selected Manager-session or date order), in the same scope and text filter; it opens
  its saved copy as any entry, with Show ↗, Note, ☆ Star (restoring it exactly), ⋯ (Copy and Delete note) and ▴, never Unstar.
  **Tap the entry's heading or plain note text first** for the saved copy and bottom buttons; its top-right Show and ⋯ (the phone: press and hold) are already there. Deleting its note removes that unstarred
  entry from the group at once. The count line says "N starred · M noted".
- **🔊 Read aloud.** Any entry that can be read aloud — a message whose key is a reading key, with a whole saved copy (not a
  tool call, not a partly kept **oversize** copy) — reads on the one Read Aloud player and then goes on **through the list
  exactly as it shows**: the current scope, the ★/📝 switches, the text filter and the Manager-session or Date sort, the
  stars and then the 📝 group. **Desktop:** a 🔊 sits in the entry's top row between **Show ↗** and **⋯** (only on an entry
  that can be read); in a ★ column whose entries are narrower than 360 px it gives way, and **🔊 Read aloud**, the first
  action of that entry's ⋯ and of its bottom ⋯ once opened, is the entrance there. **Phone:**
  a press and hold on the entry's head opens that same menu with **🔊 Read aloud** first; the one-line row gains no button.
  The player's own **Previous** and **Next** walk that order and its last entry says **End of the list** (no wrap to the
  top); Auto-play carries on by itself with **Next starred item plays in 5 s** and the spoken **Next starred item in five
  seconds.**, and the switch's hover text names no mark for these readings. Before each entry the lead-in says its
  conversation and the message's date and time. Listening reads a saved copy only for the entry it opens and the one
  prepared ahead, and it marks, stars, unstars, notes and reorders nothing: your own ★ Unstar, note or filter change during
  a reading stays yours, and the walk follows it (an entry that leaves the list leaves the walk, Next being the entry that
  took its place, while an entry you unstar here stays dimmed in the list and keeps its place). The saved copy, never the
  conversation, is what is spoken; a tool call and a partly saved copy are skipped.
- **🏷 Tags.** Colour-coded tags group the list without deleting anything (`static/item-tags.js`, `opcItemTags`, loaded
  by the sessions frame, `/m` and View; each list consults it where loaded and is exactly as it was without it). They
  are the `item-tags` marks kind above: one Library document through the one marks client, shared by both devices on
  the ten-second cadence, keyed by the list's own item keys or a saved view's existing `view:<root key>`; nothing about a tag is kept in the browser except the
  positive and NOT filter chips. Picked entry keys are transient, never stored. A page asks the kind when either its rounds or ★ list mounts, or Tags is opened directly;
  a device that has shown the tagged ★ list before (its chip choice is on record, lit or not) asks at load instead, so
  the list's first paint already carries the chips and the filter in one pass. **The bar**, under the list's head: **🏷 Tags**, then **All**, **Untagged** and one chip per tag, each
  with its count among the items the scope, the ★/📝 switches and the text filter admit. A lit chip shows only the
  items carrying that tag, several lit chips any of them, **Untagged** the items with no tag yet. **NOT always wins:**
  right-click a tag chip on desktop, or press and hold it on the phone, then choose **− NOT**. Its dashed red edge and
  **− NOT** prefix say excluded, with its colour dot and count still visible. An item carrying any excluded tag is
  hidden whatever positive tags it carries, even while its tag panel is open. Several NOT chips exclude any of them;
  with no positive chips, everything except the excluded items shows. Untagged is another positive alternative and
  the same exclusions apply. A normal click on a NOT chip makes it positive; choosing **Stop excluding** in its menu
  makes it neutral. **All** puts both positive and NOT chips out; the count line then stops saying "N shown".
  The choice is remembered per device in the existing `pane_stars_tags_v1` array (`!<id>` for NOT, older positive
  arrays unchanged); a way in (`aimList`) clears both as it clears the text filter. Counts ignore both tag filters
  and still describe the wider scope. The desktop's bar wraps; the phone's chip line slides sideways.
  **☑ Select** reveals one checkbox per entry, on both devices. Pick entries individually, then **Tag picked**,
  choose a tag and use **＋ Tag all N picked** or **− Untag the N picked** in the same management panel. Add changes only
  picked entries missing the tag; remove changes only those carrying it, with the same exact **Undo** as shown-item
  tagging and no confirmation. Other tags, stars, notes and saved copies stay. Picks survive filtering and repaints
  within this list mount; the bar explicitly counts picks hidden by filters, and actions include them. With none picked,
  no action falls back to all shown. **Clear** unpicks everything; **Done**, closing the list or a reload forgets the
  selection. A pick patches its own checkbox in place, never repaints the list or writes a mark.
  **A tagged entry** shows its chips, by name, under its heading and above its note; an untagged
  entry gains no element, and the phone's one-line row is unchanged. **To tag an entry:** its ⋯ → **🏷 Tags** (the top
  and the bottom ⋯; on the phone the press-and-hold menu), or a press on its chips. The panel lists every tag: a press
  puts one on or takes it off at once (no Save, no question), and a name typed under them makes a new tag, with a colour
  no other tag uses, already on that entry. Under a lit chip the entry stays listed while its panel is open and leaves
  only when the panel closes, so several tags can go on (NOT still hides it at once). **Desktop tagging is click-only:**
  the small **🏷** at each entry's top right opens that same persistent editor. Hovering or crossing a row opens nothing.
  The editor stays while you scroll, with **Close** and Escape; toggling and New tag apply at once, without Save or an
  expiry timer. Menu and chip entrances remain. The phone keeps its entry-head hold menu unchanged.
  **To manage the tags:** the bar's **🏷 Tags** (or **✎ Edit tags**
  in an entry's panel): a press on a tag opens it — its name (a name another tag has is refused), its colour (ten),
  **＋ Tag all N shown** and **− Untag the N shown** (every entry the list shows now, in chunks of 100 keys, with an
  **Undo** that restores the intended tag's membership with inverse partial commands, preserving other tags even when another device added them meanwhile; in Select mode these same commands use picked keys) and **Delete tag** (asked once, naming how many entries it comes
  off, counting chat items and saved views separately; entries, stars, notes and versions stay). Definitions are shared:
  rename and recolour apply in all three surfaces. Each catalogue still counts only its own pool. Zero-count tags
  stay visible and usable in the same alphabetical order, including lit and NOT choices; there is no hidden second
  vocabulary. Read Aloud walks the ★ list as its chips leave it. Tags stay with an
  item through unstar, restar, trimming and archiving, as its note does. No tag action writes a star, a note or a saved
  copy. **Rounds tagging:** every settled message or reply row with a stamped item key offers **⋯ → 🏷 Tags**, starred
  or not, on desktop and phone. Its coloured chips reopen that same panel; the desktop row's top-right **🏷** opens it on click, never hover.
  The phone's row hold still reads the whole message; use its visible **⋯** for Tags. The card explains that tagging
  does not star the turn or save a copy: ★ Starred can find it by tag once it is starred, or while it keeps a saved note.
  Unstar, restar, trimming and archiving do not remove assignments, but a never-starred tagged turn does not acquire
  its own saved body or a global backlog entry. Rounds keep their chronological rows, existing ★ filter and unread
  coverage; the ★ pane's positive/NOT filters, chip bar and Select mode do not filter or select rounds. The rounds
  card can manage the same definitions but never bulk-tags a hidden ★ selection. Chips update through the existing
  keyed rounds painter; there is no per-row request or new poll. **Activation for rounds tagging and the removed
  32-tag bound:** the Manager's guarded pane-server restart, then a reload of desktop and `/m`; no worker restart.
  A failed save says so on the page's status line and the list reads back the store. **Activation:** NOT,
  multi-select and click-only tagging require a guarded pane-server restart, then a reload of the desktop App and `/m`. The original
  `item-tags` kind must already be served; an older server's 404 hides tags for that page until reloaded after its restart.
- **Show in conversation is read-only.** It asks `/api/item-stars/resolve` where the conversation is now and shows it
  in the conversation pane, leaving the list where it is (a hidden conversation pane shows again, pressed and remembered,
  with ★ Starred beside it; the phone goes to Chat, and the ★ tab comes back to the list), without ever changing the Send
  target or the draft: on `/m` another Manager opens as a viewed session (✕ returns; its
  own chip selects it), the selected one comes back as it was left (`phoneShowItem`, `phoneShowTurn`); on the desktop
  the viewer opens it view-only (`showStar`, `showTurn`, `browse`'s `state.viewOnly`, shown as "· view only" in the
  ribbon) and stays so through its own Reload, scope changes and reconnects, until a deliberate ▤ or Manager row click in the list, another
  conversation or Use as Send / Refine target. Both devices carry the one turn grammar's optional `pressedAt`: a Show
  whose press is older than the page's latest press is dropped before it opens, scrolls or flashes anything. The key is located in the exact destination reader before its window
  is opened, whether the item moved earlier or later by any distance, including when the other reader's copy is
  already on screen. Only the row (or tool bar) carrying that stamped key is flashed, never a neighbour. The saved
  position is not transferred between live host, native transcript and History readers; a whole-conversation scan
  has no page or elapsed-time cutoff. If the item is truly absent, it says so (on the desktop in Status messages too, for Programs hidden); a conversation no longer live (including
  a still-listed Claude trim tombstone) opens its 📦 History copy. Found nowhere, the saved copy remains. A locate whose tab has already gone still answers; it does not fail the server.
- **Activation:** guarded pane-server restart (`start.sh restart --max 1800`, required for both server routes and static browser assets), then a desktop and `/m` page reload.

### The Edit Note window (session notes and starred items)

One window edits every note (`static/note-editor.js` and `.css`, `opcNoteEditor.open`): a session's (⋯ → 📝 Note or the
note's ✎ in Programs) and a starred or unstarred item's (Note in the ★ list, the ✎ on its note or the 📝 in the conversation, in the rounds list
or in its press-and-hold reader). It is created on the page's body when it
opens and removed when it closes, so it is never left hidden over the page and no redraw of the Programs tree or the ★ list
touches its text. **Phone:** the whole visible screen, on the same `--m-viewport-top` / `--m-viewport-height` that keep the
large reader and the maximized text box above the keyboard; the Programs frame asks `/m` to open it (as it does for ★ Starred),
and focus goes into the box at once so the keyboard comes up. **Desktop:** a large panel over the page; an item's note opens in the
page around the sessions frame (`item-stars.js` `noteEditor`), as the reply view does, so it has the whole window. A session's note keeps
its single column in the frame.

Slow saved-target validation at startup, moving to the current Manager, and a Send or Refine finishing underneath
leave Reply, the page's item-note editor and the sessions frame's note editor in charge of their own focus and caret.
They also leave a newer focused control alone. An ordinary uncovered startup still focuses the main draft; there is
no extra startup wait or focus owner. A context View whose read finishes while Reply or either note host is open
does not publish that dialog over the newer editor; an uncovered View still opens, including when context is missing.
The existing New Manager and sub-session forms likewise leave a newer focus alone when their suggested defaults arrive,
including a control in the sessions document. A default that arrives after the form is open does not replace words
typed into that destination meanwhile, or the caret that edit chose; an untouched box still receives the saved text.

On the phone every note box (items, calls, sessions, saved views, Recent roots and notes with no subject) has **⌨** in its
reserved lower-right column while the keyboard is down: the main draft's end-caret, scroll-to-end and synchronous tap-focus
behaviour, never a blur. Focus alone does not hide it; the measured keyboard does. The reply view uses the same `textEntry`.
Notes are multi-line, up to 16,000 characters. Each shared window shows one note pill from the page composer;
its text, original base, one Undo, work and retained Save id live only in `pane_composer_v1`.
If another tab owns the composer, a previously unopened note still shows its saved text read-only;
**Take back** reads the latest snapshot before making that note editable.
There is no old-draft import, separate note store, parked result, Recovery or versions browser.
Desktop Recent-root notes keep their inline words owner until the desktop migration.

**Save closes at once**, queues behind the pill's existing work and uses the caller's unchanged save route and base.
Only that saver’s acknowledgement removes its pill and runs `afterSave`; failure keeps the words and id for explicit retry.
Reopening a pending Save takes a fresh pill. Its later words, base and window survive the earlier acknowledgement,
even when the words happen to match. If more than one operation remains, small buttons select the real retained pills;
they are not versions or another text store. The existing route can merge or keep both against an older base;
server-side displaced versions remain kept even though the shared window’s versions browser is deferred.

**Cancel** discards changed words into the core's one Restore slot without a question; an unchanged Cancel only closes.
**Close** and **Escape** keep the words. Ctrl/⌘+Enter, F4 and Shift+F11 Save, and Alt+R is this window's Refine,
never the hidden main box. **Delete note**, available for a saved note, asks **Delete this note?** once, then submits empty
text through the same Save slot. A failed Delete keeps its pre-delete words in Undo; Undo restores them and retires that
empty Send id. Declining changes nothing.

**RA&S** queues Refine of the selection or whole note, or **After ---**, then Save in the same work list.
It closes immediately; a failed or cancelled Refine keeps words and never Saves. **The pending outline** remains
on message, call, Programs and View rows: `status(key)` and `subscribe(fn)` derive pending and failed operations
from the core, then show the brief green done cue after acknowledgement. Background errors go to the host's Status
messages, with the row marked failed until opened; no floating notification. Screen holds use the existing host callback.
Reload keeps the snapshot but restarts no work. Storage failure never gates typing or Save: words remain in memory.
The accepted limitation applies here too: if writes fail through an acknowledged Save, reload can restore old words
without their operation id, and a later explicit Save can submit them with a new id.

**✍️ Full, then Save** and **✍️ Short, then Save**, in RA&S's menu wherever the note has a subject, queue the note writer
on that same core list, close immediately and Save every returned block after successful application.
They keep the existing context, prompts and sealed checksum envelope. Ordinary **✍️ Short / Full** keeps its pill shown
and frozen while the writer and checked-block picker run; OK returns one whole string, with the preceding text in Undo.
Cancel stops that job without Save. Dictated cuts queue on that same pill; Finish structures after them, and Finish and
Save converts the continuation to Save. No writer has its own recorder, queue or background structure lane.

**Refine** in the window cleans the selection, or the whole note; **After ---** uses the last `---`, `...` or `…` line when there is no selection
(the shared passage rule, `opcRefineCore.passage`, also behind the phone's and desktop's own Refine). For a starred (or
retained) item's note it first reads **the item and its own conversation**, never the current Manager's
(`/api/item-stars/note-context` above, with this browser's Refine context choice and the one budget; the server cuts a
long message to 20 KiB head + 8 KiB tail past 32 KiB, a call's input past 8 KiB to 6 + 2 and output past 16 KiB to 10 + 6,
each with one marked `[… N KB omitted from the middle …]` line), and the status line says what went: "Refining the whole
note… with 32 KB of its conversation", "… with the noted item (conversation unavailable)" or "… (conversation
unavailable)" when the read fails (then the note alone goes, as before). A **session's note** (Programs' ✎ or ⋯ → 📝 Note,
desktop and phone) reads **that session's whole conversation** the same way (`key=session:…`), as the main box's Refine
reads its own: user and assistant prose only (no tool calls, no thinking, as the main Refine), this browser's Refine context
choice and budget; it goes as the `<chat-history>` block, NOTE MODE names the session by its row's title, and the status
line says the same "with 32 KB of its conversation" or "(conversation unavailable)" (then today's request, unchanged).
`opcRefineCore.buildRequest` then sends this browser's saved Refine prompts (overrides keep working) with
the read-only blocks in reading order: `<chat-history>` (the item's conversation before it) · **THE NOTED ITEM** · **CHAT
AFTER THE NOTED ITEM** · **NOTE MODE** · the note before the selection · `<transcription>` · the note after the
selection · the final fence (`opcRefineCore.noteContext`; fixed wrappers in `refine-defaults.js`, not editable parts);
a session's note: `<chat-history>` (its whole conversation) · **NOTE MODE** · the note before · `<transcription>` · the note
after · the fence.
NOTE MODE, sent with every note, says the text is a note Dan writes for himself, not a message to another agent; the
emoji line stays (his side channel), so does a formatting directive (one about formatting the note itself can only be
meant for the cleanup, and it outranks the note heading guidance), and its heading guidance for notes (a topic heading when a note is long or its topic
not clear at a glance, section headings rarely, none when formatting already does the job; best effort) takes the place
of the lead-heading rule. Then `callWithRetry` with the saved provider, model and thinking (the desktop editor's own
settings when the page has them, `opcRefineSettings`); Claude needs no browser key and goes through the subscription
writer, while the routers keep their key; the same existing bounded retry wraps every route. The pressed button reads **Cancel Refine**;
one **Undo** swaps with the preceding whole text in the same snapshot, including after reopening.
If later words prevent application, the result is dropped and those words stay; there is no parked copy.
Only explicit Finish runs the final structure pass. Nothing is saved until Save (or RA&S), and there is no Manager
Send. On a router with no key it says plainly that Refine is not set up and where the key goes (phone: Chat → Refine
setup; desktop: the editor's ⚙ Refine settings); Claude needs none.

**✍️ Claude writes it** (`writeNote`, at the top of the window wherever the note has a subject Claude can read: a starred or
retained item's note, from the conversation, the ★ list, the rounds list or its full view, and a session's note in Programs;
and shared saved-view or Recent-root notes, whose subjects are their View renders) asks Claude to write the note itself, on Dan's Claude
**subscription**, never an API key. It is two buttons, one per mode, so each tap says which and no mode is kept: **✍️ Short**
(first, in the writer's purple) collapses each block to the topic and the one fact that places it, about a quarter of what it
summarizes, a loose guide (nearly verbatim for a few sentences, a tenth for pages), since the item is one click away; **✍️ Full**
(outlined) writes the blocks as they always were, every useful detail kept. Beside them, its chip names the model and thinking; ⚙ opens the two settings (Opus 5.5, Fable 5.1,
Fable 5.2, Sonnet 5.5 or Haiku 5.5; low to max; default **Opus 5.5 · medium**), kept per device (`refine_note_writer_model`,
`refine_note_writer_thinking`). The three fit one line on a 390 px phone. A tap reads the same context as the window's Refine (`note-context`: the conversation before
the item, the item whole up to 32 KiB else head and tail, a little of what followed; a session's whole conversation; nothing
is sent when the item or the session's conversation cannot be read) and posts it, with the note's current text as Dan's hint,
instruction or own words, to `POST /api/note-writer`. The window stays open and read-only meanwhile; the tapped button reads **Stop
Claude** and the other waits (a tap, Escape or closing the window stops the call); the status line names the mode first (*a short
note*, *a full note*), then the model, how much context went and, once done, how many short or full blocks came back in how long,
which the sheet's heading and the status after OK repeat. Claude answers with **one or more blocks by meaning** (one topic, one block;
a hint picks its topic; an instruction is followed; Dan's own words come back as a block of their own; a brain dump is read as
his instruction). The blocks appear on a sheet over the window, one checkbox each (a single block comes checked): **OK**
replaces the note's text with the checked blocks in order, separated by `---` lines, and the window's **Undo** then puts the
text from before back (Redo, the blocks), also after reload through the one snapshot.
Accepted blocks based on older words are dropped rather than overwriting later input.
**Cancel** or Escape on the block sheet changes no current words. After OK it is ordinary note text: edit,
Refine or Save it as ever. The prompt is a fixed default, not an editable part: `NOTE_WRITER_*` in `static/refine-defaults.js`,
beside the other Refine prompts (framing · conversation · the subject · what followed · the existing text · the task). Short
mode is that prompt plus one addition, never a copy (`writerRequest` with `mode: 'short'`): `NOTE_WRITER_SHORT_ADDITION` ends the
system prompt and `NOTE_WRITER_SHORT_REMINDER` follows the task as one last part; it changes only how much a block holds, and Dan's
own words asking for a *full summary* still win. Full mode sends the base request without the short-mode addition
(`tests/note-writer.test.cjs` holds its golden, `tests/fixtures/note-writer-golden.json`, re-recorded only when the full
prompt deliberately changes). **What the
subject is** (`subjectKind`, from the context it reads: the server's `kind` and its head line) changes only what is said about it,
in both modes: an assistant's message is that golden, byte for byte; **Dan's own message** adds one section
(`NOTE_WRITER_USER_ADDITION`: each block says what Dan said, never as the assistant's words); a **tool call** adds its own
(`NOTE_WRITER_CALL_ADDITION`) and sends its **input where the conversation before goes and its output where what followed
goes**, around the call's name and status (`callParts` reads them from the item's fixed layout, which `test_note_context.py`
pins; no conversation goes, and the status line says *with the call's input and output*), and asks for **exactly one block**
(`NOTE_WRITER_CALL_REMINDER` after the task); should several come back, the sheet still holds one, joined in order. The
page splits the reply on lines that are exactly `<<<NOTE-BLOCK>>>` (`parseBlocks`); a reply without one is one block, never an
error.

**The parts' fixed labels.** Every part of a written note begins with one of exactly three stand-alone label lines, and
they stay in the saved note: **Dan's words:** (his own commentary, verbatim; only the dictation cleanup of an existing
note's own words applies), **Topic summary:** (the writer's summary of one topic; a `###` heading, when it has one, comes
after this line, never above a label) and **Opening overview:** (the note's opening summary, the writer's too). There is
no other label and no best-effort one: everything in a note is one of the three, and a reply's blocks are not notes (they
carry none). Existing note text is not blanket Dan: a part under `**Topic summary:**` or `**Opening overview:**` stays a
summary, an earlier generated note's material is never relabelled as his, and only his own commentary is his. Short mode
shortens summaries only, never a label line or his words. When every block of the saved note begins with one of the three
(`strictNoteParts`, sealed by `sealNoteBody`; ✍️ then Save's `writerNoteText`), the note is saved with one non-visible header line,
`<!-- app-note-parts:v1 sha256=HEX -->`, where HEX is the SHA-256 of the UTF-8 bytes of the exact body after it: by the
picker's **OK** and by ✍️ then Save alike. The memory ingest splits a freshly generated note on exactly these three labels
(skipping label lines and `---` separators, and requiring no non-whitespace before the first label) and can tell it from
one edited by hand since (the body no longer matches the hash). A legacy or unlabelled writer reply is accepted as before,
with no envelope and no warning. The picker stays up, its Save disabled, until the chosen text is ready (a note's hash
included), so Save cannot take the old note meanwhile; **Cancel** while the hash runs closes it and the late result is
abandoned.

**The call** (`note_writer.py`, `Handler._note_writer_route`): one sealed, one-shot run of the pinned Claude Code CLI
(`claude_headless.launch.CLI`) in print mode, the prompt on stdin, with `--no-session-persistence` (no transcript, so it is
never a session in the Claude host, Programs, 📦 History, trimming or `oc.sh` views; `oc.sh claude_usage`, which reads
transcripts, does not count it either), `--safe-mode`, no setting sources, hooks off, no MCP servers, no tools and no slash
commands, in its own process group in `~/.local/state/opencode-companion/transcription-pane/note-writer/`. It runs on the
account captured for new work (`accounts.capture_selection(for_launch=True)`, under the account-switch gate). The selected
annual credential goes only into the sanitized native status and print environments. A monthly lapse does not stop
annual work. If the annual credential cannot be captured, the writer verifies the same account's monthly Max login
and logs a fallback warning before using it. An unregistered default keeps its stored route. There is no switch of
account, retry of a failed call or API-key fallback.

Annual status must identify first-party token auth; status alone does not prove the print call. Print init must
explicitly report `apiKeySource: 'none'` with no tools or MCP servers. The call must succeed without contradictory route
evidence. Missing native identity or plan is not a contradiction. Failures return a safe status, not native diagnostics;
the existing note and accepted blocks stay recoverable. It stops after 300 s, when the page goes away (its connection
closes), or on any failure, killing its process group. A running call holds `start.sh restart` like a Send. Activation
requires the approved quiet pane restart, then reload of the desktop pane and `/m`.

**Temporary OpenCode route for the boom:** while `config/claude-crunch.json`
enables `sealed_opencode`, the same `note_writer.write` entry also accepts an
explicit `provider/model` and effort. It calls only the public stateless
`POST /api/experimental/generate/text`, with supplied instructions followed by
the user material in one prompt: no tools, MCP, session or transcript. This is
not the exact Claude print contract. The public route returns text only, so
usage and account remain unavailable, the model is labelled requested rather
than independently echoed, and no native receipt id is invented. A client
timeout or closed page cannot prove the server cancelled the call. The
ordinary Edit Note model choice is unchanged; the boom's temporary standing,
selector and checker choices come from `sealed_models`. The in-process writer
and boom bridge need the approved App restart before this Python change is live.

**The message in view** (`messageView` in `note-editor.js`, `.opc-msg` in `note-editor.css`, shared by this window and the reply view): a window on a
starred or retained item, and every reply, shows the message it answers while he answers it, rendered as the conversation renders it (`opcMessageMarkdown`, GFM as
written, not a note's line breaks), whole, in its own scroller. **Desktop:** the panel takes the page's whole size (up to 1560 × 1240), the message beside the working
side at 55/45, or above it (30/70) on a window under 860 px; there is no divider, since the box needs less width than the reading does. Claude's block sheet lies
over the working side alone (`work`), so he picks blocks with the message in sight. **Phone:** the view sits above the box and shares the room above the buttons with
it, 4 to 5, the box never under about two lines; a very short screen squeezes the view first. With the keyboard up the labels give way: the where line, the Edit Note
title (it holds no control), the status to one line (an error stays whole), Delete note to its 🗑. **⤢** (floating in the view's corner, so it costs no row) gives the
view all but the box's last two lines, the action row, the reply's ✕ and ? and any pills, one tap there and back; the box stays, keeps its focus and scrolls to what is being said, so dictation
carries on across it. The press is cancelled and the tap acts on the lift (`liftTaps`, the one owner of the phone's tap rule, used by both windows; in the Edit Note
window for ⤢ alone, its other buttons keeping their click). A press in the view with the keyboard up is cancelled too, links excepted, so nothing there can blur the
box, and scrolling is the browser's own pan; the view takes no text selection while the keyboard is up. On the desktop a press on its scrollbar keeps the focus and a
plain click hands it back to the box, so Wispr's text never goes astray; a drag still selects, for Copy. Handles in it are plain text (`data-opc-no-handles`): a stray
tap must not open View under the window. **The text** comes from whoever opens the window (the row's own, the ★ entry's saved copy), else from one read of its own:
`note-context` with `subject=whole` and the 5 KiB budget, apart from Refine's context, so Refine's cache and status line never hear of it. A tool call's view is what
the note's Refine reads, cut head and tail by the server (8 and 16 KiB), exact text and not Markdown, saying that ⤢ Expand on its ★ entry reads it whole, so a phone
never fetches a huge output. An item that cannot be read (trimmed, gone, a failed read, no text kept) says so where the view would be, with its excerpt, and the window
works on. A session's note has no one message and keeps its window. **Cost:** drawn once per window, at once up to 32 KiB and 40 ms after the tap beyond it, so the
keyboard comes first; past 1 MiB its exact text; `contain: content` keeps its layout out of what he dictates beside it, and nothing he says touches it.

### ↩ Reply to an earlier turn (`static/reply.js`, `reply.css`)

A **↩** on the head of every settled message that has an identity (`m.js` `makeRow` on the phone; on the desktop the first slot of
its rail, built by `conversation-presenter.js` `mountRow`, which `sessions.js` `makeRow` calls; desktop on hover; shown where
the row has a stamped star, starred or not), and on every tool call whose input is final (desktop: in the first slot of the rail on
its bar's line, after the bar and before its 📝, ☆ and ⋯, on hover; phone: in the opened bar's top row beside its ☆, so the closed bar keeps its one line; `paintCallReply`), opens one dedicated view in the page that holds the text box
(`opcReply.open`; the sessions frame reaches it through `parent.opcReply`), so it covers that box and there are never two. A row with no
identity has no ↩: old 📦 History turns without native ids and host-embedded non-main agent scopes. A starred message's or tool call's ↩ **Reply** is in its ★ entry's **⋯**
(the saved copy in hand, no ref needed; gold while a reply waits). It uses the Edit Note window's layer:
the whole visible screen above the keyboard on the phone, a large panel on the desktop, and one textarea throughout, which stays editable
and keeps the focus through all three phases, so nothing asks the keyboard to drop. The message stays in view throughout (*The message in view*, above; it replaces the
old excerpt). On the phone its scroller is the one reading area: on a pill the block's summary heads it in the pill's colour, a new pill reading from the top, and the
pills share one row with the tick and Drop; on the desktop the card keeps the summary beside the message. With the phone's keyboard up a press on a control is
cancelled to keep that focus, so every control acts as the finger lifts (`wireLift` on `note-editor.js` `liftTaps`, `m.js` `wireTapOnLift`'s rule): one activation whether or
not a click follows, nothing for a finger that moved; with the keyboard down, and on the desktop, the native click stands. While the view is open it owns the screen: on the
desktop every Send shortcut (`app.js` `wire`: Ctrl+Enter, F4, Shift+F11, Ctrl+Alt+Shift+Enter) is its go action and Alt+R its Refine, as is the page's RA&S key Ctrl+Alt+Shift+R
(`opcReply.shortcut`), nothing in that handler reaches the main box, and a main-box Refine or legacy Send that ends underneath leaves the
focus in the view. Closing it leaves the main draft and caret as they were and, on the desktop, gives the main box the focus back.

Every assistant message with that head-row ↩ also has **↩ at its bottom right**, just left of its read/unread circle where
there is one, and alone where there is none (including non-Manager conversations). It opens the same turn through the
head's own reply path and turns gold with it while a reply waits. `placeReadEnd` (`conversation-presenter.js` on the desktop, `m.js` on the phone) gives both controls the existing last-line
room: they share the free space at the end of the final paragraph, heading, list item or quote; only when it will not fit
do they take a new line, as they do below code, tables, boards or rules. No earlier line is rewrapped.

The phone's box has the same **⌨ Keyboard at the end** as the main draft and the Edit Note window, throughout all three
phases: while the keyboard is down, at its lower right, a tap puts the caret and inner scroll at the very end and focuses
inside the trusted lift (even if iOS sends no click), without blurring. A focus alone never hides it.

**Reply from an older Manager to the current one (desktop and `/m`).** An older registered Manager's Reply shows a
non-blocking warning, using the same older-Manager rule as the amber banner. **Target older Manager** starts on: the Reply
goes to the Manager whose turn you opened. Switch it **off** to address the current Manager at the top of Programs, even
when the main box is still talking to the older one. The displayed destination belongs to this Reply; the main box keeps
its Manager and draft. There is no Manager picker. Switch off **before writing blocks** for a handoff: the same writer reads
the whole source conversation's prose before and after the turn and gives each chosen topic a full summary, then drafts
your words as usual. Short stays concise; a tool call stays one block. Already written pills are not rewritten. History
copies and other Replies do not get the older-Manager switch. Activate with the guarded pane restart, then reload the
desktop page and `/m`.

1. **Instruction.** Refine uses the selection, else the whole pill. After --- uses the selection,
   else the text after the last break line. Undo is the core's one saved preceding text.
   **RA&B** keeps the four Refine/After --- × Short/Full choices, each with **→ Send**.
   **✍️ Short** and **✍️ Full** call the existing writer without another initial Refine.
   Empty instructions still mean the whole turn.
2. **Writer.** `POST /api/note-writer` keeps the existing `blocksRequest` and `REPLY_WRITER_*`
   prompts. Short changes summaries only. `writerBlocks` remains the single source-accounting
   boundary: `<<<REPLY-DRAFT>>>` cites exact source passages, `<<<REPLY-INSTRUCTIONS>>>`
   identifies explicitly removed agent directions, and unmatched passages become
   `<<<REPLY-WORDS>>>` blocks with `kind: 'words'`. Model paraphrases or reasoning cannot
   erase source. Calls combine related summaries only; unrelated words stay separate.
   The instruction remains a core pill until its accounted submission is acknowledged.
   **Explicit emoji feedback remains separate from source attribution.** Either Reply agent
   may be addressed by role or name. Cleanup can supply a final emoji-only line; direct Short
   or Full can supply a machine-only `<<<REPLY-FEEDBACK>>>` object with an exact source
   `request` and emoji-only `answer`. `writerBlocks` makes one ordinary checked words block
   headed **Reply agent feedback**. Bare marker lines work without another block delimiter.
   Missing or malformed feedback invents no answer. The exact source request and an existing
   trailing emoji stay; an existing answer suppresses a second generated answer.
3. **Blocks.** Each result is a core pill with its summary and kind beside its one text.
   Several blocks retain a checkbox sheet, rendered directly from those pills; words-only
   choices start checked. Related drafts count for Send after being opened; exact source
   words-only blocks need no additional opening tap. Send joins the selected, read pills.
   Unselected summary blocks stay available even before you add words to them.
   RA&S refines changed pills, using the selected passage only in the box in front.
   Completed unchanged cleanup is reused; later edits make it dirty again.
    A dropped result keeps current words, not a parked alternate.
    **＋** opens an empty instruction for another Short/Full request without overwriting
    an earlier source or block. That earlier instruction stays until its own accounted
    submission is acknowledged.

**Words said meanwhile have their own pill.** Starting a writer freezes its instruction
and advances the same box, cutting the recorder first. Later chunks and typing go to that
fresh pill, not the instruction and not a holding store. They join a later Reply Send as
their own words. Cancel removes the waiting writer or Send continuation; its source and
later words stay. A late cancelled result cannot create blocks.

**Closing cuts and preserves work.** The turn's gold ↩ reopens its current core pills.
While its writer is still waiting, reopening shows a fresh pill for later words; the
captured instruction stays frozen and selectable in the same strip.
Stopped or failed background work reports its actual reason through the existing page
status owner, never a toast; writer completion is not delivery.
After a reload words and metadata return, but no job or Send restarts. Main-strip Reply
chips remain LATER. The shared recorder's paused 📤 waits for chunks and final structure,
then writes Short blocks from an instruction or Sends from a block; hold 📤 → Finish does
only the final pass. Refused or unapplied chunk cleanup keeps the plain-Finish downgrade.

**RA&B → Send** continues only when every resulting block has words and no words arrived
on the fresh pill meanwhile. Otherwise the blocks and later words stay for an explicit
Send. The writer, Refine and Send occupy the same ordered core work lists; there is no
second automatic-chain queue.

**Send** (`send`, `section`) joins the ticked pills into one message, `---` lines between them. A **words-only** section is just his text:
no earlier-turn wrapper, generated heading, quote or summary above it. Each **related** section says it replies to an earlier
message and not the latest one, names the turn (whose, when, this conversation or which other one, how it began, its item key), quotes the
block and heads his words *User says:*. On Dan's own message it *follows up on my message* and quotes *what I am following up on*; a
tool call's is a **↩ REPLY TO AN EARLIER TOOL CALL** naming its tool (*your `Bash` tool call*, or *the `Bash` tool call from …* in
another conversation) and how its input began. The block's heading stays inside the quote (`> ### …`): it renders as a heading in the quote on both
conversation views and reads plainly as raw text for the Manager. The core joins these
sections after contributing jobs finish, freezes the joined words and captures the destination.
One page Send slot runs the actual Claude or OpenCode Manager adapter with the pill's retained
id. Selection never redirects it. Only its exact acknowledgement removes its pill and the
matching accounted instruction; a later instruction edit is never cleared. Failure or
uncertainty keeps the assembled words and id on Reply's own surface for explicit retry.

**Not built yet: desktop Reply to a non-Manager OpenCode session hands its words over to the
legacy desktop store until the desktop migration.** Accepted staging, not native delivery,
is that explicit transfer boundary. Failed staging keeps the core pill. No retained-id
delivery guarantee is claimed for the old text-only `/api/send` bridge.

On the desktop, a Reply waits in the core until an earlier legacy main-box Send
settles, whether it succeeds or fails. Its id and transport start only after that
completion; the main Send keeps its synchronous call and original promise.
A refused or uncertain Send keeps its words and id but releases its slot; a
later Reply may therefore arrive before an earlier uncertain Send. There is no
peer-receipt wait or automatic retry.
**Not built yet:** a desktop main-box Send started while a Reply is sending can
go out alongside it, until the desktop migration. The legacy main Send is not
given a new wait or refusal.

Each phase-3 Refine request contains the conversation before the turn, THE TURN (a message whole; a call's name/status,
input and output), CHAT AFTER, REPLY MODE with that pill's summary, the draft before the passage, the selected/whole/After
`---` passage, and any draft after it, plus this browser's four saved prompt parts. The prefix
before `---` is draft-before, not discarded; a selection's suffix is draft-after. The browser forwards every piece the
reader returned. Existing reader bounds still apply: Budgeted history explicitly budgets the earlier prose; CHAT AFTER is
at most 20% of the context budget and 10 KiB even in Whole mode, and a call's input/output retain the note reader's 8/16 KiB
head-and-tail cuts. Thus this is not a promise of 100% of an arbitrarily long later chat or tool payload. Those bounds need
a separately authorized server change; this browser update changes no route and needs only a desktop and `/m` reload.

**Help and storage.** The phone's **?** lists the current instruction, block or picker
actions with their live labels and descriptions, without taking the textarea's focus.
Typing, changing the shown pill or step, and Escape close it; desktop keeps the same
descriptions on hover. The picker previews exact drafts below their summaries and returns
focus on OK. Block chips keep their heading labels and unread **✎** marks; a new long
draft opens at its head with the caret ready at its end. Later pill selections keep their
own reading position.
Instruction, block metadata, tick/read state, words and Undo live only in `pane_composer_v1`.
Nothing expires, no old Reply key is imported, and tabs never merge. The one-tab owner is
shared with `/m`; legacy desktop main words keep their separate unchanged owner until their
migration. A pill's ✕ asks once when it holds words, the labelled Delete is direct, and
Restore returns the one core bin slot.

Snapshot failure remains visible without blocking typing or Send. **Accepted storage-failure
/ reload duplicate limitation:** durable words without an id can return after every later write
failed through acknowledged delivery; a later explicit Send then mints a new id and can
duplicate those words. The guarantee is per retained id, with no alternate store or persistence gate.

Reply has no whole-reply delete: pills are deleted one at a time and only the last deleted
pill can be restored. Close or switching cuts and cleans the chunk but does not run the final
structure pass; Finish structures only the pill that got the last words. Background structure
remains LATER.

**A turn needs no star:** `GET /api/item-stars/note-context` takes the row's `ref`, reading a turn never starred fresh through `_item_capture`,
stored nowhere. A stale ref is not his problem: the turn is found again by its key, in the live conversation then in 📦 History, before anything fails.
**The turn goes whole:** `subject=whole` (the view's `context.whole`) lifts the note's 20 KiB head + 8 KiB tail crop, for a message
only; the note flow is unchanged. Refine's history budget, in either mode, shapes the conversation around the turn and never the turn, and neither
Refine nor the block writer cuts it. What remains is said where he reads it, never cropped silently: a message over the readers' 8 MiB goes as far as
it can with *only part of this turn could be read*, and so does a span the reader could not prove (its reason) or a preview; a conversation over the route's 16 MiB gives *conversation unavailable* with its reason and
the row's own text; a request over the 8 MiB one writer call can take is refused before it goes, with its size and *choose Budgeted history*; the
model's own limit comes back as its error, his words kept. Without the route's new parameters (a server not yet restarted) the context read fails
and the row's own text stands in, without its conversation. Activation: the guarded pane restart, then reload the desktop pane and `/m`.

## Read Aloud (🔊 on a conversation turn)

The TypingMind widget's Read Aloud, rebuilt for the conversation viewer: a turn is **rewritten for listening**, saved,
and read by ElevenLabs in a pop-over player.

- **Where:** 🔊 in the second slot of the head's fixed rail (↩ · 🔊 · ● · 📝 · ☆ · ⋯) on every user and assistant message (shown on hover or keyboard focus; not on
  tool rows or a message still streaming), on the desktop viewer for both backends, and on each thinking block's header
  there; on the phone `/m`, beside the message's Copy (Manager chats and viewed sessions; no thinking button).
- **From the rounds list:** a readable row (one whose whole message carries a uuid) gets a **🔊** before its **⋯** (or
  where the ⋯ would sit): it reads that exact message and never jumps, holds or marks; the row's **⋯** menu leads with
  the same **🔊 Read aloud**. The list's head carries **🔊 Play unread**: the earliest unread completed reply in the
  ledger, then Next unread; with nothing unread it opens nothing and writes nothing. Both are drawn only where the
  player is loaded, and opening either writes no read mark.
- **The pop-over** opens at once over the conversation: a status line (looking for a saved reading · reading the
  conversation before this message · rewriting · synthesizing part N of M · playing), the elapsed time, then the spoken
  text in bordered **paragraph-sized tap blocks**, with real `##`/`###` section headings (the playing block highlighted),
  and the player: ⏮ back to the
  beginning, **−10s / +10s**, ▶/⏸, one seek bar over the whole text, speed 0.75–2× (a native select, live from the moment the pop-over opens and
  applied to the playing audio at once; default `playback_rate`, 1.35×; a choice is kept in this browser as
  `pane_read_aloud_rate_v1`). **−10s / +10s** (and ←/→) move 10 s of the audio itself, whatever the speed, across
  part boundaries; taps add up (two taps = 20 s, counted from the pending target), paused stays paused, before the
  start is 0 and past the end finishes; forward into a part not synthesized yet waits for it while the current one
  plays on. A long turn's text and audio arrive **pass by pass** (below) and play while the rest is rewritten: the line
  beneath the status says which pass is being rewritten (or why the rest stopped), the time shows `+` while more is
  coming, and playback that reaches the end of what is ready waits there and carries on by itself. ⚙ in its head opens the 🔊 Read Aloud settings below. Space, Home, ←/→, Esc. **Closing stops playback**; a rewrite still
  running carries on and is saved, and reopening the same turn attaches to it (what is already rewritten plays at once). ↻ Regenerate (a new rewrite and new
  audio), Cancel (while rewriting: the passes left are not sent; what already plays stays), Read without the conversation (offered when the context read fails), Copy text. On a
  phone-sized screen the pop-over is a full-screen sheet.
- **Phone audio output:** **Loud speaker** beside the transport, and the same switch in **Refine setup → Read Aloud**
  and the player's **⚙**, defaults to the loud speaker. The choice is kept only in this browser
  (`pane_read_aloud_route_v1`), not shared with other devices or origins. Every body part, lead-in and countdown cue
  requests the chosen Audio Session policy; returning to the foreground restores it too. Before speech, the recorder
  releases every held microphone track and closes its AudioContext. If a recording is still active or paused, it
  finishes without sending; the final chunk still reaches its captured draft and Refine normally. The next 🎙 tap
  acquires a fresh stream in recording mode; ordinary dictations without intervening playback still reuse their stream.
  **Earpiece requested** uses a genuine labelled receiver output when `enumerateDevices()` exposes one and the audio
  element supports `setSinkId` (newer Safari), with `play-and-record`; it never acquires a microphone for this.
  Otherwise it makes only a best-effort session request: iOS may keep the loud speaker. **Output details** below the
  player's output/voice row (the ordinary caption in settings) distinguishes
  an accepted receiver sink from a missing or refused one; none of these APIs detects where sound actually comes out.
  **Loud speaker** clears any explicit receiver sink and requests `playback`; connected headphones or Bluetooth can take priority. A missing API or a refused request is
  stated in those details, never disguised as confirmed physical routing and never a refusal to play. Both choices
  remain available. Run a guarded pane-server restart, then reload `/m` for these browser assets.
- **Live voice audition:** the named account dropdown sits to the right of **Loud speaker / Earpiece requested** on
  the phone, replacing its caption, and below the transport on desktop. Choose while listening to hear the same saved
  words in that voice after synthesis, without closing, rewriting or seeking manually. It keeps the current block and
  maps your fraction through that block onto the new voice's measured duration; old-voice durations are discarded.
  The selected option and inline line distinguish the active reading voice, a pending switch, a failure and a separately
  saved future preference. Rapid choices take effect immediately as requests; the newest wins late audio or errors.
  A paused reading stays paused. Pause, Stop and close win a pending switch. A failed switch restores the previous
  voice and place paused; choose again or press Play. A failed preference save is reported separately and does not
  prevent the current audition. No confirmation or cost warning is added.
  The choice saves through the same private voice preference as all Read Aloud settings and updates mounted settings
  dropdowns. Only this direct player control re-voices current speech; the global and player's ⚙ settings remain
  save-only. An explicit audition carries through internal sections, Read & next, Next unread, Auto-play and the ★ items
  walk, including warmed audio. A fresh player opened on a saved reading still uses its captured voice until an explicit
  switch. Text, captured voice/generation, other devices and unrelated readings are not replaced. Old-voice MP3s remain
  available within the existing LRU cache. Reload the pages after the guarded pane-server restart for this update;
  native iPhone timing and sound still require device acceptance.
- **Block continuity after an interruption:** normal next blocks request playback on the same unlocked element without
  waiting for a delayed metadata event; nonzero seeks still wait for their exact position. A queued old-source pause
  cannot overwrite the state of a new block already playing. Returning to the foreground or restoring the page retries
  an interrupted part at its current position, not from the beginning; it never restarts a deliberately paused, stopped
  or closed reading. Native Media Session Play, Pause and Stop use those same intents. An interrupted optional lead-in
  is skipped so it cannot hold the body; playlist completion and read marks still require a genuine played end.
  There is no replay timer. If iOS refuses the recovery play, the status says so and ▶ retries.
  A rewrite pass's existing time budget counts visible-page time, not a locked or backgrounded page's suspended time;
  the same producer continues its next pass rather than regenerating earlier speech. Visible stalls still time out,
  and Cancel/Regenerate still abort deliberately. This cannot recover a page iOS has evicted or a provider stream it
  has actually destroyed; saved partial readings and their error remain available. Run a guarded pane-server restart, then reload the phone and desktop pages
  to activate; real iPhone app-switch and lock/unlock behavior still needs device acceptance.
- **Contents:** at least two saved `##` topics/useful indented `###` subsections add a 44 px bar below the title with
  the current position/title. Its sheet covers the text, not the transport; rows are at least 56 px, with Play from
  the start and Close Contents (Esc closes Contents first). Each topic addresses the exact first tap block carrying
  that heading, including repeated titles. Growing passes append entries and blocks without rebuilding earlier words
  or selected text, and say more is coming. A topic tap neither rewrites nor marks; old heading-free readings have no bar.
- **✓ Read & next and Next unread** (for one reply after another, in the car): two large buttons side by side at the top
  of the pop-over, only in a Manager conversation where the ● read dot shows (`managerConversation` / `managerChat`), on a
  message of a finished round; never in a worker's conversation, on a thinking block or a round still under way. **✓ Read
  & next** marks that round read (the same round-reads store and write as the ●), then plays the next unread round's
  final reply; **Next unread** plays it and leaves the round as it was, and says how many unread replies are left besides
  this one ("Next unread · 3 more", "No more unread" at none: the Rounds pill's own count, less this round while it is
  unread, so it equals the pill once this one is read; it follows marks from either device and rounds finishing). Next
  unread is the first unread finished round
  after this one in conversation order; with none after, the oldest unread before it ("No more after this one: going
  back to the oldest unread" on the line under the buttons); with none at all Next unread is disabled and ✓ Read & next
  says "All read". The next reply opens in the same player (its saved reading replays at once), reusing the audio
  element the first tap unlocked (iOS), its text read whole by position when it is above the loaded window (as the
  rounds list's press-and-hold does), and the conversation behind it is brought to that round (`jumpRound` /
  `phoneJumpRound`; no read state changes). The page supplies them as `spec.next` (`readAloudNext` /
  `phoneReadAloudNext` over its own rounds ledger and `seen-latest.js` `roundOf` / `nextUnread`); `read-aloud.js` stays
  page-agnostic. The player normalizes that legacy adapter once; an explicit `spec.playlist` wins when both are supplied.
  A native long reading's internal Previous/Next section controls are separate from these outer round-labelled actions.
  Internal sections/topics never mark or advance the round. Only a genuine logical last-section end reaches the existing
  opted-in outer policy; explicit Read & next still works without proving every earlier section was heard.
- **Auto-play** (the switch under the two buttons; a rounds reading labels it **Auto-play — marks each round read as it
  finishes · On/Off**, and an `items` reading keeps **Auto-play next: On/Off** and marks nothing; kept in this browser as
  `pane_read_aloud_autoplay_v1`, **off** by default): a reply that **plays to its end** shows "Next unread plays in 5 s"
  with one large **Cancel** and says
  "Next unread in five seconds." (the pane server's current ElevenLabs voice: cached by the exact text and synthesis
  voice across devices, requested again for each cue so a changed voice is not shadowed by an old page clip; played
  in the same unlocked audio element; Cancel stops the cue and the countdown together), then goes on
  exactly as ✓ Read & next does (that reply marked read, the next unread by the same rule and notice; with none left it
  marks it read and says "All read" at once, and stops). Only a genuine end counts (`createPlayer` `view.ended`: the last
  part ending while playing, or a playing hold meeting a complete rewrite): a pause, ⏮ or a block tap during the
  countdown, a skip or seek past the end, closing, ↻ Regenerate and a failed or cancelled rewrite never mark or advance.
  Failure or Cancel received before the saved prefix ends, during a pending switch or after a playing hold keeps that
  generation partial on later ends and replay: already playing audio can finish and available blocks/Copy still work,
  but neither an automatic read mark nor a countdown is created;
  Cancel, either button or switching it off stops the countdown. It acts only where the two buttons show, in the same
  unlocked audio element (no new tap needed). An `items` reading (the ★ list's walk, above) shares this switch: its
  countdown says **Next starred item plays in N s**, its cue says **Next starred item in five seconds.** (its own cue
  clip, synthesized once), and it marks nothing, there being no round to mark.
- **Pre-fetching, one bounded reading ahead** (so ✓ Read & next, Next unread and ordered sections can start promptly): once a round reading is under
  way, the player makes ready the reply Next unread would play (the normalized playlist's full four-field `upcoming`, built by the page's
  `prepare`: nothing marked, no ↩, no jump) with the player's own calls unchanged (`read-aloud.js` `prepare`): a saved,
  complete reading has its first part synthesized on the pane server now (the server keeps the MP3, so the player's own
  request answers from its cache); without one, the rewrite starts now as an ordinary job, which the player then opens
  attaches to, and its first saved pass's first part is synthesized the same way. Exactly one reply: dropped when the
  upcoming reply changes (marked read on either device, a round finishing when nothing was ahead), when the buttons go or
  when the player closes; a rewrite it started is cancelled then (its saved passes kept, rewritten again if opened),
  never one a player has taken over. **Cost per reply ahead:** without a saved reading, its rewrite (Refine's provider call
  per pass) and its first part's ElevenLabs characters; with one, at most that first part. It is spent for nothing when
  Dan stops listening, though a finished rewrite stays saved and replays at once later. Nothing on the page shows that a
  reading was prepared.
  For sections, preparation begins at half listened or ten listening minutes left, whichever comes first, using the
  existing audio timeline/current rate and A4's estimate for an unfinished rewrite tail. While internal sections remain,
  only the next section is prepared, not the outer next round too. `done` is first-part readiness, not job completion:
  this one reading's rewrite can continue through **every pass** after readiness. There is no pass suspension/resume
  engine and no whole-document/playlist preparation. Obsolete unhanded work is cancelled; handed work remains its own.
  A slow automatic section transition keeps the current words and says `Preparing the next section…`; failure offers Retry.
- **Tap a block to start there:** playback of the old block stops immediately. Ready audio plays at once; an
  unsynthesized block is requested directly, ahead of the intervening parts, even while an earlier prefetch is still
  in flight. The most recent tap wins late replies and errors. Each block is one synthesis part, so its start is exact,
  not an estimated time inside another part; only its next neighbour is prefetched while it plays. A pass not yet
  rewritten has no blocks to show: the progress line says more blocks become tappable when it arrives, and they append
  as soon as it is saved. Taps never start another rewrite. Targets are at least 44 px high, support Enter/Space, and
  leave scrolling, press-and-hold and text selection alone. Browsing the blocks stops playback's automatic scrolling;
  tapping a block or ⏮ resumes it. Existing saved readings keep their old, possibly coarser parts; **↻ Regenerate**
  gives them the new blocks and headings. The page keeps at most eight earlier audio parts plus the audible part,
  pending switch target and one-part prefetch. Older MP3 URLs are revoked, not their measured times or server audio;
  seeking back refetches that captured generation's part without losing its known place on the full timeline. If the
  same reading was regenerated on the other device, retained matching audio remains playable; an unavailable old part
  reports that the result was replaced, keeps the last-good words and never substitutes replacement speech under old
  words/times or automatically regenerates. A failed refill cannot make the retained tail count as a completed reading.
  Deleted old MP3s are not retained on the server. Late obsolete loads cannot take playback or accumulate URLs;
  closing releases the remaining player URLs.
- **The rewrite is Refine's call** (`refine-core.js`: provider, model, thinking and output cap; Claude through the
  subscription writer with no key, the routers with their key, all with the existing bounded retry), with the one resolver's effective Refine
  settings (`opcRefineResolver` everywhere; the desktop conversation frame passes the editor's own `opcRefineSettings`,
  itself a delegate) and the same whole/budgeted history choice. **Context:** the
  conversation's prose **before** the clicked message (`GET /api/read-aloud/context`: Refine's own context readers with
  a `before` cut: `ClaudeReader.context`, `ClaudeFacade.context`, `OpenCodeManagers.history`), for any Claude main path
  (Managers, workers, quick workers, stored history) and any OpenCode session; a subagent's view has none and says so.
  No dictionary or draft blocks.
- **A long turn is rewritten in passes** (`read-aloud.js` `splitPasses`, `rewrite`), so the voice starts after the first
  pass instead of the whole rewrite. Up to 1,200 characters it is one pass, exactly the single rewrite. Longer: about 700
  characters first, then about 2,000, doubling up to 6,000, cut between Markdown blocks (never inside a fenced code
  block, a table or a list item; a heading or a line ending in a colon stays with what follows; an over-long unit is cut
  only between list items or at a sentence end; a short tail joins the pass before it). Each pass is one provider call:
  the same chat history first (on an OpenRouter Claude model its one-hour breakpoint, so every later pass reads it
  from the cache; a Claude subscription pass relies on the CLI's own caching), then **what was
  already spoken** (`<spoken-before>`: the earlier passes' rewrites), **the part to rewrite** (`<message>`) and **the rest
  of the message, raw** (`<message-after>`), the way Refine frames a selection with its draft before and after. This
  full frame stays unchanged for source messages up to 16,000 characters. Above that source length, every pass keeps
  the same cached history and current part, but its before-frame carries the active `##`/`###` hierarchy found in the
  full rewritten prefix plus at most 3,000 trailing spoken characters; raw ahead is at most 2,000 characters. Heading
  seam deduplication still uses the full prefix. These frame labels/tails never replace the complete saved words or
  Copy text. Each pass is saved the moment it lands and goes straight into the player's queue; the next pass is sent
  at once (not when the audio ends). A failure names the pass and keeps what was saved and plays.
- **Prompt caching per provider** (measured 2026-10-26): a **Claude subscription** pass relies on the CLI's own native
  caching and records those cache counts with no dollar cost. **OpenRouter** caches a Claude model only at Anthropic's own
  breakpoints, which Refine's plain string prompt does not carry (0 cached tokens on a repeat); Read Aloud's calls
  (`routerCache` in `refine-core.js` `callOnce`) send the same one-hour breakpoints in content parts there, so a
  repeat read 10,459 of 10,828 tokens from the cache ($0.0038 instead of $0.0435). Refine's own OpenRouter call is
  unchanged. **DeepInfra** caches a repeated prefix by itself (GLM-5.2: 7,424 of 7,547 tokens on a repeat). Read Aloud
  records the routers' cache counts with their cost and a subscription pass's counts without one; Refine's cost line
  shows none for routers, as before.
- **The prompt** has Refine's four-part structure and anti-injection order (`<chat-history>` · the `<message>` with its
  speaker · the final fence) and lives beside Refine's in `static/refine-defaults.js` (`READ_ALOUD_*`,
  `READ_ALOUD_PARTS`). Edit it in ⚙ Refine settings → 📜 Prompt, the four **Read aloud ·** parts; overrides are saved as
  `refine_read_aloud_*` (imported/exported with the other `refine_*` settings), and Restore default deletes one. It turns
  handles, hashes, paths, code, tables, lists and emoji into spoken English while keeping every point, the order and the
  speaker's voice. **Section headings are strongly requested**, even when the original has none: short `##` topic
  labels, `###` only for useful subsections, never a heading over every paragraph. When there is clearly more than one genuinely distinct topic, a topic of only one or two sentences may have its own section. A short single-topic message still needs no heading. The player displays
  them as headings and voices each label once as a short lead-in, without the hash marks or the word “heading”; other
  Markdown is stripped before synthesis too. A pass's two extra blocks have fixed wrappers (`READ_ALOUD_SPOKEN_BEFORE_PREAMBLE`,
  `READ_ALOUD_MESSAGE_AFTER_PREAMBLE`; not editable parts, so they stay labelled under older overrides), and the default
  system prompt explains parts and seams (continue the active section and its heading hierarchy, nothing said twice,
  no restarted headings or wrap-up before the last pass). Identical active headings echoed at a pass's start are removed
  without editing the saved prefix or prose. Saved prompt overrides still win: **⚙ → Restore Read Aloud prompt defaults**
  in the pop-over (also in phone Refine setup and desktop settings) removes only this browser's four listening-prompt
  overrides, not Refine's. Then **↻ Regenerate**; a page reload alone does not update an overridden prompt or saved reading.
  The desktop Prompt editor can still restore/edit each part separately.
- **Saved results:** on the pane server, `~/.local/state/opencode-companion/read-aloud/` (`items/<id>.json`: the text,
  its parts, the voice and how it was made; `audio/<id>/<n>.mp3`, with explicit voice variants at
  `audio/<id>/v/<synthesis identity>/<n>.mp3`), keyed by backend + conversation + message + part
  (`text` or `thinking:N`). A long turn's reading is saved pass by pass (`POST` with `run`, `segment`, `done`: an
  incomplete item that grows; each pass gets its own parts, the first one short, and parts never move, so a replay reuses
  every MP3); one whose rewrite stopped part-way (a closed page, a failure, Cancel) is rewritten again on the next click,
  and a pass from a run that was replaced meanwhile (another tab) is refused. A second click replays at once; a message that changed since is flagged. Bounded: least
  recently used items lose their audio past `cache_max_mb` (default 2,048 MB), and at most 3,000 items are kept; delete the folder
  to clear it. One lazy in-memory item/audio-size index replaces the per-synthesis disk inventory. Use timestamps update
  in memory on every read; use-only writes happen at most once a minute per item. The index counts both original and
  variant audio, including after restart, and item audio eviction removes both. Existing parts, voices and MP3s are not migrated.
- **ElevenLabs is called by the server only** (`read_aloud.py`), with the widget's request: Multilingual v2,
  stability 0.5, similarity 0.75, speed 1.2. New parts never merge paragraphs; a long paragraph splits at sentence/word
  boundaries up to 600 characters (or `chunk_chars` if smaller), with its headings attached to its first piece. A short
  first part (`first_chunk_chars`) is retained for every pass, including when paragraph separation would otherwise
  remove that fast opening cut. Display headings and markup-free speech are saved separately; existing items are not
  migrated or rechunked. The next part synthesizes while one plays, network/429/5xx retried with
  backoff. Neighbouring text goes along as `previous_text`/`next_text` (not billed: the `character-cost` header counts
  the part alone). **Settings:** `~/.config/opencode-companion/elevenlabs.json` (mode 600, never in the repository):
  `api_key`, `voice_id`, `voice_name`, `model_id`, `voice_settings`, `chunk_chars` (1000), `first_chunk_chars` (350),
  `continuity_chars` (500), `playback_rate` (1.35), `output_format` (`mp3_44100_128`), `cache_max_mb`. It is re-read when
  it changes. Without it the rewrite is still saved and the player says how to set it up.
- **🔊 Read Aloud settings** (one section, `read-aloud.js` `settingsPanel`): on the phone in **Refine setup**, on the
  desktop in **⚙ Refine settings** under 📜 Prompt, and behind **⚙** in the pop-over. Rewrite/voice configuration is stored
  on the pane server, so phone and desktop share it; the server is read only when the section opens. **Rewrite model:** *Same as
  Refine* (the default), or a provider's model from Refine's model lists in this browser (or *Other … model id*), saved
  in `~/.config/opencode-companion/read-aloud.json`; a router model uses that provider's Refine API key in this browser,
  while Claude needs none, and history stays Refine's. **Rewrite thinking:** *Same as Refine* (the default), or one of Refine's own levels (low,
  medium, high, xhigh, max), chosen independently of the model and saved in the same file; each provider receives it
  exactly as Refine sends that level, and the rewrite's time limit scales with it. **ElevenLabs API key:** paste to set or replace it; it is written to
  `elevenlabs.json` (mode 600) and only its last four characters come back; **Test** makes one subscription read (no
  characters billed) and says OK with the usage, or why not. **Voice:** a named account-backed dropdown. Opening this
  section reads the saved choice and automatically loads an uncached account list; **↻ Load voices** refreshes it
  (with the account's speech models; cached per key in the state folder's `elevenlabs-catalog.json`). A failed or
  malformed list leaves the saved choice and last-good options intact and says so beside the dropdown. The private
  `configPath` is shown there: voice id/name are real preferences in `~/.config/opencode-companion/elevenlabs.json`,
  alongside the server-only key, not a second Engine Room settings system or a browser-only default.
  **Speech model:** the account's TTS models, else a fixed list; default `eleven_multilingual_v2`. A new voice or model
  applies to readings made from then on. Opening a saved reading keeps its captured voice; the direct player dropdown
  can switch that reading live without Regenerate. Changing a settings dropdown never interrupts current speech,
  deletes a reading or rewrites it automatically. Newly requested
  lead-ins and countdown cues use the current choice through the server's text/voice cache; old legacy cue items stay
  untouched, but no page-global clip can hold their old voice over a successful save. Account reads occur on Test or
  catalogue load/refresh; synthesis occurs only for playback.
  **Spoken lead-ins** is separate and origin-local (`pane_read_aloud_lead_ins_v1`, `on`/`off`, default on even when
  storage is unavailable), alongside the existing local rate and default-off Auto-play opt-in. It speaks known raw
  reading date/time, transition, document last-change/name and section n/N/title facts, never a date guessed from
  a caption, then how many unread replies are below this one ("Two more unread below.": `seen-latest.js`
  `unreadBelow`, by the Rounds pill's definitions; none below says no count, and the ones above are never counted; the
  Next unread button keeps its own count). Every lead-in, and the Auto-play cue, plays at the player's current speed,
  as the reading does. Browser-local Today/Yesterday/weekday/older date/year wording omits unknown times. Switching speech off
  stops cue speech, not the visual countdown, rate or mark opt-in. Cue and first-part preparation run concurrently,
  but actual sources/handlers sequence on the one unlocked element under latest playback intent; taps, pause, restart,
  close, Regenerate and switches cannot be taken over by an old cue. Optional cue failure falls through to the usable
  reading, with no watchdog. Cue end is never body end and cue text never enters Copy or repeats saved heading speech.
- **Routes** (the `/m` origin guard): `GET /api/read-aloud/context`, `GET`/`POST /api/read-aloud/item`,
  `POST /api/read-aloud/audio` (one part's MP3), `POST /api/read-aloud/cue`, `GET`/`POST /api/read-aloud/settings`, `POST
  /api/read-aloud/settings/test` and `/settings/catalog`. A pane restart waits for the POSTs and for the page's `read-aloud`
  activity lease while a rewrite runs.
  - **Optional item deltas:** `since=N` on GET, or integer `since` on a save, means the number of parts already held.
    The reply's `item.chunks` contains only parts at/after N, with their absolute indexes; `item.text` is omitted,
    `item.since` is the actual start and `item.chunkCount` is the total. Metadata, `complete`, voice and config remain.
    A replacement save (or N beyond the total) resets the start to 0. The existing browser rewrite job requests these
    deltas on growing saves, then publishes one coherent full item: exact spoken joins, contiguous absolute parts and
    current metadata/completion. Empty equal-to-total deltas can update metadata without duplicating blocks. Both
    `createdAt` and `sourceHash` identify the generation; resets replace rather than append. A gap, missing prefix or
    unexpected generation recovers with a full GET **without `since`**, never `since=0`. Initial saved lookups and
    compatible older full replies remain full; there is no extra poller or player.
  - **View sections** are ordinary saved items with `{backend: 'view', conversation: 'doc-<16 lowercase hex of document identity>',
    message: 'sec-<24 lowercase hex of section text>', part: 'text'}`. The document identity stays stable across edits;
    the document-content hash is separate. This foundation does not yet put a Read Aloud button in View.
  - **Cue clips:** POST `{schemaVersion: 1, text}` (nonempty, at most 240 characters) returns one MP3 with the audio route's
    `X-Read-Aloud-Cached` and `X-Read-Aloud-Seconds` headers. Exact text plus voice/model/settings/output format shares
    one synthesis across devices and restarts; a renamed voice or API-key change reuses it. Today's Auto-play cue and
    its old fixed-key items remain untouched; all current cues use this route, shortening optional labels to fit, never body words.
  - **Captured audio:** `POST /api/read-aloud/audio` keeps `{schemaVersion: 1, id, chunk}` and accepts optional
    `generation: {createdAt, sourceHash}` (the saved item's finite numeric timestamp and 64 lowercase hex source hash).
    Player loads/refetches always send both captured fields; the store checks them before synthesis or a cached return
    and rejects replacement across synthesis too. A different timestamp is a different generation even with the same
    id/source hash: HTTP 409 `replaced`, not replacement MP3 bytes. Same-generation appends, ordinary refetch and MP3/cache/
    seconds headers are unchanged. Old unpinned callers, preparation's cache warm and both cue paths keep their existing
    interfaces. Optional `voiceId` explicitly re-voices one part with the captured model, voice settings and output format;
    it does not update the saved voice or text generation. Each synthesis identity has its own cached MP3 and flight;
    selecting the captured voice reuses its ordinary part. Response duration/cache headers describe the requested voice,
    while item chunk metadata continues to describe the captured voice. The current player and its warm preparation
    carry an explicit audition voice; ordinary callers omit it and replay the original. Another device's pinned reading
    is not invalidated by a voice switch. Both cache paths retain the same LRU owner and genuine replacement checks.
- **Document sectioner API and player admission:** `static/read-aloud-doc.js` exports `globalThis.opcReadAloudDoc`.
  The phone and desktop conversation pages load it before the existing player for native long-source admission. It owns
  no player, DOM or shell bridge; this does not add a live View opener/host. `section(text, {gatheredTags: false})` synchronously
  returns `{text, chars, target, sections, empty, message, titlesStatus}`. Its `text` is LF-normalized Markdown; all
  offsets and hashes use that same text. Each section has zero-based `index`, `start`, `end` (exclusive), exact `text`,
  `chars`, deterministic `title`, `covers` (initially empty), `minutes` (source characters / 1,200, rounded up) and
  `oversized`. `units(text)` exposes the same parser's `{kind, level, start, end, text}` slices for tests or consumers.
  `constants` exports `SECTION_MAX` (48,000), `DOC_ONE` (24,000) and `TITLE_MS` (20,000).
  - Units are headings, paragraphs, tables, intact fenced blocks and top-level list items (nested items and loose
    continuations stay attached). The DP uses `T = clamp(sqrt(N * 4,000), 16,000, 40,000)`, `DOC_ONE = 24,000`,
    `SECTION_MAX = 48,000` and the written cut/section costs, without the study prototype's extra ×4 multiplier.
    Oversized prose gains sentence-end cut points. Following the existing `cutAt` rule, a single structured unit
    (including a list item containing a fence/table) or unbreakable prose stays intact under the design's single-unit
    exception and is labelled `oversized: true`; it is never refused or silently split.
  - `await prepare({identity, text, gatheredTags: false}, options)` waits only for hashing/cache lookup, not Claude.
    `identity` is a stable string naming the document/render scope, **not its content hash**. The returned plan adds
    `hash` (the whole document's SHA-256), and each section adds `sourceHash` (its full SHA-256) and the View `key` above.
    `sectionKey(identity, sectionText)` separately computes that key. An empty/image-only document or a gathered-tags
    inventory has `empty: true`, no sections and `message: 'Nothing to read aloud here'`; View can explicitly set
    `gatheredTags` when its selection is a vocabulary inventory, not a rendered tag slice.
  - Paint the plan immediately, then `plan.titled.then(plan => repaintTitles(plan))`. The sections and keys never move;
    only `title`, `covers` and `titlesStatus` change. One `POST /api/note-writer` (`claude-haiku-5-5`, `low`) sees only a
    skeleton: sizes, first 14 headings per section indented by level, first 220 prose characters. It asks for titles
    covering the whole section, parses `N | TITLE | COVERS` and keeps deterministic titles for missing/malformed rows.
    Failure or the 20-second request abort resolves normally with deterministic titles (`titlesStatus: 'fallback'`).
  - Device cache: `pane_read_aloud_doc_v1:<document hash>` in localStorage holds boundaries/titles, never another copy
    of the document. A settled model result or fallback is reused until the content changes or that cache is cleared;
    keys are recomputed for the caller's current identity. Concurrent opens share one titling call. Optional `options`
    injects `storage`, `fetch` and `timers` for offline tests; unavailable storage does not block reading. No new route
    or whole-document model call is involved.
  - `open({text, title, document: {identity, modifiedAt, gatheredTags}})` creates/unlocks the same sheet/audio
    synchronously, then awaits only A4 hashing/cache lookup. Its returned view publishes `plan` and immediate deterministic
    Contents; title completion changes labels/covers/status only for that same live plan. A section tap starts its exact
    LF text as an ordinary bounded reading; opening the document does not rewrite every section. Ready/heard are display
    state, not durable read marks. Single-section input needs no multi-section bar; empty/image-only/vocabulary inventories
    say `Nothing to read aloud here`, while numeric prose and rendered tag slices remain readable.
  - Complete uncached or explicitly regenerated native source above A4's `SECTION_MAX` uses the same plan once, with
    identity `'native:' + JSON.stringify([backend, conversation, message, part])` from its captured native key. A complete
    saved old long native reading replays unchanged; there is no migration or silent rechunking. Shorter native input
    keeps rewrite-topic Contents. A4 alone owns the square-root sizing rule and the roughly 30–40 source-estimated minute
    starting target for long documents; there is no second sizing API/control. Its indivisible `oversized` section passes
    through once without recursive admission or a new size refusal. Existing provider/output/save limits still report
    honest partial/failure outcomes rather than unconditional success.
  - Native identity/context stays separate from section cache identity: `spec.native` captures `{key, itemKey, readKey,
    contextQuery, time}` before awaits, where `key` is `{backend, conversation, message, part}`, item/read keys are available
    server-stamped strings or null, and time is raw Unix seconds or null. Desktop/phone builders copy `event.time` only.
    The original explicit `contextQuery.before` wins, with the original native message as the legacy fallback; explicit
    no-context stays none. A `sec-…` cache message never becomes a native item/read key or before cursor.
- **One optional playlist interface:** `spec.playlist` has `kind: 'rounds' | 'sections' | 'items'`, synchronous `state()`
  and `leadIn(readingSpec)`, side-effect-free `prepare()` returning the next captured spec (or null, possibly promised),
  and `go({direction: 'previous' | 'next', mark, open})` returning a notice/null (possibly promised). State is null or
  `{position, count, previous, next, more, upcoming, labels: {previous, next, markNext}}`: position/count are nullable
  one-based integers; `upcoming` is a full ReadingKey or null; `more` is the owner's unread count besides this reply,
  never parsed from a notice. Null previous/markNext labels hide those actions; booleans only describe availability.
  `LeadIn` is `{time, conversation, document, modifiedAt, section, transition, below}`, with nullable raw Unix seconds,
  nullable labels, nullable `{position, count, title}`, and `transition: 'start' | 'next' | 'wrapped'`. A document's
  `modifiedAt` is a known source fact, never render time. Generic documents do not fabricate a native message identity.
  The supplied `open(nextSpec, notice?) -> boolean` reuses this player's audio and refuses publication after close or a
  newer playback/navigation intent. Previous/ordinary Next/internal moves pass mark false; only explicit Read & next
  or the existing opted-in genuine outer-round end passes true to a rounds adapter. Items is playback-only for the ★ list's
  own walk (above), that saved-order consumer: it marks nothing and its Next never passes a mark. Legacy `next` becomes rounds with no Previous/unsupported count or
  position, full scope-qualified upcoming text key, preserved null state/counts/notices, and exactly
  `next.go({markCurrent: mark, open})` — never a new mark field sent to that old callback. Preparation rechecks current
  full key, captured source and intent before warming/handover, retaining its requested key separately from any first
  section cache key. Existing `prepare(spec) -> {key, done, handOver, cancel}` meanings remain.
- **Measured** (2026-10-26, a 2,946-character Manager reply with two Anchor Point handles, 20 KB of context, Opus 5.5
  at medium): rewrite 9.0 s (~$0.10, cold cache); its 322-character first part synthesized in 4.5 s (a 786-character
  one took 8.6 s), so the first audio about 13.5 s after the click, the next part ready long before the first ends;
  2 min 32 s of audio in all; a replay's first part from the cache in 23 ms.
- **Measured in passes** (2026-10-26, Opus 5.5 at medium, real turns): a 5,356-character Manager reply with 100 KB of
  context, first audio **21.7 s → 7.8 s** (warm cache; 11.7 s cold), 3 passes all rewritten by 18 s, before the first
  part had finished playing, every later part ready 3.5 s or more before it was due; a 12,557-character message of Dan's
  with 54 KB of context, cold, **30.7 s → 9.7 s**, 4 passes done by 31 s. First audio is now the first pass (about 3.3 s
  warm) plus the first part's synthesis (4.3–6.1 s). Cost: a few cents more per long turn (each pass re-reads the cached
  history and sees the message once more): $0.090 vs $0.087 warm, $0.32 vs $0.25 cold.
- **Activation:** every Manager App change — browser/player/native-admission assets and server changes alike —
  requires a guarded pane-server restart (`transcription-pane/start.sh restart --max 1800`) first, then a page reload
  on desktop and phone; loading A4 alone is not a live View activation.

## Running it

    bash transcription-pane/start.sh            # start (WSL, 127.0.0.1:9911)
    bash transcription-pane/start.sh stop|status
    bash transcription-pane/start.sh restart [--max SECONDS]

**`start.sh restart` is how the pane server is restarted — required for server-executing Python changes
(and any browser/NEXUS change paired with them) and to fetch GitHub-side merges.** Pure browser-only
companion changes (`transcription-pane/static/*`, Help content, shared watcher JS) and already-local
NEXUS renderer updates go live on a desktop and `/m` page reload without restarting the server, because
HTML routes select the newest locally published `refs/remotes/origin/main` snapshot when the server's
executing Python closure (`transcription-pane/*.py` and imported `scripts/**/*.py`) is unchanged
(`docs/architecture/opc-runtime-code.md`). When server-executing Python and browser/NEXUS assets both
change, the server holds the working startup `(C0, N0)` pair and displays a compact expandable amber
title-bar notice (`page-source.js`) until restarted. `start.sh restart` refreshes both companion and
NEXUS `origin/main`, waits for a quiet moment (`tools/pane_quiet.py`: no Send, Refine, control,
reconnect or launch in flight in the pane on `/api/pane-quiet`, and every live Manager's reply finished
— host records: turn closed, no Send unanswered; a Manager only waiting on a background task is quiet —
two checks a second apart), then stops, starts on the new bound snapshots, and verifies
`companion_source` and `nexus_source` on `GET /api/pane-quiet` (which also reports additive
`page_source`). Once restarted, open pane tabs resync by themselves for server-only changes, and
desktop + `/m` browser reloads load updated browser-side assets and clear any restart notice. Never
accept a change as live until confirming `git merge-base --is-ancestor <commit> <active_commit>`
against `GET /api/pane-quiet`. From a Manager's own turn, run it in the background (`--max 1800`): it
restarts once that turn ends. `--max` gives up (exit 3, nothing restarted). A pane server older than
the quiet check is waited on only for the Managers' replies, once.

`~/.local/state/opencode-companion/transcription-pane.log` uses the same 4 MiB diagnostic bound, keeping a
recent 2 MiB tail on overflow. `start.sh` trims an already-oversized log before launching the server and drains
stdout/stderr through the bounded sink without changing the server PID, stop or quiet-restart behavior.
View request timings go to `~/.local/state/opencode-companion/view-latency.jsonl` (or the same path under
`XDG_STATE_HOME`), through that existing bounded sink on a separate log thread. `X-View-Trace` joins the real
App route to MCP construction, initialize, notification, response headers and complete body observations.
The log contains scalar timings and explicit node handles, never credentials, headers or document bodies.

The App's own sampler (`pane_sampler.py`, P3 W2.0) writes to `transcription-pane.log` too, so a CPU episode names
its consumer. A request over 250 ms of wall time or 100 ms of its thread's CPU gets a `route {…}` line: the route
(its path, ids written as `{commit}`, `{path}` or `{sessionID}`), method, status, wall and CPU ms, reply bytes, the
`X-Pane-Tab` when sent, and the App's thread count. Each minute, one `route-minute {…}` line per route gives its
count and its total and maximum wall and CPU. The `pane-sampler` thread reads `/proc/self/stat` every 5 s; when the
last minute used more than one core it writes at most one block a minute: a `sampler {…}` line, a `sampler-thread`
line for each of the twelve busiest threads (name, CPU seconds, top eight frames), and from 30 threads a
`sampler-waiters` count by top frame. It only reads; it changes no answer.

`server.py` serves the page, proxies `/oc/*` to the OpenCode service with its Basic auth (the password never
reaches the page; base URL and password come from `scripts/oc_client.py`), and relays the watcher's reports
(`/api/active-session`).
Normal Send goes through pane-only `/api/send`, which performs the guarded thinking bridge and then submits
OpenCode's text prompt. The watcher origin is restricted to the two loopback CodeNomad URLs; the Send bridge
accepts same-origin pane JSON only and does not expose a general browser-control interface or credentials.

**Activate this bridge after an update:** reload the unpacked extension in `chrome://extensions`, reload
CodeNomad, restart the pane server with `start.sh restart` (it waits until no Send/Refine is in flight), and
reload the pane. No OpenCode/proxy restart is needed.

### NEXUS document view bridge

The pane's `/api/glimpse/render` reads through the existing NEXUS daemon render funnels,
without a model, conversation, SDK installation or daemon restart. POST JSON
`{"kind":"parcel","value":{"node":"<handle>"}}` for a node, or use a group,
subtree, Dock, tags/symbols or saved formal render specification. `kind:"estate"`
uses the daemon's estate output, including its headings. Optional view overrides are
`headings_only`, `sort_by`, `sort_direction`, `recent`, `recent_by`, `ancestor_notes` and
`include_archives` (a boolean, forwarded to `glimpse.run`, `glimpse.estate` and `anchor.dock.render`);
direction requires explicit `created`/`modified` sorting. A parcel may also ask
`include_rows: true` (never an estate): the reply then adds the daemon's own `rows` (its modal
row authority's canonical rows: `uuid`, `ancestor_path`, `occurrence`, `depth`, `name`, times)
and the resolved `render_spec`, forwarded unchanged beside the same Markdown; `bytes` still counts
the Markdown only, and the 16 MiB wire limit covers the whole reply. A daemon from before
`include_rows` refuses it with a structured `forbidden_parameter` naming it: the bridge renders once
more without only that option and answers document-only (no rows), with no remembered capability,
so the daemon's upgrade shows on the next render. Other errors (a stale row focus included) stay
errors. Returned Markdown is unchanged; the daemon's own status lines on that envelope (the
⚠️ ARCHIVED NODE banner, each `resolved: … (corrected from …)` handle correction, the *📦 N archived
subtree(s) … left out* footer) come back as `notices`, never spliced into the Markdown (a plain
Markdown reply already carries them in its text), and the footer's count as `archivesLeftOut`. A daemon fault's text is its own `message`, never a
dict's repr. `renderedAt` is render completion time, **not** the age of the daemon's cache export.
`GET /api/glimpse/catalog` returns groups/favorite Docks in the daemon's order, keeping partial
results if an inventory fails; each Dock row carries its `depth` among the listed Docks
(`dock_depths`: `dock.list` rows come depth-first with their ancestor paths, so a Dock nests under the
nearest earlier Dock whose path prefixes its own, as the extension's Dock tree nests them) and its
`favorite` / `local` marks (`dock.list`'s `is_favorite` / `is_local`). `POST /api/glimpse/docks` with
`{"all": bool, "local": bool}` re-reads the Docks alone: `all` is `dock.list favorites_only: false`,
`local` adds `include_local: true`, `{}` is exactly the catalog's favorites call; a failure comes back
as `errors` beside an empty list. `POST /api/glimpse/ancestors` with `{"handle": "…", "uuids":
"leaf"|"every-level"|"none"}` (default `leaf`) returns `node.ancestors`' Markdown (the F3 chain) as
`markdown`. Manual handles remain usable with an empty catalog. Only an explicit
`POST /api/glimpse/cache-refresh` with `{}` refreshes that cache; attempts (including
failed ones) are limited to one per 30 seconds. Ordinary Render/Refresh never does it, and View
has no button for it (refresh the cache in Workflowy, or ask an agent).

Keep a Workflowy tab with the NEXUS extension open on the PC for groups, Docks and
symbols. Without it the diagnostic says: “Open a Workflowy tab with the NEXUS extension
on the PC; groups/Docks/symbols need its settings. Raw node/subtree works without it.”
Raw node/subtree reads have no tab-health or catalog prerequisite. Connection URL and
bearer-token lookup come from `scripts/oc_view.py`; credentials remain on the server.
These APIs, `/glimpse.html`, `/glimpse.js`, `/glimpse.css`, all `/nexus-md/` files and View's image routes
(`/files/…`, `POST /api/files/meta`, `POST /api/files/list`; below, under *View: images, the lightbox and side by
side*) use the same loopback/opt-in Serve origin policy described below, with no cross-origin preflight.

`/nexus-md/` serves the extension's **actual files**, not copies or the pane chat's marked18:
`glimpse-md-render.js/.css`, marked15, the KaTeX initializer/overrides and KaTeX JS/CSS/fonts, and beside them the
image lightbox (`glimpse-lightbox.js/.css` and the vendored `photoswipe/photoswipe.umd.min.js/.css`).
At startup, `~/.config/opencode-companion/pane-glimpse.json` may select their checkout:

```json
{"nexus_checkout":"/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools-wt-paneviews"}
```

That is tonight's B1 worktree setting; merging NEXUS first is unnecessary. **Absent file**
defaults to `/mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools`.
Invalid configuration lets the pane start, while View's renderer files report the settings file and reason without using another checkout. Missing renderer assets name the checkout/file and say
“set nexus_checkout in ~/.config/opencode-companion/pane-glimpse.json, then restart pane”.
There is no local renderer or marked18 fallback. After NEXUS is merged, the setting can
point to main (or be removed) before another pane restart.

**Activation:** set this local, uncommitted JSON setting, then run
`bash transcription-pane/start.sh restart` from the companion checkout, **in the background**
from an active Manager turn so the existing quiet gate can proceed when that turn ends.
Reload the View page after its browser files are available. This restarts only the pane;
do not restart the daemon, OpenCode, Claude host or extension for this bridge.

### View: NEXUS documents on the desktop and the phone

**View** shows a Dock, slice group, node or saved render specification exactly as the Workflowy
extension's Markdown dock does, by the same code: `static/glimpse.html` loads the extension's own
`/nexus-md/` files (marked 15, KaTeX and its initializer, `glimpse-md-render.js/.css`) and paints
`GlimpseMd.toHtml`'s HTML straight into the page (raw note HTML stays live; no sanitizer, no frame
around the document). `glimpse.js` holds the request, the returned Markdown with the daemon's
rows and render spec, the view/find state and one pending refresh observer; it reads only the bridge routes above. No key, setup
or model call.

**Refresh activity while View waits:** desktop, `/m`, normal and Maximized View share one
small inline line. It reads `GET /api/glimpse/refresh-activity` alongside a pending render,
immediately and then on a one-second cadence with one status GET in flight, only while View
and the browser document are visible. The App reads the existing separate broker directly,
with its server-only token, without MCP initialization or a callback to the daemon. No App-wide
sampler, cross-request status cache, setting, cache refresh or render timeout is added.
Recent reports distinguish map work, queued/running cache work and final cache responsibility;
recent quiet facts remove the explanation. Old positive evidence keeps its original date and
says current status is unavailable. Unavailable never means idle or prevents reading. Each hop
conservatively advances the observation's age; no read, hide/show or resume renews it.
The held document, Source/Find/Copy and surrounding controls stay usable. Status settlement
cannot settle, repeat or abort the render. Refresh activity is not proof of a wait's cause,
and refresh completion does not promise delivery of that particular page.
Older or unreachable brokers/producers yield unavailable status without changing ordinary View.
Activation needs source integration/publication, the Manager's guarded App restart and desktop
and `/m` reloads, plus attended daemon **and broker** loading; a warm daemon restart alone reuses
the old broker. Existing-binding WSL reachability and loaded source identities still need their
authorized release checks. See `docs/architecture/opc-view.md` and NEXUS `docs/REFRESH-ACTIVITY.md`.
**Tables** follow the shared renderer, as in the dock (NEXUS `glimpse-md-render.css` and `installColumnGrips` in
`glimpse-md-render.js`, 2026-11-11; `glimpse.css` adds no table rule): columns size by content (automatic layout), words
stay whole while code and links may break anywhere, every cell keeps a 10ch floor (never a letter a line), and a table
too wide even at its minimum scrolls sideways inside the document box (the page is capped at 1,100 px, maximized too).
A header's bottom-right corner drags its column wider or narrower (a press freezes the table's current widths; the
other columns stay put). A NEXUS change here needs only a View reload: `/nexus-md/` serves the checkout live.
On the desktop it opens in place, never in a new tab: in Claude mode as the **📄 View** pane at the right (the
header's sixth pane toggle), in OpenCode mode as a sheet over the pane with **Close** (the same header button; both
below, under *View history*); dictation stays put. `http://127.0.0.1:9911/glimpse.html` still
opens it on its own, and on the phone it is `/m`'s **View** tab (below).

- **Back from an HTML report:** a report link still opens inside View. Once the frame leaves View, **← Back**
  appears in the desktop's yellow View title bar (also in OpenCode mode's sheet); the phone shows **← Back to View**
  above the report. It returns to the document, inner-history cursor, render options and reading position left behind,
  without a new daemon render. The host keeps one temporary return point in memory (`static/view-frame.js`,
  `glimpse.js` `returnPoint` / `restorePoint`, the existing `view-history.js` snapshot); it reads no cross-origin history,
  changes no links and creates no report catalogue or persistent store. A later departure replaces that one point.
  Run a guarded pane-server restart, then reload the desktop App and `/m` to activate these browser assets.
- **Layout (2026-11-01, one header row):** one row of controls at the very top, in every mode and width: ‹ · *the name of
  what is on screen* (n/N and its description dimmer under it) · › · 🕘 Recent roots (where the row has room: 600 px and
  up, so the iPad and the desktop column; a phone reaches it first in ⋯) · **★ Saved views** (the ★ button, phone too) · **⋯** · maximize (below, under *View history*).
  Everything else is one tap away in **⋯**, each item its own sheet or panel, never a fold inside a fold: 🕘 Recent roots,
  ★ Saved views, 💥 Boom, ⚖️ Desk decisions, ⚓ Docks, 🧩 Slice groups, 📋 *Paste a handle or spec…*; then this view: *Where it lives*, 🔍 *Find*, Source ⇄ Rendered,
  Copy MD, Refresh, ⚙ *Options…* (and ☀ on the page opened on its own). A *★ Save this view* belongs first in that second
  part. Under the header row: the Find bar while it is open, the status lines (*Compact view* with **Full**, errors, the
  daemon's notices, the archives line, the catalog's errors, short notes such as *Copied*), the **Outline**, the document.
  Nothing shown yet, there is no header row: the empty View offers Recent roots (with its count), Saved views, Boom, Docks, Slice groups and
  Paste, one tap each. Phone and desktop share this; the desktop is denser.
- **Divider:** a horizontal grip (a hairline with an iOS-style pill, 26 px tall for a thumb) between the outline and the
  document. Drag it with a thumb or a mouse (pointer capture, `touch-action: none` on the grip), or focus it and press
  Up/Down (5% of the page) or Home/End. It sets the outline's maximum height: a drag stops at the content's own height and
  always leaves the document 64 px. Remembered per device as a fraction of the page height (`localStorage`
  `pane_view_splits_v1:‹embed›`), so a rotation keeps the proportion; it shows only beside an unfolded outline.
- **Docks and Slice groups (⋯, or the empty View):** two pickers, each its own sheet over the whole frame, as the Workflowy
  Chrome extension shows them (`static/view-pickers.js`, from one catalog read when the page opens). **Docks**: every favorite
  Dock nested under its parent Docks with a faint guide per level, its `[ap:…]` dimmed after the name.
  **Slice groups**: the extension's pipe-delimited hierarchy by its own code (`parseSliceGroupName`,
  `buildNestedDisplayItems`, copied verbatim; `tests/view-pickers.test.cjs` runs the extension's copy
  beside it): `A | B | leaf` nests under the sections A › B, a trailing `[n]` orders a group among its
  siblings, a leading `[n]` names a dummy expander (a section kept even when empty, ordered by its `[n]`),
  unindexed entries last and alphabetical; a section without an expander of its own still shows, a
  duplicate expander shows empty with the extension's warning. Sections start closed and stay as left
  on this device; a group shows its short name (its label *Slice group · ‹name›*). Big rows wrapping to two lines,
  scrolled to the current one (marked), a **Filter by name** box (a Dock keeps the Docks it nests under, dimmed; slice
  groups open every section), and a tap renders and closes it (**Close**, the backdrop or Escape close it too). The
  Docks there have two switches, as `anchor.dock.list` has them: **All Docks** (not just ⭐ favorites:
  `favorites_only: false`) and **Local Docks Ⓛ** (`include_local`); a list with them marks ⭐ and Ⓛ after each name,
  its title says *All + local Docks*, and the choice is remembered per device
  (`pane_view_dock_list_v1:‹embed›`), read again after the catalog on the next load. A failed read keeps the list on
  screen and says so. Slice groups have **Open every section** (the extension's expand-all). **Paste a handle or spec…**
  (⋯) drops a panel under the header row: a handle read as **Node** (its note), **Subtree** or **Dock**; or a spec, a
  parcel or formal specification (JSON or a slice-group name) as **Parcel**, or a named estate / estate payload as
  **Estate**, as chosen. An odd spec goes to the pane as typed, and its refusal is shown. A render from it closes it.
- **Compact on a phone:** in `/m` or on a narrow screen a Dock, group, subtree or parcel spec
  starts with **Headings only** (the daemon's own option), labelled *Compact view* with **Full**,
  which renders the same scope without headings-only or a recent window. A node or symbols render
  their body. An estate (a spec sent as **Estate**, or a named estate opened from its handle, below) sends
  `headings_only` only when it is ticked, on the phone too, so each parcel keeps its own read (`{node}` its body,
  `{dock}` headings); the as-of line says *each parcel's own read*. A row tap on the phone's default compact view
  also shows the note's full text.
  The desktop opens full. A ticked/unticked **Headings only** holds for later choices.
  **Options…** (⋯, a panel under the header row: the as-of line first, then Headings only; **Include archives 📦**; order: **Saved order** = the scope's own, a slice group's saved sort else the
  outline, **Document order** = the outline whatever was saved, or By created / By modified with a
  direction; recent) re-render the current document at once, the panel staying open. **Include archives** (off by default; sent only when on)
  renders the current request again with `include_archives: true` (a tapped row stays that row) and holds for later
  choices; the export archives' subtrees then appear read-only, marked 📦. **Full** also drops a pasted
  specification's own `since` window (the history keeps the spec as pasted); a pasted `content_format:
  'raw_text'` specification is painted as plain text, as the dock paints it.
- **Source ⇄ Rendered**, **Find** (⋯: a bar under the header row, kept in Maximized; the dock's grammar: words, "quoted
  phrases", `*`/`?` globs; ‹ › wrap; Enter / Shift+Enter; typing switches to Source; **Done** or Escape clears it and goes
  back to Rendered when Find had shown Source), **Copy MD** (the whole Markdown as returned, whatever is mounted) and
  **Refresh** (the same request again) never touch Workflowy's cache. Source ⇄ Rendered closes the menu so the changed
  document is visible; Copy MD keeps its receipt open. Labels and the smaller notes are part of each button's target.
- **Size and dates:** quiet lines above the outline on desktop and phone show `held.bytes`, the UTF-8 size of the one returned
  Markdown string (1 KB = 1024 bytes), and the rendered nodes' own cache dates and times (browser time zone): one node's
  created/modified, or the earliest creation and latest modification across all rendered nodes, heading scaffolding included.
  A row focus uses its exact occurrence, ancestor spine and subtree, not the whole outline; Maximized hides both lines.
  Estates and old document-only replies omit dates: `glimpse.estate` lacks per-entry rows/timestamps. No extra lookup or
  measurement, and render completion is never node age; an included node with a missing endpoint makes that endpoint unknown.
- The as-of line (in Options) names the document and says *Rendered at ‹time› · daemon cache snapshot*
  with the applied options and its size: the render time, not the cache's age. The daemon's status lines
  for the document (an archived node, a corrected handle) show above the document; its archives-left-out footer
  becomes one plain line, *📦 N archived subtrees were left out* with **Include them** (one tap turns Include archives
  on), or *📦 Archives included* with **Leave them out** (from the reply's `archivesLeftOut`, its notices, or the end
  of a plain Markdown reply such as an estate's). A
  failed render keeps the previous document, labelled *Last successful*, with the error in plain words
  (and *Still showing the last successful: …*), in a band that scrolls inside a fifth of the screen.
- **Outline** (above the document; *Outline · N nodes*): the dock's row list, its table of contents, painted by the
  extension's own `GlimpseMd.renderRowList` from the daemon's rows: the same names, indent, guides,
  order, hover times and day lines (under a date sort) as the dock. **Tap a row** to read that
  occurrence alone: the held render spec goes back to the daemon with its focus set to the row;
  on the phone's default compact view it also sets `headings_only:false` to read the body. A hand-ticked
  **Headings only** or a wide page keeps the spec's setting. A repeated node's other occurrence is its
  own row, and the whole list returns with it, the tapped
  row marked. Options and Full then apply to the chosen document again; Refresh repeats the focused
  view. The region folds to one line: folded by default on a phone (a frame under 600 px wide), open on the iPad and the
  desktop; it scrolls inside a band (a fifth of a phone's screen, a third of the page
  elsewhere, until the divider under it is dragged) so the document stays readable. Ctrl/Cmd/Shift multi-row
  selection is not wired here: a modified tap reads that one row like a plain tap. Past 200 rows it shows the first 200 with *Showing 200 of N nodes* and **Show all** (and
  back), display only: every row is painted and held, nothing is fetched. The phone shows no
  📘/bullet/halo icons: those come from Workflowy's live page, which the daemon's rows do not carry.
  An estate has no list; a daemon or renderer checkout from before the row list shows the document
  alone, as before.
- **Where it lives:** while one node is on screen (a Node, Subtree or Dock handle, a picked Dock, a tapped row, a
  formal spec's raw root; never a slice group, tag/symbol selection or estate) ⋯ offers **Where it lives**. It opens a pop-up with that node's ancestors, `node.ancestors`' own text (the F3
  chain: H1 = the Workflowy root, one heading per level, the node as the last • line, ⚓ ⭐ Ⓛ ✓ 🗺️ 📄 markers and the
  size metrics), painted by the shared renderer; **Leaf UUID** (F3, the default) or **Every level** (a UUID under each
  ancestor), **Copy** (the Markdown), **Close** / backdrop / Escape. A handle in it opens in View as a new entry and
  closes the pop-up. One read per chain and mode.
- A document past 200 top-level blocks mounts the first 200 with *Showing 200 of N blocks* and
  **Show all**, which adds the rest in batches; Source holds every byte; tables, code and formulas
  scroll inside the document, never the page.
- Groups, Docks and symbols need a Workflowy tab with the NEXUS extension open on the PC (the
  catalog and the error say so); a pasted Node or Subtree works without one. A missing renderer file
  is named at the top with the `pane-glimpse.json` setting and the pane's own diagnostic; there is
  no fallback renderer.
- **Activation:** a guarded pane-server restart (`start.sh restart --max 1800`, which refreshes both companion and NEXUS published snapshots), then a page reload; `pane-glimpse.json` must
  point at a NEXUS checkout that has `glimpse-md-render.js` (tonight the B1 worktree, a local
  setting only). After Dan merges NEXUS, point it back at main (or remove it) and restart the pane.
  The row list needs a daemon with `include_rows` (Dan merges the NEXUS branch and restarts the
  Workflowy MCP daemon; the extension reload is for the dock itself) and a pane serving this page
  (the guarded pane restart, then a page reload); nothing to configure. Until the daemon is restarted,
  View is the document alone, without an error.
  Evidence so far is offline Chrome fixtures; the iPhone and the live daemon are Dan's first try.

### 💥 Boom in View: what is running and what waits on you

**⋯ → 💥 Boom** (right after Saved views), or the empty View's **Boom**, opens a sheet over the whole View frame, on the
phone and the desktop alike: `oc.sh view`'s NOW list laid out as blocks, never printed text.
- **The list:** a header, *Boom · last 48h*, with **All** (every program, idle job and session in the window, as `--all`
  lists them), **↻** (a new snapshot of the list: no summaries, no model) and **Close**; then *Snapshot ‹time› · N min ago*
  (the CLI's `asOf`, aged by the pane server's clock), the counts and the CLI's notes, then **Running**, **Needs you** and
  **Finished**, one card per program or Manager job in the CLI's order: its title, handle, the reason's head, its Conductor
  (*C-002 idle 2 min*), how many sessions are busy, its relay marker, a sealed outcome and its first Owed item. Under the
  rows: what the window did not list (*Not listed: 7 finished programs · …* with **Show them (All)**) and starred programs
  waiting on you from before the window (a tap selects one). A source that was not observed says so on a *⚠ Partial view*
  line, its counts carry *?* and a Conductor whose state was not observed says *state unknown*, never idle. A Manager job's
  card opens in place (its lead session, last active).
- **One program:** a tap on a program's card shows a header (‹ back on a phone; from 760 px of the sheet's own width the
  list and the program sit side by side), **📄 [ap:…]** (open it in View), **↻** (the two choices below), then the blocks,
  each folding on its own line: **Standing account**
  (*written ‹time› · N h ago*, from the summary cache or newly written, with model, effort and seconds; or *off*, *skipped*,
  *unavailable: why*), **Card** (Owed, the Result with its state and *this Result is older than the resume* when it is, the
  Purpose, each with its time and author), each **Conductor** (the previous folded, the current open: its newest messages
  with their times, *cropped* where the CLI cut a message's middle, the latest tool call, later wake-ups counted), **Busy
  sessions** (*… N more busy*) and **Records**. The snapshot's age and the summary's age are two separate lines.
- **Refresh:** **↻ → Fetch the latest** picks up a newer account and question list without deliberately rebuilding the
  account. **Run a new standing account** starts the CLI's `-v --refresh`; it runs in the background and is observed
  while Boom stays open. The account on screen keeps its own written time and ticking age, never the snapshot's age.
  A failed build is named even when an earlier account is still readable.
- **Question booms:** the dropdown below the program's header offers **Standing account**, then every stored question
  about this program, newest answered first, whoever asked it, with its date and first words. A choice reads the whole
  stored answer through `--answer RUN --json`, not a new summary. **⋯ → Ask a new question** opens a separate instance of
  the App's shared composer: Wispr Flow remains available, and **🎙**, pause and chunk/finish
  controls use the one page recorder on both devices, with an explicit final structure pass and no idle pass. Refine reads this program's standing account or card
  through the context service, best effort, never the selected Manager's history. Selection, After --- and Undo work
  as in the other boxes. Close keeps unsent words on this device. **Send question** (also Ctrl/⌘+Enter, F4 or Shift+F11)
  closes the window and queues a tool question on this program through the same page Send slot, bypassing the Manager;
  the Manager's draft and target stay untouched. Its program and cast are captured at the tap. Failed or uncertain
  answers retain words and id for explicit retry; a changed cast starts a new operation. Reopened later words are not
  cleared by an earlier acknowledgement, and retained operations remain selectable when more than one exists. No old
  Boom buffer is imported or written: all current words use the one composer snapshot. The
  answer joins the dropdown when it lands. Leave or reload the page and **Fetch the latest** picks it up later.
  The window also offers, before Send, a **model and thinking level** for the boom's **answering agent** and its
   **question gatherer**: one select per role, options grouped by model with the agent name as each value. A new question
   preselects **Default**, labelled with the default the CLI would resolve right now; reopening or reloading a retained
   operation restores its captured agents without a picker gesture. The offered entries and the defaults come
  from the server's read-only `cast` mode, built from the CLI's own registry and standing rulings: GPT-6.2 aliases
  (Dan's ruling [ap:TP7NN2]) and retired agent files are neither offered nor accepted on any program, and a
  restricted/company-facing program (rule:no_chinese) is offered no Chinese-provider model. Choosing nothing sends no cast flags, so
  the CLI's own defaults and environment overrides decide, exactly as before; a forbidden or retired environment
  default is refused with its explanation before any child starts, and an explicit permitted choice still works. A
  choice is never silently dropped or swapped. It applies to a new question only: the same words answered within the
  hour, a question already building, or a `--wait-on` re-attach keeps its original cast, as the window says beside the
  pickers; the same words with a different cast are a new operation, never a silent recast of the old one. Stored
  answers carry no agent fields, so reopening one shows none.
- **Back and forth:** Boom keeps every program it has shown, so switching back paints at once; the pane keeps each
  program's payload for 10 minutes, so a selection within them answers the same snapshot (the same `asOf` and summary time)
  without running anything, marked *reused*. **↻** always takes a new snapshot. A failed read keeps the last good snapshot
  with its own times and says *⚠ No new snapshot: why. Still showing the one from ‹time›*. A late answer never replaces a
  newer one, and an answer for one program never shows over another. A question choice never replaces the standing account.
- **Links:** 📄 and any handle in a program's text (handle links, as everywhere) close the sheet and open that node in View
  as a fresh root (*tapped in Boom*), as a pick does; drafts, the Send target, the conversation and the page around are
  never touched. List cards are whole targets, never handle links. Escape, Close, or a handle opened from outside closes
  the sheet; it keeps its list and selection, and its next opening reads the list again (the list is never reused).
- **How it works:** `static/boom.js` (`opcBoom.mount`, `createModel`) with `static/boom.css` is one host-neutral component:
  View's sheet (`glimpse.js` `openBoom`, `closeBoom`, `fromBoom`) hands it a transport, an opener, a close callback and the
  desktop's density, and it owns only its list, selection and payloads, never View's history. `POST /api/boom`
  (`server.py` `_boom_route`, `boom_bridge.py` `BoomBridge`) keeps `{schemaVersion 1, mode list, since?, all?,
  refresh?}` and `{schemaVersion 1, mode program, handle, refresh?}`, running fixed `bash scripts/oc.sh view --json
  [--since SPAN] [--all]` or `view --json -v [ap:CORE]` from this checkout as a child in its own process group on a worker
  thread (no CLI or Workflowy work in a request thread), and answers its U56-Boom-v1 envelope unchanged plus `servedAt`
  and `cacheHit`: 200 for ok or partial (exit 0 or 2), 502 with a plain error for anything unusable, never an empty list.
  Identical requests in flight share one child, different programs never wait on each other, a program's usable payload
  is kept 10 minutes by its handle (`refresh` skips that), and a running child holds `start.sh restart`. No server-side poller,
  durable store or child deadline; the browser never names a flag, path or model. Additive `questions` and `answer` modes wrap the CLI's
  `--asked --limit 0 --json` array and program-scoped `--answer RUN --json` record. `ask` and `rebuild` take a stable
  `operationId` and return 202 at once; an ask carries `question` on stdin with `-v --hint-file -`, a rebuild `-v --refresh`,
  and may carry `answerAgent` / `researchAgent`, each validated (as is each role's resolved Default) against the CLI's
  registry and standing rulings before any child starts. The read-only `cast` mode answers one program's permitted
  agents and each role's resolved default, computed fresh per request, with no child and no reuse.
  The CLI's `summary.update.state` and `update.runId` drive subsequent `operation` observations through `--wait-on`,
  without re-asking or re-running the question selector. A failed update is not mistaken for success because a stand-in
  account was ready. Company-facing builds use the CLI's own identity predicate and carry `--no-chinese`; history reads
  carry no build flags. Shared editor host: `static/boom-question.js`; additive program context: `context-service.js`.
- **Activation:** the guarded pane restart (the route), then a page reload on the desktop and `/m`; before the restart
  Boom says it needs the pane server restarted once. Its data comes from `oc.sh view --json`; a CLI without it answers
  with its own refusal, which Boom shows as its error. Evidence so far is offline Chrome fixtures and Node and Python tests
  on fake envelopes; real data and the iPhone are Dan's first try.
  Targeted checks: `node --test transcription-pane/tests/boom.test.cjs transcription-pane/tests/context-service.test.cjs`,
  the isolated Python runner on `tests/test_boom_bridge.py`, and browser suites `boom-view` / `boom-questions`.
  The latter uses actual View and shared editor/recorder components in desktop and phone-sized hosts with inert IO;
  it does not claim physical iPhone, Wispr Flow, live model or live CLI acceptance.

### ⚖️ Desk decisions in View: every ruling the Desk made, and what each rests on

**⋯ → ⚖️ Desk decisions** (right after Boom) opens a sheet over the whole View frame, on the phone and the desktop
alike: every ruling of the Manager memory's Desk (spec [ap:UPUFQU] §2.5, §8), every outcome and state, newest first.
Reading the history writes nothing. Its one action, **Generate report**, starts a report and records only the card's
`report` link field; it never changes the ruling's decision, outcome or state.
- **From the conversation:** a Desk message is a compact sender line and a title of up to three whole-word lines per ruling
  (ellipsis when needed, the full title in its tooltip), with its program
  and **View ↗**. Its cobalt-blue to burnt-orange background and orange edge distinguish it from an ordinary green user
  message; Starred uses the same palette. **ℹ️** means information; **✋** appears only on an active card for Dan to decide. One tap opens that
  exact ruling alone in this sheet, highlighted, on the desktop and in `/m`. A `DR-YYYYMMDD-NNN` id
  anywhere in the conversation, including a Manager reply, opens it too. A direct link clears incompatible filters
  and reads only that ruling's dated file, never the whole history; it never changes the conversation, draft or Send target. The Manager
  receives the complete stamped ruling record, not the compact display; source Copy remains the exact message.
  Older stamped pass-ups and the Desk's older batch notices use the same compact display, reading their titles from
  the existing history endpoint. Inbox messages are not compacted.
- **Rounds and Starred:** Rounds has independent **⚖️ Desk**, **📝 Notes** and **★ Stars** choices on desktop and phone.
  Lit choices are OR'd, every unread round stays listed, and all off shows the ordinary full list. This is a filter over
  the same existing rows, not new round membership or read marks. Desk rows show their compact title and program in the
  same blue-orange palette, with sibling **View ↗** links that open one ruling without jumping. Notes, replies and holds
  keep their existing actions. Starred's **⚖️ Desk** choice narrows its existing starred or noted pool; it never adds an
  unstarred, unnoted item. The star/notes split uses the same presentation predicate seam, with no store change.
- **Routing, not delivery:** **✋** waits on Dan, **ℹ️** reached the Manager with no decision needed, and **☑️** was decided
  without being sent there. **Sent to you** filters by that routing, not delivery; the card's sent line is the delivery
  record. An orange ring around **ℹ️** in View or the conversation means worth your attention, still no decision needed.
- **Filters:** the window (**Hour · 6 h · Day · Week · All · One**, by when the Desk ruled; six hours on every normal opening). **One** has a
  `DR-YYYYMMDD-NNN` field and **Open** for reading an individual ruling by hand. Then the outcome chips with
  their counts (**Settled · Going ahead · Decided · Card for Dan · To the Manager · Parked · Returned**; none pressed is
  every outcome; **Decided** is the Desk's own call as the Manager, needing no words of Dan's, and **To the Manager** is its
  pass-up, with its recommendation, which Dan sees either way), and under
  **More** (open on the desktop, folded on a phone) the state (active, answered, confirmed, overruled, wiped), the
  program, the evidence (*rests on Dan's own words (L1)*, *quoted words below L1 only*, *no quoted words*) and words in
  the question, ruling or notes; **Clear filters**. Non-window filters are kept in this browser. A narrower window shows at
  once from a wider reading already held, cut to its span, while its own reading is asked. **Week** and **All** alone ask one
  confirmation before reading. If this sheet already holds that window or a wider reading, it gives that snapshot's count;
  otherwise it confirms without a count, rather than load the history just to count it. No other choice asks.
- **A card:** the outcome and (when not active) state badges, the id and its age, the title, **📄 [ap:…]** (the program,
  opened in View), who asked and which Desk ruled, then the level line: the stamp **L5 · a proxy ruling · Not Dan**, then
  one badge per level the ruling rests on with its count (green **L1 · Dan's own words**, L2 the Manager's Anchor Points,
  L3 program records, L4 claims, L6 Dan's Anchor Docks; facts apart), *none of Dan's own words* when its quotations are
  all below L1, and the program's bar (*bar L1+L2 · met ✓*). Then the question, the ruling's text (handles live), the
  recommendation of a card, *asked · ruled · sent (delivered) → [ap:…]* or *not sent*, its fate (overruled, answered, …
  with its note), and the existing `oc.sh desk overrule DR-…` control with **Copy** (none on a returned, overruled or
  wiped ruling). Outgoing Desk messages add no routine overrule invitation. The fold
  **Evidence and gate** holds what was waiting, the gate's three answers, and every grill note with its basis, its own
  level badge (*L3 → L1* when a source's words were found at L1), *load-bearing*, **✓ verified**, when the words were
  said, and *not current* for stale ones. A ruling whose record carries no such data shows nothing level-related.
- **Reports:** under the question, **💡 What is being asked** opens the report's plain-words lead from `lead.json`,
  closed by default; a report without a usable lead has no fold. The top right offers **Report ↗** in a new tab
  (**Report ready** without an address), a quiet **⏳** while writing, or **Generate report** for any card without one.
  Generate report starts it without confirmation, then refreshes the card as **↻** does; a refusal stays in the quiet
  line under the question. That line also says when writing started or why it did not start.
- **Reading a report's finish:** there is no completion poller. Use **↻** for the next reading; a report that has landed
  then shows its link and lead. The command equivalent is `oc.sh desk history --id DR-… --json`.
- **Links:** 📄 or a handle in a ruling's text closes the sheet and opens it in View as a fresh root (*tapped in Desk
  decisions*); drafts, the Send target and the conversation are never touched. Escape or Close closes the sheet; it
  keeps its filters, readings and open folds.
- **How it works:** `static/desk-history.js` (`opcDeskHistory.mount`, `createModel`, `levelSummary`, `evidence`,
  `matches`) with `static/desk-history.css` is one host-neutral component, hosted by View's sheet as Boom is (`glimpse.js`
  `openDesk`, `closeDesk`, `fromDesk`). `GET /api/desk/history?since=1h|6h|24h|7d|all[&refresh=1]`, or
  `?id=DR-YYYYMMDD-NNN[&refresh=1]` (`server.py`
  `_desk_history_route`, `desk_history.py` `DeskHistory`) runs one fixed `bash scripts/oc.sh desk history --json --since
  …` (or `--id DR-…`) child off the request thread: `oc_desk.cmd_history` over `read_rulings`, the one reader and parser of
  `nexus-data/memory/rulings/YYYY/MM/DD/DR-*.md` at HEAD (a file that does not read is listed as unreadable, never fatal).
  An id lists only its dated folder and parses only its matching file. The rulings come back as parsed, only each one's steer printout (`sent.receipt`) replaced by its length. A selection's
  reading is reused 15 s (↻ skips that); identical reads in flight share one child; 502 with a plain error for anything
  unusable. History reads write nothing. The one action is `POST /api/desk/explain`, running the fixed
  `oc.sh desk explain DR-… --write-report --json` through the same `DeskHistory` owner and changing only the `report` field.
- **Activation:** loading the **Generate report** route and browser assets needs one guarded pane-server restart (`start.sh restart --max 1800`); until it is loaded, the
  card says “Generate report needs the pane server restarted once”. After that restart, reload the desktop page and `/m` for the icons,
  filter, fold and report slot. Report configuration and automatic coverage: [Manager memory](../docs/memory.md#grill-me-and-explanation-reports).
  Checks: `node --test transcription-pane/tests/desk-history.test.cjs`, `desk-explain.test.cjs`, `desk-attention.test.cjs`,
  `tests/test_desk_history.py` and `tests/test_desk_explain_route.py` (the pane runner),
  `--suite desk-history` and `--suite desk-explain` (the plain host, View's sheet on the phone at 390/375 px and the desktop), and
  `scripts/test_mem_desk.py` for the CLI. Compact-message checks: `desk-message.test.cjs`, `handle-links.test.cjs` and
  `--suite desk-conversation` (actual desktop conversation, phone Chat and cold View links, with named screenshots).

### 📊 Tokens: where every subscription's tokens go

**📊 Tokens** in the desktop header (the last button of the pane toggles, in either mode) docks the pane as a band across
the bottom of the App, under every other pane: the header and the panes stay above it with their own toggles and dividers,
and the band stays on until the button is pressed again. Drag the bar above it (or focus it: Up, Down, Home, End) to set its
height. On or off and the height (a percent of the window) are remembered in this browser (`pane_tokens_pane_v1`,
`pane_tokens_split_v1`). The band gives way before the panes' area goes under 450 px and never goes under 120 px itself; it
scrolls inside itself, the page around it does not. It is a region, not a dialog: no Close, no Escape, no focus of its own.
On the phone, **📊 Tokens: where they go** in `/m`'s Context view (under Manager context) opens the pane as a sheet over the
whole page; Close or Escape returns to everything as it was. The same pane is a page of its own at
`/tokens` (↗ own tab), and a link may carry a view: `/tokens?view={"preset":"7d","programs":[{"key":"[ap:CORE]","label":"…"}],"dim":"line"}`.
  It reads the usage ledger (`usage.sqlite`, `docs/usage-db.md`) and nothing else; it never writes.
- **Pick a window and programs:** presets (1 h … 30 d, Today, Yesterday, All, each Claude login's week), ‹ ›, zoom out, exact
  times, the overview strip (the last 90 days: drag across it, or click, to set the window), or drag across the timeline to
  zoom (↶ back). A preset ends at the ledger's newest build, shown as *Ledger through
  ‹time› · N min old*. **All programs · All quick · All full**, or pick programs by title or handle (each with its shape, its
  tokens in the window and its lifetime total, which is never added to a window). A click on a table row looks inside it: a
  program becomes the selection split by line, any other row becomes a filter and the split moves one level down.
- **It follows the ledger while it shows** (the band, and the page in a tab of its own; the phone's sheet reads on demand).
  The status line carries **refresh: auto · 1 min · 5 min · 15 min · off**, remembered with the pane's other choices
  (`opc_tokens_v1`), and a lamp that is lit while it follows. *auto* checks the ledger every minute, and every 20 s from the
  moment a build is due; an interval checks that often; *off* never. A check is one small request that the route keeps
  until the next build (about 10 KB, a few milliseconds), and the view is read again only when a check finds another build.
  It is then the same view: window, programs, split and scroll stay (a preset ends at the new build, *Today* at the new
  now, a fixed window stays fixed). The ledger is built about every 15 minutes (`usage-db-build.timer`; the route measures
  the pace of its newest builds), so nothing newer exists in between, and the line says so: *Ledger through ‹time› · N min
  old · next build due ≈ ‹time›*, then what the last look found (*checked ‹time›: no newer build*, or *read ‹time›: a new
  build*, the edge flashing once), and past the due moment *a newer build was due at ‹time›*. Shown again (the band turned
  on, the tab back, the sheet opened), it reads at once when its last check is over five minutes old. With the band off or
  the tab away it keeps no timer and asks nothing; one read is in flight at a time; a check or read that fails keeps the
  last good answer with its own as-of and says so, and is tried again a minute later.
- **What it shows:** totals (round trips, tokens by class, sessions, model time, points per subscription); a stacked timeline
  in 30 s, 1 min, 5 min, 15 min, 1 h, 6 h or day buckets, whose pop-up gives the bar under the pointer (every colour, largest
  first) and, under it, the colour the pointer is on, split by the second dimension (*then by*), largest first with its
  share, in the timeline's own measure; with one dimension, or off the colours (between two bars, above the stack, a sliver
  under 2 px), the bucket's sessions with the most tokens (⚑ a round trip over 15 minutes); the breakdown by any of 17 dimensions (program, quick or full, line, kind of work,
  component, session type, seat role, session, model, thinking level, subscription, provider, account, phase, leg, backend,
  hour of day) as bars and a sortable table, with a second dimension as a pivot: a heat map (the brighter the cell, the more
  tokens), whose column names over 16 characters are shown as short codes (the initials of the name before its first colon:
  *Conversation view: …* is CV, `claude-sonnet-5-5` is CS55; a number is added when two would read the same), with a key
  right above the table and the whole name on hover (a click on a key line opens a name cut short); for one program, its **lines** as swimlanes
  on the timeline's own axis (a bar per component from its first round trip to its last, coloured by kind, unnamed work
  session by session) with the share of worker tokens placed in a line; histograms; a second window to compare.
- **Subscription burn, on the timeline:** between the timeline's heading and its bars, a ribbon with **burn: auto · 15 min ·
  1 h · 6 h · day · week · off** and one pill per subscription account (each Claude and ChatGPT login its own; Fable's weekly
  meter a pill of its own, right after its login). A pill's number is **where the window lands**: *→ 335%* means that at
  this pace, kept up to the window's recorded reset, it ends at 335% of its allowance (what is already used counts, so
  one tenth of a week left with nothing used takes ten times the even pace and still reads *→ 100%*). At rest it is the
  whole view's pace, with ▲ over 100 and ▼ when the last day's pace lands under 70 (the allocator's own *cold*, and its
  formula). **Behind the bars** a stretch is shaded in the subscription's colour where its pace lands over 100: faint just
  over, clear at 300, full from 1,000; several at once split the column (the three hottest, each in its own place, the
  pills' order, so a subscription's shade runs on as one ribbon; colours never merged); hatched where over half of the burn is provisional or the meter was not read near that moment. **Under the
  axis** a thin strip, one lane per subscription, is lit where the last day's pace leaves it unused (a meter with under a
  day of readings is not judged). Pointing at a
  bucket (anywhere in its column) fills the pills that are over there, outlines the ones that burn, dots the cold ones,
  each with that bucket's number; the bar's own pop-up stays under the ribbon. A click mutes a pill (out of the shade and
  the strip, still answering the pointer). **Under each pill, a line: the meter itself, now.** *29% of the week · 11-29
  16:00 ET* is what is used of the subscription's window and when that window resets, on New York's clock (ET; the year
  only when the date is most of a year off; the line's hover text says it whole, with every window). The window is the
  one that binds: of those longer than five hours, the one furthest used (the month, or a week nearer its end; never the
  five-hour one beside a longer one); *(est.)* marks a ledger estimate. A cash balance says what is left and *no reset*;
  a reading not taken in the quarter-hour before the ledger's edge says how old it is (*13% of the week 2.1 h ago · …*);
  one over a day old, or none at all, is *no meter since ‹date›*, never a percent. It is the meter at the ledger's edge
  whatever window the view shows, so it does not change with the view, the granularity or the pointer, and it is not
  dimmed, lit or muted with its pill: the pill's *→ N%* is where that window lands at a pace, and does change with them.
  A pill narrower than its line is widened to it, so no line runs under the next pill; the key beside the timeline's
  heading says both meanings. The measure: the meter says how much (the readings the 5-minute sampler stores
  in `quota_readings`), the ledger's calls say when (between two readings that differ, the movement is shared over that
  subscription's calls by their value); a movement with none of our calls is *outside the ledger*, calls since the meter
  last moved are *provisional* (`~`, at most one meter step). Never a guess shown as a number: a subscription with no
  reading in the span (as Go, Command Code and Open Design were while `subscriptions.json` was missing) is a dashed pill
  with list-price dollars an hour and *no meter since ‹date›*; a cash balance (OpenRouter) shows dollars an hour and the
  days it lasts, no percent and no shade; a stretch as long as its window is a share (*25% of a 5h*), never a landing;
  calls whose label matches no login are counted in the ribbon's ⓘ and in *About this view*, given to no pill. The burn
  counts every call on the subscription, whatever programs are selected. `burn` and `burnMuted` are remembered with the
  pane's other choices; another granularity asks the server nothing (15 min needs a view of 8 days or less, 1 h one of 45).
- **What it does not hide:** *unplaced* (with the reason), *unknown* kind, *no row*, *program-wide*, *several units*,
  *(unnamed)* and *other* are rows of their own, never folded together; Claude's reasoning reads *in output*; unpriced and
  unknown-usage round trips are counted beside the totals; a subscription without a meter rate shows dollars or credits,
  never points; a ledger without line labels (or with other rules than `l1`) shows programs and kinds and says so. Every
  view, and every snapshot, carries its window, mode (*in the window* or *whole pieces*), bucket and as-of.
- **Two ways to count:** *in the window* is `oc.sh view --usage`'s own rule (a round trip belongs to the window holding its
  recorded time, so adjacent windows add up and the totals equal the CLI's); each one is drawn in the bucket of its start.
  *Whole pieces* adds the earlier round trips of every line the window touched, back to that line's first and never
  further (work without a line session by session), drawn lighter.
- **Snapshots are files:** ⤓ PNG (the canvases on screen under the caption, then the pivot with its key), ⤓ CSV (bucket ×
  series), ⤓ table, ⤓ JSON (the request and the answer; whole names, never the pivot's codes). There is no saved-view store.
- **How it works:** `static/tokens.js` (`opcTokens.mount`, host-neutral, canvases) with `tokens-core.js` (requests, words,
  CSV, the pivot's codes `columnCodes`; Node-tested), `tokens.html`, `tokens.css`. The desktop's band is `app.js` `tokensDock`
  with `columnDivider` (axis y) and `style.css` `#tokens-dock`; the phone's sheet is `tokens-open.js`. `POST /api/tokens` (`server.py`
  `_tokens_route`, `pane_tokens.py` `PaneTokens`, `compute`) takes `{schemaVersion 1, last | from+to, bucket, mode, programs,
  groupBy, filters, measure, top, lines, hist, burn}` behind the App's origin guard, reads one `mode=ro` snapshot on a worker
  thread and keeps each answer until the next ledger build. Programs, lanes, forklift links and points are the CLI's own
  helpers (`oc_view_usage`, `oc_posture`); lines are `usage_db_lines`' stored labels and `coverage`. `GET /api/telemetry`
  (the Programs rows) is another route. Asked with `gauges` (a window and a bucket, nothing else) the route answers
  `_gauges` instead: the same fold by program and seat role given whole, each program's and outside session's tokens also
  split by model (`models`), for the Running list's token gauges (*▾ Running*).
  Every answer carries the ledger's frontier (`asOf`, `builtAt`) and `buildSeconds`,
  the median gap between its newest builds (`_pace`). With two dimensions the pivot carries its split bucket by bucket
  (`pivot.split`, `_split`: each timeline series in each bucket by every column it has there, sparse, with the columns the
  pivot table folds away named beside it, so a bar names its own largest parts; about 65 KB for 24 hours by model then
  program, and left out with a note past about 2 MB),
  which the pop-up reads through `tokens-core.js` `hitStack` and `segmentRows`; `tokens.js` `pointAt` is the one hit-test
  and `hover` the one place that knows the pointer's bucket and colour (`ui.hover`). The route has no poller: the page's follower is `tokens.js` `arm`,
  `beat` and `check` (one timer, none while hidden) on `tokens-core.js` `nextCheck` and `PROBE`; `tokens.html` turns it on
  in a tab of its own and with `?live=1` (the band). A failed read keeps the last good answer with its own as-of.
  The burn rides the view's own request (`burn: true`; never the compared window, the overview strip or a check, so
  there is no second poller): `pane_tokens._burn` reads `quota_readings` from a day before the view's grid up to
  `min(the window's end, asOf)` and makes one pass over `calls` on the same snapshot (periods by
  `usage_db_quota._segments`, families by `oc_posture`'s own tables), and answers pills → windows → reset periods (what
  was used at their start, their recorded reset time) → cells `[index, metered, provisional, outside]` in points of the
  window, 15 min up to 8 days, 1 h up to 45, 6 h beyond, on New York's grid; kept by build (`Cache.burns`). Measured on
  the live ledger: 0.11 s for a day (26 KB), 0.35 s for a week (109 KB), about 1 s for a month. The page does the rest:
  `tokens-core.js` `burnPlan`, `burnJudge` (lands, or a share), `burnCold`, `pillJudge`, `burnAlpha`, `BURN_COLORS`;
  `tokens.js` `burnModel`, `paintRibbon`, `lightPills` (one more reader of `ui.hover`) and `drawTimeline`'s first layer and
  strip. A server from before the flag refuses the body (400): the page asks once more without it and the ribbon says it
  needs the restart. Each pill also carries `now`, its meter at the ledger's edge (`burn.edge`) whatever the view:
  `pane_tokens._burn_now` (its windows or balance as read in the day before the edge, else `since`; a view ending at the
  edge has it in its own newest readings, an earlier one takes it from the pills of a view ending at the edge, read once
  per build and kept in `Cache.burns`). The line is `tokens-core.js` `meterWords` (`meterWindow`, `fmtET`, `BURN_KEY`)
  drawn by `tokens.js` `paintMeters`, which the status line's own repaint calls, so an old reading's age moves with the
  clock and nothing else does. A server from before it sends no `now`: a view ending at the edge reads the same from
  the pills' own readings, an earlier one says it needs the restart.
- **Activation and checks:** one guarded pane restart for the route, then a page reload; before it the pane says it needs
  the restart. `python3 transcription-pane/tests/run_isolated_pytest.py transcription-pane/tests/test_pane_tokens.py` (a
  synthetic ledger, never the live one), `node --test transcription-pane/tests/tokens-core.test.cjs`, and `--suite
  tokens-view` (desktop width, a 390 px frame, the pivot's codes and key, the pop-up by colour, following the ledger on a clock moved by hand,
  the subscription-burn overlay down to its pixels, the line under each pill, the band docked on the actual desktop page, the phone's sheet), whose
  answers are `pane_tokens`' own for that ledger (`fixtures/tokens/answers.json`; with meter readings, `burn.json`).
  The band, the pivot's codes and the follower are browser assets: a guarded pane-server restart followed by a page reload activates them. `buildSeconds` is the
  route's: until the pane server has restarted once, the page takes the nominal 15 minutes as the pace.

### View: images, the lightbox and side by side

A note can show Dan images: standard Markdown image lines with the file's absolute path, a heading per group
(`## Opus` then `![card · dark](/mnt/e/…/card-dark.png)`, one line per file). View finds them in whatever it renders
(a node, a Dock, a group, an estate, a handle tapped in chat). The lightbox is the extension's
`workflowy-glimpse-cache/glimpse-lightbox.js/.css` (`GlimpseLightbox`, host-neutral, over the vendored PhotoSwipe
5.4.4), served at `/nexus-md/` and not in the extension's manifest yet; `glimpse.js` supplies the URLs, sizes and
listings.

- **Map before mount:** in Rendered, an image whose source is a local path (`/mnt/e/…`, `E:/…` with forward slashes,
  `file://…`) points at the pane's `/files/…` before the HTML goes live (an inert template parse, so nothing is ever
  requested at the raw path); `http(s):`, `data:` and `blob:` stay. Write a space as `%20`, never the angle-bracket
  form (the daemon's render drops it). Source and Copy MD keep the exact Markdown.
- **Contact sheet and chip:** a paragraph of two or more images becomes a grid of captioned tiles (two across a phone
  held upright, about 220 px wide on the desktop); a single image or one inside a sentence stays inline; a missing file
  is a dim tile with its path. The caption is the alt text (a `"title"` is a second line; the file name shows small).
  **Every heading starts a group**, labelled by the heading up to its first ` · ` (a leading `[ap:…]` and trailing
  `#tags` dropped); images before any heading belong to the document's title. One line outside Controls says
  **🖼️ 145 images · 3 groups**: a tap opens the lightbox at the first image, a tap on any image or tile opens it there.
  The whole document is collected, past the 200-block bound too. One `POST /api/files/meta` per document gives the
  sizes (every path again on Refresh, so a regenerated screenshot shows). A compact (headings-only) render has no notes,
  so no images: **Full** brings them.
- **A gallery opens straight away:** a new document that is nothing but images (at least one; besides headings, rules
  and `render_scope` lines, at most one paragraph of up to 400 characters per heading, plus one) opens straight into
  the lightbox once its sizes are in (or after 1.5 s); **Back** lands on its contact sheet with the last image seen in
  view. Refresh or the archives switch on a gallery already shown stays on the sheet. An estate opens straight away
  only when every entry holds images and none failed.
- **The lightbox:** black, the image fitted clear of the chrome; the whole document is one sequence (swiping past a
  group's last image goes on into the next; it stops at the very last). Top: the position within the group (`12 / 42`),
  the group chips with counts (a tap jumps there), **1:1**, **⛶** where the Fullscreen API is allowed (the View frames
  carry `allow="fullscreen"`), zoom on a mouse screen, **✕**. Foot: caption, title line, the file name with the whole
  heading, and the group's filmstrip (tap to jump). A missing file is its own slide saying so with its path; neighbours
  (±2) preload. **Phone:** swipe; pinch to about 4×; double-tap to zoom at that point and back; drag to pan while
  zoomed; drag down at fit to close; a tap hides or shows the chrome. On `/m` the View frame goes edge to edge (top bar
  and tabs away, `opcViewImmersive`). **Desktop keys:** ← →; PageUp/PageDown (↑ ↓ at fit) the previous/next group;
  Home/End the group's first/last; + − zoom, 0 fit, 1 actual pixels; Space hides the chrome; F fullscreen; Esc. A click
  on the image zooms (PhotoSwipe's own), a click beside it closes, the wheel zooms at the pointer. **Back** closes it
  everywhere (it pushes one history entry). Glare brightens its captions.
- **Live folders and globs:** an image line whose path is a folder (ending in `/`) or a glob (`…/shots/*.png`; `*` and
  `?` in any segment, `**` reaches into subfolders) is listed when View renders it: one `POST /api/files/list` per
  paint, every live line again on a fresh reply or Refresh (a folder an agent just added to shows up). Each listed file
  is one image captioned by its file name without the extension, `-`/`_` read as spaces (`card-dark.png` → *card
  dark*). A live line **with** alt text is a group of its own named by it (inside the heading around it, until the next
  heading); one **without** alt joins the heading's group; fixed and live lines mix. Order: natural name order
  (`shot-2` before `shot-10`, case ignored; a glob by whole path). A folder lists its own files only, image files only
  (png, jpg/jpeg/jfif, gif, webp, avif, apng, svg, bmp, ico, heic/heif, tif/tiff), dot-files skipped. An empty folder
  or a glob with no match is a labelled tile (*📁 no images in this folder · path*, *🔎 no image matches · pattern*),
  a path it cannot list says why (*⚠ no such folder: …*); past 4,096 files the line under the chip says how many show.
  A live gallery opens straight away too, once its lines are listed.
- **Side by side (desktop only):** **⧉ Side by side** beside the chip, on a wide page (never on a phone or in `/m`'s
  frame) for a document of two groups or more, live folders and estates included: any A/B or A/B/C comparison
  (bake-offs, before/after screenshots). It is its own simple viewer over the pane (`GlimpseLightbox.compare`), two or
  three panels, the first two or three groups at first; the bar's group chips swap one in or out (lit and numbered when
  shown; three at most, another then takes the right-most panel's place; one always stays). Each panel: its group, its
  own position (`7 / 42`) between nudge **‹ ›** with the nudge beside it (`+1`), the image fitted, its caption, title
  and file name. **← →** (or the bar's ‹ ›) step every panel together by position (image 7 of each), Home/End the first
  and last step; a panel past its group's last image says so; a panel's own nudge moves it alone for sets that do not
  line up one for one, and **A** (⟲ Line up) drops the nudges. One shared zoom: + − 0 (fit) 1 (actual pixels), the
  wheel at the pointer, a drag pans every panel together, so same-size screenshots stay pixel-aligned. A click on a
  panel's image opens it in the ordinary lightbox over the panels (its keys then; Esc or Back return to them). Space
  hides the chrome, F fullscreen; Esc, ✕ or Back close it; a new document closes it.
- **Named estates from a tapped handle:** a handle read as **Node** (tapped in chat, opened from outside, pasted, tapped
  in View, or from history) whose note is wholly parcel lines renders as that estate (`kind: estate` on the node's
  uuid), labelled *🏛️ Estate · ‹name› · N parcels* with **Show the node**; on the raw node, *This node is a named estate
  (its note lists N parcels)* with **Show the estate**. Parcel lines are read as the daemon's estate grammar reads them,
  one per line: blank lines are fine, a leading *↩ moved from / derived from* line is ignored, the whole note may be one
  fenced block or one JSON value (a Saved-Tabs export); every other line must be a qualified parcel (short or long
  form), `{lens}`, `{spec}`, a render_spec blob, a handle, or a slice-group name the catalog lists; a path, URI or
  settings key never is, and one other line makes it a plain node. The history entry keeps the node's name, **where**
  shows where the estate node lives, Refresh repeats what is on screen; if the daemon refuses the whole estate, View
  shows the node with that error above it. An estate of gallery nodes shows its images, chip and lightbox as one gallery
  does, all its groups in one sequence.
- **The routes** (`server.py`), behind the same guard as `/m` (`_claude_origin`: loopback same-origin, or the configured
  Serve origin with its login); no folder allowlist and no type filter, since the pane already sends prompts to Managers
  that run shells, and a list would only stop Dan's own agents from showing him a file:
  - `GET|HEAD /files/‹absolute path›` (the leading `/` dropped, each segment percent-encoded; `X:/` maps to `/mnt/x/`):
    the file streamed in 256 KiB chunks with its type, `Cache-Control: no-cache`, an mtime+size `ETag` and
    `Last-Modified`, 304 for `If-None-Match` / `If-Modified-Since`; a missing file, a folder or an unreadable path is a
    404 JSON naming it.
  - `POST /api/files/meta {"paths": […]}` (up to 4,096): one row per path, in order: the path as sent, `url`, `exists`,
    `bytes`, `mtime`, `type`, `width`/`height` read from the header (PNG, GIF, WebP, BMP, JPEG turned by its EXIF
    orientation; cached per file version), or why it cannot be shown.
  - `POST /api/files/list {"paths": […]}` (up to 256 paths, 4,096 files per call): one row per path: `path`, `kind`
    (`folder` | `glob`), `total`, `files` (meta rows), `truncated` when cut short, or `error` (*no such folder*, *not a
    folder*, *not readable*, *not a folder or a glob*, *not an absolute path*); an empty listing is `files: []`.
- **Limits:** with **Headings only** ticked by hand a tapped handle is read compact, so its note (and an estate in it)
  does not come back: **Full** brings it. A bare slice-group name counts as a parcel line only when the catalog lists it
  (a Workflowy tab on the PC). Two galleries in one estate with the same heading names show repeated chip names (the
  chip's tooltip has the whole heading). Files on another machine are copied to a local folder first. **The Markdown
  modal can learn the same images, lightbox, side by side and live expansion later** (pseudo-spec [ap:7YRA8U] §6):
  every piece of `GlimpseLightbox` takes its URLs, sizes and listings from its host; the modal would map local paths to
  `http://127.0.0.1:9911/files/…` (a loopback rule on `/files/` for workflowy.com's image requests, or the daemon's
  bytes as `blob:` URLs) and needs a listing source for live lines (this pane's `/api/files/list` under the same rule,
  or the daemon).
- **Activation:** the guarded pane restart (the routes and the `/nexus-md/` allowlist are server-side), then a View
  reload on the phone and the desktop. No daemon or extension change.

### Clickable handles: open any Anchor Point or short UUID in View

Every Workflowy handle the pane shows is clickable, on all five pages (`index.html`, `sessions.html`, `m.html`,
`m-programs.html`, `glimpse.html`): conversation prose, thinking, tool bars and opened tools (Readable, Pretty, Raw,
Diff), the sidebar and Programs, the inspector and View itself. `static/handle-links.js` does it in the browser only:
it never rewrites a renderer's DOM. Handles get a faint tint and a dotted underline (CSS Custom Highlight API,
`::highlight(opc-handle)`, brighter in glare mode), and the handle under a press is found from the text at that
point, so selection, copying a whole message, streaming repaints and the readers' selection rules are unchanged.
**Not in a round's preview** (the Rounds pill's sheet on `/m`, its panel on the desktop; `data-opc-no-handles` on the list, as on
View's history strip and sheet): each row there is one target, so a tap on a handle in a round's preview jumps to that
round like any other tap on the row, with no tint, no View and no hold menu (a hold there opens the row's whole message
instead). Round previews name Anchor Points often, and the same handle is one tap away in the conversation the jump lands on.
**Notes are live everywhere:** a row's note in the rounds list, and a card's note in View's Recent roots and ★ Saved, carry
`data-opc-handles`, which turns handles back on inside a `data-opc-no-handles` region (the nearer of the two decides), so a
handle in a note is tinted, opens in View on a tap and has its hold menu, as everywhere else; the swallowed click never
jumps to the round, picks the card or opens the saved view, and a tap on a note's plain words does what it did. In View
a handle from a card's note opens as an entry of the root on screen, closing the list, as any handle tapped in View. The ★
Starred notes needed nothing: they sit in no whole-target region.

- **What counts:** `[ap:XXXXXX]` always; a standalone six-character uppercase-letter/digit AP core (`HV018A`,
  all-letter `QHUADA`, digits-only `123456`); a whole lowercase UUID; any standalone 8-character lowercase-hex token,
  digits-only included. Bare AP cores open and Copy as `[ap:CORE]`. High recall is intentional: `RESULT` or a date
  fragment can light up too; opening a non-handle shows View's "did not resolve". Bare forms do not match when glued
  to `ses_`, `cc-`, `#`, `0x`, a path, URL, `=`, `@` or `:`, nor followed by a word character, hyphen or `.ext`;
  never inside a link or a text box. Eight-character uppercase hex and 7- or 40-character SHAs still do not match.
- **Desktop:** a left-click opens the handle in View, in place: the View pane in Claude mode (shown if it was hidden), the
  sheet in OpenCode mode (read as Node; View's Node / Subtree / Dock switch changes it). The click does not also open the
  tool bar or row under it;
  a drag-selection or a Ctrl/Cmd/Shift/Alt-click is left alone. **Right-click** or a **press-and-hold** (450 ms)
  opens a small menu: **Open in View** · **Copy**. The pointer turns into a hand over a handle.
- **Phone (`/m`):** a tap opens it in the View tab (from Chat or Programs; Chat and the draft stay as they are);
  inside View it renders in place. A **press-and-hold** opens the same menu; for that press only the text under the
  finger has selection and the iOS callout turned off (nothing permanent, nothing blocked on `touchstart`), so a
  scroll that starts on a handle still scrolls.
- **Limits:** decoration stops at 5,000 handles per page and skips single text nodes over 1 MiB (the gesture still
  works there); a handle split across syntax-highlight tokens is not found; browsers without the Highlight API
  (before Chrome 105 / iOS 17.2) show no tint but the gesture works.

### View history and the header row

View keeps its history in two layers (`static/view-history.js`), named on screen **inner history** and **Recent roots**;
neither is the sidebar's **📦 History** (the archive of ended conversations).

The **inner history**, browser-style:
- **A fresh root:** any handle opened from **outside** View (a session row's socket in Programs or the sidebar, a handle
  tapped in Chat or a conversation) or chosen in View's own pickers (a favorite Dock, a slice group, a pasted handle, a
  spec) starts a fresh inner history, one entry, that root.
- **Entries:** a handle tapped **inside** the rendered document adds an entry, named by the node's full Workflowy name,
  tags and all (the reply's first heading, or the daemon's first row).
- **Moving around:** ‹ › and the inner-history sheet re-render an earlier entry from the daemon without dropping the later
  ones; only a new handle opened from there cuts them. The handle already on screen is never a second entry.
- **Storage:** up to 50 entries, the root kept, in `localStorage` under `pane_view_history_v1:‹phone|desktop|page|framed›`
  (one per page context). A reload shows the same entry again, with one render.

**Recent roots** (the outer history): the roots View showed lately, each kept with its own inner history and a note.
- **One list for the phone and the desktop**, on the pane server (`view_roots.py`, the file `app-marks/view-roots.json` in
  the Manager Library, with its lock in WSL `lock_dir`), read and changed by View through the marks layer's `view-roots`
  kind (`opcMarks.kind('view-roots')` over `/api/marks/view-roots`, on marks.js's shared ten-second cadence, so a root
  opened on the other device shows up in an open list; a failed read keeps that list; `GET|POST /api/view/roots`, the same store, stays for `oc.sh human`
  and a page without `marks.js`; the marks kind pairs its list and revision under that store's existing locks.
  `?key=<root key>` also answers that root's whole inner history without a visit, for a
  saved view's ★), most recently used first (shown, or dug into):
  the last 30 by default (**Keep the last** 10/20/30/50/100 at the list's foot); every root with a note stays past that,
  without a count cap. Recency trims only unnoted roots, never notes. Each change is one op (visit, open, save, note,
  remove, limit, or metadata-only describe) answered with the list (`notedMax: null` in both route envelopes means uncapped).
- **Every fresh root is listed.** Opening a listed root again (a chat link, a pick) shows the root with its earlier digging
  back **ahead** of it (› walks it); a **card picked from the list** goes back to where that root stood (its whole inner
  history at its cursor). Each change to the inner history is saved there (after a pause, in order; before a new root and
  on leaving the page).
- **A card** leads with the root's real node/Dock name, full slice-group name, or named estate's node name (other parcels
  show the telling spec). Names and descriptions display up to **256 Unicode characters each**, with a middle ellipsis
  keeping both ends and cutting at a nearby word boundary where possible. The name may wrap; the smaller gray description
  (the first meaningful note line, or the group's description) is **one line**. Cards grow to contain their text and your
  📝 note, never shrink to fit the list; scroll for the rest. A note longer than about three lines shows its first three
  under a soft fade, with its own **▸ more** under it that opens the whole note in place (**▾ less** folds it again); a
  shorter note shows whole, with none (`foldNotes`: display only, ★ Saved and Recent roots, phone and desktop; that card
  only, kept through repaints until a reload; it never picks the card). The note renders as Markdown like every other note
  (`noteBody`: the shared `message-markdown.js` with its line breaks kept, the `.opc-note-md` styles of `note-editor.css`,
  which `glimpse.html` loads with DOMPurify for the notes only; the document keeps NEXUS's own renderer and its one
  `marked`), the exact text without the renderer; a link in it opens in a new tab and a handle in it opens in View
  (`data-opc-handles`, above), neither picking the card, and a tap that
  ends a selection in it holds, so the text can be copied. The 📝 Note box still edits the exact source. The badge still shows how many entries its inner history
  holds (brighter from 5, brighter still from 10). Source (conversation/session/turn, pick kind, program position, handle),
  *↳ at 3/7 · ‹the entry›* (or where the digging went on to), when and device share **one truncated line beside the buttons**,
  with its full text on hover; opening the root still gives its existing source/pop-up. **The card's colour says how the
  root was first opened** (its recorded `kind`; `glimpse.css` `.g-hroot[data-kind]`): **green**, a handle tapped in a
  conversation turn (the Manager's chat, Chat, the inspector; this wins even for a program's page); **purple**, opened from
  elsewhere (the sidebar's Programs or ★ Starred) and placed inside a program by the position lookup (a session's socket or
  result, a program root); **dark blue-gray**, the default: any other node opened from elsewhere, and View's own picks.
  Notes, age and forklifts play no part. The root on screen comes first. **📝 Note** edits the note in the card on desktop (Save,
  Cancel; Ctrl/Cmd+Enter, Escape); on the phone it opens the same whole-screen Edit Note window as a saved view, with **⌨**,
  Refine and unsaved-text recovery, and saves through this root's unchanged writer. Both editors accept **16,000 characters**;
  Save sends the exact text with the base that edit began from and one operation id (the same id, and retry, if the reply never arrived). The card and reopened editor keep it whole. A quiet versions control in the inline box reads exact versions on demand; Use this version and Keep both joined keep the prior current, and a failed read does not block Save. On desktop, and in the saved-view inline fallback, you can keep typing while Save
  waits, including while another Save is queued: only the latest issued Save can close its unchanged submitted edit.
  Newer or restored words stay in the same focused box, labelled
  **Unsaved note edits**, for an ordinary next Save (button or Ctrl/Cmd+Enter). **✕** takes a root off the list (never the node), **Filter** matches names, descriptions,
  sources and notes, including the stored text omitted by the display cut (stored names remain 2,048 characters and
  description metadata 320; no migration). Inner-history sheet cards share the caps, wrapping names and one-line
  description/source; strip rows stay their old height, name first, with description/source secondary and details on hover.
- **Metadata costs:** reuse the render reply and picker catalog; no extra read when those already supply the facts.
  Old entries are backfilled without opening them, in asynchronous batches of at most 12 (`op: describe`); the route reads
  only the root from the daemon's in-memory cache (`node.scry`, depth 0, size_limit 1, allow_anchor_dock), or the slice-group
  configuration (`slice_group.get`). No live Workflowy API read, whole-account sizing, subtree metrics or cache refresh.
  GET stays store-only; metadata reads start within a five-second batch budget and do not block rendering or saves.
  Successful metadata is persisted once; missing roots keep their existing text. Only name/description/version change:
  notes, inner entries, cursors, counts, devices and use times stay intact. A guarded pane-server restart and page reload
  activate this metadata route and the name-first cards on desktop and phone.
- A pane server from before the list says *Recent roots need the pane server restarted once*; the inner history works as
  before. A conversation-turn root opened on the other device keeps its card; its *Show in conversation* says so when that
  page cannot show the turn.

**Saved views** (2026-11-01): a ★ on each Recent-roots card, and **★ Save this view** in ⋯ (first in its *this view* part) for the root on screen,
save a **frozen copy** of that root's whole inner history and cursor: the root on screen from this page's own inner
history (what its card shows), any other card from Recent roots' copy (`GET ?key=`, read without a visit or reorder).
Later digging from the same root (a handle tapped from an earlier point cuts the entries ahead) never changes it.
- **Stored on the marks layer** (`view-saved`, `/api/marks/view-saved` through `opcMarks.kind('view-saved')`), in the
  Library's `app-marks/view-saved.json`, so the phone and the desktop show the same saved views (within the 10 s
  cadence). Never trimmed, never counted in *Keep the last*; one saved view per root (keyed `view:<root key>`).
- **The ★ is a join**, never a second copy of Recent roots' state: lit while a saved copy of that root exists. Tapping a
  lit ★ unstars it, with **Undo** above the list for ten seconds (the copy written back whole).
- **All ⇄ ★ Saved** in the list's head (shown while the server serves the kind) lists the saved views only, the most
  recently saved first, with no ✕ and no *Keep the last*; the choice is kept per device
  (`pane_view_roots_show_v1:‹embed›`). A saved card shows its own frozen depth, *↳ at n/N* and when it was saved; picking
  it puts that trail back at its cursor (and makes it that root's Recent-roots place). **↻ Save again** (on the saved
  card of the root on screen, or ⋯ once saved) replaces the copy with where you are now.
- **Straight to Saved:** the header's **★** button (phone too, including Maximized), **⋯ → Saved views** right after
  Recent roots, and the empty View's **Saved views** open this same panel with **★ Saved** selected and its filter cleared.
  This selects Saved for that opening only: Recent roots keeps its remembered All/Saved choice. The switch inside the
  panel still remembers explicit choices as before. ★ switches an open Recent-roots list to Saved; pressed again while
  Saved is open, it closes the panel. Only the header door for the displayed mode lights. These doors remain with no
  saved views yet (the panel explains how to save one when the list is known). A failed first read shows unavailable there, not that there are none, and a save pressed then reads the list first. The doors stay while the kind is unavailable; they hide only while it is still loading or the server does not serve it. A guarded pane-server restart followed by a page reload
  loads these browser-only controls.
- **Notes detached:** a saved view has its own 📝 note, rendered as Markdown like the Recent-roots notes (`noteBody`,
  `renderNote`'s rule) and edited in the **Edit Note window** of the page around (`note-editor.js`, with its Refine; /m and
  the desktop sidebar page load it), else the card's note box. A ★ copies the card's note once; after that the two are
   independent. Note-only saves submit `{text, base, operationId}` (the exact text, the base that edit began from, and one operation id; retry when the reply never arrived) and project that note onto the complete saved copy while pending, so its
   card, Save again and Unstar/Undo remain usable. Wire command fields never become saved-entry state; queued changes stay
   ordered over replies and refreshes, and only the server stamps times. A note cannot replace a concurrent trail/cursor/device/saved time.
   Save again, ★ and Undo explicitly submit `whole:true` through the same kind. For an old, untagged whole value on an
   existing entry, carried `saved`/`noted` stamps take note-only precedence whether the note differs or is equal, retaining
   the newest trail; equal text is a note no-op, not whole-write permission. An old, unreloaded deliberate Save again with
   those identical ambiguous bytes may therefore not recapture its trail, including on equality. Its successful reply
   does not prove that trail update: the server cannot infer intent. A missing entry still accepts whole creation/Undo.
  Removing a saved view or Recent root, and combined item
  unstar plus note deletion, preserve the displaced note before their existing canonical mutation; no saved body is removed.
- **🏷 Tags in ★ Saved:** the same `item-tags.js` bar, chips, editor and partial bulk commands used by
  ★ Starred and Rounds, not another metadata channel. Each saved card's new **⋯ → 🏷 Tags**, or its coloured chips,
  tags that view immediately on desktop and phone; tagging never opens it or changes its frozen trail, note, versions
  or ★. View and the unified Rounds / Starred pane dynamically load one shared core, `static/tag-filter.js`, on desktop
  and `/m`. Click chips for **OR**; right-click on desktop or press and hold on `/m` for **+ AND** beside **− NOT**.
  An item must carry any OR tag (when selected), every AND tag, and no NOT tag. With no OR selection, AND and NOT
  filter the whole list. AND has a solid green edge and **+ AND** prefix; NOT keeps its dashed red edge. Choose the
  active menu option again to clear it, or click the chip normally to make it OR. **Untagged** is another OR alternative;
  **All** clears every mode. NOT still excludes a view while its tag editor is open; AND requirements also stay in force.
  Counts follow this saved list's text filter, before tag filtering.
  Views and turns share definitions: create, rename, recolour and delete here affect the same vocabulary elsewhere,
  and zero-count definitions remain visible in name order. The delete confirmation counts both kinds separately.
  **☑ Select** picks saved cards for the existing shown/picked bulk path and inverse Undo; unrelated tags survive
  concurrent device edits. Picks hidden by filters remain counted, and closing Saved forgets picks. The desktop card's
  top-right **🏷** opens the editor on click; hovering opens nothing. Close or Escape closes the editor alone.
  On the phone use ⋯ or chips; card holds gain no new behavior. View's OR / AND / NOT choices are remembered in
  `pane_view_tags_v1:<device>`, independent of the ★ list's `pane_stars_tags_v1`; reopening or reloading restores them.
  Rounds keeps its `v2_rounds_tags` array. Existing plain ids, `!<id>` exclusions and each pane's Untagged token load
  unchanged; new `+<id>` requirements remain browser preferences only, never saved-view descriptors or tag assignments.
  The V2 asset handler serves that same file for `/tag-filter.js` and `/v2/tag-filter.js`, not a second copy.
  Activation of the shared filter requires the Manager's `bash transcription-pane/start.sh restart --max 1800`
  and `bash manager-v2/start.sh restart`, then desktop and `/m` reloads: the pane restart does not restart V2.
  Recent roots are not tag-filtered. Assignments use `view:<root key>` in `app-marks/item-tags.json`, independently of
  `view-saved.json`, and survive Unstar, Undo, Save again and note/version edits. An unfiltered tag arrival patches
  only matching chips; an unchanged saved-card projection keeps its existing nodes and notes. No per-row request,
  new poll or saved-value migration. **Activation:** the Manager's guarded pane-server restart, then reload desktop
  and `/m` (View is a frame in each); a reload alone cannot teach the old server the accepted `view:` form.
- Code: `starRoot`, `saveView`, `unstarSaved`, `openSaved`, `noteSaved`, `savedCards` (`view-history.js`); `marks.js`
  `opcMarks.kind` / `documentKind`; `marks.py` `ViewSavedKind`; `mark_document.py`. A pane server without the kind (404)
  shows no ★, no switch and no ⋯ item. Activation: the guarded pane restart, then a page reload.
- **✍️ on a View note (2026-11-12):** a saved view's note (and a Recent root's on the phone, which opens the same window)
  has ✍️ Short / ✍️ Full and RA&S's ✍️ → Save. The subject is that root's outer history: `noteSubject` (`view-history.js`)
  lists one render request per trail entry as View asks for it (the root's pick, else its handle as Node, Subtree or Dock;
  full rather than headings only; an estate each parcel's own read; a repeated entry once), and `viewRenders`
  (`note-editor.js`) reads them through `POST /api/glimpse/render`, three at a time, fitted to 400,000 characters
  (`fitRenders`: small renders whole, the rest cut head and tail around a marked line), under one `===== RENDER n of N`
  line each, the cursor's marked *where Dan stopped*; `NOTE_WRITER_VIEW_ADDITION` / `_PREAMBLE` frame it. No gatherer:
  one sealed writer call, a minute or two. Its Refine still reads nothing. The desktop's inline Recent-root note box is
  unchanged (no ✍️).

**The header row** (2026-11-01; it replaced the three-row strip and the Controls bar) sits at the very top of View whenever
there is a root, and never folds: ‹ · the name of the entry on screen (a root's real name, however it was opened; under it,
dimmer, n/N while there is more than one entry, and its description, else its source) · › · 🕘 Recent roots (where the row
has room) · **★ Saved views** (one icon, phone too) · **⋯** · **maximize**. A tap on the name opens the inner-history sheet; its root card opens the root's pop-up.
**⋯** (`toggleMenu` in `glimpse.js`) drops a menu from its button (Layout, above); a tap outside, Escape or ⋯ again closes
it; Up/Down move between items. Every item keeps its whole wrapped name and small print; a menu taller than the frame
(a short phone frame) scrolls inside itself. **Find the conversation that wrote this**, beside *Where it lives*, appears by the same
single-node rule: a node, subtree or Dock rooted at a known node (a focused row and a named estate's own node too),
never a multi-parcel estate, slice group, tags, symbols or lens selection. One read-only `POST /api/glimpse/writer`
(`view_writer.py`) follows the AP's ancestors to the nearest recorded seat socket, then a program's Conductor registry,
then a ⚓ Dock whose title begins with `Manager-Session-NNN` (optional `-x` sub-session suffix). Only a leading
`[ap:…]` is a node's own AP-ID; AP or Manager tokens merely mentioned in a title never decide ownership.
Several matches open a **Writing conversations** sheet, never an automatically chosen conversation: name, backend,
id and creation time, with successful direct writing calls grouped newest first where OpenCode history was already read.
Calls show their verb, time and the conversation reader's input/output byte counts. Tap a conversation or a call to open
it read-only through the unchanged `opcShowTurn` bridge; exactly one conversation still opens directly. **Close** keeps
the list for this document in memory; the same menu item returns to it, and **Find again** reads the sources again.
About 50 conversation and call rows are shown, with omitted counts. Seat order prefers the newest proved write, else
the newest seat; Conductors prefer the latest created by the AP's creation time, else the newest.
The Send target, drafts, View history, Recent roots and saved views stay untouched. Each opening stamps its press before
the request, so a later conversation choice wins over a slow answer. Reads, quoted mentions, failed and inherited fork
calls are not writing evidence. Claude rows say that writing calls are not attributed; History rows are marked 📦 and
open through its existing reader (tool previews do not prove writes). Exact recorded session ids can find their History
copies; no archive-wide ownership or transcript search is added. Archived nodes work when the daemon supplies their
ancestry. The sheet's footer names the sources and gaps. No new store, setting, background job or conversation engine.
Reload the desktop App and `/m` after the guarded pane restart to activate.
🕘 (or ⋯'s first item, or the empty View's button) drops Recent roots under the row;
★ (or ⋯ → Saved views, or the empty View's Saved views) opens the same panel already on Saved. In a
short frame (the phone's keyboard up) the row folds away, as the strip did.

**Two modes:** View as it is (the header row, the outline, the status lines, the document) and **Maximized**: the maximize
button keeps only the header row (⋯ still reaching every control, an open Find bar kept) and the document, hiding the
outline and ordinary status lines (a render error and the dedicated pending refresh line still show). In `/m` View also takes the room of the top bar and tabs and
keeps the text box under it (`opcViewMaximized` → `phoneViewMaximized`: `body[data-view-max]`, not a panel maximize, so the
dictation box and its keyboard shell stay as they are; the image lightbox still takes the whole screen, `opcViewImmersive`;
asked again when the View tab is shown or the lightbox closes). The same button, in the same place, restores. Kept per
device (`pane_view_max_v1:‹embed›`), applied while a document is shown.

Strip and sheet cards are whole targets: handles inside them are not decorated (`[data-opc-no-handles]`), except in a
Recent-roots or saved card's note (`[data-opc-handles]`).

**The root** is named first, whatever route opened it (on the header row and on the inner-history sheet's root card, whose
secondary lines keep the description then source):
- **A session's socket** (from Programs, or found to be one): its handle, role, session count and session's name.
- **A program's root:** `[ap:CORE]`, program title and Conductor count; the Conductor rows show `[ap:CORE]-NNN`.
- **A plain handle:** its id (a UUID as its 8 hex) and whether it was tapped or pasted.
- **A pick:** what was chosen (Dock, Slice group, Parcel or Estate), the pick label and handle/spec.
- **A conversation turn** (a handle tapped in Chat, the Manager's or a read-only viewed session's, or in the desktop
  conversation): `💬 ‹the session's name› · assistant · 11:02` (or your message, thinking, a tool's input or output), the
  secondary, never in place of the node's name. `turnAt` records it at tap time (`m.js` on the phone, `sessions.js` on the desktop): the
  session, the row's position (`seq`) and UUID, the kind and, in a tool, input or output (the phone) or the call (a
  desktop tool bar). Its pop-up's **Show in conversation** (`opcShowTurn`) brings the conversation back on that session:
  - **phone** (`phoneShowTurn`): Chat on its Manager chip, or the viewed session reopened; a tool turn opens at the input
    or output it came from. When its turn is not loaded, the phone extends the loaded run to its exact row;
  - **desktop** (`showTurn`): 💬 comes forward, on that session (found in the list by its identity, a subagent under its
    parent, an OpenCode conversation by its `ses_` id); a thinking turn opens its thinking, a tool turn flashes its bar
    (never an Inspect). If the turn is not loaded, the missing pages extend the current run. A missing row or item is
    reported as missing, never replaced with a neighbour. **Find the writer** and ★ Show use the same bridge, read-only.

  The turn is scrolled into view and flashed, Paused; ↓ Latest returns to the newest. The root is kept like the other roots.

**The sheet's root card opens the root's pop-up** (the name, then that card).
- **Show** returns to the root, history kept.
- **For a socket,** the pop-up is the sidebar's own tree pruned to the sessions on that socket: the program line once,
  then one card per session, each its branch (Conductor → seat → helper …). The session tapped in Programs comes first,
  outlined, "you came from here".
- **A handle in a card** is a new root there, with that card's session active; the root's own handle just shows the root.
- **A line elsewhere** shows that session (or program) in Programs (phone) or the sidebar: the Show filter back to every
  session, only its ancestors opened, scrolled to the middle and flashed, never its glance. On the desktop View stays on
  screen beside it.

**Where the cards come from:** View asks the page around it, and nothing is read for them.
- The page answers through `opcProgramPosition` and `opcRevealSession` (`m.js` on the phone; on the desktop the sidebar
  page itself, `sessions.js`); the sidebar's `programPosition`, `positionWhenReady` and `revealInList` (`opcSidebar`)
  answer from the tree the list already draws, matching `socket` (an AP-ID by its core, a UUID by its 8 hex).
- On the phone, a lookup loads the Programs frame in the background if Programs was never opened.
- A session past the inventory's list window is not listed; its socket reads as a plain handle.

**How a tap carries its origin:**
- `handle-links.js` passes the pressed element to the page's opener.
- `sessions.js` (`originOf`) turns a row's own handle into `{from:'programs', active, position}`, and a handle in the
  desktop conversation into `{from:'outside', where, turn}`.
- `/m` and the desktop pane hand it to View, through `?handle=…&from=…&active=…&where=…&turn=…` on View's first load,
  else `opcGlimpseView.openHandle`.

**Every tree row shows its own handle at its left:** its socket, or `[ap:CORE]-NNN` on a Conductor, where the scripts'
title did not already show it.

**The desktop View pane** (Claude mode): a column of its own at the right of the sidebar page (right of the conversation and
of ★ Starred), with its own divider (`--view-width`, `pane_view_width_v1`), shown and hidden by the header's sixth pane toggle **📄 View** (`sessions.html`
`#desktop-view`; `showPane`, `viewChanged`, `revealPane` in `sessions.js`; `paneToggles` in `app.js` marks the page's root
`view-on`, the shown state under its own key `pane_view_pane_v1`, hidden unless it says `shown`).
- **📄 View** is `glimpse.html` in `desktop-view-frame`, loaded on first showing, denser than on the phone (13 px reading
  type, mouse-sized controls). It never covers the conversation, which keeps its reads, position and Following beside it;
  hidden, View is only hidden, never reloaded, and shown again it takes up a history the sheet changed meanwhile.
- **Any handle click on the desktop** opens there as a fresh root, showing View when it was hidden (through the editor's
  `opcRevealPane`, so the toggle and the saved layout follow): the conversation and the sidebar through `openInView` →
  `openView`; the editor page through `app.js`'s `desktopOpenInView` → the sessions frame's `opcDesktopView`. A handle in
  the inspector roots View at the held call's conversation turn, as one in the conversation does (`callTurn`: its bar on
  screen, else the turn remembered at Inspect), else "tapped in the inspector". Nothing opens a new tab; `handle-links.js`
  keeps one reused View tab only for a page with no View around it.
- **Opening a session from the sidebar** (its ▤ icon, a subagent's ▤, a twin, a "waits on" link) and **Select in sidebar**
  from View's pop-up leave View on screen; View's **Show in conversation** shows the conversation when 💬 hid it.
- The sidebar page on its own (`/sessions`, no editor around it) has its own **📄 View** button above the conversation
  that shows or hides the same column; View starts hidden there too.
- **OpenCode mode** (CodeNomad's split, no conversation column): View is a sheet over the whole editor page
  (`index.html` `#view-sheet`, the same `glimpse.html` in its own `desktop-view-frame`), with **Close** (or Escape);
  dictation keeps its text and gets the focus back. No sidebar is on screen there, so its roots show no program position.
- **One desktop history:** both frames key it `pane_view_history_v1:desktop`. Whichever is shown again takes up a history
  the other changed meanwhile (`sync` in `view-history.js`, `resume` in `glimpse.js`) and renders its current entry.
- A page reload keeps View shown or hidden as it was; the history survives it.

### ChatGPT accounts: view work login evidence and quota; switch new OpenCode requests

**Desktop header → Quota & switching · GPT**, and **phone → Context → ChatGPT**, show the saved
OpenAI connections using their actual native labels, not assumed Personal/Work identities. Tap a
name to **view only**. When the status includes an email for that row, its button, viewed heading
and Switch show it beside the label. A native label that is already the email is shown once;
a generic label with no email stays usable. Quota windows, model availability, reset times, age/provenance and banked
resets belong to that viewed login. The green ring and **GPT · active** come from OpenCode's current
public integration list. Viewing another account gives its button an **orange outline** and a large
orange **NOT the active account** heading above its quota. When the active login changes (from the app,
CLI or Manager), the view follows it on the next status read; ordinary polls preserve a deliberate
comparison. A reload starts at the active login. Unknown or stale quota is labelled, a passed
reset becomes **?**, and an unmapped native login never borrows the default Codex login's quota.
**Refresh quota / active** is a deliberate read; it never selects. A missing or broken optional quota
mapping does **not** disable a valid saved-native Switch.

**GPT work login** shows when the viewed saved login last had a native GPT completion with a
qualified billing sample. It gives the original date and age, marks evidence stale at 24 hours,
and reports unverified or unavailable rather than filling in from another login. The billing sample
does not prove which credential the request actually used or whether that login works now. The
ledger cutoff and its age are separate from the completion clock, and the ledger may lag. A recent,
explicit native OpenAI authorization or grant problem can appear with **affected login unknown**.
Generic HTTP errors, transport, quota and provider-unknown events do not trigger this notice.
**Codex quota** is separate and does not prove the work login. Its stale warning is quieter and
keeps historical numbers readable. Neither reading gates Switch, Send or Refine. **Login renewal guide**
opens [ap:MKM0TW] in the desktop View pane or sheet, or the phone's View tab, without replacing
the editor or clearing a draft. It does not start sign-in: OpenCode's supported browser callback needs
the PC, whereas the separate Codex flow may use phone approval.

Only the separate **Switch to ‹saved label›** selects that login. No additional confirmation,
OpenCode/Claude/proxy restart, quiet-fleet wait, Manager resume or unrelated-work halt is involved.
New OpenCode requests resolve the new saved login. **An already captured in-flight request,
including its proxy retries, keeps its old Authorization**; it has not migrated. Recovering a
confirmed stuck old-login request is a separate exact-session operator action (runbook [ap:D8NOYW]),
not part of this switch.

The pane strictly resolves the requested ID against fresh **saved OpenAI** entries and uses the
shared switch-and-prove operation (`bash scripts/oc.sh chatgpt_accounts use LABEL` for a mapped CLI label).
It calls native `Credential.activate` once, then
waits for the public available catalog in the service default, probe and running-session Locations
observed before and after one low-effort exact-model `OK` turn; idle/new Locations are not certified.
The named probe is deleted without a title turn; a cleanup failure names that probe, not a failed
login, and does not undo a working selection. Confirmed means that catalog and exact-model proof,
not a selection readback or a 204. When a change fails verification it activates the previous saved
login again and verifies it the same way, then reports a verified restoration or an unverified
outcome with the actual active login; a failure on the already-active login restores nothing. There
is no automatic replay and no restart. Pending, confirmed, failed, conflict/changed and uncertain
outcomes stay visible. Lost replies and reloads **read the same caller-ID receipt**, never replay
selection. A historical confirmed receipt does not move the active badge after a later CLI/device
switch. If the active login changed since the view, no different selection is blindly replayed:
review the fresh login and deliberately Switch again. Native activation has no compare-and-set/epoch,
so an external CLI race cannot be atomically excluded; an observed third-party selection is reported
and left alone.

#### One-time operator enrollment (not performed by the app)

One saved login is still useful; the UI explains how to add another rather than inventing it.

**Add a second ChatGPT login through a private standalone OpenCode server, at the PC.** Signed in
through the live service while a Sign in with ChatGPT login is active, OpenCode v2.0.24 reuses that
login's app (`client_id=oaiapp_…`) and OpenAI refuses: *"This app is only available to members of
its workspace."* The legacy Codex methods (`chatgpt-headless`, `chatgpt-browser`) save a login that
cannot run GPT through our payload proxy (401 *Missing scopes: api.responses.write*). In WSL:

```bash
mkdir -p ~/.local/state/oc-signin/config && chmod 700 ~/.local/state/oc-signin
S="env OPENCODE_DB=$HOME/.local/state/oc-signin/signin.db OPENCODE_CONFIG_DIR=$HOME/.local/state/oc-signin/config opencode"
$S auth login openai --method chatgpt-token-sharing --standalone  # Dan runs it; the URL must show client_id=dynamic_agent_client
$S run --standalone -m openai/gpt-6.1-sol-fast "Reply with exactly: OK"  # proves the new login runs GPT
$S auth export openai --standalone | opencode auth import          # into the live service, not activated
rm -rf ~/.local/state/oc-signin
opencode auth list --format json                                    # public labels / opaque saved IDs
```

The full procedure and its failure cases: Workflowy runbook [ap:D8NOYW] § *ChatGPT accounts*.
For a Manager or scripted switch use `bash scripts/oc.sh chatgpt_accounts use ‹label›`: it
activates the mapped login, waits for the observed catalogs, requires one exact
`openai/gpt-6.1-sol-fast` `OK` turn and activates the previous login again, verified, on failure;
`chatgpt_accounts status --json` adds passive work login evidence beside the catalog verdict, with
no model turn and no switch.

Keep the first login saved—no logout or credential copying. There is no `--label` login flag; native
labels may be `OpenAI`, `OpenAI 2`, etc. Enrollment can select the newly created login, so reread the
actual active ID and choose the intended one. This is the native operator browser flow, not a new app
login flow. No native secret-list endpoint or token store is read by these controls.

**Optional quota enrollment is separate.** Install Codex CLI/on PATH if needed (official package:
`npm install -g @openai/codex`). Use a different file-backed `CODEX_HOME` for each intended login;
set `cli_auth_credentials_store = "file"` in each home's `config.toml`, then approve the matching
subscription in each Codex browser login:

```bash
CODEX_HOME="$HOME/.codex-account-a" codex login
CODEX_HOME="$HOME/.codex-account-b" codex login
```

Do not infer identity from the existence of `~/.codex/auth.json`; reuse that home only after identifying
its login. Never copy OpenCode credentials. Do not race a native Codex login/logout against a reader
renewing that same home's credentials. Create the secret-free mapping
`~/.config/opencode-companion/chatgpt-accounts.json`, replacing these example labels/paths/IDs:

```json
{
  "quota-a": {"codex_home": "/home/daniel347x/.codex-account-a", "opencode_credential_id": "ACTUAL_SAVED_ID_A"},
  "quota-b": {"codex_home": "/home/daniel347x/.codex-account-b", "opencode_credential_id": "ACTUAL_SAVED_ID_B"}
}
```

The binding is operator-supplied, **not an independent cross-client provider-identity check**. Check
the intended browser approvals once. `bash scripts/oc.sh usage --provider chatgpt --list-accounts --json`
lists quota enrollments **and** the separate public native inventory; `--account quota-a --json` or
`--account quota-b --json` reads only that quota binding, without selection. With no mapping, the
default `/api/usage` retains legacy Codex quota explicitly **UNVERIFIED against OpenCode**; it is not
shown as a selected native account's quota. Native controls work before any of this optional setup.

#### Reusable GPT route/controller contract

All GPT routes use the unchanged `_claude_origin` loopback / configured HTTPS Tailscale Serve policy,
with OpenCode service authentication kept server-side. `/oc/*` uses that same policy. Inputs are
fixed IDs, never provider/URL/argv/path overrides:

- `GET /api/chatgpt/accounts` (no query): `{schemaVersion:1, backend:"chatgpt-accounts", available,
  accounts:[{id,label,method,active,quota:{state,label,authPresent}}], active:{known,credential_id,
  credential_label,detail}, mapping,error,operation}`. `quota.state` is mapped/missing/invalid/unmapped;
  mapping failure never removes a saved-native row. Only `active.known` plus its actual ID determines
  active badges; array order is native order, not alphabetic. The additive `login_evidence` block
  follows [the usage ledger contract](../docs/usage-db.md#chatgpt-work-login-evidence), or is null if
  the optional read fails. The same public inventory observation and a witnessed mapping bind its
  account rows to the displayed IDs; a concurrent remap can drop account attribution without
  dropping the inventory or ledger cutoff. No provider request, refresh or new poll comes from this block.
- `POST /api/chatgpt/account-switch`: exactly `{schemaVersion:1, backend:"chatgpt", credentialId,
  operationId, expectedActiveCredentialId:ID|null}`. The intent (target + expected prior ID) is immutable
  for that caller ID. Returns the account envelope with its receipt, 202 while pending/attempting,
  200 after a terminal outcome. Changed intent under the same ID is 409, not another activation.
- `GET /api/chatgpt/account-switch[?operationId=…]`: fresh account truth plus that historical receipt
  (or null), with the same optional evidence as the accounts GET. Receipt fields include `id,credentialId,label,phase,detail,attempted,
  startedAt,updatedAt,finishedAt,activeAtFinish`; phases end in confirmed/failed/changed/conflict/uncertain.
  Native has no idempotency receipt: the pane's private SQLite journal records attempts/outcomes only,
  never a second selector. After a pane crash an abandoned pending intent becomes uncertain, not replayed.
- `GET /api/chatgpt/usage?credentialId=ID[&refresh=1]`: `{schemaVersion:1,backend:"chatgpt-usage",
  credentialId,quotaState,now,observedAt,ageSeconds,refreshing,retryAt,error,chatgpt}`. The existing
  `ChatGptUsage`/`UsageReadings` owners share default-active and named caches by full native/mapping/home
  binding, check remaps before/after asynchronous reads and recheck active selection before default
  publication. Provider age is retained; private paths, account/cache hashes and token metadata are not
  browser fields. Named GPT reads never touch Claude or another GPT account. Existing Claude
  `/api/usage?account=‹label›` meanings and independent caches/backoff are unchanged.

`static/chatgpt-accounts.js` auto-mounts `[data-chatgpt-accounts]`; `window.OCChatGPTAccounts.mount/get(root)`
returns `refresh(forceQuota=false)`, `viewAccount(id)`, `readQuota(id,force=false)`, `switchAccount()`,
`paintQuota()` and a diagnostic `snapshot()`. The provider-specific controller shares quota CSS, not
Claude's wait/restart/Cancel machinery. Its browser intent key is `pane_chatgpt_account_switch_v1`;
the provider-scoped document event is `oc-chatgpt-account-switch` (`detail.provider:"openai"`), never
Claude's reconnect event. On the phone this owner alone paints GPT quota, plan and banked captions:
late default `/api/usage` polls cannot overwrite the viewed account. Generic OpenCode Managers/Send/
Refine/model controls remain a separate integration, reusable through these fixed account contracts.

**Activation after integration:** one guarded **pane-only** `transcription-pane/start.sh restart`, then
reload desktop and phone. No OpenCode/proxy/Claude restart is needed to select accounts. Operator
acceptance still needs the real second login/mapping if desired, desktop and physical phone/Tailscale
viewing, A → B → A actual active-ID checks and a short new call per login. Offline fixtures do not prove
real credentials, quota binding, billing or physical-phone behavior.

### Remote Manager App access through Tailscale Serve (optional; OFF by default)

The pane still binds only to `127.0.0.1:9911`. To reach the full desktop Manager App at `/`, its
OpenCode and Claude APIs, `/sessions` viewer and [phone Manager page `/m`](#phone-manager-page-m) from another computer or your phone, use
**HTTPS Tailscale Serve, not Funnel**. This is a server access setting, not a login page. Loopback clients work exactly as
before, without a Tailscale identity. Nothing installs Tailscale or restarts services automatically.

1. **Windows PC and iPhone:** install Tailscale, sign into the same account/tailnet and turn on
   the phone's Tailscale connection. In the Tailscale admin console, keep MagicDNS ON and enable
   HTTPS certificates. On the admin console's **Users** page, copy **your exact full login**
   (usually the account email, including its domain and original case). Do not use a display name
   or a shortened `tailscale status` label such as `dan@`: the comparison is exact.
2. **On Windows, in PowerShell/Windows Terminal:**

   ```powershell
   tailscale serve --bg http://127.0.0.1:9911
   tailscale serve status
   ```

   Copy the exact `https://<pc>.<tailnet>.ts.net` origin shown by status, not an HTTP URL or
   bare tailnet IP. Serve reaches the existing WSL localhost pane through Windows localhost
   forwarding and preserves that external Host.
3. **In the WSL account running the pane:** replace both placeholders below with the origin
   from step 2 and the full login from step 1, then create the setting:

   ```bash
   mkdir -p "$HOME/.config/opencode-companion"
   cat > "$HOME/.config/opencode-companion/pane-remote.json" <<'JSON'
   {"origin":"https://<pc>.<tailnet>.ts.net","login":"<your exact Tailscale login>"}
   JSON
   ```

   No API key goes in this file. An absent file, empty file or `{}` means OFF. One valid
   nonempty `origin` + `login` enables one HTTPS origin; this is not a list. The origin may
   have an explicit port, but no credentials, URL path, query or fragment (a trailing `/`
   is normalized away, as are host/scheme case and HTTPS's default port). Invalid, partial
   or unreadable configuration leaves remote access OFF with a startup-log diagnostic;
   loopback still starts.
4. **Dan or his Manager activates it with the existing guarded pane restart, in WSL:**

   ```bash
   bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh restart
   ```

   It waits for the quiet conditions described above; from a Manager's own turn, run it in
   the background so it can proceed after that turn ends. No Claude host or OpenCode restart.
   The policy is read once at server startup: editing the file alone does not change the
     running server. Reload pages for changed browser code. Open the configured HTTPS origin's
     `/` for the desktop app, or `/m` for the phone page.

On the configured remote authority only, every guarded request needs exactly one
`Tailscale-User-Login` equal to the configured login. Serve strips client-supplied identity
headers and supplies this header; no browser form or extra token is needed. Origin, when
present, must exactly equal the serialized HTTPS origin; page navigations may omit it.
Foreign/duplicate Host or Origin, missing/wrong/duplicate identity, and `cross-site` or
`same-site` fetches are refused. `Sec-Fetch-Site` may be absent, `same-origin` or `none`.
Forwarded headers alone authorize nothing; this adds no cross-origin CORS grant.

**Turn guarded remote access OFF:** in that WSL account, rename/remove the setting, then
Dan or his Manager runs the same guarded restart:

```bash
mv "$HOME/.config/opencode-companion/pane-remote.json" "$HOME/.config/opencode-companion/pane-remote.json.disabled"
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh restart
```

To stop this specific Serve mapping too, in Windows (append `off` with the original flags;
do not reset unrelated mappings):

```powershell
tailscale serve --bg http://127.0.0.1:9911 off
tailscale serve status
```

**The desktop app shares `/m`'s existing origin policy:** `/oc/*`, `/api/send` and the held-tool
inspector accept loopback same-origin requests, or the configured HTTPS Serve authority/origin
with exactly one matching login header, as described above. Session lists, programs, live conversations
and Send work at the plain HTTPS origin; OpenCode Basic auth stays server-side and no preflight is
granted. With remote access OFF, these routes refuse the tailnet Host. CodeNomad remains local:
**Open in CodeNomad**, following its visible selection and tool-selection POSTs from its watcher need
the PC's CodeNomad page; they are not meeting-computer features. Generic static files keep their
existing policy; the remote switch is not an all-path firewall, and stopping the Serve mapping removes it entirely.
Serve reference: <https://tailscale.com/kb/1242/tailscale-serve>.

### A second remote door: Cloudflare Access (optional; OFF by default)

For when Tailscale itself fails. The same `pane-remote.json` takes an optional `cloudflare` object beside (or
instead of) the Tailscale `origin`/`login`; each door is validated on its own, so an invalid `cloudflare` object
leaves only that door OFF, with one startup-log line, and the guarded restart above activates it:

```json
{"origin":"https://<pc>.<tailnet>.ts.net","login":"<your exact Tailscale login>",
 "cloudflare":{"origin":"https://mgr.<your-domain>","team_domain":"<team>.cloudflareaccess.com",
               "aud":"<the Access application's AUD tag>","email":"<the one email Access lets through>"}}
```

**Cloudflare must send it:** a Cloudflare Tunnel (`cloudflared`) whose public hostname is that origin's host and whose
service is `http://127.0.0.1:9911`, keeping the public Host (never set an HTTP Host Header override such as
`httpHostHeader`: a request Cloudflare forwards is refused on any other Host, loopback included), and a self-hosted
Access application on exactly that hostname, with an Allow policy for only that email; its AUD tag is on the
application's overview. Access then adds one `Cf-Access-Jwt-Assertion` to every request it lets through.

On that host **every path**, static files included, needs exactly one such token, checked here (`cloudflare_access.py`):
RS256 against the team's keys from `https://<team_domain>/cdn-cgi/access/certs` (fetched at startup, cached, refetched
hourly or on an unknown key id at most every 30 s, 5 s timeout), `aud` containing the AUD tag, `iss` the team domain,
`exp`/`nbf` within 60 s, and `email` equal to the configured one (case-insensitive). `Cf-Access-Authenticated-User-Email`
alone grants nothing, and a `Tailscale-User-Login` on this host is refused, as a Cloudflare token is on the Tailscale host.
Host, Origin and `Sec-Fetch-Site` follow the Serve rules above, with one addition: a GET top-level document navigation to a
fixed page (`/`, `/m`, `/sessions`, `/glimpse.html` …) may arrive `cross-site`, which is how Access's login redirect lands.
No preflight is granted. Unreachable keys refuse requests (one log line per outage) and leave Tailscale untouched. On the
iPhone, open `https://mgr.<your-domain>/m`; a Home Screen copy keeps its own cookies and signs in to Access once itself.

### Phone Manager page `/m`

**This update needs a guarded pane-server restart, then a phone page reload; neither was
performed by this implementation.** After Dan or his Manager does the guarded restart in the
remote-access steps above, open **`https://<pc>.<tailnet>.ts.net/m`**
on the iPhone with Tailscale connected. Use the exact HTTPS origin from `tailscale serve status`,
not a bare tailnet IP over HTTP (Send needs a secure browser UUID). `/m/` works too.
Optionally choose Safari **Share → Add to Home Screen**. Enter/import Refine settings where
you will actually use it: a Home Screen app or another browser may have separate storage and
need its own import. Do not clear site data to troubleshoot a Send.

The page lists **Claude Code host-registered Managers**, live or sleeping, and genuine root
**OpenCode Managers** in the desktop Manager Sessions' order (by Manager-Session
number, highest first, each primary followed by its sub-sessions, so the newest primary is always the leftmost chip; *History page
and API* above), and keeps refreshing. Other sessions (Conductors,
seats, workers, helpers and subagents on either backend) open read-only from **Programs** (see
*Reading other sessions* below). It is one screen: **Chat · Programs · Running · ★ · Context · View** at
the top (on a phone the six use two rows, with no squeezed labels or sideways navigation; wider, each keeps a thumb-sized
minimum width and the row may slide sideways) with the **☀** outdoor glare switch, then **?** (❓ Help, as on the desktop), at the row's end, a one-line strip of Manager chips (the last week only: a chip whose last activity is older than seven days (`STRIP_DAYS`, `manager-order.js recent`) leaves the strip unless it is open, selected, or carries the newest Manager-Session number; a closed recent one stays, so selecting it and pressing Send reopens it. Right after the gauge each chip shows its Manager-Session index in bold (`219`, `219-a`; `manager-order.js index`), never elided, so on an iPhone the number survives and the name after it elides instead; a name without a number shows no index. Each chip's small context gauge says open or closed and how full: live, the Context view's pie in a green ring, "live · 42% context" on hover; closed, a gray ring, filled gray with the last share when the list carries it, "closed · last 42%" or "closed". Its background shades as the subscription nears its weekly limit: the top half fades in crimson from 65% used to full at 95%; Claude Code chips use their actual generation's login reading, OpenCode `openai/*` chips use the ChatGPT plan's, any other model none. It takes the same cached `GET /api/usage` reading the Context view uses: Chat reads it itself once on load and then every 90 s while the page is visible (`STRIP_USAGE_MS`; Context reads it every 15 s), one request per read and never one per chip, and never `refresh=1`. That costs no provider calls of its own: the pane's one shared cache per login (`ReadingCache`) lets an ordinary read start a provider read only once its reading is 2 minutes old, one at a time, and none inside a 429 backoff, and `oc_usage.py`'s cross-process snapshot, shared with `oc.sh usage`, gates it again. The selected chip is the
conversation's title, and the line under it says *Live · idle*, *Working* or *Sleeping*), the
conversation filling the middle, and the text box with its five buttons at the bottom, under every view
(*The text box under every view* below). One scroll below, **Refine setup** and **Last original** share one
row of toggles; each opens its panel below the row.

**Header warnings** take just one amber **⚠️ N warnings ▾** strip, including a single warning.
Tap it for the full original cards, newest arrival first, in a viewport-bounded scrollable overlay
over the panes; opening it never changes the header height or pushes the panes down. Tap again,
tap outside or press Escape to close. Claude renewal actions open their same private form in that
overlay; folding it preserves the form, and a renewal remains reachable even if all warnings clear.
Warning conditions, grace periods, text and actions are unchanged. No warnings or renewal: no strip.

The Chat status under the Manager chips reserves one line, even when empty, in ordinary and
maximized Chat. If a notice runs past the available width, tap the row (▾) for the full text;
tap it again (▴) to shrink it. Changes to the text never change the height of the collapsed row.

**Running** fills the screen below that view bar with the desktop Dictation strip's same running and Recently finished
entries, chart key and range, tinted fixed-width time spans, names and progress. Names use the full width beside a slightly
taller spark bar; the time span, status, pin/star marks, **📑** and **⋯** sit below, with their existing thumb-sized targets.
Progress and notes follow only when present. Desktop rows keep their existing layout. The composer and setup are hidden only
in this view, with their drafts and Manager selection kept. Tap an entry for the desktop hover's full Programs details:
its uncropped name, status, progress, times and active sessions. **View session** there reads the same chosen session in Chat.
Every entry has a visible **⋯** (press and hold opens that same menu) for **Details · View session · Star / Unstar ·
Pin / Unpin · Show in Programs** and, when it has a session note, **View note** in the shared Edit Note window.
Programs also have their existing Seal / Seal and accept / Unseal controls and **☑ Select** for the shared program
bulk-selection bar, including Unstar's Undo and queued seal progress / Cancel, as described under *▾ Running*.
Show in Programs reveals the same entry without
opening its conversation. A scroll or lift before the hold cancels it; the hold's following tap does not replace the menu.
Chart and color-key taps still open their own details. Close, a second tap, an outside press or Escape dismisses a pop-up.
An existing freestanding session note adds one yellow, ellipsized line under its progress, in both Running and Recently
finished, desktop and phone; empty notes take no line. Programs currently have no separate program-level note store:
their sessions' notes remain on those sessions, never substituted for the program's note. The shared strip and its
lazy desktop-inventory frame stop new reads while hidden; the phone Programs frame is unchanged. Run a guarded pane-server restart, then reload `/m` and the desktop App to activate (including the note previews).

**Outdoor glare mode: tap ☀.** For reading in the sun: every dim grey on every view turns bright,
near white, and the small print grows (role labels and times, tool names and previews, status lines,
the Programs rows' meta lines, telemetry and glances); backgrounds, layout and colour meanings
stay. The button turns yellow while it is on; tap it again for the normal look. The choice is kept
on the phone (`pane_m_v1:glare`), so a reload or a new tab opens the same way, and the Programs
frame follows it at once without storing anything itself. It is one switch over the pages' own
theme variables: `static/glare.js` sets `data-glare="on"` on `<html>` before the first paint, and
`static/glare.css` (loaded after `m.css`, and after `sessions.css` + `m-programs.css` in the frame)
re-points the colour variables of both sheets, then lifts the small print `m.css` sets by hand and
the sidebar's type scale. A conversation following its newest message keeps following when the
text grows. New phone widgets that use the theme variables follow automatically; a grey or a small
size written literally needs its line in `glare.css`.

Tap a chip to read that Manager's latest messages, rendered as Markdown, including tables, in
the desktop viewer's turn colours (copied exactly from `sessions.css`): your messages green
(`#3fcf7a`), the Manager's final answer red (`#ff6b61`), Manager prose inside a working round
(a tool call follows it before your next message) the desktop's dim orange, and each tool call a
compact gentle-blue bar (amber while pending, red-bordered on error). A bar shows the tool name,
the call's total time (as below), the shared In/Out stored sizes and the desktop's shared argument preview as `key: value` pairs.
Tap it to read the stored input and output in small scrollers, each with **Copy** (the exact
stored text), through the desktop inspector's own reading view (the same `tool-reading.js`; see
*Persistent selected-tool inspector*). A source edit opens on its recorded **Diff** first, above Input and
Output: the desktop's Diff reader, inline at phone width (Layout and Show all in its own controls, the same honest
labels for shell, pending and new-content calls), taken from the same snapshot read, so it adds no request; it
scrolls inside at most 70% of the screen height, never the page sideways. Each region has a **Readable · Pretty · Raw** switch, the
desktop's Pretty JSON and Readable text checkboxes as one control: **Readable** (default) shows
lossless Pretty JSON with multiline string values as document blocks, a leading JSON value
prettified with the text after it rendered as Markdown when it looks like Markdown, and a
Markdown-looking body without JSON rendered; each rendered block has **Rendered / Source**.
**Pretty** is the indented JSON alone; **Raw** the exact stored text. The switch appears only where
it changes something (plain text has none), and the desktop's caption says what is shown. One
**Wrap** switch, on by default, covers every tool view, the Diff included: off keeps lines whole and scrolls sideways
inside the reader. The choices are page-wide and reset on reload, as on the desktop, and a text
selection defers a repaint until it ends. Its status line is the call's state as one emoji in a fixed-width slot
(📖 reading · ⏳ pending · ✍️ input still streaming · ✅ complete · ❌ error · ⚠️ read failed, the word as its title),
then the call's date and time and, when stored, how long it took, exactly as the desktop inspector does
(`✅ 2026-10-18 23:52:07 ET · took 1m 23s`). A live call's view rereads about once a second and its emoji flips
📖 ↔ ⏳ while the time beside it stays, so the line never rewraps and the panes under it never jump.
**Refresh** rereads the call; an open live call updates until settled; closing it stops reads. Thinking summaries with stored text are quiet
**Thinking** disclosures; blocks with no stored text are not shown. **🧠** (in the chat row's **⋯** menu, below)
switches between **current round** (lit, ON by default) and **keep open** (OFF), saved per device.
A round runs from your message through every assistant/tool step and the final answer, until your next message.
Current round opens all its thinking, streaming or finished, and folds all earlier rounds when your next message appears.
You can open or close any block; those hand choices last until the next round. Keep open starts every block expanded,
never folds it automatically, and remembers your hand collapses across updates, row re-creation and ⤒ First / ↓ Latest.
Both modes retain choices while this conversation is open (including same-conversation reconnects); another conversation
or a page reload starts fresh. Switching modes reapplies its defaults. Paging back keeps the newest known round boundary,
so earlier history does not reopen itself. The rule is shared by Manager chats and viewed sessions on both backends.
🧠 decides which blocks are open; **↕** beside it in ⋯ decides how tall an open block is, saved per device
(`pane_m_v1:thinking_full_height`): **scroll box** (OFF, the default) keeps it inside 40% of the screen with its own
scroll, **full height** (ON) shows all its text with no inner scroller, its *Thinking* row staying at the top of the
conversation while the block runs past, so a tap there folds it from anywhere and leaves it at the top. Either way the
line being read stays where it is when ↕ flips (in a box, the box opens scrolled to it); Following stays at the end.
The 8px under a block's last line sits outside its scroller, so a box scrolled mid-way still ends in a small gap
above the reply. The reading anchor is the first part of the top row still in view (its head, a thinking block, the
prose, a tool), so a block folding or growing above it in the same row moves nothing. That row is the one at the top of
what is on screen (with the keyboard up the conversation's box begins above the shell's frame), and for a conversation
read (which may bring your own message, whose round fold closes every open thinking block since your last one) an
open thinking block there gives way to the next part in view: the reply you read under it stays put through the fold.
This browser-only change activates with a guarded pane-server restart, then a `/m` reload. Each message shows its time
and a ⧉ that copies its own Markdown. Scrolling up pauses following; the **Rounds** pill is always
on screen at the bottom right of the conversation (grey "Rounds" while nothing is new: a tap shows the rounds list; the
conversation ends in room for it, so at the newest message it covers nothing), lit as below while finished **rounds**
are unread; a tap on it opens the rounds sheet (below), whose own ↓ Latest returns to the newest message.
**The 📝 notes badge** (2026-11-02, desktop and phone, any conversation): left of the pill, on its line, a yellow badge
(the notes' yellow, outlined, never filled, so it never reads as the pill's amber) counts the conversation's entries
that carry a note (messages and tool calls, starred or not: the notes ★ Starred lists, `item-stars.js` `noted`) as
**📝 ↑N ●N ↓N**: above the screen, on it and below it; hidden while there are none. An entry on the page is placed by
its row, one above the loaded rows by its row in the conversation's outline once that is read, and one the ★ store
alone knows (no outline read yet, or a conversation that reads none) by its time against the first loaded row, so the
count is the whole conversation's from the start (`seen-latest.js` `noted`, `paintNotes`; recounted with the pill and
at every ★ store change; no request of its own). A tap shows the ★ Starred pane or tab at This conversation with 📝 lit,
where every one of them is listed with its note whole. Session notes (Programs) have no place in the conversation and are not counted.
Starred-and-noted entries are not counted apart. Both are a little larger than before (desktop 15.5 px, phone 15 px,
16 px in ☀ glare). Activation: a guarded pane-server restart, then a page reload.
A round is **each assistant message with visible text**, whether or not it also makes tool calls, with no length
filter. A long answer beside a tool and a short closing answer are separate entries, each with its own ☆, notes,
read mark, whole-message reader and jump target. Tool-only, thinking-only and metadata rows add no reply entry;
your own messages still appear once in order. `static/seen-latest.js` keeps rounds by the existing message item key
(the row uuid when no key is stored), using that same key for stars, notes and reads. A settled message appears without waiting for the turn's
closing receipt; a partial message stays under way. The same rule applies to both backends, live and 📦 History.
Receipts and stored `turnEnd` markers retain run wake and settlement facts, never hide earlier text messages.
**Read and unread are yours alone** (the marks layer's first kind, `static/marks.js` over `/api/marks/round-reads`,
kept in the Manager Library's `app-marks/round-reads/`): one ordered client serves every mark, on both devices. A failed
read keeps the last list and says so quietly; a late reply cannot paint over a newer one; only a 404 hides the controls.
A finished round arrives **unread** and becomes read only when
you tap its dot (in the sheet, the ● after its reply's ☆ in the conversation, or that ●'s twin at the reply's bottom
right), **Mark all read**, or Undo; another tap makes it unread again. Both conversation circles follow the shared
round read key, not the message's tool/final styling, beside the existing reply buttons. The phone shows that message's
existing header without reclassifying its tool block. **The twin at the reply's end** (2026-11-02) is
where a long reply is finished reading: the same round, state and toggle (both repaint together), in the free space at
the end of the reply's last line (`m.js` / `sessions.js` `placeReadEnd`: an empty room as wide as its target ends the
last line of text, in a paragraph, heading, list item or quote, and the dot sits out of the flow over it at the right
edge). It is drawn larger than the text, so it is easy to see and hit (20 px on the desktop, 23 px on the phone), and
centred on that last line (its line-height is the line's own, `1lh`, so a closing heading's too): its glyph box is taller
than the line, but the visible ● stays inside it. The reply is no taller and no line rewraps; only when that last line
already runs to the right edge does the dot take a line of its own (one line taller), as it does below a closing code
block, table, board or rule (never inside its scroll area). On the phone its target is 48 px wide and a line and 12 px
tall, the lower 12 px lent by the row's padding; activation is a guarded pane-server restart, then a page reload. Scrolling, a jump, ↓ Latest, Following at the bottom, sending, a reload, a resync and
switching devices never change it; it is the same in 📦 History (the same reply item keys), survives a reload, and the
other device reads it within about 10 s. Rounds whose reply is older than the store's baseline (`since`, written the
first time the pane served it) count as read. **Only Manager conversations have read state**, and only from the
conversation's recorded role facts on both devices (`managerChat` on the phone, `managerConversation` on the desktop
read `roleFacts.isManager`): the server's recorded role decides — never a label, a title, the way it was opened or a
Send capability — so a selected Manager, a viewed session and its 📦 History copy answer by what is recorded for them. A
Conductor's, worker's, seat's, helper's, fork's or subagent's conversation shows no dots, counts
nothing unread and keeps the pill grey (its amber and pulse unchanged), and a conversation whose recorded role is
unknown is not a Manager either; ☆ stars, notes and 📝/✎ are unchanged everywhere. A pane server from before the marks layer answers 404:
then nothing is unread and no dot shows until its restart.
**Each Manager conversation's row in Programs shows its unread rounds** (desktop sidebar and phone Programs, the same
`sessions.js`; live Manager rows only, `isManagerRow`, never a worker's, Conductor's, seat's, helper's or subagent's): a
small red count right after its name, hidden at 0, the same number its Rounds pill counts. The conversation on screen
gives its row its pill's own total once its outline has settled (desktop `state.pillUnread`; the phone's Chat through
`opcPillUnread`); any other visible Manager row is counted by the pill's own engine (`seen-latest.js` `unread`, over the
conversation's lean outline read from its first row, projected as `historyOutline` projects it) and that conversation's
round-reads shard (`marks.js` `peek`, `GET ?session=`), through the sidebar's two detail slots (visible rows only). A
conversation with no activity stamp after `since` and no explicit unread mark counts 0 without any outline; otherwise
the outline is kept per conversation and read on from its last finished round when its activity moves, and the shard is
peeked again on the marks cadence (10 s, with `rev`). The phone's pinned Manager family fold shows the family's total.
Display only: counting never changes a read state. A pane server without `session=` shows no counts until its restart. Separately, rows that arrive from the live tail while
their end is off screen are **new** (a zero-height `.seen-end` marker at each row's end, watched by one
IntersectionObserver): that lights the pill amber **⋯ ↓** while the round under way has new rows below, and pulses it;
it never decides a round's read state. The pill counts unread finished rounds above (**↑2**) and below (**↓1**), with
**⋯** while a round is still under way: **red** (the final-answer red) while any finished round is unread, amber
**⋯ ↓** while only the round under way has new rows below, the grey **Rounds** otherwise; it pulses ~5 s as new
material arrives and as it turns red. A reply just before a receipt stays final (red) whatever the next round does
first, so a wake-up's tool calls never turn the unread answer before it orange. A labelled metadata row after that
answer (an unknown or malformed part, a Claude `isMeta` record) is not the reply: the answer keeps its read key, its
time and its unread dot, on the desktop and on the phone, live and in 📦 History. The same on the desktop viewer, in ☀
glare mode, and with no layout shift.
**A tap on the pill always opens the rounds sheet** (never a jump), a bottom sheet over the visible
screen (`setRounds` in `m.js`; the list is `seen-latest.js` `paintRounds`): oldest first, every round of
the conversation and the one under way: each of your messages its own row on your messages' green (💬 You
and its time), then the round's reply row, with what woke it
(↳ Reply after your message; 🔔 a doorbell, ⏱ a timer, 🤖 a subagent or ⚙ another background command, from
OpenCode's notice or, on Claude, the receipt's origin joined by its run id to the task row, or to the pending
task the page saw in the Manager's live state, else "Background task"; a Claude History task's own notification
summary; ⓘ a notice), its tool calls and its
time. Every row previews its message's start and end: a short message whole; a longer one (more than six
lines there) its first three lines, a very small ⋯ row and its last three (a message read from the outline past
2000 characters carries its end as `textEnd`; from a pane server without it, its start and the ⋯ alone).
**The read dot and an unread round:** in a Manager conversation each finished round's reply row has its dot in a
36 px gutter at its left, the row's full height (**●** red while unread, **○** dim while read; one tap toggles it;
every other row keeps the gutter empty, so the rows stay aligned). An unread round is marked as one unit: its reply
row a full red ring and a deep red ground (the first unread's ring thicker and brighter), and your message row in that
round keeps its green but wears the same red ring; read rows have neither. So it never reads as an ordinary answer's
faint red bar. **The head counts the list itself** (`seen-latest.js` `listSummary`, `roundsHead` on each page), in red
while any round is unread and in the pill's look: **↑N** unread rounds above the list's visible area, **●N** in its view,
**↓N** below it (a round in view when any of its rows is), recounted at each paint, as the sheet is fitted and placed,
and as the list scrolls; *Nothing unread* with none, and ⋯ while a round is under way. It never counts the conversation
behind the sheet: that is the Rounds pill's job, unchanged (its ● is the rounds on screen in the conversation). The round you last jumped to shows a thin
blue edge and ↩ before its time (this page's memory, per conversation).
**It opens at the earliest unread round** (Dan's ruling, 2026-11-02; `seen-latest.js` `placeOpening`): while any round
is unread, in either list mode (the ★ view never hides one), the earliest unread round's first row (your message that
opened it) goes near the list's top, the desktop focusing it. **With nothing unread it opens where you are**
(`placeRounds`, at `m.js` `readingPlace`): on the listed row nearest at or above the conversation row across the middle
of what you read (where a round tapped in the sheet lands), else the first listed row below it, placed near the list's
top with the rows after it in view; so a round tapped, read and the sheet reopened finds you on that round, the next one
below. A ★ tap places the list by the same rule; from the maximized text box's pill, the place is where the conversation
was as the box was maximized. Until you touch the list (a finger, a press, the wheel, a key), an earlier unread round
that the outline brings in after it opened is placed the same way (`aimRounds` on each page); after that, an arriving
outline never moves it. A tap on the head's red count still brings the first unread round into view. A round
arriving while it is open is added below, and rounds read into it above keep what is in view where it is. **The whole
conversation:** the rows above the loaded window (and past it after ⤒ First or a round read around its position) are
read as lean pages for live conversations, in a Manager conversation in the background as it opens (so the pill
counts every unread round), otherwise while the sheet is open (`phoneOutline` in `m.js`: the conversation's
`/api/claude/events` or `/api/opencode/events` with `lean=1`, by position, a few small requests for a few
hundred rows; on the server `lean_rows.py` keeps what the rounds read — including each row's
`textBytes` and `turnEnd` — cuts long text and drops tool
bodies). History reads its ordinary `/api/history/events` pages by `fromSeq` through the conversation's end
(no `lean=1`, no extra index or store). `seen-latest.js` runs the same round code over either outline: those rounds
are listed with their own read state, and a tap on one reads the window around it. A pane server without lean pages (before its
restart) answers 400 and the sheet quietly lists the loaded rounds, as before. With the item-stars store
(`opcItemStars`) every row has its own **☆** (★ once starred: the same record as the ☆ on that message in
the conversation): your message's row stars your message, a reply row the round's final reply; and the
sheet's head a **★** filter listing only individually starred rows, never their unstarred question or reply,
except that an unread round always stays listed (open threads: the filter, remembered until the page reloads, never
hides what the pill counts); a row unstarred while it is open stays listed until the filter is toggled or the sheet reopened; with no store,
neither shows. Each row with a ☆ also has its **⋯** (`item-stars.js` `itemMenu`, both devices) over its jump's top right, in
room its head keeps (nothing moves): a sibling of the jump, so its tap never jumps and a hold on it is never the row's hold.
It opens the ★ list's own menu for that row's item, as a conversation entry's ⋯ (☆ Star / Remove star its ☆'s toggle, never
asked; Delete note asked), with **⤢ Large view** being this row's own press-and-hold reader; Escape closes only the menu. In History these are the same native-id item stars and
the same `/api/item-stars` store as the messages' own ☆, with no new round key or migration. **Notes:** each row with a
starrable item shows that item's note under it exactly as the conversation shows it under the item (`item-stars.js`
`noteLine`: yellow, whole, Markdown, a link opening in a new tab; a retained note on an unstarred item too) with its
**✎**, and a starred item with no note yet has a **📝** under its ★; both open the Edit Note window, and neither, nor a tap
on the note, ever jumps (the row grid keeps the dot, the row and the ☆ where they are as a note or 📝 comes and goes).
**Press and hold** a row (450 ms, `seen-latest.js` `wireHold`, handle-links.js's gesture: a moving finger or a scroll
cancels, the iOS callout and selection held off for that press only, the click that ends it swallowed) to read that whole
message, Dan's or the round's reply: the ★ list's reader (`item-stars.js` `readWhole`, the same layer as ⤢ Expand) full
screen over the sheet (`#m-stars`, lent for it), **Rendered · Source**, **Wrap**, **Copy**, the item's ☆, 📝 and note
with ✎, so adding or editing a note is comfortable there. On open or when the text lands, the reader takes scroll
focus without moving the rounds list. A successful **Save** from this full view's **📝** or **✎**
closes the full view, returning to the rounds list where it was, with the new note on that row (desktop: the row focused
again, as with Close); its **RA&S** closes it at once, the row's note (or 📝) outlined until the refined note has saved
(the Edit Note window's pending outline). Cancel, Escape in the Edit Note window or a failed save leave the full view open; a failed save
keeps the window and its text with the reason. A late Save from a closed or replaced full view closes nothing else.
**Close** or **Escape** (the Edit Note window's Escape first) also returns to the list exactly as it was. The list's
scroll, ★ filter and other rows stay as they were; conversation notes and ⤢ Expand are unchanged.
Its text is the row on the page, else one ordinary page read from its position
(`phoneRoundWhole`; the lean outline cuts long text); the round under way before any prose has nothing to hold. Its taps
keep the keyboard and the keyboard shell as the ★ sheet's do. A tap on a row closes
the sheet and jumps straight to it
(`phoneShowTurn`): an instant scroll that puts that message of yours, or the round's final reply (no final reply: its last row; the round
under way: its first reply row) in the middle of what is on screen of the conversation, a reply taller than
that from its top, and flashes it, no read state changed; a maximized text box gives
the conversation back first, and a round no longer loaded extends the run to it, as
View's Show in conversation does. The sheet's **↓ Latest** is the old jump to the newest, Following;
**Mark all read** (a Manager conversation, once its outline is in) captures the currently known unread round keys and
marks them read in the existing chunks of at most 2,000 keys. Switching conversations does not cancel those writes or
paint their replies into the new conversation. **Undo**, an inline control beside the Mark all read button in the
sheet (left open for it) for about 10 s, restores the captured
conversation's previous explicit values (including no entry), even from another conversation. A later chunk failure
keeps confirmed chunks and the Undo values; partial or uncertain completion is labelled, not reported as all saved.
A lost acknowledgement is checked against the captured shard; deliberate reconciliation resends the original setters,
never a toggle. The in-memory receipt does not promise recovery after the browser page is destroyed, and this known-key
operation does not discover an incomplete outline through the tap boundary. **Close**, a tap outside the
sheet or Escape only close it, the conversation, the keyboard and the text box exactly as they were.
Its taps keep the keyboard while it is up and hold the keyboard shell still, as the text box's own
buttons do. With the text box maximized, where the conversation is not on screen, the same rounds show
as a small pill over the editor's top right corner beside the thumb margin, counted without layout:
**2 unread** (red) for unread finished rounds, **⋯** while one is under way (amber while its rows are
new), a grey **Rounds** otherwise (it is always there); it pulses as material arrives, and its tap opens the same sheet, keyboard and caret kept. Only a
window that reaches the conversation's end has a round under way (a ⤒ First or Show bridge keeps a run that reaches the end,
so the last rows' receipt stays in view). **⤒ First** (just left of ⋯) is the desktop's ⤒ First: with the
conversation's first row already loaded it scrolls to the top in place, nothing read and nothing dropped; otherwise it extends the same
run back to the conversation's opening page and holds it
still at the top, so the startup prompt can be copied with its ⧉; **↓ Latest** keeps every loaded row and
follows the newest. **Scrolling past either end of what is loaded reads the next batch that way**, as
on the desktop, so no stretch of a long conversation is out of reach (`phonePage` in `m.js`; the
readers already page by position, so the server is unchanged). Near the top: the page just
above the oldest one on screen, joined to the run by that page's own continuation, read at once and
placed above without moving what you are reading, on back to the very first
message. They are placed the moment your own scroll is still (`scrollStill`: nothing moved it for
150 ms, a resting finger included): while a finger drags or a fling glides on, iOS owns the scroll
position and the page sees it late, so the anchoring write made then was lost and threw the view up
the conversation, batch after batch. Near
the bottom of ⤒ First's window (or of a turn opened from View): the rows after the newest loaded;
at the conversation's last row the view becomes the live tail again (⤒ First released, new rows
arriving below). Only your own scrolling pages (a touch, the wheel, keys, the thumb strip), never
the page's own scroll writes. The live tail keeps everything it read, up to the shared 16 MiB window's bound (no row
cap): what you loaded stays while the
conversation is open, back at the newest and Following included, and only the window's own byte bound ever evicts a row, so a round tapped in the sheet or ⤒ First scrolls to it in
place (another conversation, a chip choice of the same one or a reload starts afresh). Rows loaded this
way count as seen. Opened views keep their state while polling. Neither tool bodies nor
thinking enter Refine context. Task/result carrier rows are not duplicate replies.

**⏱ Rounds timing, opt-in (2026-11-16, quick [ap:9G1UDD]).** For a device where the Rounds sheet is slow (Dan's iPad Pro:
about 20 s for a first open, rows filling in 8–10 s after a scroll, 3–4 s to close; headless Chrome and WebKit open, fill and
close the same conversation in 0.1–0.4 s at iPad and iPhone sizes), open `/m?timing=1` once: this browser remembers it
(`pane_m_v1:rounds_timing`) and `/m?timing=0` turns it off. A one-line ⏱ readout at the top left then says the last open (with
the page's busy time when it is over 0.25 s), when its rows finished filling, the last close and the stalls; taps pass through
it except its **Copy**, which puts the whole report on the clipboard to paste to the Manager: each open and close split into
finger, busy, work and paint, the rows as they filled, the conversation's reads, frame-clock stalls during it, in the 30 s
before an open and while the sheet stayed open, viewport and mutation counts, the outline's state and the device's facts. It
only watches (capture-phase listeners, observers, a frame clock, Resource Timing) and changes nothing the page does; off,
nothing runs. Code: `static/rounds-timing.js` (`roundsTiming`), loaded after `m.js`. Activation: a guarded pane-server restart, then a page reload.

The phone loads the existing **`/tool-preview-core.js`**, now served under the **same origin policy
as `/m`**, including the configured Serve origin (no inline fork), the shared size helper
`/tool-record-text.js` and the shared reading view `/tool-reading.js` (an ordinary static file). Read-only
**`GET /api/claude/tool-record?callRef=…&fileEpoch=…`** delegates directly to the desktop's existing
reader snapshot method, with its same witness checks and response bounds. It does not select or
replace the PC's held inspector, and no collapsed tool fetches a body. The `/oc/*` proxy now shares
that origin policy; phone/Claude origin refusals are unchanged.

Reading never wakes a Manager and needs no key or setup. There is no login, wizard or session expiry.
It is not the desktop pane: no full held-tool inspector, push notifications or offline/service-worker mode.

**Model and thinking: press and hold a Manager chip.** OpenCode uses the location-specific catalog
and that model's variants, with native readback and no busy-only refusal (see *OpenCode Managers*
above). Native Claude retains the following host behavior. Holding a chip still for about half a
second (a scroll or an early lift cancels; a right-click or Android long-press does it too) opens a
bottom sheet for that Manager without selecting it; the tap that ends the hold is swallowed, and
the chips allow no iOS text selection or callout. The sheet shows the applied readback in the
desktop badge's words (*Opus 5.5 · thinking high · applied*, *pending* or *⚠ settings
unverified*), the thinking levels as one large row (a green dot marks the verified current value),
the model folded below, and one **Apply** naming what it will do (*Apply thinking · xhigh*). The
option lists are the desktop's (`index.html` `claude-model` / `claude-effort`). Apply is the
desktop's Apply model / Apply thinking (`controlClaude`) exactly: a fresh `state` read refuses a
Manager busy with its own turn (try again when it finishes), then the control's caller
`requestId` is saved and read back (`pane_m_v1:control:‹executionId›`) before one
`POST /api/claude/control` (`set_model`+model, `apply_effort`+effort). Model and thinking together
go model first, thinking only once the model is verified applied. The sheet says **applied and
verified** only on the host's applied receipt; a pending setter shows as requested, holds Apply and
is polled through `control-receipt` by its `requestId` (after a reload too), never repeated; a
refusal keeps the choice and says why. A sleeping or still-starting Manager's sheet explains and
offers no Apply. Close, Escape or a touch outside closes it; the draft and Sends are untouched.

**The chat row's ⋯.** Beside the Manager chips the row keeps only **⤒ First**, **⋯** and maximize, always in view.
⋯ drops a small menu over the conversation: **＋ New Manager**, **↳ New sub-session**, **🧠 Thinking** (current round /
keep open) and **↕ Thinking** (scroll box / full height), each row lit while its switch is on and naming the mode in
force. A launch item closes the menu as its box opens; a switch keeps it open, showing its new state. A tap outside
(touch or mouse), Escape, ⋯ again, another view or the model sheet closes it. While a launch is under way ⋯ pulses
with ＋ inside it (`setChatMenu` in `m.js`).

**＋ New Manager** (⋯ → New Manager) is the
desktop's New Manager at phone size, with **Native Claude | OpenCode** runtime choice. OpenCode
offers catalog model/thinking/persona, entirely from `/m`. Native Claude's form
is pre-filled from the same
`GET /api/claude/launch-defaults`: the next `Manager-Session-NNN` name and Opus 5.5 / xhigh, with
model and thinking folded under *Model and thinking*. **Start** posts the desktop's exact
`POST /api/claude/launch-manager` with a UUID the phone allocates (see *New Manager, way-out
controls and honest refusals*). Both routes already sat behind the same origin policy as `/m`
and its Send. The current Manager keeps running and the draft is untouched.
The new Manager is selected in the chip row as soon as the host lists it, before it has any
message, and its first message (the desktop's, above) goes out as soon as it is ready; if you chose
another Manager meanwhile, your choice wins and nothing is sent. **↳** (⋯, under ＋) is the desktop's
↳ Sub-session: the next letter of the newest primary chip, its first-message box, the reason's own box
(focused, with Refine, After ---, ⋯ and RA&S, as on the desktop above), ＋'s own Runtime and *Model and
thinking* under them (Claude by default), then **Send**. ＋'s form has the same box for your own paragraphs.
A page loaded while the Claude host is down lists no Claude chip, so ↳ also counts the Claude
Managers' names from this phone's last good Claude read (`pane_m_v1:claude_manager_names`, display
names only) and says so. Its state line reads *Getting
ready · Send waits for it*. A Send while it is still starting waits until it is ready, as a Send
to a sleeping Manager waits after its reconnect; editing the text or choosing another Manager
cancels that Send. **Start** or sub-session **Send** closes its box immediately, with status still visible;
a refused launch reopens the draft with the reason. A lost reply
keeps watching the list for that launch.

**Programs** switches to the desktop's actual sidebar renderer, phone-sized and read-only for conversations:
Running now, Favorite programs (the same program ★ and stub rules as the desktop), program → Conductors → workers → helpers, freestanding quick-worker trees, section and role
filters, fold/expand, busy/waiting states, native-subagent expanders and glances (both backends).
The sidebar loads on first use and stays mounted when you return to **Chat**; switching
views never changes your Manager or draft. Its fresh-load and ten-minute-away collapsed default,
and exact fold retention on shorter trips, are the desktop's rule above. It reads `/api/claude/{sessions,subagents,glance,turns}`
and `/api/opencode/{programs,glance,turns}` routes, already covered by
the phone's origin policy. The small `/m-programs.html` shell uses `sessions.js` in sidebar-only
mode, not a copied program renderer: no targeting, rename, launch or CodeNomad focus actions are
wired there, and a conversation opens only in the phone's own Chat (**Read ›**, below). Fold/filter
choices stay local display preferences; ★, Keep, Clear and Undo write only the shared pin store
through the marks layer's `stars` kind and `/api/program-cards/{clear,restore}`; 🔖 program bookmarks use only the `bookmarks`
kind, and session notes only `session-notes`.
History shares session ★ and 🔖 while keeping the live-work controls unavailable, as above. The coloured stars, 📇 single card and
📇 Cards list work as on desktop (above), with thumb-sized Keep/Clear buttons and a sheet that
covers the whole screen, not just the Programs frame. On the phone a tap
anywhere on a row with sessions under it (a program-name row or any session row) opens or closes
them; reopening restores each inner row's own saved open state. Rows are tap targets, not
selectable text, and the desktop's hold-rows-under-the-pointer applies there to a mouse only (a
touch lift is a pointer leaving, and rebuilding the list then swallowed the tap). It holds its reading position through refreshes like the desktop list, and a refresh waits while a finger is on the list or a flick is still moving (Chrome on iOS is WebKit too). A Claude row with no tree under
it toggles its native subagents (with neither, it opens its glance); a row of either backend with something under it keeps
its glance on a small 💬 chip. An open glance's **⤢ Large** (its top right) shows that same glance as a sheet over the whole
Programs view, in large bright type with every message whole (the inline glance shows a few lines of each) and the tool call's
preview unclipped, opened at its newest end; it follows the glance's own 15-second reads (and keeps your place if you scrolled
up), reads nothing itself, and closes with **Close** at the bottom, ✕, Read conversation › or closing the glance. One two-tap button uses the same fold as the desktop ⊟, stepped
by tap count rather than read from what is open: **Collapse** closes every top-level
row (programs, freestanding trees, root rows' subagent lists; inner states kept) and folds the
home sections, keeping Running now open; **Show running** then opens only what is busy
or waiting, by the desktop's own per-program fold-to-active rule, applied to every program and
freestanding tree, with only the sections that draw that work left open. After the global ★ shows
starred sessions it reads **Collapse** (Show running when nothing starred is shown), so Show running is two taps away.
Program and session **⋯** menus share **⊞** expand-all and the existing scoped folds on both devices.
Session rows show a lit ★ in the margin; **Star / Unstar** and **Read ›** are touch-sized actions in **⋯**.
**★ Starred sessions** stays exposed globally and beside **◉** on every program root. It reads the
existing session stars (Conductors, workers, lead seats, helpers and native subagents), never
the program's own favorite star. Either ★ takes one tap: it closes everything in its scope that holds no starred
session and opens only the minimal paths to the starred ones (their siblings at those levels stay as closed rows or
quiet bars), the global one also folding every home section without one; it stays lit (solid gold) while the list still
shows exactly that, and any later fold or expand, Collapse / Show running or an auto opening unlights it. A program ★
with no starred session just closes its program, unlit. The global button works across programs and freestanding trees, unfolding their sections and reaching
older paged entries, including archived units not yet read in 📦 History; from any narrower Show filter it returns
to Show: every session and reveals the paths. Globally it also shows bookmarked program roots collapsed, even
without a starred member; per-program folds still select session stars only. Active-only uses its existing page-only overlay. Quiet bars never swallow a
revealed target. Native child lists use the existing paged discovery queue. This is a fold action,
not a favorites mode or another star store; ◉ and auto still use busy/waiting alone.
On a phone-sized frame (either dimension under 500 CSS px, the compact draft's breakpoint; an iPhone
upright or sideways, maximized or not) the pinned Manager family folds into **one thin line** above the
list, so the programs get the screen: *▸ 3 Managers: Manager-Session-230, Manager-Session-230-a, …*
(the count and the names as room allows), with **⛔** and an **N busy · N waiting** count for what it hides.
A tap shows the family under it (▾), another folds it again; folded is the default, and the choice is
kept on that device (`pane_sidebar_pinned_open`), independent of Collapse / Show running. An iPad-sized frame
and the desktop sidebar show the family in full as before, with no line.

**Reading other sessions (read-only).** **Read ›** on a Claude row in Programs (beside its ⧉; an
expanded native subagent has its own) and **Read conversation ›** inside an OpenCode row's 💬 glance
open that session in **Chat**, in the same conversation view as a Manager: Markdown turns in the
desktop colours, labelled with the session's role (*Conductor*, *Quick worker*, *Helper*, *Subagent* …;
a subagent's prompt reads *Prompt*), tool bars that open their stored input and output, thinking,
⤒ First and ↓ Latest. It gets its own chip at the start of the chip strip (role, name, ✕), and the
state line names it in full, e.g. *Read-only · Conductor: ⚡ Phone page round 2 · Working*. The text box stays
yours and writable: it keeps talking to your selected Manager, and the target chip at the right end of the draft
chips says so (*The text box under every view* below). The viewed sessions themselves never receive a Send,
Refine or Re-check, by design (they take their instructions through their sockets, and the host refuses a Send
to anything but a Manager). Your Manager stays selected underneath, its chip dashed, with its draft, Send receipts and Refine untouched;
tapping that chip or ✕ brings it back as it was, and another Manager chip selects that Manager.
Read › on a Manager that is not the selected one opens it as a viewed session too — never a selection; its chip is
the way to choose it. On the selected Manager it only closes an open viewer and comes back to that Manager as it was
left. A Claude session is read through `/api/claude/events` (checked by
its host execution, else by the transcript handle it was opened with) and its tools through
`/api/claude/tool-record`. An OpenCode session is read through `/api/opencode/events` by its `ses_` id,
and its tools through **`GET /api/opencode/tool-record?id=…&callRef=…&fileEpoch=…`**, which re-checks
the call's session, message and unique tool slot and returns the same text and byte counts the desktop
inspector shows, without touching the PC's held inspector. Both routes sit behind the same origin policy
as `/m` and the desktop `/oc/*` proxy. After a pane restart the same session is found again
(a Claude session by one scan of the session list, an OpenCode session by its id). Only the Programs
frame of the same page and origin can open a session. Not included: a session's other scopes,
following a subagent call to its child, a Context gauge for viewed sessions, and keeping the viewed
session across a page reload.

**View** is the View page (*View: NEXUS documents*, above) in a frame of its own, loaded on the
first tap and kept while you switch tabs (its document, scroll and choices stay); the frame is a
page container, not a sandbox. It follows ☀ at once, and reads nothing until you choose and nothing
while hidden; meanwhile the phone page polls only Send receipts, controls and the selected Manager's state (for
the text box under it), as for Programs. On a
390 or 375 px phone all five tabs, **View** included, are in view at once (**★ Starred** is a tab of its own, under
☆ Starred items above).

**Context** shows five sections, in this order. **Manager context**: one line each, the desktop's
context gauge, percent and `current / allowed` (e.g. `412K / 1M`) for every live Claude Manager and
the selected one (marked). Then Dan's subscription allotments, each window with its percent and when
it resets: **Claude Max** (weekly and Fable weekly windows, with Fable's share of the
weekly total) and **ChatGPT** (its windows and model availability, Astra). Each provider's block
carries its own banked resets at its bottom: Claude's are the active account's, followed by the
allotment reading's age and its **Refresh**; ChatGPT's belong to its viewed login. **Neon** shows, per
enrolled Neon account, its room left and whether that is a native last reading, a dated hand reading,
the pooled estimate (labelled as not cash and not one account's balance), historical or unknown, with
the reading's age, its reset and the next hourly native read; it is painted from the same cached
`GET /api/usage` reading and adds no request. An operator-declared attribution shows its label and
declaration time as declared, never native identity verification, and a historical or passed-reset
window keeps its last observed percentage, marked as such. The explicit native sign-in and record
commands (`agy acp --login`; `oc.sh subscriptions use neon:‹label› --mode record`) are shown for a
deliberate run outside the App. Last, **OpenCode
Managers**, each one's own measured context. Each
reading's `reset_credits` (Anthropic's limit resets from `/api/oauth/usage?cedar_ember=1`, sent with
Claude Code's CLI User-Agent, and GPT's `wham/rate-limit-reset-credits`) shows how many are available and one
line each, soonest first, with its expiry in the phone's local time to the minute (`Thu 10-22
15:24`) and a countdown (`in 21h 40m`); one expiring within 24 h turns red with *use it within
24 h or lose it*. A Claude grant also names what it clears (`clears weekly`), its count
when it holds several (`2× …`) and *held · not usable right now* when paused. A failed read says
so, with its reason (never zero): for Claude, only `no_grant` is a verified *none banked*; a
`surface` refusal or a missing block is *could not be read*. A stale reading's list is marked *as
of the last reading*, and a list from the provider's 1 h banked-reset cache names its own read age;
a 429 with no list yet is a quiet *not read yet* note with the provider's retry time, never a
verified zero. Claude's source is `BANKED_SOURCES` in `m.js`; GPT's viewed-account list is in
`chatgpt-accounts.js`. A Manager's figure is the desktop's own `contextReadout` (the last
completed model call, never a guess); the view reads it every 10 s from an exact-execution
`/api/claude/events` page that starts past the last row, so no rows travel, and the open
conversation's own pages keep the selected Manager's figure fresh. A newer unknown read keeps the
last measured figure, marked as such. Active-Claude allotments come from read-only **`GET /api/usage`**;
the GPT control reads **`GET /api/chatgpt/usage?credentialId=…`** for the viewed native login,
under the same origin policy as `/m`: each Claude login has one cached reading (the active label's
default view and its named view share it) beside independent GPT binding caches, refreshed single-flight
in the background (an ordinary poll after 2 minutes; an explicit **Refresh** after 30 seconds and only
outside a provider's retry time; never more often than every 30 seconds, failures included), so the
page never hammers the providers. Opening Context or toggling an account only reads that cache; it
never forces a provider read. The account hash is not sent. The footer
gives the reading's age, turning amber with the failure when it is over 5 minutes old or a refresh
failed; a provider's own stale snapshot says so, keeps its last windows and names the provider's
retry time rather than a red error.

Chat, the text box and Programs each have their own **maximize** icon (four outward corners).
The text box fills the visible phone screen with just its compact button row
below; the Manager chips, setup and chat stay hidden until you restore. Chat can independently
fill the screen, as can Programs (and View, by its own button); each covers the text box under it. The
text box's own maximize works from every view. The same icon (now four inward corners) returns to the normal
combined view. Nothing is remounted or cleared, and maximizing never opens the keyboard by
itself. The maximized text box follows the keyboard-visible viewport, keeping its buttons above
the iPhone keyboard. Beside it, on the right edge, is a thumb-wide margin with a grip line that is
not part of the editor: a tap there hides the keyboard, and a drag there scrolls the maximized
view, which has extra room below its buttons. That is the way out when something iOS floats over
the page covers the buttons, such as the iPad's bar for a minimized floating keyboard. Outside
maximize, a phone-sized layout (either **layout viewport** dimension below 500 CSS px, portrait or
landscape; no user-agent sniffing) keeps the box at **three scrolling lines**, however long the draft.
An iPad Mini or larger layout keeps growing with its text up to about a third of the screen as before.
The keyboard's smaller **visual viewport** does not decide this breakpoint. Maximize is still the way
to see more of a long draft; there is no text-length limit.

**Status never pops up.** Routine Refine and Send notes, a Manager switch, a caveat and the costly-thinking
reminder at xhigh or max go to **⋯ → Status messages**. The reminder stays with the completion,
Sending and failure notices. A user Cancel is neutral; a provider failure stays an error.
A failed composer snapshot also shows the existing inline **Copy diagnostics** panel above the box,
across pill changes, until storage recovers. Copy includes the bounded core trace's captured destination
identity, origin sizes by storage kind, and the failed key and error, never saved words or credentials.
It sends nothing and adds no persistence gate. There is one snapshot, not an index, version or mirror.
An origin that still refuses every write cannot promise reload recovery; the accepted lost-id duplicate
limitation is described under Send integrity.
The text box itself shows the Send. From the press until the Manager acknowledges it (or a
busy Manager's queued steer is in), light dashes march along the box's inner bottom edge; then the edge
is solid green for two seconds; then nothing (the host's answer that it was not delivered, or may not have
reached the Manager, stops them at once, with no green). It follows the Send's real receipt (a lost reply keeps it
on until the receipt is found), shows whichever draft is in the box (the chips' → and ✓ say which draft
went), and works with the keyboard up or down and maximized, moving nothing and never touching the
draft's colour ring or its refining pulse. An error (a refused, failed or uncertain Send, a
failed Refine or a refused RA&S) turns the **⋯** red, and **Status messages** inside it,
until you open that log, whatever notes follow; the mark covers nothing, maximized too, where ⋯ stays
beside the box. **⋯ → Status messages** opens every note from this page load, quiet ones included. The
log is page-local, not saved across a reload. Programs, View and Context behave the same way.
The unreadable phone Send and OpenCode Manager records under Refine setup / Last original keep their
disclosures and text boxes mounted while unchanged: opening, inner scroll and text selection survive
polling, even when another record is added or removed. **Copy summary** copies a few-KB investigation report:
the existing validator's verdict and field checks, identity/state/witness/receipt facts, and message lengths,
short UTF-8 fingerprints and original/submitted match flags, never the message text. Other bulk is named by
field, size and shape. Invalid JSON gets its error offset and a bounded structure-only excerpt with all
other characters masked. The full raw record stays behind a separate **local only** disclosure, not a Copy
choice. A settled, durable, acknowledged phone record whose draft handling is finished also offers **Dismiss**:
one deliberate confirmation deletes only those exact bytes. Its line (2026-12-03) reads, dimmed, as the old record of a
message already delivered, with its date, written by an earlier page version: history, not a failure (`oldRecordLine`);
any other set-aside record keeps the **Unreadable … set aside** wording. A changed, unresolved or unhandled record stays;
nothing is resent and no draft is deleted. Validation, holds and receipt matching are unchanged.
Setup, New Manager, Sub-session and model-sheet
status text also copies on a tap or through its adjacent **Copy** button. Credential fields and private
login-renewal forms do not opt into message copying. Native press-and-hold selection remains available.
These browser-only changes activate with a guarded pane-server restart after push, then a desktop and `/m` page reload.

**The text box under every view.** The one text box (the same box, drafts, chips and buttons) is the last block
of the page, under **Chat, Programs, ★, View and Context**, so you can talk about what is on screen without going
back to Chat. It always talks to the **selected Manager** (the lit chip in Chat): Send, Refine, RA&S, Interrupt and
Re-check act on it from every view, and outside Chat the page reads that Manager's state every 3 s
(`OBSERVE_AWAY_MS` in `m.js`) so Interrupt stays honest (Send re-reads it before it posts anyway). Outside Chat, and
in Chat while another session is viewed, a small **target chip** at the right end of the draft chips shows that
Manager as the strip does (gauge, bold Manager-Session index, name elided; `renderTarget`); a tap goes to Chat, and
in Chat brings that Manager's own conversation back. Chat itself looks and behaves as before. Switching views
lowers the keyboard (Wispr keeps listening). **With the keyboard up outside Chat ("the dock")** the keyboard shell
runs its same lifecycle (focus where the box is, measured contraction and dismissal, home, the draft end-pin), but
the page keeps its width and has no strip, and the view's panel exactly fills the screen above the text box at
home (`--m-composer-block`, published by the shell's `fit()`): the keyboard opening shrinks it from its bottom, so
the frame's top line stays put, and nothing ever scrolls a frame. The views row stays above, slid back into view
by a slide on the text box's rows as in Chat. **⌄** at the bottom of the box's reserved right column (the room it
always keeps for the strip; dock only) hides the keyboard, as the strip's tap does in Chat. A short View frame
(under 300 px) folds its header row away so the document keeps the room (`glimpse.css`), and
Programs hides its caption row. **⌨ Keyboard at the end** sits in the same spot while the keyboard is down, in
every view (not in the maximized text box, whose margin does that job): one tap puts the caret at the very end of
the active draft, scrolls the box to its end and raises the keyboard, keeping the end in view as it rises. The focus
happens synchronously inside the tap's own trusted pointerup as the finger lifts (and its click, if iOS sends one): WebKit raises the
keyboard only for a focus made while a tap is handled. The draft is never blurred (⌨'s press is cancelled, so the tap
cannot take its focus either), and the page switches to its keyboard-up layout only once the visual viewport has
shrunk below its height at the tap, never on a focus alone: on Dan's iPhone iOS re-sends a still-focused draft's focus
by itself just after the tap, and that focus used to hide ⌨ under the finger, so iOS sent no click and no keyboard came
(his capture, 2026-11-01). A tap that brings no keyboard leaves ⌨ in place. (Chrome on iOS shrinks `innerHeight` with
the keyboard, so the shell's usual comparison with `innerHeight` does not see it there; ⌨ measures against the height
at its own tap.) Once the box is home with the keyboard (⌨'s opening, or a tap's shell meeting home as the frame
resizes), it stays home through the keyboard's settling until his own press, wheel or touch: a scroll of the shell he did
not make (iOS's own, as Wispr's keyboard rises or grows) no longer leaves the box below the keyboard, so every later
resize brings it home, as the reply sheet follows the visual viewport (`homePin`). A finger tap in the box still places
the caret where it lands. **Keyboard-free dictation: 🎙** (2026-11-23). Since that day Wispr Flow's keyboard records
inside itself, so it hears nothing while it is hidden; 🎙 records through the page's own microphone instead, and the
keyboard can stay down the whole time. 🎙 is a big square beside the two rows above the box (the pills and Delete /
Restore, as tall as both). Tap it and talk while you read and scroll any view. **Since Leg 8 (2026-11-24) the big button
starts, pauses and resumes:** recording it shows **⏸** (a tap sends the chunk so far and pauses, the microphone held),
paused **▶** with **PAUSED** under it on dark red (a tap resumes: the recording is still open, so it never looks stopped);
it has no press and hold (a long press is a tap). **One button beside the box, by the
state** (Leg 4), as wide as 🎙 in the box's reserved column: ⌨ with nothing recording; **⏎** while recording (**each tap
sends a chunk**, all since the last one, and keeps recording; the time since the last chunk shows under it); **📤** while
paused (its caption says *hold: finish*): a tap is **Finish and send** (the last chunk goes in like the others, then Send, once every chunk is in and
refined); **press and hold** it for **Finish and send**, **Finish** (nothing sent: the only stop without a Send) or
**Cancel** (still paused); the hold's own lift never chooses an item. **While a Send waits** (🎙's last chunks, then the
final structure pass, or Send pressed while a pass runs), **✕ Cancel send** takes that place beside the box: nothing is
sent, the draft stays, the chunks still land and the pass still lands (`opcStructure.gate`; a press in its first half
second is ignored). Chunks are transcribed side by side
but reach the draft **strictly in the order recorded, one at a time** (`deliverDictated` in `m.js`): at the very end of
the draft the recording began on, after a blank line (none in an empty draft), then straight on to the ordinary Refine
as a highlighted passage, the chunks above it its context, so its headings continue theirs; the next chunk waits until
that Refine is through. **The wait after 📤 is per pill, not per draft.** ＋ may open the next turn's pill and 🎙 may start it at
once while the sent turn still finishes: each pill owns its drain (its chunk list, its cancel), its
remaining chunks land and refine into it, its final pass runs and it sends exactly once. The pill a
recording began on is not swept while its words are in flight, **✕ Cancel send** follows the pill on screen
(tap back on a busy pill to cancel that turn), several turns may wait at once, and a Send that finds
another Send on its way waits for it and then goes. A chunk is stamped, at its cut, with the pill shown in
the box in front; ＋, a pill tap, a delete or Restore while recording cuts first, so what was said before
lands in the pill it was said into and the same recording goes on into the new pill. The old store's
per-draft follow marker is gone: the box, the pill and the one recorder cannot disagree about where the next
words go. The phone's controlled checks: `tests/dictation.test.cjs`,
`tests/structure-pass.test.cjs`, `--suite phone-dictation-taps` and `--suite phone-pills`.

**The Manager at the 📤 tap stays the destination.** Finish and send captures the selected composer
Manager synchronously, before the remaining chunks drain. Later chunk Refines, the final structure pass
and the ordinary bound Send use that same Manager even while another conversation or Manager is on screen;
returning before completion is fine too. The native journal witness names that destination, not the later
selection, so new bound records remain valid after reload. Older mismatched records already set aside stay
set aside: no replay, resend or new hold. The unapplied-chunk downgrade to a plain Finish is unchanged.

**Finish-and-send diagnostics:** the last 200 stage events are kept in this page's memory from load: recording and draft
identity, selected Manager, chunk Refine outcomes, the finish choice, and whether the ordinary Send returned a stop or
handed delivery to its receipt. No audio, dictated words or provider keys are recorded, and no dispatch behavior changes.
After a missing automatic Send, before reloading, open **⋯ → Strip diagnostics** once. A tall selectable snapshot opens;
tap its **Copy** button and wait for **Copied N KB** (or use the visible manual-copy fallback). The default aims below
8 KiB: the complete retained Finish trace is packed losslessly with changed-column masks, one ISO base clock plus
millisecond offsets, a string table and outcome runs. No retained stage, identity, outcome or timestamp is dropped.
Interaction and geometry detail is explicitly left for **Full log (larger)**, never the default. The previous 30 KiB
ceiling remains for unusually diverse traces; an unexpectedly oversized trace
is offered there rather than silently truncated. The snapshot stays still through polling. Copy starts inside its own
tap and never pastes or sends anything into the message draft. Keep the approximate time and **Status messages** too. A completed final structure pass
alone does not prove Send ran: an unapplied chunk Refine deliberately takes a plain Finish, which still structures the draft.

**🧱 The background structure pass** (Leg 5, 2026-11-24, `static/structure-pass.js`, `m.js`
`phoneStructure`): about 9 s after a chunk lands, with no chunk, Refine or Send running on that draft (a recording is
none of these: passes run while 🎙 keeps recording) and at least 250 new characters since the last pass (10 passes a
draft at most, one at a time, never restarted; a draft cleared or replaced by hand counts afresh), one call reviews the
whole draft and answers a JSON list of anchored edits (headings, paragraph merges and breaks, formatting, emoji, a
short term fix). Each is applied only where its passage is still found exactly once (at least 4 words, heading words
included), and a structure edit (heading, paragraph, formatting, emoji) only if a word check in code finds his words
unchanged (heading and emoji-only lines, line breaks, list and Markdown marks, punctuation and case aside). Since Leg 11
a passage that clearly never got refined (an AP-ID spelled out, a symbol name spoken, one big paragraph, obvious tics:
typed, or put in by Wispr) may be refined whole as normal mode would, op `refine`. A `fix` (a term in refined text) and a
`refine` may change his words: anchored like every edit, not word-checked (Leg 16, Dan's ruling [ap:VUAH3Z]) and with
no cap on length or count (Leg 17, [ap:JBTWWI]), their guard the prompt's rules, as for the chunk Refine; one pass may
make structure edits and word edits side by side. A spelled AP-ID or a spoken symbol name goes as a `refine` of its
sentence even in otherwise clean text (`[ap:KMRAB9]` for *Anchor Point Kilo Mike Romeo
Alpha Bravo Nine*); a pass that comes back while a chunk is on its way waits for that
chunk's Refine, so neither parks the other. Words become text only at a tap, so a long untapped stretch is structured
only once it is tapped in (Leg 7). Every 🎙 finish runs one final pass over the whole draft, whatever its length (only an
empty draft, or one a pass has just left unchanged, needs none), so after a plain Finish a plain Send needs nothing more;
Finish and send, or Send pressed meanwhile, waits for it ("Structuring the draft … ~N s", **Send now**, ✕ Cancel send). A pass that changed the draft flashes the box violet and
leaves "🧱 what changed · ↶" above it, the headings it wrote named ("🧱 2 headings (Caching, The keyboard)", three at most,
then "+N more"; ↶: the text from before the pass, chunks added since kept). Its prompt is the
normal Refine's system prompt (a saved override too), the conversation, then the fixed `REFINE_STRUCTURE_*` of
`refine-defaults.js`, so its prefix is cached as Refine's is; the standard Refine request is unchanged
(`tests/structure-pass.test.cjs`, a golden recorded from main). Browser-only: guarded pane-server restart, then a `/m` reload. On the desktop (Leg 10)
the main box gets the same pass about 9 s after a region Refine (a selection or After ---) that applied, never after a
whole-box Refine; Send, its keys and RA&S's Send wait for a running pass in the bar under the box (Send now, ✕ Cancel
send), which then shows what changed with ↶ (`app.js` `desktopStructure`, `tests/desktop-structure.test.cjs`; a desktop
reload). Core-backed Reply, shared note and Boom boxes instead run structure at explicit Finish on that pill's work
list, with no idle pass. **The background pass on the phone core** (2026-12-13, Dan's ruling): the `/m` main box, whose
adapter registers `backgroundStructure: true` (`m.js` `registerPhoneComposers`), queues one structure pass on its
pill's own work list the moment every chunk that landed since the last pass has drained (no chunk cut, transcribing or
cleaning; words still being spoken are not a chunk), with no timer and no delay (`composer-core.js` `pump`). A chunk
cut or heard meanwhile waits behind it and lands, taking its Refine base, only after the pass has applied; a Send,
RA&S or Finish waits for the pass the same way, and Finish still runs its own final pass after it. A pass runs again
only after a new chunk lands and drains; a typed edit during it keeps the words and drops the pass, as for every
structure result. A pass that finds nothing stays quiet (no notice), and its trace row reads `background-structure`.
Notes use their own
Refine context (the item, conversation after it and NOTE MODE; a View note's text alone).
Save waits behind already queued work in that same list; Close only cuts and cleans, never starts an idle pass. The button is
the recording's only sign: red with the time since the last chunk and a small count of chunks on their way, amber (…)
while a finish waits, ↻ when a chunk did not come back after three tries (it is kept and the later ones wait: tap to
send it again, press and hold to discard it). The microphone is opened by the first tap and held for the page session,
so iOS does not announce every recording; it is released when the page is hidden (a recording then finishes, its last
chunk still going), when another text box takes the focus (Wispr may want it there), or after an idle hour
(`tests/phone-no-microphone.test.cjs`). **A held stream can die under it** (Leg 11: after Wispr's keyboard used the
microphone, 218 s of exact digital zeros were recorded, transcribed as nothing, and nothing said so). A stream is dead
when its track says so (muted: iOS gave the microphone to another app; or ended) or after **2 s of exact zeros**, never a
low level: Dan's real recordings never held more than 45 ms of exact zeros (at a fresh stream's very start), and his
quiet thinking time carries thousands of non-zero samples every quarter second. Only a dead stream is replaced, never a
healthy one (iOS mutes or ends a live track when the page asks for the microphone again, WebKit bugs 179363 and 264288):
while recording at once, by a new stream into the same capture node (the recording goes on, and the status line asks to
say the last few seconds again), otherwise inside the next tap; dead again before any sound, or refused, the recording
stops with **"🎙 isn't hearing you: tap 🎙 to reconnect"**, the button outlined red until that tap. A chunk whose words
come back empty says so ("No speech heard in that 3:38 chunk … its recording is kept on the pane server as …"); none is
dropped silently. Each chunk lands at the end of the box as it stands, whatever was typed or put in by Wispr meanwhile
(`tests/phone-dictation-landing.test.cjs`); with the keyboard up the chunk is not left selected during its Refine, so a
key or Wispr's words never replace it. The screen stays awake while it records; with no sound at all it records nothing
and says so. Each chunk's note in Status messages gives its round trip and ElevenLabs' share, and how many of its
words ElevenLabs doubted. **The recogniser's own doubt goes to Refine** (2026-11-25): Scribe scores every word it
writes (`logprob`, 0 = certain); a word below **−0.3** (its own score or that of the space before it; merged with a
doubted neighbour) comes back beside the text as `doubted` (`dictation.py` `doubted_spans`, at most 60 a chunk), and
that chunk's Refine gets a read-only block after the chat history naming each one, marked ⟦…⟧ among its neighbours, as
a likely mis-transcription to change readily where the context points elsewhere (`m.js` `doubtedWords`,
`refine-defaults.js` `REFINE_DOUBTED_WORDS_PREAMBLE`). The chunk lands in the box unmarked, and any mark the model echoes
is taken out of its result. A reply without the field (an older server), spans that no longer match the chunk, or
none below the line: the request is exactly the one without. The line is `doubt_logprob` in `dictation.json` (`null`
reports none), chosen on 16 of Dan's recordings: 1.7% of words, about 2.4 a minute of speech ("Boone" for boom −1.02,
"DeepSeek" −1.01). A sound-alike written confidently as real words ("open code", −0.08) scores high and is not caught.
Code: `static/dictation.js` (`opcDictation.create`: getUserMedia, an AudioContext started inside the tap,
`static/dictation-worklet.js` bringing it to 16 kHz mono 16-bit PCM off the main thread, paused between recordings, one
WAV per chunk) and
`POST /api/dictation` (`Handler._dictation_route`, `dictation.py` `transcribe`): ElevenLabs Scribe (`scribe_v3`,
`no_verbatim`, raw PCM, word timestamps) with the key in WSL `~/.config/opencode-companion/dictation.json` (mode 600; never in the
browser, a reply or a log); every recording is kept first under `~/.local/state/opencode-companion/dictation/` with
its outcome (the newest 40), so a failed transcription loses nothing. Each chunk also carries the recorder's own trace
(`X-Dictation-Trace`: the draft it goes to, the box's draft, the state, the queue and the trace rows since the last
chunk; ids and phases, no words; on the shared composer each finished chunk Refine, Refine or structure pass also
records `outcome` `[kind, changed | unchanged | dropped | failed, passage length, answer length]`), kept in that outcome
file as `pageTrace`, so where a chunk went, why, and what its Refine did is read on
the server, never asked of Dan (Leg 3, 2026-12-03). What it lacks against Wispr: Wispr's own
corrections, dictionary and styles (Refine does the cleanup), and the words arrive after the stop, not as you talk
(about a second for a minute of speech). Activation: the guarded pane restart (the route), then a `/m` reload. Wispr's
own keyboard still works as before with the keyboard up. The real-phone check for ⌨: `/m?thumbdebug=1`, the box in
View (tap, keyboard up, ⌄, keyboard down, ⌨, keyboard up with the caret at the end), then ⋯ → Copy strip diagnostics.

The combined view has the same way out over the whole screen. A fresh draft tap starts the keyboard
shell without moving the text under that tap; while the keyboard is up, the page stops scrolling as a document: it becomes a frame over exactly the
visible screen that scrolls inside (the views, the chat one screen tall, the text box and its
buttons, the setup below and some extra room), and a thumb-wide strip runs down its right edge; the
content narrows so the strip covers nothing. The frame moves nothing under the finger of the tap
that opens it, whenever iOS places that tap's caret (after the focus event, at the finger's point
in the layout as it is then): the text box's text keeps its width, because outside the frame the
box's right padding already holds the room the strip takes (the cost: the text wraps a strip's
width, about 42 px, short of the box's right edge even with the keyboard down), and the box stays
exactly where it was on the screen. Once the keyboard resizes the frame, the text box and its
buttons go to the bottom of the screen and stay there as the keyboard settles or the box grows.
Once a contracted visual viewport returns to the full window height, the shell and strip end—even
if iOS still reports the draft as active, or emits a late draft-focus notification during a control tap.
Only a fresh press in the draft or a measured keyboard reopening starts that dismissed shell again.
Focus before the keyboard's first resize still keeps the caret-placing tap steady; no timer, guessed
keyboard height, forced blur or focus is used. With no keyboard, controls keep their native focus default
rather than preserving a stale draft focus. The draft's own inner scroll is kept separately: if its end was visible before focus (within one
CSS pixel of the bottom), viewport/box resize and the shell's existing layout fits keep that end
in view, in normal and maximized composers. Focus itself never re-scrolls the text under the tap,
and nothing changes the caret, raises the keyboard or retries on a timer. A draft already scrolled
up stays alone; scrolling it yourself, navigating with keys, a second tap, selecting a range, typing
earlier in the text or blurring releases the end pin. A tall/maximized editor also leaves a tap's
caret before nonblank trailing text to the browser's own scrolling rather than pinning it off screen.
Real iOS keyboard behavior still needs an iPhone try; if it jumps,
send the Strip diagnostics below rather than adding timing-based scroll corrections.
Through all of it the line at the top of what you see of the conversation stays the top line, as
the keyboard comes and as it goes, many turns up included, the same line every time whether or not
you touched the conversation in between: the narrower page rewraps every message taller and no scroll
anchoring makes up for it (Safari before 27 has none, and none acted on an iPhone with iOS 27), so at
every opening and every closing the page takes that line afresh and puts it back after each change
that follows (the shell's own, each keyboard resize or pan, iOS scrolling the page back as the
keyboard leaves). It measures the screen as `visualViewport.pageTop` less `window.scrollY`, right
both where positions count from the visible screen (iOS WebKit) and where they count from the
page's layout (Chrome). Your own touch, press or wheel lets the line go, and a conversation
following its newest message keeps following.
**The page's own width changing keeps that line too** (a rotation, an iPad's window split or resized):
the rows rewrap unannounced and, going wider, the browser clamps `scrollTop`, whose scroll event at the
very end used to read as Following. So the line at the top is remembered as the conversation scrolls, and
the change makes it the held line above, put back before paint and again after every later resize, with no
timer and no orientation event (`widthChanged` in `wireThumbStrip`). The trigger is
`document.documentElement.clientWidth` alone: never a height, which the keyboard changes, and never the
conversation's own width, which the shell narrows while holding its own line; a change that moved nothing
finds the line where it is and writes nothing. The top line rather than the desktop's middle, because it
is the line every other phone hold keeps and going there and back returns to it exactly; going to
landscape, what sat lower on the screen goes below the fold, one short scroll away. Not while your own
scroll moves, nor within half a second of it (`WIDTH_STILL_MS`, wider than `STILL_MS` because a rotation
can stall the page while iOS's fling goes on): nothing is written then, and the next rotation holds what
you read since. Turned while Programs, ★, Context or View shows, or under the maximized text box, the line
is put back as Chat returns. The restore is neither Dan's scroll to Following nor to paging. Desktop engines
resize and do not rotate, so a real device still has to show a real rotation; `/m?thumbdebug=1` logs each
hold as `width-hold`. A
finger on one of the text box's buttons (Refine…, ⋯ and their menus' items, Send, maximize) or the
top view buttons (Chat, Programs, ★, Context, View), the **Rounds** pill or its 📝 notes badge holds the
frame still until that tap is done: the keyboard resizing or the box losing
focus waits until the click has landed (heard before any control's own handler, so ☆ and ● count too), or for the
action row until the lift it acts on, or the touch was cancelled, moved off beyond a tap's slop, or the next touch
landed elsewhere, so a tap on Refine with the keyboard up lands on Refine. Whatever ends the tap ends the hold: a press
whose click never comes no longer leaves the frame standing at the keyboard's height over a blank band after the
keyboard has gone, and a blur during the press ends the shell as the press ends, even while iOS still reports the box
active. With the top views revealed by
a lower-row slide, this also holds that revealed button through blur until its ordinary click lands.
The shared lifecycle handles both hide-with-focus-retained and the captured blur-with-stale-active-draft
followed by late focus: a control tap cannot resurrect the dismissed shell and move the views off screen.
That captured late focus is replayed in desktop checks, not reproduced by a real iPhone keyboard;
the original first Programs tap after Wispr still needs its phone recheck/capture below.
Sliding a thumb on the lower button row still reveals the top row without pressing a button: it scrolls
the shell with the keyboard up, the ordinary document after dismissal. The action row itself
(Refine…, ⋯, Send) acts when a touch that went down on a button **lifts** within 12 px of
where it went down, not on the click iOS sends afterwards: between the
two, focus moves (Send leaves the box) and the frame and its strip can come or go, shifting the row
before iOS hit-tests the click, which then landed elsewhere or nowhere. The 12 px allow for the page's pan: when
the keyboard goes during the touch, iOS resets the pan (the page's scroll and the visual viewport's offset fall back
to 0) and a lift read across that can report a point moved by it although the finger stayed; the measured change is
undone, so Dan's RA&S tap right after a dictation, with the keyboard going under the finger and no click from iOS,
opens its choices, and the screen is the whole page again at once. (On Chrome for iOS a tap on the row lets the
keyboard go, as it always has there: the page's keyboard test compares with `innerHeight`, which Chrome on iOS shrinks
with the keyboard.) That later click, wherever it
lands, is swallowed once (the next touch, or a second, clears it); a mouse, the keyboard and
VoiceOver keep the ordinary click, and the touch guard that keeps the box's selection is unchanged. A drag on
the strip is one continuous scroll through the whole view: toward the top it brings the chat up to
fill the screen, then scrolls the conversation's history up to its oldest loaded message, then
shows the rows above; toward the bottom the same in reverse, back to the newest message and the
text box and its buttons. A flick glides on, and one toward the bottom comes to rest with the
buttons in view. While the strip moves the conversation only its very end counts as following, so
a poll never pulls a drag back. One grip line, centred, never moves, and nothing a drag scrolls can
move the strip: under the iOS keyboard a scrolling document shifts the viewport, which is what made
a strip fixed to the screen shake. Touching the conversation or the rest of the view still scrolls
it directly. A tap on the strip hides the keyboard; the strip and the frame go with it and the page
is an ordinary document again. Pressing the strip never moves the cursor or the selection. The maximized text box keeps its own margin instead, and maximized chat or Programs
has no strip (the keyboard is down there).

**Strip diagnostics**, for a strip that misbehaves on a real phone: ⋯ → **Strip diagnostics** starts
recording and opens a snapshot on the first tap (or start recording with `/m?thumbdebug=1`); use the strip, then reopen
the snapshot and tap its **Copy** button. **Copying…**, **Copied N KB**, or a manual-copy fallback appears in that box.
The bounded default leads with the retained Finish trace, then recent interaction summaries. The explicit
**Full log (larger)** choice retains **Format 2**, which keeps interaction milestones
since recording began (focus/blur, input type and length, touch/pointer/mouse/click targets and hit-tests,
press hold/release, requested/shown view, and the shell's own scroll writes); continuous viewport/scroller
and frame samples keep the last 10 seconds. Every row keeps the original scroller/caret/viewport columns,
then JSON with the actual views and Programs button boxes, active element, selected view, draft length
and shell ownership (including saved document scroll, held press with its control and how long it has been held, and
measured keyboard dismissal), and `frame`: the frame's height as last applied and the log ms it was set. A press shows
as `press-start` (its control, pointer type, whether the action row's lift owns it), `viewport-held` for each screen
change it held back, `action-lift` / `action-lift-declined` or `press-lift` (waiting for its click), and
`press-release:‹what ended it›` (after how long, whether a blur was applied); a press with no release row never ended,
and every later row's `press` and `frame` say so. Capture/bubble rows distinguish
what arrived from what app handlers did. A row on a draft-strip pill names it (`pill`: `draft` or `reply`, `pick` or `delete`),
`contextmenu` is recorded too, and the strip's chip menu adds `chip-menu-open` (its box, items, whether its first item is on screen and
can be hit) and `chip-menu-closed`, so a hold that seems to do nothing says whether no menu opened or one opened out of sight.
No dictated text, input data or clipboard content is recorded.
The tall diagnostics dialog is independent of the refreshing message lines; its text and selection stay until you close
or explicitly reopen it. Neither opening nor copying writes into the message draft or sends anything.
For the first Programs tap after Wispr Flow, reload `/m?thumbdebug=1`, dictate into the focused box,
use Wispr's checkmark, hide the keyboard, tap Programs once without a slide or second attempt, and copy
immediately (return to Chat only if needed). A separate fresh reload and capture immediately after hiding,
**before** any Programs tap, records the already-visible row without changing that tap's preconditions.

Dictate/type in the box, then use the button row, **Refine… · ⋯ · Send**, with the text
box's maximize icon after it. Send is last, and the small ⋯ keeps it away from Refine…. **Refine…** opens its six
choices above the row, over the text box: **Refine** | **Refine, then Send** · **After ---** | **After ---, then Send** ·
**Structure pass** | **Structure pass, then Send** (each action alone on the left, then Send on the right, as RA&S was). Each
button is its label's width plus an equal share of the rest, so every label stays whole on
an iPhone with the keyboard up. ⋯ opens a
small menu above the row with the rarely used actions, **Paste**, **What Refine sends**, **Re-check
settings**, **Teams message break**, **Strip diagnostics** and **Status messages**. It closes on a choice or a tap elsewhere.
**Interrupt** is first in that menu for emergencies.

- **Paste** (in ⋯) reads the clipboard directly from your tap and selects exactly the pasted passage for
  Refine, without opening the keyboard. At a cursor it pastes there. When text is selected (the
  passage you just pasted or refined), it never replaces it: the new passage goes right after it
  as its own paragraph, so a paste → Refine → paste the next thought → Refine loop keeps
  every refined passage. Safari may show its own small Paste bubble; the page adds no
  confirmation. A denied clipboard read leaves the text intact and you can still use the
  iPhone's native Paste menu, which also auto-selects the passage (and, being a normal paste,
  replaces a selection).
- **Refine** cleans the selected passage, or the whole box when nothing is selected, using that
  Manager's own whole main prose conversation by default, and the shared browser Refine engine.
  It uses the default prompts, or imported
  prompt-part overrides with the PC's placeholder fallback rule; there is no phone prompt editor.
  **Pasting automatically selects exactly the newly pasted text**, including multiline text or a
  replacement, so the next Refine acts only on it. The surrounding unsent draft is read-only
  `<draft-before>` / `<draft-after>` context, and only the selection is replaced. With no edits while Refine runs, if the replacement
  reaches the end (the whole box or a selected tail), the caret lands at the end and the box scrolls
  to its bottom, with no selection or green ring and without opening the keyboard. Only a selection
  in the middle stays selected and gets the green Refine ring; tapping Refine again or Send clears
  that ring. The maximized phone box follows the same rule. An edited plain Refine instead keeps the current caret and
  scroll through the exact-span replacement described under *Several drafts*.
  **Last original** holds the full untrimmed original as read-only text for recovery; its **Copy** copies all of it.
  With drafts it is the draft in the box's own text before its last applied Refine (that draft's menu also offers
  Undo Refine); a Send no longer overwrites it.
  A failed context read is shown; tap Refine again to retry, never silently run without it.
  A host Refine re-checks that read's frozen pin (`leafRef`, `fileEpoch`, `contextIdentity` on
  `GET /api/claude/events`, never `leafUuid`) through the same `validateSnapshot` the desktop uses, on the phone's own
  transport and with its existing budgets, before the provider and again before apply. A replaced
  generation or target, a rewritten earlier message, or a pin read that cannot finish keeps the text
  and, for RA&S, sends nothing. A live turn moving on still applies. The session-start boxes do the
  same re-check (`phoneRefineAdded`: ↳'s reason and ＋'s paragraphs), and their RA&S starts a session
  only when that Refine applied. An edited draft whose second pin read cannot finish still parks the
  finished result; an unedited one does not.
  The same button turns amber **Cancel** while running; no phone inference deadline or message-length cap.
  Completed at xhigh or max, it adds the red thinking reminder under its status line (see *Thinking levels*).
  Incomplete/failed/cancelled output does not replace text. An edited plain Refine uses the exact-span rule above.
- **After ---** refines only the text after the last line that is just `---` or three dots (`...`,
  or `…` if your iPhone converts them). A break inside a code fence does not count. It sends
  everything above it as `<draft-before>` context exactly as a selection would; only that block is
  replaced, surrounding blank lines kept. Like a selected tail, it leaves an unhighlighted caret
  at the actual box's end (past any preserved trailing blank space) and scrolls there, keyboard down
  unless already open. With no break it is Refine on the whole box. A selection still wins, the way
  to clean a block in the middle and keep that replacement selected.
  While the box holds a selection After --- is dimmed (a tap would refine the selection, as Refine
  does); it is never truly disabled, so it can't get stuck. It turns into **Cancel** while its
  Refine runs, and either button cancels.
- **Send** needs no Refine key. A native Claude sleeping Manager reconnects on this deliberate
  press; a busy Claude Manager receives a host steer. OpenCode Managers use direct native steer,
  without a reconnect or watcher. Both paths journal once and query exact receipts on reply loss.
  Settings-unverified is a note, not a Send blocker. The phone saves and reads back its exact
  UUID/original/submitted/identity journal before one POST. A lost reply queries that receipt
  only, never resends. Only an exact ACK (or durable queued steer) clears unchanged text for
  the same Manager; exact delivered text restored after a reload can clear too. The button stays
  disabled from the press until that Send is settled (its exact ACK, a busy Manager's steer
  delivered, a refusal, or a failure before the POST), so a second tap can never send it twice; a
  reload restores a genuinely unresolved hold from the journal. If the ACK lands but this phone
   cannot clear the draft locally, the message is shown delivered, to which Manager, with the reason
   it could not be cleared — never as retained text; the failure stays inline above the box, and a
   later Send of exactly those unchanged words asks once, plainly (already delivered, when and to
   which Manager): only an explicit Yes re-sends, as a new message; No, or dismissing the question,
   sends nothing. The clear is retried on the next successful draft save or reload; edited words or
   another draft send normally with no question. An ACK whose local receipt save fails is likewise
   shown delivered with that save failure, never uncertain, and its UUID keeps being queried. A proven local pre-transport failure
  records **not sent** with its reason, preserves the current draft and exact original, and restores
  no hold. While held, **Release held Send…** is immediately available as a thumb-sized button just
  below the action row. It opens the exact identity/reason and explains the consequence, then offers
  **I checked — release it** after you look at the conversation. This records only your local
disposition, preserving the original and receipts without cancelling host work or making a POST; any
OpenCode Send/RA&S in-flight hold for that operation ends immediately, even if its HTTP reply still
waits. A later Send keeps its own hold when the released request finishes. Another tab's native
same-UUID release also survives late evidence without clearing the released draft. A later press
of Send is a genuinely new message; only exactly delivered words this phone could not clear ask
first. Unreadable journal records are shown as
  copyable raw text and set aside without holding Send.
- **RA&S** (Refine or After ---, then Send) is for when you will send as soon as Refine returns: tap it,
  pick one of its two choices in the small menu that opens above the row (like ⋯'s; a tap elsewhere
  or RA&S again closes it), and walk away. **Refine, then Send** refines what Refine would (the
  selection, else the whole box); **After ---, then Send** refines what After --- would (the
  selection; else the text after the last `---`, `...` or `…` line; else the whole box). Either runs at once and,
  only once that Refine has applied its result, sends the whole box exactly as Send
  does (the same journal, receipts, reconnect and steer, to the same Manager). Nothing else asks you
  anything. Refine's own checks are the only stops: a failed or cancelled Refine, another chip, or
  the text edited meanwhile (Wispr typing included) sends nothing and keeps the text, and the
  status line says *Refine & Send stopped · … Nothing sent.*, kept on screen as an error until you
  are back (your own cancel is a plain note). Send's own refusals still apply after the Refine (an
  OpenCode Manager's changed creation/directory witness, a Manager not ready). While its Refine runs
  the button reads **Cancel**, and any Refine button cancels it (a tap on RA&S while any Refine runs
  cancels it and opens no menu). It shares Send's hold: dimmed while a Send is unresolved (a choice
  in a menu opened earlier then runs nothing), so it never pays for a Refine whose Send would be refused. A session opened
  read-only from Programs meanwhile does not stop it. While it runs the page holds a **Screen Wake
  Lock** where the browser offers one (iOS 18.4 and later in a browser tab, not a Home Screen app),
  so the phone does not auto-lock before the Send; the outcome releases it. Refine's provider call
  runs in this page, so locking the phone yourself or leaving Chrome can still cut it off: nothing
  is sent then until the page runs again, and a call cut off mid-stream fails (nothing sent, text
  kept). One pane-activity lease covers both steps.
- **⋯ → What Refine sends** is the desktop's Refine-context View on a full-screen sheet. It reads
  this Manager's conversation context as Refine does (the same whole/budgeted choice and checks) and opens
  scrolled to the bottom. **Context** shows the chat history, then the unselected draft before
  and after the selection, each in its own pane; an empty side is one line. **Full prompt** shows
  the system prompt and user message exactly as Refine would send them, built by the same
  function as the real request. The keyboard closes while you read, and **Close** (or Escape)
  returns to the same draft and selection. It sends nothing and needs no key. A failed context
  read is shown, with no prompt, since Refine would not run.
- **⋯ → Re-check settings** makes one read-only `get_settings` request, even while busy or held on
  settings, to show the applied model/thinking and clear a matching stale host hold. It sets
  nothing. The status says Send is open, still held (the host's reason), or did not verify.
- **⋯ → Interrupt** requests interruption only of the selected Manager. OpenCode uses one
  persisted native interrupt intent, with no confirmation or idle-only gate; acceptance is not proof
  of cleanup, and a lost reply never repeats it. Native Claude stops its current turn through the host's native
  interrupt, with no confirmation. It is enabled while the page says Working and says *Nothing to
  interrupt: the Manager is idle* otherwise; a fresh state read checks again before the request.
  The draft and selection stay intact, so Send can immediately explain what happened. The status
  gives the interruption time or the host's failure; an uncertain reply is checked by its saved
  control request ID, never repeated (also after reload). Its journal slot is separate from settings
  controls, so an uncertain setter does not hold the emergency action. No session is closed or
  restarted, and background tasks are not stopped. Desktop has **■ Interrupt** in its own ⋯ under the
  box; its existing confirmation is unchanged. Non-Manager OpenCode sessions
  remain read-only; the finite Manager control route is not an abort proxy for arbitrary sessions.

A phone Send appears in the PC's existing polled conversation about a second later while that
view is visible; drafts and keys do not sync between devices. The phone's draft, selection,
last original, per-message journals and glare choice use only **`pane_m_v1:*`** keys, separate from the PC
pane even when `/m` is opened on the same PC origin. Refine's **`refine_*`** settings are
deliberately compatible. The reused Programs sidebar shares only its local display preferences
(`pane_lineage_open` / `pane_sidebar_sections`) with that browser's desktop sidebar; its pinned-family
fold (`pane_sidebar_pinned_open`) is the phone's own.
Browser/profile/origin-local storage is not a server backup. A failed composer snapshot keeps
words and Undo on the page and reports the failure in the open composer, including inside
the ↳ and ＋ forms; typing, Refine and Send stay usable.
If every later write fails through acknowledged delivery, reload can restore older words without
their send id, and a later explicit Send can duplicate them. No persistence gate or alternate store
closes that accepted limitation.

**Refine's key and model on the phone:** enter the provider, model and, for a router, the key in **Refine setup**; fields
    save when changed (there is no settings import, since 2026-11-26). With no saved choice the default is Anthropic `claude-opus-5-5`, medium
    thinking, model-default output allowance — the same shared default as the desktop, and Claude needs no key on either device. A rejected
    router key can be replaced there without clearing other settings. Reading and Send already work before any of this.

To switch off, use **Turn guarded remote access OFF** and the exact Serve-off command above.
The remote switch covers the guarded APIs, not generic static files; it is not an all-path firewall.
Live iPhone, Tailscale and paid-provider acceptance remain Dan's post-activation try.

Documentation lives in Workflowy (🐫 CodeNomad DEPLOYMENT AND USAGE INSTRUCTIONS Dock).

## Checks

Refresh observation checks are the `refresh_activity` selections in `test_glimpse_client.py`
and `test_glimpse_routes.py`, plus `glimpse-view.test.cjs` and the existing `glimpse-view`,
`desktop-view` and `phone-manager` browser suites. They use held inert initialization/render
responses, controlled clocks and isolated peers; local Chrome phone widths are not physical
iPhone/WebKit or production-latency acceptance. NEXUS producer/broker checks live in
`tests/test_refresh_activity.py` and `tests/test_broker_refresh_activity.py` in that repository.

The shared composer's pure reducer is `static/composer-core.js`. Its targeted Node checks are
`composer-core.test.cjs` (ordering, ownership, real passage/structure application, snapshots and the bin)
and `composer-walkthroughs.test.cjs` (the twelve accepted tap sequences). These checks use inert IO;
they do not establish either transport adapter's at-most-once delivery or physical iPhone behavior.
`composer-shell.test.cjs` checks the one-snapshot shell, tab ownership and acknowledgement boundary.
`composer-note.test.cjs` checks the note ports on that same core and shell: empty Save, a whole-string
writer with one Undo, Cancel, changed-word drops and through-Save. An ordinary note writer keeps
its shown pill frozen; dictated cuts queue behind it, while typing uses the existing frozen-pill
status and Cancel. Through closes at admission; reopening takes a fresh pill. This is port proof,
not certification of the note window's surface binding.
Confirmed note Delete uses the same Send with `empty: true`: once its preceding jobs finish and
the page Send slot is free, the core puts the pre-delete words in its one Undo and submits empty
text. Refusal or uncertainty keeps that Undo and the retained id; acknowledgement removes only
that pill. `composer-note-delete.test.cjs` covers this contract, including reload and explicit retry.
`dictation-engine.test.cjs` checks the extracted `opcDictation.engine`, including the shell's real
audio-to-work-list path. The existing recorder view delegates to that same engine; its deferred
desktop callers keep their current controls and delivery behavior.
`composer-view.test.cjs` checks the shared box binding against core state with an inert DOM; it is
not a browser layout check. Both recorder views use `opcDictation.wireButton` for the existing
touch/pen follow-up-click correction, mouse/keyboard activation and paused Finish hold.
`phone-composer-adapter.test.cjs` checks the phone's Refine/structure ports over the real shared
request engines. `composer-delivery.test.cjs` checks the actual Claude and OpenCode JavaScript
adapters over closed protocol stand-ins. `composer-storage-limitation.test.cjs` names the accepted
lost-id-through-delivery-and-reload duplicate case. These are not native-process or live-provider proof.
`phone-pills` now observes the real core and proves retained-id acknowledgement/removal on the
actual page while keeping its recording, deletion, scrolling and cancellation checks.

The universal dictation checks are `dictation-flow.test.cjs`, `refine-dictation-scopes.test.cjs`,
`desktop-dictation.test.cjs` and the added-region/structure cases in `session-start-refine.test.cjs`.
`reply-source.test.cjs` exercises source-backed block assembly, malformed or missing attribution, exact repeats and order,
words-only persistence, manual Send and RA&B auto-send with synthetic data in `fixtures/reply-brain-dump.cjs`.
`REPLY_SOURCE_FIXTURE` can name an external evidence fixture with the same fields; real incident text stays outside Git.
These checks prove the writer boundary with inert responses, not a live model's semantic instruction classification.
The targeted `mobile-reply-dictation` browser suite loads complete `m.html` at top level, preserving every
production script and its initialization order. Trusted touches open a chat turn's Reply and exercise idle,
recording, chunk, pause and Finish controls at phone and short viewport sizes, including the observed 428 × 748 window,
before and after Close/reopen. It checks the visible Record label and live Help, second-button states, viewport
containment, clipping ancestors and hit-test reachability, with invented chat, audio and provider replies. Its held-state
screenshots stay outside Git. The same full-page fixture drives multiple chunks, pause/resume, an in-flight last chunk,
held final structure, Short/Full and RA&B, block selection and the ordinary exact-witness Reply Send at 428 and 375 px.
It checks that completed chunks are not sent for another whole-instruction cleanup. Node scope checks retain the
optional prepared-argument default/null proof and dirty-prefix, later-edit, stale-snapshot and unapplied-result cases.
This is Chrome integration coverage, not physical iPhone/WebKit acceptance.
The browser runner's `--suite elevenlabs-refine-scopes` exercises real note and Reply modules at desktop and phone
widths with inert audio/provider replies: all note contexts, Close/reopen during delayed transcription, chunk Refine,
final structure, writable boxes and contained controls. Existing `phone-long-dictated-flow` and `boom-questions`
retain their own routing and Send coverage. These are offline fixtures, not live ElevenLabs or native iPhone evidence.

Phone draft pressure checks: `draft-storage-pressure.test.cjs` covers bounded current/alternate retention,
legacy original hand-off, index failure, Undo and exact journal snapshots. Browser suites
`phone-draft-storage-index`, `-mirror`, `-mirror-busy`, `-visible`, `-migration`, `-diagnostics` and `-dismiss`
run through `run_browser_checks.py --suite NAME`: full-origin reload, X and Restore, newly saved words,
Refine and 📤, independent mirror recovery, inline failures, bounded Copy and confirmed finished-record deletion.
`phone-long-dictated-flow` covers the healthy 20 KB multi-chunk flow and its failed-Refine downgrade control.
The historical `u07-exact` fixtures explicitly seed the pre-retention writer to keep old multi-original
settlement and foreign-tab cases meaningful. The retained pressure fixtures still carry superseded phone
index/mirror assumptions; their reconciliation is tracked in [ap:M3HAJR], not claimed as new-core acceptance.

Send-storage checks: `node --test transcription-pane/tests/browser-storage.test.cjs` covers the shared
journal helper's size-only diagnostics, byte budgets, one quota retry, desktop reference-index races
and retained legacy OpenCode prefixes; it is not phone-core storage acceptance.
The browser runner's `--suite phone-storage` proves the actual phone core keeps the complete long body,
captures its destination, saves its id before the adapter when storage works, and removes only the
acknowledged pill. Old keys stay untouched; no finished Send history or collector is created.
`--suite phone-journal` independently checks current snapshot words and Undo, failed words and retained
ids, reload without automatic work, and explicit retry to the captured destination. Both keep typing and
Send usable under quota failure. The opt-in `phone-storage-baseline` now proves the accepted limitation:
writes fail through an acknowledged Send, reload restores old words without their id, and a later explicit
Send can duplicate under a new id. Earlier before-fix receipts remain history. These are isolated Chrome
fixtures, not a reading of the iPhone's storage or a claim of native Safari acceptance.

Scratch goes in `__repos/oc-scratch/opencode-companion/`, never inside a repository.
Delete your own scratch when the job is done, keeping only receipts a record cites; browser runners delete their own Chrome profiles.
`tests/browser_scratch.py` creates this shared Windows-accessible root (also from a worktree); `OC_SCRATCH` may override it.
Its `profiles/` holds disposable Chrome state, `receipts/` holds DOM/PNG/JSON evidence, and `fixtures/` holds temporary test parents.
Every browser runner cleans its profile in `finally`, retries briefly for Windows locks without failing the run,
and at startup sweeps profile leftovers older than 24 hours. Receipts are not swept.

The ★ list checks use `item-stars`, `conversation-notes`, `item-stars-hold` and `item-stars-wheel`. The trusted
input driver's `wheelAt` protocol accepts `deltaX` (default `0`) as well as `deltaY`: the expanded-reader checks
exercise angles, Wrap off at the right end, sideways containment and keyboard scrolling after a mouse open.
`tests/item-stars-scale.html` uses the actual desktop or phone shell with 3,000 or 10,000 fixture items and long
notes. It records fixture hashes, read and write receipts, exact-key presence in each scope, first usable list,
note repaint and Show timings. These are isolated Chrome measurements, not a latency threshold, native iPhone
evidence or a claim about cold start on real data.
The ★ list's tags: `tests/test_item_tags.py` proves the `item-tags` kind on a scratch Library (declaration and paths,
 the two key forms, partial merges from two devices, uncapped tag counts, the one-publication delete, a damaged document, the one
marks route), and `--suite starred-tags` drives the actual list, tags module and marks client on a desktop and a phone
host over an in-memory kind: the list without the module and on an older server, the bar and its counts, a row's
  chips, positive/NOT filters and their device memory, desktop right-click and phone chip holds, individual entry
   picking and the same partial bulk add/remove with exact Undo, no hover opening and the persistent desktop tag-icon entrance,
  an entry's panel, the manage panel, tag-all-shown in chunks with partial Undo preserving concurrent unrelated tags,
  U19's row identity, a way in and no write to the
  item store. `--suite starred-tags-scale-3000` and `-10000` are opt-in real-frame measurements of the tagged list on
  both hosts (mount, one tag change, positive/NOT chips, one picked row and the text filter), observations only.
`--suite rounds-tags` uses the real shared rounds painter, tags module, item menus and marks client on desktop and phone
hosts with their actual styles: cold loading before any Starred mount, never-starred message and reply tagging, the
  saved-backlog explanation, chips, changed-key repaint and reading position, last-good / 404 behavior, desktop click-only tagging,
phone layout and unchanged row hold, Escape, and one panel and kind serving both lists without rounds bulk actions.
`--suite rounds-tags-scale` is opt-in evidence at 650 rounds / 1,300 visible rows with a 10,000-item tag document:
without tags, cold delivery and settled painting, warm first paint, unchanged painting and one tag change. These are
headless Chrome host observations, not latency thresholds or native iPhone / WebKit acceptance. The retained `rounds-list`
suite uses real frames too, keeping its desktop half after the phone sequence rather than ending at a virtual-time horizon.
`--suite view-tags` loads the actual View page as both device frames over inert marks transport: saved-key partial
commands, shared definitions and zero-count chips, OR / NOT and phone holds, catalogue-local preferences across reloads,
chips and menus that never open a view, picked bulk tagging and concurrent partial Undo, Unstar / Undo, unchanged
  card and note nodes, desktop click-only tagging, phone geometry, external definition deletion, last-good and 404 behavior.
`--suite tag-filter-and` checks the shared predicate's full three-tag truth table and the actual desktop and `/m`
Rounds (both scopes) and View Saved controls: OR, AND and NOT alone and combined, AND-only selections, menu clearing,
legacy stored selections, remembered AND choices, distinct chip states, viewport containment and no server writes.
It uses the same headless browser runner and inert transports, not a physical iPhone or WebKit.
`--suite view-tags-scale-3000` is opt-in real-frame evidence with 3,000 saved views and 10,000 unrelated tagged turns:
with and without the module, first / unchanged paint, one changed assignment and filtering. Counts and exact node
preservation are assertions; times are observations on this desktop, not native iPhone / WebKit latency thresholds.

U27's shared round commands have their own targeted files: `node --test transcription-pane/tests/u27-p1-undo-offer.test.cjs`
(the inline Undo offer and its hold while the operation can still change marks), `u27-p2-autoplay-label.test.cjs` (one
Auto-play wording per adapter kind), `u27-p3-boundary.test.cjs` and `u27-p4-late-undo.test.cjs` (the boundary Mark all
read operation: witness, known keys in the tap's turn, serial discovery before the boundary, later rounds untouched and
late Undo M1–M7), `u27-p6-commands.test.cjs` (one display press for jump and Whole), `u27-p7-playlist.test.cjs` (one
captured playlist and the listening commands) and `u27-p8-aloud.test.cjs` (the row 🔊's paint slot and dispatch). Their
named page checks run through `u26_named_checks.py --prefix 'U27 P‹n› '` over `rounds-list`, `rounds-pane`,
`round-reads`, `rounds-map` and `read-aloud-next`.

U28's desktop closure has its own targeted files: `node --test transcription-pane/tests/u28-p3-reconnect.test.cjs`
(Reconnect renews the shown conversation in place), `u28-p4-ownership.test.cjs` (every desktop route reaches the
shared owner) and `u28-p4-reachability.test.cjs` (the retired names are absent or thin delegates, `reset` has one
call site and Reconnect cannot reload). Their named page checks run through `u26_named_checks.py` with the prefixes
`U28 P1 ` … `U28 P6 ` over `session-family-dropdown`, `u28-desktop-routes` and `u28-desktop-traces`.

For Read Aloud scaling, Contents and playlists, targeted offline checks are `node --test transcription-pane/tests/read-aloud.test.cjs`,
`node --test transcription-pane/tests/read-aloud-headings.test.cjs` and
`node --test transcription-pane/tests/read-aloud-lifetime.test.cjs` (URL lifetime, captured-generation refetch and held
audio races). The real-player/open checks cover failure/Cancel before end, pending switch, resumed hold and replay
through the actual Auto-play handler; successful complete/hold controls retain that policy. The real-page
`--suite read-aloud-next` browser check below preserves desktop/phone next, read marks, countdown and one audio element,
including failed/cancelled growing-prefix ends and replay. Targeted `test_read_aloud.py -k u58_w2` checks use an actual
temporary store and ephemeral route for matching/cached/refetched audio, pre-request/flight/synthesis replacement and
old-caller/schema/origin controls; run them with the isolated HOME and PYTHONPATH shown below.
These fixtures prove their scheduled cases, not native iPhone/WebKit, locked-screen behavior or cold real data.
The same actual-player tests schedule saved/growing repeated headings, normalized/legacy adapters, full-key/source
changes across held preparation, native-before versus section keys, all five stripped A4 document admissions, delayed
titles, indivisible/empty/numeric input, half/ten-minute preparation at multiple rates, continuing rewrite spend, cue/body
readiness in either order and cancellation, independent local preferences, two-host generation replacement, and slow/failed
next-section Retry. `read-aloud-doc.test.cjs` retains the standalone bare-load/exact-export/DP/cache controls; only the
deliberate native-admission loaders change the old no-page-load assertion. The actual-shell `read-aloud-next` suite adds
Contents geometry/exact jumps/selection growth, local settings and separate internal section/outer round commands to its
existing marks/countdown/failed-end walks. Receipts name exact inputs, original reds and unreached branches; none is a
claim of a full pane run or native/locked-screen/cold-data assurance.

Run every retained actual-markup browser suite plus the two-editor target regression
through an ephemeral HTTP origin (real same-origin WindowProxy/postMessage, inert
API transport, isolated Chrome profiles, never production 9911):

    python3 transcription-pane/tests/run_browser_checks.py --real-time-markdown --receipt-dir /mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts/pane-browser-receipt

`--suite NAME` (repeatable) runs only those suites, for a targeted check. `u26_named_checks.py` selects rows for one piece by `--check` (an exact name), `--prefix` (every name starting with it), `--all`, `--all-except` (repeatable) or `--id FILE::NAME`, over one Node file or one or more browser suites, and exits 0 only when every selected check was found and passed: a selected check that is missing is a failure, never a pass. A suite runs in 16 s of virtual time unless `VIRTUAL_MS` gives it more (`read-aloud-next`, which waits out auto-play's real countdowns), or it uses a real-frame CDP driver. `claude-follow` uses real frames for its row-end observations and full Following/paused/finished-round-marks/reload sequence, rather than cutting that sequence off at the virtual-time budget. The receipt retains every `SUITES` Chrome exit code, per-suite check counts and full DOM/
stderr. `phone-caret` always runs through Windows Node and Chrome CDP (`run_tap_browser.cjs`): only a real click places a caret. `claude-mode.html` and `claude-target-stability.html` require HTTP rather
than a `file://` opaque origin for their direct parent handshake.
`claude-login-renewal` checks the distinct amber and violet warning palettes, daily annual glow,
final flashing or still treatment, and named private actions in the actual desktop and phone markup
(390 and 375 px) with inert transport. The same fixture checks the named annual quota fallback,
separate monthly observation times, elapsed and missing evidence, and unchanged warning and Send
controls. Run the focused Node check
with `node --test transcription-pane/tests/account-switch.test.cjs`; `test_pane_accounts.py` covers the
public warning dates, guarded writes and the real annual callable against a synthetic native
executable. None of these observes an actual phone or provider approval.
`conversation-harness` drives the actual editor/sessions frame and phone page with one source/action trace;
`conversation-faults` schedules held/reordered/error reads and ACKs, two tabs, note/draft/marks overlap,
inert background Refine, storage failure and renewal on those actual shells. Its P3.18–P3.24 and P3.30 hold one pass to exactly its own work: a conversation scroll repaints no list entry and writes no row (P3.18); an amber cue still clears through the observer when nothing else changes, the observer-only arm included with no viewport scroll event (P3.19); an outline that settles without new rows still updates Mark all read and the Programs total (P3.20); one star change touches only that item row and its list entries (P3.21); one mark change repaints only the conversation rows that carry its read key (P3.22); a read-state notice reads no noted row and leaves the notes badge as it was (P3.23); a changed list pass reads list geometry in one batch after its writes (P3.24); and a row-layout change with no scroll keeps the pill (P3.30). The C13 transport, deterministic
clock, observation schema and generated scale/Library inputs are maintained under `tests/fixtures/conversation/`
and `tests/conversation-harness.cjs`; `conversation-harness.test.cjs` checks the fixture machinery and corruption
detection, not a substitute presenter. Explicit readers/clocks stay fixture-owned; without injection, IO and
scheduling look up the current browser methods, including a fixture's later fetch/frame replacement.
Production scripts are not text-patched on this new path. Raw baseline
probes and unavailable iPhone/WebKit measurements are labelled separately from passing regression assertions.
The `conversation-baseline-SOURCE-ROWS` selections (four sources × 531/965/1290 rows) retain actual-shell
timings and known failing retention probes separately. `conversation-device` loads the real phone page at
top level with isolated storage/IO for a privately hosted native-device session; its Fixture disclosure
holds/releases an inert Refine and exports raw geometry/input evidence, never a paid provider request.
The opt-in desktop window measurements use 5,700 and 8,700 fixture rows near 16 MiB. Set `R` to a fresh
directory under the external receipts root, then run the commands separately, in this order:

    python3 transcription-pane/tests/run_browser_checks.py --real-time-markdown --receipt-dir "$R/5700" --suite conversation-window-scale-5700
    python3 transcription-pane/tests/run_browser_checks.py --real-time-markdown --receipt-dir "$R/8700" --suite conversation-window-scale-8700

The receipt records fixture preparation, mount, open, First, each page, DOM and heap counts, and scroll costs as
they happen; a fixture-only yield gives the observer a turn between pages and is timed separately. These are
isolated Chrome measurements, not a latency threshold or native device evidence.
`conversation-local-state` records total origin-local keys/serialized bytes after three settled note-save,
view/Manager-choice, generation and inert-Send cycles per actual shell; it checks protected unsent words
and rejects corrupted counts/word snapshots. Raw counts are not a claim of zero eligible resolved residue.
`edit-records.test.cjs` and the owned-recovery cases in `note-editor` separately classify the note/edit family: total
eligible resolved slots return to zero after repeated Save/Cancel/reload cycles, while protected originals, parked
results, unsent words, other owners and unresolved Save references remain intact. Their MN1 observations record total
keys/serialized bytes and protected counts separately; they make no native-device memory or cold-data timing claim.
`starred-todo` runs the same shared list in desktop and phone styles: Manager/date order, saved rename/worker attribution,
independent filters and remembered both-off, scoped/filter reads, top/phone-hold and bottom combined removal (one prompt,
one request, cancellation, failure and the existing per-key note queue), retained evidence and view-only grey-row clear.
`test_item_stars.py` checks the combined request's single locked publication, retained entry/body preservation and failure.
`phone-table-widths` measures real rendered three- and four-column Markdown tables with long identifiers beside prose
at phone/tablet widths, plus a wide table's own horizontal scroll, in chat, tool, Starred/whole-message and note styles.
`view-table-widths` measures the actual View page's tables (its stylesheets and the shared render CSS/JS) at 560/760/960 px:
uneven sharing by content, the floor, whole words, a long code path wrapping, a too-wide table's contained scroll and, with
real mouse drags (`run_sidebar_click_browser.cjs`), a header grip widening and narrowing one column to its floor, the others
unmoved, in a table with spare room and in one already at its minimum; it fails on a NEXUS checkout without that change.

`sidebar-pinned` exercises actual desktop and phone markup: 📌 round trips, the section order,
home/favorite stubs (also in Pinned only), empty guidance, keyboard toggles and untouched stars.
`programs-return` loads the actual desktop and phone pages with their shared sidebar: saved-open
reloads starting collapsed, one-tap minimal running paths, 30-second and just-under-ten-minute trips,
combined hidden-pane/browser-background time, auto baselines and short/long back-forward-cache returns.
The focused `Programs return:` Node cases also cover late inventory pages without reclosing hand choices.
`sidebar-manager-rows` checks the newest Manager's family holding the top section (a closed newest included) and the
reversed Manager row click on both backends, with its fold chip, role filters, History and the unchanged phone.
`empty-manager-offer` checks the integrated desktop with Programs hidden: unloaded/empty/pending lists,
the offer agreeing with Programs' newest Manager, the same button surviving a real mouse press across
repaints, Enter/Space, the normal selected bar and the offer returning. Both backends' clicks reach the
actual parent editor's validated Send / Refine target; named screenshots accompany its CDP receipt.
`new-session-buttons` runs the actual editor and sessions page with real frames and a real mouse, Programs hidden: ＋ and ↳ right of
the ribbon through its repaints and with nothing selected, the real box under the row, the reading place and Following untouched,
one box across both places and ⤢, a short window, a refusal, Launch and ↳ Send once through the existing route landing on the new
session in the same pane with its first message sent once (the real `browse-session` message, which `about:srcdoc` needs the app's
`'*'` fallback to carry), a failure after the box closed, Programs' own buttons unchanged, the hidden and disabled rule and `/sessions`
on its own; named screenshots accompany its CDP receipt.
`conversation-width` runs the actual editor, sessions page, toggles and `item-stars.js` in real time (a ResizeObserver needs real
frames, which virtual time does not give) with a real mouse: Show in a squeezed conversation with ★ Starred then closed, and
reopened, a divider drag at every step, the window resized, the top row wrapping in a narrow column, a row taller than the view, a tool bar deep in its row, a row
repainted under the reading position, Following pinned through all of it, a pause staying a pause and no page loaded just after
a wheel, the browser's clamp arriving before the observer, the very top, the column hidden and shown at another width,
Show with the column hidden, and First in the same frame as a pending width change, keeping its first prompt and loaded rows.
`conversation-presenter.test.cjs` (`node --test`, no page) checks the common row painter (`static/conversation-presenter.js`)
through the actual viewer factory: its frozen public surface and six-slot rail vocabulary; the desktop `makeRow`, `updateRow`,
`flag`, `paintRead`, `placeReadEnd` and `readEndHost` either gone or thin delegates, with no independent head or end room;
both production viewer pages loading it once, in order, with its stylesheet; an inert host's keyed mount,
upsert, reuse of mounted nodes and disposal; rail controls bound once to live row and call witnesses; call rails with six
slots and never a round dot; a transitional direct Copy in the trailing slot; host disclosure and tool preferences kept; and
`presentRun`'s registration order (write, attach, anchor, then sample, with the same bounded alternation for one new row or a
hundred). `read-dot-boundaries` (real CDP frames, the actual desktop page over inert transport) checks that a round's ● learned
after its row was drawn lands in the kept read slot, with the exact reading place and every head box unchanged (`U25 P5.71`
History before its Rounds list opens, `P5.72` a live outline still reading, `P5.73` one that failed). Each other suite's U25
rows check only their own part. `message-markdown`: its inherited Markdown and FEN oracles (`P5.62`) and, through the shared
harness's `u25-acceptance` arms, Copy text reading the current source beside a distinct Copy for Manager (`P5.25`–`P5.27`)
and the held-row rule (`P5.41`–`P5.46`: facts, the unselected head and tool bars current while selected words and thinking
keep their painted nodes until release, with the whole reader, 🔊 and Read & next reading the current words).
`conversation-width`, through the harness's `u25-geometry` arms: fixed head boxes in every control state, the end room's
last line, the reading place and Following, and a width observer that reads and marks nothing (`P2.10`, `P2.11`, `P5.11`,
`P5.13`, `P5.16`–`P5.20`, `P5.33`–`P5.35`, `P5.47`). `conversation-notes`: the message and call menus' distinct actions,
notes, stars, Delete note, Escape and background RA&S (`P5.21`–`P5.24`, `P5.31`, `P5.54`). `desktop-item-stars`: keyboard
focus and a menu reveal keep the row's geometry, a tool-adjacent action neither Inspects nor Sends, and the exact star
callbacks (`P5.14`, `P5.31`, `P5.63`). `phone-glare`: the touch host's six slots at its declared token (44 px,
`.history-event.opc-touch` in `conversation-presenter.css`), fixed head boxes through settling, marks, the menu, a waiting
Reply and Read Aloud, and the transitional direct Copy in the trailing slot, at 375 and 390 px, normal and glare (`P5.13t`,
`P5.15`, `P5.16t`–`P5.20t`, `P5.32`). The `claude-live-sessions` browser suite keeps a selected tool preview's words
through a held update.
`sidebar-sections` checks the eight section options on both real selects, full trees and filtered
Running now/Pinned, ordinary leading and starred chronological home stubs, section folds, paging,
active-only and compact/one-line headings. Focused `section filters:` Node cases also cover every
freestanding home, mixed-backend helper trees, Manager-family placement, scoped controls and reveal.
`sidebar-favorites` checks program/global minimal session-star paths on both devices, starred rows' yellow border, quiet-bar
visibility, freestanding and native-subagent favorites, unchanged ◉/star writes, and the ordinary
History/live-scope selector after restoring the header (no scope shortcuts in the global menu). It also checks a session
note on the row (yellow, whole, outside the tap target, surviving Unstar and Star) and the selection hold on redraws;
`sidebar-folds` and `phone-programs` check a noted row against quiet bars, and `phone-programs` the reading position around a
tall note. `test_session_notes.py` and `test_session_note_routes.py` hold the store, the route and its life cycle. (The
sidebar fixtures load no Markdown renderer, so a session note shows there as its exact text; its Markdown drawing is the
shared `renderNote`, checked in `conversation-notes` and `item-stars`.)
`test_round_reads.py` holds the `round-reads` store (absent, unreadable and unparseable shards and `since`, shard naming,
foreign keys, Undo's `null`, a 2000-key batch, revisions, locks only under `lock_dir`); `test_marks_route.py` the
`/api/marks/<kind>` route (origin and Serve policy, schemas, `of=`, `rev`, unknown kind, body limit, the 502 envelope), and
`view-saved` through it (saved/noted stamping, Undo's whole write-back, the key grammar, schemas, 413, 502 then copy-aside);
`test_mark_document.py` the single-document store (absent, unreadable, unparseable or another kind's document, publish only a
change, a refused value writing nothing, locks only under `lock_dir`) and the entity-key grammar; `test_marks_legacy.py` U2's
kinds over the legacy stores (twin servers: every change through the old route on one and the kind on the other leaves
byte-identical files, a round trip returns the original bytes, a GET writes nothing, Keep never invents a star, keys and
values refused before any write, `rev`, 502 without copy-aside, Recent roots' ops, `?key=`, `set` and describe, and the
server registry wrapping the very store instances the old routes use); `item-favorites` is that same pattern over `ItemStars` (`test_item_stars.py`, `test_marks_route.py`, `item-favorites.test.cjs`: one injected store for the alias and the kind, a malformed index is 502, a hash-matched `.unreadable-*` body restores, and the facade posts on the marks client); `marks.test.cjs` both client shapes, the legacy kinds'
prefixes and failure notes, and view-roots' `send`, `lookup` and `meta`; the browser suite `view-history` also proves that View
reads and changes Recent roots only through `/api/marks/view-roots` and shows the other device's new root at the next tick.
The Programs fixtures (sidebar, phone Programs, cards, History marks) load the actual `marks.js` and reach their own fakes of
the old routes through `tests/marks-legacy-shim.js` (`legacyMarks`: the legacy kinds' envelope as transport). The browser suite `view-saved` loads the actual View page twice (the phone's frame and the desktop's) over one fake pane
server: ★ saving the root on screen and a card not on screen (no visit), the copy surviving a dig from an earlier point, *Keep
the last* and ✕, All ⇄ ★ Saved kept per device, opening a saved view, ↻ Save again, its own note in the actual Edit Note window
(detached from the Recent-roots note; its card outlined while RA&S refines and saves it), unstar and Undo, the desktop reading what the phone saved, and a 404 server.
`sidebar-favorites` also holds the Edit Note window on session rows, desktop and phone (✎ and ⋯ → 📝 Note, the window in the
editor page or around the Programs frame over the whole visible screen, redraws while it is open, Save end to end with a
read started before the save unable to bring the old note back, nor one sent while a save is on its way, an empty note
clearing it) and RA&S's outline on the session row (a dim line for a first note, through a redraw, the done cue, a failure). `note-editor` checks the window
  alone. Its older browser Recovery, versions and take-over assertions still require owner-governed reconciliation;
  their historical passes are not current composer acceptance. Current targeted Node suites `composer-notes` and
  `composer-boom` exercise the actual core, shared views, recorder and adapters with inert IO: all five note descriptors,
  captured base, immediate Save close, acknowledgement isolation, retained-id reload retry, one-tab take-back, writer
  picker and through-Save, Undo, confirmed Delete, Cancel/Restore, program-only context and changed Boom cast.
  `note-client-lifecycle` retains the seven deferred inline/transport cases byte-for-byte; its retired shared-owner
  cases have named replacements under [ap:OKO11S]. `refine-dictation-scopes` retains exact chunk/doubt and explicit
  Finish proof, observing closed note words in the core rather than detached DOM. No browser or physical-device
  acceptance is inferred from these Node checks.
 Delete note on the desktop panel and phone sheet (item, session and saved-view callers): confirm declined changes nothing,
 accepted saves empty text once, failure keeps edits and draft, success clears the draft and runs afterSave once, hidden
 for a new note even with a restored draft, disabled while saving/refining/RA&S/Claude; the
phone's viewport values, and Refine on the selection, the whole note and After --- (the exact request: a note opened with no
context, NOTE MODE alone; an item's note with its own conversation read once, the block order, the cache breakpoint
at the noted item, the status line's size, the item without its conversation, a failed read falling back, Cancel during
the read; a session's note with its whole conversation read by its session key, conversation then NOTE MODE naming the
session, the main Refine's cache breakpoint, and a failed or empty read sending today's session-note request),
Cancel, Undo/Redo and the no-key warning, with the model call stubbed; and RA&S: its place and menu (Escape and a press
elsewhere closing only the menu), the window closing at once with its afterSave and the text kept on the device, the
applied result saved for the note it began on and the copy then dropped, two notes at once landing in either order, the
same note refused while its run is on its way, a failed Refine and a failed save each said by name on the host's status
line with the row kept marked failed (red) until the note is reopened (which offers the text back), Refine's own stops
saving nothing, and the in-window run (no key, or storage refusing the copy): Cancel,
a failure, a failed save keeping the window; and the note's row status (pending already as afterSave runs, done then
cleared, failed (red, until opened) by a failed Refine or save, two notes independent, none for the in-window run, a throwing listener
dropped). `message-in-view` drives both windows at 390×844 with trusted touch and a simulated
keyboard: scrolling, ⤢, the room each row leaves, Short/Full and RA&B. Its old Reply holding-box
assertions still need named core-pill replacements; they are not current migration acceptance.
`reply` checks the reply view with the real prompts, Refine core and note-editor engine (fetch and the page's host stubbed): the three phases, the exact Refine and block-writer requests, a pill refining in the background, an edit meanwhile, ticks, a refused Send, the message's exact format, this conversation and another, RA&S, ＋, the sheet skipped for one block, failures, the store and its collection, and the two modes (✍️ Full posting the reply's request as it always was, ✍️ Short and Ctrl/⌘+Enter the short one; RA&B's four choices across both layouts, with selection, multiple breaks, no break and fenced breaks, stops and menu closing; Stop Claude on the stub, every shortcut waiting while held, the mode said in the status, ✍️ Full giving way on a pill). Its holding checks cover RA&B unchanged and direct ✍️ in both modes/layouts: immediate hold before context arrives, the writer getting the instruction alone, one block taking the words with the caret's place kept, a draft staying first, the sheet above the box, the pulsing pick surviving a reopen, every stop, failure, close and reload pouring the words back into the instruction, blank instructions, another round through ＋, a tool call, the phone's tap rule and help.
`reply-owners.test.cjs` drives the actual Reply view over the one core snapshot on both layouts:
reload keeps the newest instruction and block words, Delete/Restore acts on the last pill,
empty words do not resurrect, stale tabs refuse, and explicit take-back reads the latest words
without merging or importing old keys. `composer-reply.test.cjs` covers writer accounting,
pending-marker recovery, shared recording/Finish, cancellation, partial acknowledgements and
retained submissions. `composer-desktop-reply.test.cjs` checks the actual desktop direct
adapters separately for Claude/OpenCode and the explicitly deferred legacy transfer.
`reply-desktop` exercises RA&B and shortcuts on the actual editor page. Its legacy holding-box
and staged-journal observations remain in reconciliation against the core; their presence is
not a current pass. Main words, source sections and actual delivery truths must remain.
Its shared `startup-focus-browser.js` traces and `note-editor` execute the actual automatic `app.js` startup while
validation is held, then open Reply, an item note or a framed session note and insert subsequent words through the
actual active editing document. They record the parent/frame focus and exact carets, failed validation, changed
generation, replacement pane, two independent editor pages and unrelated background RA&S, plus uncovered startup
and newer deliberate focus controls. `u08-chain-focus` holds a context View, the actual sessions-form default reads
and main-box Refine & Send, then checks that a newer editor's words and caret survive; uncovered View, untouched
defaults and ordinary Send remain controls. It is isolated Chrome, not native iPhone/WebKit, Wispr or cold real data.
`startup-focus.test.cjs` and `send.test.cjs` cover the existing async owners;
`test_note_writer.py` drives missing/null/nonliteral/valid witnesses through both fake CLI timing paths and the real
injectable HTTP route. `note-writer` keeps the phone's exact input and accepted blocks on those route errors.
These are isolated Chrome/VM/server fixtures, not native iPhone/WebKit, Wispr or cold-real-data assurance.
`reply-send-hosts` uses both actual page hosts and inert transport across both Manager backends,
main drafts and open/closed Reply views. Its old holding/staging/journal observations need
explicit core replacements, while exact sections, delivery and untouched main words stay.
None of these fixtures establishes physical iPhone behavior.

`reply-send-activity` adds carrying on after closing: an ordinary Send held in its POST, reconnect or readiness; accepted/unacknowledged input and a busy Manager's queued steer; another Manager's Send; selection versus a read-only Chat switch (the actual sessions viewer on desktop; a selection made after → Send still sends to the Manager selected at the tap); typing/paste before and as blocks land; two Reply chains; visibility/pagehide/pageshow during the calls and Send; and edited/deleted waiting drafts and duplicate taps. Open-view twins keep the overlapping state comparable. The transport alone holds/releases requests; every reply still stages and uses real ordinary Send. It records the status, both kinds of chip, their notes, recovery and focus. Lifecycle events do not emulate iOS killing/discarding a page or prove physical Wispr input.
`reply` also closes the view mid-chain: RA&B during its Refine and its writer, one block and several, and direct ✍️, the chain carrying on, the blocks landing in the stored reply (a pill, or the stored sheet over the held words, also after a reload), the ↩ chip's ⟳ / ✎ / ! saying how it ended, reopening as if he had stayed (by the ↩ chip too) or onto a writer still running (its Stop Claude); and RA&B → Send: the four → Send items (hidden in phase 3), every block drafted (one message with no tap, view open, closed while refining, closed while writing; a tool call's joined block), a block with no draft (no Send, the box on it, the drafts still unread, Open), words said meanwhile (one block and several), a failed Refine or writer, a stop from a reopened view and no Manager selected (nothing sent, words kept), and the phone's help. `message-in-view` adds → Send in real touch: thumb-sized at each row's end, a real ✕ mid-Refine with the message then sent with no view, and a block without a draft stopping on that block with the focus kept, its status line saying so, and a real tap where the note used to lie reaching the pill.
`note-writer.test.cjs` (Node, no page) composes both writers' requests from `fixtures/note-writer-cases.json`: full mode against `fixtures/note-writer-golden.json`, byte for byte (re-recorded only when the full prompt deliberately changes); short mode as exactly that request plus `NOTE_WRITER_SHORT_ADDITION` and `NOTE_WRITER_SHORT_REMINDER`; only an intentional change of the full prompts rewrites the golden (`GOLDEN=write`); the subject's kinds as the writers now read them: an assistant's message still that golden, Dan's own message that request plus its one section, a tool call's input and output in the places of the conversation before and after it (no conversation) with one block asked, `callParts` on the server's layout. `note-parts.test.cjs` (Node, no page) holds the three fixed labels the prompt asks for and the saved note's checksum envelope: the strict check (every block begins with one exact label line; a heading above one is not strict), the one header `<!-- app-note-parts:v1 sha256=HEX -->` over the exact body's UTF-8 bytes, a later edit no longer matching it, the picker's `---` join and a tool call's blank-line join sealed alike, a legacy unlabelled reply unchanged with no envelope, and the labels kept through `parseBlocks`. `conversation-notes` adds the ↩ on the actual pages, a tool bar's too (the desktop's bar line, the phone's opened top row). `reply` also replies to a tool call (its title, the Refine's call turn, its one-block request, two blocks joined into one pill, its Send) and to Dan's own message (its request, its follow-up Send); `note-writer` a tool call's note (one block on the sheet) and Dan's own message's; `item-stars` ↩ Reply in a tool call's ⋯. `test_note_context.py` holds a turn never starred read through its `ref`. `note-writer` checks ✍️ Claude writes it in the same window (the server call stubbed): no buttons without a subject,
the context read afresh for every job, the exact request (the fixed system prompt, conversation · subject · what followed · the
task, the existing text as its own block, a session's whole conversation as the subject; ✍️ Short with the short addition and
reminder, ✍️ Full as it always was), the window read-only with Stop Claude on the button tapped and the mode named meanwhile,
on the sheet and after OK, the blocks on the picker drawn as notes, OK replacing the note with the checked blocks and `---` breaks,
a strictly labelled reply keeping its label lines and the heading after **Topic summary:**, its envelope header and hash, the picker
held (its Save disabled) while the hash runs and a Save tap there saving nothing, Cancel while it runs abandoning the late result,
Undo and Redo, Cancel and Escape changing nothing, a reply with no (or a malformed) marker as one block, Stop, a refusal, an
unreadable item sending nothing, closing mid-call, the per-device settings and the phone sheet; `test_note_writer.py` holds the
call with a fake CLI (the sealed argument vector, the prompt on stdin, the selected login's environment with every API key and
token gone, the switch gate, an API-key or tool route refused at its first frame, the time limit and the page going away
killing the whole process group, CLI errors in plain words) and the route (schema, origin, its hold on the restart, a closed
connection heard as gone). `item-stars` adds the ★ list's Note → RA&S folding its entry at once (phone, the Programs frame's parent editor,
desktop) and `rounds-list` a whole read's 📝 → RA&S closing the editor at once and that full view when the save is acknowledged, each then showing the refined note;
in the same places the entry (or the round's note line) outlined until it has saved, through a repaint, then the done
cue, a failed Refine clearing it with its red notice kept; and `item-stars` replies held and let go out of order (the
older arriving last) never repainting the older note, for two notes and for a star with a note.
`conversation-notes` adds a starred row's 📝 and a noted row's note line outlined while RA&S refines and saves, also once
the rows are rebuilt, each on its own, then the done cue, a failure clearing it (phone and desktop). `item-stars` adds the ★ list's note rendered as Markdown under the entry's head (a heading, a list, its link opening in a new tab
without toggling the entry, a plain tap toggling it), Note in the ★ list (multi-line,
the list repainting under the window, an unstarred entry's note, Copy's indented note, the keyboard-up viewport).
`conversation-notes` uses real-time headless CDP frames (not virtual time) for its focus/close and scrolling measurements;
the star-click assertion also records script scroll writes, without relaxing its pixel check.
It checks the note lines in the actual `/m` and desktop viewer: a store change alone showing, changing and
removing a note; a retained call's note on its closed bar and its ✎ opening the window; taps and selections never toggling
the bar or Inspecting; a note arriving above, or inside, the row being read leaving that line in place; Following staying
pinned; 📦 History rows; rows that leave the page dropping out of the registry; a note rendered as Markdown on a closed
phone tool bar (a heading at the note's own size, a list, a link that opens in a new tab and never opens the bar, its text
still selecting) and, without the renderer, the exact text with its line breaks. `test_item_reader.py` holds the whole-span proof: a message over 100 rows and a page byte boundary, tapped near its end, earlier and later continuations, a failed middle page, a mismatching key, an expired ref found again, a History preview, and one row versus the whole item. `test_note_context.py` holds
`/api/item-stars/note-context`: the head-and-tail cuts (bytes, never a split character), the item as a message or a call,
the history before and after in reading order, the budget split, the saved position as a checked hint, the 📦 History
copy, the item alone when nothing reads, and the refusals; and the `session:` form: the whole conversation in order with
no tool rows or thinking, budgeted with the whole budget, the History copy, unavailable, bad keys; and a reader still
indexing (a cold native transcript, or a page re-verified mid-scan: no rows yet) asked again, never read as an empty
conversation. `refine-core.test.cjs`
holds a session note's block order and its cache prefix equal to the main box's.
`sidebar-compact-header` checks the desktop header toggle in embedded and standalone views: CSS-only hiding, retained sections/forms/drafts/folds, working Show/⊟/⟳, reload persistence and unchanged phone/older markup without the button.
`sidebar-folds` checks program ⊞, both states of the desktop row ◉, row ⊞ and compact action-rail
geometry alongside the existing minimal/quiet/auto folds. Focused `expand-all:` Node cases in
`claude-live-sessions.test.cjs` cover both backends and freestanding trees, exact expansion beyond
1,000 foldable sessions, active-only overlays, pending auto transitions, held rows and native paging.
`sidebar-shell-waits` checks actual desktop and 390px phone markup: idle timer/SSH shell owners,
background Doorbell versus foreground helper wait, inferred ancestors, collapsed counts, ◉/auto,
shell-only redraw/completion, independent conversation evidence and failed/stale shell observations.
`sidebar-click-press` first checks that nothing lies over the sidebar (no `[hidden]` element of the actual
markup displayed, as the closed large reader's backdrop once was; each control hit-testing to itself), then
uses real headless CDP mouse-down/up across a forced background redraw on a
header, session, a row's ⋯ and the sticky Manager's ⋯ (each then choosing 💬 in its menu with a real click, the
glance staying open); it also checks release outside the list,
cancellation, blur and keyboard activation. Both named browser runners use its trusted-input driver.
`old-program-menus` uses that same real-mouse driver on both shared sidebar presentations, with the two nominated older
programs' title/card/launch shapes (done with Owed; one promoted from quick), an ordinary neighbor and a long favorites
list. Top/bottom clicks and moving onto the body portal retain the menu and every enabled ordinary/card/seal action;
Escape settles the held redraw. The transport permits GET only: no seal or mark is pressed. The focused
`Programs menu:` Node case pins the hover-exit redraw during the opening click's anchoring hint.
`claude-live-sessions.test.cjs` adds unpaged mixed roots and toggle races; `test_showcase_routes.py`
checks independent-file persistence and `/m` guards; the focused visual-pin tests in
`test_universe.py` / `test_universe_inventory.py` keep old done units visible without starring.

`program-cards` and `phone-program-cards` load the actual shared sidebar and styles with inert
card/pin APIs: the four star colours, card-only 📇, instant single paint then fresh heal, no
View/conversation/history side effect, all 25 favorites, compact expansion, Keep/unkeep,
exact-rendered-list Clear all, original-timestamp Undo (also after closing), failed writes,
touch-lift targets, finger-held refreshes, reading anchors and glare. Their inert server also fakes
`/api/program-seal`: every seal press's exact body (⋯ Seal, Seal and accept, Seal again, Finish, Unseal; Seal &
clear, Accept it, Just stop it, Seal & clear all N; Seal all shown and its batch Cancel), the marker without a trim date
while ★, Queued/Sealing rows, no seal toast ever, ⋯ Unseal and restore ★ as the seal's Undo, refusal rows, the paused bar and Resume, the three seal filters'
membership, status words, 🗄️, the preview line and the A8/C8 rows, 🔒's one tap to Everything live for a program sealed
outside the window, and each ⋯ seal item's visible words (its text and the menu's `::after`) said once.
`programs-bulk-select` and `phone-programs-bulk-select` use the same actual sidebar and inert fakes for ☑ selection: entering
from global ⋯ and from a row's ⋯, tick boxes and each section's Select all N shown, ticks kept across a full repaint and a
move out of Favorite programs, every Actions item's count (a mixed pin selection: Pin 6 of 8 and Unpin 2 of 8), one marks
write per Pin, Unpin and Star, Unstar's exact cores and Undo, Seal and accept and Seal as one batch each (Queued, Sealing X of
N, Cancel, a refusal on its row), Select none, Done, no confirmation, and thumb-sized targets on the phone. `history-marks` checks that 📦 History offers
only the read-only 🔒 Sealed filter and never a seal press. `tests/test_seal_queue.py` holds the queue (a part-run
queue after a restart, every pause class, Seal all over live and archived rows) and the route. Run those two suites through
the same runner; also check `phone-program-cards.html` in Playwright WebKit at 390×844 with touch,
since Chrome for iOS uses WebKit. `?shot=sidebar|single|cards` stops either fixture at that view for
headless screenshots. `phone-programs-max` also checks that the card hook lends the whole visual
viewport and restores only its own maximize. `test_program_cards_routes.py` covers local groups,
unknown liveness, bounded newer/older/failed/slow/lock-wait heals, atomic clear/restore and schema/
origin cases; `test_universe_routes.py` adds marks, and `test_phone_remote.py` adds the card routes'
Serve-policy cases. Run Python with the isolated HOME described below, never the real pin store.

**New Manager / ↳ acceptance also needs the real pane.** The fixture suites substitute small catalogs;
the desktop OpenCode fixture even places the frame's form in the editor document. Their green receipts
do not prove real catalog requests, production startup/script loading or the actual sessions-frame wiring.
After integration, run the read-only cold-page gate (Windows Node + isolated headless Chrome; WSL paths
passed to Windows Node must use `E:/…`). From the checkout, in Windows:

    node transcription-pane/tests/run_manager_choices_live.cjs http://127.0.0.1:9911 E:/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts/manager-choices-live

It opens `/` and `/m`, opens ↳ first with Native Claude, chooses OpenCode · manager-gpt ·
`openai/gpt-6.1-sol-fast` · xhigh, then checks New Manager has the identical populated choices and
switches back to Claude. It never presses Send/Start/Launch, selects a conversation or permits any
non-GET/HEAD request. `live.json` retains every option/value, console/exception, failed request and
choice-ready latency; PNGs show both boxes. A green fake-server run is not a substitute. A real
launch, first reply and working tools still need Dan's deliberate live click.
`model-picker.test.cjs` checks route labels, future GPT ids, provider/name/id filtering and saved/recent order.
The `model-picker` browser suite uses the real desktop and phone markup with 612 inert catalog entries and the
real marks client: original option indexes, no accidental selection on an empty filter, shared pins, reload
persistence and recalled thinking. The `opencode-managers` and `phone-opencode-managers` suites additionally
load the shared picker in the actual adapters and verify the launched provider/model/variant and recent-use write.
The live cold-page gate checks subscription labelling and type-to-filter without saving or launching anything.
These headless Chrome receipts are not a physical iPhone/WebKit or model-entitlement proof.
`message-markdown.html` loads the actual local renderer/sanitizer and viewer. It
covers user/assistant tables/lists/code, malicious HTML/links, plain streaming to
final Markdown, selection deferral, unchanged-body parse caching, narrow layout,
`fen` game boards (and unreadable `fen` blocks staying code) and automatic cold-tail replay. `--real-time-markdown` uses installed Windows Node
and isolated Chrome CDP to retain meaningful cold-load/large-message timings;
the other twenty-six retained suites keep their existing virtual-time runner. `teams-break.html` drives
the actual pane and phone pages with real keyboard events (Ctrl+M, Enter, Ctrl+Enter, 1–9, arrows, undo) and
inert storage; `teams-break.test.cjs` pins the exact delimiter, the auto-toggle and Refine's verbatim rule.
`paste-markdown.html` runs the real converter on Chrome's own parser over representative clipboard HTML (a Teams-style
copy with computed styles and `&nbsp;` blank lines, a CF_HTML header with fragment markers, list-in-list nesting,
numbering, `<div>` lines, headings/quotes/code/rule/table, stored-message white space, style-based bold and Google Docs'
plain `<b>`, links and Safe Links, skipped head/script), then drives the actual pane with an inert clipboard: ⋯ and its
items, one menu at a time, Escape and outside presses, Paste MD replacing a selection as undoable input that saves the
draft, plain-text, refused and empty clipboards, Ctrl+M from outside the box (once in it), Ctrl+Alt+Shift+R as RA&S's item, and
Interrupt, last sent and originals from the menu. `dictation-menu.test.cjs` holds the same wiring in the offline VM
(`node --test`): Ctrl+Alt+Shift+R refining then sending once, its Send hold, Alt+R and Alt+Shift+R plain Refine, a Reply
owning the keys, nothing under an Edit Note window. `refine-total.test.cjs` checks the grand total: `opcRefineTotal` beside
the main box's own line, `spent` on this page, a frame's parent or none (the phone), and the windows' Refine key;
`note-editor`, `reply` and `reply-desktop` (the actual editor page) add the windows' billed calls end to end. `phone-manager.html`
loads the actual `/m` HTML/CSS/scripts, renderer/sanitizer and shared Refine core, with inert
host/provider transports. It checks the cold Managers-only list and table, the desktop turn
colours, tool bars (sizes, preview, Copy, live refresh; Readable/Pretty/Raw input, a JSON-then-Markdown
output and a Markdown body with Rendered/Source, sanitizing, a selection deferring a repaint, and Wrap
scrolling inside the reader, never the page; the recorded Diff first in the opened bar with its line numbers,
colors, Wrap, layout, shell/pending/none states, Show all and its reader stopped when the bar goes), thinking, ↓ Latest,
the compact phone text box and growing tablet text box, the action row's real buttons (⋯ → Paste placement and selection, and After --- refining only the text after the last `---`, `...` or `…` line, included; RA&S has its own suite below), selection
Refine → journaled Send → exact clear, end-reaching Refine (whole box, selected tail and After --- with trailing blank
lines) leaving no selection/ring, the caret at the actual end and long text scrolled to the bottom without focus, and
middle-selection Refine retaining its selection/ring in normal and maximized composers; the red thinking reminder at max and xhigh (none at high or below), Send locked
from the press through the POST to the exact ACK (a second tap sending nothing; a refusal, the release and a reload's
receipt unlocking it), failure/cancel/edit safety, uncertain receipt-only
recovery/reload, sleeping reconnect, busy steer, settings-unverified, conditional release,
the ⋯ menu with Interrupt (busy/idle, exact selected target, saved request, refusal, lost reply/reload,
no confirmation or draft changes), read-only Re-check and What Refine sends (opened at the bottom, the draft panes,
a Full prompt equal to the request Refine then sends, a failed context read), the three maximize
views, the combined view's keyboard shell and thumb strip (a draft tap opens it; measured keyboard dismissal ends it even with focus retained: the document locked under a
fixed frame that follows the visual viewport and opens at home, the chat one screen tall, the strip covering nothing, one fixed
grip; one continuous drag from home up through the conversation's history to its oldest message and the rows above, and back,
each part handing over to the next exactly; a small drag into the history ending following so a poll leaves it there; history
scrolled by touch carried on from where it was; the strip, the frame and the document never moving; a viewport shift mid-drag
not feeding back; a flick's glide, and a downward flick coming to rest at home; a tap blurring; a finger on a text-box
button holding the shell still (status notes taking no layout, a keyboard resize and a blur waiting for the tap, ⋯ acting on its lift
and the late click swallowed; a cancelled touch or a touch elsewhere letting go); ⋯ → Strip diagnostics recording
and copying its log), the View tab (lazy, unsandboxed, loaded once,
Chat and draft kept, only receipts/controls polled while shown) and the Context view (the sliding four-tab row, gauges
from past-the-end events pages, both providers' windows and resets, stale/failed readings, the
last-known context rule), and ＋ New Manager (the row's ⤒ First · ⋯ · maximize, ⋯'s menu, the defaults form, a
refused launch, the exact launch request, the new Manager selected before any message, a first
Send waiting for it to be ready, another Manager chosen mid-launch winning), and the press-and-hold
model/thinking sheet (the desktop's option lists, a moved finger cancelling, the swallowed tap,
contextmenu, the exact saved-then-posted `apply_effort`, a busy refusal with nothing posted, a pending
setter polled by receipt across a reload and never repeated, model then thinking, a refusal, a
sleeping Manager). `phone-programs.html` loads the actual `/m-programs.html` sidebar with
inert reads, including row taps with saved inner states and the two-tap Collapse / Show running,
also as replayed iPhone touch taps (touch pointer events, then the pointer leaving every ancestor,
with the click delivered only if the tapped row is still the one under the finger), a glance's ⤢ Large sheet (over the whole
frame, every message whole in large white type, no read of its own, following the glance's refresh at its newest end or
at the place scrolled to, Close, closing with the glance) and the glance in glare mode (bright, larger, and back), with the
frame storing nothing; and the pinned Manager family's one-line fold (folded by default, real touch taps showing and folding
it, the kept choice, its busy count, sideways and iPad-sized frames). `help-modal.html` loads the actual desktop header and
`/m` top row with `help.js`, `help-content.js` and `help.css`: the button last in each row with the existing order kept, the five
phone views, ☀ and ? on one line at 390 and 375 px; the content's shape (the table's three kinds and their sections, the Jobs
order, every entry's three cells and its two table-named fields, every `[[term]]` in the Glossary, no bare internal name in a
closed row); the wide modal with the selected tab's organizing table on top, all seven tabs, the contents beside one section, a colour to each
category, rows under their column header, an opened entry (the reasons, the command, the labelled details, the fine print
folded), a term's definition, the table's rows and the contents leading to sections and entries, Doorbells and Edge cases, the
Glossary and its filter, the fold, the kept place, Escape, Close and the backdrop; the allocator tab's sections, three columns,
own organizing table, links down to sections and entries, cross-tab section navigation, raw worked examples, its worked
example recomputed from its readings, and the formulas, thresholds and no-solver verdict it states; the inbox tab's
sections, own organizing table and navigation, and the reply grammar, relay labels, cadence and start line it states; and at
phone width one scrolling column (the table as cards, the contents as chips, rows and fields stacked, glare) with the seven
tabs scrolling sideways. `phone-glare.html` loads the actual `/m` and `/m-programs.html` markup and styles with `glare.js`
where they load it, in `<head>`: off at the first paint by default, the ☀ at the end of the views row with the views
keeping their thumb width and sliding on 390 and 375 px phones, the normal colours and sizes untouched, one tap on (kept as `pane_m_v1:glare`,
greys near white, small print larger), a Programs frame and a View frame opened then starting lit with no storage of their own, a tap off
reaching the frames at once, another tab's change followed, and a reload starting lit before the first paint.
`phone-viewer.html` loads the actual `/m` page with the actual `/m-programs.html` sidebar in its frame:
real **⋯ → Read ›** / Read conversation › taps open a Conductor, a native subagent and an OpenCode session
read-only (their readers and role labels, tool bodies from each backend's tool-record, ⤒ First /
↓ Latest, a refused other-execution page, the resync after re-issued handles, a message from anywhere
else ignored; a Claude Write's and an OpenCode multi-file patch's Diff, an OpenCode write's label), while the Manager's draft, selection and Send stay untouched until its chip brings it back; a handle tapped in Chat
and one opened from the Programs frame open the View tab (first load by `?handle=`, a loading or loaded View page asked to render it).
`phone-thinking.html` uses the actual `/m` page with inert Claude/OpenCode readers and real phone device metrics
(`run_phone_device_browser.cjs`): default current-round expansion, every assistant/tool/final block, streaming and
hand collapses, folding prior rounds on the next user message, First (in place)/Latest, the conversation read again and same-conversation resync, keep-open
memory across repaint and re-created disclosures/rows, conversation isolation, saved mode after reload, paused anchors
and Following at the end; and the chat row's ⋯ menu with ↕ Thinking height: the 8px gap under a box scrolled mid-way
(the block's look otherwise unchanged), full height and back with the line being read held in place, the sticky
Thinking row folding a long block to the top, the saved choice after reload, and real touches opening the menu,
flipping ↕ with it still open and closing it from the conversation (Escape too). `phone-paging.html` loads the actual `/m` page against a positional reader (a 450-row conversation, ≤100-row pages, deltas):
the cold tail; a scroll the page made itself reading nothing; a touch near the top reading the 100 rows above, the row being
read kept in place; pushing on to the very first message with every row on screen and nothing read past it; a live row
arriving meanwhile (earlier pages kept, the badge new); ↓ Latest keeping them (every row still there two polls later);
⤒ First with the first row loaded scrolling to the top in place, nothing read; the conversation chosen again starting at its
newest page, scrolling up reading the rows above again; a byte-bounded page joining the window by its continuation; ⤒ First with its
first row not loaded reading it, paging down through the middle to the end and joining the live tail (its delta read next);
a turn opened from View scrolled to in place when its row is loaded, else its window paging both ways; and a fresh tail
never scrolled away from keeping every loaded row as rows arrive. `phone-paging-fling` (a device suite) loads the actual
`/m` page at 428×751 with scroll anchoring off against a 1,500-row positional reader whose earlier page lands mid-fling, and
checks at every frame that the row being read moves only by the fling itself, that the batch then appears above, and that one
fling reads one batch, never cascading toward the start: under a momentum that carries on from the page's writes (Chrome's
way), one that keeps its own position (iOS's UI process; a mid-fling write is lost), slow flicks with pauses, the paging notice,
trusted wheel events and, in Chrome, a real touch fling (`run_phone_device_browser.cjs` answers `wheelAt` / `gestureAt`).
Desktop engines have no iOS momentum: the modelled flings are evidence for the mechanism, not iPhone acceptance.
`phone-quiet-hold` (a device suite) loads the actual `/m` page at 428×926 with scroll anchoring off, `marks.js` and
`item-stars.js`, on a quiet Claude Manager conversation full of text beside tool calls (each with its read circle), and
records the line being read every 50 ms while the page's own poll keeps reading the empty delta: nothing moves at the cold
load while the circles arrive, nor for ten seconds after a scroll up, the very bottom, ↓ Latest or a round tapped in the
sheet; no quiet poll hides a head it shows again (`classify` keeps a head carrying its circle; `paintReads` holds the line
across a first reveal); and a batch read in above lands with its circles, the line unmoved.
`desktop-item-stars` loads the actual editor page with the actual conversation frame inside it (inert transport,
headless): the ☆ in its rail slot after the date on settled messages and in the rail beside each tool bar with final input (a
sibling of the bar, one column at the right; the slot kept but empty while a row streams or a call's input is not final;
transparent until hover, a lit ★ always), one click
posting exactly `{schemaVersion:1,key,ref,starred:true}` with the conversation's labels, never moving the conversation,
never Inspecting or sending; the tool column's head-row ☆ for the held call, one state with its bar in both directions,
gone on ✕ clear and for a call with no star; a failed save rolled back with the reason on the status line (no toast); a row that settles gains its ☆ in
place. In 📦 History, a star saved at live row 443 lands on History row 230 (outside its newest page); an archived
call in the already-open copy flashes its own bar, with no Send, Inspect or star write.
`assistant-colors` renders all four read/star states in the actual desktop and phone pages, on both live backends,
and retains named contact sheets of those rendered nodes. It checks distinct backgrounds and left bars, unchanged
plain unread red and read dots, saturated read red, readable text, live toggles through either view, notes and tool
colors unchanged, glare and mark restoration after a page remount. It fails before the color change. No live store
or provider is used; the remount is not a native iPhone or durable browser-process recovery claim.
`rounds-messages` checks both actual pages with both live backends: a long answer beside a tool, above the resident
window, and its one-word closing message each have independent ☆, note saves, read dots, menus, whole-text reads and
exact jumps; textless tools and thinking add none. Its conversation checks cover the header circle and bottom reply/read
pair on the tool-call message: each circle and the Rounds circle repaint the same state and unread count; the bottom
reply opens the same message as the header. Tool styling stays unchanged. `history-rounds.test.cjs` checks the same message rule in both
History formats, outline joins, settlement and stable keys. `conversation-rounds-pass.test.cjs` counts the rounds pass itself: a repeated `rounds()` call with the same window reads no item (P3.14), a read-state change re-judges the rounds without regrouping the window (P3.15), a History recount with the same outline reads no outline item (P3.16), and the ledger's `version` moves only when the listed rounds change (P3.17). `conversation-rounds-owner.test.cjs` holds the owner's own boundary: its membership is the model's resident rows read from their C2 facts (P4.38), its round-reads store is watched only on a Manager main path (P4.39), and its rounds are the shared engine's ledger over that membership (P4.40). `conversation-rounds-outline.test.cjs` keeps the outline truthful, reporting reading, unsupported, failed and completeThrough as they are (P4.41), a total complete only when its outline is (P4.42), a Programs count that reads the whole outline at the marks cadence (P4.43), and a completed outline that cannot certify a ledger counted before it (P4.50). `conversation-rounds-seam.test.cjs` counts the seam path itself: an appended page regroups only from its nearest round boundary (P4.44), a prepended page only through the first round end after the old head (P4.45), a replaced row only from the round before it through its own round's end (P4.46), and every seam result equals a full regroup at 1,290 and 5,700 rows (P4.47). `conversation-rounds.test.cjs` is T26's own file, holding the seen tracker's single-call sentinel, sampling and detach rules (P1.1–P1.10), its tally that examines unseen ends without visiting the seen population (P3.6), the module's two entry points (P4.1), the desktop Rounds delegating without an independent feeder (P4.2), both Programs shells using the one owner (P4.3), membership and controls independent of node visibility and final styling (P4.4) and both production loaders loading Rounds first (P4.5). It also holds resident and Programs inputs giving the same stamped round facts (P4.7), C2 role and prose facts deciding split, you and wake without preview blanking (P4.13), boundary identity kept on limit rows (P4.16), short pages past the old Programs ceiling (P4.22), stamped prose-only replies and prompts keeping their read key, star and controls after a blank lean preview (P4.48, P4.49), complete totals published from both notifications (P4.51, P4.52) and an exact owner repeat through the shipped desktop host reading no membership item beyond the window's first seq (P4.53). The new message cases fail on the old one-reply model.
`rounds-pill` loads the actual `/m` page and the actual desktop viewer, with the actual `marks.js`, against inert readers
whose rounds each end in their receipt and an in-memory `/api/marks/round-reads` (rounds before its `since` read, later
ones unread): finished rounds below while scrolled up read red ↓N (pulsing, said aloud, no layout shift); a wake-up
round's tools never turn the unread reply before it orange; a round under way is amber ⋯ ↓ until its receipt; nothing but
Dan's marks changes a round: reading a reply to its end, ↓ Latest, Follow on, the maximized text box, a hidden page or 💬,
⤒ First then ↓ Latest (in place: the first row is loaded), the conversation read again and a jump all leave it unread, and an unread round on screen keeps the pill red as ●N (↑N ●N ↓N); a
round with no reply has no read key (never unread, no dot). The ● after a reply's ☆ (phone) and a reply row's dot in the
list (both devices) toggle a round both ways, one exact write each. The pill's tap opens the rounds sheet (phone) or panel
(desktop): every round, the first unread ringed, exactly the rounds the pill counts with a red ●, placed at the earliest
unread round (phone "●2"; desktop its row focused, "●1", not your place at the newest); scrolled to the list's end, the
head counting the list itself ("↑1": the unread round above the list's view) a click target bringing it into view, the
head then "●1"; at the end with "↑1" and the ★ filter left on, the unread round still listed whole, on both devices; what woke each
(a doorbell by its pending task's command from the live state, a timer by its task row's run id, an unknown task as
"Background task", your message); Close, Escape, a tap outside leave everything exactly as it was; a round finishing
while it is open is listed unread and moves nothing in it; a round tapped lands at the top (a tall reply) and flashes a
brighter red of its own, the rounds passed over staying unread; Mark all read (one write of every unread round, the
sheet left open with the inline Undo beside its button, whose captured receipt writes back the previous explicit values, null where none); the CV-06 walks in
`round-reads` switch between two actual Manager conversations both during a held post-commit ACK and after the Undo is
offered, with exact restoration, unchanged B paint and zero B writes on desktop and phone. `marks.test.cjs` covers
multi-chunk completion, later failure, lost/reordered ACKs, original-setter reconciliation and true/false/absence.
The targeted C13 `captured-read-operations` suite adds two same-origin desktop tabs, the actual phone shell, Manager
generation renewal, pane remount and an unrelated inert background RA&S note save. These are fixture schedules, not
native iPhone/WebKit, durable browser-process recovery or cold-data acceptance. ↓ Latest; a round no longer
loaded is read around its position. The maximized text box's own pill: grey "Rounds" with nothing unread, ⋯ amber for a
round under way, "2 unread" red in the editor's top right corner beside the thumb margin, its tap opening the sheet and
a round tapped there giving the conversation back. The store answering 404 (an older pane server) leaves nothing unread,
no dot and no Mark all read, on both devices.
`rounds-map` loads the same actual pages: the grey pill at the newest message, Following, covering nothing; every round
listed, with the actual `marks.js` over an in-memory round-reads store, each finished reply row its read dot in a left
gutter (○ read, ● red unread, a message row's gutter empty), an unread round marked as one unit (red ring and deep red
ground, the first unread's ring thicker; his message row in it green with the same ring; none on a read row; the head's
count in red, as many as the pill counts and as many red dots), Mark all read leaving the pill grey, each of Dan's messages its own row in his green right above its round's reply row (↳ Reply;
a tap shows that message, flashing a brighter green of its own, one older than the window read around it; one opening a round under way before the ⋯ Under
way row), readable on 390 px in ☀ glare; every row's preview (a short message whole with no ⋯, five lines included; a
longer one its first three lines, a small ⋯ row and its last three lines, Dan's as tall as a reply's; an outline row past 2000 characters with its
true end from textEnd, and from a server without textEnd its start and the ⋯ alone); the list opening at the earliest
unread round (◎: scrolled to the conversation's top with two rounds unread, it opens on the first of them, the head "●2",
"↓2" when the list is scrolled back to its top, the pill still "↓2", and a tap on the head's red count brings that round
into view again; (c) one round unread above Dan's place and one below: opened on the earlier, from his message, in both
list modes, a ★ tap keeping it, the desktop's row focused; marked read again, opened at his place as before; (d) a Manager
opened for the first time with its outline held: on the earliest unread round in the window, then, as the outline brings
an earlier one, on that); with nothing unread the list opening where Dan is (scrolled to a middle round, its row near the list's top with the next round's rows below,
on both devices, the desktop's focused; a round tapped, read and the sheet reopened on that round again; ★-only with
him on an unstarred round, the nearest starred row above it, and a ★ tap with none above, the first starred row below;
the maximized text box's pill at the place the conversation had as the box was maximized); a long Manager conversation's rounds above
the loaded rows read from its lean outline in the background as it opens (lean=1 pages by position up to the window, so
the pill counts them too), with no read state or scroll changed, and one older than the window jumped to; an old server's 400 quiet
(the loaded rounds as before, asked once); a ☆ per row against a stub `opcItemStars` (a reply row's stars the final
reply alone, a message row's his message alone, rollback on a false answer, a star set on his message itself shown on
his row, unstar while filtered) and the ★ filter listing only individually starred rows; an unstarred question stays
absent after toggling or reopening even when its reply remains starred (and the inverse); none
without a store or before it answers. The phone sheet's height follows the ★ filter (opened ★-only on one starred row it
fits that row; ★ off grows it to its cap with the newest in view; ★ on fits the row again), and a sheet opened ★-only
before the outline grows to fit the starred rows the outline brings in above (up to its cap), the row in view unmoved. 📦 History cases on both devices cover Claude's heuristic including an interrupt,
OpenCode's exact `turnEnd` boundaries (including an invisible ending), five ordinary outline pages with no `lean`,
nothing unread and no dot in a copy that is not a Manager's, a Manager's own copy showing the same read state as live by
the same keys, none under way, task/notice wake labels, positional jumps, full-text preview ends, and native-key ☆/★ filtering with rollback
and unrelated/concurrent marks retained. Dan's rounds jump on both devices: a 660-row conversation (120 prose messages, past
the old 200-row window) read from ⤒ First down to its newest keeps every row; a round tapped in the
list (a reply, then, back at the newest, one of Dan's messages) scrolls there in place with no position read, every row still
loaded, centred and flashed; ⤒ First then scrolls to the top in place. On the desktop the 16 MiB byte cap still stops a
runaway (30 rows of about 340 KB: 24 kept, one run up to the newest).
`round-reads` uses real-time headless CDP frames for its before/after mark-repaint position checks (the same strict pixel bounds), and loads the actual `/m` page and the actual desktop viewer with the actual `marks.js` against one in-memory
round-reads store kept in the fixture's parent, so a reload and the other device talk to the same server: R1 Following at
the bottom while three rounds arrive leaves all three unread (the pill red "↑2 ●1", and "●1" with only the one on screen
unread); R2 a jump to an unread round, reading to its end and scrolling past it leave it unread; R3 the marks made by the
dots survive a reload and show on a second page (the other device); D1 a Conductor's conversation shows no dot, nothing
unread, a grey pill and its ☆, and the store is never asked about it. R1–R3 fail on the code before U1 (9939759).
A (the Programs rows' counts) on the desktop: unopened, the Manager row counts its two unread rounds by a `session=` peek
and its lean outline, right after its name in the pill's red, while the Conductor row shows none and its shard is never
read; opened, the row's count equals the pill's total; marking rounds read drops it with the pill, hidden at 0; counting
writes nothing. A fails on the code before it (no count).
B (the ●'s twin at the reply's bottom right, each device, over seven unread replies each ending in another block): the
twin on exactly the replies with the top ●, the same glyph, inside the reply; a tap on it writes that round read once
(both ○, no other gesture, nothing moved) and a tap on the top ○ unread again (both ●); the twin larger than the reply's
text (font size at least 1.3 times) and than the top ● (ink at least 1.3 times as tall); after a paragraph, a list item, a
heading and a quote on the last line at its right edge over no text, the reply no taller and no line rewrapped (its room
taken out and put back in one task); after a closing code block or table a line of its own below it, outside its scroll
area, at most one line taller; and a reply narrowed a pixel at a time until its last line runs to the right edge, the ●
a line lower at the right over no text, exactly one line taller, no line above rewrapped. Where B places the ● it
measures its ink (canvas `measureText` on the glyph's baseline), not its glyph box, which is taller than the line. Every
part of B fails on the code before it (a654dca); its size check fails on the smaller dot before it (fc7bed1).
`read-aloud-next` loads the same actual pages with the actual `read-aloud.js` (every message a saved reading, one fixture
audio element) over twenty rounds, four unread, the first above both loaded windows: in the player of a Manager's reply
both buttons at the top, side by side, at least 44 px; Next unread playing the next unread reply and leaving the round as
it was; ✓ Read & next writing exactly that round read and passing over a read round; with none after, the oldest unread
before it, said on the note line, read whole by its position; the conversation brought to each round; the last unread
round with Next unread disabled, then "All read"; one audio element for every reading; none of it in a Conductor's
conversation. It fails on the code before the buttons. Its auto-play walk (each device): the switch off by default and
kept across a reload; with it off a reply played out advances nothing; on, the countdown with its Cancel, then that reply
written read and the next playing in the same element; Cancel, +10 s past the end and closing part-way marking and
advancing nothing; the wrap with its notice; at the last unread "✓ Marked read · All read" and a stop. Its count walk:
"Next unread · 3 more" against the pill's 4, then equal to the pill once the reply is read, falling with a write from
the other device and rising when a round finishes. Those fail on the code before auto-play (6988bd7).
`rounds-list` loads the actual `/m` page and the actual desktop viewer with the actual `handle-links.js`, `item-stars.js` and
`note-editor.js` against inert readers and an in-memory `/api/item-stars`: no handle in the rounds list is tinted; a tap
(phone) or click (desktop) on an `[ap:…]` handle, a bare AP core or a short UUID in a round's preview jumps to that message
or reply and never opens View; a hold or right-click on one opens no handle menu; the same handle in the conversation still
opens View. B: a starred reply's note under its row (Markdown, a link to a new tab, outside the jump, ✎), a starred message
with no note its 📝 under its ★, an unstarred message's retained note; taps on a note or its link never jump; ✎ and 📝 open
the Edit Note window over the list and Save repaints the row; a ☆ tap only stars (with its ref), its 📝 appearing and the
★ unmoved; on the desktop a press in the Edit Note window never closes the panel. H: a handle in a row's note is tinted, a
tap or click opens View with no jump, a hold or right-click its menu, never the whole message, plain words unchanged; the
same note in ★ Starred opens View without opening its entry (`view-saved` checks the same on Recent-roots and ★ Saved
card notes: an entry of the root on screen, never a picked card or opened saved view). C: a press-and-hold (phone) or
right-click and mouse hold (desktop) opens that whole message in the ★ list's reader over the list (full screen on the
phone, a panel over 800 px wide on the desktop): Rendered · Source, Wrap, Copy of the exact text, no ⤢ Expand; the click
ending the hold never jumps; a reply above the loaded window reads whole past the lean cut from one ordinary page at its
position; the item's note, ★ and ✎ (Escape closing the Edit Note window first, then the reader); an unstarred reply's ☆
and then 📝 from the reader, its note shown in the reader and the list; Dan's own message; a moving finger opens nothing;
Close, Escape or a press outside return to the list as it was (the host hidden and empty again, the list's scroll
unchanged; the desktop row focused). Every piece fails on the code before it (A: the lists without
`data-opc-no-handles`; B and C: A's code). P3.25 then opens the actual phone sheet twice, the second pass unchanged, and finds no write or mutation on any rounds-sheet entry. E (each device): the yellow 📝 notes badge left of the grey "Rounds" pill on
its line, in the notes' yellow, the pill at least 15 px: on a middle round "📝 ↑1 ↓2" (a reply above the loaded rows, a
message and a reply below), the reply on screen counted ● with the rest by where their rows are, a note saved on a message
counted at once and gone with it (phone), and a tap showing the ★ Starred pane or tab at This conversation. G (each
device): each row's ⋯ over its jump's top right, hit there, the ☆, row and preview as without it, the time clear of it (390
and 375 px, ☀ glare); a hold on it never the row's hold; its actions per kind; Remove star and ☆ Star unasked, kept listed
under the ★ filter until it is toggled; Delete note asked; ⤢ Large view the row's hold reader; Copy; Escape closing only it.
`conversation-notes` and `desktop-item-stars` check the desktop conversation's ⋯ the same way (after the ☆, one column,
no label or line taller, per kind, ↩ Reply the label's own, a tool line's never Inspecting).
`marks.test.cjs` (node, offline) checks the marks client and the rounds engine's read state, `peek` by session key (the
watched rule, `rev`, a server without `session=`), and that `unread` counts exactly the pill's total for the same rows and
marks, live and History; the notes badge's counts (`noted`: rows above, across, on and below the screen, a message spread
over rows counted once, a noted tool call, a row not laid out, the outline's rows, entries the ★ store alone knows placed by
time, another conversation's notes never counted, no store no badge) and its label (`paintNotes`); and `placeOpening` (the
earliest unread round's first row, else Dan's place).
`history-rounds.test.cjs` also checks marker-less older bodies, an earlier outline marker retaining every message,
re-archiving, receipt wake labels and exact item-star payloads.
`test_lean_rows.py` checks the projection
(fields kept, text cut with its end as textEnd, bodies gone, star copied as is, host extras dropped) and both routes
(`lean=1` projected after the read and never passed to the reader; any other value 400).
`item-stars` loads the actual `/m` page and the actual desktop viewer (in a frame named as the editor's, so targeting is
observable) with `item-stars.js` against inert readers whose rows carry stamped stars and a fake `/api/item-stars`: a
☆ only on settled heads and tool bars (none while streaming), thumb-sized without lifting a head; one tap posts that
item's key, ref and label, nothing moved; the bar's ☆ never opens the bar and the opened top row shows the same ★; a failed
save rolls back with its note; with the keyboard up a ☆ press keeps the keyboard and holds the shell until its click; ⋯ →
★ Starred goes to the ★ tab at This conversation (every tab on the 390 px row, the composer under the list, maximize and
  back), All, the filter, a collapsed entry's head and sibling Show (no bottom buttons or
  saved copy), its always-dated time and true parenthetical (sent/called, fallback starred, unknown), today's date,
  starred and retained-noted rows on one line at 375/390 px in normal/glare, both Shows sharing the same callback without
  toggling, loading or moving the list; an opened one's short bottom buttons in one row, its reader (a call's Input and Output regions exact, Copy of
the exact saved copy, a message's Markdown rendered and Source exact, a JSON call prettified with its multi-line
string a document block, Pretty and Raw, Wrap, the choice and a reader's scroll kept through a repaint, a text
selection holding the repaint) and ⤢ Expand (full screen, the same choices, Escape and Close closing only it),
⋯ → Copy, a note, Unstar kept listed and ☆ Star without a ref; the ★ and 📝 switches (both, either alone, the one lit
handing over, the filter and scope on noted only, the ways in lighting what they promise and dropping a filter, the choice
remembered across a fresh mount); leaving the tab and coming back keeps an unstarred noted item under
📝 Noted, not starred after the stars (its saved copy, Show ↗ · Note · ☆ Star · ⋯ · ▴ and no Unstar, the filter
 reaching its note, "N starred · 1 noted"), and ☆ Star from there restores it (B: fails on the code before it, which
 drops it); Delete note in ⋯ on starred and 📝 entries, absent without a note, on desktop, phone and the Programs
 frame: cancelled confirm changes nothing, accepted writes empty text once (star kept, unstarred entry leaves the 📝 group),
 a failed delete keeps the note with its reason, and Note → Delete uses the same confirm and closes/folds after success;
 the exposed row on one contained line at 375 and 390 px with a note, starred and 📝 unstarred; the real top-layer menu's
 actions, hit-testing, arrow keys, Escape, Copy's toast and no write, marks and forced repaints removing it cleanly; and a
 long entry read to its bottom (both saved readers scrolled to their ends, its head far off screen), ▴ folding just it with
 its head near the top and the following entry in view, including the last entry's tail room, with native anchoring off
 and through the next marks repaint. `phone-glare` checks the same row widths in glare and normal mode.
 The entry's ⋯ on a closed entry, desktop (beside Show ↗) and phone (hidden; press and hold, `pointerType: touch`):
 its actions per kind (starred with and without a note, a call, 📝 unstarred), the menu at the top row's right end with
 nothing read or written, Escape; on the phone a plain tap still opening the entry, a held finger that moves opening
 nothing, a hold on the note staying the note's, and a lift with no click opening it anyway; Edit note and Add note
 opening the window with no question (Save keeps the entry closed), Delete note asked even in This conversation, Remove
 star unasked in This conversation and asked (naming the entry) in This program and All, each kept listed, dimmed, and
 restored by ☆ Star again unasked; ⤢ Large view reading a closed entry's copy once; This conversation's second line at
 375 and 390 px and on the desktop (whole, middle-elided when long, its end shown, one compact row, hidden with no
 name), and the pages' own `here()` naming the selected Manager, a session viewed read-only and the desktop's
 view-only conversation. `item-stars-hold` (a device suite: a trusted finger at 390 × 844) holds a real finger on an
 entry's head: lit while held, its menu opening as the finger lifts and staying open past the browser's own light
 dismiss, the entry never opening; a real tap on a menu item, a tap outside closing it, a short tap opening an entry
 and a drag from a head scrolling the list.
 Show in conversation for a missing item says so and flashes nothing, for
another Manager opens it as a viewed session at exactly the starred row with the selection, saved target and draft
unchanged; a History-set position opened live, an already-on-screen Claude trim tombstone opening History before
`prunedAt` is filled, live row 443 opened at History row 230 from the ★ list, and an OpenCode History tool's own bar;
Programs' opener, the list's place through leaving the tab (the entry open, its reader's scroll), and Escape leaving the
view alone. On the desktop a deliberate open targets (the control), the ribbon's ★ and the
global ⋯ show the pane (entries bare until opened; an opened message rendered; This conversation following the conversation on screen; the switches and
ways in; ⤢ Expand a panel larger than the
pane, Escape and a press outside closing only it), and Show in conversation opens the other Manager view only at exactly the starred row with
no target action, the pane staying with its entry open, through its Reload too, until Use as Send / Refine target.
`pane-toggles` loads the actual editor with the actual sessions frame and `item-stars.js` in real-time headless CDP frames (width restores use ResizeObserver): all 128 combinations of hidden panes
(the room the rest take, dividers, nothing crushed or overflowing, ★ Starred left of View, each shown pane's title whole at its
top-left over its 1px rule, never doubled, the amber rules in one line, Dictation's at its 72px floor kept inside it, none in OpenCode
mode), both dividers beside each other, a layout saved in the old order carrying its keys and widths over, ★ Starred mounted on first show, its divider, a list
scrolled with an entry open through hide and show, a mark from another device painting nothing while hidden and arriving
on show, the ribbon's ★, the global ⋯ and the 📝 badge each showing the hidden pane (pressed, remembered) at its scope, a
way in with nothing to change keeping the place, This conversation following the conversation, Show in conversation with ★
Starred alone on screen landing in the conversation pane, a Show that cannot land saying so with Programs hidden, ⤢ Expand
over the whole page, Escape leaving the pane, and a reload.
`rounds-pane` uses real CDP frames and the actual editor, sessions page, rounds painter, stars, note editor and marks client:
one element between hosts, resident and read-required jumps retaining list nodes/scroll/placement without mark writes,
independent scrolls, both pill modes, the original controls and close rules, conversation/frame changes, a real width-divider
drag with persistence, History and the standalone-page exclusion. Its 660-row / 120-prose-message fixture records five taps
per jump case (pop-up and pane, resident and read-required) plus pop-up open/paint/place, raw times, median and max in `timings`.
The fixture transport has no network latency; real position reads and sequential lean outline reads add server time. P3.26–P3.29 and P3.31–P3.33 hold a pass to its own work too: scrolling the docked list recounts its head without touching an entry (P3.26); a note fold opening or closing leaves the head counting by the rectangle rule and the next list scroll touches no entry (P3.27); a row menu's Copy text source answers that row's whole message (P3.28); older clipped rounds arriving above the docked list keep the exact reading position (P3.29); a width or height change repaints the clips and recounts the head (P3.31); a non-structural rewrite above the view keeps the reading place within 1 px (P3.32); and after a note save the next unchanged pass leaves no scanner work on any entry (P3.33). P3.35 keeps several entries' remembered places and the list head exact when they change height in one non-structural pass, in the actual docked Manager App.
`?app=` loads another `m.js` for a before/after comparison. `phone-caret.html` taps the actual `/m` text box for
real at the end of a long draft scrolled to its end: the caret lands in the last paragraph, and nothing under the finger
ever changes (iOS places the caret after the focus event, possibly later still; Chrome resolves the click earlier and cannot
show the jump itself, so these are the decisive checks): the text column's width, the text's height and scroll and the box's
place on the screen are the same at the focus (the shell already on), after it, after a real tap on the strip hides the
keyboard, and for a real tap into the maximized editor; a ResizeObserver sees exactly two text widths in all (the combined
view's and the maximized editor's). Chrome's scroll anchoring is off on the box and the page scrollbar takes no width there,
as on iOS. `?app=`/`?css=` load another `m.js`/`m.css`: the code before this rule fails it.
`phone-composer` uses actual markup/modules with isolated Chrome CDP device metrics and touch emulation:
390×844, rotated 844×390 and iPad Mini 744×1133. A mocked 450px visual viewport stands in for the keyboard,
without shrinking the layout viewport. It checks the compact phone versus growing tablet draft, keyboard-shell
home and visible conversation room, maximize/restore, no status pop-up (no badge maximized), errors marking ⋯ red until read and
the full-note log, retaining numbered JSON checks. It also checks ⌨ (in the reserved column, not over the text;
a trusted CDP touch tap, with the draft kept focused after a measured dismissal and with it blurred: every focus()
made inside a trusted event of that tap on ⌨, the first in its pointerup, on a focusable visible draft, never a blur of
it, the tap hitting ⌨ and not the strip, the caret and the box at the end, ⌨ and no strip until a keyboard is measured
(iOS's own re-sent focus moving nothing), then the shell at home with the end kept, also with `innerHeight` shrinking
along with the keyboard as on Chrome for iOS, where a scroll of the shell he did not make followed by a further resize brings
the box home again and his own touch lets that go; hidden while the keyboard is up and in the maximized box) and the dock under View against a stand-in document (focus leaving the box and the frame's width
alone, the keyboard bringing it home with the frame exactly above the composer and its top line unchanged, ⌄ and the
measured dismissal, ⌨ there) and the actual `glimpse.css` short-frame fold. `phone-manager` checks the composer under
Programs, View and Context (the same node and draft, the target chip, Send from Programs and View and Refine from View
reaching the selected Manager with the exact request, no note popping up over that view, Interrupt following that Manager's
state outside Chat); `phone-viewer` the box staying writable while a session is viewed, its Send going to the
selected Manager; `phone-no-microphone.test.cjs` that no script the page or its frames load references
`getUserMedia` or `MediaRecorder` except 🎙's `dictation.js`, which stops its tracks; `dictation.test.cjs` (Node, fake
browser audio and timers) Leg 8's roles (the big button 🎙 · ⏸ · ▶ with no hold; beside the box ⌨ · ⏎ with its clock ·
📤), 🎙's chunks on each ⏎, strict order (a slow first transcription still lands first, one Refine at a time), 📤's
tap being Finish and send and its hold menu (Finish and send only once all are in and refined, Finish sending nothing,
Cancel; the hold's own lift choosing nothing), a waiting Finish and send reported and cancelled into a plain Finish,
every finish that sends nothing ending in the final pass, a failed chunk kept in its place and resent, the held
microphone and each release (an idle hour), a dead stream (2 s of exact zeros, or its track muted or ended) replaced at
once or at the next tap while a quiet live one never is, dead again or refused stopping with "isn't hearing you", an
empty chunk said on screen, and the worklet's 16 kHz capture with pause and flush; `phone-dictation-landing.test.cjs`
(the actual `m.js`) each chunk at the end of the box after typed or Wispr text, and the keyboard up never letting a key
replace the chunk during its Refine; `structure-pass.test.cjs` the
structure pass's word check (structure edits only), the `fix` and `refine` ops (anchored, not word-checked, uncapped:
a long refine, a whole-draft one, several fixes and a long fix all land; structure and word edits side by side; a
top-heading retitle),
anchors and skips, edits on a draft that changed after the pass read it, ↶, its triggers
and cap, a draft cleared by hand counting afresh, the final pass with Send's wait and Send now, a pass never applying
while a chunk's Refine runs, with the real 🎙 a pass while it records, a long untapped chunk left to the final pass, the
final pass on a draft under 250 characters with a plain Send after it needing nothing more, and ✕ Cancel send in its
three paths (`opcStructure.gate`), the standard Refine request byte for byte as before, the structure request with a
box's own context (`between`, and without it as before), and the bar naming the headings a pass wrote;
`box-structure.test.cjs` (the actual `note-editor.js` and `reply.js` on a small fake page) the Edit Note window's and the
Reply view's pass after a region Refine (none after a whole-box one), their requests, Save or Send waiting with Save now or
Send now and ✕ Cancel, a closed note window saving nothing, ↶ and the word check;
`test_dictation.py` `dictation.py` over a fake opener (raw PCM to ElevenLabs, settings, every recording kept and pruned,
failures in plain words without the key, the doubted words: merged, trimmed, capped, left out when they cannot be
placed) and `/api/dictation` (origin, type, size, query, the restart hold). None of
them is Chrome on iOS. Normal and maximized draft checks also model a stale inner
scroll offset during focus: keyboard resizes restore the previously visible end without a focus-time scroll,
while an already scrolled-up draft, a deliberate inner scroll, range selection or mid-text edit releases/avoids
the pin. A compact box's opening tap may land short of the final character; a tall box's earlier caret is left native.
Run just that check with `--suite phone-composer`.
`refine-and-send` runs the same way at Dan's 428×751 (the actual `/m` page; inert Claude, OpenCode and Refine provider,
each provider call held until the fixture answers, fails or cancels it; a recorded Screen Wake Lock): the five-button
row whole and thumb-sized with the keyboard down and up, maximized, and at 390×844; RA&S's menu (its two choices
thumb-sized, on screen above the row, normal and maximized, moving nothing; closed by a tap outside, Escape, RA&S
again or ⋯; one menu at a time); Refine alone, its cancelling second tap, After --- and Send alone unchanged; each
choice applying, then sending exactly once the refined text through the journalled Send (Refine, then Send: the
selection or the whole box, breaks and all; After ---, then Send: the selection, the text after the last `---`, `...` or `…` line, or
the whole box; the whole box sent), on a Claude and an OpenCode Manager; nothing sent and the text kept, said by an
error that stays, when Refine fails (either choice), is cancelled (RA&S's own Cancel or the Refine button; RA&S also
cancelling Refine alone, opening no menu), the draft is edited, another chip is chosen, the box is empty or nothing
follows the last `---`; an OpenCode witness change refused by Send; RA&S and a choice in an already open menu sharing
Send's hold for an unresolved earlier Send; a session read meanwhile not stopping it; with the keyboard up, one
trusted touch on RA&S opening its choices once on its lift and a second on a choice running it once, the keyboard
and a selection kept; and the wake lock held, taken again after the page was hidden, and released by every outcome.
`phone-send-state` runs the same way at 428×751 (the actual `/m` page with `drafts.js`/`drafts.css` and
`status-toast.js`/`.css`; inert Claude host, OpenCode and provider; any pop-up recorded by an observer on the status node): a
Refine's notes and a Send's (accepted, waiting, queued, delivered) reach the status node and Status messages and pop
nothing up; the box wears `data-send-state="sending"` (its dashed band) from the Send until the exact ACK, through a three-second
wait and a receipt poll, then `delivered` (green), then nothing, the draft ring (colour, border, box-shadow) and the box's
geometry unchanged throughout; an RA&S from one draft while another is in the box, that draft's own refining pulse beside
the band; a busy Manager's queued steer; a Refine and an RA&S at max thinking, the reminder in the status node and Status
messages, and beneath a refused RA&S Send's logged error; an empty RA&S, a refused Send and a lost reply (the band kept
until its receipt) logged as errors that turn ⋯ red until Status messages is read, never a pop-up; the keyboard up and maximized; an OpenCode Manager's Send held for its
native evidence; the reduced-motion rule. `send-state.test.cjs` (`node --test`, the actual `app.js` with `drafts.js` and the
real cue) holds the desktop's: the quiet mark on each routine Refine and Send note and never on an error, a kept draft or an
uncertain reply, the costly-thinking reminder keeping its line's mark (a clean Refine and an OpenCode Manager's RA&S at max
quiet, a caveat and an edited draft plain), the cue from the press to the ACK (Claude, a busy Manager's steer, an
OpenCode Manager's RA&S), the ring untouched; `status-toast.test.cjs` no note ever popping up (quiet or not, a Manager
switch, an error, maximized), an error's unread mark on History (and the phone's ⋯) until the log opens, each page's own
`remindThinking` logged under a quiet note, an error and a caveat, and the cue's own states; `desktop-toast` the actual
header with nothing popping up, Status turning red, and the band on the actual `#transcript` beside the ring.
The desktop's ✨📤 RA&S is `refine-and-send.test.cjs` (`node --test`, the actual `app.js` offline): the button beside
Send with its menu (opened by a click, closed by a click outside, Escape or RA&S again, a click while a Refine runs
cancelling it) and following Send's availability, one send of the refined box by either choice (the passage each
refines, a fenced `---` not counting), the selection refined alone, and nothing sent on a failed or canceled
Refine, nothing after the last break line (`---`, `...` or `…`), an edited text or (the one-box page without drafts) a changed target; with drafts a
changed target is `background-refine-origin.test.cjs`'s origin binding.
`phone-programs-max` runs the same way: the actual `/m` page with the actual Programs page in its frame (three Managers of
one family, a dozen programs) at 390×844 with the visual viewport smaller than the layout viewport (664 px, as iOS reports
it): Programs maximized fills exactly that visual viewport, the family is one line and the programs list keeps at least 70%
of the frame and scrolls; one tap shows the family, another folds it, through restore, maximize again, a panned visual
viewport and 844×390; an iPad Mini (744×1133) keeps the family in full with no line.
`phone-send-reading` runs the same way at 428×751 with scroll anchoring off (the actual `/m` page with `drafts.js`, a
positional Claude reader whose epoch and generation can change, the Refine provider held): Dan reads four or five turns
up while a yellow draft's RA&S refines and he dictates into a second draft; the Send lands (his message below, the
receipt clearing the yellow draft, its ✓ chip going) and his row stays where it was; then a `stale-epoch` renewal that keeps
his row in place (the same chat and rows, placed once the scroll is still), a Manager reply after it, and the
same Manager rebound at generation 2 each leave it there, not Following; Following, a Send and a resync stay at the end;
another Manager chosen opens at its newest. Then one turn above the newest (a conversation shaped like his, each step's
thinking its own open row in the current round): reading the start of the second-to-last reply with the thinking box
above it ending at the top edge, keyboard down and up, his message arriving directly or through a `stale-epoch` resync,
and with the keyboard up a short block folding under a tool row that the conversation box's own top (above the frame)
would anchor: the round folds and the reply stays where it was; Following, a Send keeps following. The code before
these rules fails: before the resync rule the resync checks, before the anchor rule the one-turn checks (309 px).
Last, the keyboard hiding while he reads one turn above the newest, having scrolled there himself with it up (focus
kept, as iOS's hide key or Wispr's ✓ leave it, and after a blur): the reply stays within 8 px, not Following; Following,
the keyboard's coming and going keeps the end in view.
`phone-keyboard-reading` runs the same way at Dan's iPhone page (428×751) with scroll anchoring off on the whole page,
as on Safari ≤ 26 and as on his iPhone with iOS 27 (Chrome's anchoring hid the keyboard shell's jump from every other
suite), and with iOS WebKit's coordinates (every box's client position counted from the visual viewport, `window.scrollY`
where the visual viewport sits; Chrome's own in one scenario): the actual `/m` page, a 70-turn conversation read ten
turns up, and the line at the top of what is on screen of the conversation staying the top line within 8 px (the word
there within a line, the turn at the top unchanged) at every step of a keyboard cycle (the tap; the keyboard as on his
iPhone, one step to 411 px visible with the page panned 340 px, and as Safari's resizes and pans; 1.5 s of polls; the
blur with the keyboard still up; the keyboard gone), then back where it was on the screen; three cycles in a row (the
second untouched, the third after a small touch scroll); Dan's own scroll with the keyboard up kept through a keyboard
resize and the close; the same with anchoring on (no double correction); and a conversation following its newest
message following throughout. It also replays the first Programs/Context tap after focus: dismiss the
keyboard while keeping textarea focus, slide on the lower action row to reveal the views, then the
late compatibility mousedown/blur and fresh click hit-test. A trusted CDP mouse click exercises the
browser's real focus default too. The row stays under the first tap; a second attempt is never needed.
`?app=PATH` loads another `m.js`: the code before this rule fails it (on opening the
line lands near the bottom, on closing it jumps about 2,000 px up, and a second untouched cycle carries the stale hold).
`phone-rounds-timing` (a device suite) loads the actual `/m` page with `rounds-timing.js` over an inert 60-round Manager
conversation (about 360 rows, its outline read in the background) at 1024×1366, 1366×1024 and 390×844: with the flag a trusted
touch opens the sheet, the list is scrolled to its top and a trusted touch on Close closes it; the readout measured all three,
stays one line at the top that taps pass through, its Copy never covers Close and copies the whole report; the open and the
close each finish within 2 s (a headless bound, not a native iPad timing). Without the flag there is no readout, style or API
and the sheet opens and closes as before. `rounds-timing.test.cjs` (node) checks the switch: off by default, `?timing=0`
forgets, `?timing=1` remembers, and while off the page is never touched.

`phone-rotation` (a device suite that also runs unchanged in Playwright WebKit, where it sizes the frame) loads the actual `/m`
page with real frames and a real ResizeObserver, a 70-turn conversation and scroll anchoring off on the whole page (one
scenario on: no double correction): 390×844 → 844×390 → back reading the middle, the line at the top within 8 px and the same
turn, the word there within two lines, no creep over repeated turns; reading the later half, where the browser clamps and the
clamp must not start Following; 250 px above the end; landscape just above the end turned to portrait, the put-back landing at
the very end without starting Following; Following pinned; turned while Context shows, and a real press on Chat
not losing it; a tab away and back with no width change writing nothing; the iPad Mini rotated and a window narrowed to 320
px in steps and back; a width change mid-fling, and a page stalled 300 ms past its last scroll, writing nothing, then or
after; the shell on, its held line and a line scrolled to with it up; a tap between turns; a width change just after a touch,
near the loaded top, reading no page; and a row reached with Show still on screen. `?app=` loads another `m.js`: the code before this
rule fails it, the row 7,885 px off on the first turn (turn 35 of 70 becomes turn 65), and lost for good in the later half.
`phone-shell-lifetime` adds the first plain/red Latest tap after keyboard hide and while it is up (it
opens the rounds sheet; one tap on the sheet's ↓ Latest then reaches the end), trusted touch/mouse input
and a separate late-click replay, actual target bounds/click delivery through blur, a neutral-tap
control, cancellation (the sheet's controls under the same press hold) and accessibility. It checks full-height dismissal before the
next tap, focus before resize, long-draft end, repeated retained-focus reopening and the real format-2
capture's blur-with-stale-active-draft → More → late draft-focus boundary events. Those OS events are
explicit replay, never an application focus-restoration call or physical-iPhone acceptance. Its fixture serves an
in-memory round-reads store (the prose rows' stamped item keys, the 70 turns read, the red mode's new reply after the
store's `since`), so that reply's round is unread and the pill red, and stays red (●1) at the end. Last, Dan's RA&S
tap after a dictation: the keyboard up (`innerHeight` following it, as on Chrome for iOS), a press on RA&S (a trusted
touch held down through `run_phone_device_browser.cjs`'s `touchDownAt`/`touchUpAt`, or replayed), and the keyboard
going during the press (the draft's blur, or the phone's blur with the draft still reported active; the visual
viewport back to full height, its pan reset), iOS sending no click and no pointercancel: lifting in place, or read
across the pan reset, RA&S's choices open from the lift alone; moved off, nothing opens; either way the press ends
with the lift, the shell gone and the frame the whole screen again with no further touch. The code before this rule
leaves the frame at 411 px with the shell on and RA&S never acting.
`phone-wispr-first-tap` uses the same 428×751 device/coordinate boundary and actual modules, Following,
one insertion into an already-focused box (`insertText` and `insertFromPaste` probes, not a claim about
Wispr's native event type), then keyboard dismissal without blur. It records the natural views geometry:
no pre-scrolled document, forced reveal, or click on an off-screen tab. This is an evidence probe, **not**
physical-iPhone reproduction or acceptance. The measured shell dismissal now naturally exposes Programs
and its first trusted tap is checked; unchanged main left it off screen, unlike Dan's report. The separate
captured blur/late-focus replay above explains how a visible row can disappear again without a slide,
but is not a recording of his original Programs tap.
Separate recorder controls check original target/hit versus held press, blur/cancellation/view ownership,
no text in the log, and milestones surviving beyond ten seconds while continuous samples expire.
`handle-links.html` runs the actual `handle-links.js` on pane markup (prose from the actual message renderer under
`sessions.css`, a tool-bar `<button>`, a `<summary>`, a `<pre>`, highlight.js tokens, a pressable row, a link, a text box):
exactly the handles decorated, the rendered DOM unchanged, hits at each handle and none past a line's end, a click/tap
opening View with the bar, `<summary>` or row under it not acting, a plain tap unchanged, drag/scroll/selection/modifier
left alone, the hold menu (press-only selection lock, the swallowed click, Copy, Open in View), right-click and Escape, the
hover cursor, re-renders and pruning, the three Open-in-View routes, and an 8 MiB output capped at 5,000 ranges.
`handle-links.test.cjs` pins the matching rule.
`view-history.html` loads the actual View page in a frame named as /m's, with a scripted page around it. It covers:
- **roots:** a Programs root with its cards; a root from Chat looked up; a plain handle; a pasted UUID; a Dock; a spec;
  a program root;
- **entries:** added by real taps in the document, never a duplicate; ‹ › and the sheet keep the later ones; a new
  handle cuts them;
- **the strip and the sheet:** no handles inside them;
- **the pop-up:** two cards, the tapped one first; a live handle rerooting with its session active; a line asking to be
  shown in Programs; Show;
- **the turn root:** its card, Show in conversation handing the turn back, and a reload keeping it;
- **storage and reload:** a reload restoring the same entry; a `?handle=…&from=…&active=…` start (its earlier digging back
  ahead of it from Recent roots); the 50-entry bound; a corrupt store set aside;
- **Recent roots, ⋯ and maximize** (over `tests/view-roots-fake.js`, the store in memory): the one header row (thumb-tall,
  on one line at 390 px, 🕘 left to ⋯ there), the name opening the inner-history sheet and its root card the pop-up, ⋯'s
  items in order each reaching its function (Recent roots, Docks, Slice groups, Paste, where it lives, Find, Source, Copy
  MD, Refresh, Options) while maximized, the empty View's choices, the list dropped down under the row, the root on screen first with its badge, a card picked, a note typed and saved, the filter, the note rendered
  as Markdown (a heading at the note's size, a kept line break, a list, a link left to the browser that never picks the
  card, a selection holding the tap, a plain tap still picking it, the exact text without the renderer); maximize keeping
  only ‹ › and the document and asking the page around for the whole screen, and the same button restoring; ⋯ on that
  kept row (its menu under the row, inside the frame, thumb-sized items; Source closing it, Copy MD keeping its receipt open; Escape and a
  tap outside closing it; Recent roots dropped under the kept row; Controls leaving Maximized with the Controls open);
- **layout:** 390 px (three rows, no sideways page) and glare.

`boom-view` loads `boom.js` twice: alone in a plain page (an injected transport, opener and clock; no View globals) and
inside the actual View page in `/m`'s frame and the desktop pane's frame, with an inert transport that holds each
`/api/boom` body until the fixture answers it with a U56-Boom-v1 envelope (`tests/fixtures/boom/envelopes.json`, written
from the frozen interface, never a real snapshot): the exact bodies; the list's groups, cards, counts, notes, omissions,
starred programs and partial qualification; All; one program's blocks with its two separate ages and the stale-Result
note; A then B with A late, refreshes answered out of order and a failed refresh keeping its last good snapshot; the
contract's minimal fixture; the wide two-pane layout; the empty View's and ⋯'s entrances (their labels), Escape and
Close; 📄 and a tapped handle rooting View (*tapped in Boom*) with the page around's conversation bridges never called;
Maximized kept; a 300 px frame; and ⋯ at 390×700, 390×480, 375×480 and 375×360 (every item's lines inside its box, none
overlapping or clipped, the menu scrolling to its last item). Each part runs on its own, so a page without Boom still
gets ⋯ measured. `boom.test.cjs` drives the component's model in a VM (bodies, late and out-of-order answers,
failures, ages on the server's clock); `test_boom_bridge.py` the bridge and its route (fixed argv and cwd, refused
bodies, 600 s reuse and refresh, coalescing without gating, exit-2 partial data, unusable children as 502, a page gone
while waiting, quiet-restart accounting, process-group cleanup, loopback and Serve origins).

Standing agents: the browser suite `standing-agents` runs the actual `standing-agents.js` and `.css` in a desktop Programs
page and a phone Programs frame over one inert transport (both statuses folded and open, Eastern times, ▤ through
`opcSidebar.openRunning`, Chat › as `/m`'s open-session message for an OpenCode and a Claude session, the allocator's Dock
read as a Dock in the desktop View pane and `/m`'s View tab, the inbox's Items · Batches · Log sheet, its windows, Escape,
the route missing before a restart, 44 px phone targets); `node --test transcription-pane/tests/standing-agents.test.cjs`
its pure helpers and both Programs pages' hooks; `test_standing_agents.py` the owner and its two routes (fixed argv and
cwd, exits 0·3·4·5 as readings and anything else as that agent's own error, 15 s and 10 s reuse and refresh, shared
children, a page gone while waiting, the 60 s stop of a silent child's whole group, refused queries, loopback and Serve
origins). A worktree outside `__repos` cannot run the browser suites (`browser_scratch.py` looks for that ancestor).

`view-size-source` loads the actual shared View host as phone and desktop frames: held-byte KB size in normal mode and
hidden in Maximized, replacement/empty/failed renders, and clicks on Source/Rendered labels and notes visibly changing
the document without a request. Copy MD's note copies the exact source and keeps its receipt open. Dates cover one node,
all rows (beyond the display bound too), repeated occurrences, single-root and multi-row focus, heading scaffolding,
missing timestamps and row-less estates, without substituting the render clock.

`view-history.test.cjs` pins its handle identity, entry names, position cleaning, Recent-roots keys, depth badges and
card times; `glimpse-view.test.cjs` the visits, saves, re-opens, picks, notes, a pane server from before the list and the
three modes (with `/m`'s whole screen); `test_view_roots.py` the store and its route. `phone-programs.html` and
`phone-viewer.html` add each row's handle at its left, `programPosition` (two sessions on one socket, a program root,
the forest), where a tap came from, the reveal (filter reset, ancestors, in view, flash, no glance), and `/m` answering
both through its Programs frame. `phone-viewer.html` also taps a handle in a Manager's message (its turn travels with
it) and shows a turn again, on screen and in another session read from its position.
`desktop-view.html` loads, at 1400 px in real-time headless CDP frames, the actual editor page in Claude mode, the actual sidebar page in its frame and
the actual View page in that page's `desktop-view-frame` (each View frame given `src` gets the same page as `srcdoc`, its
query inlined), with an inert transport and a 140-row conversation. Real presses on handles cover:
- **the pane:** Usage collapsed first; View hidden first and loaded only on first use; View a column right of the
  conversation, which is never inert; View hidden again with the conversation at the same scroll, Paused, and Following
  kept through a reply that arrived beside View;
- **the turn root:** the first handle's URL (handle, where, turn); Show in conversation after ⤒ First (read from
  `fromSeq=111`, in view, flashed); a thinking turn opening its thinking;
- **the sidebar:** a session row's socket as a Programs root, its pop-up's card, Select in sidebar flashing the row with
  View still on screen; a row opened from the sidebar leaving View on screen; an entry added in View;
- **the editor around it:** a handle in the inspector (no held call; then the held call's turn, its row paged away and
  on screen, Show in conversation flashing its bar with no new Inspect); the header's 📄 View toggle; OpenCode mode's sheet (loaded once, the
  stored history taken up, a reroot, Close, Escape); the pane taking up the history the sheet changed;
- **layout:** one header row on top, no Controls bar; ⋯'s mouse-sized menu; 13 px reading type, no sideways page; no page
  errors.

`?shot=turn|view-open|popup|socket|reveal|sheet` stops the run at that state for a Chrome screenshot (`--window-size=1400,1000`).
`glimpse-view.html` loads the actual View page (`static/glimpse.html`/`.js`/`.css`) with the extension's actual
marked 15, KaTeX, initializer and `glimpse-md-render.js/.css`, which the fixture server's test-only `/nexus-md/` alias
serves from the NEXUS checkout in `NEXUS_MD_CHECKOUT`, else `pane-glimpse.json`, else NEXUS main (it says so loudly
when `glimpse-md-render.js` is absent there), with an inert bridge transport: the exact requests (Dock/group picks,
Node/Subtree/Dock presets, Parcel/Estate specs, options), the compact phone default and Full, painted HTML equal to
`GlimpseMd.toHtml`, raw HTML (an inline handler included) straight in, table/code/math/money/entities, Source find
(count, wrap, the grammar's errors), Copy MD whole, Refresh (never a cache refresh), last successful after a no-tab error,
the newest choice winning, the 200-block bound and Show all, 390/375 px and wide, glare following, a partial or failed
catalog and a missing renderer file; and the row list from the daemon's real `include_rows` replies
(`tests/fixtures/glimpse-rows/`, recorded from S1's code): painted by the real `renderRowList` (spied, never replaced),
its row DOM equal to the extension's row oracle (case `canonical-no-icons`, America/New_York), no icons, a tap's exact
focused spec, a repeated node's two occurrences, taps A/B answered in both orders, a failed tap's labelled snapshot, an
old daemon's late reply, old→new daemon, the 200-row bound and Show all without a request, fold, 390/375 px and wide,
touch-only taller rows and glare on the painter's inline day labels, the outline's default (folded at 390 px, open at 744
and 1280); the layout (no page header, the empty View's choices, one header row after a pick, ⋯'s Find bar, Paste and
Options panels; `?shot=layout-collapsed|layout-menu|layout-options|layout-paste`); then the two pickers' sheets with Dan's real favorite Docks
and slice-group names (`tests/fixtures/view-pickers-catalog.json`) at 390/375 px and in the desktop embed: one unwrapped
row each, the chooser's width, sideways scroll, the Docks' nesting, closed sections, a section's [n] order and a pick
(`?shot=pickers-docks|pickers-groups|pickers-desktop` stops there for a screenshot; `capture_phone_shots.py` has
`glimpse-docks`/`glimpse-groups`). `glimpse-view.test.cjs` checks the same controller offline in a VM, the row list and
its race matrix, the pickers, Saved/Document order, Full without a pasted `since`, raw_text and the notices included;
`view-pickers.test.cjs` runs the extension's own `parseSliceGroupName`/`buildNestedDisplayItems` (taken from the NEXUS
checkout the pane serves) beside the pane's copy, code and output, and skips that comparison, saying so, without one.
The image suites (`glimpse-lightbox-fixture.js`) load the actual View page with the extension's actual renderer,
`glimpse-lightbox.js/.css` and the vendored PhotoSwipe, real PNGs (`tests/fixtures/lightbox/`, written by `make.py`) at
`/files/mnt/z/lightbox-fixture/…` through the fixture server's test-only alias, and an inert transport for the render,
`/api/files/meta` and `/api/files/list`: `glimpse-lightbox` (390 px in `/m`'s frame: auto-open, immersive, synthetic
swipe, pinch, pan and double-tap, the chrome, the missing slide, chips, filmstrip, a `%20` path, Back),
`glimpse-lightbox-sheet` (the contact sheet, a missing tile, taps, Esc, a fast reopen, Refresh, a mixed document, live
tiles, inline images, Source, no meta reply), `glimpse-lightbox-desktop` (1400 px: keys, 1:1, + − 0, Space, ⛶, a click
outside, the fit clearing the chrome), `glimpse-lightbox-live` (live folders and globs, then a tapped estate of
galleries, at 390 and 1400 px) and `glimpse-lightbox-compare` (side by side: not offered at 390 px; at 1400 px two and
three groups, stepping, a nudge, Line up, the shared zoom and pan, chips, the lightbox over it, Back, an estate's live
groups). Two fixture-only shims: headless Chrome under virtual time runs no animation frames in the frame, so a frame is
a 16 ms timer, and reduced motion is on. `?shot=` names for screenshots are listed at the fixture's top.
`glimpse-view.test.cjs` also covers the image wiring (one meta read, auto-open, listings, tapped estates, side by side
offered only on a wide page). `test_files_routes.py` covers `/files/` (exact bytes, HEAD, chunks, the 304s, a new ETag
after a rewrite, `E:/` and `%20`, named 404s, 400/405/403, the guard), `/api/files/meta` (each format's size, EXIF
rotation, reasons in order, the request shape, the real bake-off PNGs) and `/api/files/list` (natural order, `*` `?` `**`
`*/` and a literal `[`, empty and missing paths and wrong kinds in order, `E:/`, `%20` urls, truncation, the guard, the
real bake-off folder). The module's pure parts (paths, live kinds, captions, labels, groups, the gallery test, keys, side
by side's picks, stepping, nudges and geometry) are `node tests/js/test_glimpse_lightbox.js` in the NEXUS checkout.
`test_phone_remote.py` covers `/m`, `/m/`, `/m-programs.html`, `/api/usage` and
`/api/opencode/{events,tool-record}` accepted with the configured Serve headers and refused with remote
OFF or foreign headers, plus each provider cache's single-flight, gap and provider `retry_at` gate (a
forced read included), the roster of two independent provider reads, and the provider age riding beside
the pane age; `test_opencode_conversation_api.py`
checks the OpenCode tool-record against the desktop inspector's own reading of the same bytes.
`test_pane_chatgpt_switch.py` covers the native GPT adapter and immutable receipts, including process-lock
serialization, lost replies/reload, external selection, fixed saved-provider resolution and actual-wire
loopback/Serve/schema guards. `test_pane_chatgpt_usage.py` covers native/mapping/home-bound caches,
late/remapped answers, current-active versus viewed provenance, unknown/legacy readings and independent
single-flight/refresh/backoff. `scripts/test_chatgpt_accounts.py` covers the public native/mapping reader;
`chatgpt-accounts.test.cjs` covers the real controller. The focused `--suite chatgpt-accounts` browser
check loads real desktop and phone markup/controller/CSS at 1400/420 and 390/375 px, including view-only,
unmapped Switch, pending/lost/reload outcomes and default-poll isolation. No fixture activates a real login.
`test_pane_accounts.py` covers the Claude account switch offline: the CLI status normalization (labels,
epoch and the public identity only — never a login folder path or a token), the one durable operation's
phases (waiting → switching → active, a refusal that leaves the account alone, a failure after the signal),
the same-operation-id and busy refusals, the one-live-Manager resume, a pane restart reading the same
record, and both routes' same-origin/Serve guards; `account-switch.test.cjs` drives the actual
`static/account-switch.js` in a VM: account-name taps never POST, separate active/viewed state,
account-labelled percentages/reset countdowns, foreign/late-response isolation, passed-reset unknown,
a stale rate-limited reading keeping its windows with the provider age and a waiting Refresh, a 429
before any reading as a quiet note with its retry countdown, ordinary
taps never forcing a read (only Refresh does),
the explicit label-only Switch, waiting → switching → active, waiting Cancel (also a lost reply),
same-ID reload recovery, and unavailable-selector/refusal text. The actual-markup phone/desktop
suites also exercise these controls with inert account/status/usage transports.
`test_claude_launch.py` does the same for New Manager's routes (the saved first messages included), then reads the new Manager
back from `/api/claude/sessions?role=Manager` before it has any message.
For a look at the phone page itself, `python3 transcription-pane/tests/capture_phone_shots.py
--out /mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts/phone-shots` writes iPhone-sized (390×844) PNGs of chat, a chess move with its `fen` board, an open tool (an Edit's Diff and
Readable input), its Diff alone (`tool-diff`) and a large one at its first bound (`tool-diff-large`), a Write whose Markdown content renders inside its JSON, a JSON-then-Markdown output, Wrap off, thinking, a
refined passage, each maximize view, the ⋯ menu, What Refine sends in both modes, the ＋ New Manager
form (folded and open) and the new Manager selected, the model/thinking sheet, Context, Programs before, after one and after
two taps of its control, and three sessions viewed read-only (a Conductor, a worker's open tool, an
OpenCode helper), a busy worker's open glance and its ⤢ Large sheet, and the View tab (`glimpse`: a Dock after Full;
`glimpse-compact`: its cold headings-only default; `glimpse-rows`: its row list by modified with a row tapped;
`glimpse-source`: Source with find; `glimpse-large`: a large group at its
200-block bound; `glimpse-wide`: the page on its own, run with `--size 1280,900`; `glimpse-layout-collapsed|outline|max|menu|
roots|paste|options|find|docks|empty`: View's header row as it is, maximized, and what ⋯ opens, with Recent roots from the
fixture's in-memory store, not in the default set;
`--frame 744,1133 --size 744,1133 --prefix ipad-` for an iPad Mini, `--embed desktop --frame 640,1000 --size 640,1000` for the
desktop View pane's column) on the actual View page and the extension's
shared renderer, from the offline fixture
`phone-ui-demo.html`. Any of them also runs as `glare-‹view›` (the ☀ tapped first): the default set adds thirteen, and every
glare view is swept for text left dim (luminance under 0.55, or 0.3 for a meaning-coloured red or green; any faded
opacity), failing the shot if any is found; `--sweep` counts the same in the normal views (the before picture). On the desktop, `claude-voice.html` checks the Refine-context View's
draft panes and its Full prompt against the request Refine then sends, and `claude-mode.html`
checks that it opens at the newest context.

History checks: `node --test transcription-pane/tests/claude-sessions.test.cjs`
and isolated `tests/claude-sessions.html` at16000ms virtual time. The real-DOM fixture
loads actual history HTML/CSS/scripts with mocked transport; require process exit0,
`data-test-passed="true"` and zero failed checks. It covers safe complete >200K prose,
shared preview/counts, density/filter, keyed mount/pixel anchor/append/Jump latest,
ACK highlighting/Close, absent editor/target ACK and420px layout. Node/actual ephemeral
HTTP also connect production history → Handler → one mailbox → reader → existing
inspector with exact raw Copy/counts, plus actual sender/receiver channel owners.
Named wrong-adapter/guard mutations must fail real assertions, not just import errors.
The viewer's Node suites (`claude-sessions`, `claude-live-sessions`, `claude-history-gap`, `opencode-conversations`) drive
eviction with factory-injected limits such as a 200-row fixture window. The shipped default has no row cap and a
16 MiB accounted byte stop; the *shipped window* cases use that default.
Use the runners' unique disposable profiles under `oc-scratch/opencode-companion/profiles/`, never Dan's profile/live9911/9899.

Live-mode checks additionally use `tests/test_claude_live.py`,
`tests/claude-mode.test.cjs`, `tests/claude-live-sessions.test.cjs`, and the actual
markup `tests/claude-mode.html` / `tests/claude-live-sessions.html` at16000ms.
They cover dense40-call pages, host/history overlap, durable reconnect/gaps,
partial→final/replayed/result pairing, old paging, scoped context exclusions,
live selected inspector settlement, real DOM selection/focus/scroll, view-only
Claude refusal, hidden-embed polling and narrow/full-width layout. `claude-manager.test.cjs`
and `claude-manager.html` add registered Manager receipt/control/recovery/race checks.
`claude-reconnect.test.cjs` adds the batch B pane flow: Send to a sleeping Manager reconnects,
waits for readiness and delivers one new journaled Send to the rebounded generation; a refused
reconnect, an edited draft, an edit away/back, a retarget (including away/back and after the
rebind), a never-writable generation, a pending-recovery busy refusal and an
unreconciled earlier Send each leave nothing sent and the draft intact (a native-origin turn,
queued turn, permission or native retry takes the message as one host steer); ownership-unknown,
worker and history targets gain no reconnect. `test_claude_reconnect.py` adds the identity-only
facade and HTTP contract, the sleeping/ended lifecycle, expected-generation pass-through (live
newer reuse; stale expectation against an ended transport refuses) and ten-concurrent-reconnect
idempotency (one launch, no Send mutation). `claude-sessions.test.cjs` adds the sleeping
row/label and the no-reconnect rows; the actual-markup `claude-manager.html` fixture adds
sleeping → reconnect → one new-generation Send, and `claude-sessions.html` the sleeping row. These are inert
transport fixtures; Dan's actual forty-input scanning/dictation ergonomics and
production activation remain unperformed.
`held-send` exercises both actual shells and both Manager backends: post-preparation draft/target
movement, draft-mark and serialization failures, non-holding reload, query-only reply loss, and
trusted desktop clicks/phone taps through the held-Send explanation and checked release (including
a late ACK and a same-UUID release from another actual page). It observes OpenCode Send/RA&S
availability before an adopted first message's released HTTP request returns, then holds a distinct
deliberate Send or the real staged Reply through the older request's completion, with independent
main and staged drafts. An independent page reload keeps the waiting Reply manual. Node race cases
also cover late transport errors, journal-write catches and the existing staged Reply's once-only wake.
Its Chrome device metrics are not a native iPhone/WebKit measurement.

    node --test transcription-pane/tests/*.test.cjs   # from the repository root; no browser or server needed
    python3 transcription-pane/tests/run_isolated_pytest.py transcription-pane/tests -q
    python3 -m unittest discover -s ../manager-sessions/claude/tests -p 'test_*.py' -v   # independent launcher tests: text/composition only

The pane runner passes ordinary pytest arguments through. It supplies and cleans up
its own temporary home and XDG directories while keeping installed test dependencies
available. Run it with the Python interpreter that has pytest and the pane's test
dependencies installed; if `python3` does not, use that environment's Python in its
place. Do not set HOME or clean up the runner's temporary home yourself. Use the same
runner for targeted pane checks; unittest discovery misses pytest-style tests.
Inspector and route tests create their own parents under external `fixtures/` and clean their temporary children. The launcher suite
needs no HOME, no native launch and no inference.

First-class OpenCode Manager coverage is in `test_opencode_managers.py`,
`test_opencode_manager_inventory.py` and `scripts/test_oc_client_ids.py`; browser-side journal,
desktop target/race and phone rules are in `opencode-manager-journal.test.cjs`,
`opencode-manager-target.test.cjs`, `opencode-managers.test.cjs` and
`phone-opencode-managers.test.cjs`. The actual-markup suites `opencode-managers` and
`phone-opencode-managers` use the real pages with inert protocol/provider fixtures; native Claude
and old OpenCode suites remain regression checks. Branch receipts retain exact runner selection,
commit/tree/dirty state and limitations; only a clean matching tree qualifies a whole commit. U41's
Manager-choice handoff cases are the `U41 P‹n› · ` tests in `claude-target-stability.test.cjs`,
`opencode-manager-target.test.cjs` and `desktop-selection.test.cjs`, the browser suites
`u41-handshake` and `u41-send-binds`, and the `U41 P4 · ` checks in `session-family-dropdown`.

Python tests mock OpenCode or use ephemeral loopback HTTP stub servers; no live prompts, credentials or paid calls
are involved. Node tests run offline VM/DOM doubles, not a live browser. Provider safety tests cover limit/incomplete/
refusal/empty/missing statuses, cancellation, full-original retention with denied clipboard and quota failures,
multi-block/normal output, model-specific budgets/explicit overrides, recovery restore/eviction, and Send
text/target/queue/thinking regressions. Subscription-route tests cover the exact `/api/note-writer` body with
its optional output allowance, the existing bounded network/HTTP retry without an API fallback, no browser key,
and completion-only text with no partial input or result-clipboard replacement.
The extension's `tests/watcher.html` checks the installed-version selector structure in isolated headless Chrome.

Selection-context regressions: `tests/refine-context.test.cjs` covers all three providers, real OpenCode/native
context reads, separate chat-history and draft blocks in draft order, the draft sent whole beyond the chat budget,
the 256 KiB per-side ceiling with Unicode-safe nearest-end cropping, selection edges/whitespace, original
recovery/edit guards, saved prompt overrides, the formatting and emoji rules of the default prompt and both Refine
entry points. The retained actual-markup `tests/refine-context.html` suite runs through `run_browser_checks.py` with
inert history/provider transport and checks real textarea ranges, button focus, Alt+R/Alt+Shift+R, block order,
replacement and recovery, and the red thinking reminder under the status at max and xhigh (none at medium or high).

U31's one context service has its own Node checks, `node --test transcription-pane/tests/context-service.test.cjs`
(the `U31-P3`, `U31-P5` and `U31-P7` rows, with transports injected at the service's own boundary), and each client
piece runs by id: `U31-P8` in `refine-cache-adapters.test.cjs`, `U31-P9` in `refine-phone-cache.test.cjs`, and the
browser suites `u31-p8-refine-context`, `u31-p10-note-editor` and `u31-p11-reply`. The re-expressed `note-writer` and
`reply` rows run by name through `u26_named_checks.py`, with `--prefix "U31-P10 "` and `--prefix "U31-P11 "`.

Inspector checks: `tests/tool-inspector.test.cjs` covers independent state, last-click/close/stale responses,
streaming/terminal/error, full Unicode/falsy/empty/stub data, safe rendering, text selection/scroll/resize/copy,
shortcuts and memory limits. `tests/test_tool_inspector.py` adds mailbox and ephemeral authenticated HTTP tests
for origins/schema/CORS, fixed-backend association, ordering/close/heartbeat, missing/offline/oversize records
and concurrent reads. `tests/tool-inspector.html` runs the real pane markup/CSS/inspector plus real shortcut
wiring with mocked transport and inert Send/Refine spies: use isolated headless Chrome with
`--allow-file-access-from-files --virtual-time-budget=16000 --dump-dom` on its file URL; require
`data-test-passed="true"`. It checks narrow/wide layout, dividers, scrollers/text selection, focus, copy,
shortcuts, collapse/close and terminal polling, and the Diff with the real reader (recorded line numbers and
colors, Auto split/inline, the layout choice, Input's Wrap, raw Copy/captions unchanged, a selection holding a
change, replacement, the shell label, Show all, both backends). `diff-view.html` checks the shared reader alone.
`python3 transcription-pane/tests/run_browser_suite.py --receipt-dir /mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/receipts/‹dir› ‹suite›…` runs only the named
`SUITES` with the same runner and pass rule. Real pointer capture is VM-tested; physical drag ergonomics,
real authenticated association and live remount/virtual-scroll/session-switch behavior still need Dan's check.
JSON tests also cover exact raw OFF/copy, independent defaults/selection changes, numeric/string lexeme
fidelity including structured wire values, mixed-prefix suffix preservation, invalid/ambiguous input,
format/expansion bounds, selected-text repaint deferral and a deterministic nested JSON corpus. Browser
fixtures exercise the actual labeled controls and narrow/wide layout with mocked requests; physical keyboard
activation and real tool formatting/copy remain live checks.
Readable/size regressions additionally cover nested documents/tabs, one-layer backslash literals, keys vs values,
array indexes, duplicate keys/numeric/suffix fidelity, exact raw Copy and UTF-8 byte captions across toggles,
safe document DOM, selected-text repaint deferral, reading limits and narrow split-view controls. Python HTTP
fixtures prove exact backend part-wire forwarding and the fixed shared-script route without real credentials.
