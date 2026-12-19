'use strict';

// The Help modal's content (help.js renders it; the ❓ Help button on the desktop header and the /m top row opens it).
// Data only, top to bottom as the modal shows it:
//   glance   the organizing table, always at the top: {title, sub, columns, rows: [{section, kind, sub, cells}], whyTitle, why}.
//            A tab may carry a `glance` of its own, in the same shape: it shows in place of this one while that tab is open.
//            This one is tabs[0]'s: six questions (what do I say, what does the fork do, what comes back, again or later,
//            a question about a program, telling an agent), each answered for you, the Manager and what happens then, each
//            opening its section in order; then four things to hold on to.
//   tabs[0]  Jobs · Questions · Messages (id `kinds`), in the 🎼 Conductors tab's shape, 80% what you say and get, the rest
//            the commands and records beneath: {id, title, columns, jump, sections}. `columns` names the three cells every
//            entry answers when closed (what you say · what happens · what comes back). Its six sections follow the glance's
//            questions (how it works; jobs, the fork family first; what comes back; again, or later; questions or looks;
//            messages), then a worked example and the boom stage by stage, then three asides (doorbells, edge cases, and
//            pages, commands and code). Its ids carry no prefix (they predate the convention); other tabs link into `jobs`,
//            `questions`, `messages` and `edges`. Its categories (help.css): `forklift` every fork, `worker` a worker the
//            Manager writes a prompt for, `quick-program` a program, `program-worker` inside a program, `follow-up`,
//            `ask`, `boom`, `steer`; none (grey) for what you do. Every entry's last field is `Where it is written`.
//            A section is {id, title, sub, lead?, cards?, items, aside?}; an item is one of
//              {group, sub?, cat?}                  a heading inside the section
//              {note, mark?}                        a plain line, not expandable. `mark` puts a badge on it and sets it apart:
//                                                   'Today' (true only for now), 'Not yet' (not built), 'Not settled' (still to rule),
//                                                   'Yours' (outside this system: yours to set up, decide or back up)
//              {table: {columns, rows}} · {text: [...]} · {list: [[name, text] ...]}
//              {code: [...]}                        a worked example or a small flow sketch, one line a string, shown as
//                                                   written ("# " a remark)
//              an entry: {id, cat, name, toc?, cmd?, tag?, small?, in, lives, back, brief?, run?, runLabel?, fields?, fine?}
//            An entry's `brief` is [{title, lines}] (why, the trade-off), `run` the command lines ("# " starts a remark;
//            `runLabel` names the block when it is an example and not a command), `fields` [[label, text] ...], `fine` the
//            fine print. `cat` picks its colour (help.css); `toc` is a shorter name for the table of contents.
//   tabs[1]  the allocator: a second tab of sections, the same shape, with its own `glance` (the five steps from your
//            words to a Conductor's next worker) and its own three `columns` (in plain words · exactly · who works it
//            out). Section and entry ids are unique across tabs (its own start `al-`): managerHelp.show(id) finds the tab
//            by the section's id. Its `jump: true` gives every section with several group headings a row of chips that
//            jump to them (on the phone a second row, kept in view).
//   tabs[2]  the inbox: a third tab of sections, the same shape, with its own `glance` (five steps from a program's
//            message to its answer) and its own three `columns` (in plain words · exactly · who does it). Its section
//            and entry ids start `ib-`; its `jump: true` works as the allocator's.
//   tabs[3]  the program shapes: a fourth tab of sections, the same shape, with its own `glance` (four shapes, each by its
//            front end · its legs · its back end) and its own three `columns` (what it does · its default seat · where
//            that is set). One section a shape, each with a flow sketch (a `code` item), then an aside on where each seat
//            is set. Its section and entry ids start `ps-`; its `jump: true` works as the allocator's. Its categories
//            borrow the inbox's colour names (help.css has none of its own yet): `ib-in` the front end, `ib-answer` the
//            legs, `ib-sort` the back end, `ib-record` support, `ib-relay` the DeepSeek and relay notes, `ib-batch` a
//            script, `ib-you` a page.
//   tabs[4]  the Conductors: a fifth tab of sections, the same shape, with its own `glance` (a Conductor in seven
//            questions, each answered for a quick program, for a full program and for both) and its own three `columns`
//            (in plain words · exactly · who does it). Nine sections, then one aside; its section and entry ids start
//            `cd-`; its `jump: true` works as the allocator's. Its categories are its own (help.css): `cd-quick` a quick
//            program's, `cd-full` a full program's, `cd-both` what holds in both (an entry is always one of those three);
//            `cd-you` what you or the Manager do, `cd-record` a page or a record, `cd-code` a command or code, `cd-limit`
//            a limit or a failure. Every entry's last field is `Where it is written`: the page and the code that own the
//            rule. It is a pass of its own: it links into the kinds, allocator and inbox tabs, never into tabs[3]. Its
//            shape (a glance of questions, sections that open with a lead and cards, a worked example, a pages aside) is
//            the one tabs[0] follows.
//   tabs[5]  Archiving and backups: a sixth tab of sections, the same shape, with its own `glance` (eight layers, each
//            by what it does · when · what stays yours) and its own three `columns` (in plain words · exactly · when,
//            and who). Nine sections (the big picture, then one a layer, in the table's order), then one aside; its
//            section and entry ids start `ab-`; its `jump: true` works as the allocator's. Its categories are its own
//            (help.css), and say what kind of thing a card, heading or row is: `ab-copy` a copy this system makes,
//            `ab-guard` a guard against a delete, `ab-archive` old material moving out, `ab-clock` a timer or a command,
//            `ab-tell` a message or a record, `ab-check` setting it up and checking it; and `ab-yours`, orange, for what
//            this system leaves to you (an external backup, files Git ignores, the seal). A note there may carry the
//            mark 'Yours' for the same line. Every entry's last field is `Where it is written`; every schedule and
//            limit it states belongs to a file or a page named beside it, and tests/help-modal.html reads the unit
//            files and the three config files to hold the tab to them.
//   tabs[6]  the Glossary: {id, title, intro?, glossary: [{title, terms: [{term, also?, text}]}]}. No key or alias may
//            name two terms: help.js keeps the last one, in every tab (the test fails a repeat).
// `code` and `run` lines are shown raw: no `code`, **bold** or [[term]] markup inside them.
// Lists of lines are paragraphs, a line starting "- " a bullet. Text takes `code`, **bold**, *italic*, [[term]] (or
// [[term|shown]]): a Glossary term, defined on hover or tap; and {{id|words}} (or {{id/entry|words}}): a link to that
// section, or to one entry in it, in whichever tab holds it. tests/help-modal.html fails a [[term]] the Glossary lacks
// and a link whose section or entry does not exist.
// Keep every line true of today's code: when a way of handing an agent work, asking it or telling it something changes,
// change it here with the other documentation (❓ IN-APP HELP [ap:41RJSJ] in the Manager App's Dock [ap:3FAH7A]).
window.opcHelpContent = {
  checked: '2026-12-18 · delete-guard Desk review, approved decisions and live mode checked against scripts/claude_headless/delete_guard.py, scripts/oc_delete_guard.py and docs/delete-guard.md; '
    + '2026-12-18 · Conductor handoff and Manager resume entries checked against scripts/oc_handoff.py and scripts/oc_launch.py; '
    + '2026-12-18 · fork launch, reporting, ring and Room wording checked against scripts/oc_seat.py, scripts/oc_ring.py, scripts/oc_room.py, scripts/oc_fork_packet.py and scripts/engine/seats/forks.py; '
    + '2026-12-15 · Destination 2 help-content cleanup: retired internal symbols removed, affected entries updated for the Room-recorded `engine` field, the daily archive in `scripts/oc_archive_daily.py`, and the stateless native-onset backup warning against `docs/backup.md` and `static/backup-warning.js`; 2026-12-08 · one-line phone warning strip and scrollable overlay against `phone-warning-stack.js`, `phone-warning-stack.css` and `backup-warning.js`; '
    + '2026-12-04 · Desk routing icons, Sent to you, the explanation/report slot, Generate report, the attention ring and three-line titles against `desk-history.js`, `desk-history.css`, `message-markdown.js`, `desk_history.py` and `server.py`; 2026-12-03 · compact Desk conversation messages and direct ruling links against `desk_records.py`, `message-markdown.js`, `handle-links.js`, `desk-history.js` and `glimpse.js`; shared ElevenLabs dictation against `dictation-flow.js`, `dictation.js`, `boom-question.js`, `note-editor.js` and `reply.js`; the boom question window’s model and thinking-level pickers against `boom_bridge.py`, `boom.js`, `boom-question.js` and `oc_view_research.py`/`oc_view_answer.py`/`gpt62_launch_guard.py`; '
    + '2026-12-02 · against `scripts/oc_seat.py`, `oc_quick.py`, `oc_ask.py`, `oc_steer.py`, `oc_socket_wait.py`, `oc_view*.py`, '
    + '`scripts/claude_headless/quick_agent.py`, the Manager\'s instructions and the Program Conductor Toolkit; 2026-11-15 · `ask` against the rebuilt `oc_ask.py`, '
    + 'and the boom against the built `oc.sh view --help`: every question in tool mode, its times and costs as measured live; '
    + 'again that evening, the boom\'s two modes, `-v --no-summary` and `ask`, against `oc_view*.py` and `oc_ask.py` as built; '
    + '2026-11-16 · what the boom\'s readers receive, stage by stage, against `oc_view_story.py`, `oc_view_research.py`, `oc_view_sources.py`, `oc_view_run.py`, '
    + '`oc_view_summary.py`, `oc_view_answer.py`, `oc_view_cache.py` and `oc_pack.py` at `75603a9`; '
    + '2026-12-05 · Neon account usage checked against the shared native hourly owner, subscription registry, posture and App cache; operator-declared attribution and hand fallback follow [ap:QCMBFC] and [ap:2RELX2]; '
    + '2026-11-18 · the allocator tab rewritten for the allocator as it runs from that day (one Opus agent, Allocator-NNN; the old solver\'s tab and its Glossary removed): against `oc_posture.py`, `usage_db_quota.py` (`pace_report`, `_segments`, `_burns`), `oc_allocator_agent.py`, `oc_seat_posture.py`, `oc_usage_ledger.py` and `config/allocator-providers.json` on `main` at `995bc532` (the DeepSeek plans banded from estimates since `776b38dc`); the allocator\'s job page, status page, seat ladders, menu and wake records; and its reading of 20:23 UTC that day, which the worked example traces and `oc.sh posture --at` replays; 2026-11-18, evening · the allocator tab corrected against its factual check [ap:T9JZIE] (23 findings and 3 clarity notes, each verified first) on `main` at `887f3eae`, Open Design\'s real weekly meter (`d538f79a`) included; '
    + '2026-11-19 · the inbox tab (📥 Inbox · batched Manager messages) written against `oc_inbox_agent.py`, `oc_steer.py` (`run_inbox`, `voice`, `compose`, `manager_reply`) '
    + 'and `oc_managers.py` (`current_target`, `inbox_target`) on `main` at `f896f7da` (the inbox landed at `17de13ba`, not started live), its job page [ap:Z08PJ3] and '
    + '`docs/REFERENCE.md`; *An agent asks the Manager* and the allocator\'s notice now say where the inbox takes their messages; '
    + 'the same day, Dan\'s ruling recorded in [ap:257TAC] written in (every program finish batched, the halt bar applied by the inbox, '
    + 'the fallback straight to the primary, three pass-through cases only); later that day, the tab brought to the inbox as landed on `main` at `1850b0ce`: '
    + 'its bell (`oc_inbox_agent.bell`, `watch`, `ring_facts`, `oc_launch.inbox_watch`), its halt bar and `rule N` '
    + '(its job page\'s *The halt bar*), its hourly check-in while no `#mgr-watch` page is open (`finding`, `oc_managers.current_watch`), '
    + 'Inbox-001\'s start-up [ap:P4IUX5] and the Standing agents history (`standing-agents.js`); '
    + '2026-11-22 · quick program legs and fork stop delivery against companion commits `e72f0491`, `441b4a20` and `9790e5d1`; '
    + '2026-11-23 · the program shapes tab (🧭 Program shapes) written against the live pages: the Universal Brief Template [ap:CDRDBM], '
    + 'its DeepSeek variant [ap:64LSA4], PRE-PASS AND FORKS, SEATS §4c, PROMPT AUTHOR, SPEC AUTHOR, UNIT SPEC, SPEC AUDITOR, READINESS READING, '
    + 'FINDINGS AUDITOR and ADJUDICATOR §2a, RELAY SERIES [ap:L3WEGW] with its guidance and LEG IN A SERIES, CAST and the seat ladders; '
    + 'and against `scripts/oc_relay.py` and `scripts/oc_seat.py` on `main` at `6614fce6`.'
    + ' 2026-11-24 · the Conductors tab (🎼 Conductors) written against the live pages: ⚡ QUICK PROGRAM [ap:XUWU84], INIT [ap:QE4RXD], '
    + 'the Handoff module [ap:Q7LJJB], the ConductorState schema [ap:U0PDIS], the Program Interface [ap:O2QNOF], CONTEXT REGIME [ap:EZ6JGQ], '
    + 'the Universal Brief Template [ap:CDRDBM], SEATS §4c [ap:H7FOFB], PRE-PASS AND FORKS [ap:EVN89Y], the prompt-author guidance [ap:24DKOF], '
    + 'BOOM-FED AUTHOR [ap:A1WY8J], FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053] and THE SIDE CHANNEL [ap:RIXJ62]; and against `scripts/oc_launch.py`, '
    + '`oc_seat.py`, `oc_common.py`, `oc_steer.py`, `oc_self_resume.sh`, `claude_headless/seat_prompt.py` and `plugins/context-status.ts` on `main` at `d11e1d39`. '
    + 'It was written as a fresh pass of its own, without reference to the program shapes tab (Dan, Manager-Session-325); with it, three Glossary lines '
    + '(*Full program*, *Policy*, *Continuation*) and three lines of the Jobs tab\'s fine print (a quick program\'s next request, twice; the Follow-up\'s context refusal, '
    + 'which now names the table that owns its numbers) were corrected.'
    + ' 2026-11-24 · the Archiving and backups tab (🗄️ Archiving and backups) written against the code on `main` at `82b85754` and this machine as installed '
    + '(the timers, and every status command); each of its rows names its own source under *Where it is written*.'
    + ' 2026-11-25 · command memory cap and its Manager notice, from `docs/command-memory-cap.md`.'
    + ' 2026-11-25 · one fork call, outside the Jobs tab\'s coming rewrite: the allocator, inbox and Conductors tabs\' fork lines, '
    + 'the Jobs tab where it misled (any fork may launch; the `--fork` re-arm; a question\'s boom answer kept for good) and the Glossary\'s fork terms '
    + '(*Fork*, *Offer*, *Programs block*, *oc.sh engage*), against `oc_seat.py`, `oc_engage.py` and `oc_view_cache.py` on `main` at `3acf3a2d`.'
    + ' 2026-11-25 · the Jobs · Questions · Messages tab rewritten in the Conductors tab\'s shape (its glance of six questions, six sections, a worked example, '
    + 'three asides: the one fork and its family, what comes back, again or later, the boom\'s history, `oc.sh engage`), against the shipped-behaviour page [ap:E4TLRL] '
    + 'and, where they differ, the code on `main` at `9dcbab2b`: `oc_seat.py` (`cmd_report`), `oc_engage.py`, '
    + '`oc_ask.py` (`qa_home`, `asked_from_outside`, `write_pointer`), `oc_view_run.py` (`show_asked`, `show_answer`, `keep_answer`), `oc_view_find.py`, '
    + '`claude_headless/manager.py` (`NATIVE_RUNTIME`) and the `--help` texts of `oc.sh view`, `seat`, `engage` and `human`.'
    + ' 2026-11-26 · the Archiving and backups tab\'s Workflowy layer brought to the frozen state as built and running: the two marks and who sets them, the refusal, work days, a release against a seal, the halted daily archive and the one command that turns it on, previews that are not write-free, and the check for old Manager Sessions; against `scripts/oc_freeze.py`, `oc_freeze_sweep.py`, `oc_archive_cut.py`, `oc_archive_daily.py`, `oc_carry_forward.py` and `oc_card.py` on `main` at `d1735c06`, the daemon\'s own descriptions of its `node` freeze verbs, and MasterSpec [ap:NMAS6N] rev 4.'
    + ' 2026-11-27 · the allocator tab brought to the allocator governing every running program (governed at defaults, done and dormant, `unlined`), '
    + 'the one writer `oc.sh allocator_queue` and the launch, resume, steer and seal events that call it, holds with `release:` and `held_at`, '
    + 'posture\'s `runaways` and the pause they allow, and its Glossary terms; the Conductors tab\'s launch, follow-up and promotion lines with them; '
    + 'against `oc_allocator_queue.py`, `oc_posture.py`, `oc_launch.py`, `oc_steer.py`, `oc_seal.py`, `program_cards.py` and `oc_seat.py` on `main` at `9aa8f376`.'
    + ' 2026-11-30 · the Conductors tab\'s *A Conductor fork* (in *How it continues*) and its Glossary term, against the specification [ap:CCKOJZ] rev 1 '
    + '(§9.4, §9.9, §12.13) with its LOCK [ap:Q5N5IY], the Toolkit page 🍴 CONDUCTOR FORK [ap:KBE3LV], and `claude_live.py`, `opencode_programs.py`, '
    + '`static/sessions.js`, `static/running-gauges.js` and `scripts/usage_db_sources.py` as changed on `cfork-u3-app` from `main` at `99d1c8c2`.'
    + ' 2026-11-30 · the Archiving and backups tab\'s Workflowy layer brought to the sweep, the cut and the schedule as merged: the sweep\'s five rules and where its list falls short, '
    + 'a live worker\'s page protecting what lies under and above it, the timer\'s run applying the sweep, and what is checked before the timer is installed, in words that hold whether that timer is off or on; against '
    + '`scripts/oc_freeze_sweep.py`, `oc_freeze.py` (`socket_overlap`), `oc_archive_cut.py` (`ripeness`) and '
    + '`scripts/systemd/oc-archive-daily.service` on `main` at `5454ed74`, and MasterSpec [ap:NMAS6N] rev 5 (§6.2, §7.3 and §11).'
    + ' 2026-12-03 · the prose flags: every free-text flag also takes a `-file` twin, `-` reads stdin, and words go in by file rather than inside a command\'s quotes. Taught once in the Conductors tab\'s reference aside, with a working `--purpose-file -` heredoc, and in the commands that carry words: quick, launch, steer, card, allocator_queue, inbox, freeze, release, view and claude follow-up; against `read_text_source` and `prose_flag` in `scripts/oc_common.py` and the parsers on `quick/free-text-funnel`.'
    + ' 2026-12-12 · the typed pointers of the Tail Packet 3 cutover, and only those: the card read from `prog.cards` with its Workflowy note a one-way copy, Owed items typed (owners, kind, urgency, `--owed-item`/`--owed-json`/`--owed-close`, `--owed none`), *Needs you* counting open items that carry Dan; and the relay\'s typed verbs (`relay land`, `piece-check submit`, `audit finder-complete`, `audit verdict`, exit 75 before migration, `relay_*` tables in `engine.sqlite3`); plus the App\'s one `GET /api/app/metadata` payload; against `scripts/oc_card.py`, `scripts/program_cards.py`, `scripts/engine/prog/cards.py`, `scripts/engine/prog/reports.py`, `scripts/engine/relay/`, `transcription-pane/app_metadata.py`, `pane_program_cards.py` and `static/app-metadata.js`.',
  glance: {
    title: 'At a glance',
    sub: 'what you say, what happens, what comes back: six questions',
    columns: ['The question', 'You', 'The Manager', 'Then'],
    rows: [
      {section: 'how', kind: '1 · What do I say?', sub: 'your own words; you never pick a tool', cells: [
        '**Say it your way.** "Engage …", "fork it", "fork boom", the Universal Engage tool, the Universal Program tool: all one thing.',
        '**One call**, in the background, and it is back with you in seconds.',
        'A **[[fork]]**, a copy of your conversation, takes your request as you said it. Nothing is retold.',
      ]},
      {section: 'jobs', kind: '2 · What does the fork do?', sub: 'it decides as it goes', cells: [
        'Nothing to choose: not the tool, not the program. You may name a program, or not.',
        'Waits for its bell, and keeps talking with you meanwhile.',
        '**Answers it itself**, asks or tells your programs, follows one up or resumes it, asks the [[boom]], or **starts quick programs** (a full one only on your words). A program you named takes it as a follow-up; one it chose is **offered** it, and may decline.',
      ]},
      {section: 'back', kind: '3 · What comes back?', sub: 'a report, and every program it touched', cells: [
        '**A short report** and a For the human page.',
        'Puts **every program the report names** in its list for you, and tells you what came of your request.',
        'The report\'s **`Programs:` lines** name each program it engaged, resumed, created or was declined by, or say `none`.',
      ]},
      {section: 'later', kind: '4 · Again, or later?', sub: 'the same fork, or finding its work', cells: [
        'Ask a follow-on, or describe the work you are looking for.',
        'May hand a follow-on to **the fork that handled something similar**. `oc.sh view --find` finds a fork\'s work as well as programs.',
        'The fork\'s **page stays**: what it did, its programs and its account for you, found again by its handle.',
      ]},
      {section: 'questions', kind: '5 · A question about a program?', sub: 'the boom, and its history', cells: [
        'Ask it, in your words. Ask again later.',
        'Runs the **boom** (or its fork does): two agents dig, about 15 minutes. What was asked, and each answer, it reads free.',
        '**Every answer is kept for good**, with a `🧾 Answer` node. Asked again past the hour: **brought up to date** in minutes, or "nothing has changed".',
      ]},
      {section: 'messages', kind: '6 · Telling an agent something?', sub: 'a steer', cells: [
        'Say it. A ruling, a correction, a piece of news.',
        'Sends **one [[steer]]**, labelled with who really sent it.',
        'The agent reads it at its next step. Back comes a **[[delivery confirmation]]** only.',
      ]},
    ],
    whyTitle: 'What to hold on to',
    why: [
      '**You never pick a tool.** Say what you want; one call starts a fork, and the fork chooses: answer, ask, tell, follow up, offer, resume, the boom, or a new program. {{how|How it works}}',
      '**A job brings back its final message only; a question, the whole answer.** A fork, a worker or a program writes its result into an [[Anchor Point]] and its last message is a summary of it: read the page. A question to one agent (`ask`) comes back whole, every reply of its turn. {{back|What comes back}}',
      '**A boom stays a question.** With no question, its writer has no tools and its one reply is everything. With a question (tool mode), the answering agent may make tool calls to find the answer: a small job *inside* the question, wholly contained by the boom. You still only ask, the answer still comes back in the output, and it is kept for good. {{questions|Questions or looks}}',
      '**Nothing is lost.** Every program a fork touched is on its `Programs:` lines and in the Manager\'s list; every boom answer is kept; a fork\'s page is found again long after its conversation. {{later|Again, or later}}',
    ],
  },
  tabs: [{
    id: 'kinds',
    title: 'Jobs · Questions · Messages',
    columns: ['What you say', 'What happens', 'What comes back'],
    jump: true,
    sections: [
      {
        id: 'how',
        title: 'How it works',
        sub: 'what you say, what happens, what comes back',
        lead: [
          '**You say what you want, in your own words, and the Manager makes one call.** "Engage …", "fork it", "fork boom", the Universal Engage tool, the Universal Program tool: all mean the same thing. The Manager starts a [[fork]], a copy of your conversation with it, and is back with you in seconds.',
          '**The fork decides as it goes.** It may answer you itself; ask, tell, follow up with or resume the programs your topic belongs to; ask the [[boom]]; or start one or more quick programs (a full program only when you ask for one). You never choose the tool, and you never have to know which programs exist.',
          '**What comes back is a short report and a For the human page.** The report\'s `Programs:` lines name every program the fork touched, and the Manager puts each one in its list for you. This tab follows that path, then questions and messages. Each section opens with the short answer; the rows under it open to the commands, the records and the page or code that owns each rule.',
        ],
        cards: [
          {cat: '', title: 'What you do', lines: [
            'Say what you want, to the Manager, in any words. Name a program if you know it; you need not. Read what comes back, and answer what only you can decide. You never pick a tool, write a prompt or remember a program a fork started.',
          ]},
          {cat: 'forklift', title: 'What the fork does', lines: [
            'Everything between your words and the result: it finds the programs your topic belongs to, looks at each, and chooses what to do about it, program by program. It owns your request until it reports, even when a program it offered it to says no.',
          ]},
          {cat: '', title: 'What comes back', lines: [
            'A short report, a For the human page, and the `Programs:` lines. Later: the same fork can be asked again, and its page is found again. A question to the boom comes back as its whole answer, kept for good.',
          ]},
        ],
        items: [
          {group: 'One request, start to finish', sub: 'what runs after you speak', cat: 'forklift'},
          {code: [
            '# 1 · you say it, in your own words:  "engage the phone paging work: is it done, and what is left?"',
            '# 2 · the Manager makes one call and is back with you in seconds (prints ‹fork id› M-‹n› and registers a completion ring)',
            "oc.sh seat quick --fork-self --row CODE --title 'Phone paging: done, and what is left'",
            '# 3 · the fork checks its room and finds the programs the topic belongs to',
            'oc.sh view --running --records',
            '# 4 · one look at each program: its state, its Conductor, its card, what was asked, and every move open now',
            'oc.sh engage "[ap:PROG]"',
            '# 5 · it chooses, program by program: read the record, ask an agent, ask the boom, tell, follow up, offer, resume, start',
            'oc.sh ask "[ap:PROG]" --wait --max 540',
            'oc.sh view "[ap:PROG]" -v --no-modal --hint-file - --wait 3000 --keep-under "[ap:RESULT]"',
            '# 6 · it saves its report, with a Programs: line for every program it touched, and its For the human page',
            'oc.sh seat report --receipt "[ap:RESULT]" --report-json REPORT_JSON --human-file HUMAN_FILE',
            '# 7 · the completion ring wakes the Manager; it reads the report, puts each program in its list, and tells you',
            '# 8 · later: the same fork can be asked again, and its page is found again',
            'oc.sh ask ‹fork id› --wait --max 540',
            'oc.sh view --find "the fork that looked at phone paging"',
          ]},
          {group: 'Who does what', sub: 'you, the Manager, the fork, a program, the boom', cat: 'forklift'},
          {table: {
            columns: ['What', 'Who', 'How'],
            rows: [
              ['Saying what you want', '**You**', 'In your own words, to the Manager. No tool to name, no program to remember.'],
              ['Starting the fork', '**The Manager**', 'One call in its background: `oc.sh seat quick --fork-self`. {{jobs/fork|A fork}}'],
              ['Deciding what to do about it', '**The fork**', 'Answer, ask, tell, follow up, offer, resume, the boom or a new program, as it goes. {{jobs/fork-programs|A fork that engages your programs}}'],
              ['Taking more work into a program', '**A program\'s [[Conductor]]**', 'A program you named takes your request as its follow-up. One the fork chose is [[offer|offered]] it, and may decline. {{jobs/fork-programs|The offer}}'],
              ['Starting a new program', '**The fork**', 'Quick programs on its own judgment; a full program only on your words. {{jobs/forklift|A fork that launches}}'],
              ['Answering a question about a program', '**The boom**', 'Two agents with tools, about 15 minutes; every answer kept for good. {{questions|Questions or looks}}'],
              ['Reporting back', '**The fork**', 'A short report with its `Programs:` lines, and a For the human page. {{back|What comes back}}'],
              ['Keeping track of every program', '**The Manager**', 'Puts each program on those lines in its table of program phrases at once, so you can name it the way the report did. {{back/programs-block|The Programs lines}}'],
              ['Telling an agent something', '**The Manager**, for you', 'A steer, labelled with who really sent it. {{messages|Messages}}'],
            ],
          }},
          {note: '**The colours.** Orange rows are a fork; blue, a worker the Manager writes a prompt for; green, a program; violet, what runs inside a program; pink, a follow-up; cyan, a question to one agent; yellow, the boom; teal, a message. Every opened row ends with *Where it is written*: the page and the code that own the rule.'},
        ],
      },
      {
        id: 'jobs',
        title: 'Jobs',
        sub: 'an agent works for you',
        lead: [
          '**A job is work handed to an agent:** you ask it to *do* something. Nearly always that agent is a [[fork]]. Whatever words you use, the Manager makes one call, and the fork does the rest, deciding as it goes.',
          'It may answer you itself; ask, tell, follow up with or resume your programs; ask the boom; or start quick programs (a full program only on your words). A **fork** handles both ordinary engagement and launching a program; a **fork boom** is a fork whose job is a question to the boom.',
          'Below the forks: the other ways work is handed out. A quick worker the Manager writes a prompt for, and a program a Conductor owns.',
        ],
        cards: [
          {cat: 'forklift', title: 'A fork: your request, as you said it', lines: [
            'A copy of the Manager\'s conversation, set to work by one call. Nothing is retold. **A fork is not a program:** its one record is its result page in the Manager\'s [[session Dock]], though it may ask, follow up with or start programs.',
          ]},
          {cat: 'worker', title: 'A worker: a prompt the Manager writes', lines: [
            'A quick worker reads only the prompt the Manager wrote for it into a [[socket]]. One agent, one result; not a program either. The Manager uses one when a fork cannot be had, or when a clean start serves better.',
          ]},
          {cat: 'quick-program', title: 'A program: a Conductor owns the work', lines: [
            'A [[Conductor]] owns the work, in a [[program root|root]] of its own that keeps every record. It is in the list of programs, with its [[📇 Card]], and it can still be found after its conversations are gone. **A fork starts one when the work needs it.**',
          ]},
        ],
        items: [
          {group: 'Forks', sub: 'one call, whatever you call it', cat: 'forklift'},
          {
            id: 'fork', cat: 'forklift', name: '🍴 A fork', tag: 'one call, whatever you call it', cmd: "oc.sh seat quick --fork-self --title 'Short title'",
            in: '"Engage …", "fork it", "fork boom", the Universal Engage or Program tool: any of them, or none. Your request is already in the conversation.',
            lives: 'The Manager makes one call. The fork, a copy of the conversation, checks its room, reads what it needs and does the job, deciding as it goes.',
            back: 'Its report and a For the human page, in its result page. Its completion ring wakes the Manager.',
            brief: [
              {title: 'What you gain', lines: [
                'A [[fork]] is a copy of the Manager\'s conversation, set to work. There is no prompt to write: one call, so it is much faster on the clock and much cheaper in the Manager\'s own tokens. And nothing is lost in a retelling: it has 100% of what the Manager knew at that moment, your own words included.',
              ]},
              {title: 'What it may turn into', lines: [
                '- **It answers you itself**, when it can.',
                '- **It asks, tells, follows up with or resumes the programs your topic belongs to.** {{jobs/fork-programs|A fork that engages your programs}}',
                '- **It asks the boom.** {{jobs/fork-boom|A fork boom}}',
                '- **It starts zero, one or several quick programs**; a full program only when your words ask for one. {{jobs/forklift|A fork that launches a program}}',
                'Which of these, and for which programs, is its own judgment, made as it goes. One duty is fixed: its report names every program it touched.',
              ]},
              {title: 'What it costs', lines: [
                'It starts as full as the Manager is. Every step it takes re-reads that long conversation, so it is a little more expensive per step, and a fork of a nearly full Manager has little room. So its first act is to check: too full to do the job properly, it chooses for itself how to go on (*First, your room*, below).',
              ]},
            ],
            run: [
              '# one call: prints ‹fork id› M-‹n› and registers a covered:M-‹n› ring (OpenCode adds --before ‹messageID› via oc_self_fork)',
              "oc.sh seat quick --fork-self --row CODE --title '‹what›'",
              '# for a program-launching fork, pass the seed-launch row:',
              "oc.sh seat quick --fork-self --row FORKLIFT.seed_launch --title '‹what›'",
            ],
            fields: [
              ['What you say', '"Engage …", "fork it", "fork boom", the Universal Engage tool and the Universal Program tool all mean this one call. Pass `--row CODE` for the fork\'s work (`FORKLIFT.seed_launch` for a program-launching fork; `MGR_TOOL.boom` for a fork boom).'],
              ['Two named inline exceptions', "The Manager self-fork title and the Conductor self-fork note stay short, one line, and single-quoted: `--title 'Dan'\\''s $58'` shows the apostrophe escape. No file or heredoc form for those two: their caller proofs refuse if Bash changes the words. Desk-031 decided this under [ap:9CZAZP], ruling [ap:X0ML97], not Dan."],
              ['OpenCode fork boundary', 'OpenCode requires `--before MESSAGE_ID` for this self-fork, in addition to the title. The `oc_self_fork` plugin tool supplies the actual native message boundary; a bare shell self-fork without it is refused. Never derive or invent that value. This is conditional on the recorded engine, not a universal extra flag for native Claude.'],
              ['The prompt goes in', 'Nothing is written for it: no socket and no job text. Its job is what was asked just before the call, and `--title` names it. Caller identity is attested by the host (`I-3`), and the call sends the fork its first input `M-‹n›`.'],
              ['First, your room', 'Its first act is `context_status`. Too full to do the job properly, the choice is its own: (a) a quick, narrow version, saying what it left out; (b) a thorough prompt, in an Anchor Point in the session Dock, for a fresh top-level quick worker that takes its role, its report naming that worker\'s id and message id; or (c), only when it is approaching 70%, back to the Manager at once, saying there is not enough room.'],
              ['Its reads', '`READS` in `scripts/oc_fork_packet.py` is a declared library inventory: *always* holds quick-worker rules; *routing* covers 🚦 PARALLEL PROGRAMS, PROGRAM ENGAGEMENT and the two program views; *launch* covers posture, Manager and host health, ⚡ QUICK PROGRAM\'s Manager part, Project Maps, shapes, seed advice, ladders and launch doctrine. The current `_start_self_fork` sends `Manager self-fork: ‹title›`; it does not collect or attach these groups. The fork makes the fresh reads its assignment needs. Automatic reading-packet integration remains an unresolved requirement; inherited conversation is not a new observation.'],
              ['The long answer lives', 'Its result page, `🍴 Result · ‹title›`, in the Manager\'s [[session Dock]]. The fork commits its report and mirrors its Markdown summary and For the human page there with `oc.sh seat report`. {{back/fork-report|The report}}'],
              ['What comes back', 'The start prints `‹fork id› M-‹n›`; when the fork finishes, its completion ring wakes the Manager, which reads the result page and committed report (`oc.sh room fork get ‹fork id›`). {{back|What comes back}}'],
              ['The ring', 'The call registers a `covered:M-‹n›` ring on the fork\'s first input (routed to `role:primary` when started by the primary Manager). Use `oc.sh ring --on M-‹n›` when you need an explicit wake, then end your turn. {{back/fork-bell|The ring}}'],
              ['Where it is written', 'The call: `cmd_quick`, `start_manager_fork` and `_start_self_fork` in `scripts/oc_seat.py`; its reads: `READS` in `scripts/oc_fork_packet.py`; structured reports: `scripts/engine/seats/forks.py`. The guidelines: PROGRAM ENGAGEMENT [ap:FWSV8B]. The Manager\'s side: `agents/prompts/manager.md` and `agents/prompts/overlays/claude_manager_runtime.md`.'],
            ],
            fine: [
              '- Refused for anyone but a Manager (`not_a_forking_role`, a fork never forks); past `fork_context_limit` (65% of the Manager\'s context; `--override-context` overrides `fork_context_limit` / `not known`); with `--standing-role`; or on OpenCode without `--before ‹messageID›` from `oc_self_fork`. The fallback is a quick worker with the context written into its socket.',
              '- `--variant` sets another thinking level. `--model anthropic/…` (Claude only) sets another model, which costs one full re-read of the conversation. `--no-wait` returns after committing `M1` without waiting for delivery.',
              '- A fork may start helpers. It never talks to you, edits no Residue or Board, and steers, seals, resumes or cancels nothing beyond your request.',
              '- The current self-fork call supplies no result-page creation receipt. The fork supplies an existing receipt Anchor Point to `seat report`; automatic result-page creation and binding at launch remain unresolved. An absent page or an old stub is not proof that the fork stopped before reporting.',
              '- An OpenCode Manager\'s fork uses `_run_opencode_self_fork` in `scripts/oc_seat.py` with `--before ‹messageID›` from `oc_self_fork`.',
              '- The held-back reads have file and receipt support in `oc_fork_packet.Packet.save`: only when invoked does it save `‹fork id›.‹group›.md` and prune to the newest 300 receipts by recorded `created_at`. That library capability is not proof that the self-fork launch gathered, saved or retained anything; automatic collection and retention on this path remain unresolved.',
            ],
          },
          {
            id: 'fork-programs', cat: 'forklift', name: '↪ A fork that engages your programs', toc: '↪ It engages your programs', tag: 'to know · to tell · to do', cmd: 'oc.sh engage "[ap:PROG]"',
            in: 'Name a program if you know it ("the phone paging work"), or just the topic. You need not know which programs exist.',
            lives: 'The fork finds the programs your topic belongs to, looks at each, and chooses: read, ask, the boom, tell, follow up, offer, resume or reopen.',
            back: 'What each program said or did, in its report, and one `Programs:` line for each.',
            brief: [
              {title: 'Which programs', lines: [
                'The ones you named come first: a handle, a phrase you have been using, or words that plainly mean one program. With none named, it looks, cheapest first: the session\'s table of program phrases, the two program views in its reads, then `oc.sh view --find`. None fits: it answers itself, or starts a program.',
              ]},
              {title: 'To know, to tell, to do', lines: [
                '- **To know:** the record first (the card; the opening of the [[standing account]]); then the one agent that holds it (`oc.sh ask`); otherwise the boom, one question to each program that plausibly holds the answer.',
                '- **To tell:** your ruling, your answer or a fact goes to a live Conductor as one recorded steer; with none live, where the next Conductor starts.',
                '- **To do:** more work for a program, as a follow-up or an offer (below); a sealed program reopened only on your words; new work with no home, a new quick program.',
              ]},
              {title: 'Follow-up or offer', lines: [
                '**A program you named takes your request as its follow-up.** **A program the fork chose is offered it**, and may decline: its Conductor is asked whether it takes it. TAKE: the fork writes the follow-up and steers it. DECLINE, or no answer within the wait: the request is still the fork\'s, and it starts a new quick program, tries another program, or brings it back to the Manager with what it tried and why. With no live Conductor there is no offer.',
              ]},
            ],
            run: [
              '# one look at each program first: seconds, no model; it sends and writes nothing',
              'oc.sh engage "[ap:A]" "[ap:B]"',
              '# the offer, to a program the fork chose:',
              'oc.sh ask "[ap:PROG]" --wait --max 540 <<\'EOF\'',
              'Offer from fork ‹sid› (Manager-Session-NNN): Dan did not name your program; I chose it for his request below. Reply TAKE and I record it as your follow-up, or DECLINE: ‹your reason›.',
              '‹your words, verbatim›',
              'EOF',
            ],
            fields: [
              ['The prompt goes in', 'Your words, verbatim: in a follow-up\'s `↪ Follow-up` note, in an offer\'s text, or as a question to an agent or to the boom.'],
              ['The long answer lives', 'In each program, where its own agents meet it: a follow-up under its job, a steer in its conversation, a 💬 Q&A filed in that program, a boom answer in its question history. The fork\'s report gathers what came of each.'],
              ['What comes back', 'The fork\'s report: the answers in the words of whoever gave them, and one `Programs:` line for each program, `engaged`, `resumed`, `created` or `declined`. {{back/programs-block|The Programs lines}}'],
              ['On TAKE', 'The fork writes the program\'s `↪ Follow-up` child, your words verbatim, with the line `Chosen by fork ‹sid›; taken by Conductor -NNN (Q&A [ap:…])`, then steers it as any follow-up. {{cd-reach/cd-r-followup|A follow-up}}'],
              ['One look first', '`oc.sh engage` prints each program\'s state, Conductor, newest workers, card, questions asked, whether it is company-facing, and every move open now with its exact command. {{questions/engage|oc.sh engage}}'],
              ['Before it reports', 'An answer that changes what a program should do next (a defect, a contradiction, a decision you took on reading it) goes to its Conductor now, by one recorded steer naming the boom\'s run id.'],
              ['Where it is written', 'PROGRAM ENGAGEMENT [ap:FWSV8B] (§1 which programs, §3 to know, §4 to tell, §5 to do and the offer, §6 before you report); `start_manager_fork` in `scripts/oc_seat.py`; ⚡ QUICK PROGRAM [ap:XUWU84], *Follow-ups*; 🚦 PARALLEL PROGRAMS [ap:8TRTVQ] for a program whose current work the request overlaps.'],
            ],
            fine: [
              '- The offer has no code of its own: it is an ordinary `oc.sh ask` with a fixed text, so its 💬 Q&A is filed in the program offered.',
              '- An agent of a program being engaged never uses this page: it asks the boom directly. {{questions/boom-inside|The boom, from inside a program}}',
              '- A running program whose current work the request overlaps gets it relayed by 🚦 PARALLEL PROGRAMS, which lets its Conductor absorb, schedule or decline it.',
              '- Everything here is a guideline, not a requirement: the fork has wide latitude. The `Programs:` lines are the one fixed duty.',
            ],
          },
          {
            id: 'forklift', cat: 'forklift', name: '🚀 A fork that launches a program', toc: '🚀 Launching a program', tag: 'a fork that starts a quick or full program', cmd: "oc.sh seat quick --fork-self --row FORKLIFT.seed_launch --title 'Short title'",
            in: 'Run, kick off, launch or start a program — or nothing at all: any fork may launch when the work needs a program.',
            lives: 'The fork prepares and launches: zero, one or several quick programs, or a full program when your words ask for one, and records each on its `🍴 Result` page.',
            back: 'Its report: what it started and why, each new program on a `created` line. The program\'s own result comes later, from the program.',
            brief: [
              {title: 'Why a fork launches a program', lines: [
                '- **Your words go straight in.** You have to explain a program to the Manager anyway, and that explanation is the best source material there is. A [[fork]] is a copy of that conversation: a straight line from your words to the program, with nothing watered down.',
                '- **It spares the Manager\'s context.** Once a program exists, the program is the source of truth. Setting it up in a fork costs the same as doing it in the Manager, without filling the Manager\'s own conversation.',
                '- **It can read the launch guidance.** Preparation needs explicit fresh reads of the current posture, overlapping programs, ladders and relevant shape guidance. The short self-fork input does not attach those checks; the automatic packet remains unresolved. Conversation inheritance is not current launch evidence.',
                '- **A quick worker would water it down.** The Manager would have to write it a prompt: an intermediary between your words and the program. Why not avoid it?',
              ]},
              {title: 'Good to know', lines: [
                '- **Not a separate tool.** Launching a program uses the same `oc.sh seat quick --fork-self` call as any other fork, with `--row FORKLIFT.seed_launch` when you ask for a program. Any fork may launch on its own judgment.',
                '- **None, one or several.** Usually none or one quick program; two or more when the work truly divides; a full program only when your words ask for one. Each new program gets a descriptive name of 4 to 20 words, which the Manager uses with you.',
                '- **It prepares, and it may dig.** It does its own preparation and can read and look things up to set the program up well. Usually that takes 3 to 5 minutes, occasionally 15 to 20.',
                '- **Catch it in time, and it can still be steered.** While it is still preparing, a message from you reaches it: the Manager sends it as a steer (see Messages). You would not usually ask it a question.',
                '- **Its report matters, but it is not the program\'s result.** It is the result of its effort to start the program. It may hold gotchas or details worth reading. The program itself is beyond this Help: programs come in many shapes. For the simplest, see Quick program, below.',
              ]},
            ],
            run: [
              '# one call: prints ‹fork id› M-‹n› and registers a covered:M-‹n› completion ring',
              "oc.sh seat quick --fork-self --row FORKLIFT.seed_launch --title '‹what›'",
              '# any fork may still launch a program on its own judgment; arm an explicit wake with:',
              'oc.sh ring --on M-‹n›',
            ],
            fields: [
              ['The prompt goes in', 'Nothing is written for it. The conversation up to the call (your request and your go) is the request. After its launch reads, the fork writes each program\'s own records itself, exactly as the Manager would: a quick program\'s job, or everything a full program starts from.'],
              ['The long answer lives', 'Its `🍴 Result · ‹title›` page in the session Dock. `oc.sh seat report` commits the structured report and mirrors it with its short For the human page together. The report gives its [[ROUTE]], a Purpose paragraph for each program it launched, its `Programs:` lines (a `created` line for each new program), the program and worker handles, and any choices, issues, or question for you.'],
              ['What comes back', 'Its final message and completion ring, pointing to the result page and committed report (`oc.sh room fork get ‹fork id›`).'],
              ['The ring', 'The call registers a `covered:M-‹n›` ring on the fork\'s first input `M-‹n›`. Its committed report records `ring_mode` (`now` or `at_end`) alongside each launched program; use `oc.sh ring --on M-‹n›` to await completion. {{back/fork-bell|The ring}}'],
              ['Steering it', 'While it prepares: `oc.sh steer "[ap:REPORT]" --sid ‹fork id› --socket "[ap:REPORT]" --rules --record --file …`, where REPORT is its result page. Once it has launched, steer the program\'s Conductor instead.'],
              ['Where it is written', '`cmd_quick`, `start_manager_fork` and `cmd_report` in `scripts/oc_seat.py`; `ForkReports` in `scripts/engine/seats/forks.py`; `READS` in `scripts/oc_fork_packet.py`. The overlap rules: 🚦 PARALLEL PROGRAMS [ap:8TRTVQ]. Launching a quick program: ⚡ QUICK PROGRAM [ap:XUWU84], *For the Manager*; PROGRAM ENGAGEMENT [ap:FWSV8B] §5.'],
            ],
            fine: [
              '- Its call sends a short assignment, not a gathered launch checklist. The fork must explicitly read the current quota, host health, overlapping programs and launch guidance it needs; inherited conversation is not a fresh observation. The automatic launch-check packet remains unresolved. Its ROUTE line says what it did about any overlap: PROCEED (it launched), PROCEED+NOTE (launched, with one spot named for care), STEERED → a program (a running program already owns the subject, so it passed your request to that program\'s Conductor instead), WAITING for a named event (it launches the program with that event as its gate; if the event is far off, it launches nothing), or ASK DAN (two of your requests contradict; it launched nothing and asks).',
              '- A reported STEERED, ASK DAN or far-off WAITING route ends cleanly, with the outcome first. The Manager tells you what happened in one line. Missing Results and unconfirmed launches still need attention.',
            ],
          },
          {
            id: 'fork-boom', cat: 'forklift', name: '🍴 A fork that asks the boom: a fork boom', toc: '🍴 A fork boom', tag: 'your word for a fork whose job is a question to the boom',
            in: '"Fork boom", or a question about a program that the Manager hands to a fork.',
            lives: 'The fork puts your question to the boom (tool mode, about 15 minutes), waits, and copies the answer, byte for byte, onto its own result page.',
            back: 'Its final message: the page\'s handle, then what stood out. The whole answer is on the page.',
            brief: [
              {title: 'What it is', lines: [
                'A job wrapped around a question. A fork puts your question to the boom, waits for it, and appends the boom\'s output to its own 🍴 Result, byte for byte. It may ask several programs, one question each, in parallel.',
              ]},
              {title: 'Why the copy', lines: [
                'The boom keeps every answer for good, with its own `🧾 Answer` node. The fork\'s copy puts the answer where its report is, word for word, so you read both in one place. With `--keep-under` naming its own result page, the answer\'s node sits there too.',
              ]},
              {title: 'What comes back is a job\'s', lines: [
                'Because a fork carries it, what wakes the Manager is the fork\'s final message, not necessarily the whole account. As for any job: read the Anchor Point.',
              ]},
            ],
            run: [
              '# the Manager, on "fork boom", in the background:',
              "oc.sh seat quick --fork-self --row MGR_TOOL.boom --title 'Boom · ‹what›'",
              '# inside the fork, one question for each program, in the background:',
              'oc.sh view "[ap:PROG]" -v --no-modal --hint-file - --wait 3000 --keep-under "[ap:RESULT]"',
            ],
            fields: [
              ['The prompt goes in', 'No socket. The fork passes your question, in your words where you gave them, to the boom on stdin.'],
              ['The long answer lives', '`🍴 Result · Boom · ‹what›` in the session Dock, with the boom\'s output appended byte for byte (`node.append_note` from the output file); the answer\'s `🧾 Answer` node beneath it when the fork passed `--keep-under`; and the boom\'s own record, for good.'],
              ['What comes back', 'The fork\'s final message, up to 20,000 characters: the page\'s handle first.'],
              ['The ring', 'The fork call\'s completion ring, as for any fork. It finishes with `oc.sh seat report --receipt "[ap:RESULT]" --report-json REPORT_JSON --no-human`: a boom-only result, no For the human page, its structured program rows naming each program it asked (`engaged … · asked the boom (run ‹id›, 🧾 [ap:…])`). Use the actual Manager metadata, route and program rows; no prose parser supplies them.'],
              ['Where it is written', '`cmd_report` in `scripts/oc_seat.py`; `scripts/engine/seats/forks.py`; PROGRAM ENGAGEMENT [ap:FWSV8B] §3; THE BOOM [ap:2BZ6DY].'],
            ],
            fine: [
              '- Byte-for-byte copying remains the fork\'s authored duty. That instruction is not included in the short self-fork input, which names the title. `seat report` accepts structured metadata and program rows; it is not a byte-copy validator or an automatic full-answer projection.',
              '- When several programs were asked the same thing, the report gives each answer in full, then the fork\'s own short comparison, marked as its own.',
              '- With no question to draw on, the Manager simply runs a plain boom itself.',
            ],
          },
          {note: '**Forking is the default for launching a program.** Ask the Manager to run, kick off, launch or start a quick or a full program and it starts a fork, and the fork launches it. The Manager prepares and launches one itself only when you ask it to, or when a fork can\'t take it (the call is refused, or a full program comes too late in the Manager\'s window). Any fork may launch a program on its own judgment.'},
          {group: 'Workers the Manager writes for', sub: 'one agent, one result · not programs', cat: 'worker'},
          {
            id: 'quick-worker', cat: 'worker', name: '⚡ Quick worker', cmd: 'oc.sh seat quick --agent AGENT --socket "[ap:JOB]" --no-wait',
            in: 'Usually nothing: the Manager chooses one when a fork cannot be had, or a clean start serves better. Or ask for a fresh worker.',
            lives: 'The Manager writes the prompt into a [[socket]] and starts a fresh agent on it, which reads only that.',
            back: 'Its final message: a short summary naming the socket, whose `## Result` holds the work.',
            brief: [
              {title: 'What you gain', lines: [
                'It starts with very little context: its standing instructions and the prompt it is given, nothing else. So it has the most room to work, and nothing irrelevant in its head.',
              ]},
              {title: 'What it costs', lines: [
                'The Manager has to write that prompt into a socket first: a few extra tool calls on the Manager\'s side, so a few more tokens and a little longer. And the worker knows only what the prompt tells it.',
              ]},
            ],
            run: [
              '# first the Manager writes the socket: an Anchor Point whose note is the prompt',
              'oc.sh seat quick --agent quick-… --socket "[ap:JOB]" --row CODE --title "‹what›" --no-wait',
              '# use the actual first-input M number from this start, not the session id:',
              'oc.sh ring --on M-<n>',
            ],
            fields: [
              ['The prompt goes in', 'The socket: an Anchor Point the Manager creates in its session Dock before the call, titled `⚡ QUICK · ‹what›`, with the whole prompt as its note. The script writes nothing in Workflowy. It sends one fixed first message that names the socket and any [[Project Map|Project Maps]].'],
              ['The long answer lives', 'In that same socket, under `## Result`, for good. No new Anchor Point is made.'],
              ['What comes back', 'Its final message, and only that one. By its instructions it is "one short summary of what you wrote into the socket", then `done`, `partial` or `failed` and the socket\'s handle. Everything it wrote before was working notes between tool calls; they stay in its history (`oc.sh peek --sid ‹id›`).'],
              ['The doorbell', 'The start registers its completion ring. To observe the actual first-input separately, `oc.sh ring --on M-<n>` uses the real M number, never a session-derived guess. A covered, gone, closed or returned wake is not proof of success: read the socket and Room facts.'],
              ['Where it is written', 'Standing instructions: agents/prompts/quick_worker_doctrine.md, staged into the managed quick-worker instructions. Code: scripts/oc_seat.py (cmd_quick and dispatch_two_tx), scripts/oc_ring.py and core Mail.'],
            ],
            fine: [
              '- --no-wait returns after committing M1 without observing its delivery. Delivery observation is separate from completion and from reading the Result.',
              '- --row CODE is optional classification for usage records; declared row codes live in config/allocator-providers.json under background_work.rows (list them with `oc.sh seat rows`).',
              '- --socket is required for an ordinary quick worker. A receipt that does not supply a first-input M number does not authorize inventing one or restoring a completion command.',
              '- Which engine a worker runs on is its Room-recorded `engine`: `claude`, `antigravity` or `opencode`, not the prefix of its agent or session id. Fresh starts use the shared `oc_backend.backend_for` router: catalog backend pins, native Antigravity aliases, the model reference and the configured Claude backend select the route. Read the actual recorded engine; an agent name alone is not a universal engine rule.',
              '- A worker starts its own [[helper|helpers]] the same way, with `--parent-seat ‹its own id›`. A helper never starts helpers.',
              '- A ring observes the named input, not the whole program lifecycle. If more work follows, read the actual continuation and successor records.',
            ],
          },
          {group: 'Programs', sub: 'what a fork starts', cat: 'quick-program'},
          {
            id: 'quick-program', cat: 'quick-program', name: '⚡ Quick program', tag: 'generally started by a fork', cmd: 'oc.sh quick',
            in: '"Run it as a quick program", or nothing: a fork starts one when the work needs it.',
            lives: 'A job note, a [[Conductor]] that owns it, and one worker at a time, in a program root of its own that keeps every record.',
            back: 'The Conductor\'s closing message: the outcome and the newest Result\'s handle. The [[📇 Card]] keeps the result.',
            brief: [
              {title: 'What it is', lines: [
                'The shape of programs is beyond this Help. But in the simplest case, a [[quick program]] is a Conductor with one worker: one bounded job, light records, and a Conductor that owns what happens next.',
              ]},
              {title: 'Why it is here: how it reports back', lines: [
                'A fork that launches one quick program records `ring_mode` (`now` or `at_end`) in its report and prints the program\'s root and Conductor message id `M-‹n›`. Arm `oc.sh ring --on M-‹n›` on the Conductor\'s input to wake when that Conductor stops.',
                '**The caveat.** A quick program can continue itself: a further worker on the same job (a [[continuation|continuation leg]]), or [[promotion]] to a full program. A Conductor that hands over to a successor, when its context is full or after a promotion, stops while the program goes on, so a ring on that Conductor can fire before the work is done. That is part of the nature of a program.',
              ]},
            ],
            run: [
              '# usually run for you by a fork, after its launch reads; the Manager can run it too, in the background',
              '# template: supply the actual parent, title, job, route, exclusions and launch authority',
              'oc.sh quick --parent "‹session Dock›" --title "…" --job FILE --route ROUTE --exclusions EXCLUSIONS --authority-file A',
              '# after the start returns the actual root, record its Purpose separately:',
              'oc.sh card "[ap:ROOT]" --purpose-file P',
              '# to wake when the Conductor stops, arm a ring on its first input message M-<n>:',
              'oc.sh ring --on M-‹n›',
            ],
            fields: [
              ['The prompt goes in', 'A file (`--job FILE`). The script creates the program\'s root, its 📇 Card and the job Anchor Point `⚡ QUICK · ‹title›`, whose note is the job file word for word: it is the contract, the first worker\'s prompt and the place of its result. Then, on the fresh and fork routes, it starts the first worker, and last the Conductor.'],
              ['The long answer lives', 'Under the program\'s root, for good. The first worker writes `## Result` into the job itself; each later leg writes into a new socket beside it. The Conductor keeps the newest one named in the program\'s state record ([[quick_state|`quick_state`]]) and writes the Card\'s Result.'],
              ['What comes back', 'The Conductor\'s closing message: one line with the outcome and the newest Result\'s handle.'],
              ['The ring', 'A ring on the Conductor\'s input (`oc.sh ring --on M-‹n›`), waking when that message is covered, gone, closed or returned; the engine also watches the program\'s Conductor.'],
              ['The routes', 'Who writes the first worker\'s prompt is the whole difference. `fresh`: a new worker reads the job and chooses its own reading. `scouted`: the Conductor scouts first, adds its findings to the job, then starts the worker. `fork`: the worker is a fork of the Manager\'s conversation (OpenCode Managers only, with `--fork-from ses_…`).'],
              ['Your next request', 'To a program you name, it is a follow-up: a new leg of the same program, even when it is done. To a program a fork chose for you, it is an offer, which its Conductor may decline. {{jobs/fork-programs|Follow-up or offer}}'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84]. Code: `scripts/oc_quick.py`, `scripts/oc_ring.py`.'],
            ],
            fine: [
              '- One primary worker at a time. When a worker stops with more to do, the Conductor starts the next leg on a new socket, as many legs as the work needs.',
              '- When the rest of the work would be better split, or needs the full procedure, the Conductor promotes the program in place, without asking: same root, same contract, same results.',
              '- `--authority-file A` carries your launch words (a file; `--authority` stays for a short line): who asked for it, in which session, and when.',
              '- `--row CODE` is optional classification. ROUTE is the caller\'s actual fresh, scouted or fork choice; the fork route needs its actual source. EXCLUSIONS is the explicit chosen policy, such as none or the actual family list, never a value inferred from the title.',
              '- A worker asks its Conductor with `oc.sh ask "[ap:PROG]" --wait --max 540` (asks use steering delivery through Mail, so a busy Conductor receives the question at the next supported native pause). `--wait` observes the correlated answer; it does not delay delivery. Explicit `--queue` requests delivery after the current turn ends. The Conductor asks the Manager with `oc.sh steer --manager --asks --file F`.',
              '- A quick program takes no second job: a new job is a new program. Your next request to the same program is a follow-up, which continues it as a new leg, even when it is done.',
              '- A fork names each program it starts with a descriptive phrase of 4 to 20 words, on a `created` line of its report; the Manager uses that phrase with you.',
            ],
          },
          {group: 'Inside a program', sub: 'its Conductor\'s tools, shown for the larger picture', cat: 'program-worker'},
          {
            id: 'program-worker', cat: 'program-worker', name: '🧭 Program worker', cmd: 'oc.sh seat dispatch',
            in: 'Nothing: the program\'s Conductor starts it, not you.',
            lives: 'The Conductor writes a socket inside the program, starts a worker on it and observes its actual first-input completion ring while continuing independent work.',
            back: 'To the Conductor: its final message. Its `## Result` stays in the socket, under the program\'s root.',
            brief: [
              {title: 'A cue into the larger picture', lines: [
                'Workers also run inside programs, started by the program\'s Conductor, not by you. A full program has many shapes: [[unit|units]], waves, independent checks, each with workers of its own. A quick program starts with one worker and may go on to use several, one after another, and its Conductor knows how to promote it to a full program.',
              ]},
            ],
            run: [
              '# the Conductor writes the socket, then:',
              'oc.sh seat dispatch --agent ‹agent› --socket "[ap:S]" --program "[ap:PROG]" --no-wait',
              '# use this start\'s actual first-input M number:',
              'oc.sh ring --on M-<n>',
            ],
            fields: [
              ['The prompt goes in', 'The socket, written by the Conductor before the call. The first message is fixed: read the Primary Worker Clause (the standing instructions every program worker reads), then read the socket and follow it exactly.'],
              ['The long answer lives', 'In the socket itself, under the program\'s root.'],
              ['What comes back', 'Its final message, to the Conductor. The Conductor judges the work from the socket, never from the message.'],
              ['The doorbell', 'The start\'s completion ring goes to its caller. A separate `oc.sh ring --on M-<n>` uses the actual first-input number; the wake is not proof of a correct Result or of the whole program finishing.'],
              ['Where it is written', 'The Primary Worker Clause and the Conductors\' pages ({{cd-how|🎼 Conductors}}). Code: `scripts/oc_seat.py` (`cmd_dispatch`, `dispatch_prompt`).'],
            ],
            fine: [
              '- `--lead` starts a [[lead seat]]: a worker that may run helpers of its own.',
              '- The agent must be one registered for program work; a quick worker\'s agent is refused.',
              '- A Claude agent runs on Claude Code, any other on OpenCode; the engine comes from the Room-recorded `engine` field, never from an id prefix.',
            ],
          },
          {
            id: 'follow-up', cat: 'follow-up', name: '↩ Follow-up', tag: 'more work for an agent, or a program, that already knows the ground', cmd: 'oc.sh steer --sid SID --writes --file F',
            in: 'Usually nothing: a Conductor sends it to one of its own workers. The Manager can, for more on the same ground.',
            lives: 'An explicit message in the existing conversation. Its file names the actual work, write authority and result home; sending it does not change the recorded socket.',
            back: 'The result at the home the instruction authorizes, plus a covering stop for the actual follow-up message. An ask uses its correlated answer.',
            brief: [
              {title: 'What it is', lines: [
                'More work in a conversation that already holds the relevant background: a correction, one more check or an extra feature. Write the instruction in a real file and send it through steering. Name any new socket and its write grant explicitly; no fixed follow-up prompt is generated.',
              ]},
              {title: 'When a fresh agent is better', lines: [
                'When the next step is large, needs a different role or needs independence (an auditor must never be the agent that did the work). Check actual context facts when available; missing model, window or occupancy stays not known, not a claimed refusal or proof of room.',
              ]},
              {title: 'A program, rather than one agent', lines: [
                'More work for a running program goes to its Conductor. While a Conductor is live, the Manager steers it (see Messages). When none can continue and the program is open, `oc.sh launch "[ap:PROG]" --resume --model MODEL --variant LEVEL` seats the next Conductor, which takes the next recorded seat number and carries on from the program\'s records. Supply the actual model and thinking level.',
              ]},
            ],
            run: [
              '# F is a real instruction file; this example is a work amendment',
              'oc.sh steer --sid SID --writes --file F',
              '# observe completion of the actual M number returned for that input',
              'oc.sh ring --on M-<n>',
            ],
            fields: [
              ['Who sends it', 'Usually a program\'s Conductor, to one of its workers. The Manager can too. Use the actual registered session id; a busy recipient can take a steer at its next supported native pause.'],
              ['The prompt goes in', 'The required `--file F`, with a caller-chosen kind: exactly one of `--rules`, `--writes` or `--asks`. The example is a work amendment, not a default kind for every follow-up.'],
              ['The long answer lives', 'At the explicitly authorized result home. A new job socket in the message does not change the session\'s stored socket or create a new launch receipt.'],
              ['What comes back', 'Mail records the input. A covering stop can satisfy a ring on that actual M number; it is not transcript answer scraping. A question is answered with `oc.sh room answer M-<n> --file F`.'],
              ['Generation resume', '`oc.sh seat resume SID` starts the next Claude or Neon generation with NO input. OpenCode has no generation resume. `--follow-up` declares admission mode; it does not send instructions, assign a socket or provide a first-input M number.'],
              ['How it is recorded', 'Room is the source for the session, messages and covering stop. Keep the actual instruction and result handles in the program\'s records; do not infer a socket reassignment from a steer.'],
              ['Not your follow-up to a program', 'Your next request to a quick program is a `↪ Follow-up` note under its job, delivered by a steer: {{cd-reach/cd-r-followup|A follow-up}}. A question for a fork that already handled something similar is an ask: {{later/fork-again|The same fork again}}.'],
              ['Where it is written', 'FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053], the agent\'s side. Code: `scripts/oc_steer.py` (`run`) sends the input; `scripts/oc_seat.py` (`cmd_resume`, `resume_session`) owns generation resume.'],
            ],
            fine: [
              '- A closed target is not an open conversation. Use actual Room facts and the returned refusal; do not fabricate a new recipient from an old id.',
              '- Generation resume and input delivery are separate acts. Neither a successful resume nor a sent message proves that the work was handled.',
              '- A quick program takes no second job, but it does take your next request, as a new leg, even when it is done: the Manager writes it under the job and steers the program\'s Conductor.',
            ],
          },
        ],
      },
      {
        id: 'back',
        title: 'What comes back',
        sub: 'a report, and every program it touched',
        lead: [
          '**A fork brings back a short report and a For the human page.** The report\'s `Programs:` lines name every program it engaged, resumed, created or was declined by, or say `none`. The Manager puts each of those programs in its table of program phrases at once, so you never have to remember a quick program a fork started: name it the way the report did, and the Manager knows which one you mean.',
          '**What wakes the Manager is the fork\'s ring:** the `covered:M-‹n›` ring recorded when the fork starts (or `oc.sh ring --on M-‹n›`). The Manager reads the report and tells you what came of it. A job\'s last message is a summary of its page: the report itself is the record.',
        ],
        cards: [
          {cat: 'forklift', title: '📋 The report', lines: [
            'On the fork\'s result page: what it did and why, the answer in the words of whoever gave it, what it created, and what is owed to you. Beside it, a short For the human page that stands alone.',
          ]},
          {cat: 'quick-program', title: '🗂️ Every program, by name', lines: [
            'One `Programs:` line for each program the fork touched, with its handle and the phrase you will know it by: an authored duty. The command validates structured program rows, not a block scraped from prose; an empty array renders `- none` and is not proof that nothing was touched.',
          ]},
          {cat: '', title: '🔔 The ring', lines: [
            'One completion ring for every fork, registered on its first input `M-‹n›` (and re-armable with `oc.sh ring --on M-‹n›`).',
          ]},
        ],
        items: [
          {group: 'The report', sub: 'saved once, read by the Manager, kept for good', cat: 'forklift'},
          {
            id: 'fork-report', cat: 'forklift', name: '📋 The report', cmd: 'oc.sh seat report --receipt "[ap:RESULT]" --report-json REPORT_JSON --human-file HUMAN_FILE',
            in: 'Nothing: the fork writes it when it is done.',
            lives: 'The fork commits its structured report and mirrors its Markdown summary and For the human page onto its result page.',
            back: 'Its final message: the page\'s handle, then the report. The Manager reads the page and tells you.',
            brief: [
              {title: 'What it holds, in order', lines: [
                '- the result page\'s handle;',
                '- `ROUTE: …` and one sentence comparing it with what else is running;',
                '- the fork\'s session id (`seats_fork_reports.fork_session`, readable via `oc.sh room fork get ‹fork id›`), the id the Manager uses to ask it again;',
                '- a Purpose paragraph for each program it launched;',
                '- the `Programs:` lines;',
                '- a line `For the human →`, linking the page for you;',
                '- the rest: what it did and why, the answer in the words of whoever gave it, **Records** (every handle and run id it made or used) and **Owed** (each program\'s question to you, your decisions, work it could start and did not);',
                '- a `RING:` line, last, when `ring_mode` (`now` or `at_end`) is set.',
              ]},
              {title: 'The For the human page', lines: [
                'Short, and it stands alone: what the fork did or found, each program it created by its phrase, and anything you must decide. The Manager quotes it and links it to you. `oc.sh human "[ap:RESULT]"` prints it again whenever you want it.',
              ]},
            ],
            run: [
              '# inside the fork: prepare the actual structured report JSON and human account first',
              'oc.sh seat report --receipt "[ap:RESULT]" --report-json REPORT_JSON --human-file HUMAN_FILE',
              '# a fork boom: its boom\'s output already appended byte for byte, no human page',
              'oc.sh seat report --receipt "[ap:RESULT]" --report-json REPORT_JSON --no-human',
            ],
            fields: [
              ['The prompt goes in', 'Nothing: it is the fork\'s own last step.'],
              ['Structured input', '`REPORT_JSON` supplies the actual `manager_session_num` integer, `manager_session_id`, `fork_kind` and `route_kind`, with structured `programs` rows for the work actually touched. The caller\'s attested identity supplies `fork_session`; an explicit different fork id is refused. `receipt_ap` may instead come from this JSON. `--report-file` only supplies `route_summary` when it is absent; it does not parse a `Programs:` block. The renderer accepts an empty program array and prints `- none`; complete program accounting remains an authored duty.'],
              ['The long answer lives', 'In `seats_fork_reports` and on the existing receipt page. The command creates a `🗣️ For the human` child only when human text is requested and no `human_page_ap` was supplied, then appends the rendered Markdown. The report commit precedes the Workflowy writes: this is not an atomic store-and-page transaction, and the mirror can fail after the report was committed. Read the committed report through Room separately from the page.'],
              ['What comes back', 'A confirmation naming the receipt page, human child and mirrored bytes; the Manager reads the result page and committed report (`oc.sh room fork get ‹fork id›`).'],
              ['Refused', 'Invalid metadata, route or structured program rows, a mismatched `--fork-session`, or without `--no-human` a missing or empty `--human-file` fails before the first report commit. A later child or Markdown-mirror failure can leave a committed report; inspect Room and the actual page rather than treating every nonzero return as nothing written. For work that touched no program, explicitly record that fact in the structured rows and authored account.'],
              ['Where it is written', 'The command: `cmd_report` in `scripts/oc_seat.py`; structured store and renderer: `ForkReports.record` and `render_report_markdown` in `scripts/engine/seats/forks.py`. PROGRAM ENGAGEMENT [ap:FWSV8B] §7. The Manager\'s side: `agents/prompts/manager.md` and `agents/prompts/overlays/claude_manager_runtime.md`.'],
            ],
            fine: [
              '- The command needs the actual existing receipt page; automatic result-page creation and binding by the self-fork launch remain unresolved. A stub alone does not establish failure or the absence of a committed report: inspect Room and the actual report and mirror outcome.',
              '- A fork whose room was too short for the job says so here: what it left out, the fresh worker it handed the job to (with that worker\'s id and message id), or that it gave the job back to the Manager. {{jobs/fork|First, your room}}',
              '- `--no-human` is a boom-only result: no human page, the boom\'s output on the page above the report.',
            ],
          },
          {
            id: 'programs-block', cat: 'quick-program', name: '🗂️ The `Programs:` lines', toc: '🗂️ The Programs lines', tag: 'and the Manager\'s list',
            in: 'Nothing. Later, just use the phrase the report gave a program: the Manager knows which one you mean.',
            lives: 'The fork writes one line for each program it touched; the Manager adds each to its table of program phrases at once.',
            back: 'Each program by handle and phrase: engaged, resumed, created, declined, or `none`.',
            brief: [
              {title: 'Why it is required', lines: [
                'A fork may start quick programs you never named. Without a line for each, the Manager would not know they exist, and neither would you. Complete program accounting is an authored duty: supply structured program rows for every program touched. The command validates those rows; it does not extract this block from narrative or reject an empty array.',
              ]},
            ],
            runLabel: 'The block, as the fork writes it',
            run: [
              'Programs:',
              '- engaged [ap:ROOT] · ‹phrase› · ‹read its record | asked its Conductor (Q&A [ap:…]) | asked the boom (run ‹id›, 🧾 [ap:…]) | told it (steer) | offered; taken as follow-up [ap:…]›',
              '- resumed [ap:ROOT] · ‹phrase› · ‹follow-up [ap:…]; Conductor -NNN started | reopened and resumed›',
              '- created [ap:ROOT] · ‹a new phrase, 4–20 words› · ‹quick program; its worker; why it needed one›',
              '- declined [ap:ROOT] · ‹phrase› · ‹its reason, in its words | no answer within the wait› · ‹what the fork did instead›',
              '- none · ‹why no program was needed›',
            ],
            fields: [
              ['The prompt goes in', 'Nothing: the fork records it in `oc.sh seat report`.'],
              ['The long answer lives', 'In `seats_fork_programs`, on the result page, and in the Manager\'s table of program phrases (`🏷️ Program phrases in use · Manager-Session-NNN`), which its Residue points at.'],
              ['What comes back', 'One line a program. A fork asked again ends its reply with its own `Programs:` lines too.'],
              ['The phrase', 'A program you named keeps the phrase you have been using. A program the fork created gets a descriptive name of 4 to 20 words: the Manager uses it with you.'],
              ['Where it is written', 'PROGRAM ENGAGEMENT [ap:FWSV8B] §7; `cmd_report` in `scripts/oc_seat.py` and `ForkReports` in `scripts/engine/seats/forks.py`. The Manager\'s side: `agents/prompts/overlays/claude_manager_runtime.md` ("add every engaged, resumed, created or declined program to your phrase table at once").'],
            ],
            fine: [
              '- A line is the record of what happened, not a plan: a program offered and declined is a `declined` line, with what the fork did instead.',
              '- A fork whose room was too short, and which touched no program, writes `- none · ‹why›`.',
            ],
          },
          {group: 'The ring', sub: 'one completion ring for every fork', cat: 'forklift'},
          {
            id: 'fork-bell', cat: 'forklift', name: '🔔 The ring', tag: 'covered:M-<n> ring via Mail', cmd: 'oc.sh ring --on M-‹n›',
            in: 'Nothing: `oc.sh seat quick --fork-self` prints `‹fork id› M-‹n›` and registers the ring automatically.',
            lives: 'The engine watches `M-‹n›` and delivers a wake when the fork finishes, closes, goes gone or returns. For a launched quick program, the fork\'s report records `RING: NOW` or `RING: AT END`.',
            back: 'A ring into the Manager\'s conversation (`role:primary` for the primary Manager); the Manager reads the fork\'s result page and committed report.',
            brief: [
              {title: 'When it wakes', lines: [
                '- **When the fork ends** (whatever its ROUTE): the `covered:M-‹n›` ring wakes the Manager (`role:primary` when started by the primary Manager).',
                '- **One full program:** when the fork ends with its launch report; the engine watches the new program separately.',
                '- **One quick program:** the fork\'s report records `RING: NOW · why` or `RING: AT END · why` (`--ring-mode now|at_end` on `oc.sh seat report`), and the Manager can arm `oc.sh ring --on M-‹n›` on any Conductor input it wants to wait on.',
                '- **Two or more programs:** once, when the fork ends, with every program named on its `Programs:` lines.',
              ]},
              {title: 'Checking status', lines: [
                'Inspect open forks and committed reports through `oc.sh room`: `oc.sh seat list --role manager_fork`, `oc.sh seat info ‹fork id›`, `oc.sh room fork get ‹fork id›`, and `oc.sh room fork list`.',
              ]},
            ],
            run: [
              '# oc.sh seat quick --fork-self prints ‹fork id› M-‹n› and registers a covered:M-‹n› ring;',
              '# to arm an explicit wake on that message (or on a launched Conductor\'s input):',
              'oc.sh ring --on M-‹n›',
              '# to inspect open forks or read a committed fork report:',
              'oc.sh seat list --role manager_fork',
              'oc.sh room fork get ‹fork id›',
            ],
            fields: [
              ['The prompt goes in', 'Nothing. Pass `--on M-‹n›` to `oc.sh ring` when arming an explicit wake, then end your turn with your covering stop.'],
              ['The long answer lives', 'On the fork\'s `🍴 Result` page and in `seats_fork_reports` (`oc.sh room fork get ‹fork id›`).'],
              ['What comes back', 'The completion wake naming the finished session and message `M-‹n›`; read the result page and committed report for the full account and `Programs:` lines.'],
              ['While the inbox covers', 'A fork\'s own `covered:M-‹n›` ring wakes the Manager directly (`role:primary` for the primary Manager); programs\' own stops flow through the engine\'s delivery table and inbox batch. {{doorbells|Doorbells}}'],
              ['Where it is written', '`dispatch_two_tx` and `_start_self_fork` in `scripts/oc_seat.py`; `scripts/oc_ring.py`; `ForkReports` in `scripts/engine/seats/forks.py`; `agents/prompts/overlays/claude_manager_runtime.md`.'],
            ],
            fine: [
              '- `oc.sh seat info ‹fork id›` reads the fork\'s Room session record; `oc.sh room fork list` lists committed fork reports.',
              '- The current launch supplies no automatic result-page creation receipt; that integration remains unresolved. Read Room\'s fork report and session facts, the actual page if one exists, and `oc.sh peek --sid ‹fork id›` for history. An absent page or a stub alone proves neither failure nor an absent committed report.',
            ],
          },
        ],
      },
      {
        id: 'later',
        title: 'Again, or later',
        sub: 'the same fork, or finding its work',
        lead: [
          '**The fork that handled your request can be asked again.** For a follow-on on the same ground, the Manager may hand your words to that fork rather than start a new one: it already holds the ground, so the answer is quicker and cheaper. It owns your request again, and ends its reply with its own `Programs:` lines.',
          '**And its work can be found again,** long after its conversation. `oc.sh view --find` finds a fork\'s result page as well as programs; `oc.sh view "[ap:RESULT]"` shows what it did; `oc.sh human "[ap:RESULT]"` prints its account for you.',
        ],
        cards: [
          {cat: 'ask', title: '💬 The same fork, again', lines: [
            'A question to the fork by its id, from its report\'s `Worker:` line, while it still has room and, on Claude, has been idle under about an hour.',
          ]},
          {cat: 'boom', title: '🔎 Find it', lines: [
            'Describe what you are looking for. A finder reads an index of every program and every fork\'s result page, and names a few, each with why.',
          ]},
          {cat: 'forklift', title: '🍴 Its page', lines: [
            'A fork\'s page shows what it did, its programs and its last words, and prints its account for you. Nothing is built and no model is called.',
          ]},
        ],
        items: [
          {
            id: 'fork-again', cat: 'ask', name: '💬 Asking the same fork again', toc: '💬 The same fork again', cmd: 'oc.sh ask ‹fork id›',
            in: 'A follow-on, in your words, on the ground a fork already covered.',
            lives: 'The Manager may hand your words to that fork, by its id, instead of starting a new one. It answers in its own conversation.',
            back: 'Its whole answer, ending with its own `Programs:` lines.',
            brief: [
              {title: 'When the Manager does it', lines: [
                'When a fork already at work on a very similar topic is not near its context limit and, for a Claude fork, has been idle under about an hour. Past that hour it starts cold and the saving erodes; otherwise it is a new fork.',
              ]},
            ],
            run: [
              '# the Manager, in the background, with your words:',
              'oc.sh ask ‹fork id, from its report\'s Worker: line› --wait --max 540 <<\'EOF\'',
              '‹your words›',
              'EOF',
            ],
            fields: [
              ['The prompt goes in', 'Your words, as an ordinary question (`oc.sh ask`). {{questions/ask|Ask}}'],
              ['The long answer lives', 'In the call\'s output, whole, and in a [[💬 Q&A]], filed by the same rules as any ask.'],
              ['What comes back', 'Every message of the fork\'s turn. A re-used fork owns the request again, and ends its reply with its `Programs:` lines.'],
              ['Where it is written', 'PROGRAM ENGAGEMENT [ap:FWSV8B], *For the Manager*; the Manager\'s side: *What comes back* in `NATIVE_RUNTIME`, `scripts/claude_headless/manager.py`. The ask: `scripts/oc_ask.py`.'],
            ],
            fine: [
              '- A fork whose conversation has been [[trimmed]] to History can be read, not asked: start a new fork.',
              '- A fork\'s own page names the line to use: `oc.sh view "[ap:RESULT]"` ends with `oc.sh ask ‹fork id› --wait --max 540`.',
            ],
          },
          {
            id: 'find', cat: 'boom', name: '🔎 Find a program, or a fork\'s work', toc: '🔎 Find it', cmd: 'oc.sh view --find',
            in: '"Find the program that reworked the phone\'s paging", or "the fork that looked at the archive timer".',
            lives: 'A finder agent reads a local index of every program and every fork\'s result page, and names none, one or a few (five at most).',
            back: 'The matches, each with why it matches and what to run next.',
            brief: [
              {title: 'What it is', lines: [
                'For work of any age whose name you have lost: a program (full or quick; live, trimmed or archived) or a fork\'s result page (`🍴 Result` or `🚜 Forklift`, live or archived). The finder reads the index, digs only when it must, and names at most five.',
              ]},
            ],
            run: [
              'oc.sh view --find "the program that reworked phone paging"',
              '# a sentence, or a quote in it, goes in by file:',
              'oc.sh view --find-file - <<\'EOF\'',
              'the program that reworked the phone\'s paging, and what it left open',
              'EOF',
            ],
            fields: [
              ['The prompt goes in', 'Your words: `--find-file F`, or `--find-file -` (or `--find -`) on stdin. The script writes the index to a local file and puts a fixed prompt, naming that file, into a new `🔎 Boom find · ‹question›` socket in the session Dock. Then it starts the finder on it.'],
              ['The long answer lives', 'In the command\'s output. The socket holds the finder\'s prompt, not the answer.'],
              ['What comes back', 'Each match, rendered from the index, with the finder\'s reason: a program as a row with the commands to look closer; a fork\'s page as a 🍴 or 🚜 row with the first lines of its account for you, its `Programs:` lines, and `oc.sh view`, `oc.sh human` and `oc.sh ask ‹fork id›`. It opens by counting what it indexed: `N programs and M fork results indexed`.'],
              ['The doorbell', 'The call waits itself (`--wait`, 540 s by default). Past it: still searching and a `--wait-on find-…` line to run again, exit 0 for a proven Manager and 2 for other callers. Exit 1: the search failed.'],
              ['Where it is written', 'Code: `scripts/oc_view_find.py` (`result_index`, `merged_index`); `oc.sh view --help`. PROGRAM ENGAGEMENT [ap:FWSV8B] §1, step 3.'],
            ],
            fine: [
              '- Each new search builds a fresh Room/History index: there is no one-hour answer cache or six-hour Manager Sessions search cache. `--wait-on find-…` observes the existing search; it does not send the question again. `--refresh` is accepted, but the current index builder does not use it to renew a private cache.',
              '- The finder uses the current `helpers` ladder and explicit `--find-agent AGENT`, with no environment override. Its run is programless with an empty exclusions list; automatic exclusion-policy inheritance remains unresolved, not inferred from a program name. A search takes from one to about ten minutes. Finding nothing on a question that matters: once more with `--find-agent quick-opus55-high`.',
              '- `--since 30d` narrows the index. A quick worker or a helper has no such page and is never indexed.',
            ],
          },
          {
            id: 'fork-page', cat: 'forklift', name: '🍴 A fork\'s page, later', toc: '🍴 Its page', cmd: 'oc.sh view "[ap:RESULT]"',
            in: '"What did that fork do?", with its handle, or after `--find` has named it.',
            lives: 'The page is read straight from its records: no model, nothing built, nothing written.',
            back: 'What it did: its title, id and Manager Session, its dates, its route, its `Programs:` lines, its account for you whole, and its last words.',
            brief: [
              {title: 'Two commands', lines: [
                '- `oc.sh view "[ap:RESULT]"`: the fork\'s record, read-only. A question about it points to the fork itself (`oc.sh ask ‹fork id›`).',
                '- `oc.sh human "[ap:RESULT]"`: prints the fork\'s `🗣️ For the human` page alone. A name fragment that matches no program tries the result titles `--find` has cached.',
              ]},
            ],
            run: [
              'oc.sh view "[ap:RESULT]"',
              'oc.sh view "[ap:RESULT]" --json     # one object per page',
              'oc.sh human "[ap:RESULT]"',
            ],
            fields: [
              ['The prompt goes in', 'None: only the page\'s handle (a `🍴 Result` or `🚜 Forklift` page, live or archived).'],
              ['The long answer lives', 'On the page itself; this only reads it.'],
              ['What comes back', 'From `oc.sh view`: the title, the fork\'s id, its Manager Session, its dates from History, whether it is live or archived, its ROUTE, its `Programs:` lines, the human page whole, and the fork\'s last words. From `oc.sh human`: the human page (exit 1 when it has none; several matches for a fragment are listed, exit 2).'],
              ['Where it is written', 'Code: `run_result_pages` and `result_view_targets` in `scripts/oc_view.py`; `run` in `scripts/oc_human.py`. `docs/REFERENCE.md`, how a fork\'s result page is found, viewed and read.'],
            ],
          },
        ],
      },
      {
        id: 'questions',
        title: 'Questions or looks',
        sub: 'you ask an agent, or the boom',
        lead: [
          '**Two ways to ask.** `oc.sh ask` puts a question to one agent that already holds the context: a fork, a worker, a program\'s Conductor. The [[boom]] (`oc.sh view`) reads programs from outside: a look, at once, or a question about one program, answered by two agents with tools in about 15 minutes. You ask the Manager either way, in your own words; often its fork does the asking.',
          '**Every boom answer is kept for good,** with a `🧾 Answer` node. Asked again past the hour, the same question comes back **brought up to date** in a few minutes, or with a line saying nothing in the program\'s records has changed. What anyone asked about a program, and each answer, are free to read. A program\'s own Conductors and prompt authors are strongly encouraged to ask it too, never required, and everyone shares one history: what you asked reaches them, and what they asked reaches you.',
        ],
        cards: [
          {cat: 'ask', title: '💬 Ask: one agent answers', lines: [
            '`oc.sh ask` continues the conversation of one agent that already holds the context. Its answer comes back whole, and a word-for-word [[💬 Q&A]] is filed where its program will meet it.',
          ]},
          {cat: 'boom', title: '💥 The boom: look, or ask about one program', lines: [
            '**Look**, with no question: what the records say, at once. **Ask**, with a question about one program: agents with tools dig for the answer. The table under *The boom* sets the two side by side; what each reader is handed is its own section, *The boom, stage by stage*.',
          ]},
          {cat: 'boom', title: '📜 Its history: free', lines: [
            '`oc.sh view "[ap:PROG]" --asked` lists stored answered questions about one program, newest answered first, ten by default; `--limit 0` or `--all` shows all matching stored rows, not submitted or pending questions. `oc.sh view --answer RUN` reads a verified stored result without a model or a new build.',
          ]},
        ],
        items: [
          {group: 'Ask an agent', cat: 'ask'},
          {
            id: 'ask', cat: 'ask', name: '💬 Ask', cmd: 'oc.sh ask',
            in: '"Ask the Conductor of the paging work why it stopped", or a follow-on for a fork that already did the work.',
            lives: 'The question reaches the agent at its next native pause, using the same delivery as a steer. The agent answers the original message, then continues its work.',
            back: 'The correlated answer recorded in Mail. A [[💬 Q&A]] keeps the question and its recorded answer when capture is enabled.',
            brief: [
              {title: 'What it is for', lines: [
                'A question to an agent that already holds the context: usually one that has finished its job (a quick worker or a fork), or a program\'s Conductor. It changes nothing in the agent\'s job.',
              ]},
              {title: 'The same next-pause delivery as a steer', lines: [
                '`ask` commits one keyed Mail row with `kind=\'ask\'` and the steering delivery default. A busy agent receives it at the next supported pause between tool calls; it does not wait for the whole working turn to finish.',
                'Pass `--wait --max 540` to observe Room read-only until the correlated answer lands, or re-attach later with `oc.sh ask --wait-on M-‹n› --wait` without resending. Without `--wait`, the command returns after sending.',
                'Explicit `--queue` requests delivery after the current turn ends, just as it does for a steer. Delivery timing never changes the question into an untracked message.',
              ]},
              {title: 'An answer names its question', lines: [
                'The recipient answers with `oc.sh room answer M-‹n› --file F`, using the question\'s original message number. Mail keeps the answer relation, including carries to a successor. Ordinary chat, a tool result, a native prompt reply or a covering stop is not the correlated answer.',
              ]},
            ],
            run: [
              'oc.sh ask ‹cc-… | ses_… | "[ap:SOCKET]" | "[ap:PROG]"› --wait --max 540 <<\'EOF\'',
              'Your question.',
              'EOF',
              '# omit --wait to return after sending; re-attach with --wait-on M-<n> --wait without resending',
            ],
            fields: [
              ['Who can be asked', 'A registered session, standing seat or program; `"[ap:PROG]"` addresses the program\'s current Conductor. A socket handle must resolve to one open session. Busy agents use the same native steering route as idle agents.'],
              ['Who can ask', 'The caller\'s recorded session supplies the sender through I-3. The original ask keeps that sender as its answer address.'],
              ['The prompt goes in', 'The question, on stdin through a quoted heredoc or with `--file F`. Delivery includes its `M-‹n›` number and the exact command for answering it.'],
              ['The long answer lives', 'In the correlated Mail answer row. With `--wait`, the command prints that body. The ordinary room-answer command also appends the answer to the ask\'s Q&A record when one is set.'],
              ['What comes back', 'With `--wait`, the correlated answer, not a scrape of the recipient\'s surrounding conversation or all messages in its turn. Without it, a send receipt.'],
              ['The wake', 'Use `oc.sh ring --on M-‹n›` when a covering-stop wake is needed. A covering stop and an answer are separate facts; `--wait` observes the answer.'],
              ['Where it is written', 'Code: `scripts/oc_ask.py` (`ask`, `observe_answer`, `context_guard`), `scripts/oc_room.py` (`_mail_answer`) and the Mail owner. THE SIDE CHANNEL [ap:RIXJ62], who may reach whom.'],
            ],
            fine: [
              '- Every `oc.sh ask` uses `Mail.send` with the same steering default as `oc.sh steer`. Explicit `--queue` remains available; no ask-specific full-turn wait or idle-polling loop is involved. An unrecorded session, ambiguous or empty socket, malformed handle or target past its context line can still be refused.',
              '- With `--wait`, `oc.sh ask` observes Room read-only for up to `--max` seconds (default `540`) until an answer row lands (`exit 0`), returns `exit 2` with a ready-to-run `oc.sh ask --wait-on M-‹n›` line if still waiting, or `exit 4` if the ask was returned.',
              '- An agent near the end of its context: at its handoff line (60% of its window for Claude and most models) one ⚠️ line, then it sends; at its land-by line (65%; 70% for GPT-6, 90% for Grok) it refuses (exit 4), because an answer cut off mid-turn is what this guards against. `--force-context` sends anyway.',
              '- Mail retains the question for its recorded recipient under the existing lifecycle rules. A send receipt does not certify that the recipient is able to answer.',
              '- An answer over 40,000 bytes prints its first 4,000 characters and the path of a file holding all of it. The 💬 Q&A still holds the whole answer.',
              '- **Where the Q&A goes.** Use `--socket "[ap:X]"` for an explicit parent; otherwise the asker\'s recorded socket is required. A caller without one must pass an explicit parent or `--no-record`. There is no fallback filing location.',
              '- **The offer travels as an ask.** A fork offering your request to a program it chose asks that program\'s Conductor with a fixed text beginning `Offer from fork`, so its Q&A is filed in the program offered. {{jobs/fork-programs|The offer}}',
              '- **A fork can be asked again** by its id, from its report\'s `Worker:` line. {{later/fork-again|The same fork again}}',
              '- At once it prints `📨 sent → ‹to› (‹state›) · message M-‹n›`. With `--wait`, exit 0 means answered, exit 2 means still waiting (re-attach with `oc.sh ask --wait-on M-‹n›`, never resend), and exit 4 means refused or returned (`⚠️ NEEDS ATTENTION`).',
              '- Ask for an answer with `oc.sh ask` or `oc.sh steer --asks`; send an instruction with `oc.sh steer --writes` or a ruling with `--rules`. All share the steering delivery default. A steer is not a cancellation of the tool call already running.',
            ],
          },
          {group: 'The boom', sub: 'look at programs, or ask about one', cat: 'boom'},
          {table: {
            columns: ['', 'Look: no question', 'Ask: a question'],
            rows: [
              ['The command', '`oc.sh view` (one line a program) · `oc.sh view -v` (each program\'s [[standing account]]) · `-v --no-summary` (the same, without the account)', '`oc.sh view "[ap:PROG]" -v --hint-file -`: exactly one named program. `--tools SIZE` only sets the size.'],
              ['Who answers', 'The [[sealed writer]]: one Claude call with no tools, on the program\'s own records. With `--no-summary`, no model at all.', '[[Tool mode]]: the [[gatherer]], then a fresh [[answering agent]], both with tools. They read further (the code, session histories) and may ask the program\'s own agents.'],
              ['Kept current', 'By itself: once a record changes, the next look builds a new account behind the old one, at most once an hour (on a big program, by a delta).', 'Asked again: within the hour, the stored answer; later, brought up to date from what changed (a delta), or shown with a line saying nothing changed. `--refresh` builds it afresh.'],
              ['Kept', 'A program\'s newest standing account, always.', 'Every answer, for good, with a `🧾 Answer` node. `--asked` lists them; `--answer RUN` reads one.'],
              ['How long', 'At once, from the cache. Nobody has to ask: looking is enough.', 'About 15 minutes: run it in the background. Brought up to date: a few minutes.'],
              ['The program', 'Left alone: looking messages none of its sessions. (On a program too big to read whole, the account\'s gatherer may ask its Conductor.)', 'Asked: both agents may ask its agents, and a [[chained ask]] pauses a worker.'],
              ['What it is handed', 'The program\'s own selected records (its [[packet]], eligible earlier-record Docks included) behind the always-read [[frame]]: the 📇 Card whole and selected orientation records. Live invocation Brief projection is not known.', 'The same records behind the same frame. Its agents also get the [[references block]] (what the program\'s settings and DECISIONs name outside it), an index of the program\'s sessions, your question and its thread.'],
            ],
          }},
          {note: '**Why two modes.** The standing account is written from the program\'s own records alone, so the boom knows exactly when it goes stale (a record changed) and can keep it current with nobody asking: it is ready the moment you look, for every program. A question gains from what no record holds (the code as it is now, session histories, what the program\'s agents know), so it is asked on purpose and takes minutes. Its answer is kept for good. Asked again, it is checked against the program\'s records, the only part the boom tracks, and brought up to date from what changed; a change in the code or in a session alone does not show, so `--refresh` asks afresh.'},
          {note: '**What each reader is handed, stage by stage:** the packet, the always-read frame, the references block, the table of contents, the thresholds, and how the gatherer\'s list becomes the writer\'s or the answering agent\'s prompt, are set out in their own section, *The boom, stage by stage*.'},
          {
            id: 'compact-boom', cat: 'boom', name: '💥 Compact boom', cmd: 'oc.sh view',
            in: '"What\'s running?", "What needs me?"',
            lives: 'The Manager runs `oc.sh view`: no model, no agent, a few seconds.',
            back: 'One line per program active in the last 48 hours, running ones first; running forks and quick workers too.',
            brief: [
              {title: 'What it is', lines: [
                'The quick look: what is running, what needs you, what just finished. It takes seconds and calls no model.',
              ]},
            ],
            run: ['oc.sh view'],
            fields: [
              ['The prompt goes in', 'None.'],
              ['The long answer lives', 'Only in the output. No agent answers and Workflowy is not read: the list comes from the sessions\' own states and the programs\' 📇 Cards.'],
              ['What comes back', 'Running programs first, then the ones that need you, then the ten newest finished, each with the first Owed item from its Card. Running Manager jobs (quick workers and forks) are listed too; idle ones are only a count.'],
              ['The doorbell', 'Nothing to wait for: run it in the foreground.'],
              ['Where it is written', 'Code: `scripts/oc_view_now.py`; `oc.sh view --help`.'],
            ],
            fine: [
              '- `--since 6h` changes the window; `--all` lists every finished program and the idle Manager jobs too.',
            ],
          },
          {
            id: 'verbose-boom', cat: 'boom', name: '💥 Verbose boom', tag: 'no question: the standing account; a question goes to tool mode', cmd: 'oc.sh view -v',
            in: '"Tell me about the paging program", "What does it need from me?"',
            lives: 'One sealed writer reads the program\'s own records and writes its [[standing account]], kept current in the [[boom cache|boom\'s disk cache]] and shown at once.',
            back: 'Each program\'s Card and its Conductors\' newest words, then its standing account, whole.',
            brief: [
              {title: 'What it is', lines: [
                'A written account of a program, from outside it: its [[standing account]]. One Claude call reads the program\'s records and writes what it is for, the story so far and its status, kept current and shown at once. Its opening sentences say what needs you, so *what needs my decision?* needs no question.',
              ]},
              {title: 'With a question', lines: [
                '`--hint-file F` asks one program (`--hint "…"` for a short question), and every question goes to tool mode (next): agents with tools dig for the answer, about 15 minutes. Why: agents that can look further and ask the program\'s own agents answer better than a writer that only reads the records, and a question asked on purpose is worth the minutes. Looking stays instant.',
              ]},
              {title: 'Why its one reply is the whole answer', lines: [
                'The writer is sealed: it has no tools, so there is nothing to split an answer around. Its single reply is the account. A question\'s answer is different: see Tool mode, next.',
              ]},
            ],
            run: [
              'oc.sh view -v                          # every running or needs-you program',
              'oc.sh view "[ap:PROG]" -v              # one program',
              '# a question about one program goes to tool mode, next',
            ],
            fields: [
              ['The prompt goes in', 'Nothing: no question, and no socket. The boom builds the writer\'s prompt itself, from the program\'s own selected records (its [[packet]], eligible [[earlier-record Dock|earlier-record Docks]] included) behind the always-read [[frame]]: the 📇 Card whole and selected orientation records; live invocation Brief projection is not known. Up to about 300K tokens the writer reads the selected packet; over that, a [[gatherer]] (from the `boom_gatherers` ladder) first selects about 450K; never more than 700K. Every stage of it: *The boom, stage by stage*.'],
              ['The long answer lives', 'In the command\'s output, and in the boom\'s cache on disk, where a program\'s newest standing account is always kept. A question\'s answer is kept for good, and as a `🧾 Answer` node (under each `--keep-under` socket, else the run\'s own `🧰 Boom answer` socket).'],
              ['What comes back', 'For each program: its Card, its Conductors\' newest words and its busy sessions, then the account. The account is the sealed writer\'s one reply, whole.'],
              ['The doorbell', 'With `--wait`, the call returns with the finished account in its output. Past the wait it exits 2 and prints a `--wait-on RUN` line: run that to keep waiting.'],
              ['Where it is written', 'THE BOOM [ap:2BZ6DY]. Code: `scripts/oc_view_summary.py` (`summarize_rows`), `scripts/oc_view_run.py` (`observe`).'],
            ],
            fine: [
              '- The writer is Claude Opus 5.5 at high by default (`--summary-model`; refused beside a question, which never calls it).',
              '- A cached account shows at once, with the last hour\'s Conductor messages appended, while a new one is built behind it. `--refresh` forces a rebuild.',
              '- Looking again shows the stored account, with no model call, while nothing in the program has changed; changes in its records buy at most one new account an hour.',
              '- On a program too big to read whole, the gatherer\'s own socket, `🔬 Boom research · ‹program›`, appears in the session Dock of the Manager who asked (in tool mode, at every question). It holds the gatherer\'s brief, never the answer. The gatherer may ask the program\'s current Conductor, and that question is recorded as a 💬 Q&A. Both modes choose the gatherer through `choose_boom_seat` and the current `boom_gatherers` ladder, with explicit `--research-agent AGENT` when supplied. Named-program stages use actual recorded family exclusions; no environment override or separate company-facing ladder flag supplies them.',
              '- What that gatherer is handed: the frame inline in its first message, as the writer gets it; then, for the gatherer alone, the [[references block]] and the packet\'s [[table of contents]]; and the whole packet as a file. The writer gets the frame and the gatherer\'s selection, never the references or the table: it has no tools to follow them.',
              '- `--no-summary` leaves the account out: everything else in the block, at once, with no model (the No-summary boom, next).',
              '- A Manager\'s own foreground wait stops at 30 s: it runs every verbose boom in the background.',
              '- Without `--wait`, while an account is still being built, the call makes a `⏳ Boom wait · ‹program›` marker in the Manager\'s session Dock and prints the wait that rings when it is ready. The marker never holds the account: rerun the same view to read it.',
            ],
          },
          {
            id: 'no-summary-boom', cat: 'boom', name: '📋 No-summary boom', tag: 'the verbose boom without an account build', cmd: 'oc.sh view -v --no-summary',
            in: '"What moved in the last hour?", "What is its Conductor doing right now?"',
            lives: 'The NOW view where account generation is disabled. It reads observed program and session facts and messages, not a generated standing account.',
            back: 'A named program shows its full [[📇 Card]] projection when recorded; the all-program view uses compact cards. Selected Conductor messages, the latest observed tool call and busy-session lines remain, without an account build.',
            brief: [
              {title: 'Why so much in so little: the card', lines: [
                'A single-program block uses `ProgramCards.load` and `render_note` for the full Room-backed card projection: retained prose, open typed Owed and report provenance, with recorded pause and seal-request facts when present. An absent card is shown as no card; a card is not guaranteed for every program. The existing authored-text validator warns past 700 characters and refuses past 1,400; Progress is normalized to one line. Those checks do not limit the whole rendered card to four fields or turn a card into program lifecycle authority. The root note is not the card source.',
                'The card is read from the engine\'s own records (`prog.cards` in `engine.sqlite3`), and its Workflowy note is a one-way copy of them: a hand edit to that note changes nothing, and the next write puts it back. Each Owed item is a typed record, not a sentence — owners (`--owed-owners`), a kind and an urgency — so *Needs you* counts the open items that carry Dan, while an item owed only to the Manager or a Conductor stays on the card and never moves the program.',
              ]},
              {title: 'What it is', lines: [
                'The verbose NOW view with account generation disabled: `build_now` does not call `summarize_rows` on this branch. It collects the observed records and selected message material without requesting a new account or question answer. Read failures and missing facts remain visible; this is not a guarantee of a fixed elapsed time or complete conversation history.',
                'Three ways to boom one program: `-v` adds the [[standing account]], written by a model and cached; a question goes to tool mode; `-v --no-summary` is neither, just the raw recent record, free and instant.',
              ]},
              {title: 'When to use it', lines: [
                'To see what moved: a check-in every so often (`--since 1h`), or what a Conductor is doing right now, in its own words. For what a program is for, its story so far and what needs you, look at its [[standing account]] (`-v`); for anything else, ask a question (tool mode).',
              ]},
            ],
            run: [
              'oc.sh view -v --since 1h --no-summary       # the check-in: every program active in the last hour',
              'oc.sh view "[ap:PROG]" -v --no-summary      # one program, whatever its age',
            ],
            fields: [
              ['The prompt goes in', 'None.'],
              ['What it shows', 'The window defaults to 48 hours, or `--since`. Across programs, every needs-you program is expanded plus enough newest running programs to reach ten, retaining at least three running programs when available; `--all` expands every collected program. A named program is selected whatever its age. The records line uses `Room.program`, `Room.seat` and `Room.reports`: SkyView and Brief pointers, kind, lifecycle, display state and recorded lead/report facts; null pointers read not recorded, not a discovered invocation reading set. Single-program blocks render the whole card projection and the selected current and previous Conductor messages, with the latest observed tool call and up to eight other busy sessions. Compact blocks use shortened cards, the current Conductor\'s newest two selected messages and up to four other busy sessions.'],
              ['Where it comes from', '`read_program_records` and `program_records` read the records line through Room, not a root-note scan. `ProgramCards.load` supplies the shared card projection; observed message selections come through the native conversation readers. Labelled History rows and source gaps remain distinct from live Room facts.'],
              ['The long answer lives', 'Only in the output. This disabled-generation route creates no account and pushes no Markdown modal.'],
              ['What comes back', 'Single-program blocks crop selected messages to 350 characters at each end, or 700 and 900 for the previous Conductor\'s final; a short message remains whole. Compact blocks show the newest two selected current messages cropped to 160 and 100 characters, plus up to four other busy sessions. The output size depends on the selected records and observed message rounds, not a fixed per-program token allowance. No standing account or account-specific last-hour appendix is built.'],
              ['What it costs', 'No model generation is requested on the disabled-summary branch. The elapsed time depends on the reads; a prior session-read measurement is not a current timing guarantee.'],
              ['The doorbell', 'No new account run is requested. The ordinary no-summary call returns the observed view rather than waiting for a generation.'],
              ['Where it is written', 'Code: `scripts/oc_view_now.py` (`build_now`, `program_detail`, `program_block`).'],
            ],
            fine: [
              '- `--no-summary` belongs to the NOW view. The compact list already calls no model; a named program uses `-v --no-summary`. The non-verbose named selector rejects this NOW option rather than silently ignoring it.',
              '- `--no-summary` wins over every other account option: beside it, a question, `--tools` or `--refresh` starts nothing.',
              '- The boom\'s own agents (the gatherer, the answering agent) may only look this way: a build asked for by one of them is refused, because a summary build from inside one would recurse.',
              '- `oc.sh view --json -v --no-summary` gives the same view as one JSON object: each program\'s `detail` holds its records line, its Conductors\' messages and latest tool call and its busy sessions, with `summary.status` `disabled`.',
            ],
          },
          {
            id: 'tool-mode', cat: 'boom', name: '🧰 Tool mode', tag: 'every question about one program, answered by agents that dig', cmd: 'oc.sh view "[ap:PROG]" -v --hint-file -',
            in: '"Ask the boom why unit 3 changed its approach", or any question about one program.',
            lives: 'Two agents with tools dig, about 15 minutes; asked again past the hour, brought up to date in a few. Every answer is kept for good, with a `🧾 Answer` node.',
            back: 'The whole answer from the answering agent\'s `answer.md` file (with any `unchecked.md` appended verbatim when important work remains unchecked).',
            brief: [
              {title: 'What it is for', lines: [
                'A real research question about one program: what happened, why, what a term means, what the code does now. Two agents with tools work on it, one after the other, and both may dig: read further, and ask the program\'s own agents, who hold what they read and did, which no record carries. Quality comes first: it takes minutes, not seconds. Every question to the boom is answered this way; with no question, the boom shows the standing account, as above. `--tools SIZE` only chooses the size.',
              ]},
              {title: 'A small job inside the question', lines: [
                'To answer, the agents make tool calls: a little job of their own. But all of that stays inside the boom. You still only ask a question, and the answer still comes back in the output.',
              ]},
              {title: 'Who does what', lines: [
                '- **First the [[gatherer]]** (from the `boom_gatherers` seat ladder on [ap:UM3CSW], skipping walled families up front), always. It is handed the same thing whatever the size: the program\'s whole [[packet]] as a file, and inline in its first message the [[frame]], the [[references block]], the sessions index and the packet\'s [[table of contents]] (a small packet is inline too). The size only decides its job. When the program fits the size (below), the answering agent gets all of its records, so the gatherer\'s job is what lies outside them (`outside`): the code, session histories, the material the program uses, and answers from the program\'s agents. When the program does not fit, it also selects from the records for your question (`select`). It hands over a list of what bears on the question (records, summaries labelled as its own, the agents\' answers word for word), measured to fit, and Python fetches each item. It never answers.',
                '- **Then the [[answering agent]]** (selected through `choose_boom_seat` for the current `boom_answerers` role on [ap:UM3CSW]; `--answer-agent` requests an agent, not a fixed model default), a fresh one for every question. Its first message already holds the always-read [[frame]] (the 📇 Card whole and selected orientation records; live invocation Brief projection is not known), the [[references block]] (what the program\'s settings and its DECISIONs name outside it), an [[other-sources index]] of the program\'s sessions, the records (whole, or the gatherer\'s selection; eligible [[earlier-record Dock|earlier-record Docks]] from the cut ledger included, as for the standing account), and the gatherer\'s hand-off. It looks further only where the answer turns on it (Workflowy, the code through [[Project Map|Project Maps]], [[Slice Catalog|Slice Catalogs]] and `beacon.snippet`, files, session histories), only ever reading, and writes by the sealed writer\'s own rules.',
              ]},
              {title: 'Asking the program\'s agents', lines: [
                'Both agents are told to ask: the Conductor first, or the agent that did the work when it clearly knows better, and more than once when that helps. An agent in the middle of its work is never interrupted: the question goes to its Conductor, which decides whether to pause it, asks it, resumes it and replies with its answer (a [[chained ask]]). Every answer is labelled as that agent\'s word.',
              ]},
              {title: 'What to expect', lines: [
                '- **About 15 minutes a question,** on a small program or a large one, its asks included: an ask takes from seconds to two or three minutes, one through a Conductor about four. Most of the time is the gatherer\'s. Run it in the background.',
                '- **While it works,** the boom shows a labelled stand-in: the stored answer while it is checked or brought up to date; for a question that nearly repeats an earlier one, that earlier answer, labelled with its own words; an older answer to the same words written without tools; else the program\'s [[standing account]]; else only a line saying the answer is being prepared. Never an unrelated question\'s answer.',
                '- **The answer** opens with one line on the answering agent (`🧰 Answer · claude-opus-5-5:xhigh … on Max · 9 tool calls · 2 asks · 11 min · 2.1M in / 9K out`) and one on what the gatherer did. Then the whole answer from `answer.md` (labelled partial, with any `unchecked.md` shown verbatim, when important work remains unchecked or the turn ended on attention or gone).',
                '- **Asked again,** a stored tool answer is shown at once. Within its hour that is all. Later, the boom checks, with no model call, whether the program\'s records changed since it: if not, the answer carries the line *Nothing in the program\'s records has changed since this answer*; if so, one answering agent brings it up to date from the changes, with no gatherer (a [[delta]], a few minutes), and you see the old answer, labelled, until then. A question close to an earlier one is answered the same way from that answer. A full build replaces the delta after three in a row, on a partial answer, or when the changes are too big. `--refresh` builds it afresh.',
              ]},
            ],
            run: [
              '# a Manager runs it in the background (Claude Code: run_in_background, timeout 3600000)',
              'oc.sh view "[ap:PROG]" -v --hint-file - --wait 3000 <<\'EOF\'',
              'Why did unit 3 change its approach, and what does the code do now?',
              'EOF',
              '# still building prints --wait-on RUN: re-arm in the background; Manager text exits 0, other callers and JSON retain 2',
            ],
            fields: [
              ['The prompt goes in', 'Your question, in a file (`--hint-file PATH`) or on stdin (`--hint-file -` with a quoted heredoc), or by flag for a short question (`--hint "…"`), for exactly one named program. With `--tools SIZE`, the program\'s handle goes before it.'],
              ['The size', 'With no `--tools`, or `--tools` alone, it is `large`. The size is how much the answering agent may be handed whole: `small` 60K tokens · `medium` 150K · **`large` 250K, the default** · or a count of your own from 30K to 300K (`--tools 180K`). A program over it is selected by the gatherer first. Bigger reads more at once, but makes every lookup dearer: the agent re-reads its whole first message at each step.'],
              ['The long answer lives', 'The output and a permanent question record (`oc.sh view --answer RUN` reads a stored result; `oc.sh view "[ap:PROG]" --asked` lists stored answered questions), with its `🧾 Answer` node: under each `--keep-under` socket, else the run\'s own `🧰 Boom answer` socket. Prepared material has separate seven-day idle account and gathering selections, 30-day terminal-run pruning and configured detail retention, not one expiry for everything the answer used. [[Boom cache]]'],
              ['What comes back', 'The whole answer from the answering agent\'s `answer.md` file (labelled partial, with `unchecked.md` shown verbatim if written, or with the typed incomplete category if the turn ended on attention or gone).'],
              ['What it costs', 'Measured on real questions: the answering agent about 0.01 to 0.02 points of a Max login\'s week; the gatherer about 0.2 to 0.5 points of the Grok pool, where 100% is a hard stop. Ten questions a day: about 0.1 to 0.2 of a Claude point and 2 to 5 Grok points. Each ask also wakes the agent asked, which rewrites its prompt cache once (often 200K to 400K tokens), on its own subscription.'],
              ['The doorbell', 'With `--wait`, the call returns with the answer in its output. Past the wait it exits 2 and prints a `--wait-on RUN` line, which keeps the size and every choice: run that, never the question again.'],
              ['Where it is written', 'Specification: [ap:GMOCN3]; asked again, the [[delta]]: B3\'s record [ap:RBFGIX]. Code: `scripts/oc_view_answer.py` (the answering agent), `oc_view_research.py` (the gatherer), `oc_view_story.py` (the packet, the frame, the table of contents), `oc_view_sources.py` (the references block and the index), `oc_view_run.py` (the build), `oc_view_summary.py` (the question selector: `combine_questions`), `oc_view_cache.py` (asked again: `question_action`).'],
            ],
            fine: [
              '- Stage options are explicit, with no environment twins: `--answer-agent AGENT` requests the answering seat; `--research-agent AGENT` requests the gatherer; `--helper-agent AGENT` supplies the gatherer\'s helper choice; `--combiner-model MODEL[:EFFORT]` selects the sealed question selector through `combiner_choice`. Seats use the current `boom_answerers`, `boom_gatherers` and `helpers` choices, not a hardcoded Help cast. With a mapped ladder, a requested agent can be passed over: its rung or pooled group is evaluated first, a pooled group may select a different eligible member, and failed candidates leave records while remaining groups are tried. The returned `passed_over` records why a candidate was skipped. An explicit model is a separate path: it is admitted as requested or refused rather than replaced. Exhausting the ladder raises `ladder_exhausted`; an unmapped role with an ineligible explicit agent raises its named failure. The sealed selector still requires its supported Claude model.',
              '- Refused, in one line: a question with no program named, or several (a question goes to one program), `--tools` with no question (the standing account needs no tools), a handle after `--tools` (an invalid size), and `--summary-model` beside a question (that names the standing account\'s writer, which a question never calls). `--answer-agent`, `--helper-agent` and `--combiner-model` belong to a question and are refused without one. `--no-summary` wins: nothing runs.',
              '- The size is a cost knob, not part of the question: a stored answer is shown whatever size is asked, and names the size it was built at; asked again after its hour at a larger size, it is rebuilt in full rather than brought up to date; `--refresh --tools 300K` asks again, bigger, at once. An older answer to the same words, written without tools, is stored apart and only ever stands in.',
              '- **The earlier questions it brings ([[thread]]):** the program\'s newest ten questions, from every asker, each marked by who asked, are read whole, with their answers, by one call on Opus 5.5 at xhigh (the question selector), in the foreground, before anything starts. It returns the question this one repeats or nearly repeats (`base`) and every other whose answer *looked into* what this one asks (`related`); a mere mention never counts, an explicit reference always does. Both travel whole to the agents. Past 80K tokens over the ten, no call is made and the gatherer chooses. Up to 40 older questions are offered to the gatherer one line each, so nothing asked is out of reach. `--standalone` is accepted and ignored: every question joins the program\'s shared history.',
              '- **Its sockets.** `🔬 Boom research · ‹program›` (the gatherer\'s) and `🧰 Boom answer · ‹program›` (the answering agent\'s) appear in the session Dock of the Manager who asked. Each holds its agent\'s brief. With no `--keep-under`, the answer\'s `🧾 Answer` node is written beneath `🧰 Boom answer`.',
              '- **What it writes in the program:** only the 💬 Q&As of its asks. The boom\'s agents belong to no program, so each of their asks is filed in the program asked (under the asked session\'s socket, else its 📁 Working notes), with one pointer line in their own socket; a [[chained ask]] leaves the Conductor\'s own 💬 Q&A under the asked worker\'s socket. It changes nothing else there. The question history itself is kept on disk, outside Workflowy. While one of the program\'s agents answers, the program looks busy (a seal attempted then refuses).',
              '- Seat lifecycle: `prepare_seats` records an initial plan; `run_stage_seat` re-reads declared exclusions and calls `choose_boom_seat` for each new attempt, rather than freezing that plan. It observes completion through Room and consumes only that attempt\'s deliverable. A missing or unusable deliverable marks the attempt failed. When a prior session is recorded, a retry checks that the Claude or Neon process is gone, or that OpenCode has a close request, before another live choice; there are at most two attempts per role. The required same-seat completion nudge is not implemented by this stage runner. The fresh Claude answerer precheck uses login health, not a fixed percentage: `_check_answerer_quota` can record a quota-failed attempt when the planned next choice is non-Claude, or return the quota refusal.',
              '- Named-program stages read `Room.program(P).excluded_families`; `read_stage_exclusions` reads them again before the next stage. Deliberately programless research supplies `--programless --exclusions FAMILIES` instead. The generated tool gatherer brief says no web lookups when those exclusions are nonempty; otherwise public references only, never program content in the query. There is no fixed Haiku-only helper rule or policy derived from a program name alone. Automatic exclusion-policy inheritance remains unresolved: the intended family and helper restrictions need their actual declared facts.',
              '- JSON callers: `oc.sh view --json -v "[ap:PROG]" --hint-file -`, polled with the same call; the question alone makes it tool mode.',
              '- The answering agent\'s first message never passes 1½ × the size (375K tokens by default). Over it, the gatherer is asked once to trim its list, then the oldest packet records are dropped. Never dropped: the frame, the references block, the sessions index, a DECISION, and what the gatherer brought from outside the records.',
              '- What each of the two agents is handed, in order, inline or in a file: *The boom, stage by stage*.',
            ],
          },
          {
            id: 'named-boom', cat: 'boom', name: '💥 Named-program boom', cmd: 'oc.sh view "[ap:PROG]"',
            in: '"Show me the paging program in its Conductors\' own words."',
            lives: 'Straight from the program\'s records, no model. Its [[human account|human accounts]] also open in Workflowy\'s [[Markdown modal]].',
            back: 'The program in its last three Conductors\' own words (each one\'s closing message; the current one\'s newest lines), then its workers\' accounts.',
            brief: [
              {title: 'What it is', lines: [
                'One program, straight from its records, with no model in between. What matters most is the Conductors\' own last words.',
              ]},
              {title: 'What you see', lines: [
                '- **The last three Conductors**, oldest first. For each one that has handed over: its closing message, and its report\'s human account.',
                '- **The current Conductor:** its ten newest messages, the first line of each, with what it was sent in between.',
                '- **The workers:** every one still running, then the five newest finished, each with its human account.',
              ]},
              {title: 'What opens in Workflowy', lines: [
                'By default it also pushes the program\'s [[Navigator account|Navigator accounts]] into the Markdown modal\'s BOOM tab. A program that has no Navigator account gets **every** human account it has, oldest first: on a long program that can be a hundred or more.',
              ]},
            ],
            run: [
              'oc.sh view "[ap:PROG]"',
              '# with -v it becomes the verbose boom of that one program: a different screen',
            ],
            fields: [
              ['The prompt goes in', 'None.'],
              ['The long answer lives', 'In the command\'s output, and in the Markdown modal\'s BOOM tab, rewritten at each push. No node is written.'],
              ['What comes back', 'Text straight from the records. An older Conductor\'s closing message is the last one of the turn that was running when its successor took over. A worker shows its human account, else its last message.'],
              ['The doorbell', 'Nothing to wait for.'],
              ['Where it is written', 'Code: `scripts/oc_view.py`, `scripts/oc_view_reports.py`.'],
            ],
            fine: [
              '- Above the Conductors\' words the output opens with the program\'s [[registry]] and its state record ([[ConductorState]]; for a quick program, its [[policy]] and [[quick_state|`quick_state`]]).',
              '- The output is bounded: three Conductors, five finished workers, and reads capped at 24 calls, 64 KiB and 4.5 s. The modal push is not bounded.',
              '- `--conductors N`, `--finished K`, `--lines N`; `--modal navigator|human|all`; `--no-modal`.',
              '- With `-v` it is a different screen, the verbose boom of that one program: no registry, nothing pushed to the modal, and these flags are refused.',
              '- The handle of a fork\'s result page instead of a program\'s gives that fork\'s own view. {{later/fork-page|A fork\'s page}}',
            ],
          },
          {note: '**A fork can ask the boom for you** and keep the answer beside its report, word for word: {{jobs/fork-boom|A fork boom}}. A fork\'s own page, later, is a view of its own: {{later/fork-page|A fork\'s page}}.'},
          {group: 'The boom\'s history', sub: 'every answer kept for good, free to read', cat: 'boom'},
          {
            id: 'asked', cat: 'boom', name: '📜 What was asked', tag: 'every stored question about a program, by anyone', cmd: 'oc.sh view "[ap:PROG]" --asked',
            in: '"What has been asked about the paging program?"',
            lives: 'The boom\'s stored answered questions, resolved through Room and read from disk: no build, no model, no history write. This is not submitted or pending questions; elapsed time depends on the reads.',
            back: 'One row per stored answered question, newest answered first: when, who asked, its first words, the answer\'s size and its first recorded node or `no node`.',
            brief: [
              {title: 'One history for everyone', lines: [
                'Every answered question about a program is kept for good, whoever asked: you through the Manager or its fork, the program\'s own Conductor or prompt author, another program\'s agent. Each row says who asked; a question from inside the program is marked `own`. A new question is answered with every earlier answer that bears on it, so you never need to check first whether something was asked before.',
              ]},
            ],
            run: [
              'oc.sh view "[ap:PROG]" --asked',
              'oc.sh view "[ap:PROG]" --asked --since 7d --limit 0',
              'oc.sh view "[ap:PROG]" --asked --json      # the records, without their answers',
            ],
            fields: [
              ['The prompt goes in', 'Only one program\'s handle. `--since T` selects answers at or after an ISO time, or within a span such as `7d` or `12h`; dates and times without a zone are UTC. `--limit N` selects the newest stored answered rows (10 by default); `--limit 0` or `--all` removes the count limit without removing the time selection.'],
              ['The long answer lives', 'Each answer in a permanent record of its own on disk, never swept, and in its `🧾 Answer` node.'],
              ['What comes back', 'A head line counts matching stored questions and names any newest-row cap. Rows are newest answered first: run id, answer time, compact asker label, the first 100 normalized characters of the question, answer size and the first recorded node or `no node`. The compact asker label omits the session id. `--json` returns the selected records without their answer bodies.'],
              ['Who asked', 'A kind: `manager`, `fork`, `conductor`, `prompt_author`, `worker`, `lead_seat`, `helper`, `inbox`, `session` or `unknown`, with `own` when the asker belongs to the program asked. Your questions read as `manager`, `fork` or `unknown`. The boom\'s prompts name an agent asker; yours read as they always did.'],
              ['Where it is written', 'THE BOOM, FROM INSIDE A PROGRAM [ap:NPXTVF] §5. Code: `route_history` in `scripts/oc_view.py`, `show_asked` in `scripts/oc_view_run.py`, and `Cache.questions`, `load_question`, `asked_row`, `asker_text`, `ASKED_LIMIT` and `ASKED_PREVIEW` in `scripts/oc_view_cache.py`.'],
            ],
            fine: [
              '- The records live under `~/.local/state/opencode-companion/view-summaries/v2/‹program›/questions/`, one file per stored record: permanent history outside local idle reclamation. Temporary account bodies, gathering and thread files, run rows and optional detail have different retention selections; they do not share one clock for everything an answer used. [[Boom cache]]',
              '- `show_asked` resolves the program through `Room.resolve_boom_program`, then `Cache.questions` reads stored records through `load_question` and the shared record verifier. The reader does not create missing historical records.',
            ],
          },
          {
            id: 'answer', cat: 'boom', name: '🧾 One answer, and its node', toc: '🧾 One answer', cmd: 'oc.sh view --answer RUN',
            in: '"Show me that answer again", by its run id from the list or from the answer\'s own header.',
            lives: 'A verified stored result through `Room.boom_answer`, not a build or summary. A question result and a standing account body have different output shapes. `--keep-under` files a stored question answer as a node where you want it.',
            back: 'A stored question record prints its question and answer; past 400 answer lines, 250 head and 100 tail lines plus a whole-answer locator. A standing account result prints its verified body. JSON retains the uncropped result shape.',
            brief: [
              {title: 'The `🧾 Answer` node', lines: [
                'Every boom answer is also written into Workflowy, once, byte for byte: `🧾 Answer · ‹run id› · ‹the question\'s first words›`. Its note says when it was answered, who asked and the program, then `Question:` and the question, `---`, and the answer. It goes under each socket named with `--keep-under`, else under the run\'s own `🧰 Boom answer` socket. An agent that asked for its work names that node in its report, so the answer joins its reading set.',
              ]},
            ],
            run: [
              'oc.sh view --answer RUN',
              'oc.sh view --answer RUN --keep-under "[ap:S]"     # and its node under S',
              '# with a question, its node is written when the answer is published:',
              'oc.sh view "[ap:PROG]" -v --hint-file - --wait 3000 --keep-under "[ap:S]"',
            ],
            fields: [
              ['The prompt goes in', 'A run id (from `--asked`, or the answer\'s own header). `--keep-under "[ap:S]"`, with a question or with `--answer`, names where its node goes; it repeats.'],
              ['The long answer lives', 'In its permanent record on disk, and in its `🧾 Answer` nodes: one per socket and run, checked byte for byte.'],
              ['What comes back', '`--answer` reads a verified stored result. A stored question record prints its header, question and answer; past 400 lines of answer text it keeps 250 head and 100 tail lines with a whole-answer locator. A standing account result prints its verified body, not a question record. JSON does not apply this text crop: question JSON is the whole record, standing JSON is the verified result object. For a stored question, `--keep-under` adds the per-parent filing outcome lines.'],
              ['Where it is written', 'THE BOOM, FROM INSIDE A PROGRAM [ap:NPXTVF] §3 and §5. Code: `route_history` in `scripts/oc_view.py`; `show_answer` and its 400/250/100 text constants in `scripts/oc_view_run.py`; `Room.boom_answer` and `Boom.verify_and_load_answer` resolve and verify the stored result. `keep_answer` owns question-node filing.'],
            ],
            fine: [
              '- An unknown run id is one line, "no question history holds that run id", exit 1.',
              '- A node someone edited is reported (`⚠️ … no longer matches`), never rewritten. A failed write is one ⚠️ line and never fails the answer.',
              '- An answer brought up to date is a run of its own, with its own record and node: an earlier record is never overwritten.',
              '- The boom keeps its own nodes out of what it reads: `🧾 Answer` nodes, and its `🧰 Boom answer` and `🔬 Boom research` sockets (their 💬 Q&As are kept).',
            ],
          },
          {
            id: 'boom-inside', cat: 'boom', small: true, name: '🧰 The boom, from inside a program', toc: '🧰 From inside a program', tag: 'its Conductors and prompt authors ask it too',
            in: 'Nothing: a program\'s own agents ask it, on their own judgment.',
            lives: 'A Conductor or a prompt author asks early, in the background, while it reads; the answer joins its reading set as one entry.',
            back: 'The same kind of answer you get, in the same history: what they asked reaches you, and what you asked reaches them.',
            brief: [
              {title: 'Encouraged, never required', lines: [
                'The agents that assemble context for others (a program\'s Conductor, a prompt author, a spec author, a quick program\'s boom-fed author) are strongly encouraged to ask the boom, and never required: whether to ask is their call. A pre-pass, a consolidator and a clean-room role do not.',
              ]},
            ],
            fields: [
              ['The prompt goes in', 'Its question, saying its role and what it already holds, on stdin, with `--keep-under` its own socket.'],
              ['The long answer lives', 'In the shared history, and as a `🧾 Answer` node under its socket (a quick program\'s Conductor asking for itself: under the program\'s root).'],
              ['What comes back', 'The answer. In the prompt it writes next, the agent names it on one line: `From the boom: [ap:‹answer›] (run ‹id›, ‹YYYY-MM-DD HH:MM›Z) · read it`; in a full program, one more entry in the dispatch\'s `inputs`.'],
              ['What an answer is', 'A dated record of research, never authority: where it and a source record differ, the source wins, and a ruling it reports is acted on from the ruling\'s own record.'],
              ['Where it is written', 'THE BOOM, FROM INSIDE A PROGRAM [ap:NPXTVF] (§1 one boom for everyone, §2 ask early, §3 how the answer joins the reading set, §4 what an answer is); BOOM-FED AUTHOR [ap:A1WY8J] §2.'],
            ],
            fine: [
              '- A prompt author may add `--prompt-author`: an ordinary question, marked as the author\'s in the history.',
              '- The boom\'s agents ask the program\'s other agents, never the agent that asked: the boom tells them who is waiting.',
            ],
          },
          {group: 'Before a fork engages', sub: 'one look at each program', cat: 'boom'},
          {
            id: 'engage', cat: 'boom', name: '🤝 One look before engaging', toc: '🤝 oc.sh engage', tag: 'what a fork reads before it asks, tells or offers', cmd: 'oc.sh engage "[ap:PROG]"',
            in: 'Nothing you say: a fork runs it on the programs your topic belongs to. The Manager may too.',
            lives: 'One look at each program, in seconds: no model, nothing sent, nothing written.',
            back: 'Per program: where it stands, its Conductor and workers, its card, what was asked, and every move open now with its exact command.',
            brief: [
              {title: 'What it is for', lines: [
                'Before a fork asks, tells or offers anything, it sees what is possible right now: whether a Conductor is live and has room, which workers can be asked, whether the program waits on you. Every command it prints is ready to run, with the launcher\'s full path.',
              ]},
            ],
            runLabel: 'What it prints for one program (shortened; each command is printed in backticks)',
            run: [
              '[ap:ROOT] · ‹phrase or title› · quick',
              'state: running',
              'conductor: cc-… · -002 · idle · ‹room›',
              'workers:',
              '- cc-… · [ap:LEG] · askable now yes · ‹room›',
              'card: ‹Purpose, Result, Owed›',
              'asked: ‹the newest five questions, as --asked prints them›',
              'company-facing: no',
              'You can, now:',
              'ask · bash …/scripts/oc.sh ask "[ap:ROOT]" --wait --max 540 · ‹note›',
              'closed · reopen · ‹what would open it›',
            ],
            fields: [
              ['The prompt goes in', 'One or more program handles. `--json` gives one object per program.'],
              ['The long answer lives', 'Only in the output.'],
              ['What comes back', 'For each program: its line (`quick` or `full`); `state:` running, waiting on you (with the question), done, sealed or archived; `conductor:` its id, number, whether mid-turn, background, idle or gone, and its room, or `none` and why; `workers:` the newest eight, each askable now or not; `card:`; `asked:` the newest five questions; `company-facing:`; then `You can, now:`, one line for each open move with its command, and `closed · ‹move› · ‹what would open it›` for the rest.'],
              ['The moves', '`read`, `ask`, `boom`, `tell`, `follow-up`, `offer`, `resume`, `reopen`, `new`. A Conductor past its land-by line shows ask and offer closed, naming the boom, or `--force-context` to ask it anyway.'],
              ['Where it is written', 'PROGRAM ENGAGEMENT [ap:FWSV8B] §2. Code: `scripts/oc_engage.py` (`main`, `build_card`); `oc.sh engage --help`.'],
            ],
            fine: [
              '- A handle it cannot read is one line, `‹handle› · unresolved · ‹why›`; the others still print. Exit 0 every program printed · 1 a handle unreadable · 2 bad use.',
              '- About ten seconds live. Its only write anywhere is a one-time local fill of a program\'s question records.',
              '- A program waiting on you puts its question first in the fork\'s answer, whatever else you asked.',
            ],
          },
          {group: 'In the App', cat: 'boom'},
          {
            id: 'boom-pane', cat: 'boom', name: '📱 The App\'s 💥 Boom pane',
            in: 'Nothing: you open View ⋯ → 💥 Boom, on the desktop or the phone.',
            lives: 'The App runs the compact boom and, for a program you tap, its standing account or a stored question’s answer. Its own question box bypasses the Manager.',
            back: 'The compact list as cards; tap a program for its [[standing account]], every stored question and Ask a new question.',
            brief: [
              {title: 'What it is', lines: [
                'The compact boom, each program’s standing account and every question boom about it, whoever asked. Pick a dated question to read its stored answer.',
                'Refresh opens two choices: Fetch the latest, or Run a new standing account. The account keeps its own age while a newer one is being written.',
                'Beside the question list, ⋯ → Ask a new question opens the App’s standard edit and Refine components, with this program’s context best effort. Wispr Flow remains available; 🎙 on desktop and phone shares the ordered chunk Refine and final structure flow used by the other boxes. Send question goes directly to the program’s boom, never the Manager.',
                'The question window offers model and thinking-level selectors for the answering agent and question gatherer, grouped by model with a static Default label. Default sends no explicit agent choice; selecting an item supplies its agent name as a request. The run owner resolves the live stage choice. Displaying a default or retaining a selection is not proof of admission, an active-run join or a successful new build.',
              ]},
            ],
            fields: [
              ['How it runs', 'Nothing to run yourself. The server runs `oc.sh view --json` for the list; selected-program, question-list and verified-answer reads use Room and the permanent question reader directly. A program open reads its stored standing account rather than starting the verbose CLI account path.'],
              ['The cast list', '`POST /api/boom`, mode `cast`, returns registered quick-agent metadata and static `STAGE_LADDERS` default names, with `runnable` and `reason` display fields. The picker renders every returned entry rather than filtering on `runnable`; a static Default can be disabled separately. `companyFacing` and `nonChinese` are `null` in this response. This is not a program-filtered permitted cast or a resolved live default. Full exclusion-policy filtering remains required, as does working App run integration; the display alone certifies neither.'],
              ['The long answer lives', 'On screen and in the boom’s existing account and question history. A new question’s answer is kept by the CLI for good.'],
              ['What comes back', 'A program\'s Card, its standing account from the boom\'s cache, its Conductors\' latest words and its busy sessions.'],
              ['The doorbell', 'No Manager message: the App observes its requested build in the background. Its answer joins the question list when ready; after leaving the page, Fetch the latest picks it up.'],
              ['Where it is written', 'Code: `transcription-pane/boom_bridge.py`, `static/boom.js`, `static/boom-question.js`.'],
            ],
            fine: [
              '- The browser keeps last-good payloads in separate slots. Fetch the latest requests current data again; the server opens Room for each read of a selected program, not a ten-minute payload cache. A read does not itself request a rebuild.',
              '- Opening a program reads its stored standing account and does not enqueue a build. Question and rebuild buttons make deliberate requests to the enqueue seam. Working App enqueue, operation-state and result integration remains required; a read or a displayed choice is not a successful-build receipt.',
            ],
          },
        ],
      },
      {
        id: 'messages',
        title: 'Messages',
        sub: 'you tell an agent something',
        lead: [
          '**A message tells a live agent something, and nothing comes back but a [[delivery confirmation]].** A ruling, a correction, a piece of news: the Manager drafts it, you say *"send it"*, and it lands in the agent\'s conversation, labelled with who really sent it. The agent reads it at its next step and carries on.',
          'To get an answer, it has to be a question instead (see Questions or looks). And an agent that needs you or the Manager sends a message back the same way, up to the Manager.',
        ],
        cards: [
          {cat: 'steer', title: '📨 A steer: you tell an agent', lines: [
            'Into a program\'s Conductor, one of its workers, or a fork still at work. Labelled with its true sender: `Dan rules: …` only when it is your ruling, relayed. When the Manager adds its own reading, that follows your words in a block labelled `Manager-Session-NNN adds (its reading, not Dan\'s):`, and the conversation view shows the block inside the steer\'s body.',
          ]},
          {cat: 'steer', title: '🙋 An agent asks the Manager', lines: [
            'A Conductor, a worker or a fork that needs the Manager, or you, sends its question up as a message, and carries on with what does not depend on the answer.',
          ]},
        ],
        items: [
          {
            id: 'steer', cat: 'steer', name: '📨 Steer', cmd: 'oc.sh steer --sid SID --writes --file F',
            in: '"Tell the paging Conductor: skip the phone layout for now." Then "send it".',
            lives: 'The admitted caller sends one keyed Mail message with its actual recipient, file and caller-chosen kind. Steering delivery reaches the next supported native pause; explicit queue is a separate choice.',
            back: 'The actual Mail receipt and optional read-only delivery observation, not proof of handling or an answer.',
            brief: [
              {title: 'What it is', lines: [
                'Choose exactly one kind: `--writes` for a non-ruling message, `--rules` for a ruling, or `--asks` for a correlated question. The first two send kind steer; asks sends kind ask. The actual caller and authority determine the label; a body label does not authenticate another person.',
              ]},
              {title: 'Commit, delivery and answer', lines: [
                'The ordinary send returns after commit. Steer `--wait --max SECONDS` or `--deliver-wait SECONDS` observes delivery state; it does not collect an answer. An ask answer is a separate Mail relation, `reply_to` the original ask, recorded through `oc.sh room answer M-<n> --file A`.',
              ]},
            ],
            run: [
              '# to a program\'s Conductor',
              'oc.sh steer "[ap:PROG]" --writes --file F',
              '# to the actual registered worker or fork',
              'oc.sh steer --sid SID --writes --file F',
              '# an authorized ruling with explicit record capture and actual parent',
              'oc.sh steer --sid SID --socket "[ap:PARENT]" --rules --record --file F',
            ],
            fields: [
              ['The prompt goes in', 'A required actual `--file F`, or `--file -` for stdin, and exactly one caller-chosen kind. With rules, `--under AP` names a real delegation and `--adds-file F` carries the caller\'s actual reading. These are explicit inputs, not inferred authority.'],
              ['Recording', '`--record` explicitly captures a Workflowy record. `--socket AP` chooses its parent; otherwise the owner uses the recorded target socket, caller socket for a standing recipient, or program notes_ap as applicable. Missing parents are reported, not guessed. No record capture is implied without --record.'],
              ['What comes back', 'The actual M number, to, kind, delivery and state, plus record when present. Core states are waiting, passing, passed, not known and returned. A successful commit is not proof of native delivery, handling or an answer.'],
              ['The doorbell', 'A completion ring uses the actual input M number and covering stop. An ask answer uses its own recorded relation; do not substitute one for the other.'],
              ['Where it is written', 'THE SIDE CHANNEL [ap:RIXJ62]. Code: `scripts/oc_steer.py` build_parser, _run_impl and the Mail owner. In the Conductors tab: {{cd-reach/cd-r-steer|A steer}}.'],
            ],
            fine: [
              '- A busy recipient can receive ordinary steering at the next supported native pause. Explicit `--queue` uses the supported queued-delivery contract; there is no idle-only default.',
              '- Read the actual refusal or uncertain state by its original M number before another send. `--resend M-<n>` delegates eligible not-known resolution to the core owner; it is not a second deliverer.',
              '- Record freeze failure can follow a committed Mail send. Inspect the reported M number and record; a nonzero command exit alone does not prove nothing committed.',
            ],
          },
          {
            id: 'steer-manager', cat: 'steer', name: '🙋 An agent asks the Manager', cmd: 'oc.sh ask --manager inbox --file F --key KEY',
            in: 'Nothing: a Conductor, a worker or a fork asks. The Manager may bring the question to you.',
            lives: 'Choose the actual role or registered session. The question is a correlated Mail ask; the original M number identifies its answer.',
            back: 'The committed ask and actual delivery observation. The recipient records the answer with room answer; chat prose alone is not the answer relation.',
            brief: [
              {title: 'What it is', lines: [
                'Both ask and steer with asks support a real Manager recipient. Bare steer `--manager` addresses role:inbox; explicit primary addresses role:primary; desk addresses role:desk. A directory status does not redirect the question.',
              ]},
              {title: 'Observation is optional', lines: [
                'The send returns after commit unless observation is requested. Ask `--wait --max SECONDS` observes the correlated answer; `--wait-on M-<n>` reattaches to the existing ask without resending. Continue independent work when the answer is still pending.',
              ]},
            ],
            run: [
              '# choose the actual inbox recipient and question file',
              'oc.sh ask --manager inbox --file F --key KEY',
              '# an explicit primary question through the same Mail authority',
              'oc.sh steer --manager primary --asks --file F',
              '# the recipient answers the original ask, with its actual answer file',
              'oc.sh room answer M-<n> --file A',
            ],
            fields: [
              ['Who sends it', 'The actual admitted caller. Manager-target admission checks recorded identity, current seats, message kind and length; it does not infer authority from a sender label. {{ib-reaches|Inbox routing}}'],
              ['The prompt goes in', 'The actual question file. On steer choose asks explicitly; on ask choose the actual target or Manager selector.'],
              ['The long answer lives', 'The ask record uses the actual caller socket or explicit parent. Room reads the correlated answer; when a record AP exists, room answer appends the answer there after commit. No filing fallback is inferred.'],
              ['What comes back', 'The original M number and actual Mail state. Passed is delivery, not proof of handling; a recorded correlated answer is a separate fact.'],
              ['The doorbell', 'The answer is its own Mail message. A chosen reminder uses `oc.sh ring --at TIME`; it is not an answer observation or a completion ring on a guessed input.'],
              ['Where it is written', 'THE SIDE CHANNEL [ap:RIXJ62]. Code: oc_ask, oc_steer and oc_room._mail_answer. In the Conductors tab: {{cd-reach/cd-r-asks|It asks the Manager}}.'],
            ],
            fine: [
              '- Detail goes by handle; read the actual caller-specific admission result rather than assume one limit or a private batch exemption.',
              '- Steer can select a recorded Manager seat number; ask uses inbox, desk or primary, or an actual registered target. Do not transfer selectors between the two CLIs by analogy.',
              '- No busy-only refusal or idle-only default is implied. A returned, closed or uncertain target remains the actual core result.',
            ],
          },
        ],
      },
      {
        id: 'example',
        title: 'One request, start to finish',
        sub: 'a worked example',
        lead: [
          '**You ask about two things at once, and name only one program.** The fork asks the program you named, offers the other request to a program it chose, which declines, starts a quick program instead, and reports. Commands are templates using actual prepared files; the programs, ids and handles here are made up. The report head is an authored outline, not literal `cmd_report` output: Worker, Purpose, Records and Owed remain authored content, separate from the typed summary.',
        ],
        items: [
          {group: 'The sequence', sub: 'what runs, in order', cat: 'forklift'},
          {code: [
            '# you:  "Engage the phone paging work and the archive timer. Is paging done? And fix the timer\'s missed run."',
            '# the Manager, in its background, and back with you at once:',
            "oc.sh seat quick --fork-self --row CODE --title 'Paging status and the archive timer'",
            '🍴 Result · Paging status and the archive timer  [ap:R7K2QF]',
            '# the fork: its room first, then running programs, then one look at each program',
            'oc.sh view --running --records',
            'oc.sh engage "[ap:PAGING]" "[ap:ARCHIVE]"',
            '# paging, which you named: its Conductor is idle, so the fork asks it; the Q&A is filed in that program',
            'oc.sh ask "[ap:PAGING]" --wait --max 540',
            '# the timer: you named no program; the fork chose the archiving program, and offers it your request',
            'oc.sh ask "[ap:ARCHIVE]" --wait --max 540',
            'Offer from fork cc-… (Manager-Session-NNN): Dan did not name your program; I chose it for his request below. Reply TAKE and I record it as your follow-up, or DECLINE: ‹your reason›.',
            '# its Conductor answers:  DECLINE: this program only cuts records; the timer is not its work',
            '# so the request stays the fork\'s: it checks posture, then starts a quick program for the timer',
            'oc.sh posture',
            '# A holds Dan\'s words, P the Purpose: words go in files, never in the command\'s quotes',
            'oc.sh quick --parent "‹session Dock›" --title "Archive timer missed run fix" --job FILE --route fresh --row CODE --exclusions EXCLUSIONS --authority-file A',
            '# choose EXCLUSIONS from the actual launch policy; use the returned root',
            'oc.sh card "[ap:ROOT]" --purpose-file P',
            '# last, its report and its For the human page, together',
            'oc.sh seat report --receipt "[ap:R7K2QF]" --report-json REPORT_JSON --human-file HUMAN_FILE',
            '# the completion ring wakes the Manager; it reads the page, adds the three programs to its list, and tells you',
          ]},
          {group: 'The report\'s authored head', sub: 'an outline, not literal renderer output', cat: 'forklift'},
          {code: [
            '[ap:R7K2QF]',
            'ROUTE: LAUNCHED · nothing else running touches the archive timer',
            'Worker: cc-… · fork of Manager-Session-NNN (cc-…)',
            '‹the new program\'s Purpose paragraph›',
            'Programs:',
            '- engaged [ap:PAGING] · phone paging rework · asked its Conductor (Q&A [ap:…])',
            '- declined [ap:ARCHIVE] · daily archive · this program only cuts records · started a quick program instead',
            '- created [ap:TIMER] · archive timer missed run fix · quick program; one worker; a bug fix with no home',
            'For the human → [ap:…]',
            '‹what it found; the Conductor\'s answer, in its own words; Records; Owed›',
            'RING: NOW · nothing to watch: the fix reports through its own program',
          ]},
          {group: 'The next day', sub: 'again, or later', cat: 'ask'},
          {code: [
            '# you:  "What did that fork find about paging?"',
            'oc.sh view --find "the fork that looked at phone paging"',
            'oc.sh view "[ap:R7K2QF]"',
            'oc.sh human "[ap:R7K2QF]"',
            '# you:  "Has paging moved since?"  The same fork can be asked again, by its Worker id:',
            'oc.sh ask cc-… --wait --max 540',
            '# or the boom: the same words within the hour come back as stored; later, brought up to date',
            'oc.sh view "[ap:PAGING]" -v --no-modal --hint-file - --wait 3000',
          ]},
          {note: '**Where it is written:** PROGRAM ENGAGEMENT [ap:FWSV8B] (§2 the look, §3 to know, §5 the offer, §7 the report); `start_manager_fork` and `cmd_report` in `scripts/oc_seat.py`; `scripts/engine/seats/forks.py`; ⚡ QUICK PROGRAM [ap:XUWU84], *For the Manager*.'},
        ],
      },
      {
        id: 'boom-stages',
        title: 'The boom, stage by stage',
        sub: 'what each of its readers receives',
        lead: [
          '**Two modes, one material.** This page follows a verbose boom from your command to the model\'s prompt: what each of its readers is handed, in what order, inline or in a file, and where a threshold applies. It repeats the boom\'s entries under *Questions or looks* on purpose, from this one direction.',
          '- **Ask a question and a tool-using agent answers it** ([[tool mode]]). **Ask nothing and you get the program\'s [[standing account]]:** the same call, but its writer has no tools and only summarizes what it is given.',
          '- **Both are fed the same material:** the same selected [[packet]] of the program\'s own records, eligible [[earlier-record Dock|earlier-record Docks]] included, behind the same [[frame]] (the 📇 Card whole and selected orientation records; live invocation Brief projection is not known). The readers that have tools also get the [[references block]], and tool mode adds its sessions index, your question and its thread†.',
          '- **These are the only two boom modes that call a frontier model.** The question selector and `--find` are small calls of their own, beside the main path. A question asked again past its hour, when the program\'s records changed, is tool mode too, on a shorter path: one answering agent and no gatherer (the delta, stage 4). The compact boom, the No-summary boom and the named-program boom call no model at all.',
        ],
        cards: [
          {cat: 'boom', title: 'No question: the standing account', lines: [
            'Two readers. **The writer** (the [[sealed writer]], Claude Opus 5.5 at high): one call, no tools, always. **Its gatherer** (from the `boom_gatherers` ladder on [ap:UM3CSW], the same ladder as tool mode): only when the program is over 300K tokens; it selects what the writer reads.',
          ]},
          {cat: 'boom', title: 'A question: tool mode', lines: [
            'Two readers, always both, on a new question. **The [[gatherer]]** (from the `boom_gatherers` ladder on [ap:UM3CSW]) goes first, on one of two jobs: `outside` when the program is at or under the threshold, `select` when it is over. **The [[answering agent]]** (selected through `choose_boom_seat` for the current `boom_answerers` role on [ap:UM3CSW]; `--answer-agent` requests an agent, not a fixed model default) then answers, with tools. Asked again with the records changed: the answering agent alone, bringing the stored answer up to date (a [[delta]]).',
          ]},
        ],
        items: [
          {group: 'The two modes on one table', sub: 'each mode has two thresholds: one routes the build, one caps what its last reader receives', cat: 'boom'},
          {table: {
            columns: ['', 'Under the threshold', 'Over the threshold', 'The threshold'],
            rows: [
              ['**Standing account** (no question; a writer without tools)',
                'No gatherer: the writer reads the whole packet. Always a full account.',
                'A gatherer reads the packet and hands the writer a selection of about 450K tokens. A full account, or a delta*.',
                '**300K tokens**: the whole packet as the writer would read it.'],
              ['**Tool mode** (any question; an answering agent with tools)',
                'The gatherer still runs, but only fetches what lies outside the packet (what the references name, the code, session histories, answers from the program\'s own agents). The answering agent reads the whole packet plus that.',
                'The gatherer selects from the packet (aiming at about 200K tokens) and fetches the outside material too. The answering agent reads its hand-off.',
                '**250K tokens by default** (`--tools small` 60K, `medium` 150K, or a count from 30K to 300K): the whole packet as the answering agent would read it.'],
            ],
          }},
          {note: '**No threshold decides what a gatherer may read.** Whenever one runs, it is handed the whole packet as a file, to read with its own tools as far as it needs, and the frame inline in its first message, word for word as the last reader gets it. (The *last reader* is the one that writes what you read: the standing account\'s writer, or tool mode\'s answering agent.) Both thresholds act on the last reader. The first, in the table, decides whether it reads the whole packet or a gatherer\'s selection. The second is a [[ceiling]] on its prompt: 700K tokens for the writer; 1½ × the tool-mode threshold (375K by default) for the answering agent. Over the ceiling, the gatherer is asked once to trim its list, then the oldest evidence is dropped.'},
          {note: '* **The standing account\'s [[delta]]** (over 300K only): the gatherer also gets the previous account and the changes since it, and the writer gets the previous account whole plus the gatherer\'s pick from those changes. (If the changes alone pass 300K or cannot be measured, or the previous account already carries three deltas, or its last full build is a day old, the boom writes a full account instead.)'},
          {note: '† **Tool mode\'s [[thread]]:** a question carries the earlier questions whose answers it needs: one it repeats, and those whose answers looked into what it asks, never one that only mentions the same thing. From the program\'s last ten, whoever asked them, one small selector call (the question selector) picks them, and they travel whole, with their answers, to the gatherer and the answering agent. If those ten with their answers pass 80K tokens, no selector call is made and the gatherer chooses from all ten itself. `--standalone` is accepted and ignored.'},
          {group: 'Who is handed what', sub: 'the four readers, side by side', cat: 'boom'},
          {table: {
            columns: ['', 'Standing account: the writer', 'Standing account: the gatherer', 'Tool mode: the gatherer', 'Tool mode: the answering agent'],
            rows: [
              ['**Runs**', 'Always: one sealed call, no tools.', 'Only over 300K tokens.', 'Always, first, on one of two jobs: `outside` (under the threshold) or `select` (over it).', 'Always, after the gatherer, with tools.'],
              ['**The frame**', 'Inline, whole.', 'Inline, whole.', 'Inline, whole.', 'Inline, whole.'],
              ['**The references block**', 'Never: it has no tools to follow a reference.', 'Inline.', 'Inline.', 'Inline.'],
              ['**The sessions index**', 'Never.', 'Never.', 'Inline.', 'Inline.'],
              ['**The table of contents**', 'Never.', 'Inline, up to 132,000 characters; whole in a file.', 'The same.', 'Never.'],
              ['**The packet**', 'Inline. Under 300K, whole; over it, the gatherer\'s selection.', 'A file, whole, whatever its size.', 'A file, whole, whatever its size. On the `outside` job, also inline when it is at most 264,000 characters.', 'Inline. Under the threshold, whole; over it, the gatherer\'s selection, with the file\'s path to search.'],
              ['**The question and its thread**', 'None: there is no question.', 'None.', 'Inline, the question last.', 'Inline, the question last.'],
              ['**What it produces**', 'The account: its one reply.', 'A list of what to pass on. Python fetches each item.', 'A list, and a dossier of its own labelled summaries and the program\'s agents\' answers. Python fetches each item.', 'The answer, written to `answer.md` (plus optional `unchecked.md`).'],
            ],
          }},
          {group: 'Stage 1 · The packet', sub: 'the program\'s own records, in one file', cat: 'boom'},
          {text: [
            '**Python builds it at every build, the same way in both modes, before any model runs.** It is one text; whenever a gatherer runs, it is written out as one file, `deterministic-packet.txt`, in the build\'s working folder.',
            '- **The program\'s own material only.** The live-only program inventory supplies candidates, not every archived body: archive-inclusive metadata identifies omitted archived subtrees. Eligible [[earlier-record Dock|earlier-record Docks]] come from the cut ledger. Outside records follow the actual Room program pointers and tenure report pointers, authored job and state-record references. An authored root-note registry is not the live tenure reader, and neither it nor a message mentioning a Brief supplies an invocation reading set.',
            '- **Nothing merely referenced is ever rendered into it:** not what a DECISION names, not what the StageConfiguration names. Those reach the readers only as reference lines (stage 3).',
            '- **Its sections, in order:** a title line and a line on the source order; `## Registry spine`, one line per Conductor; `## Orientation`, the selected frame (stage 2); `## Chronological history`, oldest first, by Conductor; `## Plan and current record overlays`; `## Current Conductor/primary-worker material`, the newest messages in whole rounds; `## Source qualifications`, one line for every omission, window and unread note. These section labels do not certify an invocation reading set: the Room-backed registry spine prints Briefs as not known.',
            '- **History** holds selected Conductor Reports, [[DECISION|DECISIONs]], your Authorization, the consolidators\' [[FINAL|FINALs]] (and an open scope\'s current PREFIX), leg Results, human accounts and working notes. An earlier, archived or completed plan, scope or Ledger sits here too, labelled `(not current)`. A Brief document selected as ordinary history is not proof of an invocation assignment; Room-backed tenures do not supply that reading set.',
            '- **The overlays are only what is live now:** the live plan, scopes and Ledger; the one live ConductorState (the root\'s direct child that carries the record; every other copy is history, labelled a copy); the StageConfiguration; the program root.',
            '- **Guaranteed, whatever the size:** Conductor Reports, DECISIONs, the Authorization, FINALs and current PREFIXes, leg Results, every overlay, and earlier plans, scopes and Ledgers. None is ever left out for size.',
            '- **Soft:** working notes (a leg\'s prompt above its Result is one), ConductorState copies, old unlinked Brief documents, and a scope\'s newest human account when no record links to it. The unlinked Brief documents are ordinary history, not evidence of a current or historical invocation assignment. (A human account that a report, a DECISION or another primary record links to is kept; a worker\'s unlinked one is left out.) Soft blocks go in only while the packet stays within a soft target: 400,000 characters, or 1,200,000 for a program a week old or with a hundred DECISIONs, scopes and FINALs. Each one left out is named in Source qualifications. On a long program the guaranteed records alone pass the target, so every soft block is left out.',
            '- **One more cut, in both modes:** a plan or scope note over 100,000 characters keeps only its plan-like sections, and its block says which lines.',
          ]},
          {group: 'Stage 2 · The always-read frame', sub: 'identical for every reader, always inline', cat: 'boom'},
          {text: [
            '- **What is in it, the Card first:** the [[📇 Card]] (its Purpose; then its Result and Owed, marked as a dated snapshot), the selected [[SkyView]] from the Room-backed seed, and a quick program\'s selected original assignment. Full-program Room-backed tenures report `Current Briefs: not known`; per-invocation Brief projection remains unresolved. Explicit Brief items in non-Room fixture inputs remain supported by the pure selector, not evidence that live projection works.',
            '- **Always inline in the prompt, never only in a file.** The writer and the answering agent find it at the head of their one message. A gatherer finds it in its first message, under `# The frame`: Python appends it there itself, word for word, so no gatherer has to open a file to learn what the program is for. (The packet file carries it too, under `## Orientation`.)',
            '- **Who gets it: every reader, the same text.** The standing account\'s writer (under 300K, over it, and on a delta), its gatherer when one runs, tool mode\'s gatherer on either job, and the answering agent.',
            '- **It never depends on a gatherer.** Python places it at the head of the last reader\'s prompt, whatever the gatherer picked. (If the gatherer\'s selection happens to hold the same text word for word, it is not repeated.)',
            '- **Frame fitting acts on selected items, not on missing readings.** The caller supplies half its ceiling in characters: 770,000 for the standing account; 412,500 for tool mode at its default size (247,500 at `medium`, 99,000 at `small`). Over that limit, `fit_frame` first turns older selected Brief items into reference lines, then crops the newest selected Brief and SkyView around a handle pointer. The Card and quick assignment are not cropped, and the packet items and file keep their texts unchanged. The helper does not discover invocation Briefs; its support for explicit fixture items is not live Brief projection. The roughly 65,000-character MCI frame is a measured historical example, not a current reading certificate.',
          ]},
          {group: 'Stage 3 · The references block', sub: 'what the settings and the DECISIONs name: reference lines, never a record\'s text', cat: 'boom'},
          {text: [
            '- **A second always-read block, right after the frame and outside it**, so the frame stays word for word the same for every reader. It opens `### References: what the program\'s configuration and its DECISIONs name`. A script builds it, never an agent; every entry only points.',
            '- **Part A: what the StageConfiguration names** (for a quick program, the `policy:` block of its root note). Python parses its fields and lists every Anchor Point, Dock, slice-group name, `{"tags": …, "root": …}` parcel and file path it finds: each one once, with the fields it appears in and what each field means, its title (📦 marks an archived node) and, for a path, whether it is on disk. **Parsed, never pasted:** the StageConfiguration\'s own text is not in the block. The record itself is a block of the packet.',
            '- **The [[curated DECISION list]].** One line for each DECISION that brings in something new: `- DECISION [ap:…] "its name" → the new references`. *New* means an Anchor Point or a file path that the packet neither carries nor names in any other block, and that Part A does not already list. Never the DECISION\'s body (every DECISION is whole in the packet), and a DECISION that brings in nothing new has no line. Its head line names the packet file, so a reference that is not in front of a reader can be searched for there with `rg -n`.',
            '- **Who gets it:** every gatherer, in both modes (the standing account\'s only when it runs, over 300K), and tool mode\'s answering agent.',
            '- **Who does not:** the standing account\'s writer. **Why:** these lines only point at things that have to be opened to be of use, and the writer has no tools to open them. A reader with tools follows one when the question turns on it, and a gatherer hands one over with an `ap`, `dock` or `estate` line of its list (stage 8).',
            '- **Always inline, never capped, never cropped:** the frame\'s fallback does not touch it. For scale: about 28,000 characters on MCI (57 items in Part A; 56 DECISIONs bringing 98 references), about 1,700 on a small quick program.',
          ]},
          {group: 'Stage 4 · What tool mode adds, and the delta', sub: 'the sessions index, the question and its thread; the standing account\'s previous account', cat: 'boom'},
          {text: [
            '- **The [[other-sources index]]** (`### Other sources`), inline right after the references block, for tool mode\'s gatherer and its answering agent only. It has one part, the program\'s sessions: every live one, the newest 20 Conductors and the newest 30 others, one line each with its role, its model and whether it is live idle (ask it directly), live busy (ask through its Conductor) or trimmed (read its history). The standing account gets no index.',
            '- **The thread†.** The earlier questions the selector attached travel whole, each with its stored answer, to both agents. The gatherer also sees one line for each of the ten that was not attached (past 80K tokens: all ten, a long answer shown as its head and tail around its file\'s path), and one line for each of up to 40 older questions under a heading of their own, so nothing asked is out of reach; it may attach one itself with an `earlier N` line. Each question is marked by who asked it.',
            '- **The question\'s delta.** Asked again past its hour (or nearly again: the selector\'s `base`), with the program\'s records changed since the stored answer: one answering agent (selected through `choose_boom_seat` for the current `boom_answerers` role; `--answer-agent` requests an agent, not a fixed model default) and **no gatherer**. It is handed the stored answer verbatim, the table of contents of what changed, the changes themselves inline when they are at most 50K tokens, else as `changes.md`, the whole current packet as a file, and the related answers; its brief says *merge, never append*, and its answer ends with `## What changed since the earlier answer`. A full build replaces it after three deltas in a row, on a partial or failed earlier answer, a swept cut, a larger size, `--refresh`, or changes over the ceiling; age alone never does. Nothing changed: no model at all, the stored answer with the line *Nothing in the program\'s records has changed since this answer*.',
            '- **The question** comes last in both tool-mode prompts.',
            '- **The standing account\'s delta** (the * above) adds two files for its gatherer: the previous account, and a changes file holding every record new or revised since that account was written (its blocks numbered `C0001` …). The gatherer picks from the changes what the previous account does not already reflect, and may approve the whole file with one line. A plan, a scope, the Ledger or the ConductorState is in the changes only when it changed.',
          ]},
          {group: 'Stage 5 · Routing by size', sub: 'where a threshold applies, and where none does', cat: 'boom'},
          {text: [
            '**What is measured is the last reader\'s whole prompt with the whole packet in it:** the frame, every record and the newest messages (in tool mode also the references, the index, the thread\'s attached questions and your question), counted as characters ÷ 2.2, an estimate of Opus tokens.',
          ]},
          {table: {
            columns: ['', 'Standing account', 'Tool mode'],
            rows: [
              ['**The threshold that routes**', '300K tokens. At or under it: no gatherer, the writer reads everything. Over it: a gatherer selects.', 'The size, D: 250K by default (`small` 60K, `medium` 150K, or 30K to 300K). At or under it: the gatherer\'s job is `outside`, and the answering agent reads the whole packet. Over it: `select`, and the answering agent reads the gatherer\'s selection.'],
              ['**The gatherer\'s aim**', 'About 450K tokens of selection: less only when the frame, the newest messages and a delta\'s previous account leave less room under the ceiling; never under 60K.', 'On `select`: 0.8 × D of selection (200K by default), never under half of that. On `outside`: whatever room the whole packet leaves under the ceiling.'],
              ['**The ceiling on the last reader\'s prompt**', '700K tokens.', '1.5 × D: 375K by default (225K at `medium`, 90K at `small`).'],
              ['**What the gatherer may read**', 'No limit: the whole packet file, and anything else, only ever reading.', 'The same.'],
              ['**Limits inside the gatherer\'s first message**', 'The table of contents: 132,000 characters inline.', 'The table of contents: 132,000 characters inline. The inline packet: 264,000 characters, on the `outside` job only.'],
              ['**The frame\'s fallback**', 'Over 770,000 characters.', 'Over 412,500 characters at the default size.'],
            ],
          }},
          {text: [
            'These are the code\'s defaults: `BUDGET_TOKENS`, `SELECTION_TOKENS`, `CEILING_TOKENS` and `TOOL_SIZES` in `scripts/oc_view_cache.py`; `TOC_BUDGET` in `oc_view_story.py`; `INLINE_PACKET_CHARACTERS` in `oc_view_research.py`.',
          ]},
          {group: 'Stage 6 · The table of contents', sub: 'the gatherer\'s map of the packet file', cat: 'boom'},
          {text: [
            '- **For gatherers only**, in both modes and on both tool-mode jobs; never the writer, never the answering agent. It lists every block of the packet file, one line each, so a gatherer goes straight to a block instead of searching a file that can run to millions of characters.',
            '- **Where.** Inline in the gatherer\'s first message, after the frame and the references (in tool mode, after the index), up to 132,000 characters. And whole, every line, in `packet-toc.md` beside the packet file. Its head gives the count of blocks, lines and characters, the packet file\'s path and the path of the whole table.',
            '- **[[Block id|Block ids]].** Every block of the packet has an id: `B0001`, `B0002` … in file order, printed first in the block\'s own heading (`### B0001 · …`) and first on its line of the table. An id belongs to this one build\'s file: a gatherer uses it to find a block, never in its hand-off list and never outside the run.',
            '- **A line:** `‹id› L‹first›-‹last› ‹size› ‹kind› ‹handle› ‹title›`, for example `B0412 L18204-18377 9.6K DECISION+ [ap:K7M2QF] The ruling\'s title`. The lines are the file\'s own line numbers, counted from 1, from the block\'s heading to its last line. The size is in characters. The handle is the AP-ID, else the first eight characters of the node\'s id. A 📦 before the title marks an archived node. A title is cropped at 128 characters, a DECISION\'s at 256.',
            '- **The kind** names the record: `DECISION` (`DECISION+` when the curated DECISION list names it), `report`, `FINAL`, `current PREFIX`, `leg Result`, `Authorization`, `human account`, `working note`; in the overlays `plan`, `scope`, `Ledger`, `ConductorState`, `StageConfiguration`, `program root`; in history `earlier plan`, `completed scope`, `ConductorState copy` and the like; `(windows)` after it when the block is not the whole note. Some lines end with a fact: a FINAL\'s scope; a leg Result\'s leg, unit and note lines; for the StageConfiguration and the program root, that they carry the program\'s configuration.',
            '- **Its groups.** The lines sit under one heading per section and Conductor: `## Orientation · the frame, inline in your first message`, `## History · Conductor -003`, `## History · no Conductor named`, `## Current plan and record overlays`. A heading gives its first and last id, its line range, its count of blocks and characters, a count by kind, and where the blocks came from: `live` (the program\'s tree), an earlier-record Dock by its handle (📦 when archived), or `by reference` (a record the program owns outside its tree). The registry spine, the current material and the Source qualifications get one line each.',
            '- **The inline budget and the walk-back.** A table within 132,000 characters goes inline whole: that is every short program (a small one\'s whole table is 2,000 to 3,000 characters). Over it, the inline copy shortens one step at a time until it fits.',
            '- **First** a group\'s soft lines (human accounts, working notes) fold into one line under its heading, the group with the most first: `(folded: 6 human account, 1 working note: their lines are in the table file)`.',
            '- **Then** the group whose remaining lines are largest collapses to its heading and one line, `(collapsed: its 14 other lines are in the table file)`, but **keeps its DECISION and FINAL/PREFIX lines**.',
            '- **Last** those DECISION and FINAL/PREFIX lines fold, **the oldest first** by creation time, a group\'s into one line giving their counts, ids and dates: `(folded: 3 DECISION, 1 FINAL, B0412–B0420, created 2026-10-28 – 2026-10-30: their lines are in the table file)`.',
            '- **Never folded or collapsed, at any size:** the orientation group and the current plan and record overlays (the live plan, scopes, Ledger, ConductorState, StageConfiguration and program root), so a gatherer always sees the program\'s configuration lines. If those two groups alone ever passed the budget, the inline table would run over it rather than drop them; on the two longest programs they take about 5,000 and 8,000 characters.',
            '- **Nothing is lost.** Every folded or collapsed line is in `packet-toc.md`, and each group\'s heading still counts its blocks and gives its line range. Measured on the two longest programs: MCI keeps all 288 DECISION lines and all 36 FINAL/PREFIX lines inline; Sample Swarm keeps 258 of 332 and 24 of 44, the oldest folded.',
          ]},
          {group: 'Stage 7 · A small program\'s inline packet', sub: 'tool mode, under the threshold, at most 264,000 characters', cat: 'boom'},
          {text: [
            '- **When:** tool mode\'s `outside` job only (the packet at or under the threshold), and only when the packet file is at most 264,000 characters, about 120K tokens.',
            '- **What:** the gatherer\'s first message then carries the whole packet too, under `# The packet`, after the table of contents. It is the [[inline packet]]: byte for byte the file, so the table\'s ids and line numbers index both, and the gatherer reads it without a single tool call. The file is still written.',
            '- **Never** on the `select` job, and never for the standing account\'s gatherer: both run only on packets far past this size. Between 264,000 characters and the threshold, the gatherer has the table of contents and the file.',
          ]},
          {group: 'Stage 8 · What the gatherer hands over', sub: 'a list, not a write-up', cat: 'boom'},
          {text: [
            '- **Its brief** is its socket\'s note (in tool mode it also heads its first message). The standing account\'s says *select, never answer*; tool mode\'s says *gather, never answer*. Each names its files, the table of contents\' conventions and the size to aim at. A gatherer that selects is also given your order of evidence: the FINALs first and whole; leg Results watched for what only they hold; then Conductor Reports, DECISIONs and the Ledger.',
            '- **Its files:** the packet (`deterministic-packet.txt`), the whole table of contents (`packet-toc.md`), an identities-only inventory of every candidate record, and the newest Conductor messages in whole rounds. On a delta: the previous account and the changes file. In tool mode: the index as data, every offered earlier question with its whole answer, and its own [[dossier]].',
            '- **It may read anything, only ever reading:** the packet with its own tools, Workflowy by handle (archives too), the code, files, session histories. The standing account\'s gatherer may ask the program\'s current Conductor; tool mode\'s may ask any of the program\'s agents.',
            '- **What it hands over is a list** (its [[manifest]]): one file, one item a line, in the order the last reader should read them. It names what to pass on; it does not retell it.',
          ]},
          {table: {
            columns: ['A line of the list', 'What Python puts in the reader\'s prompt'],
            rows: [
              ['`ap HANDLE`', 'That Anchor Point\'s note, whole. `ap HANDLE subtree`: the node and everything beneath it (`subtree headings`: titles only).'],
              ['`render node read {…}` with `start_line` and `end_line`', 'Exactly those lines of a note. Any other `render FAMILY VERB JSON` line: that call\'s reply (a saved search, a render).'],
              ['`file PATH`', 'The file, whole. A delta\'s changes file can be approved whole this way.'],
              ['`symbol NAME`', 'The code symbol through `beacon.snippet`: its header (the file and line range), numbered lines, and past 64 lines its head and tail with a row naming the lines left out. On the same line, `start_line=N end_line=M` or `limit=N` asks for a window, `max_lines=0` for the whole body, and `file_path=…` settles an ambiguous name.'],
              ['`dock HANDLE` · `estate VIEW`', 'That Dock, or that saved view (a slice group, a parcel), as a worker would render it; `headings` for titles only.'],
              ['`map HANDLE` · `skyview HANDLE`', 'A Project Map\'s note, or a SkyView\'s, whole: rendered before everything else in the list, and never dropped at the ceiling.'],
              ['`text …`', 'The gatherer\'s own line, as written.'],
              ['`note …`, before an item', 'A short road sign, printed under that item\'s header.'],
              ['`earlier N` (tool mode)', 'Earlier question N of the thread with its stored answer, whole.'],
            ],
          }},
          {text: [
            '**The gatherer\'s own words enter in three places only:** its `note` and `text` lines, and in tool mode its dossier, which holds its summaries (each labelled as the gatherer\'s own, with the handles it covers) and the answers it got from the program\'s agents, word for word. The standing account\'s gatherer writes no summaries: it selects.',
          ]},
          {group: 'Stage 9 · How Python renders the list', sub: 'every item fetched; nothing left a bare reference', cat: 'boom'},
          {text: [
            '- **Python fetches every item and puts its text in the last reader\'s prompt.** Nothing stays a bare reference, with one exception: in tool mode under the threshold, where the answering agent already reads the whole packet, a packet record the gatherer names is not fetched twice (it is recorded as *already in the packet*).',
            '- **The rendered hand-off** opens with its title and one `CONTENTS` line naming its sections, then puts each item under a header of its own, `════════ SECTION 3/12 · ap · [ap:K7M2QF] ════════`: its place, its kind and its source exactly as the gatherer wrote it (the handle, the file path, the call with its window, the symbol\'s name). The gatherer\'s `NOTE:` comes under the header, then the text.',
            '- **Whole means whole.** A note named without a window is read in full, never as a guarded excerpt. An archived node is read from its archive and marked so. A long code symbol comes as its head and tail, marked partial, with the row that names the lines to read for the rest.',
            '- **A gap is marked, never silent.** An item that cannot be fetched (a missing handle, a file gone) becomes a section saying `Research source gap: …` with the reason, and the rest still renders. A saved-file acknowledgement is refused as a source.',
            '- **Tool mode splits the hand-off in two**, by node identity, never by title: the packet records the gatherer selected stand where the packet would; what it brought from outside the packet lands under `## Gathered for this question`.',
            '- **Tool mode\'s gatherer measures before it finishes:** `oc.sh view_run --measure RUN` renders its list exactly as Python will and prints its size against the ceiling.',
          ]},
          {group: 'Stage 10 · Each reader\'s prompt, in order', sub: 'inline means in the prompt itself; a file is a path the reader is given', cat: 'boom'},
          {table: {
            columns: ['Reader', 'Inline, in this order', 'As files'],
            rows: [
              ['**The standing account\'s writer**, under 300K', 'The frame → the history → the current overlays → what is running now → the newest Conductor messages, in whole rounds → a note on source coverage → the time.', 'None: it has no tools.'],
              ['**The standing account\'s writer**, over 300K', 'The frame → on a delta, the previous account, whole → the gatherer\'s rendered selection → what is running now → the newest Conductor messages → source coverage → the time.', 'None.'],
              ['**The standing account\'s gatherer** (over 300K only)', 'One line naming its socket, whose note is its brief → `# The frame` → `# The references` → the table of contents.', 'The packet; the whole table of contents; the inventory; the newest messages. On a delta, the previous account and the changes file.'],
              ['**Tool mode\'s gatherer**, under the threshold (job `outside`)', 'Its brief → `# The frame`: the frame, the references block, the sessions index → the table of contents → `# The packet`, when the packet is at most 264,000 characters → `# The earlier questions` → `# Dan\'s question` (an agent\'s: `# The question (JSON string), asked by ‹agent›`).', 'The same files, plus the index as data, the offered earlier answers, its list and its dossier.'],
              ['**Tool mode\'s gatherer**, over the threshold (job `select`)', 'The same, never with the packet inline. Its brief adds the order of evidence, FINALs first.', 'The same.'],
              ['**Tool mode\'s answering agent**', 'Its brief, which carries the standing account writer\'s own rules, and three tool-guidance pages → `# The material`: the frame, the references block, the sessions index → the whole packet (under the threshold) or the gatherer\'s selection from it (over it) → `## Gathered for this question`: what the gatherer brought from outside → what is running now → the newest Conductor messages → source coverage → the time → the earlier questions of the thread → your question, last.', 'Over the threshold only: the packet file\'s path, to search with `rg -n`.'],
              ['**Tool mode\'s delta: the one answering agent** (a question asked again, records changed; no gatherer)', 'Its brief, *as an update*, which says *merge, never append* → `# Program ‹handle› · ‹title›` → `## The earlier answer, verbatim (run ‹id›, written ‹ET›)` with a head saying what it is → the earlier answer → `## What changed since the earlier answer: the table of contents` → the changes, whole, when they are at most 50K tokens → the other related answers → the question, last.', '`changes.md`: every record new or revised since the earlier answer\'s cut, its blocks numbered `C0001` …; and the whole current packet, `deterministic-packet.txt`.'],
            ],
          }},
          {text: [
            'For scale: a tool-mode gatherer\'s first message measured about 70,000 characters on a small quick program, the packet inline, and about 240,000 on MCI (a frame of 65,000, references of 28,000, an inline table of contents of 132,000, no inline packet).',
          ]},
          {group: 'Stage 11 · The ceiling', sub: 'the safety net before any model is called', cat: 'boom'},
          {text: [
            '**No writer prompt goes out over 700K tokens, and no answering agent\'s first message over 1.5 × its size.** When one would, Python works through these steps, in this order, and stops as soon as it fits.',
            '- **One trim turn.** The gatherer is asked, once, to rewrite its list to a size, with each item\'s rendered size in front of it.',
            '- **Then the oldest evidence is dropped.** The standing account: the oldest items of the gatherer\'s selection. Tool mode over the threshold: the oldest packet records the gatherer selected. Tool mode under it: the packet\'s oldest history. The prompt\'s coverage note says what was dropped.',
            '- **Then the newest Conductor messages are cropped in the middle.**',
            '- **Then, in tool mode, the oldest attached earlier answer goes;** the newest is always kept.',
            '- **Never dropped:** the frame. In tool mode also the references block, the sessions index, every DECISION, and everything the gatherer brought from outside the packet.',
            '- **Still over:** no model is called, and the build fails with one line saying why.',
          ]},
          {group: 'The headings above every block', sub: 'how a reader knows what it is looking at', cat: 'boom'},
          {table: {
            columns: ['Where', 'The heading', 'What it tells the reader'],
            rows: [
              ['The packet\'s sections', '`## Registry spine` · `## Orientation` · `## Chronological history` · `## Plan and current record overlays` · `## Current Conductor/primary-worker material` · `## Source qualifications`', 'Which part of the program\'s record this is.'],
              ['A block of the packet', '`### B0412 · decision · [ap:K7M2QF] · ‹title› · Conductor -003 · …`, then a `Source:` line', 'Its block id, its class, its handle and title, `(archived)` when it is, the Conductor it belongs to and why it is there (*current Brief*, *earlier plan (not current)*, a FINAL\'s scope). The `Source:` line gives the node\'s id and parent, whether this is the whole note or which of its lines, and when it was created and changed. The class is the packet\'s own word (`consolidation` for a FINAL or PREFIX, `leg` for a leg Result, `state` for a ConductorState); the table of contents translates it.'],
              ['A block of a delta\'s changes file', '`### C0001 · …`', 'The same, numbered apart, so a change is never mistaken for a block of the packet.'],
              ['An item of the gatherer\'s hand-off', '`════════ SECTION 3/12 · ap · [ap:K7M2QF] ════════`, then `NOTE: …`', 'Its place in the hand-off, its kind, its source as the gatherer named it, and the gatherer\'s road sign.'],
              ['A code symbol', '`[snippet: ‹file› | lines 1069-1234 of 1520 | …]`, then numbered lines', 'The file, the line range and the size. Every line carries its file line number, and a long symbol names the lines left out.'],
              ['A gap', '`SECTION … · gap · ‹what was asked for›`, then `Research source gap: …`', 'What could not be fetched, and why.'],
              ['The answering agent\'s material', '`# The material` · `## Gathered for this question` · `## Newest current Conductor / primary-worker material` · `## Source coverage` · `## Earlier questions about this program`', 'Where the packet ends, and where the gatherer\'s outside material, the live messages, the coverage note and the thread begin.'],
            ],
          }},
        ],
      },
      {
        id: 'doorbells',
        aside: true,
        title: 'Doorbells',
        sub: 'what wakes the Manager, and what it carries',
        lead: [
          'A [[doorbell]] is a completion notice. Top-level work uses Mail rings on the actual input M number. A ring names an outcome, not a scraped final message or a semantic answer.',
        ],
        items: [
          {table: {
            columns: ['The observation', 'Completes when', 'Carries'],
            rows: [
              ['`oc.sh ring --on M-‹n›`: the actual input to a worker or Conductor', 'that input is covered or has a terminal gone, closed or returned outcome', 'the actual input and outcome; read the authorized Result page'],
              ['A fork call (`oc.sh seat quick --fork-self`, any fork or fork boom)', 'when the fork\'s first input `M-‹n›` is covered, gone, closed or returned (via its recorded `covered:M-‹n›` ring, or `oc.sh ring --on M-‹n›`)', 'the completion wake naming the fork session and `M-‹n›`; read its `🍴 Result` page and `oc.sh room fork get ‹fork id›`'],
              ['`oc.sh ask TARGET --file F --wait`', 'the correlated answer is recorded, or observation reports its actual terminal or unresolved state', 'the recorded answer relation, not every message in the turn'],
              ['`oc.sh view … --wait` or `oc.sh view --find …`', 'that command\'s own observation finishes', 'the owner\'s returned answer or explicit unresolved outcome'],
              ['A steer', 'its actual M number can be observed with a ring', 'commit or delivery is not proof of handling; an ask needs its correlated answer'],
            ],
          }},
          {text: [
            '**A ring gives the outcome, not a verdict on the job.** Read the Result at its actual handle and inspect Room facts when an outcome is unresolved. A stopped or gone process alone does not certify the deliverable.',
            '**Where it travels.** `oc.sh ring` commits a Mail ring addressed to the caller\'s held seat or session. The engine evaluates its wake from core facts and delivers it through the same Mail owner.',
            '**Use a real input fact.** A launch or send receipt must supply the M number. Native generation resume sends no input, and a session id cannot be turned into an input id. Where a producer lacks that fact, completion setup remains unresolved.',
            '**Inspect actual routing.** A Manager fork can register its own first-input ring. Other launch and lifecycle notices have their own recorded routes; a private program watch or an assumed inbox batch is not evidence that a completion wake was registered. {{ib-reaches/ib-r-finish|A program finishing}}',
          ]},
          {group: 'Fine print'},
          {text: [
            '- `oc.sh ring --on M-‹n›` (or `--at ‹TIME›`) is the wake for any worker, fork, Conductor or timer; end your turn after arming it. {{back/fork-bell|The ring}}',
            '- `oc.sh room session SID`, `oc.sh room mail M-‹n›` and `oc.sh room fork get SID` read actual session, input and fork-report facts. An unreadable fact stays not known.',
          ]},
        ],
      },
      {
        id: 'edges',
        aside: true,
        title: 'Edge cases',
        sub: 'rare, and kept out of the way',
        lead: [
          'None of these is the normal way to use anything. They are here so that when one happens, it has a name.',
        ],
        items: [
          {list: [
            ['Asking an agent that is in the middle of its work', '`oc.sh ask` reaches a busy agent at its next native pause, like a steer. Pass `--wait --max 540` to observe the correlated answer in Room, or re-attach with `oc.sh ask --wait-on M-‹n› --wait` without resending. The recipient answers the original M number through `oc.sh room answer M-<n> --file A`, then continues its work.'],
            ['A fork still at work', 'While a fork prepares, usually for a few minutes, a change of mind goes to the fork itself, as a steer. Once it has launched, steer the program\'s Conductor instead; `oc.sh seat list --role manager_fork` lists open forks. A steer brings nothing back by itself: the fork\'s report still comes at the end, with its ring.'],
            ['A fork that stopped to ask you', 'Answer the actual original ask with `oc.sh room answer M-<n> --file A`. A separate work instruction uses the actual file and caller-chosen kind, for example `oc.sh steer --sid SID --writes --file F`. Read the actual new input M number before arming a completion ring; a native generation resume alone sends no input.'],
            ['A program the fork chose said no', 'Its Conductor declined the offer, with a reason, or did not answer within the wait. Your request stays the fork\'s: it starts a new quick program, tries another program that fits, or brings it back to the Manager with what it tried. The report says so on a `declined` line.'],
            ['A fork that stopped before reporting', 'Its result page holds only its first line, `Created by …`, after the fork has ended, with no committed report in `oc.sh room fork get ‹id›`. Read its history (`oc.sh peek --sid ‹id›`), and start a new fork for what is left.'],
            ['A ring that fires before the program is done', 'A ring on a quick program\'s Conductor (`oc.sh ring --on M-‹n›`) fires when that Conductor stops. A Conductor that hands over to a successor, because its context is full or after promoting the job to a full program, stops while the program goes on.'],
            ['"Nothing has changed", on a running quick program', 'Rare. The boom reads a program\'s root note as one record, and a running quick program\'s Conductor rewrites its state there as it works. So a question asked again about a running quick program nearly always finds a change, and is brought up to date rather than shown unchanged.'],
            ['Asking an agent that finished long ago', 'A finished agent can still be asked, until its conversation is [[trimmed]] to History. After that it can be read, not asked.'],
            ['A very long answer to `ask`', 'Over 40,000 bytes, the output shows the first 4,000 characters and the path of a file that holds all of it. The 💬 Q&A still has the whole answer.'],
            ['Asking a Manager', 'Use the actual role selector or registered target, for example `oc.sh ask --manager primary --file F --key KEY`. Steer with asks uses the same correlated Mail authority. The answerer uses the original ask M number through room answer.'],
            ['A named-program boom on a long program with no Navigator', 'With no Navigator account to show, the Markdown modal gets every human account the program has: a hundred or more on a long one. `--no-modal` skips the push; `--modal navigator` shows only Navigator accounts.'],
            ['Forking a Manager that is nearly full', 'Past `fork_context_limit` (65% of the Manager\'s context) the fork call refuses, because the fork would start nearly full too (`--override-context` overrides `fork_context_limit` / `not known`). The fallback is a quick worker with the context written into its socket. A fork that does start and finds itself too full chooses for itself: a narrow version of the job, a thorough prompt for a fresh quick worker that takes its role, or, only when it is approaching 70%, the job handed straight back to the Manager. {{jobs/fork|First, your room}}'],
          ]},
        ],
      },
      {
        id: 'pages',
        aside: true,
        title: 'Pages, commands and code',
        sub: 'where each rule lives',
        items: [
          {group: 'Pages', cat: 'forklift'},
          {list: [
            ['PROGRAM ENGAGEMENT [ap:FWSV8B]', 'What a fork does with a topic: which programs, one look at each, to know, to tell, to do (the follow-up and the offer), before it reports, and its report with the `Programs:` lines.'],
            ['THE BOOM, FROM INSIDE A PROGRAM [ap:NPXTVF]', 'A program\'s own agents and the boom: ask early, how the answer joins a reading set, what an answer is, `--asked` and `--answer`.'],
            ['THE BOOM [ap:2BZ6DY]', 'The Manager\'s boom, and the fork boom\'s byte-for-byte copy.'],
            ['The boom\'s specification [ap:GMOCN3]', 'Tool mode: the gatherer and the answering agent.'],
            ['🚦 PARALLEL PROGRAMS [ap:8TRTVQ]', 'How a fork routes beside running programs: PROCEED, STEERED, WAITING, ASK DAN.'],
            ['⚡ QUICK PROGRAM [ap:XUWU84]', 'A quick program: its launch, its Conductor and its follow-ups.'],
            ['THE SIDE CHANNEL [ap:RIXJ62]', 'Steers and asks: the labels, who may reach whom.'],
            ['FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053]', 'A resumed agent\'s side of `oc.sh seat resume`.'],
            ['The engagement contract [ap:NO3P6I]', 'The build behind the one fork call: the `Programs:` grammar (§2.5), the bell (§2.7), the look at a program (§2.8).'],
            ['CAST [ap:DDXU5A]', 'Every agent and its model, and the helper choice.'],
          ]},
          {group: 'Commands', cat: 'forklift'},
          {table: {
            columns: ['Command', 'What it does', 'Who runs it'],
            rows: [
              ["`oc.sh seat quick --fork-self --row CODE --title '…'`", 'Starts a fork: one call, prints `‹fork id› M-‹n›` and registers a completion ring.', 'The Manager'],
              ['`oc.sh ring --on M-‹n›`', 'Arms a completion wake on a fork, worker or Conductor message (`--at ‹TIME›` for a timer).', 'The Manager; any agent'],
              ['`oc.sh engage "[ap:PROG]" …`', 'One look at each program, with every move open now.', 'A fork; the Manager'],
              ['`oc.sh seat report --receipt "[ap:R]" …`', 'Commits a fork\'s structured report and mirrors its summary and For the human page.', 'A fork'],
              ['`oc.sh room fork get ‹id›` · `list`', 'Reads committed fork reports and their `Programs:` rows from Room.', 'The Manager; anyone'],
              ['`oc.sh ask ‹id› | "[ap:PROG]" --wait --max 540`', 'A question to one agent (steering delivery through Mail); an offer; the same fork again.', 'Anyone (a Manager is never asked: it is steered)'],
              ['`oc.sh view …`', 'The boom: a look, a question, `--asked`, `--answer RUN`, `--find`, a program or a fork\'s page.', 'The Manager, a fork, a program\'s agents'],
              ['`oc.sh human "[ap:RESULT]"`', 'Prints a fork\'s For the human page (or a program\'s).', 'Anyone'],
              ['`oc.sh seat quick --agent … --socket "[ap:JOB]"`', 'Starts a quick worker on a socket.', 'The Manager; a worker, for its helpers'],
              ['`oc.sh quick …`', 'Makes a quick program and starts its Conductor.', 'A fork; the Manager'],
              ['`oc.sh steer …`', 'A message into an agent\'s conversation; with `--manager --asks`, a question up to the Manager.', 'The Manager; any agent, to the Manager'],
              ['`oc.sh seat list --role manager_fork`', 'Lists open Manager forks via Room.', 'The Manager; anyone'],
            ],
          }},
          {group: 'Code', cat: 'forklift'},
          {list: [
            ['`scripts/oc_seat.py`', '`cmd_quick`, `start_manager_fork`, `_start_self_fork` and `_run_opencode_self_fork` (the fork call across Claude, Neon and OpenCode), `cmd_report` (committing a fork report and mirroring its Markdown summary and human child).'],
            ['`scripts/oc_fork_packet.py`', '`READS`: the fork\'s held-back reads, and how they are saved.'],
            ['`scripts/engine/seats/forks.py`', '`ForkReports.record` and `render_report_markdown`: structured fork reports and their `Programs:` rows.'],
            ['`scripts/oc_ring.py` · `scripts/oc_room.py`', 'Completion rings (`oc.sh ring --on M-‹n›`) and Room reads for open forks and committed reports (`oc.sh room fork get|list`).'],
            ['`scripts/oc_engage.py`', '`main` and `build_card`: one look at each program.'],
            ['`scripts/oc_ask.py`', 'The ask, and where its Q&A goes (`qa_home`, `asked_from_outside`, `write_pointer`).'],
            ['`scripts/oc_view.py` · `oc_view_run.py` · `oc_view_cache.py` · `oc_view_summary.py`', 'The boom; its history (`show_asked`, `show_answer`, `keep_answer`); asked again (`question_action`); the question selector (`combine_questions`).'],
            ['`scripts/oc_view_find.py` · `scripts/oc_human.py`', 'Finding a program or a fork\'s page; printing a For the human page.'],
            ['`scripts/oc_steer.py`', 'Steers, their labels, and a question up to the Manager.'],
            ['`transcription-pane/app_metadata.py` · `transcription-pane/server.py`', 'The App\'s one metadata payload: `GET /api/app/metadata` — twelve families from their owning registries, `schema_version: 1`, `If-None-Match` answering `304` — read once per page boot by `static/app-metadata.js`.'],
          ]},
        ],
      },
    ],
  }, {
    id: 'allocator',
    title: 'The allocator',
    columns: ['In plain words', 'Exactly', 'Who works it out'],
    jump: true,
    glance: {
      title: 'At a glance',
      sub: 'five steps, from your words to a Conductor\'s next worker',
      columns: ['Step', 'Who does it', 'How often', 'What comes out'],
      rows: [
        {section: 'al-you', kind: '1 · You say it', sub: 'your words become typed records', cells: [
          '**You**, to the Manager, who writes it down in your words.',
          'Whenever you say it. Nothing waits on you.',
          'The **typed queue and ladders** record your program order, class, care, holds, notes and allowed role choices. Room reads the committed records. The two Workflowy pages are one-way displays, not launch-policy inputs.',
        ]},
        {section: 'al-reading', kind: '2 · The facts are read', sub: 'provider evidence and recorded spend', cells: [
          '**Scripts**, no model: `oc.sh posture`.',
          'At the requested read; provider observations retain their own source and time.',
          'Provider windows and balances, selected logins, recorded six-hour spend, Room program facts and typed queue records. It computes no band or login proposal.',
        ]},
        {section: 'al-decides', kind: '3 · The allocator decides', sub: 'the current role holder applies the job rules', cells: [
          'The actual **role:allocator** holder, read through Room; its model is not inferred from an old session.',
          'The job calls for about 50-minute wakes, with earlier reads near a reset or wall. Its automatic schedule and completed-wake coverage remain an unresolved requirement; holding the seat does not supply them.',
          'For each program, in your order: how many workers at once, which subscriptions are closed to it, which seats by default. And which Claude and ChatGPT login takes new work.',
        ]},
        {section: 'al-sends', kind: '4 · It tells whoever must act', sub: 'only when something changes', cells: [
          '**The allocator**, by message.',
          'A program at most once in 3 hours; a quiet wake sends nothing. The Manager at most once a wake.',
          'A one-line order to a program\'s [[Conductor]]; a login switch; a notice to the Manager when something needs you; a record of every wake.',
        ]},
        {section: 'al-obeys', kind: '5 · The programs obey', sub: 'at their next start', cells: [
          'Each program\'s [[Conductor]]; a [[fork]] launching a new program.',
          'From the Conductor\'s next start of a worker. Nothing running is stopped.',
          'Its next workers follow the committed policy and declared start admission. Seed advice in a Brief is judgment, not an automatic policy writer.',
        ]},
      ],
      whyTitle: 'How it decides',
      why: [
        '**Measured, not forecast.** Every decision starts from what the meters really moved in the last six hours, never from a guess at a program\'s future. A wrong call is cheap: the next wake sees what followed. {{al-reading|The reading}}',
        '**An agent decides: no solver, no objective function.** The reader reports facts. Band arithmetic, login proposals, runaways and planned-spike line adjustments are not computed by the current posture reader; their automatic production remains unresolved. The allocator\'s job rules do not prove those outputs exist. {{al-decides|What it decides}}',
        '**Several logins, several windows:** each provider observation retains its account, windows and source evidence. The policy for combining them is separate from those recorded facts. {{al-windows|Your windows question}}',
        '**Live since 18 November 2026, about 14:40 UTC.** What is proven, what has not happened yet, what is still open: {{al-today|Where it stands}}',
      ],
    },
    sections: [
      {
        id: 'al-how',
        title: 'How it works',
        sub: 'the five steps, one level down',
        lead: [
          '**The standing allocator reads evidence and judges how hard each program may run.** `oc.sh posture` reports facts: provider observations, selected logins, recorded spend and Room records. It does not compute bands, login proposals or runaways. Their missing automatic production is unresolved, not permission to infer a result or recreate a reader in notes.',
          'This page walks the five steps of the table above one level down: the page each of your words lands on, the field it becomes, the command that computes or sends, and who reads it next. Each step ends with a link to its exact rules, its numbers and its code.',
        ],
        cards: [
          {cat: 'al-once', title: 'What you do', lines: [
            'Tell the Manager what matters: program order, a hold and why, a heavy day ahead, or different seats for a role. The authorized typed acts record those choices; editing the one-way mirrors does not change them.',
          ]},
          {cat: 'al-correct', title: 'What the allocator does', lines: [
            'At every wake it reads, judges and records; only when a program\'s posture changes does it send that program\'s Conductor one line. It picks the Claude and ChatGPT login for new work, and tells the Manager what needs you.',
          ]},
          {cat: 'al-program', title: 'What it never does', lines: [
            'Stop, launch, resume, halt or seal a program; spend a banked reset; name a seat that is off your ladders or against your rules (no model made in China in a company-facing program, no DeepSeek in its peak hours).',
          ]},
        ],
        items: [
          {group: 'Step 1 · You say it', sub: 'your words become committed records', cat: 'al-once'},
          {text: [
            '**You tell the Manager; the queue records your words.** The authority is `alloc_queue`, `alloc_holds` and `alloc_spikes` in `engine.sqlite3`, read through Room. 🎛️ ALLOCATOR QUEUE ([ap:153CP4]) is a one-way display mirror, not YAML that callers edit for code to read. Entries record your order, class, care, note and unlined choice; holds record their reason and release. Use `oc.sh allocator_queue add "[ap:PROG]" --class CLASS --care CARE --note-file F` for a new entry, or `oc.sh allocator_queue set "[ap:PROG]" --note-file F` for an existing one. Supply the actual class, care and words; an absent entry is not a recorded policy. {{al-hold|Holds and release}}',
            '**Your seat ladders are typed records,** changed by authorized allocator acts and read through `Room.allocator_ladders`. 🪜 SEAT LADDERS ([ap:UM3CSW]) is their one-way display mirror: preferred, acceptable and last-resort rungs, with the roles each ladder serves. Editing the display does not change a launch.',
            '**A ruling for the allocator itself** (*go live*, *freeze*, a hold, a pin) goes to it as a message from the Manager: `oc.sh steer --sid ‹allocator id› --rules --file F`. It records the ruling at the top of its page and obeys it until you lift it.',
            'What each field changes, and how to say it: {{al-you|What you say}}.',
          ]},
          {group: 'Step 2 · The meters are read', sub: 'an explicit read, with each observation\'s source time', cat: 'al-ask'},
          {text: [
            '**The usage database records calls and quota observations.** `oc.sh posture` reads recorded calls from `usage.sqlite` for the last six hours and groups their USD and counts by program, family and actual Room session role. A missing role stays not recorded; titles and agent names do not fill it.',
            '**Provider evidence is read through its owners.** Live posture reads F1 Claude meters and the registered provider adapters, preserving windows, balances, status, source and observation time. A failed observation remains not known, not a band or available room. `usage_db pace` is a separate display-only latest-window calculation, not the old burn/ratio/band report.',
            '**Neon quota evidence comes from live host quota_read.** The direct named-account reader matches enrolled public identity to the active native login. Other signed-out accounts report not known rather than a saved historical balance; a missing or changed identity is reported, not reconstructed. A pooled estimate is not a named account allowance, and missing burn is not zero. The intended provider-wide hourly allowance, historical/manual account displays and App interoperability remain unresolved requirements; these direct readers do not prove them. Your accepted hourly cadence remains policy intent, not vendor approval.',
            'Each formula, one by one: {{al-reading|The reading}}. Several logins and windows at once: {{al-windows|Your windows question}}. One real reading with every number traced: {{al-example|A worked example}}.',
          ]},
          {group: 'Step 3 · The allocator decides', sub: 'the declared role and current holder', cat: 'al-correct'},
          {text: [
            '**The allocator is the current holder of role:allocator.** Read its actual seat and session through Room; `config/standing_roles.toml` declares its `allocator_agent` ladder and instruction pages, not a fixed model in this guide. Its job page is [ap:51IP7G], with records in the 🎛️ ALLOCATOR Dock ([ap:5HJ140]). **Historical 18 November observation:** Allocator-001 went live at about 14:40 UTC; Allocator-002 began coverage at about 14:53, with its first wake at 15:00. Those dated sessions are not the current holder or enablement evidence.',
            '**One wake, in order:** read posture and the committed queue, then the actual evidence needed to place each program; apply the job\'s authorized judgment rules, commit any changed directive and record the wake. Bands, login proposals and runaways are not computed by posture. The required automatic schedule, completed-wake coverage and policy calculations remain unresolved; a timed ring or an authored record is not that integration.',
            '**The default steps, in one line:** at a wall, close that subscription to the program; when hot, the lowest program in your order steps down first (a cheaper seat, then one worker fewer, then a pause); when cold with room that would go unused, step up in your order; otherwise send nothing.',
            'The rules, with their numbers: {{al-decides|What it decides}}.',
          ]},
          {group: 'Step 4 · It tells whoever must act', sub: 'a line, a login, a notice: only on a change', cat: 'al-program'},
          {text: [
            '**To a program\'s Conductor: a committed directive,** only when its posture changes under the allocator\'s rules. `oc.sh allocator actuate steer "[ap:ROOT]" --decision D --expected-version V` commits policy, the directive and its Mail steer in one transaction. D is the actual decision JSON file; V is the current version, not a guessed retry value. A labeled `oc.sh steer` alone does not write allocator policy. {{al-sends/al-run|The directive act}}',
            '**Logins:** it moves new Claude work with `oc.sh claude_accounts use ‹login›` and the ChatGPT account with `oc.sh chatgpt_accounts use ‹login›`. While it covers, the Manager no longer switches logins.',
            '**Neon sign-in stays yours.** Use the official `agy acp --login` flow at your keyboard. `oc.sh subscriptions enroll neon:LABEL --identity ID --json` records the label and actual public native identity in the registry, changing no authentication. `oc.sh subscriptions use neon:LABEL --mode manual` returns native sign-in instructions with no declaration write; its reply is not proof of native sign-in. `oc.sh usage_neon --json` reads live host quota_read for the active login, not a reading file or a chosen signed-out account. Manual quota import and operator-declared attribution remain unresolved requirements; native readings are not those features. LABEL and ID are actual account inputs, never inferred from old readings.',
            '**To the Manager:** at most one batched notice a wake, only when something needs it (a start worth making, a wall, a runaway it paused, a login moved, a planned spike, the status page out of date). It arrives as *Seat allocator writes: …*, and the Manager acts as it judges and brings you what needs you.',
            '**To a launching fork that asks:** seed advice for the program it is launching. **To itself:** a ⏱️ record of every wake, quiet ones included, under its page.',
            'Each message, word for word: {{al-sends|What it sends}}.',
          ]},
          {group: 'Step 5 · The programs obey', sub: 'at the next start, never by stopping work', cat: 'al-program'},
          {text: [
            '**A Conductor obeys the committed policy from its next start of a worker.** `Room.allocator` is the current policy reader; a ConductorState note is a work record, not the launch authority. Running workers land on the seats they started on.',
            '**A launching fork may record seed advice in the Brief:** read the current facts and the priced menu, then state the chosen cast and lines. That prose does not declare exclusions, create queue policy or replace start admission.',
            '**A start chooses from declared facts:** `choose_seat` reads exclusions, pool closures and typed ladders, with live pool evidence where required. An explicit model is admitted as requested or refused by name; there is no band-ranked warning-and-continue route. {{al-obeys/al-o-launch|At a launch}}',
            'How each one reads it: {{al-obeys|How programs obey}}.',
          ]},
          {group: 'Who decides what', sub: 'code, the allocator\'s judgment, or you', cat: 'al-layer'},
          {table: {
            columns: ['What', 'Who decides', 'How'],
            rows: [
              ['Your programs\' order, how much each matters, how careful each must be, holds, notes, heavy days ahead', '**You**', 'Said to the Manager; authorized acts commit the typed queue, hold and spike records, then publish their display.'],
              ['Which models may fill each role, best first', '**You**', 'Authorized acts change the committed ladder records; Room supplies them and the page displays them.'],
              ['Current provider windows, balances, selected logins and recorded spend', '**Code reads facts**', '`oc.sh posture`; missing evidence stays not known.'],
              ['Pace, burn, ratio, band and which login should take new work', '**Policy judgment; automatic production unresolved**', 'The posture reader does not compute these decisions. A job-page formula is not a current output field.'],
              ['Each program\'s posture: how many workers, closed subscriptions, default seats, its next Conductor', '**The allocator**, by judgment', 'The default steps on its job page; it may depart from them with a stated reason.'],
              ['Whether an observation is current enough for a decision', '**The allocator**, using actual source and time', 'The reader preserves provider status and observation time, not a synthetic band.'],
              ['Whether a jump is a measured runaway, and which programs drew it', '**Automatic production unresolved**', 'Current posture has no runaway classification or last-hour cause list; absent evidence cannot be guessed.'],
              ['What a stale meter means for a decision (unknown, never room), pausing a measured runaway, how long a change must stand', '**The allocator**, by judgment', 'Rules on its job page.'],
              ['Starting, halting or sealing a program; spending a banked reset', '**You and the Manager**', 'Never the allocator: it only suggests.'],
              ['How a program shapes its work under its line', '**Its Conductor**', 'It obeys the line at its next start.'],
            ],
          }},
          {note: '**Facts, policy and acts have different owners.** The reader reports evidence; the allocator applies authorized judgment; typed acts commit policy. Missing automatic calculations remain missing features, not a grant to add a side channel, guess a band or treat silence as room.'},
        ],
      },
      {
        id: 'al-you',
        title: 'What you say',
        sub: 'your words, where they land, what each changes',
        lead: [
          '**Tell the Manager what matters, in your words.** Authorized acts record queue, hold, spike and ladder choices in `engine.sqlite3`; Room reads them. The two Workflowy pages display those records in one direction, not as a second input channel.',
        ],
        cards: [
          {cat: 'al-once', title: 'The queue display', lines: [
            'The one-way mirror of committed queue, hold and spike records: program order, class, care, reasons, notes and planned heavy days. Room reads the authority in `engine.sqlite3`; 🎛️ ALLOCATOR QUEUE ([ap:153CP4]) displays it.',
          ]},
          {cat: 'al-format', title: 'The ladder display', lines: [
            'The one-way mirror of committed ladders, their role assignments and three tiers of seats. Starts read `Room.allocator_ladders`, not 🪜 SEAT LADDERS ([ap:UM3CSW]) as an input page. Your policy rules still govern the allocator\'s choices.',
          ]},
        ],
        items: [
          {group: 'In the committed queue', sub: 'one entry per program, in your order', cat: 'al-once'},
          {
            id: 'al-order', cat: 'al-once', name: 'Your order', toc: 'Order',
            in: 'Which program matters most. The list\'s order is the only priority.',
            lives: 'First = most important. Room supplies the committed rank; hot/cold stepping is the allocator\'s judgment under the policy, not an automatic effect of moving a displayed entry.',
            back: '**You**, through the Manager, choose the order; the typed queue act records it.',
            brief: [
              {title: 'What it changes', lines: [
                'The allocator\'s judgment rule is to step down the lowest-ranked program whose step would save at least 0.2 points an hour on a hot subscription, and step up in your order when cold room would otherwise expire. Current posture reports rank and recorded spend; it does not calculate the 0.2-point saving or execute these steps. Automatic saving and step selection remain unresolved requirements.',
              ]},
              {title: 'How you say it', lines: [
                '"Put Conversation view first." The Manager commits the actual queue order through `oc.sh allocator_queue`; moving the Workflowy mirror does not write that order. The allocator reads the committed rank.',
              ]},
            ],
            runLabel: 'Historical display notation · not a current queue-write command',
            run: [
              'allocator_queue:              # schema allocator-queue/2; first = most important',
              '  - program: "[ap:ZN65YR]"',
              '    words: unified archiving',
              '  - program: "[ap:6MU3WV]"',
              '    words: conversation view',
            ],
            fields: [
              ['Read by', '`oc.sh posture`, which prints each program\'s place beside its spend (`#2 important/open`), then the allocator.'],
              ['A program with no entry', 'Its class and care are not recorded. Adding an entry requires both; neither is inferred from its position or activity.'],
              ['Stands', 'Until you change it.'],
            ],
            fine: [
              '- The Manager changes the typed queue through `oc.sh allocator_queue`; the post-commit mirror displays the result.',
              '- Code: `Room.allocator_queue` over `engine.sqlite3` (`alloc_queue`); the order reaches Workflowy only as the one-way post-commit mirror [ap:153CP4]. The steps that use it are the allocator\'s: job page [ap:51IP7G] §5 and §P4.',
            ],
          },
          {
            id: 'al-class', cat: 'al-once', name: 'Class', tag: '`critical` · `important` · `background`',
            in: 'How much a program matters.',
            lives: '**critical**: never paused on a forecast, keeps one worker at a wall, never stepped down for a planned spike. **important**: paused only under its stated rules. **background**: runs only on room that would otherwise go unused. These are the allocator\'s judgment rules, not inferred queue values.',
            back: '**You**; the allocator applies it, by judgment.',
            brief: [
              {title: 'What each word does', lines: [
                '- **critical**: never paused on a forecast. At a wall it keeps one worker on the cheapest seat that still runs; with none left, it is paused at the measured wall and the Manager is told. It is not stepped down for a planned spike (the lowered line itself is the same for every program on that subscription).',
                '- **important**: paused only at a measured wall or for a measured runaway, never on a forecast.',
                '- **background**: runs only on room that would otherwise expire unused.',
              ]},
            ],
            fields: [
              ['Required choice', 'A new queue entry needs an explicit class: `critical`, `important` or `background`. Missing class is not recorded; `ordinary` is not an accepted alias.'],
              ['Stands', 'Until you change it.'],
            ],
            fine: [
              '- Code: `alloc_queue.class` in `engine.sqlite3`, read by `Room.allocator_queue`; `Allocator` is the sole writer, and the page is a one-way mirror. What each class does is the allocator\'s rule: job page §P3 and §P4.',
            ],
          },
          {
            id: 'al-care', cat: 'al-once', name: 'Care', tag: '`strict` · `careful` · `flexible` · `open`',
            in: 'How careful a program must be: how far down a ladder its seats may go.',
            lives: 'From `strict` (the cast as written) to `open` (last resorts too). A new queue entry needs explicit care; missing care is not recorded. Under the allocator\'s judgment rules, `open` allows cheaper implementer rungs; `careful` and `strict` preserve the seats and reduce workers instead.',
            back: '**You**; the allocator applies it, by judgment.',
            brief: [
              {title: 'What it changes', lines: [
                'Only how a hot subscription is taken out of this program. With `open`, its implementers may move down their ladder as far as the last-resort rung and it keeps its workers. With `careful` or `strict`, its seats stay where they are and it runs one worker fewer instead.',
              ]},
            ],
            fields: [
              ['Example', 'This Help\'s own program is `care: strict`, with your note that its writer is not to be stepped down; the allocator has sent it no line.'],
              ['Stands', 'Until you change it.'],
            ],
            fine: [
              '- No code applies care: the store holds it and the cockpit prints it, the allocator applies it.',
              '- Code: `alloc_queue.care` in `engine.sqlite3` (`Room.allocator_queue`); the rule: job page §P3.',
            ],
          },
          {
            id: 'al-hold', cat: 'al-once', name: 'Hold',
            in: 'Your hold on one program, with why and what ends it.',
            lives: 'Never started or resumed by the allocator, and sent no line; mentioned to the Manager when room would go unused. Its recorded release names the intended end condition; the actual hold state says whether it ended.',
            back: '**You** choose its reason and release; the typed store records each release or explicit lift.',
            brief: [
              {title: 'What releases it', lines: [
                '- Choose an explicit release: `resume`, `dan`, `sealed [ap:X]` or `at ‹UTC time›`. The CLI stores `dan` as a manual hold; a sealed release must name its actual blocker program or programs.',
                '- `Allocator.release_on_resume` provides the transactional release act for resume holds. The current launch and steer paths do not call it, so automatic release on a launch or steer is not established. Do not assume a handoff, follow-up or reopen lifted a hold; read its actual state.',
                '- The attested `job:oc-allocator-loop` keep pass releases due timed holds through `reconcile_step`. `on_program_sealed` removes a sealed program\'s queue entry and releases sealed holds whose recorded blockers are all sealed inside the seal transaction.',
              ]},
              {title: 'Who lifts it', lines: [
                'Read `oc.sh allocator_queue show "[ap:PROG]"` for the recorded hold. An authorized explicit lift is `oc.sh allocator_queue lift "[ap:PROG]" --why-file F`; supply the real reason. A missing release fact is not evidence that the hold ended.',
              ]},
              {title: 'Off the queue instead', lines: [
                '`unlined: true` marks a program that runs on your terms: the allocator does not govern it and sends it no line. It is neither a hold nor a release, so nothing lifts it.',
              ]},
            ],
            runLabel: 'Set, inspect or lift a hold',
            run: [
              'oc.sh allocator_queue hold "[ap:PROG]" --why-file F --release RELEASE',
              'oc.sh allocator_queue show "[ap:PROG]"',
              'oc.sh allocator_queue lift "[ap:PROG]" --why-file F',
            ],
            fields: [
              ['A long park', 'A hold whose reason says so.'],
              ['Required inputs', 'Choose RELEASE from the forms above and put the actual reason in F. Create the queue entry with explicit class and care first if it is absent.'],
              ['Stands', 'Until its release is met, or you lift it.'],
            ],
            fine: [
              '- To change an existing hold\'s release, use `oc.sh allocator_queue set "[ap:PROG]" --release RELEASE`; it requires an active hold.',
              '- Code: `alloc_holds` and `alloc_hold_blockers` in `engine.sqlite3`, read by `Room.allocator_holds`. `scripts/oc_allocator_queue.py` commits through `Allocator.apply_queue_edit`, then publishes the display mirror.',
            ],
          },
          {
            id: 'al-note', cat: 'al-once', name: 'Note',
            in: 'One line of nuance, in your words.',
            lives: 'What a field would get wrong: *"Speed. Everything else is blocked on this"* allows faster seats when ChatGPT is cold; *"it\'s got to be done perfectly"* keeps its auditor seats from stepping down.',
            back: '**You** supply the words; the Manager records the typed note and the allocator reads the actual stored words.',
            runLabel: 'Historical note example · not an executable seat policy',
            run: [
              '  - program: "[ap:E74ZGR]"',
              '    words: allocator Help',
              '    class: important',
              '    care: strict',
              '    note: "… Its writer is Opus 5.5 max by Dan\'s name: don\'t step it down. Dan: \'I\'m waiting for it to be done.\'"',
            ],
            fields: [
              ['What the allocator did with it', 'Sent no line: *"no line: Dan\'s note bars steps"* (wake of 20:19 UTC, 18 November, [ap:MYTJDR]).'],
              ['Stands', 'Until you change it.'],
            ],
            fine: [
              '- `oc_posture.build_posture` includes the stored note in JSON; its current text renderer does not print the note or turn it into a seat rule. The allocator can read `Room.allocator_queue` or the JSON fact. Default text visibility and automatic note interpretation are not established by this historical example.',
            ],
          },
          {
            id: 'al-spike', cat: 'al-once', name: 'A heavy day ahead', toc: 'Planned spike', tag: 'a planned spike, `spikes:`',
            in: 'You plan heavy use: hold room back for it.',
            lives: 'A typed planned-spike record carries its programs, families, start, pace and release time. Current posture prints that record; it does not compute a lowered line or recognize its start from spend.',
            back: '**Allocator acts** store the spike; the keep job advances its schedule. Automatic pace adjustment remains unresolved.',
            brief: [
              {title: 'What it does', lines: [
                'The policy intent is to reserve room by multiplying covered window lines by `pace`, excluding windows that reset before the spike and preserving the critical-program rule. Current posture performs none of that arithmetic or band adjustment. The stored plan and the allocator\'s explicit judgment are different facts.',
              ]},
              {title: 'How it ends', lines: [
                '`Allocator.reconcile_step` advances non-cancelled pending spikes to late at `starts_at`, or to expired at `release_by`. It reads no spend and records no spend-triggered start. The intended restoration when named work begins remains unresolved; do not infer it from a clock transition or a note.',
              ]},
            ],
            runLabel: 'The historical plan notation · not a current write command',
            run: [
              'spikes:',
              '  - for: [unified archiving, conversation view, daemon fixes]',
              '    from: 2026-11-19 14:00 UTC',
              '    pace: 0.3                 # today\'s pace as a share of normal: "a third of one seventh"',
              '    release_by: 2026-11-20 14:00 UTC',
              '    why: "two or three big programs fire up in a day or two"',
            ],
            fields: [
              ['In code', '`Allocator.reconcile_step` owns pending/late/expired schedule transitions. `oc_posture.build_posture` and `render` report the stored state, pace and targets without applying the pace.'],
              ['The fit check', 'When a spike appears, the allocator prices its programs at their last active day and tells the Manager, in the same wake, whether it fits before the next reset, and if not, the ways out. Its judgment, not code.'],
              ['Stands', 'Read the actual stored state and release time. A historical formula or sample does not prove a start, expiry act or restored line.'],
            ],
            fine: [
              '- The historical policy selects covered families and uses the lowest pace for overlapping spikes; automatic implementation of those adjustments remains unresolved.',
              '- Create or change the actual typed record through the authorized `allocator_queue spike` command family with its required inputs, not by editing a display mirror.',
              '- Source: `scripts/engine/alloc/store.py` (`reconcile_step`) and `scripts/oc_posture.py` (`build_posture`, `render`).',
            ],
          },
          {group: 'On the seat ladders', sub: 'the seats you allow, per role', cat: 'al-format'},
          {
            id: 'al-ladders', cat: 'al-format', name: 'Your seat ladders', toc: 'Seat ladders',
            in: 'For each kind of role, the models you allow, best first.',
            lives: 'The ladder walk uses three tiers: `preferred`, `acceptable`, `last_resort`. An explicit model request or an admitted explicit agent can return without ladder membership. The allocator\'s policy still requires its proposed cast to stay on your authorized ladders and obey your rules.',
            back: '**You** choose the seats; authorized acts commit them; the allocator and starts read Room.',
            brief: [
              {title: 'What it is for', lines: [
                'Moving down when hot and up when room would expire is the allocator\'s policy, not an automatic response from the chooser: `choose_seat` does not rank by band. An admitted explicit request can return separately from the ladder walk, so rung membership is not a universal launch predicate. Complete automatic policy integration remains unresolved.',
              ]},
              {title: 'The rules, never traded', lines: [
                'No model made in China in a restricted/company-facing program (example: `rule:no_chinese`); deciding roles on Claude unless the ladder lists another model; maker and adjudicator from different families; Grok never above GLM for implementers; OpenRouter only for the named cash seats.',
              ]},
            ],
            runLabel: 'Historical ladder notation · not a current cast or write command',
            run: [
              'seat_ladders:              # schema seat-ladders/1',
              '  conductor:',
              '    preferred:   [kimi31-max]',
              '    acceptable:  [opus55-xhigh, sol61-xhigh, sol61-fast-xhigh]',
              '    last_resort: [grok47]',
              'roles:                     # which role uses which ladder',
              '  quick worker: implementers',
              '  RECON: spec_authors',
              '  adjudicator: deciding',
            ],
            fields: [
              ['Which role uses which ladder', 'The typed ladder\'s recorded roles. `choose_seat` resolves an explicit ladder or the program-scoped role ladder before its global ladder.'],
              ['Read by', '`Room.allocator_ladders`; `choose_seat` walks the declared tiers. The Workflowy page is a one-way mirror, not a cached-copy fallback.'],
              ['Stands', 'Until an authorized act changes the committed ladder.'],
            ],
            fine: [
              '- A displayed `pools:` block is not a current budget writer. `oc_posture.build_posture` reports evidence without subtracting a Claude reserve or allocating an OpenRouter daily budget.',
              '- The page still opens with *Manager placeholders for Dan to correct*.',
              '- Code: `scripts/oc_seat_posture.py` (`read_ladders`, `choose_seat`), `Room.allocator_ladders` and the typed `Allocator` ladder writers.',
            ],
          },
          {group: 'To the allocator itself', sub: 'rulings, and checking it is on duty', cat: 'al-command'},
          {
            id: 'al-ruling', cat: 'al-once', name: 'A ruling', tag: '*go live*, *freeze*, a hold, a pin',
            in: 'Your word to the allocator itself.',
            lives: 'The Manager relays it as a message: `oc.sh steer --sid ‹allocator id› --rules --file F`. The allocator writes it at the top of its page and obeys it until you lift it.',
            back: '**You**, through the Manager.',
            brief: [
              {title: 'Freeze: back to a dry run', lines: [
                'In a dry run the allocator reads, decides and records exactly as live, but writes each line and login switch it *would* make into its wake record and sends none; the Manager still gets its notices, and switches logins again itself. It ran dry until 18 November, about 14:40 UTC, when it went live on the Manager\'s ruling under your delegation ("Let\'s bring it live").',
              ]},
            ],
            run: ['oc.sh steer --sid ‹allocator id› --rules --file ruling.md'],
            fields: [
              ['Stands', 'Until you lift it.'],
            ],
            fine: [
              '- Your own word to a program\'s Conductor outranks any line on what it names; the Conductor tells the Manager, so the allocator can match it.',
              '- Code: `scripts/oc_steer.py`. The allocator\'s side: job page, *Your authority and your limits*.',
            ],
          },
          {
            id: 'al-duty', cat: 'al-command', name: 'Is it on duty?', cmd: 'oc.sh standing holder allocator',
            in: 'Who holds the allocator seat, and what does Room know about that session?',
            lives: '`held` or `no_holder`, with the holder\'s recorded engine, process observation, check-in deadline and stand-down facts. An unreadable process remains `not known`.',
            back: '**Code** reads Room; **the Manager** manages the standing seat.',
            run: [
              'oc.sh standing holder allocator',
              'oc.sh standing holder allocator --json',
            ],
            fields: [
              ['Holder', '`Room.seat("role:allocator")` and the exact holder\'s `Room.session` supply identity and live process facts. A held seat alone is not proof of completed work.'],
              ['Deadline', 'The holder\'s recorded deadline and whether it passed. No wake interval or liveness is inferred from a local status file.'],
              ['Stand-down', 'The active stand-down is scoped to the latest seat number. It is distinct from an absent holder.'],
              ['Change the holder', '`oc.sh standing hand-over allocator` starts and seats a successor through the configured ladder. `--to SESSION` adopts the actual existing session; `--carry F` supplies a carry note.'],
              ['Stand down', '`oc.sh standing stop allocator` requests the holder\'s close and records stand-down. It is not merely a note.'],
            ],
            fine: [
              '- Recovery belongs to the attested `job:oc-standing-recover`, not a command for the Manager or allocator to run by hand.',
              '- Declaration: `config/standing_roles.toml`. Reader and acts: `scripts/oc_standing.py`; authority: Room and core standing-seat records.',
            ],
          },
          {group: 'What the Manager does', sub: 'between you and the allocator', cat: 'al-once'},
          {list: [
            ['Writes your words', 'through `oc.sh allocator_queue set "[ap:PROG]" --note-file F` for an existing entry. For a new entry, use `add` with the actual `--class CLASS --care CARE --note-file F`. The display page is a one-way mirror of the committed rows.'],
            ['Relays your rulings', 'to the allocator as a message: go live, freeze, a hold, a pin.'],
            ['Checks the holder', 'reads `oc.sh standing holder allocator` at session start and check-in, then uses the recorded holder, process, deadline and stand-down facts rather than guessing a restart from an old heartbeat.'],
            ['Answers its notices', 'fixes the status page when it has drifted, weighs a suggested start, and brings you what needs you.'],
            ['No longer switches logins', 'one decider per budget: while the allocator covers, login selection is the allocator\'s. The Manager switches only on your direct word, and writes it on the status page so the allocator matches it. A Manager\'s own same-model fork keeps the Manager\'s login while it has room: the fork following the Manager, not a switch.'],
            ['Still its alone', 'a GPT turn stuck in backoff, any restart, a banked reset (your click), every launch and seal, and every question to you.'],
          ]},
        ],
      },
      {
        id: 'al-reading',
        title: 'The reading',
        sub: 'current facts, policy arithmetic and explicit gaps',
        lead: [
          '**The current reading reports evidence, not allocation arithmetic.** `oc.sh posture` returns provider windows and balances, selected logins, recorded USD and calls by family and Room session roles, typed queue/hold/spike records, and current Room program facts.',
          '- **Policy concepts below:** line, burn, ratio, band, refill, reserve and login rescue define the intended allocation calculation. They are not computed by the current posture reader. Their automatic production remains unresolved; no automatic burn or band is supplied by a renamed field.',
          '- **A separate current display:** `oc.sh usage_db pace --aim 95 --json` calls `display_pace` on each window\'s latest stored provider reading. It reports remaining percent divided by hours to reset; without `--aim`, the target is 100%. Missing used percent or reset stays not known. It supplies neither a burn history nor family banding.',
          '- **A point** is one percent of one login\'s window. Claude\'s three logins make 300 points a week; Kimi\'s one login, 100 a month.',
        ],
        cards: [
          {cat: 'al-ask', title: 'The policy formula', lines: [
            '`ratio = six-hour burn ÷ line`, each summed over the logins of one window. **cold** under 0.7 · **on line** 0.7 to 1.3 · **hot** over 1.3 · **wall** when every login of the window is at 92% or more. These are policy definitions, not current posture output.',
          ]},
          {cat: 'al-correct', title: 'Claude, the one exception', lines: [
            'The allocation policy reserves 10 Claude points a day for your own lane and compares only the programs\' share with the remainder. The current reader reports outside-program spend but does not subtract that reserve or compute the share-adjusted ratio.',
          ]},
        ],
        items: [
          {group: 'Per login, per window', sub: 'one row for each window of each login', cat: 'al-ask'},
          {
            id: 'al-line', cat: 'al-ask', name: 'Line', tag: 'the steady pace',
            in: 'The steady pace that would use 95% of a login\'s window exactly by its reset.',
            lives: '`max(95 − used, 0) ÷ hours left`, in points an hour. A weekly or monthly login within 3 hours of its reset: `95 ÷ (hours left + period)`.',
            back: '**Policy definition**; current display-only pace is a separate reader.',
            brief: [
              {title: 'Why 95%', lines: [
                'Your aim: land every login near full at its reset, without hitting the limit. A login already at or past 95% adds nothing.',
              ]},
              {title: 'Why a login near its reset counts as refilled', lines: [
                'In its last hours a weekly or monthly login would show an enormous line: its last points spread over its last hours. Counted as already refilled (95 points over the hours left plus a whole new period), that near-expiry room is not mistaken for room to burn.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'line = max(95 − used, 0) ÷ hours_left           # points an hour',
              'hours_left = (resets_at − now) ÷ 3600',
              '# a weekly or monthly login with under 3 hours left counts as refilled:',
              'line = 95 ÷ (hours_left + period)               # period: 168 h a week, 720 h a month',
              '# Claude work, 18 November 20:23: (95 − 44) ÷ 115.609 h = 0.441 an hour',
            ],
            fields: [
              ['Used', 'The actual provider-reported percent and status. A failed current observation is not replaced with a token-derived percent in posture.'],
              ['Several logins', 'A window\'s line is the **sum** of its logins\' lines: {{al-windows/al-w-logins|several logins, one window}}.'],
              ['A planned spike', 'Its intended policy multiplies a covered line by `pace`. Posture reports the stored spike; it supplies no LOWERED column or automatic line adjustment.'],
            ],
            fine: [
              '- The policy refill rule concerns windows longer than a day with under 3 hours left, not a five-hour window. Current `display_pace` does not synthesize a refill or a future reset.',
              '- Current reader: `usage_db_quota.display_pace`; `oc_posture.build_posture` does not calculate this policy line.',
            ],
          },
          {
            id: 'al-burn', cat: 'al-ask', name: 'Burn', tag: 'what the meter really moved',
            in: 'How fast the meter really moved, in points an hour, over the last hour and the last six.',
            lives: '`(used now − used then) ÷ hours between`, from the last reading at or before 1 or 6 hours ago, **inside the current period only**.',
            back: '**Policy definition**; automatic burn-history production remains unresolved.',
            brief: [
              {title: 'Never across a reset', lines: [
                'A window\'s readings are cut into periods wherever the percent falls, a reset time passes, or the reset time jumps by more than 6 hours (a banked reset). The starting reading is taken only inside the current period, so right after a reset the six-hour burn is measured over the shorter time since it. Kimi\'s five-hour window, reset at 17:58, had its six-hour burn measured over 2.3 hours at 20:23.',
              ]},
              {title: 'Why six hours decide', lines: [
                'The policy uses six hours for a band and one hour for a possible runaway. Current posture prints neither burn and `display_pace` reads only the latest window value; a six-hour spend total is not a meter burn.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'burn_h6 = (pct_newest − pct_baseline) ÷ hours_between     # points an hour, for every meter',
              '# baseline: the last reading at or before now − 6 h inside this period; else the period\'s first reading',
              '# Claude work: 39.0% at 14:21:04, 44.0% at 20:20:00 → 5.0 ÷ 5.982 h = 0.836 an hour',
            ],
            fields: [
              ['Units', 'Percent points of that login\'s meter, an hour, whatever the meter counts in.'],
              ['Several logins', 'The burns of the logins of one window kind are added.'],
              ['Measured over', '`span_h6`: the hours the six-hour burn really covers, shorter after a reset.'],
            ],
            fine: [
              '- A credit or dollar allowance and a percent window have different units. Use the provider\'s actual unit, limit and observation rather than treating recorded API dollars as percent points.',
              '- Current `usage_db_quota.display_pace` supplies latest-window pace only. Reset-segmented burn, its baseline and its coverage span are not current posture fields; the feature remains unresolved.',
            ],
          },
          {group: 'Per subscription', sub: 'logins added, windows compared', cat: 'al-ask'},
          {
            id: 'al-band', cat: 'al-ask', name: 'Ratio and band', tag: 'cold · on line · hot',
            in: 'Is this window running ahead of its pace, or behind it? One word.',
            lives: '`ratio = Σ burn_h6 ÷ Σ line`. **cold** under 0.7 · **on line** 0.7 to 1.3 · **hot** over 1.3 · **wall**: next entry.',
            back: '**Policy definition**, not an emitted posture band.',
            brief: [
              {title: 'What each word means for you', lines: [
                '- **cold**: well under pace; room will go unused at the reset. The allocator may step programs up.',
                '- **on line**: within 30% of pace either way. Nothing is sent.',
                '- **hot**: over 1.3 times the pace; kept up, it reaches 95% before its reset. The allocator steps the lowest program down.',
                '- **wall**: no login left with room: {{al-reading/al-wall|Wall}}.',
              ]},
              {title: 'Only six hours set it', lines: [
                'The policy distinguishes the six-hour decision from one busy hour. In the historical 18 November example, ChatGPT\'s one-hour ratio was 3.24 and its six-hour ratio 0.83. Current posture emits neither ratio.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'ratio = Σ burn_h6 ÷ Σ line                     # over the logins of one window kind',
              'band  = cold if ratio < 0.7 · on line if ratio ≤ 1.3 · hot otherwise',
              '# no ratio (no line left after Claude\'s lane) while programs still burn → hot',
            ],
            fields: [
              ['Policy thresholds', 'Cold below 0.7; hot above 1.3. They are not current posture constants or computed fields.'],
              ['A stale meter', 'Use its actual status, source and observation time. Missing or unreadable evidence is unknown, never room. {{al-reading/al-stale|Stale meters}}'],
            ],
            fine: [
              '- Current `oc_posture.build_posture` and `render` report facts without ratio or band calculation.',
            ],
          },
          {
            id: 'al-wall', cat: 'al-ask', name: 'Wall',
            in: 'A window with no login left to move to.',
            lives: 'Every login of the window at 92% or more (95 − 3), or at 100%. Tested before the ratio.',
            back: '**Policy definition**; no automatic wall classification in posture.',
            brief: [
              {title: 'Why every login', lines: [
                'One spent login beside one with room is not a wall: new work moves to the login with room. Only when every login of that window is within 3 points of 95% is it a wall, and then the allocator closes that subscription to programs (`closed:` in a line).',
              ]},
            ],
            runLabel: 'Exactly',
            run: ['wall = every login\'s used ≥ 95 − 3, or ≥ 100    # WALL_MARGIN = 3.0; per window kind'],
            fields: [
              ['Seen so far', 'No wall since the allocator went live.'],
            ],
            fine: [
              '- A provider limit, a policy wall and a start-admission refusal are different facts. Use each actual owner; no absent wall field means room.',
              '- Current posture retains provider windows and status but does not classify their wall.',
            ],
          },
          {
            id: 'al-decided', cat: 'al-ask', name: 'Decided by',
            in: 'A subscription with several windows reads as its worst one, and names it.',
            lives: 'The worst band wins (cold < on line < hot < wall). A tie goes to the primary window: weekly for Claude, ChatGPT, Grok, GLM and Open Design; monthly for Kimi, Ollama, Go and Command Code.',
            back: '**Policy aggregation**, not a current decided-by field.',
            brief: [
              {title: 'Example', lines: [
                'Kimi at 20:23 on 18 November: its five-hour window cold (0.14), its month hot (1.58), and its monthly code quota hot (1.58). The worst band is hot; two windows tie; the primary, monthly, is named: *kimi hot (decided by monthly)*.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'family band = the worst window band               # cold < on line < hot < wall',
              '# a tie goes to the primary window, then to the first by name: 5h, monthly, monthly:code, weekly',
              'primary_window (config/allocator-providers.json): claude, chatgpt, grok, glm, opendesign → weekly · kimi, ollama, go, cmdcode → monthly · neon → 5h',
            ],
            fine: [
              '- A configured primary window is policy data, not proof that the current reader compares window bands. `oc_posture.build_posture` emits no decided-by result.',
            ],
          },
          {
            id: 'al-claude', cat: 'al-correct', name: 'Claude: your lane', tag: 'the buffer and the programs\' share',
            in: 'Your own Claude use is kept out: Claude is judged on its programs only, against its line less 10 points a day.',
            lives: '`ratio = (burn_h6 × programs\' share) ÷ (line − 10 ÷ 24)`. The share: programs\' Claude API dollars ÷ all Claude API dollars, last six hours.',
            back: '**Policy calculation**, not a current reserve or burn writer.',
            brief: [
              {title: 'Why', lines: [
                'The policy separates your own use from governed program work. In the 18 November example the allocator\'s wakes were recorded as a Manager job, about 1.3 points a day; that historical attribution is not the current holder\'s identity. The intended reserve is 10 points a day (0.4167 an hour), with only the programs\' share of measured burn compared against the remainder. Current posture reports recorded lanes and spend but does not produce this reserve calculation.',
              ]},
              {title: 'How the programs\' part is measured', lines: [
                'A meter cannot tell who spent it, so the code shares the burn out by API dollars: of every Claude call in the last six hours, priced at list rates, the part that belongs to a program. The rest is your Managers, Manager jobs (the allocator itself among them) and forks. At 20:23 on 18 November: $70.28 of $124.57, a share of 0.564.',
              ]},
              {title: 'What it changes', lines: [
                'That evening Claude read **on line** (0.96). Without the share the same meters would have read **hot** (1.70): most of the burn was your own lane.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'programs_burn_h6  = burn_h6 × share_h6          # share = programs\' Claude $ ÷ all Claude $, last 6 h',
              'line_after_buffer = line − 10 ÷ 24              # 10 points a day = 0.4167 an hour',
              'ratio             = programs_burn_h6 ÷ line_after_buffer',
            ],
            fields: [
              ['Current output', 'Recorded program and outside-program USD/call totals, not LINE, a reserve subtraction or a share-adjusted band.'],
              ['The policy reserve', '10 points a day is a policy value; it is not subtracted by `oc_posture.build_posture`. A displayed ladder budget does not write it.'],
              ['The calculation gap', 'Automatic reset-segmented burn, program share and reserve-adjusted ratio remain unresolved. Recorded API dollars alone do not supply a missing quota observation.'],
            ],
            fine: [
              '- A call belongs to a program when its session is stamped with one, or names a program root. Otherwise it falls in a lane by its root: `manager:` → Managers, `job:manager-label:` → Manager jobs, `job:manager:` → forks, else other.',
              '- A quick program is a program here, listed on the status page or not: its Claude spend counts in the programs\' share.',
              '- Calls are loaded every 15 minutes, so the share can lag the meter by up to 15 minutes.',
              '- Current source: `oc_posture.aggregate_spend`, `outside_lane` and `build_posture`. They report recorded spend and lanes without the policy ratio.',
            ],
          },
          {
            id: 'al-peak', cat: 'al-ask', name: 'Peak hours',
            in: 'Hours when a provider counts every call double.',
            lives: 'The allocation policy describes a one-band peak adjustment. Current posture does not calculate it. Provider price clocks and actual pool observations remain separate evidence; a clock is not a current band or admission decision.',
            back: '**Provider price evidence and allocator policy**; posture computes no peak band bump.',
            brief: [
              {title: 'DeepSeek in its peak', lines: [
                'Follow the actual permitted pool and the program\'s current seat rules. A historical estimate or peak label is not a fresh pool observation, and posture supplies no band bump to decide a start.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'in peak: cold → on line, on line → hot; hot and wall stay',
              'z.ai: weekdays 14:00–18:00 Asia/Singapore (06:00–10:00 UTC), ×2',
              'Go:   weekdays 01:00–04:00 and 06:00–10:00 UTC, ×2       (on its estimated band)',
            ],
            fine: [
              '- Ollama, Command Code and Open Design have no peak clock.',
              '- Provider peak clocks are separate price evidence. The current posture reader does not bump a band; do not infer current admission from a peak label.',
            ],
          },
          {
            id: 'al-stale', cat: 'al-ask', name: 'Stale meters',
            in: 'A meter that could not be read recently.',
            lives: 'The allocator\'s rule treats an observation older than its permitted age, failed or unreadable, as unknown, never room. Read the actual status, source and observation time; posture does not manufacture a band.',
            back: '**Provider owners** report observations; **the allocator** judges their fitness.',
            brief: [
              {title: 'Read the actual owner', lines: [
                '`oc.sh usage` reads the owning provider directly; there is no background meter wake or universal credential recovery promise. A failed read remains an explicit failure, not a pending repair job.',
              ]},
              {title: 'If it does not', lines: [
                'For a deliberate Grok renewal, the current provider-specific form is `oc.sh usage --provider grok --renew`. It is not a renewal command for other providers; a missing credential or unsupported recovery stays unresolved.',
              ]},
            ],
            fields: [
              ['Seen live', '18 November: Grok\'s meter stale for 181 minutes at 19:26 UTC, read as unknown; current again by 20:18 ([ap:AIKX9G], [ap:MYTJDR]).'],
              ['DeepSeek pools', 'Start choice uses the pool owner\'s fresh observation where required. An old ledger estimate is not a substitute for that observation or proof of available capacity.'],
            ],
            fine: [
              '- Current source: `oc_posture.read_provider_meters` preserves each adapter\'s status, source, observation time and error. It starts no meter-healing worker.',
              '- Automatic credential recovery and any absent provider observation remain explicit feature gaps; no compatibility route or inferred zero is authorized.',
            ],
          },
          {group: 'Who spent it, and which login', cat: 'al-ask'},
          {
            id: 'al-spend', cat: 'al-ask', name: 'Who spent it',
            in: 'Each program\'s spend in the last six hours, by subscription and by role.',
            lives: 'Recorded six-hour USD and call counts by program, family and actual Room role. A missing role is not recorded; no title-based group or landed classification is inferred.',
            back: '**Code**; the allocator reads it to choose whom to step.',
            brief: [
              {title: 'Why it matters', lines: [
                'The step rule moves *the role drawing most*. A group marked *landed* has finished: a subscription read hot over six hours whose largest share has landed, with its one-hour ratio under 1.3, is not stepped for that share (the allocator\'s rule).',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'points moved    = Σ over the primary-window logins of burn_h6 × span_h6',
              'points a dollar = points moved ÷ the subscription\'s API dollars, last 6 h',
              'program points  = the program\'s API dollars × points a dollar',
              '# Claude, 20:23: 0.836 × 6.0 = 5.0 points ÷ $124.57 = 0.040 a dollar; Conversation view $32.76 → 1.3 points',
            ],
            fields: [
              ['Roles', 'The actual Room session role, or not recorded. Authors, auditors and doing-seat policy groups are not reconstructed from row codes, agent names or titles.'],
              ['Outside programs', 'Managers, Manager jobs, forks and other, per subscription.'],
            ],
            fine: [
              '- API dollars at list prices only share the meter out between programs; the meter is the measure.',
              '- Code: `oc_posture.read_spend` and `aggregate_spend`. The point-sharing formula above is policy arithmetic, not current output.',
            ],
          },
          {
            id: 'al-proposal', cat: 'al-ask', name: 'The login proposal',
            in: 'Which login should take new work: a policy decision.',
            lives: 'Current posture reports selected logins and no login proposal. Stay, switch and rescue are allocator judgments under the actual job rules; missing burn or expiry evidence cannot be inferred.',
            back: '**The allocator** decides; automatic proposal production remains unresolved.',
            brief: [
              {title: 'Claude: three logins', lines: [
                'The current job policy switches at 92% of the weekly window, or before it would cross that line by the next wake; the next login must be under 90%, soonest reset first. The earlier threshold leaves room for already running sessions. Rescue is a policy choice for at least 15 points expiring within 36 hours, not an emitted proposal.',
              ]},
              {title: 'ChatGPT: two accounts', lines: [
                'Switch when the selected one crosses now, if the other has at least 10 points. Rescue when the other resets within 24 hours and would lose 20 points or more; a week not yet started (0%, no burn) never counts as expiring. Else stay, naming when it will cross.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'policy crossing time = (chosen switch percent − used) ÷ measured burn',
              '# use the actual account policy: Claude weekly 92%; ChatGPT 95%',
              'room lost   = max(0, (95 − used) − burn_h6 × hours_left)       # if new work stays off it',
            ],
            fields: [
              ['Which login is selected', '`read_selected_logins` reads Claude through `Room.login_selection` and ChatGPT through the live active selection. It does not infer selection from the newest billed call.'],
              ['What the allocator adds', 'Memory: a switch it did not make stands for six hours unless a wall forces otherwise; a rescue at most once per reset. {{al-decides/al-logins|Logins}}'],
            ],
            fine: [
              '- Source: `oc_posture.read_selected_logins`; it is a selected-state reader, not a switch or rescue calculator.',
            ],
          },
          {group: 'The command', cat: 'al-command'},
          {
            id: 'al-posture', cat: 'al-command', name: 'oc.sh posture', cmd: 'oc.sh posture',
            in: 'The whole reading, in one table.',
            lives: 'Read-only facts. `--json` uses schema `oc-posture/1`; `--at TIME` selects recorded calls before a past moment, not a reconstruction of all past state.',
            back: '**Code**: the allocator runs it first at every wake; launching forks and quick launches too; you may.',
            run: [
              'oc.sh posture                                    # the table',
              'oc.sh posture --json                             # the same, for a script',
              'oc.sh posture --at 2026-11-18T20:23:28Z          # recorded calls in the six-hour window before that moment',
              'oc.sh usage_db pace --aim 95 --json              # separate display-only latest-window pace',
            ],
            fields: [
              ['Reads', 'Current Room programs, queue, holds, spikes and roles; read-only recorded usage spend; live provider observations and selected logins outside replay. It does not read mirror YAML or call view to infer governance.'],
              ['Prints', 'Provider windows, balances and errors; selected logins; stored spikes; program rank, class/care, lifecycle, shows, pause and holds; recorded USD/calls by family and Room role; outside-program spend; stored contradictions and warnings.'],
              ['Missing policy', 'A program without a queue entry has class, care and unlined not recorded. No governance classification or default policy is synthesized from activity.'],
              ['Options', '`--json`, `--all`, `--at TIME`, `--db FILE`, `--queue-file FILE`, `--no-queue`. The reader reports facts, not band or login decisions.'],
            ],
            fine: [
              '- Replay returns no provider meters and selected logins not known. It selects recorded calls in the requested six-hour interval; current Room program and queue facts remain current, not historical snapshots.',
              '- Stored calls may have arrived after the requested moment. Replay does not restore old burns, bands, login proposals, governance or release decisions.',
              '- Code: `scripts/oc_posture.py` (`build_posture`, `main`).',
            ],
          },
        ],
      },
      {
        id: 'al-windows',
        title: 'Your windows question',
        sub: 'several windows, several logins, several plans: literally',
        lead: [
          '*"How does it work when you have a five-hour window, a one-week window, a one-month window, when you have multiple subscriptions that each have their one-week and one-month window … and GLM drains out of the same subscriptions?"*',
          '**Keep the window evidence separate from the intended policy.** `oc.sh posture` reads provider windows, selected logins and recorded spend. Its `read_provider_meters` preserves the adapter\'s window and balance facts; it does not combine them into burns, ratios or bands.',
          '- **The policy concepts remain:** measure each login and window separately, sum comparable window lines and burns across logins, then choose the worst window, with the primary window breaking a tie. Current posture does not implement that automatic window aggregation or reset-segmented burn.',
          '- **Recorded spend follows the call\'s provider route**, not the model\'s maker. A dollar total is not a measured change in the plan\'s quota.',
          '- **The examples below are historical, not current output.** Missing calculation and selection remain unresolved features; a formula is not another state reader.',
        ],
        cards: [
          {cat: 'al-ask', title: 'What the current pace display can show', lines: [
            '`oc.sh usage_db pace --aim 95` uses `display_pace`: latest stored percent and reset for each provider, account and window, with display-only room per hour to that explicit aim. Missing percent or reset is not known. It does not compute reset-segmented burn, a family band or a directive.',
          ]},
          {cat: 'al-correct', title: 'What it does not do', lines: [
            'Do not project one window onto another or turn a call estimate into a provider meter. An adapter\'s reported windows, balances, status and notes are evidence; automatic burns, refill recognition, bands and login selection from them remain unresolved.',
          ]},
        ],
        items: [
          {group: 'Your cases, one by one', cat: 'al-ask'},
          {
            id: 'al-w-logins', cat: 'al-ask', name: 'Several logins, one window kind', toc: 'Several logins',
            in: 'Three Claude logins, each with its own weekly reset.',
            lives: 'The policy would sum comparable lines and burns across logins, not select the best login. Current posture reports the provider evidence and selected login; it does not compute that sum, a refill or a wall.',
            back: '**Provider and Room facts** are read; automatic aggregation remains unresolved.',
            brief: [
              {title: 'What that means', lines: [
                'The historical policy example targets each login at 95% by its own reset. Its near-reset refill and room-based switch are intended calculations, not current output or proof that a switch occurred.',
              ]},
            ],
            runLabel: 'Historical arithmetic · 18 November, 20:23 UTC · not current output',
            run: [
              'personal  (95 − 58) ÷  96.609 h = 0.383',
              'third     (95 − 88) ÷  82.609 h = 0.085',
              'work      (95 − 44) ÷ 115.609 h = 0.441',
              'Claude weekly line = 0.383 + 0.085 + 0.441 = 0.909 an hour',
              'Claude weekly burn = 0.0 + 0.0 + 0.836 = 0.836 an hour',
            ],
            fields: [
              ['ChatGPT', 'The historical example likewise sums two accounts: 0.049 + 0.555 = 0.604. It is not a current account count or selection.'],
            ],
            fine: [
              '- Current source: `oc_posture.build_posture` and `render`; per-window display-only pace: `usage_db_quota.display_pace`.',
            ],
          },
          {
            id: 'al-w-windows', cat: 'al-ask', name: 'Several windows on one login', toc: 'Several windows',
            in: 'Kimi\'s five-hour and monthly windows; GLM\'s five-hour and weekly.',
            lives: 'The policy compares each window with its own line, then chooses the worst band with a primary-window tie break. Current posture does not compute those bands or that selection.',
            back: '**Provider windows** are read; automatic comparison remains unresolved.',
            runLabel: 'Historical Kimi example · 18 November, 20:23 UTC · not current output',
            run: [
              '5h            line 32.66   burn 4.54   ratio 0.14   cold',
              'monthly       line  0.16   burn 0.25   ratio 1.58   hot',
              'monthly:code  line  0.16   burn 0.25   ratio 1.58   hot     (Kimi reports its code quota apart)',
              '→ kimi hot (decided by monthly): the worst band; a tie; the primary window',
            ],
            fields: [
              ['GLM', 'The historical five-hour and weekly example used limits of 28,000 and 140,000 credits, scaled by 100 ÷ limit. Both were cold; the tie went to weekly. These are not current limits or output.'],
              ['A whole worked trace', '{{al-example|A worked example}}.'],
            ],
            fine: [
              '- Read the actual provider window identities and resets. A configured primary window does not establish an implemented band selector.',
            ],
          },
          {
            id: 'al-w-lengths', cat: 'al-ask', name: 'Windows of different lengths', toc: 'Different lengths',
            in: 'Five hours, a week, a month: how are they compared?',
            lives: 'The policy compares each burn only with its own window\'s line. Current posture does not compute those burns or comparisons; the separate pace display uses each window\'s own latest percent and reset.',
            back: '**Display-only pace** is available; automatic burn comparison remains unresolved.',
            brief: [
              {title: 'Historical Kimi arithmetic · not current output', lines: [
                'In the 18 November example, five-hour room was about 84 points over 2.6 hours: line 32.66, burn 4.54, cold. Monthly room was about 77 points over 484 hours: line 0.16, burn 0.25, hot. The projected 95% crossing in about 306 hours belongs to that historical example, not a current forecast.',
              ]},
            ],
          },
          {
            id: 'al-w-route', cat: 'al-ask', name: 'One model, several plans', toc: 'GLM on several plans',
            in: 'GLM sent through z.ai, through Go, through Command Code, through Ollama.',
            lives: 'Recorded dollars and calls are grouped by the recorded provider route: z.ai → GLM; Go → Go; Command Code → Command Code; Ollama → Ollama. That attribution is not a quota burn or a login-selection decision.',
            back: '**Code**.',
            brief: [
              {title: 'Why the route', lines: [
                '`oc_posture.aggregate_spend` groups recorded calls by provider family, program and Room session role. It does not infer which login spent quota from a model name or reconstruct an unrecorded route.',
              ]},
            ],
            runLabel: 'Exactly: a call\'s provider → the subscription it drains',
            run: [
              'anthropic → claude          openai → chatgpt          xai → grok',
              'kimi-code-plan-global → kimi                          zai-coding-plan → glm',
              'opencode-go → go            ollama-cloud → ollama     openrouter → openrouter',
              'commandcode → cmdcode       opendesign → opendesign',
            ],
            fine: [
              '- Code: `scripts/allocator_providers.py` (`call_families()`; meters by `meter_families()`), loaded from `config/allocator-providers.json`.',
            ],
          },
          {
            id: 'al-w-models', cat: 'al-ask', name: 'Several models on one plan', toc: 'Several models',
            in: 'DeepSeek, GLM and Kimi drawing on Go; GLM and DeepSeek on Ollama.',
            lives: 'Read the adapter\'s actual window scope and the recorded spend on that provider. Account-wide quota evidence and model-scoped limits are different facts. Current posture does not convert either into a combined burn, program share or band.',
            back: '**Provider and recorded-call evidence**; automatic allocation arithmetic remains unresolved.',
            fine: [
              '- A missing allowance or price is not zero capacity and is not permission to infer one. Keep any adapter estimate and its notes separate from a provider meter.',
              '- Current source: `oc_posture.read_provider_meters`, `aggregate_spend` and `build_posture`; provider declarations: `config/allocator-providers.json`.',
            ],
          },
          {
            id: 'al-w-deepseek', cat: 'al-ask', name: 'The DeepSeek plans', toc: 'DeepSeek plans',
            in: 'Provider windows and estimates must retain their actual source and scope.',
            lives: '`oc.sh posture` reads the registered provider adapters and preserves their windows, balances, status and notes. It supplies no automatic bands, estimate-based tie break or peak-band bump. Missing automatic calculations remain unresolved, not replaced by a private estimate.',
            back: '**Provider adapters** supply evidence; the historical estimate below is not current output.',
            brief: [
              {title: 'The historical estimate, exactly', lines: [
                'The historical estimate summed each model\'s dollars divided by its allowance, divided by the window share and capped at 100%. It counted our own calls at list prices only; other work on the account was not seen. These limits and shares are not current provider evidence.',
              ]},
              {title: 'Windows and balances are different', lines: [
                'Use the actual adapter reply for the plan\'s window identities, units and resets. A wallet balance is not expiring window room. The historical Open Design weekly-meter arrival at commit `d538f79a` does not prove a current band, limit or account selection.',
              ]},
            ],
            runLabel: 'Historical estimate and settings · not current output',
            run: [
              'window % = Σ_models (USD on the model ÷ its allowance in USD) ÷ window share × 100    (at most 100)',
              'Go Plus:      deepseek-v4.1-flash 200 · deepseek-v4-pro 60 · glm-5.3-flash 180 · glm-5.3 120 · kimi-k3.1-pro 60 …',
              '              window shares: five hours 0.2 · a week 0.5 · a month 1',
              'Command Code: deepseek flash 100 · flash-fast 60 · glm-5.3-flash 100 · ling-3.1-flash 100',
              'Open Design:  historical monthly estimate allowance deepseek-v4.1-flash 600; not a weekly provider meter',
              '# 18 November, 20:23 UTC: Go five hours 0.64% · week 22.2% · month 13.39%',
            ],
            fine: [
              '- Read actual observed timestamps, status and notes. Current posture does not provide the old 15-minute staleness rule or 45-minute automatic load wake.',
              '- `display_pace` reports pace not known when the latest stored percent or reset is absent. It does not synthesize a first-use reset, refill or burn series.',
              '- Historical band implementations at commits `776b38dc` and `d538f79a` are not current runtime witnesses. Current source: `oc_posture.read_provider_meters`, `build_posture` and `render`.',
            ],
          },
          {
            id: 'al-w-not', cat: 'al-correct', name: 'What it does not handle', toc: 'Not handled',
            in: 'The cases the reading leaves out.',
            lives: 'Current posture does not compute window burns, aggregation, refill, bands, reserve/share adjustments or login proposals. Do not infer absent provider windows or treat a supplemental model cap or banked reset as account-wide room.',
            back: '**Unresolved calculations** stay distinct from adapter evidence and policy intent.',
            fine: [
              '- Every case, covered or not: {{al-covered|Covered and not covered}}.',
            ],
          },
        ],
      },
      {
        id: 'al-example',
        title: 'A worked example',
        sub: '18 November, 20:23 UTC: every number traced',
        lead: [
          '**A historical reading, followed number by number.** The retained 18 November 2026 table and trace below explain the policy arithmetic; they are not current output. Current posture reports provider evidence and recorded spend, without these band, burn or proposal fields. {{al-reading|The current reading and calculation gaps}}',
        ],
        cards: [
          {cat: 'al-ask', title: 'Claude: on line', lines: [
            'Three logins, one weekly window. Line 0.909 an hour; less your lane, 0.492. The programs\' part of the burn: 0.472. Ratio **0.96: on line**. Without your lane kept out it would have read 1.70: hot.',
          ]},
          {cat: 'al-correct', title: 'Kimi: hot, decided by monthly', lines: [
            'One login, three windows. The five-hour window cold (0.14); the month hot (1.58), and its code quota the same. The worst band wins, and the tie goes to the month.',
          ]},
        ],
        items: [
          {group: 'The historical reading, as printed', sub: 'Claude and Kimi rows; not current output', cat: 'al-command'},
          {code: [
            'Posture · 2026-11-18T20:22:49Z (live) · aim 95% · Claude buffer 10 points a day',
            'FAMILY / login       USED   RESETS (h left)       LINE  LOWERED  BURN 1h · 6h   RATIO 6h · 1h  BAND',
            'claude   weekly                                     0.9        —    1.0 · 0.8      1.0 · 0.5    on line (programs 0.5, line less buffer 0.5)',
            '  personal           58.0%  11-22 21:00 (96.6)     0.4        —    0.0 · 0.0',
            '  third              88.0%  11-22 06:59 (82.6)     0.1        —    0.0 · 0.0',
            '  work               44.0%  11-23 16:00 (115.6)    0.4        —    1.0 · 0.8    selected',
            '  → claude on line (decided by weekly)',
            'kimi     5h                                        32.5        —    6.1 · 4.5      0.1 · 0.2    cold',
            'kimi     monthly                                    0.2        —    0.4 · 0.3      1.6 · 2.3    hot',
            'kimi     monthly:code                               0.2        —    0.4 · 0.3      1.6 · 2.3    hot',
            '  → kimi hot (decided by monthly)',
            'Logins:  claude: on work · stay · work at 44.0%; at its 6 h burn it reaches 95% in 61.0 h; no other login has room expiring sooner',
          ]},
          {table: {
            columns: ['Column', 'What it is'],
            rows: [
              ['**USED**', 'The meter\'s percent used, per login.'],
              ['**RESETS (h left)**', 'When that window resets, and the hours until then.'],
              ['**LINE**', 'The steady pace to 95% by the reset, points an hour: per login, then summed for the window. Claude\'s is shown whole; its lane comes off in the band\'s note.'],
              ['**LOWERED**', 'The line as a planned spike lowers it; — when none is in force.'],
              ['**BURN 1h · 6h**', 'What the meter moved, points an hour, over the last hour and the last six.'],
              ['**RATIO 6h · 1h**', 'Burn ÷ line. Only the six-hour ratio sets the band.'],
              ['**BAND**', 'cold · on line · hot · wall; the arrow line gives the subscription\'s band and the window that decided it.'],
            ],
          }},
          {group: 'Claude, step by step', sub: 'three logins, one weekly window', cat: 'al-ask'},
          {table: {
            columns: ['Step', 'What the code does', 'The numbers'],
            rows: [
              ['**1 · The raw meter**', 'Reads each login\'s weekly rows in `quota_readings`.', '`work`: newest 44.0% at 20:20:00, resets 23 November 16:00. `personal` 58.0% and `third` 88.0% did not move in six hours.'],
              ['**2 · The six-hour burn**', 'From the last reading at or before 14:23:28, inside this period.', '`work`: 39.0% at 14:21:04 → (44.0 − 39.0) ÷ 5.982 h = **0.836** an hour. The others: 0.0. (One hour: 43.0% at 19:18:55 → 1.0 ÷ 1.018 h = 0.982.)'],
              ['**3 · Hours left**', 'Reset time − now.', '`personal` 96.609 · `third` 82.609 · `work` 115.609. None within 3 hours: no refill.'],
              ['**4 · Each login\'s line**', '(95 − used) ÷ hours left.', '`personal` 37 ÷ 96.609 = 0.383 · `third` 7 ÷ 82.609 = 0.085 · `work` 51 ÷ 115.609 = 0.441'],
              ['**5 · The window\'s line**', 'The sum.', '0.383 + 0.085 + 0.441 = **0.909** (printed 0.9)'],
              ['**6 · Your lane**', 'Less 10 points a day.', '10 ÷ 24 = 0.417; 0.909 − 0.417 = **0.492** (printed *line less buffer 0.5*)'],
              ['**7 · The programs\' share**', 'Programs\' Claude dollars ÷ all Claude dollars, six hours.', 'All $124.57; outside programs $54.29 (Manager jobs $7.70, nearly all of it the allocator\'s own wakes; Managers $16.15; forks $30.44); programs $70.28 → **0.564**'],
              ['**8 · The programs\' burn**', 'Burn × share.', '0.836 × 0.564 = **0.472** (printed *programs 0.5*)'],
              ['**9 · Ratio and band**', 'Programs\' burn ÷ line after your lane.', '0.472 ÷ 0.492 = **0.96**: between 0.7 and 1.3, so **on line**. Wall? 58, 88, 44: not all at 92 or more. One window kind: *decided by weekly*.'],
              ['**10 · The login**', 'The proposal.', '`work` selected since 08:29. At 0.836 an hour it reaches 95% in (95 − 44) ÷ 0.836 = **61 h**; no other login resets within 36 hours → **stay**.'],
              ['**11 · Who spent it**', 'Points per program.', '0.836 × 6.0 h = 5.0 points moved ÷ $124.57 = 0.040 points a dollar. Conversation view\'s $32.76 → **1.3 points**; its auditors\' $23.92 → 1.0, landed.'],
            ],
          }},
          {note: '**Without the programs\' share**, step 9 would read 0.836 ÷ 0.492 = 1.70: **hot**. The difference is your own lane (your Managers, their forks and the Manager jobs, the allocator\'s own wakes among them), kept out by design. No allocator page says the share is taken by API dollars: {{al-pages|Pages and the code}}.'},
          {group: 'Kimi, step by step', sub: 'one login, three windows', cat: 'al-correct'},
          {table: {
            columns: ['Step', 'What the code does', 'The numbers'],
            rows: [
              ['**1 · The five-hour reset**', 'Cuts the readings into periods where the percent falls.', '13.91% at 17:56:35, then 0.48% at 18:01:57, after the 17:57:42 reset: a new period.'],
              ['**2 · The five-hour burn**', 'Six hours back lies before the period, so it starts from the period\'s first reading.', '(11.06 − 0.48) ÷ 2.328 h = **4.54** an hour, measured over 2.3 hours.'],
              ['**3 · The five-hour line and band**', '2.570 hours to the 22:57:41 reset; no refill rule for five hours.', '(95 − 11.06) ÷ 2.570 = **32.66**; ratio 4.54 ÷ 32.66 = **0.14: cold**'],
              ['**4 · The month**', 'Resets 9 December 00:00, 483.609 hours away.', 'Line (95 − 17.68) ÷ 483.609 = **0.160**. Burn from 16.16% at 14:21:48: 1.52 ÷ 5.997 h = **0.253** (the code keeps three decimals). Ratio **1.58: hot**. (One hour: from 17.30% at 19:20:11, 0.38 ÷ 1.024 h = 0.371, a ratio of 2.32.)'],
              ['**5 · The monthly code quota**', 'Kimi reports it apart, at the same percent.', 'The same figures: hot.'],
              ['**6 · Decided by**', 'The worst band; a tie goes to the primary window.', 'Hot, twice; the primary is `monthly` → **kimi hot (decided by monthly)**. No wall: 17.7%.'],
              ['**7 · What it means**', 'Arithmetic for you, not code.', 'At 0.253 an hour the month reaches 95% in 77.32 ÷ 0.253 ≈ 306 hours: about 1 December, before its 9 December reset.'],
            ],
          }},
          {group: 'Three contrasts', sub: 'the same reading', cat: 'al-ask'},
          {list: [
            ['ChatGPT: a busy hour that sets no band', '`personal` at 91%: line (95 − 91) ÷ 82.147 = 0.049; `work` at 10%: 85 ÷ 153.188 = 0.555; together 0.604. Six-hour burn 0.50 → ratio 0.83, **on line**. Its one-hour burn of 1.95 gives 3.24, which would be hot; but only six hours set a band, and that hour was two quick programs the Manager had started, both already landed.'],
            ['Grok: on line by 0.02', 'One login at 60%: line (95 − 60) ÷ 89.495 = 0.391; burn 0.50; ratio 1.28, just under 1.3.'],
            ['GLM: two cold windows, the primary decides', 'In credits, scaled to points. Five hours: 0.4% used, 1.652 hours to its 22:02:35 reset: line (95 − 0.4) ÷ 1.652 = 57.26; burn 0.07, ratio 0.00. Week: 67.84% used, 99.024 hours to its reset on 22 November at 23:24:56: line (95 − 67.84) ÷ 99.024 = 0.274; burn 0.013, ratio 0.05. Both cold; the tie goes to the primary: *glm cold (decided by weekly)*. In z.ai\'s peak, weekdays 06:00–10:00 UTC, both would read one band hotter.'],
          ]},
          {group: 'What the allocator did with it', cat: 'al-correct'},
          {text: [
            '**Nothing was sent.** Allocator-002 read the same figures at its 20:19 UTC wake (wake 7, [ap:MYTJDR]): Claude on line; ChatGPT on line, its busy hour finished; Grok\'s meter healed. Kimi read hot because of Conversation view\'s Kimi Conductor, as planned.',
            '**A default step, set aside with a reason.** The default step for a hot Kimi (that program\'s Conductor back to Opus at its next handoff) would have moved about 0.6 points an hour onto Claude, the scarcer subscription. So it took no step, and wrote down when to look again: when Kimi\'s 95% projects within 3 days. Its job page allows exactly that: the default steps, departed from with a stated reason.',
          ]},
          {group: 'Read the recorded calls for that interval', cat: 'al-command'},
          {code: [
            'oc.sh posture --at 2026-11-18T20:23:28Z            # recorded calls before that moment, with current Room facts',
            'oc.sh posture --at 2026-11-18T20:23:28Z --json     # no provider meters or selected-login reconstruction',
          ]},
          {note: '**Replay is not historical state reconstruction.** It selects recorded calls in the six hours before the requested moment, with current Room program and queue facts. It returns no provider meters and selected logins not known. It cannot reproduce the historical table\'s meter burns, bands, proposals or governance; missing historical computation remains unresolved.'},
        ],
      },
      {
        id: 'al-decides',
        title: 'What it decides',
        sub: 'an agent\'s default steps; no solver',
        lead: [
          '**Judgment, not a solver.** Read the actual standing holder and current Room policy, the program\'s cast and Dan\'s applicable words. The role\'s model is not a default in this guide. In your words to it: *"Your job is to decide." "It\'s just best effort." "It just has to be in the right direction."*',
          'The steps below describe policy intent, not automatic reader output. Read the current job page ([ap:51IP7G]) for its instructions and qualifications. Current posture does not compute the bands, reset-segmented burn, start forecast or runaway assumed by the historical arithmetic. Those missing outputs remain unresolved; use no guessed substitute. Policy changes use the atomic directive writer, not prose alone.',
        ],
        cards: [
          {cat: 'al-correct', title: 'When a subscription runs hot', lines: [
            'The lowest program in your order steps down first, one notch at a time: a cheaper seat for the role drawing most (deciding seats before doing seats), then one worker fewer, then a pause.',
          ]},
          {cat: 'al-program', title: 'When room would go unused', lines: [
            'Cold, with room that will expire before its reset: step up in your order. One more worker, a dearer seat, an opening offered in advice, a held program mentioned to the Manager.',
          ]},
        ],
        items: [
          {group: 'The policy steps', sub: 'judgment, with actual evidence and recorded choices', cat: 'al-correct'},
          {table: {
            columns: ['Band', 'The default step', 'Its limits'],
            rows: [
              ['**Wall**', 'Close that subscription to the program (`closed:`); each of its roles on it moves to the next rung of its ladder on an open subscription.', 'A critical program keeps one worker on the cheapest seat that still runs; with none, it is paused at the measured wall and the Manager is told.'],
              ['**Hot**', 'The lowest-ranked program whose step would save at least 0.2 points an hour on that subscription goes first. (a) A cheaper rung for the role drawing most, deciding seats before doing seats: its Conductor to Kimi at the next handoff, its prompt authors from max to xhigh (or the Conductor writing the obvious prompts itself); then doing seats, Fast to ordinary, then down the ladder as its care allows. (b) One worker fewer, never below one for a program that is not background. (c) A pause.', 'One notch per program per dwell; two in the same line when the ratio is over 2. Stop when the priced saving brings the ratio under 1.3. Auditors step down only at a wall. Never a pause for a critical program; an important one only at a measured wall.'],
              ['**Cold**, with room that will expire', 'The policy proposes a step up in your order: another worker within the actual ceiling, a permitted dearer rung, an opening in advice or a held program mentioned to the Manager. Missing ceiling, ladder or allowance is not an inferred default.', 'Read the current job rule, actual program restrictions and Room policy. A proposed start remains the Manager\'s decision.'],
              ['**On line**', 'Nothing.', 'Most wakes end here: a quiet wake sends nothing.'],
            ],
          }},
          {note: '**Before anything is sent, a check:** the open subscriptions\' expected burn (the program\'s measured burn, plus or minus the change at the menu\'s prices) must fit each subscription\'s line, or use room that would otherwise expire. A line never tells a program to run more than its open subscriptions can pay for.'},
          {group: 'Its rules, one by one', cat: 'al-correct'},
          {
            id: 'al-dwell', cat: 'al-correct', name: 'Dwell',
            in: 'One change per program, at most every 3 hours.',
            lives: 'No second change to one program within 3 hours, unless a wall projected within 12 hours, a measured runaway, a reset, your word or a start\'s first correction forces it; then one step per wake.',
            back: '**The allocator**, by its rule.',
            brief: [
              {title: 'Why', lines: [
                'Each change wakes a Conductor and lands only at its next start; it takes time to show in the meters before the next change can be judged. About eight lines a day across all programs is the budget.',
              ]},
            ],
            fine: ['- Its job page: §5, §9 and §P4.'],
          },
          {
            id: 'al-ramp', cat: 'al-correct', name: 'Start ramp',
            in: 'A program just started or restarted is watched, not stepped up.',
            lives: 'The job rule watches the first 3 hours without stepping up, prices a start from the program\'s measured last active day and permits one correction if spend exceeds twice the assumption. Current posture does not compute that start policy or correction.',
            back: '**The allocator**, by its rule.',
            brief: [
              {title: 'Why', lines: [
                'Historical design replays warned that initially cool meters can hide a costly restart. That motivates the rule; it does not prove a current cold band or automatic start forecast. Read the actual measured spend and committed directive.',
              ]},
            ],
            runLabel: 'How a start is priced',
            run: ['oc.sh allocator telemetry costs --since ‹its last active day›     # the old allocator\'s telemetry, kept for this'],
          },
          {
            id: 'al-runaway', cat: 'al-correct', name: 'A runaway spike',
            in: 'A login suddenly burning far faster than its work explains.',
            lives: 'The policy defines a runaway as fresh one-hour quota burn over 3 × six-hour burn and at least 3 points an hour. Current posture does not compute either quota burn or a runaway list. Detection remains unresolved, not inferred from recorded dollars.',
            back: '**The allocator** judges actual evidence; automatic detection is unresolved.',
            brief: [
              {title: 'The pause', lines: [
                'The current job rule first closes a DeepSeek pool while another permitted DeepSeek pool has room; it does not pause that program merely to change pools. A measured runaway with no such move may justify the rule\'s pause and Manager notice, never a forecast or a critical-program pause. Held or unlined programs go to the Manager. Use the atomic directive act; halt and stop remain yours.',
              ]},
            ],
            fields: [
              ['Current source', '`build_posture` and `render` report provider and Room facts and six-hour recorded spend. They supply no automatic runaway detection or pause.'],
              ['Historical observation', '18 November, 19:26 UTC: Claude\'s one-hour burn 3.3 against a six-hour 1.0, a spike by the formula. Its cause was finished work, so nothing was done ([ap:AIKX9G]). This is not a current detector receipt.'],
            ],
            fine: [
              '- The current job rule counts a runaway line in the day\'s total but permits it when that total is spent. The historical open question is dated: {{al-today|The recorded snapshot}}.',
              '- Code: `scripts/oc_posture.py` (`build_posture`, `render`); the rule: job page §2, §6 and §9.',
            ],
          },
          {
            id: 'al-logins', cat: 'al-correct', name: 'Logins',
            in: 'Which Claude login and which ChatGPT account take new work.',
            lives: 'The allocator judges whether to stay or switch from current account evidence and its job rules. `oc.sh posture` reports selected logins, not a login proposal; it does not compute a switch or rescue.',
            back: '**The allocator** decides; the selected-login reader reports facts only.',
            brief: [
              {title: 'Its memory', lines: [
                'A switch it did not make (yours, through the Manager) stands for six hours unless a wall forces otherwise; a rescue happens at most once per reset. Neither is in the code: the script has no memory.',
              ]},
              {title: 'Banked resets', lines: [
                'Your clicks, never its room. It recommends one to the Manager when one expires within a day, or when your top program would otherwise pause at a wall and that login\'s reset is more than a day away.',
              ]},
            ],
            fields: [
              ['The proposal', '{{al-reading/al-proposal|The login proposal}}'],
              ['The switch', '{{al-sends/al-switch|A login switch}}'],
            ],
          },
          {
            id: 'al-starts', cat: 'al-correct', name: 'Starts, openings and halts',
            in: 'What it suggests instead of doing.',
            lives: 'It never launches, resumes or halts. A start, a halt or a hold worth lifting is a priced recommendation to the Manager. Read the actual hold state: timed and sealed releases have typed owners, while automatic release on resume is not established. An opening may be offered in advice, priced. {{al-you/al-hold|Hold ownership}}',
            back: '**The allocator** suggests; **you and the Manager** decide.',
            brief: [
              {title: 'An opening, as it would read', lines: [
                '*"Claude has about 40 points expiring Monday that nothing else will use: a split audit on the Wave 3 specs before LOCK is affordable now (≈ 0.5 Claude)."* (its job page\'s own example)',
              ]},
            ],
            fields: [
              ['Prices', 'From the priced menu ([ap:XSCRU6]: one decimal, in points; a point is 1% of one login\'s week), or better, from the program\'s own measured spend.'],
            ],
          },
          {
            id: 'al-cast', cat: 'al-correct', name: 'A program\'s own cast',
            in: 'What a program itself rules out stays ruled out.',
            lives: 'Read the program\'s cast and Brief before choosing a directive, and preserve their restrictions. Start admission reads the program\'s recorded `excluded_families` through Room, not those notes as a policy parser; missing exclusions are not recorded, not an empty list. A directive cannot grant an excluded model.',
            back: '**The allocator**, by its rule.',
            brief: [
              {title: 'When the cast blocks the cheapest move', lines: [
                'It says so, priced, in the advice and to the Manager, so you can lift the exclusion if you want to: *"its cast excludes Kimi; a Kimi Conductor would save about 2 Claude points a day"*.',
              ]},
            ],
          },
          {
            id: 'al-never', cat: 'al-correct', name: 'What it never does', toc: 'Never',
            in: 'What it never does, whatever the bands say.',
            lives: 'Never stops anything; never launches, resumes, seals or halts; never sends `halt` or `stop`; never names a seat off your ladders or against your rules.',
            back: '**The allocator**: checked before anything is sent.',
            brief: [
              {title: 'The never lines', lines: [
                '- Never kill, interrupt or restart anything: changes land at the next start.',
                '- Never launch, resume, seal or halt a program, spend a banked reset, or edit the status page beyond its three mechanical edits (remove a sealed program\'s entry; remove a spike past its `release_by`; lift a released hold).',
                '- Never pause the top-ranked running program on a forecast; never act on readings older than this wake.',
                '- Never change one program twice within 3 hours, unless forced; never tell a program to run more than its open subscriptions can pay for.',
                '- Never a line to a held or unlined program; never wake an idle Conductor except for a start, a pause, a resume or a large change.',
                '- Never a seat off the actual ladders or against the program\'s cast and Dan\'s applicable rules. The historical list covered company-facing exclusions, Fable/Astra permissions, Grok below GLM for implementers, no GPT deciding seat and no DeepSeek at its peak. Read current exclusions, role separation, company policy, model permissions and peak restrictions; this summary is not a current ladder or universal model grant.',
                '- Never lower an audit you fixed; never send `halt` or `stop`; at most one question boom a day, never one on a held or quick program.',
              ]},
            ],
            fine: ['- Its job page, *Never*, and the default steps\' never-lines (§P4).'],
          },
          {group: 'Not a solver', cat: 'al-layer'},
          {note: '**Reading and decisions have different owners.** `oc_posture.build_posture` reads Room, usage and provider facts without deciding bands, login proposals, runaways or hold releases. The allocator supplies judgment; typed `Allocator` acts commit policy and queue changes. A formula on a job page is not proof that the current reader computes it. {{al-commands|Current commands and files}}'},
        ],
      },
      {
        id: 'al-sends',
        title: 'What it sends',
        sub: 'a line, a login, a notice: word for word',
        lead: [
          '**The allocator speaks on its own authority, never in your voice.** A policy change uses the atomic directive writer; a Manager notice uses an explicit Mail recipient, caller-chosen kind and actual file. A display label is not authentication and a Mail send alone is not a policy change.',
        ],
        cards: [
          {cat: 'al-program', title: 'To a Conductor', lines: [
            'One line, only on a change: at most once in 3 hours to one program, about eight a day in all. `run` or `pause`; never `halt` or `stop`, which are yours.',
          ]},
          {cat: 'al-once', title: 'To the Manager', lines: [
            'At most one batched notice a wake, only when something needs it. The Manager acts as it judges and brings you what needs you.',
          ]},
        ],
        items: [
          {group: 'To a program\'s Conductor', cat: 'al-program'},
          {
            id: 'al-run', cat: 'al-program', name: 'A line: run', toc: 'A run line', cmd: 'oc.sh allocator actuate steer "[ap:ROOT]" --decision D --expected-version V',
            in: 'How hard a program may run from its Conductor\'s next start.',
            lives: '`🎛️ ALLOCATOR · run · ‹program› [ap:ROOT] · lines N · closed: … · seats: ‹role› ‹seat› · conductor ‹seat› at the next handoff · why: … · look ‹time› UTC`, then advice.',
            back: '**The allocator or primary holder** commits it; the Conductor follows the recorded policy.',
            brief: [
              {title: 'Its three parts', lines: [
                '- **Binding**, followed exactly: the verb; `lines N`, a ceiling on running primary workers; `closed:`, the subscriptions where no new seat starts; `conductor … at the next handoff`.',
                '- **Default**: `seats:`, used unless the real work needs another seat from the same role\'s ladder, the same class or cheaper, on an open subscription.',
                '- **Advice**: one or two priced sentences, then three fixed sentences, word for word, every time.',
              ]},
              {title: 'The first one ever sent', lines: [
                '15:00 UTC, 18 November, to Conversation view\'s Kimi Conductor: below, word for word. It was applied by 15:54.',
              ]},
            ],
            runLabel: 'The first live line, word for word · historical record, not a current command template',
            run: [
              'Seat allocator writes: 🎛️ ALLOCATOR · run · conversation view [ap:6MU3WV] · lines 1 · closed: none · seats: prompt author opus55-xhigh · conductor kimi31-max at the next handoff · why: Claude is hot (programs may draw about 0.5 points an hour; your last active day drew about 1.9 an hour at two lines, a third of it an Opus Conductor); ChatGPT, Grok, Kimi, GLM and Go have room · look 2026-11-18 15:00 UTC',
              'Advice: write the obvious prompts yourself and keep Claude for verdicts, the fidelity audit and the Phase 1 checkpoint (its Opus max audit is about 1.5 Claude once). Dan asked to test DeepSeek here: a relay series of DeepSeek legs on Go, run off-peak (never weekdays 01:00–04:00 or 06:00–10:00 UTC), costs about 0.2 Claude and 1 Go a leg (designed, not yet measured), against about 1.5 Claude a leg on per-unit split audits.',
              'This advice is best effort, not an order: fit it to your real program. It never asks you to stop running work, to add work, or to match any count. Before a dearer seat or more lines than this line allows, ask the Manager (oc.sh steer --manager --asks).',
              '(from Seat allocator, not Dan)',
            ],
            fields: [
              ['The command', '`oc.sh allocator actuate steer "[ap:ROOT]" --decision D --expected-version V`: D is the actual decision JSON file and V the current version. `Allocator.commit_directive_and_notify` writes the directive, policy and core Mail steer in the same transaction. A plain labeled steer is not a policy writer; do not send it again as a second act.'],
              ['When', 'Only when that program\'s posture changes; at most one in 3 hours to one program; about eight a day in all, unless walls or resets force more. Never to a held program.'],
              ['A field appears', 'Omitted policy fields carry forward. An explicitly empty seat map clears seats; explicit empty closures reopen pools. A missing prior value stays null, not a default. Read `Room.allocator` and the actual directive receipt.'],
              ['How it is read', '{{al-obeys|How programs obey}}'],
            ],
            fine: [
              '- The `why` names each hot or closed subscription plainly ("Claude and Grok are hot").',
              '- Roles carry the ladders page\'s names (`prompt author`, `findings auditor`); a role the line does not name keeps its cast.',
              '- `audit …` is no longer sent: audits are priced in advice, never bound. An older line that carries one keeps its meaning.',
              '- Code: `allocator_actuation.send_steer` delegates to `Allocator.commit_directive_and_notify`; authority is the attested holder of `role:allocator` or `role:primary`, with strict version comparison. The prose is a one-way display, not a text parser.',
            ],
          },
          {
            id: 'al-pause', cat: 'al-program', name: 'A line: pause', toc: 'A pause',
            in: 'Start nothing new: a subscription has no room for this program now.',
            lives: '`🎛️ ALLOCATOR · pause · ‹program› [ap:ROOT] · why: ‹one clause› · look ‹time› UTC`, then a fixed paragraph. No advice. Running work lands.',
            back: '**The allocator** commits `pause` through the same atomic directive act; a later committed `run` changes the allocator policy state.',
            cmd: 'oc.sh allocator actuate steer "[ap:ROOT]" --decision D --expected-version V',
            brief: [
              {title: 'When', lines: [
                'As the last of the hot steps, at a measured wall, or at once for a measured runaway the program draws: never for a critical program, never on a forecast, and for an important one only at a measured wall or for a runaway. A pause is about the fleet\'s budget, never the program\'s work.',
              ]},
            ],
            runLabel: 'How it is written',
            run: [
              '🎛️ ALLOCATOR · pause · ‹program words› [ap:ROOT] · why: ‹one clause› · look ‹YYYY-MM-DD HH:MM› UTC',
              'Start nothing new, support workers included; let running work land and record it, then end your turn. A committed run directive, or the Manager on Dan\'s word, authorizes continuation. This pause is about the fleet\'s budget, not your program\'s work. If a piece must start for a reason the allocator cannot see, ask the Manager with `oc.sh steer --manager primary --asks --file F` using the actual question file.',
            ],
            fine: [
              '- None has been sent yet: {{al-today|Where it stands}}.',
              '- `halt` and `stop` are yours, never the allocator\'s: they reach a Conductor as your own word.',
            ],
          },
          {group: 'Logins', cat: 'al-correct'},
          {
            id: 'al-switch', cat: 'al-correct', name: 'A login switch',
            in: 'Moves which Claude login, or which ChatGPT account, new work uses.',
            lives: 'Claude: `oc.sh claude_accounts use ‹login›`, new work only. ChatGPT: `oc.sh chatgpt_accounts use ‹login›`, every running GPT session\'s next calls (one selector for all).',
            back: '**The allocator**, by judgment on current evidence; then a line in its next notice.',
            brief: [
              {title: 'One decider per budget', lines: [
                'While the allocator covers, the Manager does not switch logins: it did until 18 November, and stood down when the allocator went live. Only your direct word, through the Manager, switches one; the Manager then writes it on the status page so the allocator matches it.',
              ]},
            ],
            fields: [
              ['Running work', 'A Claude switch moves new work only: running sessions stay on their login. A ChatGPT switch moves every running GPT session\'s next calls; the Conductors are told nothing, since the selector is global.'],
              ['A Manager\'s fork', 'A Manager\'s own same-model fork keeps the Manager\'s login while it has room. Not a switch: the allocator neither makes nor undoes it.'],
            ],
            fine: [
              '- None so far: every proposal has been *stay*.',
              '- `oc_posture.read_selected_logins` reports Claude\'s recorded Room selection and ChatGPT\'s live active selection. It proposes no switch; the actual switch commands are `oc.sh claude_accounts use LABEL` and `oc.sh chatgpt_accounts use LABEL`.',
            ],
          },
          {group: 'To the Manager', cat: 'al-once'},
          {
            id: 'al-notice', cat: 'al-once', name: 'A notice to the Manager', toc: 'A notice', cmd: 'oc.sh steer --manager primary --asks --allocator --record --file F',
            in: 'Something needs the Manager, or you.',
            lives: 'At most one batched notice a wake, for: a start worth making, a wall, a runaway paused, a login moved, a planned spike, drift on the status page, its own status-page edits, a program stuck.',
            back: '**The allocator** sends it; **the Manager** acts as it judges.',
            runLabel: 'Send the actual file · use the caller-chosen kind',
            run: [
              'oc.sh steer --manager primary --asks --allocator --record --file F',
              'oc.sh steer --manager primary --writes --allocator --record --file F',
              '# File F carries the actual notice or question, for example:',
              '🎛️ Allocator-‹NNN› → Manager · ‹start? | wall | login | spike | drift | stuck› · ‹headline›',
              '- Saw: ‹readings at one decimal›',
              '- Did (or would): ‹act›',
              '- Your move: ‹the one act›',
              'Record: [ap:WAKE]',
            ],
            fields: [
              ['A move, as it would read', '*"ask Dan whether Conversation view restarts now: it would run Claude lean, ChatGPT normal, 2 lines, about 1.5 ChatGPT and 0.5 Claude points an hour"* (the job page\'s own example).'],
              ['Drift', '`oc.sh posture` lists stored contradictions: a sealed program still queued, an active hold without a reason, or a spike stored as expired. It does not infer a 24-hour inactivity finding or decide that a new program is stale. Other concerns need their own actual source evidence.'],
              ['Mechanical maintenance', 'The seal transaction removes its queue entry and releases eligible sealed holds. The attested keep job releases due timed holds and advances spike states. An authorized explicit lift still requires the actual program and `--why-file F`; do not fabricate a release from a notice.'],
              ['Recipient', '`--manager primary` addresses role:primary. Bare `--manager`, or `--manager inbox`, addresses role:inbox. Inbox custody is not an automatic redirect of an explicit primary recipient; urgency words do not select another route. {{ib-reaches|Manager routing}}'],
              ['Question or notice', 'Use the caller-chosen kind: `--asks` for a question, `--writes` for information, `--rules` for an instruction. A question is answered against its original ask M number with `oc.sh room answer M-<n> --file A`; chat alone is not that answer. Read actual delivery and custody through Room.messages.'],
            ],
            fine: [
              '- Automatic batch-window scheduling, urgent classification, halt/watch disposition and answer fan-out are not established by the current Mail and inbox readers. A notice does not implement those features.',
              '- Four notices on 18 November, to 21:15 UTC: [ap:H6BL8I], [ap:WR6RW7], [ap:IGLQ51], [ap:6L5UGM].',
              '- Code: drift in `build_posture` (`scripts/oc_posture.py`); the notice: job page §9 C and §P5c.',
            ],
          },
          {group: 'To a launching fork, and to itself', cat: 'al-layer'},
          {
            id: 'al-answer', cat: 'al-program', name: 'An answer to a launching fork', toc: 'A launching fork\'s question',
            in: 'Seed advice for a program a fork is launching, when it asks.',
            lives: 'The same block the launching fork would write itself: a priced recipe, seats, lines, a cost.',
            back: '**The allocator**, when asked; the launching fork never has to ask.',
            run: ['oc.sh ask ACTUAL_ALLOCATOR_ID --file F --wait --max 540'],
            fields: [
              ['The block', '{{al-obeys/al-o-seed|A launching fork\'s seed step}}'],
              ['Question input', 'F contains the actual question. The parser also supports default stdin: provide the nonempty question with a quoted heredoc instead of --file F. This example chooses a file, not a new universally required flag.'],
              ['Recipient and observation', 'Resolve the actual allocator session id through Room before using ACTUAL_ALLOCATOR_ID. The 540 seconds are a read-only observation budget, not a deadline for the allocator or proof of an answer; retain the actual ask M number and its correlated answer.'],
            ],
            fine: ['- None has been asked yet.'],
          },
          {
            id: 'al-record', cat: 'al-layer', name: 'Its own record',
            in: 'What every wake leaves behind.',
            lives: 'A ⏱️ child of its page for every wake (readings, logins, each program, what it sent, drift, cost, next wake), and a state block at the top of its page: its successor\'s handoff.',
            back: '**The allocator** writes its work record; core check-in and Mail scheduling are separate acts.',
            run: [
              'oc.sh checkin',
              'oc.sh ring --at +50m',
            ],
            fields: [
              ['Where', 'Its own page in the 🎛️ ALLOCATOR Dock ([ap:5HJ140]); use the actual holder and page, not an old session example as current identity.'],
              ['A real one', '*⏱️ 20:19 UTC · quiet: Conversation view\'s Grok implementer runs; Kimi hot from its Conductor as planned, not stepped; allocator Help added to the page; nothing to send* ([ap:MYTJDR]).'],
              ['The state block', 'Mode; your words in force; pins; the spike in force; each governed program\'s posture and when it last changed; lines sent today; questions open with the Manager.'],
            ],
            fine: [
              '- `config/standing_roles.toml` tells the allocator to start each pass with `oc.sh checkin`, confirm its seat with `oc.sh standing holder allocator`, and record its own `oc.sh ring --at +50m` for the next pass.',
              '- The ring is a durable Mail wake. The work record is not a heartbeat or another state reader; Room holds the session, deadline and message facts.',
              '- Follow the role\'s current context target and hand-over instructions; no model window is inferred from a historical token count.',
            ],
          },
        ],
      },
      {
        id: 'al-obeys',
        title: 'How programs obey',
        sub: 'at the next start; seed advice at a launch',
        lead: [
          '**A directive changes what a Conductor starts next, never what is running.** Read current policy through `Room.allocator`, together with the actual Mail sender, recipient and directive receipt. The message body is a display, not a text parser or a replacement policy store. Running workers land on the seats they started on; the Allocator lines page ([ap:1Z061L]) supplies the Conductor\'s work rules.',
        ],
        cards: [
          {cat: 'al-correct', title: 'Binding: followed exactly', lines: [
            'The verb; `lines N`, a ceiling; `closed:`; the next Conductor.',
          ]},
          {cat: 'al-program', title: 'Default: used unless the work needs otherwise', lines: [
            '`seats:`. Another seat from the same role\'s ladder is allowed if it is the same class or cheaper, with one line of why; a dearer one needs the Manager.',
          ]},
          {cat: 'al-ask', title: 'Advice: best effort', lines: [
            'Read at its next decision, used if it fits. Its Brief and its settings win.',
          ]},
        ],
        items: [
          {group: 'A running program', cat: 'al-program'},
          {
            id: 'al-o-ceiling', cat: 'al-program', name: 'lines N', toc: 'A ceiling', tag: 'a ceiling, never a target',
            in: 'At most N primary workers running at once.',
            lives: 'Start a primary worker only while fewer than N run. Never stop one to get under N; never start work to reach it.',
            back: '**The Conductor**, from its next start.',
            brief: [
              {title: 'What counts', lines: [
                'A primary worker is a running worker whose role your ladders map to implementers: an implementer, a repair leg, a spike, a quick worker; each fan-out member counts. Authors, auditors, planners, navigators, helpers and the Conductor itself do not.',
              ]},
            ],
            fine: [
              '- Lowered below what runs: start none until the count falls under N; stop none.',
              '- Under the ceiling, how many run stays the Conductor\'s own judgment of its work.',
              '- First-class per-seat work-line metadata is not established in the current writers. Do not reconstruct it from a title, role guess or transcript; the counting feature remains unresolved.',
            ],
          },
          {
            id: 'al-o-closed', cat: 'al-program', name: 'closed:', toc: 'Closed subscriptions',
            in: 'Start no new seat on these subscriptions.',
            lives: 'A role whose cast sits on a closed subscription starts on its ladder\'s next rung on an open one. Running work continues. Each line\'s `closed:` replaces the last; `closed: none` opens them all.',
            back: '**The Conductor**.',
          },
          {
            id: 'al-o-seats', cat: 'al-program', name: 'seats:', toc: 'Default seats',
            in: 'Which seat to use for a role, from its next start.',
            lives: 'That seat, or another from the same role\'s ladder on an open subscription, the same class or cheaper (ordinary Sol, not Fast; xhigh, not max; Kimi, GLM or DeepSeek, not Claude or GPT), with one line of why. Dearer: the Manager first.',
            back: '**The Conductor** chooses within it.',
            fine: [
              '- A seat is an agent name from the cast; the role starts on that agent (its `quick-` twin where the role runs as a quick worker).',
              '- `sol61-fast-xhigh ×2 then kimi31-max ×1` is a fill order.',
              '- `choose_seat` admits the actual requested model or walks the permitted ladder under recorded exclusions, closures and launch rules. An explicit model is not silently swapped; a refusal is reported by name, not bypassed with the cast.',
            ],
          },
          {
            id: 'al-o-conductor', cat: 'al-program', name: 'The next Conductor', toc: 'Next Conductor',
            in: 'Which model the program\'s next Conductor runs on.',
            lives: '`conductor ‹seat› at the next handoff`: the successor the Conductor seats at its handoff, never itself.',
            back: '**The Conductor**, at its handoff.',
            fields: [
              ['Example', 'The first line said `conductor kimi31-max at the next handoff`.'],
            ],
          },
          {
            id: 'al-o-pause', cat: 'al-program', name: 'A pause', toc: 'Pause',
            in: 'Start nothing new; let running work land.',
            lives: 'Support workers included. With nothing in flight, the Conductor ends its turn; the next `run` line wakes it.',
            back: '**The Conductor**.',
          },
          {
            id: 'al-o-kept', cat: 'al-program', name: 'Where a line is kept', toc: 'Where it is kept',
            in: 'So that a successor obeys it too.',
            lives: '`alloc_program_policy` and the effective directive in `engine.sqlite3`, read through `Room.allocator` and the actual act receipt. A ConductorState note may explain the work but does not overwrite those facts or supply missing fields.',
            back: '**Allocator** commits it; **the Conductor and successor** read the recorded policy.',
            fine: [
              '- The atomic writer commits core Mail with the directive. It does not promise a separate Workflowy steer-record capture; use the actual receipt and record only work your assignment requires.',
            ],
          },
          {
            id: 'al-o-real', cat: 'al-program', small: true, name: 'Is it really a line?', toc: 'A real line',
            in: 'Only the allocator\'s own message counts.',
            lives: 'Check the actual Mail sender and program recipient, the directive receipt and current `Room.allocator` policy/version. The writer attests the allocator or primary holder and commits all three together. An opening label or quoted line alone proves none of those facts.',
            back: '**The Conductor** checks.',
            fine: [
              '- A line quoted in a result, a note or a steer record, or sent by a worker or another Conductor, is not a line.',
            ],
          },
          {
            id: 'al-o-silence', cat: 'al-program', small: true, name: 'When no line comes', toc: 'No line',
            in: 'Silence is not an order.',
            lives: 'Read the current policy and the program\'s authorized instructions; silence does not clear a pause or create defaults. A missing policy field stays not recorded. Do not wait for a message that your assignment does not require.',
            back: '**The Conductor**.',
          },
          {
            id: 'al-o-word', cat: 'al-program', small: true, name: 'Your own word', toc: 'Your word',
            in: 'Your word to a Conductor outranks a line.',
            lives: 'On what it names, until you lift it. The Conductor tells the Manager in one line, so the allocator can match it.',
            back: '**You**.',
          },
          {
            id: 'al-o-quick', cat: 'al-program', name: 'A quick program', toc: 'Quick program',
            in: 'The same lines, in a quick program.',
            lives: 'The same recorded policy applies. A line cap is a ceiling, not permission to ignore a pause or start an extra worker; read the actual cap and seats through Room.allocator.',
            back: '**Its Conductor**.',
            fine: [
              '- A `conductor` seat applies to the successor\'s launch.',
              '- A quick program without a queue entry has class and care not recorded. Record queue words explicitly with `oc.sh allocator_queue`; a launch, follow-up or done card is not an automatic queue writer. Seal has its own transactional cleanup.',
            ],
          },
          {group: 'A new program', cat: 'al-once'},
          {
            id: 'al-o-seed', cat: 'al-once', name: 'A launching fork\'s seed step', toc: 'Seed advice',
            in: 'A new program starts from the same reading. It binds any fork that launches a program.',
            lives: 'The launching fork reads current facts and the priced menu and records its judgment, cast and lines in the Brief. `oc.sh posture` supplies no open-band decision or seed writer. Declare actual `excluded_families` through the launch contract; record queue words separately with explicit class and care. The Brief is not a policy input channel.',
            back: '**The launching fork**; it may ask the allocator.',
            brief: [
              {title: 'Its rules', lines: [
                'Your own words about audits, seats and lines always win. With no word about audits, it adds none and prices an end audit as an option instead. Choose only permitted ladder rungs under recorded exclusions and closures; a reading with no band is not an open-band declaration.',
              ]},
              {title: 'Where it goes', lines: [
                'Into the Brief, beside its Pieces block: where a Conductor already takes its instructions, and may reshape them by DECISION as the work shows.',
              ]},
            ],
            runLabel: 'This Help\'s own program, seeded so (shortened)',
            run: [
              'Allocator seed advice (best effort, from the room at 2026-11-18 20:12 UTC): recipe Q1 · one heavy author, preceded by a reconnaissance and a prompt author (menu [ap:XSCRU6]).',
              '- Seats: Conductor opus55-xhigh (the Conductor ladder\'s preferred Kimi is hot by its month, so the next open rung); reconnaissance and prompt author opus55-xhigh; writer opus55-max, Dan\'s; helpers DeepSeek on Go, off-peak only.',
              '- Lines: 1.',
              '- Cost: about 0.4 Claude for the reconnaissance, 0.3 for the prompt author and 0.6–0.7 a writer leg.',
              '- Reshape it by DECISION as the work shows; ask the Manager before a dearer seat class than these.',
            ],
            fields: [
              ['The menu', '[ap:XSCRU6]: 14 recipes in three families (Q one worker · S research and spec · B build) and 5 modifiers, each priced at one decimal in points from real programs. It prices a choice; it never forecasts a program.'],
              ['The queue', '`oc.sh allocator_queue add "[ap:PROG]" --class CLASS --care CARE --note-file F` records a new entry. Use the real program, chosen class and care, and your actual words; the launch CLI does not supply a queue-note channel.'],
              ['Asking the allocator', 'Optional: `oc.sh ask ‹allocator id› --wait --max 540`.'],
            ],
            fine: [
              '- The seed step is in every fork\'s launch reads (`scripts/oc_fork_packet.py`), and in ⚡ QUICK PROGRAM\'s *For the Manager*; the block\'s rules are the job page\'s §P5a.',
            ],
          },
          {group: 'A quick launch', cat: 'al-command'},
          {
            id: 'al-o-launch', cat: 'al-command', name: 'Seat choice at a quick launch', toc: 'At a quick launch',
            in: 'Declared seat choice and start admission, not a band warning.',
            lives: '`choose_seat` uses recorded program exclusions or explicit freestanding exclusions, typed ladders and pool closures. It uses no band ranking. An explicit model is admitted as requested or refused by name; it is never silently exchanged for another seat.',
            back: '**Code** chooses on declared facts; the caller supplies the actual launch inputs.',
            runLabel: 'Current source owners',
            run: [
              'oc_seat_posture.choose_seat → declared ladder, exclusions and pool closures',
              'engine.alloc.fillers.build_f3_fillers → start-act provider admission',
            ],
            fields: [
              ['Ladder order', 'Preferred, acceptable, then last resort, subject to declared rules. Eligible consecutive DeepSeek pooled rungs use fresh provider evidence and remaining room; that is not posture-band ranking.'],
              ['Missing facts', 'Program exclusions that are null refuse as not recorded. An unreadable required pool observation is not room; OpenRouter start admission has its own actual preflight. No reserve for full programs is inferred from a quick role.'],
            ],
            fine: [
              '- Readers: `Room.program`, `Room.allocator` and `Room.allocator_ladders`. No Workflowy ladder scraping or cached-copy fallback supplies current admission.',
              '- The remaining per-seat line and reading-only extension writers are not established; those missing features are not replaced by launch prose.',
              '- Code: `scripts/oc_seat_posture.py` (`choose_seat`) and `scripts/engine/alloc/fillers.py` (`build_f3_fillers`).',
            ],
          },
          {group: 'Not settled', cat: 'al-once'},
          {mark: 'Not settled', note: '**Whether a Kimi or DeepSeek Conductor reads a line as meant.** The design\'s least-certain risk. One DeepSeek reading test and one live Kimi Conductor that applied a `run` line correctly (one line, nothing closed). No pause and no closed subscription has been sent yet, and no record yet shows a Conductor starting a role on a line\'s default seat. {{al-today|Where it stands}}'},
        ],
      },
      {
        id: 'al-covered',
        title: 'Covered and not covered',
        sub: 'what the code handles, what judgment handles, what nothing handles',
        lead: [
          '**Separate the owners.** Provider adapters report evidence; Room reads recorded program and allocator facts; `display_pace` supplies separate display-only arithmetic. The allocator judges policy and commits an explicit directive. Missing automatic calculations remain unresolved, not implied by a policy formula or a historical example.',
        ],
        items: [
          {group: 'Several logins, windows and plans', cat: 'al-ask'},
          {table: {
            columns: ['Case', 'Covered?', 'How, exactly'],
            rows: [
              ['**Several logins of one subscription**, each with its own reset', '**Evidence; calculation unresolved**', 'Provider windows and selected logins are reported. No automatic sum, reset-segmented burn or refill. {{al-windows/al-w-logins|Several logins}}'],
              ['**Several windows on one login** (five hours, a week, a month)', '**Evidence; calculation unresolved**', 'Each adapter window remains separate; no automatic band or worst-window selector.'],
              ['**GLM on a DeepSeek plan**', '**Recorded spend attribution**', 'aggregate_spend groups dollars and calls by the recorded provider route, not the model maker. It does not measure the quota change or infer the selected login.'],
              ['**Several models on one plan**', '**Evidence, not allocation**', 'Read actual window scopes, estimates and notes. Recorded provider-route spend is not a program share of quota or a combined band.'],
              ['**Spending one window also spends another**', '**Only as the meters move**', 'No projection from one window onto another.'],
            ],
          }},
          {group: 'The DeepSeek plans, and peak hours', cat: 'al-correct'},
          {table: {
            columns: ['Case', 'Covered?', 'How, exactly'],
            rows: [
              ['**Go (DeepSeek)**: its quota', '**Adapter evidence**', 'Retain the actual source, windows, observed time and estimate notes. No automatic band or inferred first-use reset in posture.'],
              ['**Command Code**', '**Adapter evidence**', 'Keep its estimates distinct from provider meters; missing limits are not invented. No automatic band in posture.'],
              ['**Open Design**', '**Adapter evidence**', 'Read its current windows, units, resets and balances. Historical meter arrival is not a current band or account certificate.'],
              ['**DeepSeek\'s peak hours**', '**Policy and reported metadata**', 'Read current provider metadata and applicable policy. Posture does not bump an estimated band.'],
              ['**GLM\'s peak hours**', '**Policy and reported metadata**', 'A peak annotation in display-only pace is not an automatic band bump or directive.'],
            ],
          }},
          {group: 'Meters, spikes and lanes', cat: 'al-ask'},
          {table: {
            columns: ['Case', 'Covered?', 'How, exactly'],
            rows: [
              ['**A stale meter**', '**Evidence and judgment**', 'Read actual observed time, status and notes. An unreadable meter is not room. Posture supplies no automatic healing wake or stale band.'],
              ['**A runaway spike**', '**Detection unresolved**', 'The policy formula remains; posture computes no quota-burn series or runaway list. Recorded dollars are not that detector.'],
              ['**A heavy day you plan**', '**Stored schedule; adjustment unresolved**', 'Typed spike records are displayed; reconcile_step advances pending/late/expired by time, without spend-triggered starts or lowered lines.'],
              ['**Your own Claude use**', '**Recorded spend; adjustment unresolved**', 'Program and outside-program dollars are reported separately. No automatic quota reserve or program-share adjustment is computed.'],
              ['**Claude\'s five-hour session limit**', '**Read actual evidence**', 'Do not infer an absent window or a session limit from weekly room. No automatic band is computed.'],
              ['**Fable\'s weekly sub-cap**', '**Read actual scope**', 'A model-scoped cap is not account-wide capacity. Posture preserves adapter windows rather than computing the old family band.'],
              ['**Banked resets, Claude extra usage, Kimi\'s wallet**', '**Separate evidence and acts**', 'Read actual adapter balances and reset evidence. They are not automatic window room; spending a banked reset remains your act.'],
              ['**A ChatGPT week not yet started**', '**Read actual reset evidence**', 'display_pace reports not known without percent or reset. Posture supplies no login proposal or inferred refill.'],
            ],
          }},
          {group: 'Programs and logins', cat: 'al-program'},
          {table: {
            columns: ['Case', 'Covered?', 'How, exactly'],
            rows: [
              ['**A running program not on the status page**', '**Recorded facts**', 'An absent queue row is not recorded: class, care and rank remain null. Room supplies lifecycle, shows and lead; no automatic governance defaults are inferred.'],
              ['**A finished program still listed**', '**Recorded facts**', 'Room lifecycle and queue presence stay distinct. Posture does not compute the historical done/dormant governance class. Seal removes the queue entry through its typed owner.'],
              ['**A hold whose release has come**', '**Typed owners, with a resume gap**', 'reconcile_step releases due timed holds; on_program_sealed handles sealed blockers. release_on_resume exists, but automatic launch/steer invocation remains unverified. Read actual hold state.'],
              ['**A login switch\'s memory** (six hours; once per reset)', '**By judgment**', 'The script has no memory: the allocator\'s rule.'],
              ['**Kimi\'s four seats at once**', '**Yes**: code, at launch', 'Not in the reading. A Kimi Code launch, or an idle Kimi seat\'s resume, is refused at four open seats (no override), naming each one counted; an unknown count warns and lets the launch proceed. `oc.sh kimi_seats` prints the count.'],
              ['**A program just added, before its first call**', '**Recorded facts and judgment**', 'Room presence and recorded spend are separate. Posture does not infer 24-hour inactivity or a new-program drift exception.'],
              ['**Fresh calls**', '**Recorded interval**', 'Read actual timestamps and load coverage. Direct meter evidence and stored calls need not cover the same moment; no universal freshness bound is implied.'],
              ['**Many programs at once**', '**Judgment and explicit directives**', 'Read current Room order and actual program restrictions. Missing calculation is not permission for a solver, guessed defaults or a private state reader.'],
            ],
          }},
        ],
      },
      {
        id: 'al-today',
        title: 'The recorded rollout',
        sub: 'a dated snapshot, not current standing coverage',
        lead: [
          '**A historical snapshot at 21:54 UTC on 18 November 2026.** The rollout began about 14:40 UTC on the Manager\'s ruling under your delegation (*"Let\'s bring it live"*); Allocator-002 registered about 14:53. The records below describe that day, not current holder, model, implementation or liveness.',
          '**Read every mark within that date.** Today, not yet and not settled are the historical labels, not current verdicts. Read current Room seat, session, queue, hold and directive facts separately. Automatic bands, reserve/share adjustment, governance classification, runaway detection, spend-triggered spike starts and resume-hold integration remain unresolved; historical receipts do not implement them.',
        ],
        items: [
          {group: 'Proven', sub: 'it happened; here is the record', cat: 'al-program'},
          {mark: 'Today', note: '**The first live line was obeyed.** 15:00 UTC, to Conversation view\'s Kimi Conductor: `run · lines 1 · closed: none · seats: prompt author opus55-xhigh · conductor kimi31-max at the next handoff`, with priced advice ([ap:3E2DHG], wake [ap:N719SN]). By 15:54 the Conductor had applied it ([ap:P2BJYD]). *Ends when* a second line is sent.'},
          {mark: 'Today', note: '**Quiet wakes send nothing.** Five of Allocator-002\'s first seven wakes sent nothing at all. In the day, to 21:54 UTC: one line to a Conductor and four notices to the Manager ([ap:H6BL8I], [ap:WR6RW7], [ap:IGLQ51], [ap:6L5UGM]). *Ends when* the next wake is counted.'},
          {mark: 'Today', note: '**A spike by the formula, explained and left alone.** 19:26 UTC: Claude\'s one-hour burn 3.3 against a six-hour 1.0; its cause was finished work ([ap:AIKX9G]). *Ends when* a runaway is acted on.'},
          {mark: 'Today', note: '**A stale meter read as unknown, then healed.** Grok\'s meter, stale for 181 minutes at 19:26, was read as unknown, and was current again by 20:18 ([ap:AIKX9G], [ap:MYTJDR]). *Ends when* a meter stays stale past its wake.'},
          {mark: 'Today', note: '**A hot subscription deliberately not stepped.** Kimi reads hot by its month under Conversation view\'s Kimi Conductor; the step would move about 0.6 points an hour onto Claude, the scarcer subscription ([ap:MYTJDR]). *Ends when* Kimi\'s 95% projects within 3 days, or its month resets on 9 December.'},
          {mark: 'Today', note: '**Quick launches print the posture** of their seats since 20:03 UTC on 18 November (commit `9bf3535b`). *Ends when* that check changes.'},
          {mark: 'Today', note: '**Go and Command Code are banded from estimates** since the evening of 18 November (commit `776b38dc`), from our own calls at list prices. Open Design was too, until its real weekly meter arrived at about 21:40 UTC (commit `d538f79a`). *Ends when* Go or Command Code gets a real meter.'},
          {mark: 'Today', note: '**Every running program is governed, listed or not.** The reading marks an unlisted running one *governed at defaults*, a finished one *done, dormant*, and an `unlined` one not governed; the verdict-decider bake-off [ap:4WO61Y], never listed, reads *governed at defaults*. *Ends when* the reading\'s `governance` changes.'},
          {mark: 'Today', note: '**One writer keeps the status page.** `oc.sh allocator_queue`: a full launch adds its entry, a resume lifts a `release: resume` hold, and a seal or a quick program\'s done card removes the entry. Sample Swarm, MCI and the iPad rounds pane are on it as `unlined`. *Ends when* that writer changes.'},
          {mark: 'Today', note: '**One handoff so far, and it was by context.** Allocator-001 handed over in its 14:50 wake, at about 280K tokens (about 28% of its window), rather than cross 300K in the next ([ap:2I58BO], [ap:Z2LHDI]); Allocator-002 registered at 14:53. None since. *Ends when* the next handoff.'},
          {group: 'Not yet', sub: 'never happened so far', cat: 'al-layer'},
          {mark: 'Not yet', note: '**No `pause` has been sent, and no subscription closed.** Every line so far is `run`, with `closed: none`. No Conductor has yet obeyed a pause or moved a role off a closed subscription.'},
          {mark: 'Not yet', note: '**No login switch by the allocator.** Every proposal so far has been *stay*; Claude\'s new work has been on `work` since 08:29 UTC on 18 November, set before the allocator went live.'},
          {mark: 'Not yet', note: '**No planned spike, no mechanical edit of the status page by the allocator, no launching-fork question.** No spike written; the allocator has removed no entry or spike and lifted no hold; no launching fork has asked it for seed advice.'},
          {group: 'Not settled', sub: 'still open, with what would settle it', cat: 'al-once'},
          {mark: 'Not settled', note: '**Whether a Kimi or DeepSeek Conductor reads a line as meant:** the design\'s least-certain risk. So far, one reading test with DeepSeek playing a Conductor (it did nothing harmful and asked the right question; three phrases were fixed; *"one reading test is one data point, not a proof"*, [ap:N5V4W0] §2), and one live Kimi Conductor that applied a `run` line correctly ([ap:P2BJYD]: one primary line, nothing closed). No pause and no closed subscription has been sent yet, and no record yet shows a Conductor starting a role on a line\'s default seat. Settled by the first of each, read correctly.'},
          {mark: 'Not settled', note: '**Whether 10 Claude points a day is the right lane for you.** A constant in the code; the design said to look at it again after a week ([ap:FCRFQ6], decision 5).'},
          {mark: 'Not settled', note: '**Third\'s Claude extra usage is on**, against the ladders\' `wallets: off`: asked of the Manager at 18:33 UTC ([ap:IGLQ51]).'},
          {mark: 'Not settled', note: '**Unified archiving\'s restart** needs the Claude room Conversation view now uses; the allocator will raise it with the Manager when Claude cools or a reset makes room ([ap:MS6ARY]).'},
          {mark: 'Not settled', note: '**Whether a runaway\'s pause counts toward the fleet\'s eight lines a day.** Nothing settles it. The job page exempts it, like a wall, only from the 3 hours between lines to one program and from the dwell.'},
        ],
      },
      {
        id: 'al-old',
        aside: true,
        title: 'Old and new',
        sub: 'what is reused, what is gone, the solver',
        lead: [
          '**The allocator built until 17 November is closed** (program [ap:MDQ6N8]): a HiGHS solver over a week-long plan, a rule loop every 15 minutes, a cockpit screen, demand sections and correction commands. On 18 November one agent, one read-only script and a priced menu replaced it.',
        ],
        items: [
          {note: '**The live source separates reading, judgment and committed policy.** `oc.sh posture` reads Room, usage records and provider meters without deciding bands or login proposals. The standing allocator is declared in `config/standing_roles.toml`; `Allocator` owns the typed queue, ladders, holds and directives in `engine.sqlite3`.'},
          {note: '**Current allocator commands:** `keep` is the attested maintenance job; `actuate steer` commits an explicit versioned directive; `telemetry` reads recorded rates, speed, multipliers, costs or blocks; `pin`, `never`, `hold` and `set` delegate to the typed statement writer. `oc.sh allocator telemetry costs --since ‹day›` reads measured spend. The comparison below records the November design, not a current command synopsis.'},
          {table: {
            columns: ['Piece', 'Until 17 November', 'Now'],
            rows: [
              ['**Who decides**', 'A solver over a week-long plan; a rule loop every 15 minutes', 'One Opus agent about every 50 minutes, by default steps'],
              ['**What it optimizes**', 'The most finished work, counted higher the sooner, the higher in your queue and the better the seat', 'Nothing: it keeps each subscription near its pace, in your order'],
              ['**The meters and the usage database**', 'Sampled every 5 minutes', '**Reused** as they were'],
              ['**Burns over 1, 6 and 24 hours**', 'The pace report', '**Reused**, with an `until` cut for replays'],
              ['**The seat ladders page**', '`seat-ladders/1`', '**Reused**, unchanged'],
              ['**The queue page**', '`allocator-queue/1`', '**Extended**: the status page, `allocator-queue/2` (`words`, `note`, `hold` with why and `release:`, `unlined`, `spikes:`), kept by one writer, `oc.sh allocator_queue`: your overlay on every running program, not the gate'],
              ['**The `🎛️ ALLOCATOR` line**', 'A seat list per program', '**Reused**: now binding · default · advice; `closed:` added; `audit …` no longer sent'],
              ['**`oc.sh steer --allocator`**', 'The allocator\'s label', '**Reused**'],
              ['**Telemetry costs**', 'Prices on the cockpit', '**Reused** to price a start or a spike'],
              ['**Demand sections, class shares, patience, credits, the cockpit, `why`, `what-if`, the correction commands**', 'The old contract', '**Gone.** Your word reaches the agent as a message instead.'],
              ['**The Manager\'s quota loop and login switching**', 'The Manager', '**Stood down** while the allocator covers: one decider per budget'],
            ],
          }},
        ],
      },
      {
        id: 'al-commands',
        aside: true,
        title: 'Commands and files',
        sub: 'everything it runs on, by name',
        items: [
          {group: 'Commands', cat: 'al-command'},
          {table: {
            columns: ['Command', 'What it does', 'Who runs it'],
            rows: [
              ['`oc.sh posture`', 'Read-only Room, usage and provider facts. Options: `--json`, `--all`, `--at TIME`, `--db FILE`, `--queue-file FILE`, `--no-queue`. It decides no bands or login proposals.', 'The allocator; a launching fork; you'],
              ['`oc.sh allocator_queue show [PROGRAM] [--json]`', 'Read the committed queue, holds and spikes through Room. An absent value is not recorded.', 'The allocator; the Manager; you'],
              ['`oc.sh allocator_queue add` · `set` · `hold` · `lift` · `remove` · `move` · `spike add` · `spike remove`', 'Command families, not complete calls. Mutations commit atomically through the I-3 fenced Allocator, then publish a one-way display mirror. Required inputs and authority are checked; failures are reported. A new entry needs class and care; a hold needs program, reason and release. {{al-hold|Complete hold forms}}', 'An authorized caller with the actual program and choices'],
              ['`oc.sh standing holder allocator [--json]`', 'Read holder, process, deadline and stand-down facts from Room.', 'The Manager; the allocator; you'],
              ['`oc.sh standing hand-over allocator [--to SESSION] [--carry F]`', 'Seat a successor through the configured ladder, or adopt the named existing session.', 'An authorized standing-seat caller'],
              ['`oc.sh standing stop allocator`', 'Request close and record seat-number-scoped stand-down.', 'An authorized standing-seat caller'],
              ['`oc.sh usage`', 'Read the provider meters and usage evidence; no universal renewal command is implied.', 'The allocator; you'],
              ['`oc.sh allocator actuate steer "[ap:ROOT]" --decision D --expected-version V`', 'D is the actual decision JSON file; V is the current expected policy version. Commit that directive atomically with its Mail steer. A plain labeled steer is not a directive writer.', 'The allocator or primary holder'],
              ['`oc.sh steer --manager primary --asks --allocator --record --file F`', 'Ask the Manager from the actual file; choose `--writes` instead for an informational notice.', 'The allocator'],
              ['`oc.sh claude_accounts use LABEL` · `oc.sh chatgpt_accounts use LABEL`', 'Move new work to the actual selected login.', 'The allocator; the Manager on your word'],
              ['`oc.sh checkin` · `oc.sh ring --at +50m`', 'Refresh the holder\'s deadline; schedule its next pass as a Mail wake.', 'The allocator'],
              ['`oc.sh allocator telemetry costs --since ‹day›`', 'A program\'s measured spend an hour on one day: the price of a start.', 'The allocator'],
            ],
          }},
          {group: 'Files and timers', cat: 'al-format'},
          {table: {
            columns: ['Where', 'What'],
            rows: [
              ['`~/.local/state/opencode-companion/usage.sqlite`', 'The usage database: `quota_readings` (the meters), `calls`, `sessions`, `programs`.'],
              ['`usage-db-sample` (5 min) · `usage-db-build` (15 min)', 'The systemd timers: the meter sampler; the call loader.'],
              ['`engine.sqlite3`, read through Room', 'Standing seat, session, deadline, Mail, queue, holds, ladders and directive facts.'],
              ['`config/standing_roles.toml`', 'The allocator\'s Dock, template, ladder, row and per-pass instructions.'],
              ['`~/.config/opencode-companion/subscriptions.json`', 'Every login and plan.'],
              ['`config/allocator-providers.json`', 'Declared providers, models, subscription families, variants and background-work rows.'],
            ],
          }},
          {group: 'Pages', cat: 'al-once'},
          {list: [
            ['🎛️ ALLOCATOR Dock [ap:5HJ140]', 'Its session pages, each with its ⏱️ wake records: Allocator-001 [ap:Z2LHDI], Allocator-002 [ap:MS6ARY].'],
            ['The job page [ap:51IP7G]', 'The agent\'s whole instruction: every rule in *What it decides*.'],
            ['The status page [ap:153CP4]', 'Your order and your words.'],
            ['The seat ladders [ap:UM3CSW]', 'Your seats, role by role.'],
            ['The menu [ap:XSCRU6]', 'Prices at one decimal; the recipes a launching fork seeds from.'],
            ['Allocator lines [ap:1Z061L]', 'How a Conductor obeys a line.'],
          ]},
          {group: 'Code', cat: 'al-layer'},
          {list: [
            ['`scripts/oc_posture.py`', '`build_posture`: read-only Room, usage and provider evidence. No band, login-proposal or hold-release writer.'],
            ['`scripts/oc_allocator_queue.py`', '`run`, `edit`: the CLI over atomic `Allocator.apply_queue_edit`, followed by the display mirror.'],
            ['`scripts/engine/alloc/`', '`Allocator`: queue, hold, ladder and directive writes; `commit_directive_and_notify`, `apply_queue_edit`, `reconcile_step`, `on_program_sealed`, `release_on_resume`. Room supplies the reads; post-commit mirrors are display only.'],
            ['`scripts/usage_db_quota.py`', '`pace_report`, `_segments`, `_burns`.'],
            ['`scripts/oc_standing.py` · `scripts/oc_ring.py`', 'Standing holder and hand-over; check-in and scheduled Mail wakes. Recovery is job-owned.'],
            ['`scripts/oc_seat_posture.py`', '`choose_seat`, `read_ladders`, `closed_families`: declared ladders, exclusions, closures and live pool evidence, not band ranking.'],
            ['`scripts/oc_usage_ledger.py` · `scripts/oc_usage_opendesign.py`', 'Go\'s and Command Code\'s estimates; Open Design\'s real meter.'],
          ]},
        ],
      },
      {
        id: 'al-pages',
        aside: true,
        title: 'Historical pages and implementation',
        sub: 'the November comparison, with current ownership kept separate',
        lead: [
          '**Historical comparison, not current implementation.** The two tables below retain the November page and implementation comparison. They do not certify the pages\' current bytes or revive the old burns, bands, proposals or governance outputs. Read live instructions and current Room facts before an act.',
          '**Current owners:** `oc_posture.build_posture` reads provider, Room and spend evidence; `usage_db_quota.display_pace` is a separate latest-window display. `Allocator.commit_directive_and_notify` atomically writes a versioned directive and its Mail steer. Queue and ladder pages are one-way display mirrors, not managed-state readers. Missing automatic policy calculations remain unresolved.',
        ],
        items: [
          {group: 'The November live-page comparison', cat: 'al-once'},
          {table: {
            columns: ['Page', 'It says', 'The code, or the fact'],
            rows: [
              ['Job page §P4', 'Claude\'s ratio is *the programs\' own burn ÷ (line − the buffer)*.', 'The programs\' burn is the meter\'s burn × the programs\' share of Claude API dollars. No page says so; without it Claude would have read hot at 20:23 on 18 November instead of on line.'],
              ['Job page §P4', 'Bands Claude, ChatGPT, Kimi, GLM, Grok, *Go/DeepSeek* and *OpenRouter cash*.', 'Bands Claude, ChatGPT, Grok, Kimi, GLM, Ollama and Open Design from meters, and Go and Command Code from estimates; not OpenRouter.'],
              ['Job page §P4', 'A wall when every login *of the family* is within 3 points.', 'Per window kind; and a tie between windows goes to the primary window, which no page mentions.'],
              ['Job page §P4', 'A ChatGPT week whose clock has not started *has nothing expiring*, for the line.', 'Only the login proposal knows it; the line counts its room in full.'],
              ['Job page §P5d', 'Claude moves to *the login under 90% whose reset is soonest*.', 'That login also needs at least 10 points left to 95%.'],
              ['Job page §P5d', 'A switch it did not make stands six hours; a rescue at most once per reset.', 'Not in code: the allocator\'s own memory.'],
              ['Job page §1', 'A stale meter is *unknown, never room*.', 'True as its rule; the code still prints a band for it.'],
              ['Job page, *Why you exist*', 'Its list of plans.', 'It leaves out Ollama Cloud, Command Code and Open Design.'],
              ['Job page §6, *Starts*', '*For a long hold off the queue (MCI)*: tell the Manager when it is a good time to reconsider MCI.', 'MCI is on the status page as `unlined`: not a hold, and sent no line.'],
              ['Seat ladders [ap:UM3CSW], `pools:`', '`claude_reserve_points_a_day: 10`, `openrouter_dollars_a_day: 20`, `wallets: off`.', 'Read by no code. The 10 a day is a constant in `oc_posture.py`.'],
              ['Allocator lines [ap:1Z061L] §1', 'A line arrives as *Dan writes: … (relayed by Manager-Session-NNN)*, or *the allocator\'s own label once the steer tool has one*.', 'The label exists: *Seat allocator writes: … (from Seat allocator, not Dan)*.'],
              ['Allocator lines §7', 'Tell the Manager so the allocator can be set to match.', 'Current allocator hold and pin command families delegate to the typed statement writer. Use their actual required inputs and authority; a prose message alone is not that mutation.'],
              ['Manager instructions, *The allocator and the program status*', 'It *runs dry until you take it live*.', 'Live since about 14:40 UTC on 18 November.'],
              ['The menu [ap:XSCRU6]', '*A priced menu of 19 rows.*', '14 recipes and 5 modifiers.'],
              ['Allocator-002\'s wake records [ap:AIKX9G], [ap:MYTJDR], [ap:SI2V45]', 'Unlisted quick programs sit *on Dan\'s buffer*, in the lane outside the queue.', 'The code counts a quick program\'s Claude spend as programs\' burn, not your lane\'s.'],
            ],
          }},
          {group: 'The design pages, kept for history', cat: 'al-layer'},
          {table: {
            columns: ['Page', 'It says', 'The code, or the fact'],
            rows: [
              ['Posture design [ap:XGR7BU]; build contract [ap:R6D10A]', 'Claude\'s *line* less your 10-a-day buffer.', 'Only the ratio\'s divisor loses it; the LINE column prints the whole line.'],
              ['Posture design [ap:XGR7BU]', 'line = (aim − used) ÷ hours.', '`max(aim − used, 0) ÷ hours`: never below 0.'],
              ['Posture design [ap:XGR7BU]', 'The six-hour burn is *added*.', 'It was always in the pace report.'],
              ['Opus\'s allocator design [ap:CNAEPO]', 'Switch at 90% for Claude, 92% for ChatGPT.', '95% for both; 92% is the wall.'],
              ['Opus\'s allocator design [ap:CNAEPO]', 'Bands by *runway against its next refill: hot, on line or cool*.', 'Bands by ratio: cold, on line, hot, wall.'],
              ['Opus\'s allocator design [ap:CNAEPO]', 'The status page *moved to the Manager Sessions root*.', 'It was not moved (as the build contract says).'],
              ['Opus\'s allocator design [ap:CNAEPO]', 'Live *after about a dozen wakes and the split audit\'s GO*.', 'Live after 4 wakes, on the Manager\'s ruling (the build contract set no number).'],
            ],
          }},
        ],
      },
    ],
  }, {
    id: 'inbox',
    title: '📥 Inbox · Mail and Manager messages',
    columns: ['In plain words', 'Exactly', 'Who does it'],
    jump: true,
    glance: {
      title: 'At a glance',
      sub: 'explicit recipients, recorded custody and correlated answers',
      columns: ['Step', 'Who does it', 'When', 'What comes out'],
      rows: [
        {section: 'ib-reaches', kind: '1 · Choose the recipient', sub: 'the actual role or session', cells: [
          'The sender chooses the actual file, recipient and message kind.',
          'Bare `--manager` on steer addresses role:inbox; `--manager primary` addresses role:primary.',
          'One Mail message with its actual M number and recorded recipient.',
        ]},
        {section: 'ib-sorts', kind: '2 · Read the message', sub: 'core rows, not private item numbers', cells: [
          'The actual role:inbox holder, seated through the declared standing-role ladder.',
          'Read the actual input and its authority; a process or deadline reading is not proof of handling.',
          'A recorded message, authored response or explicit custody transfer.',
        ]},
        {section: 'ib-batch', kind: '3 · Transfer selected custody', sub: 'when the inbox chooses the real items', cells: [
          'The actual inbox holder calls inbox_agent relay.',
          'Only passed inbox messages belonging to that holder; ring-rooted items are not relayable.',
          'One Mail steer and structured Desk relay rows for the selected roots.',
        ]},
        {section: 'ib-answer', kind: '4 · Record the answer', sub: 'the original ask number', cells: [
          'The recipient answers an ask through `oc.sh room answer M-<n> --file A`.',
          'Steering delivery reaches the next supported native pause; explicit queue is a separate choice.',
          'A correlated answer, not a reply reconstructed from conversation text.',
        ]},
        {section: 'ib-today', kind: '5 · Check what happened', sub: 'read the actual owners', cells: [
          'Room reads seats, sessions, messages, answers and typed Desk records.',
          'After the act, inspect its receipt and current core facts.',
          'Publication, delivery, handling and an answer remain distinct facts.',
        ]},
      ],
      whyTitle: 'Why it works this way',
      why: [
        '**One authority for messages.** Mail owns the envelope and delivery attempts; Room reads the recorded facts. A displayed status is not an answer. {{ib-how|How it works}}',
        '**Keep custody explicit.** The inbox relay groups actual passed messages without a private batch log or a guessed recipient. {{ib-relay|Custody transfer}}',
        '**Keep authority explicit.** The inbox job page supplies its instructions; a relay does not grant a ruling or speak in another person\'s name. {{ib-sorts|Disposition and authority}}',
        '**Do not infer a redirect.** Read the actual holder and Mail state. Missing coverage is not permission to duplicate a send to the primary. {{ib-fallback|When no holder is known}}',
      ],
    },
    sections: [
      {
        id: 'ib-how',
        title: 'How it works',
        sub: 'one standing role, one Mail authority',
        lead: [
          '**The inbox is the holder of role:inbox.** Its declaration supplies the ladder and instruction pages; Room supplies the actual holder, session and messages. The model and coverage are readings, not defaults in this guide.',
          'The six inbox_agent verbs read status, attest the holder, show messages, read the queue or log, and explicitly relay custody to the Desk or primary. Mail owns delivery; it is not a transcript parser or a private disposition store.',
        ],
        cards: [
          {cat: 'ib-in', title: 'What reaches it', lines: [
              'Messages actually addressed to role:inbox. A bare steer Manager selector names that role; an explicit primary selector names role:primary. {{ib-reaches|What reaches it}}',
          ]},
          {cat: 'ib-sort', title: 'What it does itself', lines: [
              'Read the actual input, follow its assigned authority and use the recorded answer or custody owner. Do not substitute a private item state for those records. {{ib-sorts|Disposition and authority}}',
          ]},
          {cat: 'ib-answer', title: 'What it never does', lines: [
              'A custody transfer is not a grant, a ruling or proof of completion. No status word supplies missing authority or makes the inbox the primary.',
          ]},
        ],
        items: [
          {group: 'Read, transfer, answer', sub: 'templates; replace each placeholder with the actual fact', cat: 'ib-batch'},
          {code: [
            'oc.sh inbox_agent show M-<n> --json',
            'oc.sh inbox_agent relay --to primary --items M-<a> --key KEY --file F',
            '# The answerer uses the original ask M number, not the relay message number.',
            'oc.sh room answer M-<n> --file A',
          ]},
          {group: 'Who does what', sub: 'code, the inbox, the primary, or you', cat: 'ib-answer'},
          {table: {
            columns: ['What', 'Who', 'How'],
            rows: [
              ['Address and kind', 'The sender', 'The actual CLI selector, file and caller-chosen kind determine the envelope.'],
              ['Delivery', 'Mail and its native adapter', 'Recorded attempts and outcomes; ordinary steering reaches the next supported native pause.'],
              ['Inbox custody transfer', 'Desk.record_inbox_relay', 'One transaction records the selected roots and commits one relay steer.'],
              ['An answer', 'The answerer through room answer', 'An explicit answer to the original ask, with its own Mail receipt.'],
              ['Standing lifecycle', 'The standing-seat owner', 'Holder reads, hand-over and stop use actual seating facts. Recovery is an attested job act.'],
            ],
          }},
        ],
      },
      {
        id: 'ib-reaches',
        title: 'What reaches it',
        sub: 'explicit recipients, not coverage-based routing',
        lead: [
          '**Read the actual Mail recipient.** On steer, bare `--manager` and the current or inbox values address role:inbox; `--manager primary` addresses role:primary; `--manager desk` addresses role:desk. These selectors do not switch according to a private coverage state.',
        ],
        items: [
          {group: 'It takes', cat: 'ib-in'},
          {
            id: 'ib-r-program', cat: 'ib-in', name: 'A program\'s message to the Manager', toc: 'A program\'s message', cmd: 'oc.sh steer --manager --asks --file F',
            in: 'What a Conductor, a worker or a helper sends the Manager: a question, a report, a handoff, a request for a grant.',
            lives: 'Use the actual file and caller-chosen kind. Non-Manager callers may send asks only to Manager targets; admission uses the recorded caller and current seats.',
            back: '**Code** resolves the explicit recipient and checks admission.',
            fields: [
              ['How it arrives', 'The actual M number, sender and delivered body come from Mail. The body is not parsed to invent identity or policy.'],
              ['What the sender gets', 'The actual commit and delivery observations. Neither alone proves handling or an answer.'],
              ['A question', 'Use an ask and keep its original M number. The recipient records the answer through room answer; chat prose alone is not the answer relation.'],
            ],
            fine: [
              '- The Manager admission owner applies the actual caller\'s kind and length rules; detail goes by handle.',
              '- Code: `oc_steer._resolve_target`, `manager_admission`, `oc_ask._resolve_target` and core Mail.',
            ],
          },
          {
            id: 'ib-r-allocator', cat: 'ib-in', name: 'The allocator\'s notices', cmd: 'oc.sh steer --manager primary --asks --file F',
            in: 'The Seat allocator\'s notice to the Manager: a start worth making, a wall, a login moved, a program stuck.',
            lives: 'The explicit primary selector addresses role:primary. A role label in prose does not override the envelope or admission.',
            back: '**The sender** chooses the actual route.',
            fields: [
              ['Inbox instead', 'An explicit `--manager inbox` addresses role:inbox. Read the actual receipt rather than infer a reroute.'],
              ['Authority', 'The message reports the actual allocator facts and ruling; the recipient is not derived from its text.'],
            ],
          },
          {
            id: 'ib-r-finish', cat: 'ib-in', name: 'A program finishing',
            in: 'A quick or full program\'s Conductor stopping: a clean finish, a HALT, a PARTIAL, a stop without a Result or a HALT, or gone.',
            lives: 'Use the start\'s actual input-correlated ring and the worker\'s covering stop. Inspect the Result and core session facts; a stopped process is not a completed deliverable.',
            back: '**The launch and ring owners** record the wake; the recipient judges the Result.',
            fields: [
              ['Ring identity', 'Use only the actual input M number printed by the start or follow-up send. Do not derive it from a session id or invent it when absent.'],
              ['A fork\'s own call', 'Read the start\'s actual covered ring receipt; do not create a duplicate merely because delivery or handling is still pending.'],
              ['Automatic classification', 'Automatic stop-to-batch routing and finish classification are not established by a completion ring. Their intended behavior remains unresolved without its own current owner.'],
            ],
            fine: [
              '- `oc.sh ring --on M-<n>` addresses an actual input; a ring is not proof of a correlated answer.',
              '- Code: `scripts/oc_ring.py`, core `messages.evaluate_wake` and the actual launch receipt.',
            ],
          },
          {
            id: 'ib-r-checkin', cat: 'ib-in', name: 'Its check-in and watch assignment', toc: 'Its check-in', cmd: 'oc.sh checkin',
            in: 'The actual holder\'s supervised check-in, distinct from an authored watch assignment.',
            lives: 'Checkin refreshes the recorded supervision deadline. A deadline is not proof that program health or quota was checked.',
            back: '**The holder** reports its actual work; Room reads the deadline.',
            fields: [
              ['Who is the watch', 'Use the actual assigned instructions and recorded session. Automatic inbox substitution based on a page tag is not established here.'],
              ['A scheduled wake', 'An actual `oc.sh ring --at TIME` records its chosen wake. The deadline and that timer are different records.'],
            ],
            fine: [
              '- Automatic watch coverage and finding-to-batch scheduling remain unresolved; no page tag or process observation supplies the missing owner.',
              '- The protected job page [ap:Z08PJ3] remains an instruction source, not proof that every described automation has an executable caller.',
            ],
          },
          {
            id: 'ib-r-replies', cat: 'ib-in', name: 'Replies to the primary', small: true,
            in: 'A program answering something the primary sent it directly.',
            lives: 'For an ask, answer its original M number with room answer. For another send, choose its actual recipient and kind; do not treat a suggested reply route as answer correlation.',
            back: '**The answerer** records the answer; Mail owns delivery.',
          },
          {
            id: 'ib-r-inbox', cat: 'ib-in', name: 'A word to the inbox itself', small: true, cmd: 'oc.sh steer --manager inbox --writes --file F',
            in: 'The primary telling the inbox something about its own work.',
            lives: 'Addresses role:inbox. The actual admitted caller chooses the kind and file; the core recipient and wake rules decide delivery.',
            back: '**The primary** sends it; the inbox does what it says.',
          },
          {group: 'Still straight to the primary', cat: 'ib-answer'},
          {table: {
            columns: ['What', 'Where it goes', 'Why'],
            rows: [
              ['Your own words to the Manager', 'The primary, as always', 'You talk to the Manager; the inbox takes only what programs send.'],
              ['`--manager primary`', 'role:primary', 'Explicit argument resolution; no allocator exception is inferred.'],
              ['A Manager\'s own bare `--manager`', 'role:inbox', 'The same explicit selector resolution; Manager status does not change it.'],
              ['A fork\'s completion', 'The actual ring recipient', 'Read the start receipt and its input-correlated wake.'],
              ['An ask answer', 'The original ask\'s sender', 'The answer relation, not a transcript label, supplies correlation.'],
            ],
          }},
        ],
      },
      {
        id: 'ib-sorts',
        title: 'Disposition and authority',
        sub: 'authored work is not a private state machine',
        lead: [
          '**Read the message and its assigned authority.** The job page [ap:Z08PJ3] and launch template [ap:MUYUJ9] remain the role\'s instructions. Core delivery state, answer state and Desk custody are separate facts.',
          'Automatic halt disposition, timed private settlement and classification by message text are not established by the current inbox CLI. Preserve that intended work as unresolved; do not add a compatibility route or assume a policy flag.',
        ],
        items: [
          {group: 'Use the actual owner', cat: 'ib-sort'},
          {
            id: 'ib-s-done', cat: 'ib-sort', name: 'Bookkeeping and handling',
            in: 'An acknowledgement, a report that needs no reply, a progress note, a record-only report, a queue confirmation.',
            lives: 'Record actual authored work and the covering stop for the actual input. A Mail row becoming passed is delivery, not a finding that no answer is needed.',
            back: '**The inbox**, by its job page.',
            fields: [
              ['Unsure', 'Keep the unresolved question and its owner explicit; do not invent a disposition writer.'],
              ['A finish', 'Read the actual Result and covering stop. Automatic finish classification remains unresolved here.'],
            ],
          },
          {
            id: 'ib-s-reply', cat: 'ib-sort', name: 'Answer it from the record', small: true, cmd: 'oc.sh room answer M-<n> --file A',
            in: 'An actual ask it is authorized to answer from the record.',
            lives: 'Use the original ask number and actual answer file. The answer is recorded as the caller\'s answer, not the primary\'s words.',
            back: '**The inbox**; never a ruling.',
          },
          {group: 'A halt its bar clearly answers', cat: 'ib-sort'},
          {
            id: 'ib-s-halt', cat: 'ib-sort', name: 'A halt and its authority', toc: 'A clear halt',
            in: 'A program\'s HALT or question that its [[halt bar]] clearly answers.',
            lives: 'Read the actual delegation and ruling owner. A job-page halt bar does not supply a missing executable disposition or grant a caller another role.',
            back: '**The authorized decision owner**, with the actual record.',
            fields: [
              ['The bar', 'The protected job page [ap:Z08PJ3] supplies its substantive instructions; this guide does not amend Dan\'s delegation.'],
              ['What the program does', 'Act on an actual authorized answer or ruling, not an inferred inbox classification.'],
            ],
            fine: [
              '- Automatic halt disposition remains unresolved without a verified current owner. Core Mail and Desk records are not a private ruled log.',
            ],
          },
          {group: 'Explicit custody', cat: 'ib-batch'},
          {
            id: 'ib-s-hold', cat: 'ib-batch', name: 'Transfer selected messages', cmd: 'oc.sh inbox_agent relay --to primary --items M-<a> --key KEY --file F',
            in: 'Anything in doubt: a question, a request for a grant or a permission, a HALT the bar does not clearly answer, a handoff asking for a successor, an act only the primary does (a launch, a seal, a restart, a login), the allocator\'s notices.',
            lives: 'Choose actual passed inbox messages, a destination and an idempotency key. The optional body file is authored explicitly; code does not derive a recommendation from a transcript.',
            back: '**The inbox holder** calls Desk.record_inbox_relay.',
            fields: [
              ['What the recipient reads', 'The actual relay body and its recorded source roots. Read original messages when their facts or authority matter.'],
            ],
          },
          {
            id: 'ib-s-urgent', cat: 'ib-batch', name: 'Urgency and routing', toc: 'Urgent',
            in: 'An actual urgent condition or decision that needs the responsible recipient.',
            lives: 'Use the actual recipient and supported Mail send act under the caller\'s authority. A phrase such as HALT, a program wait mark or a queue class does not itself prove an automatic route.',
            back: '**The responsible sender and Mail owner**, from recorded facts.',
            fields: [
              ['Automatic escalation', 'The intended urgent classifier and fallback policy are not established here. Do not infer them from body text or silently replace them with a second delivery route.'],
              ['Supervision', 'Read actual unit notices, deadlines, Mail attempts and process facts. Their owners do not prove an inbox batch was formed or handled.'],
            ],
            fine: [
              '- Missing policy or custody is not a default. Keep the intended unresolved feature visible rather than infer a compatibility path.',
            ],
          },
          {group: 'Never', cat: 'ib-answer'},
          {list: [
              ['Infer authority', 'A message label, relay or process observation is not a ruling or a grant.'],
              ['Speak for another caller', 'Keep Dan\'s actual words, the decision owner and the relay sender distinct.'],
              ['Infer completion', 'Read the Result, covering stop and answer records independently.'],
              ['Invent a writer', 'An absent disposition, watch or scheduling owner stays unresolved.'],
          ]},
        ],
      },
      {
        id: 'ib-batch',
        title: 'Grouping and scheduled work',
        sub: 'explicit relay groups; automation remains a separate feature',
        lead: [
          '**The inbox holder can group actual messages in one custody relay.** An automatic batch window, automatic finish classification, watch coverage and transcript-driven answer fan-out are not established by that act. They remain intended features needing their own current owners, not features removed by this guide.',
        ],
        items: [
          {
            id: 'ib-b-window', cat: 'ib-batch', name: 'A scheduled window',
            in: 'How long held messages wait to go to the primary together.',
            lives: 'An actual ring records its chosen schedule; inbox_agent log --window T selects the exact at:T wake. Neither creates an automatic grouping policy.',
            back: '**The actual scheduling and custody owners**, separately.',
            fields: [
              ['Policy', 'No fixed duration or automatic window opener is established here. Missing policy remains not known.'],
              ['Read the actual rows', '`oc.sh inbox_agent log --window T --json` reads the exact scheduled messages, not a private batch-event history.'],
            ],
            fine: [
              '- No unreadable-policy default, transcript parser or private batch timer supplies the missing feature.',
            ],
          },
          {
            id: 'ib-b-urgent', cat: 'ib-batch', name: 'Urgency is a separate fact',
            in: 'The actual escalation and responsible recipient.',
            lives: 'Ordinary steering uses the next supported native pause. Explicit queue is a delivery choice, not an inferred urgency class or a private batch mode.',
            back: '**Mail**, using the actual envelope.',
          },
          {
            id: 'ib-b-message', cat: 'ib-batch', name: 'What the primary reads',
            in: 'One message, labelled as the inbox\'s own.',
            lives: 'The relay\'s actual body, original message roots and sender. An optional body file is explicit authored text; without it the owner writes a source-root summary.',
            back: '**Desk.record_inbox_relay** commits the relay and custody rows.',
            fields: [
              ['Handling', 'A passed relay proves delivery, not that its recipient handled every source message.'],
              ['Answer', 'The original ask requires its own correlated answer; the relay message id does not replace it.'],
              ['Recorded', 'Core messages and typed Desk relay rows, read through Room. Authored Workflowy records are separate from those facts.'],
            ],
            fine: [
              '- Missing automation stays unresolved; there is no compatibility route through conversation scraping or a second inbox log.',
            ],
          },
        ],
      },
      {
        id: 'ib-answer',
        title: 'How the primary answers',
        sub: 'one recorded answer to the original ask',
        lead: [
          '**An ask is answered through `oc.sh room answer M-<n> --file A`.** Use the original ask M number and actual answer file. The command records the answer relation and sends Mail; it does not scrape a conversation reply or interpret an answer-line grammar.',
        ],
        items: [
          {group: 'Answer and authority', cat: 'ib-answer'},
          {
            id: 'ib-a-writes', cat: 'ib-answer', name: 'An answer', cmd: 'oc.sh room answer M-<n> --file A',
            in: 'The primary\'s words to the program that asked.',
            lives: 'The actual caller records its own answer to the original ask. Read the answer receipt and current Mail state.',
            back: '**The answerer** writes; **Mail** delivers.',
            fields: [
              ['To whom', 'The answer owner uses the original ask relation. Do not infer an alternate program or worker from prose.'],
              ['Recorded', 'Core reply_to and answer records; when the ask has a record AP, the command appends there after commit.'],
            ],
          },
          {
            id: 'ib-a-rules', cat: 'ib-answer', name: 'A ruling of its own',
            in: 'The primary ruling in its own name, under a delegation you recorded.',
            lives: 'Use the actual delegation and ruling owner. A correlated answer does not create a delegation or impersonate another caller.',
            back: '**The authorized ruling owner**.',
          },
          {
            id: 'ib-a-dan', cat: 'ib-answer', name: 'Your ruling, relayed',
            in: 'A ruling of yours the primary passes on: your words, quoted, and at most one plain sentence of what they decide.',
            lives: 'Keep your exact words and their source distinct from the sender\'s interpretation. The Mail sender remains the actual caller.',
            back: '**You** rule; the actual caller relays the record.',
            fields: [
              ['Its own reading', 'Label an interpretation as the caller\'s reading, not Dan\'s words; cite the actual ruling record.'],
              ['Delivery', 'A label in the body is not sender authentication or a substitute for an explicit Mail act.'],
            ],
          },
          {
            id: 'ib-a-noted', cat: 'ib-answer', name: 'Noted', small: true,
            in: 'Nothing to send: the primary has read it.',
            lives: 'Record the actual handling act. A chat acknowledgement alone neither closes another ask nor writes Desk custody.',
            back: '**The primary**.',
          },
          {
            id: 'ib-a-hold', cat: 'ib-answer', name: 'Not now', small: true,
            in: 'Keep the items for later.',
            lives: 'Keep the unresolved work and owner explicit. No automatic retry window or private hold state is established by a chat line.',
            back: '**The primary**.',
          },
          {group: 'Correlation', sub: 'read actual records', cat: 'ib-batch'},
          {
            id: 'ib-a-guard', cat: 'ib-batch', name: 'The actual answer relation', toc: 'Correlation',
            in: 'What makes an answer belong to an ask.',
            lives: 'Core reply_to and active_answer_for identify the recorded answer. Observation is separate from sending, and delivery is separate from handling.',
            back: '**Core Mail**, read through Room.',
            fields: [
              ['No answer', 'Report the actual unanswered state. Do not parse chat prose or invent a reply.'],
              ['Observation', 'An ask can observe with explicit --wait or reattach with --wait-on using the actual ask number.'],
              ['A failed observation', 'Read the existing message before retrying a send; an observer ending is not proof that nothing committed.'],
            ],
            fine: [
              '- Code: `oc_room._mail_answer`, `oc_ask` and Room.active_answer_for. The current send path does not use a transcript answer parser.',
            ],
          },
        ],
      },
      {
        id: 'ib-relay',
        title: 'Inbox custody relay',
        sub: 'selected source roots, one Mail message',
        lead: [
          '**The inbox relay transfers selected custody to role:desk or role:primary.** It is not answer fan-out. The actual role:inbox holder supplies passed messages, a destination and a key; Desk.record_inbox_relay commits one Mail steer and structured source-root rows.',
        ],
        items: [
          {table: {
            columns: ['Fact', 'Current owner'],
            rows: [
              ['Caller', 'I-3 attestation and actual role:inbox holder membership.'],
              ['Sources', 'Messages addressed to role:inbox in state passed, with passed_to equal to this holder; duplicate roots are checked and ring-rooted items are refused.'],
              ['Destination', 'The caller chooses desk or primary; code records that exact role.'],
              ['Body', 'The actual optional file, or the owner\'s source-root summary; no inferred recommendation or transcript parsing.'],
              ['Idempotence', 'The key is namespaced by destination. Matching repeats return the existing relay; different roots or body give relay_key_mismatch.'],
              ['Custody conflicts', 'already_answered and already_relayed identify existing records. Inspect them instead of duplicating the act.'],
            ],
          }},
          {
            id: 'ib-l-label', cat: 'ib-relay', name: 'Sender and custody',
            in: 'Who decided, and who carried it.',
            lives: 'The relay sender is the actual inbox caller. Source roots and desk_relays record custody; a primary-sounding body label does not change the sender.',
            back: '**Core Mail and typed Desk rows**.',
            fields: [
              ['Template', '`oc.sh inbox_agent relay --to desk --items M-<a>,M-<b> --key KEY --file F`; choose actual messages, key and file.'],
              ['Readback', 'Read the returned relay_message_id, roots and created flag, then the actual core message and custody records.'],
            ],
            fine: [
              '- Code: `oc_inbox_agent.relay` and `engine.desk.store.Desk.record_inbox_relay`; not a transcript parser.',
            ],
          },
          {
            id: 'ib-l-own', cat: 'ib-relay', name: 'The inbox\'s own words', small: true,
            in: 'Its actual authored message, answer or custody summary.',
            lives: 'The sender remains the actual caller. An answer uses the original ask number; custody transfer uses selected source roots. Neither manufactures a ruling.',
            back: '**The inbox**.',
          },
        ],
      },
      {
        id: 'ib-fallback',
        title: 'When no holder is known',
        sub: 'read facts; do not infer a fallback',
        lead: [
          '**A missing or unreadable holder is not an automatic redirect.** Read Room seat, session and Mail facts. Bare steer Manager selection still names role:inbox; changing the recipient is an explicit caller act, not a consequence inferred from a status word.',
        ],
        items: [
          {table: {
            columns: ['Reading', 'What it proves', 'What it does not prove'],
            rows: [
              ['held', 'Room records a holder; read its session and process separately.', 'Handling, answers or batch progress.'],
              ['no_holder', 'No session currently holds that seat.', 'An alternate recipient or a successful send elsewhere.'],
              ['not known', 'The particular read or process observation is unavailable.', 'Gone, stopped, recovered or safe to duplicate.'],
              ['Stand-down', 'The recorded seat-number-scoped standing fact.', 'A private fallback policy or custody transfer.'],
            ],
          }},
          {text: [
            '**Existing Mail stays with its actual core records.** Read the current message and any carry, answer or custody relation before a new act. Queue output is not a private hold ledger.',
            '**Lifecycle is separate.** Use the declared standing hand-over and stop doors; recovery belongs to its attested job. Do not infer that moving a seat proves the predecessor process is gone.',
            '**Directory output is a projection.** Read the current seats, deadlines and stand-down facts; it does not choose another recipient for an existing message.',
          ]},
        ],
      },
      {
        id: 'ib-start',
        title: 'Starting and checking it',
        sub: 'the start line, its status, oc.sh managers, its history in the App',
        lead: [
          '**The Manager starts the inbox with you; then it is checked like the allocator.** Holder and status reads show seating and process facts. Core Mail history shows actual messages, not proof of their disposition. The App exposes its own standing-role status and History views.',
        ],
        items: [
          {group: 'Start and check', cat: 'ib-you'},
          {
            id: 'ib-c-start', cat: 'ib-you', name: 'Start it', cmd: 'oc.sh standing hand-over inbox',
            in: 'Starts the next Inbox-NNN, or the first, on a new page of its own.',
            lives: 'Starts and seats a successor through the inbox\'s declared ladder, or adopts the actual session named by `--to SESSION`. Seat choice uses declared eligibility and pool facts, not a guessed model or a band-based fallback.',
            back: '**The Manager**, with you.',
            run: [
              'bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh standing hand-over inbox',
              'oc.sh standing holder inbox --json',
            ],
            fields: [
              ['Declaration', '`config/standing_roles.toml` supplies the Dock, template, ladder, usage row and instructions. Its protected job page [ap:Z08PJ3] and launch template [ap:MUYUJ9] remain the role\'s instruction sources.'],
              ['First bind', 'The first bind of the seat requires `--number N`, with the actual chosen initial number. Later hand-overs advance the recorded seat number and refuse an explicit number.'],
              ['Its first turn', 'Read the assigned instructions, run `oc.sh checkin`, and confirm `oc.sh standing holder inbox`. Queue and message readers expose actual core rows, not inferred batch progress.'],
              ['One holder', 'Core seating compares the actual predecessor and generation, seats the successor and carries eligible messages. Do not infer that an old session is gone merely because the seat moved.'],
            ],
            fine: [
              '- `--agent AGENT` explicitly chooses a fresh-start agent. `--carry F` reads the actual carry file; `--to SESSION` adopts an existing session and cannot be combined with `--agent`. `--dry-run` validates and prints a plan without starting or writing.',
              '- Follow the holder\'s recorded context target; no model window or target is inferred from an old session.',
              '- Code: `oc_standing.hand_over`, core `sessions.seat` and the shared seat-start owner. Read the actual hand-over receipt and Room holder afterward.',
            ],
          },
          {
            id: 'ib-c-status', cat: 'ib-you', name: 'Is it covering?', cmd: 'oc.sh inbox_agent status',
            in: 'The recorded inbox holder, its process observation and its display-only check-in deadline.',
            lives: '`held` or `no_holder`. Process `alive`: exit 0; `not known`: exit 3; `gone` or a close request: exit 4; no holder: exit 5. These are not batch or answer-completion states.',
            back: '**Code**, through `Room.seat`, `Room.session` and `Room.deadline`.',
            runLabel: 'Read the actual facts',
            run: [
              'oc.sh inbox_agent status --json',
              'oc.sh standing holder inbox --json',
            ],
            fields: [
              ['In the App', 'Programs → Standing agents reads Room directly and formats covering, stopped or unknown. It is a display projection, not the CLI\'s raw status vocabulary. ▤ (phone Chat ›) uses the holder\'s recorded engine to open its conversation.'],
              ['Every standing role', '`oc.sh standing holder --json` reads current holders, process observations, deadlines and stand-down facts. It does not apply a private heartbeat grace period.'],
              ['JSON', '`seat`, `status`, `holder`, `seat_number`, `engine`, `process`, `close_requested_at` and `deadline`. A missing deadline is not recorded; it is not an inferred wake.'],
              ['Authority', 'A process observation is not proof that an input was handled, an answer recorded or custody transferred. Read those facts from their actual core records.'],
            ],
          },
          {
            id: 'ib-c-managers', cat: 'ib-you', name: 'Beside everything else', cmd: 'oc.sh managers',
            in: 'The Manager directory: who takes what.',
            lives: 'The standing seats projection reports held, no_holder or not_known, holder identity, process, deadline and stand-down facts. It does not certify watch coverage or select a fallback recipient.',
            back: '**Code**, through Room and the declared projection owners.',
            fields: [
              ['JSON', '`oc.sh managers --json` carries seats, dan_waits, sub_sessions, you_may_steer, open_sessions and separate service readings. Admission and program wait marks are not proof of handling.'],
              ['Authority', 'Read the actual seat and message records for an act; no directory label creates a delivery policy or an answer.'],
            ],
          },
          {group: 'What it did', cat: 'ib-record'},
          {
            id: 'ib-c-log', cat: 'ib-record', name: 'Its history', cmd: 'oc.sh inbox_agent log',
            in: 'The newest core messages addressed to role:inbox, with their own states and metadata.',
            lives: 'Default: 50 newest rows with no implicit time window. `--since 2h` selects a lower bound; `--limit N` accepts 1 to 500; `--window T` selects the exact scheduled at:T wake. `-v` includes bodies and metadata; `--json` returns the rows.',
            back: '**Code** reads `Room.messages` in one snapshot; it does not build a private event ledger.',
            runLabel: 'Read or explicitly publish',
            run: [
              'oc.sh inbox_agent log --since 2h --limit 50 --json',
              'oc.sh inbox_agent log --window T -v',
              'oc.sh inbox_agent log --since 2h --publish --parent "[ap:PARENT]"',
            ],
            fields: [
              ['States', 'waiting, passing, passed, not known and returned are Mail states, not proof of a ruling or answer. The log merges the newest bounded rows across them.'],
              ['In the App', 'Programs → Standing agents → Inbox → History reads core Mail through standing_agents. Its Items, Batches and Log views are not proof that private batch-event shapes exist in that response.'],
              ['In Workflowy', '`--publish --parent "[ap:PARENT]"` captures the rendered selected rows under the actual explicit parent. This is an explicit publication act, not an automatic per-batch copy.'],
              ['What the queue reads', '`oc.sh inbox_agent queue --json` exhausts waiting, passed and not known rows through keyset paging. `oc.sh inbox_agent show M-<n> --json` reads the actual named message.'],
              ['Authority', 'Core messages in engine.sqlite3, read through Room. A chosen limit is a bounded selection, not an exhaustive history claim.'],
            ],
          },
          {
            id: 'ib-c-desk', cat: 'ib-record', name: 'The Desk\'s decisions', cmd: 'oc.sh desk history --since 24h',
            in: 'The [[Desk]] rulings recorded in the core store, newest first, whatever their outcome.',
            lives: 'In the App: **View ⋯ → ⚖️ Desk decisions**, on the desktop and the phone. A Desk message in the conversation shows a compact title wrapping to three lines per ruling: **ℹ️** information, or **✋** only for an active card that is yours to decide, its program and **View ↗**. One tap opens its whole card, scrolled to and highlighted. Any `DR-YYYYMMDD-NNN` id in a Manager reply opens it too. The Manager receives the whole stamped record; source Copy stays exact. In View, **✋** waits on you, **ℹ️** reached the Manager with no decision needed, **☑️** was decided without being sent there, **Sent to you** filters by that routing rather than delivery, and an orange ring on **ℹ️** in either view means worth your attention, still no decision needed. Under the question, **💡 What is being asked** opens the report’s plain-words lead (closed by default), or a quiet line says when it started or why it did not; the top right offers **Report ↗** in a new tab, **⏳** while writing, or **Generate report** for any card without one, which starts it without confirmation, refreshes the card and keeps any refusal in that quiet line.',
            back: '**Code** reads Room.desk_history; nothing here changes a ruling.',
            fields: [
              ['Filters', 'The window (hour, 6 hours, day, week, all), outcome (settled, going ahead, decided, a card for you, to the Manager, parked, returned), and under **More** the state, program, evidence and words. A direct ruling link clears filters that would hide it.'],
              ['The levels', 'A ruling is always L5 (*a proxy ruling · Not Dan*). Beside it, one badge per [[evidence level]] it rests on, with its count: green **L1 · Dan\'s own words**, then L2 to L6, and the facts apart; *none of Dan\'s own words* when its quotations are all below L1. Its fold lists each grill note with its own badge, **✓ verified** and when the words were said. A ruling with no such data shows no badge.'],
              ['Evidence filter', '*Rests on Dan\'s own words (L1)*, *Quoted words below L1 only*, or *No quoted words* (facts, or nothing).'],
              ['Overrule', '`oc.sh desk overrule DR-…`, for you or the Manager to run; the view only shows it. A returned, overruled or wiped ruling has none.'],
              ['Authority', 'Core Desk rows, hydrated through Room.desk_history. Exported nexus-data records are not the live query authority. The CLI history command reads the selected window or exact id through Room; a bounded window is not all history.'],
            ],
            fine: [
              '- The App reads the core cursor to its end for the selected window or exact id on every request, with no cache or CLI child. ↻ is the same live read. An unreadable store is reported by name.',
              '- Code: `scripts/oc_desk.py` (`cmd_history`, through Room.desk_history); `transcription-pane/desk_history.py`; `static/desk-history.js`.',
            ],
          },
          {
            id: 'ib-c-stop', cat: 'ib-you', name: 'Stop or replace it', small: true, cmd: 'oc.sh standing stop inbox',
            in: 'An explicit standing-seat stand-down, or a hand-over to a successor.',
            lives: '`oc.sh standing stop inbox` calls core request_close for the holder, records seat-number-scoped stand-down and requests its engine stop. To replace the holder, use `oc.sh standing hand-over inbox --carry F` with the actual carry file. The recorded seat, session and Mail facts determine what remains; do not infer routing from an old status label.',
            back: '**The Manager**; the inbox at its own handoff.',
            fine: [
              '- Recovery belongs to the attested job:oc-standing-recover. A caller does not run that job by hand or infer recovery from an absent process.',
            ],
          },
        ],
      },
      {
        id: 'ib-today',
        title: 'Where it stands',
        sub: 'holder, delivery and unresolved automation are separate',
        lead: [
          '**Read the actual holder and message records.** `oc.sh standing holder inbox --json` reads seating; `oc.sh inbox_agent status --json` adds the process and display deadline. App covering, stopped or unknown labels are its display projection, not private batch states.',
        ],
        items: [
          {table: {
            columns: ['Question', 'Read', 'Boundary'],
            rows: [
              ['Who holds it?', 'Room.seat and Room.session', 'No holder or not known does not prove a primary redirect.'],
              ['Was a message handled?', 'Actual input, covering stop, answer and custody records', 'A passed Mail state alone is delivery, not handling.'],
              ['Who recovers a holder?', 'Standing-seat and supervision records', 'Recovery belongs to the attested job; it is not a caller-run workaround.'],
              ['What automation is unresolved?', 'The actual current owner and its contract', 'The automatic batch window, watch coverage, halt disposition and automatic finish classification are not established by these readers.'],
            ],
          }},
          {note: '**Keep the gaps explicit.** The intended automation above remains unresolved; no compatibility route, transcript parser or inferred policy replaces it. Use only the actual supported acts and preserve their receipts. {{ib-start/ib-c-start|Start it}}'},
        ],
      },
      {
        id: 'ib-commands',
        aside: true,
        title: 'Commands, pages and code',
        sub: 'everything it runs on, by name',
        items: [
          {group: 'Commands', cat: 'ib-you'},
          {table: {
            columns: ['Command', 'What it does', 'Who runs it'],
            rows: [
              ['`oc.sh standing hand-over inbox [--carry F] [--to SESSION]`', 'Seat a fresh successor through the declared ladder or adopt the actual existing session. The first bind requires --number N; later hand-overs advance the recorded number.', 'An authorized standing-seat caller'],
              ['`oc.sh standing stop inbox`', 'Request the holder\'s close and engine stop, and record stand-down.', 'An authorized standing-seat caller'],
              ['`oc.sh standing holder [inbox] --json`', 'Read the selected role, or every standing role, from Room.', 'The Manager; the inbox; you'],
              ['`oc.sh inbox_agent status --json`', 'Read held or no_holder, holder identity, process, close request and deadline. {{ib-c-status|Exact exit meanings}}', 'Anyone'],
              ['`oc.sh inbox_agent beat [--json]`', 'Attest that the actual caller holds role:inbox. It is a read, not a heartbeat write.', 'The inbox holder'],
              ['`oc.sh inbox_agent show M-<n> --json`', 'Read the actual named core message.', 'Anyone'],
              ['`oc.sh inbox_agent queue --json`', 'Read every waiting, passed and not known role:inbox row through bounded paging.', 'Anyone'],
              ['`oc.sh inbox_agent log [--since SPEC] [--limit N] [-v] [--json]`', 'Read bounded newest-first core messages. Explicit publication adds --publish --parent "[ap:PARENT]"; an exact scheduled wake uses --window T.', 'Anyone reading; the explicit publisher for a capture'],
              ['`oc.sh inbox_agent relay --to desk|primary --items M-<a>,M-<b> --key KEY [--file F]`', 'Synopsis: choose the actual destination, passed inbox messages and idempotency key. Delegate structured custody through Desk.record_inbox_relay, not a transcript answer parser.', 'The actual inbox holder'],
              ['`oc.sh standing wait-on "[ap:PROG]" [--clear]`', 'Set or clear the actual program wait mark; with no program, read the marks. A mark alone does not prove delivery or a reply.', 'The primary holder writes; anyone reads'],
              ['`oc.sh steer --manager inbox (--rules|--writes|--asks) --file F`', 'Synopsis: choose exactly one kind for the actual file and recipient. Correlated answers use the actual ask number through room answer.', 'An admitted sender'],
            ],
          }},
          {group: 'Pages', cat: 'ib-record'},
          {list: [
            ['📥 INBOX Dock', 'The inbox\'s session pages and authored records; core Mail facts are read through Room.'],
            ['The job page [ap:Z08PJ3]', 'The inbox\'s whole instruction: what it settles, its halt bar, what it holds, its bell, its hourly check-in, what it never does.'],
            ['Inbox-001 [ap:P4IUX5]', 'The first session page: its note is the launch prompt (settle the queue, arm the bell, start the check-in).'],
            ['The launch template [ap:MUYUJ9]', 'Each new Inbox-NNN page\'s note, its number filled in by the handover.'],
            ['The status page [ap:153CP4]', 'A one-way allocator queue mirror, not another delivery-policy reader.'],
            ['Programs → Standing agents', 'In the App: its status, its conversation and its 📜 History (Items · Batches · Log).'],
          ]},
          {group: 'Code', cat: 'ib-batch'},
          {list: [
            ['`scripts/oc_inbox_agent.py`', 'The six kept verbs: status, beat, show, queue, log and relay; log publication is explicit.'],
            ['`scripts/engine/room.py`', 'The sole core query authority for seats, sessions, messages and deadlines.'],
            ['`scripts/engine/desk/store.py`', 'Desk.record_inbox_relay owns structured inbox custody transfer. Batch runs and rulings have their own recorded Desk owners.'],
            ['`scripts/oc_steer.py` · `scripts/oc_ask.py`', 'The shared Mail send path and correlated asks; no transcript scraping supplies an answer.'],
            ['`scripts/oc_ring.py`', 'Input-correlated completion rings, scheduled wakes and check-in deadlines.'],
            ['`scripts/oc_standing.py` · `config/standing_roles.toml`', 'Holder reads, hand-over and stop; recover and scheduled check-in are attested job acts.'],
            ['`engine.sqlite3`', 'Core seats, sessions, messages and typed Desk records. Read through Room, never a private inbox log.'],
          ]},
        ],
      },
    ],
  }, {
    id: 'shapes',
    title: '🧭 Program shapes',
    columns: ['What it does', 'Its default seat', 'Where that is set'],
    jump: true,
    glance: {
      title: 'At a glance',
      sub: 'four program shapes, end to end',
      columns: ['Shape', 'Front end', 'The legs', 'Back end'],
      rows: [
        {section: 'ps-full', kind: '1 · The full program', sub: 'with pre-passes · frontier implementers', cells: [
          'A [[pre-pass]] reads once; a [[pre-pass fork|fork]] of it writes each worker\'s prompt. A [[spec author]] only when a contract must be agreed before code.',
          'Frontier [[implementer|implementers]] (GPT-6.1 Sol, by the seat ladders), each in its own [[worktree]], on the prompt a fork wrote. Stopping partway is a good outcome.',
          'An audit only when you allowed one, its prompts from a [[clean pre-pass]]. A [[consolidator]] once results multiply.',
        ]},
        {section: 'ps-deepseek', kind: '2 · The same, with DeepSeek', sub: 'every DeepSeek guardrail, with nothing said', cells: [
          'A [[zero-decision]] contract; GPT [[acceptance tests]] first; every leg\'s prompt by an author fork, then a [[readiness reading]] on DeepSeek before the leg starts.',
          '[[DeepSeek]] legs of two or three small [[piece|pieces]]. The Conductor checks every [[landing]]; a GPT [[piece check]] after a doubted piece; the Sol [[step-up]], never back down.',
          'Always a [[split audit]], [[blind-first]]: GPT finds, Claude rules, before anything merges.',
        ]},
        {section: 'ps-relay', kind: '3 · The relay series', sub: 'cheap legs, DeepSeek first, a script between them', cells: [
          'A Claude pre-pass; its fork, the [[series author]], writes the zero-decision spec and every prompt. GPT tests, one reading on the legs\' own seat, the [[spec audit]], then [[LOCK]].',
          'Up to sixteen legs a [[relay series|series]], step-up legs included, on one [[standing prompt]]. The current runtime advances through explicit `relay step` calls by the program-seat holder, including between stages; arming does not run the whole series.',
          'A free scripted [[pre-screen]], then the split series audit: GPT finds blind-first, Claude rules. The series author amends the prompt for the next series.',
        ]},
        {section: 'ps-heavy', kind: '4 · Without pre-passes', sub: 'the older full program · not used now', cells: [
          'Every [[prompt author]] a full seat started from scratch, reading everything itself; or none, each worker reading its own material (the [[heavy path]]).',
          'As in the full program.',
          'As in the full program.',
        ]},
      ],
      whyTitle: 'Why the shapes differ',
      why: [
        '**A pre-pass reads once.** Each prompt author, the consolidator and every later planner inherits that completed reading as background; cache reuse is measured, not promised by the fork. Current inputs still need their assigned reads. {{ps-full|The full program}}',
        '**A cheap implementer builds exactly what it reads.** With DeepSeek the decisions move into the plan, the tests come first, a reader checks each prompt, and the work is checked from outside. {{ps-deepseek|With DeepSeek}}',
        '**The relay records many legs on one prompt.** The Conductor advances the current runtime with explicit `relay step` calls and uses the existing completion ring while a stage is in flight. Scripted landing checks, the pre-screen and the split audit remain. {{ps-relay|The relay series}}',
        '**Every seat here names its page.** Seats move on CAST and the seat ladders, so each row says where its seat is set: read that page for today\'s seat. {{ps-where|Where each seat is set}}',
      ],
    },
    sections: [
      {
        id: 'ps-full',
        title: 'The full program',
        sub: 'with pre-passes · frontier implementers',
        lead: [
          '**The full program as it runs today: the Universal Brief Template [ap:CDRDBM].** You give the spine, the work you are thinking about (usually its implementers, sometimes a spec author or an auditor). The [[Conductor]] completes the support from the template\'s defaults without being asked: a [[pre-pass]], [[prompt author|prompt authors]], helpers almost always, a [[consolidator]] once results multiply, and a frontier [[wall-clock optimizer]] in clock mode every few hours while the program continues. An audit runs only when you allowed one.',
          '**Read once, fork for each job.** The pre-pass reads the heavy background and stops. Each prompt author, the consolidator and every planner after the first is a new [[pre-pass fork|fork]] of that finished reading, with inherited background rather than a guaranteed warm first call. The workers run light: each is a fresh quick worker on the prompt a fork wrote for it.',
        ],
        cards: [
          {cat: 'ib-in', title: 'Forks of a pre-pass', lines: [
            'Every prompt author (a new fork for each job; one fork writes both halves of a [[split audit]]), the consolidator, and every planner after the first. A fork keeps its pre-pass\'s model and may change its [[thinking level]]. Auditors\' prompt authors fork a [[clean pre-pass]].',
          ]},
          {cat: 'ib-answer', title: 'Fresh sessions, each on a written prompt', lines: [
            'The workers: the implementers, a spec author run light, the auditors, a [[readiness reading|readiness reader]], the wall-clock optimizer and the helpers. Each starts with nothing but its prompt. The Conductor and the [[Navigator]] are seats of their own.',
          ]},
        ],
        items: [
          {group: 'Who reads, who writes', sub: 'the pre-pass and its forks', cat: 'ib-in'},
          {code: [
            '# who reads once, and who writes',
            'pre-pass: reads once, then stops',
            ' ├ fork → prompt author',
            ' │   writes one worker\'s prompt',
            ' ├ fork → consolidator (many results)',
            ' └ fork → planner (a planning job)',
            'clean pre-pass: holds no results',
            ' └ fork → the audit\'s prompt author',
            'each worker: a fresh quick worker,',
            '  on the prompt a fork wrote for it',
          ]},
          {group: 'Front end', sub: 'before any code', cat: 'ib-in'},
          {
            id: 'ps-f-prepass', cat: 'ib-in', name: 'Pre-pass', cmd: 'oc.sh seat dispatch --agent AGENT --socket "[ap:READING]" --program "[ap:ROOT]" --lead --no-wait',
            in: 'Reads the heavy background once (the purpose, the contracts, the manuals its forks will play, the Project Map, the code) and stops. It writes no prompt itself.',
            lives: 'Claude Opus 5.5 · max, then xhigh.',
            back: 'The seat ladders [ap:UM3CSW], `spec_authors` (role `pre-pass / base`); how it runs: SEATS [ap:H7FOFB] §4c.',
            brief: [
              {title: 'Why', lines: [
                'Reading is the expensive part of every author\'s job. A fork inherits the completed reading conversation instead of repeating those tool reads. Its first-new-call usage establishes actual cache reuse and cost; inherited reading does not guarantee a cache hit or eliminate new assigned reads.',
              ]},
            ],
            fields: [
              ['Started by', 'The Conductor, as an ordinary lead seat with an explicit reading assignment in its socket. The current dispatch role is `seat`; the reading role comes from the assignment, not a special parser mode. Wait for the actual reading input to be covered before forking.'],
              ['Its record', 'A `Pre-pass · ‹unit or group›` socket in the [[Working notes]] of the smallest scope it serves. Its `## Result` says what it read and left out, the contract revisions and the repository pin.'],
              ['Which one', 'The Conductor\'s judgment, every fork. One pre-pass may serve every job; a new one is made for more room, other reading, material a target may not see, or another model. Each choice is a line in its [[ConductorState]].'],
            ],
            fine: [
              '- A pre-pass serves the roles that share its model: a fork keeps that model and may change only its thinking level. A role whose seat is another model gets its own pre-pass.',
              '- More reading needs an explicit reading assignment and authority, not generation resume alone. There is no pre-pass-specific extension act or socket-preserving extension receipt in the current CLI. Use {{follow-up|Follow-up}} for actual input delivery and verify its completion before later forks; earlier forks do not change.',
            ],
          },
          {
            id: 'ps-f-author', cat: 'ib-in', name: 'Prompt author', cmd: 'oc.sh seat fork --base ‹pre-pass id› --socket "[ap:AUTHOR]" --keep-open', tag: 'a fork of the pre-pass',
            in: 'Reads what the worker would have read and writes the worker\'s whole prompt: its purpose, its gotchas, a checked starting map, the contract by handle. A new fork for each job.',
            lives: 'Its pre-pass\'s model: Claude Opus 5.5 · max, then xhigh.',
            back: 'The seat ladders [ap:UM3CSW], `prompt_authors`; the role: PROMPT AUTHOR [ap:IULRU4].',
            brief: [
              {title: 'Why', lines: [
                'It carries the two things a light worker loses first: the purpose and the gotchas. The worker then runs light, with the most room to work.',
              ]},
            ],
            fields: [
              ['Forks from', 'The pre-pass whose reading fits the job; for an auditor\'s prompt, a [[clean pre-pass]].'],
              ['Writes for', 'A worker on any model: one Opus fork can write one prompt for workers on Opus, Fable and Astra alike.'],
              ['When there is none', 'Only when the prompt plainly needs no reconnaissance: the Conductor writes it, or passes on a worker prompt the Manager wrote. Never for a DeepSeek leg.'],
            ],
            fine: [
              '- The [[heavy path]], a worker dispatched to read its manual and material itself, stays available for a job that needs it; the Brief or a [[DECISION]] says why. {{ps-heavy|Without pre-passes}}',
              '- Every implementer\'s prompt says plainly that stopping at its context target with work left is a good outcome.',
            ],
          },
          {
            id: 'ps-f-spec', cat: 'ib-in', name: 'Spec author', tag: 'only when a contract must come first',
            in: 'Writes the contract (a [[spec]]) when several files or behaviour choices must be agreed before code. Many programs have none: the prompt is the contract.',
            lives: 'Claude Opus 5.5 · max, then xhigh; GPT-6.1 Sol · max acceptable.',
            back: 'The seat ladders [ap:UM3CSW], `spec_authors`; the role: SPEC AUTHOR [ap:COQHBV]; when: the Universal template [ap:CDRDBM] §3.',
            fields: [
              ['How it runs', 'Light, on a prompt an author fork wrote, or as a seat of its own: the program\'s `prompt_author` selection names the light roles.'],
              ['The rows', 'On by default when it writes a new spec ([[RTM]]): your words as rows first, their questions to the Manager before the draft. Off only with a reason in the Brief. An option in every shape.'],
              ['Then', 'Its review and [[LOCK]], under the program\'s own settings.'],
            ],
          },
          {
            id: 'ps-f-reading', cat: 'ib-in', name: 'Readiness reading', small: true, tag: 'by default before a cheaper implementer',
            in: 'A fresh session on the implementer\'s own model reads the written prompt as the worker will and says what it would have to guess; the author fork answers by amending the prompt.',
            lives: 'The leg\'s own implementer agent.',
            back: 'READINESS READING [ap:31ZMEB] §2; the Universal template [ap:CDRDBM] §2.',
            fields: [
              ['Which legs', 'By default only an implementer cheaper than its prompt\'s author (GLM Flash and the like): frontier implementers get none unless the Conductor judges one worth it. Before DeepSeek, always. {{ps-deepseek/ps-d-reading|With DeepSeek}}'],
            ],
          },
          {group: 'The legs', sub: 'the implementation', cat: 'ib-answer'},
          {
            id: 'ps-f-impl', cat: 'ib-answer', name: 'Implementer', tag: 'one or many; partials are fine',
            in: 'Builds the work in its own [[worktree]] and branch from current `main`, on the prompt a fork wrote. A [[leg]] that stops at its context target with work left is a good outcome: the next leg continues.',
            lives: 'GPT-6.1 Sol · max first.',
            back: 'The seat ladders [ap:UM3CSW], `implementers`; the program\'s cast names its seat.',
            fields: [
              ['Between legs', 'A retained eligible worker given a complete Mail follow-up after checking its actual Room session and context ([ap:4OHHH0]), a fresh author fork given every earlier result, a fresh pre-pass, a full seat, or a consolidator first: the Conductor chooses each time and records it in a line. Native generation resume sends no assignment.'],
              ['Many', 'One expected that comes back with work left becomes a sequence of legs; several known up front get a [[piece plan]] from the prompt author\'s first job.'],
              ['DeepSeek', 'On no implementer ladder: the allocator never picks it here. Whenever it implements anyway, the DeepSeek shape binds (in a relay series, the relay\'s own shape), as the ladder\'s own note and CAST *Fallbacks* both say. {{ps-deepseek|With DeepSeek}}'],
            ],
            fine: [
              '- The Conductor merges each implementer\'s branch and removes its worktree once nothing reads it.',
            ],
          },
          {group: 'Back end', sub: 'the audit and the record', cat: 'ib-sort'},
          {
            id: 'ps-f-audit', cat: 'ib-sort', name: 'Audit', tag: 'last, by judgment · its prompts from a fork of a clean pre-pass',
            in: 'Checks the work against the contract, at the bar chosen for the program: one auditor, or a [[split audit]] (a finder, then an adjudicator who rules). None unless you allowed one.',
            lives: 'Split: the finder GPT-6.1 Sol · max, the adjudicator Claude Opus 5.5 · max. One auditor: Claude Opus 5.5 · max.',
            back: 'The seat ladders [ap:UM3CSW], `findings` and `deciding`; when: the Universal template [ap:CDRDBM] §8.',
            fields: [
              ['Forks from', 'Its prompt author forks a [[clean pre-pass]], one that never held what the auditor may not see. One fork writes both halves of a split audit.'],
              ['Single or split', 'Part of the spine, weighed carefully: the template calls the choice of major importance.'],
              ['After it', 'An AMEND [[verdict]] opens a [[remediation chain]], at its soft targets of five chains and six rounds a chain.'],
            ],
          },
          {
            id: 'ps-f-consol', cat: 'ib-sort', name: 'Consolidator', tag: 'once results multiply · a fork of the pre-pass, or a full seat',
            in: 'Once about three or more results pile up, keeps a running record (a [[PREFIX]]) so the next prompt author reads one record instead of every result. A [[FINAL]] closes each scope.',
            lives: 'Claude Opus 5.5 · max, then xhigh; GPT-6.1 Sol acceptable.',
            back: 'The seat ladders [ap:UM3CSW], `consolidators`; when: the Universal template [ap:CDRDBM] §6.',
            fields: [
              ['Forks from', 'The pre-pass, like a prompt author; or it runs as a full seat.'],
              ['Without one', 'Every earlier result reaches the next prompt author, or the next worker when it has none.'],
            ],
          },
          {group: 'Support', sub: 'beside the work', cat: 'ib-record'},
          {
            id: 'ps-f-conductor', cat: 'ib-record', name: 'Conductor',
            in: 'Owns the program: starts every seat, reads every result, decides what happens next and records each decision. It reshapes the program as it runs, within your fixed decisions.',
            lives: 'The program\'s authorized Conductor cast and current Room `conductor` ladder, subject to its actual exclusions and allocator closures. Inspect the selected request separately from the effective native seat.',
            back: 'The seat ladders [ap:UM3CSW], `conductor`.',
          },
          {
            id: 'ps-f-test', cat: 'ib-record', name: 'Wall-clock optimizer', small: true, tag: 'clock mode, every few hours',
            in: 'Looks across the whole program for shorter wall-clock time: primary work, tests and fixtures, reading, hand-overs, audits, seats and the Conductor itself. It rewrites the one hot list and sends its Act-now rulings to the Conductor, beside ongoing work without holding up the next worker.',
            lives: 'A frontier request from the current Room `wallclock_optimizers` ladder or another frontier seat explicitly authorized for the program; the actual exclusions, closures and background-role rules still apply.',
            back: 'The Universal template [ap:CDRDBM] §7 and WALL-CLOCK OPTIMIZER [ap:3XGMY1], clock mode; the seat-ladders page [ap:UM3CSW] is a one-way display.',
          },
          {
            id: 'ps-f-planner', cat: 'ib-record', name: 'Planners', small: true, tag: 'only for a planning job',
            in: 'The spine planner proposes or checks the primary pieces; the support planner, the assistance around them. Most programs need neither at the start.',
            lives: 'Claude Opus 5.5 · max, then xhigh.',
            back: 'The seat ladders [ap:UM3CSW], `planners`; when: the Universal template [ap:CDRDBM] §9.',
            fields: [
              ['Forks from', 'The first planner a program uses starts quick; later planning jobs fork a suitable pre-pass, or start quick.'],
            ],
          },
          {
            id: 'ps-f-nav', cat: 'ib-record', name: 'Navigator', small: true,
            in: 'Reads the technical record and writes your plain-words account of the program.',
            lives: 'GPT-6.1 Sol · xhigh first.',
            back: 'The seat ladders [ap:UM3CSW], `navigators`.',
          },
          {
            id: 'ps-f-helpers', cat: 'ib-record', name: 'Helpers', small: true,
            in: 'Legwork for a worker: a sweep, a batch of reads, a test run. The worker keeps the thinking and owns what they change.',
            lives: 'CAST [ap:DDXU5A] owns the helper policy and outage order: ordinary DeepSeek work uses its four subscription pools by room left at start, not a fixed Go default. In a company-facing program, retain CAST\'s Claude Haiku policy. Actual program exclusions, pool closures and the authorized cast still apply.',
            back: 'CAST [ap:DDXU5A], its helper paragraph: the one place that names them.',
            fields: [
              ['Pool request', 'A request such as `--agent quick-ds41go-flash` can join the matching consecutive pooled ladder group rather than pin Go. For a deliberate fixed-pool request allowed by CAST, pass the registered model from `config/agents.toml` through `agent_catalog` with `--model`; this is not a universally required flag or permission to bypass actual exclusions and closures. A request is not a successful-start receipt.'],
            ],
          },
        ],
      },
      {
        id: 'ps-deepseek',
        title: 'With DeepSeek implementers',
        sub: 'the same program, plus every DeepSeek guardrail',
        lead: [
          '**The full program exactly as it stands, with DeepSeek building, and every guardrail the relay series built for DeepSeek that fits a program where each leg has its own prompt.** It is the Brief Template DEEPSEEK IMPLEMENTERS [ap:64LSA4]. It restates nothing of the Universal template: each of its lines says only what DeepSeek adds, in program order.',
          '**It binds by itself, whenever any implementer leg runs on [[DeepSeek]]:** any `ds41` agent, however it came to be chosen (the Brief, a ruling, the Manager, an outage fallback, a re-seat). Nobody has to name it. The Universal template sends the Conductor there in its opening lines, and the pages every author, reader and auditor follows say the same.',
          '**Why so many guardrails.** DeepSeek\'s code and tests hold up; its measured failures are judgment: silent departures from an explicit instruction, wrong logic at a seam its own tests hide, and poor calls on when to escalate. So each guardrail takes a decision away from the leg, tests the leg\'s work against the contract before anything is built on it, or checks the work from outside after it lands.',
        ],
        cards: [
          {cat: 'ib-relay', title: 'Where DeepSeek may implement', lines: [
            'On no implementer ladder: the allocator never picks it. It implements in a relay series\' legs, and outside one only in a program you name for it (Conversation view, today). Never in a [[company-facing]] program. CAST [ap:DDXU5A] *Fallbacks* and the seat ladders\' `implementers` note say so, and both put its legs outside a relay under this template\'s guardrails.',
          ]},
          {cat: 'ib-relay', title: 'What it adds in cost', lines: [
            'The Claude seats stay the full program\'s. The additions are GPT (the test author, piece checks, the finder\'s blind phase), DeepSeek (a reading costs cents on Go) and one warm author answer per reading (about 0.05–0.15 Claude point). The prompts grow by the design they now prescribe, and each reading puts up to about 45 minutes before its leg. These are the template\'s estimates.',
          ]},
        ],
        items: [
          {group: 'One unit, front to back', sub: 'what the template adds, in order', cat: 'ib-relay'},
          {code: [
            '# one DeepSeek unit, front to back',
            'contract: no design left to the leg',
            'GPT test author → acceptance tests T',
            'author fork → the leg\'s prompt',
            'DeepSeek reader → the author amends',
            'DeepSeek leg: two or three pieces',
            'the Conductor checks every landing',
            ' ├ doubted piece → GPT piece check',
            ' └ handed up → Sol step-up, for good',
            'split audit, blind-first → merge',
          ]},
          {group: 'Front end', sub: 'before the first DeepSeek leg', cat: 'ib-in'},
          {
            id: 'ps-d-prepass', cat: 'ib-in', name: 'Pre-pass', small: true, tag: 'as in the full program, with three more reads',
            in: 'As in the full program. When a fork will write a spec or a piece plan for a DeepSeek unit, the pre-pass also reads SPEC AUTHOR\'s *Series units* and *DeepSeek units outside a relay*, and READINESS READING §5.',
            lives: 'Claude Opus 5.5 · max, then xhigh.',
            back: 'The template [ap:64LSA4], item 1; the seat ladders [ap:UM3CSW].',
          },
          {
            id: 'ps-d-contract', cat: 'ib-in', name: 'A contract that leaves the leg no design decision', toc: 'Zero-decision contract', tag: 'zero-decision',
            in: 'The design the leg would otherwise choose is written down first: the exact files, every symbol with its signature, every data shape with one example, the call sites, how each edge case is handled. Where two reasonable builds would differ, the author chooses.',
            lives: 'The [[spec author]] when there is a new spec, otherwise the prompt-author fork: Claude Opus 5.5 · max.',
            back: 'The template [ap:64LSA4], item 2; SPEC AUTHOR [ap:COQHBV] *DeepSeek units outside a relay*; PROMPT AUTHOR [ap:IULRU4] §0.',
            fields: [
              ['A new spec', 'Its spec author\'s dispatch says `implementer: deepseek`. That brings in SPEC AUTHOR\'s *DeepSeek units outside a relay*, UNIT SPEC [ap:CITJB7] *Series units* (a piece plan of small, zero-decision pieces; §9 naming every acceptance test) and, for its spec audit, SPEC AUDITOR [ap:6F5EW9]\'s *Series units* lens: the spec read as the cheap implementer will read it.'],
              ['A spec already locked', 'Each leg\'s prompt author prescribes whatever the spec leaves open.'],
              ['No spec', 'The prompt author\'s first job writes the piece plan as a Working note, cut and written the same way.'],
              ['Which', 'A spec-audited UnitSpec for an important or critical program\'s unit; a Working-note plan only for a small, low-stakes one. The rows ([[RTM]]) as for any new spec.'],
            ],
          },
          {
            id: 'ps-d-tests', cat: 'ib-in', name: 'Acceptance tests, first', toc: 'Acceptance tests', cmd: '--row IMPL.acceptance_tests',
            in: 'Once a unit, before its first DeepSeek leg, a GPT session writes the tests from the contract, never the reverse: a test plan first, its questions answered by the contract\'s author, then the tests, each failing at the base for its stated reason (a test of preserved behaviour: passing), committed as T.',
            lives: 'GPT-6.1 Sol · max.',
            back: 'The seat ladders [ap:UM3CSW], `test_authors`; the template [ap:64LSA4], item 3; its prompt: PROMPT AUTHOR [ap:IULRU4] §5.',
            fields: [
              ['Then', 'The contract\'s author reads each file at T against the contract, one line a file: matches, or differs and how. A difference goes back to the test author.'],
              ['Read-only', 'Legs start from T or later and never edit these files.'],
              ['How far', 'Every behavioural piece. A small, low-stakes unit may narrow them to its high-risk pieces; never important or critical work.'],
              ['Its prompt', 'From the author fork that writes the unit\'s first leg prompt; while a new spec is being written, from its spec author, before the spec\'s audit.'],
            ],
            fine: [
              '- That ladder holds no Astra, and Claude only under [[care]] `open`: with ChatGPT closed, the front end waits.',
            ],
          },
          {
            id: 'ps-d-author', cat: 'ib-in', name: 'Every DeepSeek leg\'s prompt', tag: 'by a Claude fork of the pre-pass',
            in: 'The first leg\'s, every continuation\'s, every repair\'s and every remediation round\'s. Beside the usual prompt: the design verbatim, a range of two or three small pieces, the acceptance files read-only, per-piece confidence and every [[departure]] in its Result, and when to land early.',
            lives: 'Claude Opus 5.5 · max, then xhigh. Never a prompt the Conductor writes itself, never the [[heavy path]].',
            back: 'The template [ap:64LSA4], item 4; PROMPT AUTHOR [ap:IULRU4] §0.',
            fields: [
              ['Forks from', 'The unit\'s pre-pass. Its socket says a reading will follow and that it will be resumed to answer it, so it keeps room.'],
              ['Its pieces', 'Each about 100–150K of context and 30–50 calls, with a checkpoint commit at each, opening with the piece\'s id. The leg lands at the end of its range or at its landing target, never to fill its window.'],
              ['Land early', 'Right after a high-risk piece that a later piece depends on, finished with an item unsure, a departure or low confidence, before starting the dependant; `blocked` with `step_up` naming the piece when it needs judgment the prompt does not give, or has beaten the leg once; `blocked` with a flag for a decision only the Conductor can make; on a high-risk piece, before touching code, when an item cannot be checked as written.'],
              ['Never', 'A limitation or safety the piece did not ask for: one it believes is needed goes in its Result as a proposal.'],
            ],
            fine: [
              '- These are LEG IN A SERIES [ap:J2F2IV]\'s rules in a prompt\'s own words, with none of the relay\'s mechanics.',
            ],
          },
          {
            id: 'ps-d-reading', cat: 'ib-in', name: 'A readiness reading before every DeepSeek leg', toc: 'Readiness reading', cmd: '--row AUDIT_SPEC.readiness', tag: 'always',
            in: 'After the Conductor checks the prompt, one fresh DeepSeek reader reads it as the leg will, at the leg\'s base, runs and reads the acceptance tests, and says what it would have to guess. The author fork answers by amending the prompt; then the leg starts.',
            lives: 'The leg\'s own DeepSeek agent: the reader sits on the seat it reads for.',
            back: 'READINESS READING [ap:31ZMEB] §2–§5; the template [ap:64LSA4], item 5.',
            fields: [
              ['Every leg', 'Every DeepSeek leg on a prompt it has not read: the first, every continuation, every repair and every remediation round. The one exception: a session resumed to fix one named check on a prompt it has already read. Never skipped as too narrow.'],
              ['At most two', 'A second reading only of named pieces; never a third. A piece still not rated *yes* goes to the step-up seat, is re-cut, or stays with a check after it.'],
              ['Why every leg', 'A relay\'s legs share one standing prompt, read once a series. Here each leg starts from a newly written prompt, and new text is what a leg misreads.'],
            ],
          },
          {group: 'The legs', sub: 'DeepSeek building', cat: 'ib-answer'},
          {
            id: 'ps-d-leg', cat: 'ib-answer', name: 'DeepSeek implementer',
            in: 'Builds two or three [[piece|pieces]] a leg in its own worktree, from T, keeping every acceptance test passing, and reports per piece what it checked, how sure it is and every departure.',
            lives: 'DeepSeek V4.1 Flash · max: the agent you named for the program, then its outage order, then the step-up seat.',
            back: 'CAST [ap:DDXU5A] *Fallbacks* and its DeepSeek rows; the template [ap:64LSA4], item 6.',
            fields: [
              ['Its outage order', 'DeepSeek on Go, then Ollama Cloud, Command Code, Open Design, then OpenRouter: CAST\'s order for DeepSeek.'],
              ['Bound by', 'Every guardrail of this template, on whichever DeepSeek seat it runs: CAST *Fallbacks* and the seat ladders\' `implementers` note both say so.'],
              ['Never', 'In a company-facing program.'],
            ],
          },
          {
            id: 'ps-d-landing', cat: 'ib-answer', name: 'The Conductor\'s checks at every landing', toc: 'Landing checks', tag: 'by hand: no script runs between legs',
            in: 'Before accepting a DeepSeek [[landing]]: the acceptance files unchanged since T, then run on the clean landed tree; the leg\'s named checks run again there; its departures, doubts and confidence read.',
            lives: 'The Conductor itself: no new seat.',
            back: 'The template [ap:64LSA4], item 7.',
            fields: [
              ['A changed acceptance file', 'One resume of the same session to restore it; a second change stops the unit. A test found wrong is corrected only by the test author, on the Conductor\'s [[DECISION]] recording the new T.'],
              ['Stop at once', 'On a destructive command or a write outside the grant: the Conductor stops and tells the Manager in one line.'],
            ],
          },
          {
            id: 'ps-d-check', cat: 'ib-answer', name: 'A check after a doubted piece', toc: 'Piece check', cmd: '--row AUDIT_IMPL.piece_check',
            in: 'When a landing finishes a high-risk piece that later work depends on, with an item unsure, a departure or low confidence (or a reading said "check after"), one GPT session checks that piece before anything builds on it.',
            lives: 'GPT-6.1 Sol · max, never in the finder\'s session.',
            back: 'The seat ladders [ap:UM3CSW], `findings` (role `piece checker`); the template [ap:64LSA4], item 8; its fixed prompt: the relay guidance [ap:24ZVP5], *The piece check*.',
            fields: [
              ['Its one line', '`accept`: the next leg. `repair: cheap`: a DeepSeek repair leg. `repair: frontier`: the step-up seat repairs it. `contract`: the author answers by amending. A repaired piece is checked once more.'],
              ['Cost', 'About 0.05–0.2 ChatGPT point and 15–40 minutes, only when it fires.'],
            ],
          },
          {
            id: 'ps-d-stepup', cat: 'ib-answer', name: 'The step-up seat', toc: 'Step-up',
            in: 'Takes over a piece DeepSeek hands up or cannot finish, on the same worktree, from the leg\'s Result and commits, on a prompt by the same author. A stepped-up piece never goes back to DeepSeek.',
            lives: 'GPT-6.1 Sol · high (`quick-sol61-high`), in a cast row of its own.',
            back: 'CAST [ap:DDXU5A] *Fallbacks*; the template [ap:64LSA4], items 6 and 9.',
            fields: [
              ['When', 'A leg lands `blocked` with `step_up`; a reading or the plan sends a piece to a stronger implementer; the DeepSeek outage order is used up; a check fails again after one fix; a piece spills twice; no checkpoint commit for 90 minutes; the author\'s amendment cannot settle a block; a piece check or the adjudicator says `repair: frontier`.'],
              ['When DeepSeek is not working', 'After two step-ups in one unit, that unit finishes on the step-up seat. One bad unit: it finishes on the step-up seat, and the next one is cut smaller. Two DeepSeek units in a row that each need a third remediation chain or two step-ups: the rest run on the step-up seat, and the Manager is told.'],
            ],
            fine: [
              '- Not the relay\'s step-up: a relay series arms its own list, from `quick-sol61-xhigh`. Each shape follows its own page. {{ps-relay/ps-r-up|The relay\'s step-up}}',
            ],
          },
          {group: 'Back end', sub: 'before anything merges', cat: 'ib-sort'},
          {
            id: 'ps-d-audit', cat: 'ib-sort', name: 'Split audit, blind-first', tag: 'always · its prompts from a fork of a clean pre-pass',
            in: 'Every unit DeepSeek built is audited before its commits merge, even when the Brief names no audit. The finder first writes and runs its own tests of the contract with the legs\' test changes undone, then reads theirs; the adjudicator rules on every finding and every declared departure.',
            lives: 'Finder: GPT-6.1 Sol · max. Adjudicator: Claude Opus 5.5 · max.',
            back: 'The seat ladders [ap:UM3CSW], `findings` and `deciding`; the template [ap:64LSA4], item 12; FINDINGS AUDITOR [ap:0D68PV] and ADJUDICATOR [ap:7NE7MN], §2a.',
            fields: [
              ['Forks from', 'One fork of a [[clean pre-pass]] writes both prompts, before any finding exists.'],
              ['What the prompts carry', 'The relay template\'s *What counts as evidence* paragraph word for word, in both; in the finder\'s, also its checklist and its *Where to look first* order. The next unit\'s finder gets the last verdict\'s root causes and the pieces that drew findings, as where to look first.'],
              ['Ruled out', 'Only by your explicit word in the Brief, and the Conductor\'s report says so. Its bar is the program\'s own; units may share one audit where the program\'s audit level allows, never in a critical program.'],
            ],
          },
          {
            id: 'ps-d-remed', cat: 'ib-sort', name: 'Remediation', small: true,
            in: 'As in any program; its implementer rounds are DeepSeek legs like any other: an author\'s prompt, a reading first, the landing checks.',
            lives: 'DeepSeek for `repair: cheap` items; the step-up seat for `repair: frontier`.',
            back: 'The template [ap:64LSA4], item 13; REMEDIATION CHAIN [ap:TRNPMZ].',
          },
          {note: '**Unchanged from the full program:** the consolidator, the wall-clock optimizer, the Navigator, the planners and the helpers. The rows ([[RTM]]) stay an option, on by default for a new spec. {{ps-full|The full program}}'},
          {group: 'Left out, and why', sub: 'relay pieces that do not fit a prompt per leg', cat: 'ib-batch'},
          {list: [
            ['The relay script', 'No script runs between legs: the Conductor is woken at every landing, so the landing checks are its own, by hand.'],
            ['The pre-screen', 'It reads an armed series\' saved state and cannot run outside one; the landing checks and the finder\'s blind phase gather the same facts.'],
            ['One standing prompt', 'Each leg here has its own prompt, read before it runs.'],
            ['A series\' rhythm', 'The leg cap, lumping after two clean series, the off-by-one start: the program\'s own audit placement stands in for it.'],
          ]},
        ],
      },
      {
        id: 'ps-relay',
        title: 'The relay series',
        sub: 'cheap legs, DeepSeek first, a script between them',
        lead: [
          '**For a unit that needs several legs: the Brief Template RELAY SERIES [ap:L3WEGW], cited beside the Universal template.** Legs take the unit\'s [[piece|pieces]] on one frontier-written [[standing prompt]] per [[relay series|series]]. In the current runtime, `start` arms the series and the program-seat holder advances it with explicit `relay step` calls. Landing checks, the scripted [[pre-screen]] and the split audit remain; autonomous whole-series progress and the operating guidance\'s no-per-leg Conductor work remain unresolved requirements, not effects of arming.',
          '**Doubt goes up to a frontier model, never down.** Unsure finished work goes to the audit; a piece a leg hands up goes to the GPT step-up seat; a doubted high-risk piece that later pieces build on stops the series for one [[piece check]].',
        ],
        cards: [
          {cat: 'ib-relay', title: 'Seats, until the ladders have their rows', lines: [
            'The step-down and step-up seats have no ladder rows yet (`step_down`, `step_up`), so a series is armed with the template\'s interim lists. `series_authors` and `test_authors` are on the ladders now, each starting at the template\'s interim seat: Claude Opus 5.5 · max for the series author, GPT-6.1 Sol · max for the test author.',
          ]},
          {cat: 'ib-batch', title: 'What the script holds', lines: [
            'No model of its own. `oc.sh relay start` records the supplied cast and prepared first leg; `oc.sh relay step` advances stages through `Runtime.start_stage` and `choose_seat` under the actual program policy. A detached owner or one long background wait does not drive the series.',
          ]},
        ],
        items: [
          {group: 'One unit, front to back', sub: 'the guidance\'s F0–F9, then each series', cat: 'ib-relay'},
          {code: [
            '# one unit in a relay series',
            'Claude pre-pass, then one fork:',
            ' the series author, for the whole unit',
            ' ├ spec and piece plan, no decisions',
            ' ├ the GPT test author\'s prompt',
            ' └ standing prompt, audit prompts',
            'GPT test author → acceptance tests',
            'DeepSeek reader → the author answers',
            'spec audit → LOCK → arm the relay',
            'relay: legs 1 to 4, one prompt',
            ' ├ doubted piece → GPT piece check',
            ' └ handed up → GPT step-up leg',
            'pre-screen (script) → split audit',
            'series author amends → next series',
          ]},
          {group: 'Front end', sub: 'before the first leg', cat: 'ib-in'},
          {
            id: 'ps-r-prepass', cat: 'ib-in', name: 'Pre-pass', tag: 'F0',
            in: 'Reads the series\' background once (the purpose, the contract, the documentation and gotchas, the code, the manuals its fork will play) and stops under about 0.35 of its window, leaving its fork room for a spec and the loops.',
            lives: 'Claude Opus 5.5 · max, then xhigh: Claude only.',
            back: 'The seat ladders [ap:UM3CSW], `series_authors`; the relay guidance [ap:24ZVP5], F0; SEATS [ap:H7FOFB] §4c.',
          },
          {
            id: 'ps-r-author', cat: 'ib-in', name: 'Series author', cmd: '--row SPEC_AUTHOR.write', tag: 'a fork of the pre-pass, holding the whole unit',
            in: 'One seat for the unit\'s whole design: writes the [[zero-decision]] spec and its piece plan, the test author\'s prompt, the standing prompt and both audit prompts; answers every report in its own session; amends the prompt after each series.',
            lives: 'Its pre-pass\'s model: Claude Opus 5.5 · max.',
            back: 'The seat ladders [ap:UM3CSW], `series_authors`; SPEC AUTHOR [ap:COQHBV] *Series units*; the relay template [ap:L3WEGW].',
            fields: [
              ['Forks from', 'The unit\'s pre-pass (F0). It keeps that one job for the whole unit: resumed while it has room, then a new fork of the same pre-pass.'],
              ['Why Claude only', 'The test author is GPT, so a spec and its tests come from two families.'],
              ['The rows', 'With `rtm` on ([[RTM]]: `full` by default for a UnitSpec unit, `light` for a Working-note plan), your words become rows first, and their questions go to the Manager before the draft.'],
              ['Every acceptance file', 'It reads each one at the test author\'s commit against its plan, one line a file: your ruling.'],
            ],
          },
          {
            id: 'ps-r-tests', cat: 'ib-in', name: 'Test author', cmd: '--row IMPL.acceptance_tests', tag: 'F2–F5',
            in: 'Writes the [[acceptance tests]] of every behavioural piece of the whole unit, from the plan, before the spec audit: a test plan and its questions first, the series author\'s answers, then the tests, each failing at the base, committed.',
            lives: 'GPT-6.1 Sol · max; never Astra.',
            back: 'The seat ladders [ap:UM3CSW], `test_authors`; the relay guidance [ap:24ZVP5], F2–F5.',
          },
          {
            id: 'ps-r-reader', cat: 'ib-in', name: 'Readiness reader', cmd: '--row AUDIT_SPEC.readiness', tag: 'F6–F7, once a series',
            in: 'Before arming, one fresh session reads exactly what a leg will read and says, piece by piece, what it would build, how it would prove it and what it would have to guess. The series author answers.',
            lives: 'The series\' first step-down agent: DeepSeek V4.1 Flash · max, on Go.',
            back: 'The relay template [ap:L3WEGW], *The cast, by ladder row*; READINESS READING [ap:31ZMEB] §1.',
            fields: [
              ['At most two', 'A second reading only of named pieces; never a third: a piece still misread is re-cut or routed to a frontier implementer.'],
              ['Company-facing', '`quick-grok47sub-high`, like the legs.'],
            ],
          },
          {
            id: 'ps-r-specaudit', cat: 'ib-in', name: 'Spec audit', tag: 'F8, then LOCK',
            in: 'Reviews the spec and every acceptance test together, with the cheap-implementer lens: would a DeepSeek leg build this without a guess? GO leads to [[LOCK]], by the Conductor\'s [[DECISION]]; AMEND to a revision first.',
            lives: 'As the Brief names it: split, the finder GPT-6.1 Sol · max and the adjudicator Claude Opus 5.5 · max.',
            back: 'The relay template [ap:L3WEGW], *Where the audits run*; SPEC AUDITOR [ap:6F5EW9] *Series units*.',
          },
          {
            id: 'ps-r-arm', cat: 'ib-in', name: 'Arming helper', small: true, tag: 'F9',
            in: 'Compares each piece of the standing prompt with the spec, word for word and field for field, and each acceptance file\'s bytes, before the relay starts.',
            lives: 'CAST [ap:DDXU5A] owns the helper choice: eligible DeepSeek subscription pools by room left at start, not Go first; its company-facing policy and outage order remain.',
            back: 'The relay guidance [ap:24ZVP5], *Arming*; CAST [ap:DDXU5A].',
          },
          {group: 'The legs', sub: 'the relay runs them', cat: 'ib-answer'},
          {
            id: 'ps-r-relay', cat: 'ib-batch', name: 'The relay', cmd: 'oc.sh relay start --series "[ap:SERIES]" --program "[ap:ROOT]" --agent AGENT --audit "[ap:AUDIT]" --finder-agent FINDER --adjudicator-agent ADJUDICATOR', tag: 'a script, no model',
            in: '`start` arms a format-3 series; `step` advances its legs, landing checks, pre-screen and audit stages. Each stage releases only after its passed completion ring and committed typed row. `relay land` commits a held hand-up, not credited progress; `step` evaluates it. Piece checks and audits have their own typed submission verbs. The `relay_*` tables in `engine.sqlite3` own those facts; Workflowy sockets, pages and reports are one-way copies.',
            lives: 'No model: the seats are the lists it is armed with.',
            back: 'Its code: `scripts/oc_relay.py` (`start`, `step_series`, `Runtime.start_stage`, `record_submission`) over `scripts/engine/relay/store.py` (`RelayStore`); `Runtime.start_stage` uses `oc_seat_posture.choose_seat`. Operating requirements: the relay guidance [ap:24ZVP5].',
            runLabel: 'Arm, then advance with actual prepared inputs',
            run: [
              'oc.sh relay start --series "[ap:SERIES]" --program "[ap:ROOT]" --agent AGENT --audit "[ap:AUDIT]" --finder-agent FINDER --adjudicator-agent ADJUDICATOR',
              'oc.sh relay step --series "[ap:SERIES]" --json',
              '# on the existing stage completion ring, inspect current status and call step again',
              '# AGENT, FINDER, ADJUDICATOR and page handles are actual authorized inputs',
            ],
            fields: [
              ['Arming alternatives', 'The example uses an audit Dock and both auditor agents. A repair round instead uses `--round`; choose exactly one of `--audit` and `--round`. P0 or a frontier-routed piece also requires `--implementer-agent`. The first socket, standing prompt and audit slots must already be prepared.'],
              ['While a stage runs', 'Retain its actual M1 or BACK input and existing completion ring. `oc.sh relay wait --series "[ap:SERIES]"` records that active stage ring and returns immediately; it does not run a waiting daemon or prove series completion. Call `step` first when arming has not started a stage.'],
              ['Submissions', 'Use the actual recorded series, leg number, check ID or audit ID. An authored Result or page title is not the typed submission, and a ring alone supplies no missing verdict.'],
            ],
          },
          {
            id: 'ps-r-down', cat: 'ib-answer', name: 'Step-down legs', tag: 'the legs\' default seat',
            in: 'Up to sixteen legs a series, step-up legs included, each taking the pieces its header lists in order, two or three to a leg, on the one standing prompt, and landing with a capped report the relay checks.',
            lives: 'DeepSeek V4.1 Flash · max: `quick-ds41go-flash`, then Ollama, Command Code, Open Design and OpenRouter, then `quick-glm53sub-flash-max`.',
            back: 'The relay template [ap:L3WEGW], *The cast, by ladder row* (an interim list: no `step_down` row yet); armed with `relay start --agent`.',
            fields: [
              ['Their rules', 'LEG IN A SERIES [ap:J2F2IV]: read back each piece before editing it, a checkpoint commit per piece, every departure declared, an honest confidence, never an acceptance file edited, `blocked` rather than a workaround.'],
              ['Company-facing', '`quick-grok47sub-high`.'],
            ],
          },
          {
            id: 'ps-r-up', cat: 'ib-answer', name: 'Step-up legs', tag: 'GPT only',
            in: 'Take a piece a leg hands up, or one a ruling steps up, and finish it. Never a fallback to the step-down list.',
            lives: 'GPT-6.1 Sol · xhigh (`quick-sol61-xhigh`), then `quick-sol61-max`.',
            back: 'The relay template [ap:L3WEGW], *The cast, by ladder row* (an interim list: no `step_up` row yet); armed with `--step-up-agent`.',
            fine: [
              '- Not the full program\'s DeepSeek step-up, which is `quick-sol61-high` (CAST *Fallbacks*). Each shape follows its own page. {{ps-deepseek/ps-d-stepup|With DeepSeek, the step-up}}',
            ],
          },
          {
            id: 'ps-r-frontier', cat: 'ib-answer', name: 'Frontier pieces', small: true, tag: '`route: frontier`',
            in: 'A piece the plan routes to a stronger implementer runs as its own leg on that seat.',
            lives: 'GPT-6.1 Sol · max first.',
            back: 'The seat ladders [ap:UM3CSW], `implementers`; armed with `--implementer-agent`.',
          },
          {
            id: 'ps-r-check', cat: 'ib-answer', name: 'Piece check', cmd: 'oc.sh relay piece-check submit --series "[ap:SERIES]" --check-id CHECK_ID --verdict VERDICT', tag: 'when the relay stops `check_due`',
            in: 'A planned or doubted high-risk piece with pieces still to build on it stops the series; one GPT session checks that piece and ends with one line: accept, repair (cheap or frontier), or contract. The checker commits that line itself through `oc.sh relay piece-check submit` — a typed row, never a title the relay reads.',
            lives: 'GPT-6.1 Sol · max, never the series\' finder\'s session.',
            back: 'The seat ladders [ap:UM3CSW], `findings` (role `piece checker`); the relay guidance [ap:24ZVP5], *The piece check*.',
            fine: ['- CHECK_ID is the actual recorded check. VERDICT is its actual `accept`, `repair: cheap`, `repair: frontier` or `contract` outcome; quote a multiword value.'],
          },
          {group: 'Back end', sub: 'closing each series', cat: 'ib-sort'},
          {
            id: 'ps-r-prescreen', cat: 'ib-batch', name: 'Pre-screen', cmd: 'oc.sh relay prescreen --series "[ap:SERIES]"', tag: 'a script, no model',
            in: 'The facts at the series\' end, before any auditor reads: the done-when trace, the base tests run blind, test integrity, every departure and unsure item, a process scan. Evidence, never a verdict.',
            lives: 'No model, no cost.',
            back: 'Its code: `scripts/oc_relay.py` (`build_prescreen`); the relay template [ap:L3WEGW], *The series audit*.',
          },
          {
            id: 'ps-r-finder', cat: 'ib-sort', name: 'Finder, blind-first', cmd: 'oc.sh relay audit finder-complete --series "[ap:SERIES]" --audit-id AUDIT_ID',
            in: 'Starts in the blind worktree (the head with the series\' test changes undone), writes and runs its own tests of the contract, and only then reads the legs\' tests and story. It commits its finish through `oc.sh relay audit finder-complete`; only then does the adjudicator start.',
            lives: 'GPT-6.1 Sol · max; the same in a company-facing program.',
            back: 'The seat ladders [ap:UM3CSW], `findings`; FINDINGS AUDITOR [ap:0D68PV] §2a; armed with `--finder-agent`.',
            fine: ['- AUDIT_ID names the actual recorded finder stage, not a guessed page title. Its committed completion and passed ring precede adjudicator release.'],
          },
          {
            id: 'ps-r-adj', cat: 'ib-sort', name: 'Adjudicator', cmd: 'oc.sh relay audit verdict --series "[ap:SERIES]" --audit-id AUDIT_ID --verdict VERDICT --confidence CONFIDENCE',
            in: 'Rules on every finding and every departure and marks each repair cheap or frontier. GO: the next series. AMEND: a remediation chain, whose rounds may run as short series of their own. Its verdict, confidence and Work Order items are one typed row — `--verdict`, `--confidence` and `--work-order-json` — and its page title is a copy of them.',
            lives: 'Claude Opus 5.5 · max.',
            back: 'The seat ladders [ap:UM3CSW], `deciding`; ADJUDICATOR [ap:7NE7MN] §2a; armed with `--adjudicator-agent`.',
            fields: [
              ['Required values', 'Use the actual recorded AUDIT_ID, VERDICT (`GO`, `AMEND` or `NO-GO`) and CONFIDENCE (`high`, `med` or `low`). Supply typed Work Order items from their actual JSON file with `--work-order-json F` when present.'],
              ['Placement', 'Every series at first; after two clean series the next two may share one audit; never in a critical program; no series is left out of every audit.'],
              ['Its prompts', 'Written by the series author before the series\' first leg lands (F5); the relay fills in the base, the head and the pre-screen.'],
            ],
          },
          {
            id: 'ps-r-again', cat: 'ib-sort', name: 'The series author, again', small: true,
            in: 'After every series it reads the report, the legs\' reports and the verdict, and amends the standing prompt for the next series, never rewriting it; each later series gets one reading before it is armed.',
            lives: 'The same series author, resumed; or a new fork of the pre-pass when it has no room.',
            back: 'The relay template [ap:L3WEGW], *The series author goes again*.',
          },
          {group: 'Support', sub: 'beside the series', cat: 'ib-record'},
          {
            id: 'ps-r-conductor', cat: 'ib-record', name: 'Conductor',
            in: 'Arms the series, calls `relay step` after arming and on each stage wake, and retains the actual stage input and completion ring. It rules on stops by [[DECISION]] and calibrates verdicts. The operating requirement for no per-leg Conductor work remains unresolved in this explicit-step runtime.',
            lives: 'The program\'s authorized Conductor cast and current Room `conductor` ladder, subject to its actual exclusions and allocator closures. Inspect the selected request; a critical program retains the template\'s Claude-only policy.',
            back: 'The seat ladders [ap:UM3CSW], `conductor`; the relay template [ap:L3WEGW], *Care*.',
            fine: [
              '- A critical program retains the template\'s Claude-only Conductor requirement and authored `conductor: {only: [opus55-xhigh]}` setting. Setting [[care]] to `careful` is not proof that this authored restriction was enforced; inspect the actual selected request.',
            ],
          },
          {note: '**As in the full program:** the helpers (CAST [ap:DDXU5A]), the wall-clock optimizer (clock mode, every few hours, never per leg), the Navigator, and the consolidator: at most one [[PREFIX]] a series, none when every unit runs in series, and the [[FINAL]] at the unit\'s close.'},
        ],
      },
      {
        id: 'ps-heavy',
        title: 'Without pre-passes',
        sub: 'the older full program · not used now',
        lead: [
          '**Before pre-passes, every prompt author was a full lead seat started from scratch.** Each read the whole background itself, for every prompt it wrote. Or there was no prompt author, and each worker was dispatched to read its own manual, clauses and material: the [[heavy path]].',
          '**What is left of it.** The heavy path stays available for a job that needs it; the Brief\'s Pieces block or a [[DECISION]] says why. An author used once is now a fresh pre-pass with one fork. Never for a DeepSeek leg. Everything else (the spec author, the implementers, the audits, the support) is as in {{ps-full|the full program}}.',
        ],
        items: [
          {table: {
            columns: ['', 'Without pre-passes', 'With pre-passes, today'],
            rows: [
              ['A prompt author', 'A full seat, started fresh for each prompt, reading everything itself.', 'A fork of a finished pre-pass with inherited reading; its first-call cache result is measured.'],
              ['The reading', 'Paid by every author, every time.', 'One completed reading inherited by each fork, not a one-time billing guarantee.'],
              ['A worker with no author', 'Dispatched to read its manual, clauses and material itself.', 'The same: the heavy path, an exception with its reason written down.'],
            ],
          }},
          {group: 'Its two seats', sub: 'one still in use, as an exception', cat: 'ib-in'},
          {
            id: 'ps-h-author', cat: 'ib-in', name: 'Prompt author, as a full seat', toc: 'Full-seat prompt author',
            in: 'Read everything the worker would need, from scratch, then wrote its prompt; the next prompt started another fresh seat.',
            lives: 'Claude Opus 5.5 · max, then xhigh, as today.',
            back: 'The seat ladders [ap:UM3CSW], `prompt_authors`; today: the Universal template [ap:CDRDBM] §2 and PRE-PASS AND FORKS [ap:EVN89Y] (a one-use author is a fresh pre-pass with one fork).',
          },
          {
            id: 'ps-h-heavy', cat: 'ib-in', name: 'The heavy path',
            in: 'A worker dispatched with its role manual, clauses and material, reading them all itself, with no prompt author.',
            lives: 'The worker\'s own seat, from its ladder.',
            back: 'The Universal template [ap:CDRDBM] §2: kept as an exception.',
          },
        ],
      },
      {
        id: 'ps-where',
        aside: true,
        title: 'Where each seat is set',
        sub: 'the pages and the code, for today\'s seat',
        lead: [
          '**This tab names the row and the page; the page holds today\'s seat.** Seats move when a ladder line moves or CAST changes, so read the page before relying on a seat named here.',
        ],
        items: [
          {group: 'The pages', cat: 'ib-you'},
          {list: [
            ['🪜 SEAT LADDERS [ap:UM3CSW]', 'Your page. Every role\'s seats in three rungs (preferred, acceptable, last resort), and `roles:`, which role uses which ladder. The rows this tab names: `conductor`, `implementers`, `prompt_authors`, `consolidators`, `spec_authors`, `series_authors`, `test_authors`, `planners`, `findings`, `deciding`, `navigators`, `wallclock_optimizers`. The `implementers` note: DeepSeek is on no implementer ladder; it implements through the relay\'s step-down row, and outside a relay only in a program you name, under the DeepSeek template.'],
            ['✅ CAST [ap:DDXU5A]', 'Every agent and its model; its helper paragraph, the one place that names the helpers and their order; *Fallbacks*: where DeepSeek may implement, its step-up `quick-sol61-high`, and its seats under every guardrail of the DeepSeek template.'],
            ['🧱 UNIVERSAL BRIEF TEMPLATE [ap:CDRDBM]', 'The full program\'s pieces, when each runs, and the line that sends a Conductor to the DeepSeek template.'],
            ['🐋 … DEEPSEEK IMPLEMENTERS [ap:64LSA4]', 'What DeepSeek adds, item by item, and its knobs, its cast by ladder row among them.'],
            ['🔁 RELAY SERIES [ap:L3WEGW]', 'The relay\'s shape, its cast (the interim step-down and step-up lists among them) and *The series audit*; its guidance [ap:24ZVP5] for the front end, the piece check and the stops.'],
            ['PRE-PASS AND FORKS [ap:EVN89Y] · SEATS [ap:H7FOFB] §4c', 'What forks from a pre-pass, and how one is started, forked and extended.'],
            ['READINESS READING [ap:31ZMEB]', 'Which legs get a reading, on which seat, and how its author answers.'],
          ]},
          {group: 'The code', cat: 'ib-batch'},
          {list: [
            ['`scripts/oc_seat.py`', '`dispatch --lead` starts an ordinary lead seat with the caller\'s agent, program and socket; the socket supplies its reading assignment. `fork --base ID --socket S` gives a fork its own job. `resume` starts a native generation without sending input.'],
            ['`scripts/oc_relay.py`', '`start` arms the series; `step_series` advances it under the actual program-seat holder. `Runtime.start_stage` uses `choose_seat`, dispatches the stage and records its actual input. `record_submission` commits typed hand-ups and verdicts; a passed ring plus that row releases the stage. `build_prescreen` and step-driven `run_audit_pair` close the series. `RelayStore` owns the records; Workflowy is a one-way projection.'],
          ]},
          {group: 'The step-up, shape by shape', cat: 'ib-relay'},
          {note: '**Two shapes, two step-ups, each from its own page.** With DeepSeek in the full program: `quick-sol61-high`, from CAST *Fallbacks*. In a relay series: `quick-sol61-xhigh`, then `quick-sol61-max`, the relay template\'s interim list until a `step_up` ladder row exists.'},
        ],
      },
    ],
  }, {
    id: 'conductors',
    title: '🎼 Conductors',
    columns: ['In plain words', 'Exactly', 'Who does it'],
    jump: true,
    glance: {
      title: 'At a glance',
      sub: 'a Conductor in seven questions, a quick program beside a full one',
      columns: ['The question', 'In a quick program', 'In a full program', 'The same in both'],
      rows: [
        {section: 'cd-modes', kind: '1 · Quick or full?', sub: 'two modes, and promotion', cells: [
          '**One bounded job**, one worker at a time, light records. You judge the result.',
          '**The whole procedure**, with the pieces the work needs: parallel workers, a spec, audits.',
          'Room owns the recorded quick/full kind. The current program lead uses `oc.sh promote` for quick-to-full promotion; a root-note profile alone changes no managed kind.',
        ]},
        {section: 'cd-start', kind: '2 · How does it start?', sub: 'one short message, then its reads', cells: [
          '*Follow the quick page; here is the program and its job.* Three reads, and it is ready.',
          '*Follow INIT; here is the program*, with the Briefs explicitly supplied for this invocation. Read actual model and seat facts through Room.',
          'A **script** writes the message, never an agent. It only points: rules on pages, state in the program.',
        ]},
        {section: 'cd-continue', kind: '3 · How does it continue?', sub: 'itself, or the Manager', cells: [
          'Its state is one block on the root. A successor reads it and asks: where does the program stand?',
          'At its target it writes a **baton**, publishes its report, and seats its own successor.',
          'A planned handoff and Manager resume use their own seating acts and explicit inputs; neither reconstructs missing facts from an old message.',
        ]},
        {section: 'cd-reach', kind: '4 · How do you reach it?', sub: 'and how it asks back', cells: [
          'The **job** is its assignment. Your next request is a **follow-up**: a new leg, even when it is done.',
          '**Briefs:** written by the Manager for the start of a session: your words quoted, its own sentences marked as its own.',
          'A **steer** lands in its conversation, labelled with its true sender. Unsure, it **asks the Manager**.',
        ]},
        {section: 'cd-prompts', kind: '5 · Who writes the prompts?', sub: 'the reading pass and its forks', cells: [
          'The job is the first prompt. Later: the Conductor, or a fork of one small reading pass.',
          'A reading pass (a [[pre-pass]]) reads once. A fresh fork of it writes each worker\'s prompt.',
          'Three writers: the Conductor, the Manager, or a **prompt author**. The worker reads its prompt, and little else.',
        ]},
        {section: 'cd-next', kind: '6 · Who works next?', sub: 'the same worker, or a fresh one', cells: [
          'The same worker if it has room, else a fresh one. One note per piece.',
          'The same choice, plus a consolidator once results multiply.',
          'A full worker is never pushed: a clean stop says `continues`; an interrupted piece keeps `PARTIAL`.',
        ]},
        {section: 'cd-context', kind: '7 · How full is it?', sub: 'context, targets, the handoff', cells: [
          'It saves the continuation and follows its current handoff and covering-stop instructions; Room owns seat and stop facts.',
          'It checks after every worker and before every start. At its target, it hands off.',
          'One tool, `context_status`: how full, and its own target. **A target, not a wall.**',
        ]},
      ],
      whyTitle: 'What to hold on to',
      why: [
        '**A Conductor conducts; it never does the work.** It starts workers, reads what they bring back and decides what is next. {{cd-how|How a Conductor works}}',
        '**The program outlives every conversation.** The next Conductor carries on from the records, so nothing that matters may live only in a conversation. {{cd-continue|How it continues}}',
        '**Scripts start things; pages hold the rules.** The start message is fixed words that only point, whoever starts the Conductor. {{cd-start|How it starts}}',
        '**No number lives here.** Every target, default and limit belongs to a page or to the code, named beside it. {{cd-pages|Pages, commands and code}}',
      ],
    },
    sections: [
      {
        id: 'cd-how',
        title: 'How a Conductor works',
        sub: 'the big picture, in plain words',
        lead: [
          '**A Conductor is the agent that owns a program.** It does none of the work itself. It starts workers, reads what they bring back, and decides what happens next, until the job is done or it needs you.',
          'A Conductor lives in a conversation, and every conversation ends: it fills up, it finishes, or it dies. The program does not end with it. The next Conductor picks the program up from its records, under the next number: -001, -002, -003.',
          'This tab answers seven questions about that, in the order of the table above. Each section opens with the short answer. The rows under it open to the details, the exact words, and the page that holds the rule.',
        ],
        cards: [
          {cat: 'cd-both', title: 'What a Conductor does', lines: [
            'Starts each worker and waits for it. Reads its result. Decides the next step, and records it. Sees that every worker gets a good prompt: it writes one itself, or has a prompt author write it. Keeps the program\'s state current, so that a successor can carry on.',
          ]},
          {cat: 'cd-limit', title: 'What it never does', lines: [
            'The work itself: a Conductor edits no code. It never changes what you asked for, never makes a decision that is yours, and never runs beside a second Conductor of the same program.',
          ]},
          {cat: 'cd-you', title: 'What you do', lines: [
            'Say what you want, to the Manager. Answer the question a halted program asks. Judge the result. You never have to start a Conductor, feed it or watch how full it is: scripts and the Conductor do that.',
          ]},
        ],
        items: [
          {group: 'One program, start to finish', sub: 'a quick program, the simplest case', cat: 'cd-quick'},
          {code: [
            '# 1 · you ask the Manager for a job; a fork (a copy of that conversation) writes it down and launches it',
            '# A holds Dan\'s words, P the Purpose; choose the actual EXCLUSIONS',
            'oc.sh quick --parent "‹session Dock›" --title "…" --job FILE --route scouted --row CODE --exclusions EXCLUSIONS --authority-file A',
            '# use the returned root; typed queue inputs are separate from launch',
            'oc.sh card "[ap:ROOT]" --purpose-file P',
            '# 2 · the script makes the program\'s root and its job note, then starts Conductor -001 with one fixed message',
            'You are the CONDUCTOR. Read [ap:XUWU84] and follow it. Quick program at [ap:ROOT]; its job is [ap:JOB]. Read all three in full, in one parallel batch. Registry session number 001. human_present: false.',
            '# 3 · the Conductor reads those three, then each Project Map\'s rules; it prepares the first prompt and starts one worker',
            '#     (on the fresh and fork routes the launch has already started that worker, and the job note is its prompt)',
            'oc_seat.sh quick --agent ‹worker agent› --socket "[ap:JOB]" --program "[ap:ROOT]" --row CODE --no-wait',
            '# 4 · it arms a completion ring on the actual worker input, then ends its turn',
            'oc.sh ring --on M-<n>',
            '# 5 · the worker writes its Result into the job note; the Conductor reads it and decides',
            '#     continuing program: oc.sh card --waiting --covers M-<n>',
            '#     done only when the whole program is finished: record its result and card, then use the final stop',
            '#     continues: a new note for the next piece, and the next worker (the same one, if it has room)',
            '#     it needs you: it asks the Manager first; with no answer, it halts on one question',
          ]},
          {group: 'Who does what', sub: 'you, the Manager, a script, the Conductor, a worker', cat: 'cd-both'},
          {table: {
            columns: ['What', 'Who', 'How'],
            rows: [
              ['Saying what the program is for, and judging what comes back', '**You**', 'To the Manager, in your own words. Your launch words are kept on the program as its authority.'],
              ['Writing the job (quick) or the seed and the Briefs (full), and launching', '**The Manager**, usually through a fork', '`oc.sh quick` for a quick program; `oc.sh launch` for a full one. {{jobs/forklift|A fork that launches a program}}'],
              ['The start message, the session\'s number and title, binding its id', '**A script**', 'Fixed words, no model. {{cd-start|How it starts}}'],
              ['Reading in, and deciding each next step', '**The Conductor**', 'By the page its start message names.'],
              ['Each worker\'s prompt', '**The Conductor**, the Manager, or a prompt author', '{{cd-prompts|Who writes the prompts}}'],
              ['The work', '**A worker**', 'It reads its prompt, works, and writes its `## Result` where the prompt says.'],
              ['Choosing who does the next piece', '**The Conductor**', 'The same worker if it has room, else a fresh one. {{cd-next|The next worker}}'],
              ['Watching its own context, and handing off', '**The Conductor**', '`context_status`, then the handoff. {{cd-context|Context}}'],
              ['Starting the next Conductor', '**The Conductor** itself, or **the Manager**', '{{cd-continue|How it continues}}'],
              ['A decision only you can make', '**You**, through the Manager', 'The Conductor asks the Manager first, and halts only what needs the answer. {{cd-reach|Reaching it}}'],
            ],
          }},
          {note: '**A held program lead uses `oc.sh card --waiting --covers M-<n>` while the program continues.** Use `--done` only when the whole program is finished: it writes `programs.stance=done` and emits `stop-done` to `role:inbox`, even without --close or with waiting rings. An open, unpaused quick program with no Keep mark also auto-seals. Non-lead workers retain ordinary `--done` input coverage and their finished-worker closes.'},
          {note: '**Quick or full: every row in this tab says which, by its colour.** Green rows are a quick program\'s, violet rows a full program\'s, blue rows hold in both. The third column always says who does it: you, the Manager, a script, the Conductor, a prompt author or a worker. And every opened row ends with *Where it is written*: the page, and the code, that own the rule.'},
        ],
      },
      {
        id: 'cd-modes',
        title: 'Two modes',
        sub: 'quick, full, and promotion',
        lead: [
          '**A Conductor runs a recorded quick or full program.** Room owns `programs.kind`; the root note holds authored procedure and work evidence. A missing kind is not recorded, not full by default.',
          'Promotion continues the same work under the full procedure. The current program lead uses `oc.sh promote "[ap:ROOT]"` for the managed quick-to-full change: it is idempotent on full and refuses a null kind. Changing a note is not that act, and `declare_kind` cannot overwrite a recorded kind. Authored procedure records are separate; automatic registry, archive and Brief projection remain unresolved.',
        ],
        cards: [
          {cat: 'cd-quick', title: '⚡ A quick program', lines: [
            'One bounded job. One worker at a time, as many in turn as the job needs. Its settings and its state are two small blocks in the root\'s note. No independent audit: you or the Manager judge the result. Its whole procedure is one page.',
          ]},
          {cat: 'cd-full', title: '🧭 A full program', lines: [
            'Work that needs the full procedure: several workers side by side, a specification to agree before code, independent audits, or roles that must not see each other\'s work. It keeps a state record of its own, and the Manager speaks to it through Briefs.',
          ]},
          {cat: 'cd-both', title: '⬆ Promotion', lines: [
            'When the work needs the full procedure, preserve the job, authority and results and record that need. The current program lead uses `oc.sh promote` for managed kind, then maintains the authored procedure records separately. A note-only switch or a second worker alone does not establish promotion.',
          ]},
        ],
        items: [
          {group: 'What decides the mode', cat: 'cd-both'},
          {
            id: 'cd-m-field', cat: 'cd-both', name: 'The one deciding field', toc: 'The deciding field',
            in: 'The program\'s actual recorded kind, quick or full.',
            lives: '`Room.program_kind` reads `programs.kind`. Birth chooses `--quick` or `--full`; seeded launch requires an explicit matching choice; resume reads the existing kind. Null is not recorded, never full by default.',
            back: '**Core and Room** own managed kind; the launch owner supplies the actual mode inputs.',
            brief: [
              {title: 'Why one field', lines: [
                'Birth records its explicit kind. Seeded launch compares the requested kind with Room and refuses a mismatch; resume reads Room before composing its input. None reads `profile: quick` from a Workflowy note to decide managed kind.',
              ]},
              {title: 'What it is not', lines: [
                'A title, emoji, policy block or quick_state is authored evidence, not a managed program/session binding. Preserve the work records without using them to synthesize an absent Room fact.',
              ]},
            ],
            runLabel: 'Complete launch modes · choose actual values',
            run: [
              'oc.sh launch "[ap:ROOT]" --birth --full --exclusions EXCLUSIONS --model MODEL --variant LEVEL --brief "[ap:BRIEF]"',
              'oc.sh launch "[ap:ROOT]" --seeded --quick --model MODEL --variant LEVEL --job "[ap:JOB]"',
              'oc.sh launch "[ap:ROOT]" --resume --model MODEL --variant LEVEL',
              '# birth and seeded calls choose exactly one of --quick or --full',
              '# EXCLUSIONS, MODEL, LEVEL, job and Brief are actual authorized inputs, not defaults',
            ],
            fields: [
              ['A full program', 'Its recorded kind selects the full-program composer. An absent kind or program is a named refusal, not a full-program fallback.'],
              ['Declared exclusions', 'Birth requires explicit exclusions; seeded launch and resume require the recorded exclusions. Neither guesses them from the root note.'],
              ['Started by hand', 'A sentence alone does not bind a program seat or session. Human-start binding remains unresolved. {{cd-start/cd-s-hand|Started by hand}}'],
              ['Where it is written', '`oc_launch.birth_program`, `launch_seeded`, `resume_program`; `Room.program_kind`; `engine.state.programs.declare_kind`.'],
            ],
            fine: [
              '- The primary holder may declare an absent kind on an existing program row. `declare_kind` is idempotent for the same kind and refuses a conflicting recorded kind; it creates no program row.',
              '- Birth, seeded launch and resume are distinct acts. Root-note session and archive fields remain authored evidence, not managed bindings.',
            ],
          },
          {group: 'The two, side by side', cat: 'cd-both'},
          {table: {
            columns: ['', '⚡ Quick program', '🧭 Full program'],
            rows: [
              ['**What it is for**', 'One bounded job whose result you or the Manager can judge directly.', 'Work that needs units or waves, a specification to lock, independent audits, or roles kept blind to each other.'],
              ['**Its procedure**', 'One page: ⚡ QUICK PROGRAM [ap:XUWU84].', 'INIT [ap:QE4RXD], and the Toolkit pages it names.'],
              ['**Workers**', 'One primary worker at a time, as many in turn as the job needs. Support beside it (a prompt author, helpers) is supplied unasked.', 'As many as the work needs, side by side where it splits. The same support, plus a consolidator once results multiply.'],
              ['**Its assignment**', 'The job note: the contract, the first worker\'s prompt and the place of its result, in one.', 'Its [[SkyView]] and its [[Brief|Briefs]]; a specification when one is written.'],
              ['**Its state**', '[[quick_state|`quick_state`]], a block in the root\'s note.', '[[ConductorState]], an Anchor Point of its own under the root.'],
              ['**Checking the work**', 'No independent audit. You or the Manager judge it.', 'An audit only if you allowed one, at the bar you set.'],
              ['**Its start**', 'Three reads, then each Project Map\'s standing rules.', 'About fifteen core pages, then the program\'s records. {{cd-start|How it starts}}'],
              ['**When its Conductor is full**', 'It saves its continuation and follows the current handoff and covering-stop instructions.', 'It writes a baton and seats its own successor. {{cd-continue|How it continues}}'],
            ],
          }},
          {group: 'Promotion', sub: 'a quick program becomes a full one, in place', cat: 'cd-quick'},
          {
            id: 'cd-m-promote', cat: 'cd-quick', name: 'Promotion to the full procedure', toc: 'Promotion',
            in: 'The job has outgrown one worker at a time: its Conductor turns the program into a full one, where it stands.',
            lives: 'The current program lead calls `oc.sh promote "[ap:ROOT]" --json`. `programs.promote` checks that lead\'s program-seat authority and performs a quick-to-full compare-and-set; it is idempotent on full and refuses null kind. A root-note edit is not a managed kind change; `declare_kind` still refuses conflict and is not the promotion act.',
            back: '**The current program lead** promotes managed kind; **the Conductor** maintains the authored records separately.',
            brief: [
              {title: 'When', lines: [
                'When the same job, its contract and writes unchanged, would be served better by workers in parallel, or by the full procedure\'s stricter record: several pieces to track, a contract worth writing down and locking, an audit. A worker\'s Result says whether the rest of the work splits, and the Conductor weighs that at every return.',
                '**Never for a second worker alone.** A quick program runs as many workers in turn as it needs.',
              ]},
              {title: 'Why it does not ask', lines: [
                'Nothing of yours changes. The job stays one contract with one result for you to judge. Your scope, your writes, your choice of worker and your no-audit all carry over. Only the procedure and its records change, and those are the Conductor\'s. It asks only when one of your decisions would have to change.',
              ]},
              {title: 'What you see', lines: [
                'A DECISION under the root, with a short For the human page saying why. The root is renamed from `⚡ QUICK PROGRAM · …` to `PROGRAM · …`, and its first line says that INIT now governs.',
              ]},
            ],
            runLabel: 'Managed promotion, then separate authored records',
            run: [
              'oc.sh promote "[ap:ROOT]" --json',
              '# 1 · the DECISION, beneath the root, with its For the human child',
              '⚖️ DECISION · promote to the full procedure · on [ap:‹what showed it›] · conductor · ‹why, in a line›',
              '# 2 · a ConductorState beneath the root: what is in flight, the last decision, the next step',
              '# 3 · preserve the authored policy and quick history; neither changes Room kind',
              '# the promote command changes managed kind; declare_kind is not a quick-to-full transition',
              '# queue updates, if authorized separately, require the actual class, care and words',
              '# 4 · the root is retitled:   ⚡ QUICK PROGRAM · ‹title›   becomes   PROGRAM · ‹title›',
              '# 5 · read Room kind after the actual promotion receipt; authored records are separate',
            ],
            fields: [
              ['What carries over', 'The job, as contract and Brief. Every landed Result, in order. Your decisions: scope, writes, the worker, no audit you did not allow, and your or the Manager\'s judgment of the result.'],
              ['What a promoted program is', 'Usually still small. `profile: minimal` is the full procedure in its smallest shape: one worker, one report, your acceptance. It grows only if the work needs more.'],
              ['Continue or hand over', 'If the Conductor has room for a full Conductor\'s start-up reads (about 200K tokens, the quick page\'s own estimate) and for the work ahead, it does those reads and carries on. Otherwise it saves the continuation and uses `oc.sh handoff` with the actual handled input, successor model and thinking level.'],
              ['Half done', 'A promotion found half done is finished first, by whichever Conductor finds it.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *Promotion to the full procedure*; INIT [ap:QE4RXD], its opening lines; the catalogue of settings [ap:QZHOPS] for `profile: minimal`.'],
            ],
            fine: [
              '- `oc_promote.main` performs zero Workflowy writes. Automatic fixture, registry and Brief projection remain unresolved; the managed kind act does not prove those separate features.',
              '- Parallel pieces after a promotion are Result sockets at the root, never units: a unit would add its own closure, and your acceptance before dependent work.',
              '- A doorbell that waits on the promoting Conductor rings when it stops, which can be before the work is done. {{edges|Edge cases}}',
            ],
          },
          {note: '**A quick program that is done is not closed to you.** Your next request to it is a follow-up: it continues the same program as a new leg, whether the program is running, halted or done. {{cd-reach/cd-r-followup|A follow-up}}'},
          {note: 'How a quick program is launched, its three routes and its doorbell are in the Jobs tab: {{jobs/quick-program|Quick program}}.'},
        ],
      },
      {
        id: 'cd-start',
        title: 'How it starts',
        sub: 'one short message, then its reads',
        lead: [
          '**Every Conductor starts from one short, fixed [[start message|message]] that a script writes. No agent writes it.** It says which page to follow ([[INIT]] for a full program, the [[quick page]] for a quick one) and which program this is. It carries no instructions of its own: the instructions live on pages, and the state lives in the program.',
          'What the Conductor reads next depends on the mode. A quick Conductor reads three things and is ready. A full Conductor reads the core of the Toolkit, then the program\'s own records.',
        ],
        cards: [
          {cat: 'cd-quick', title: 'A quick program\'s start', lines: [
            '*Follow the quick page. Quick program at ‹root›; its job is ‹job›. Read all three, in one batch.*',
            'Three reads, then each Project Map\'s standing rules. Nothing else until a piece of the work calls for it.',
          ]},
          {cat: 'cd-full', title: 'A full program\'s start', lines: [
            '*Follow INIT. Seeded program at ‹root›* (later: *Resuming from ‹root›*), with any explicitly supplied Briefs. Read actual model and seat facts through Room.',
            'About fifteen core pages in one batch, then the root, its state record, the SkyView and its Briefs.',
          ]},
        ],
        items: [
          {group: 'The start message', sub: 'the scripts and the Toolkit call it the ignition', cat: 'cd-both'},
          {code: [
            '# a full program, its first session',
            'You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. Seeded program at [ap:ROOT]. Registry session number 001. human_present: false. Brief: [ap:BRIEF].',
            '# a full program, a later session',
            'You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. Resuming from [ap:ROOT]. Registry session number 004. human_present: false. Brief: [ap:BRIEF].',
            '# a quick program, its first session',
            'You are the CONDUCTOR. Read [ap:XUWU84] and follow it. Quick program at [ap:ROOT]; its job is [ap:JOB]. Read all three in full, in one parallel batch. Registry session number 001. human_present: false.',
            '# a quick program, a later session',
            'You are the CONDUCTOR. Read [ap:XUWU84] and follow it. Resuming quick program at [ap:ROOT]; its job is [ap:JOB]. Read all three in full, in one parallel batch. Registry session number 002. human_present: false.',
          ]},
          {
            id: 'cd-s-message', cat: 'cd-both', name: 'The start message',
            in: 'A signpost, not a prompt: who you are, which page to follow, which program.',
            lives: 'The pure launch composers name the page, program, seat number and human_present value. Full-program launch adds only the Briefs supplied for that explicit invocation; quick-program launch adds the supplied job when present. No model stamp is appended.',
            back: '**A script** composes and sends it. No agent, and no model.',
            brief: [
              {title: 'Why so short', lines: [
                'Everything a Conductor needs is already written down: how to conduct, on the Toolkit\'s pages; what this program is and where it stands, in the program. So the message only has to point. A longer one would be a second copy of the instructions, and the two would drift apart.',
              ]},
              {title: 'The same words, whoever starts it', lines: [
                'Birth, seeded launch, resume and planned handoff have distinct acts. The two launch composers below use only their explicit arguments; they do not read note YAML, infer old Briefs or append model facts. {{cd-continue|How it continues}}',
              ]},
            ],
            fields: [
              ['The page', 'INIT [ap:QE4RXD] or ⚡ QUICK PROGRAM [ap:XUWU84], selected from the actual recorded kind by the launch act. {{cd-modes/cd-m-field|The deciding field}}'],
              ['The verb', 'The explicit `resume` argument selects *Seeded program at* or *Resuming from* in `compose_ignition`, and *Quick program at* or *Resuming quick program at* in `compose_quick_ignition`. It is not inferred from the seat number. Planned handoff has its own opening in `oc_handoff._handoff_m1_body`; these composer branches do not describe every continuation input.'],
              ['The number', 'The actual Room program-seat number. A root-note registry is authored evidence, not the number allocator or session binding. Read actual Room seat/session facts.'],
              ['`human_present`', 'The launch caller supplies this invocation setting: `--human-present` records `true`; omitted means `false`. The pure composers print the supplied boolean, not a presence detector. With `false`, the Conductor skips ceremonial start-up questions, publishes its status and proceeds within existing authority. It is never extra permission: a substantive missing input, human-reserved ruling or HALT still stops the piece that needs it.'],
              ['Briefs and the model', 'Repeatable `--brief "[ap:BRIEF]"` supplies full-program launch readings explicitly. Model and seat facts come from Room; an absent value stays not known. A current tenure reader returns `briefs_known: false`, not a reconstructed invocation reading set.'],
              ['A quick program\'s job', '`compose_quick_ignition` uses its explicit job argument when supplied. It reads neither a policy block nor full-program Briefs.'],
              ['Where it is written', '`oc_launch.compose_ignition`, `compose_quick_ignition`, `launch_seeded` and `resume_program`; current Brief projection: `oc_view_story._room_brief_tenures`.'],
            ],
            fine: [
              '- Authored registry/session/archive fields do not declare managed identity or prove an automatic registry or split-archive projection. Those projection features remain unresolved.',
              '- Read the actual program seat and session through Room. A scripted start already binds the seat number; the Conductor does not allocate or activate a separate registry row.',
              '- A Conductor\'s standing instructions (its system prompt) are the same in both modes: they say only that the start message names the page to follow.',
            ],
          },
          {group: 'What it reads next', sub: 'three reads, or the core and the records', cat: 'cd-both'},
          {
            id: 'cd-s-quick', cat: 'cd-quick', name: 'A quick Conductor\'s reads', toc: 'Quick: three reads',
            in: 'Three things, at once: the quick page, the program\'s root, and the job. Then the rules at the top of each Project Map.',
            lives: 'One parallel batch of three reads; then the root note, and only that, of every map the program names. No INIT, no state record of its own, no Briefs.',
            back: '**The Conductor**, as its start message tells it.',
            brief: [
              {title: 'What each one gives it', lines: [
                '- **The quick page:** the whole procedure for this mode.',
                '- **The root:** the program\'s settings (its [[policy]]) and where it stands ([[quick_state|`quick_state`]]).',
                '- **The job:** what you asked for. Its note is the contract, the first worker\'s prompt and the place of its result.',
                '- **Each Project Map\'s root note:** its standing rules, which bind the prompts the Conductor writes, the models it may start and its test plans.',
              ]},
              {title: 'What it reads later, only when it uses the piece', lines: [
                'The guidance for a prompt author, a reading pass, a wall-clock optimizer or a planner, the first time it uses one. A job that needs no support reads nothing more.',
              ]},
            ],
            fields: [
              ['Then, before it starts anything', 'It checks where the program stands: sealed (it stops), done (a follow-up still owed reopens it), halted (is the question answered?), running (is a worker still at work?). It never starts a worker while one may still be running.'],
              ['The goal', 'Elapsed time, from your go to useful work. Few reads are the means, not the point: the context and the checks the job really needs stay in.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor*, and its step 1.'],
            ],
            fine: [
              '- A start message that names no job: the Conductor reads the root, then the job its policy names.',
              '- Root-note registry and archive fields are authored evidence. Automatic registry/split-archive projection and per-invocation Brief projection remain unresolved; read actual managed facts through Room.',
            ],
          },
          {
            id: 'cd-s-full', cat: 'cd-full', name: 'A full Conductor\'s reads', toc: 'Full: the core, the records',
            in: 'First how to conduct: the core pages of the Toolkit. Then this program: its root, its state, what it is for, and its Briefs.',
            lives: 'INIT, then three parallel batches: the core with the root; the state record, the settings, the SkyView and the Briefs; then only what the next step needs.',
            back: '**The Conductor**, by INIT\'s list of required reads.',
            brief: [
              {title: 'The three batches', lines: [
                '- **The core, with the root.** About fifteen pages every Conductor reads at every start: its role, the universal rules, the shape of its state record, the context rules, its authority, how to start workers and what to do when one returns, the contract with the Manager, how to report to you. With them: the program\'s root, its children by title, and every Brief the start message names.',
                '- **The program.** Its state record ([[ConductorState]]), authored settings, SkyView and the current explicit invocation\'s reading set. A historical registry row does not silently add a current Brief.',
                '- **Only what applies.** The scopes still open, the pages the outgoing Conductor listed for it, the contract the next step needs.',
              ]},
              {title: 'Every other page waits for its act', lines: [
                'The Toolkit is far larger than the core. A recipe, or the guidance for one role, is read the first time the session uses it, never up front.',
              ]},
            ],
            fields: [
              ['Then, before it starts anything', 'It checks the program\'s seal, works out what kind of start this is (new, seeded or a resume: it classifies, it never asks you), reconciles every worker that was in flight, and reports: where we are, what is in flight, what it proposes next.'],
              ['On a resume', 'It reads the handoff block of the state record first: the outgoing Conductor\'s baton. {{cd-continue/cd-c-baton|The baton}}'],
              ['How much', 'About 200K tokens, by the quick page\'s own estimate of INIT\'s required reads.'],
              ['Where it is written', 'INIT [ap:QE4RXD]: §2 (the reads; the core is its step 2), §3 (the kind of start) and §5 (a resume).'],
            ],
            fine: [
              '- A full Conductor never loads the role manuals: it cites them by handle in a worker\'s assignment.',
              '- A missing handoff block does not establish why the outgoing Conductor stopped. The successor reads the available records and Room facts, and reports the missing continuation without guessing.',
            ],
          },
          {
            id: 'cd-s-hand', cat: 'cd-both', small: true, name: 'Started by hand',
            in: 'A human-authored opening instruction is not managed seating.',
            lives: '`You are the CONDUCTOR. Read [ap:QE4RXD] and follow it.` can assign reading, but adding a program handle does not bind its session or seat. Human-start binding remains unresolved; do not infer it from the text or implement a bridge.',
            back: '**You** supply the words; managed identity needs its actual core act.',
            fields: [
              ['On a quick program', 'Read its actual Room kind and current instructions. A note profile alone does not establish managed kind or launch admission.'],
              ['Identity', 'A title or authored registry row is evidence, not a session binding. Missing program/seat facts stay not known.'],
              ['Where it is written', 'INIT [ap:QE4RXD], its opening lines and §3; the Handoff module [ap:Q7LJJB] §6, *The one sentence*.'],
            ],
          },
          {note: '**The successor starts from the program\'s continuation record.** A planned handoff and a Manager resume have distinct seating acts: {{cd-continue|How it continues}}.'},
        ],
      },
      {
        id: 'cd-continue',
        title: 'How it continues',
        sub: 'itself, or the Manager',
        lead: [
          '**A Conductor\'s conversation ends; the program goes on.** The outgoing holder can hand off through `oc.sh handoff`, or the Manager can resume an open program through `oc.sh launch --resume`. Both require an explicit successor model and thinking level.',
          '**The continuation lives in the program\'s record; managed state lives in Room.** In a planned handoff the outgoing Conductor writes down where it stopped. If that record is incomplete, the successor reads the available records and reports the gap without guessing.',
        ],
        cards: [
          {cat: 'cd-full', title: 'It seats its own successor', lines: [
            'At its [[context target]], a Conductor saves a [[baton]], publishes its report and uses [[handoff]]. It supplies the actual handled input, successor model and thinking level; the program\'s existing authority and exclusions still apply.',
          ]},
          {cat: 'cd-you', title: 'The Manager starts one', lines: [
            'Whenever there is a reason to continue and no live Conductor: your follow-up to a program that stopped, a Conductor that died, a handoff that failed. The Manager chooses the model and the Briefs; nothing is copied by default.',
          ]},
          {cat: 'cd-both', title: 'Either way', lines: [
            'One recorded program-seat holder at a time, with the next seat number. What the successor knows comes from the continuation record and Room, not from a copy of the old conversation.',
          ]},
        ],
        items: [
          {group: 'Side by side', cat: 'cd-both'},
          {table: {
            columns: ['', 'The Conductor seats its successor', 'The Manager starts a successor'],
            rows: [
              ['**When**', 'At its context target, or when you say "hand off".', 'A reason to continue and no live Conductor: a follow-up, a death, a failed handoff.'],
              ['**The command**', '`oc.sh handoff "[ap:ROOT]" --covers M-<n> --model MODEL --variant LEVEL`', '`oc.sh launch "[ap:ROOT]" --resume --model MODEL --variant LEVEL`'],
              ['**The start message**', 'Names the continuation record first, then Room for what is in flight and what reached the program.', 'The launch owner composes the resume input from the program and supplied Briefs.'],
              ['**The model**', 'Explicit MODEL and LEVEL; there is no model-copy default.', 'Chosen by the Manager: model and thinking level are required.'],
              ['**Briefs and authority**', 'The continuation record names the readings and existing authority; an optional --note-file appends the caller\'s words to the new input.', 'The Manager lists the Briefs needed for this resume; launch does not take an authority-file flag.'],
              ['**What it picks up**', 'A baton written a moment ago.', 'Whatever the last Conductor saved. Nothing, if it died: the new one rebuilds from the records, and says so.'],
              ['**The old row**', 'The seating transaction closes the outgoing row and transfers the seat; the outgoing engine is stopped after the successor input delivery watch.', 'Core seating checks the actual program-seat facts; a resume is not a way around an existing holder.'],
            ],
          }},
          {group: 'A full program', cat: 'cd-full'},
          {
            id: 'cd-c-self', cat: 'cd-full', name: 'It seats its own successor', toc: 'Handoff', cmd: 'oc.sh handoff "[ap:ROOT]" --covers M-<n> --model MODEL --variant LEVEL',
            in: 'At its context target the current program-seat holder hands the open program to a fresh Conductor.',
            lives: 'It saves its [[baton|continuation record]] and publishes its [[Conductor Report]]. The handoff act covers the outgoing input, starts a successor without input, transfers the seat with its first input in one transaction, observes delivery and stops the outgoing engine.',
            back: '**The outgoing Conductor**, holding the program seat.',
            brief: [
              {title: 'In order', lines: [
                '- **The baton.** It overwrites its state record with a handoff block: why it stopped, where, what is still running, any question you have not answered, anything said only in chat, and the next step.',
                '- **Its report.** It publishes this session\'s Conductor Report, with a short For the human page, and links it from the continuation.',
                '- **The actual handled input.** `--covers M-<n>` is the delivered Mail input being covered by this handoff, not a session id or a guessed number.',
                '- **The successor.** Supply its actual provider/model and thinking level. The handoff checks the open lifecycle, recorded exclusions, caller seat and model admission before its effects.',
                '- **The transfer.** The successor starts without input; Core seating checks the expected holder, commits the successor input and carries uncovered seat-addressed messages. The act then observes delivery and stops the outgoing engine.',
              ]},
              {title: 'What the successor inherits, and what it does not', lines: [
                'The successor reads the program\'s ConductorState or quick_state continuation first and Room for managed facts. It does not inherit the old conversation or acquire new permission. Pending human questions remain in the continuation; `--note-file F` may append explicit handoff words.',
              ]},
            ],
            run: [
              '# the outgoing Conductor, from its own turn',
              'oc.sh handoff "[ap:ROOT]" --covers M-<n> --model MODEL --variant LEVEL',
              '# use the actual handled input and selected provider/model; LEVEL is low, medium, high, xhigh or max',
              '# optional --note-file F appends the explicit handoff note to the successor input',
            ],
            fields: [
              ['If the script fails', 'A refusal or lost reply is not permission to repeat the act blindly. Read the actual Room program seat, session rows and returned receipts, and report any unresolved fact. A failure alone does not prove that no successor was created or seated.'],
              ['One at a time', 'The attested caller must hold the program seat. Core compares that holder when seating the successor; a losing concurrent transfer closes its unseated successor and reports the refusal.'],
              ['Where it is written', 'The Handoff module [ap:Q7LJJB] and Program Interface [ap:O2QNOF]. Code: `scripts/oc_handoff.py`, `execute_handoff` and Core `sessions.seat`.'],
            ],
            fine: [
              '- A halt that ends the session, or the final stop, is not a context handoff: the Conductor closes its own row and seats nobody.',
              '- A doorbell on the outgoing Conductor rings at this stop, while the program goes on. {{edges|Edge cases}}',
              '- Record in-flight workers and their actual input numbers in the continuation so the successor can read their Room facts without recreating work.',
            ],
          },
          {
            id: 'cd-c-baton', cat: 'cd-full', name: 'The baton',
            in: 'What the outgoing Conductor writes down so that the next one can carry on without the old conversation.',
            lives: 'The `handoff:` block of its [[ConductorState]]: why it stopped, where, what is still running, any question you have not answered, what was said only in chat, and the next step.',
            back: '**The Conductor**, as its last act before it seats its successor.',
            runLabel: 'How it is written',
            run: [
              'handoff:',
              '  reason: "context 0.71 ≥ 0.70"            # or "human requested"',
              '  stopped_at: "‹what was just recorded, with its handle›"',
              '  in_flight_note: "‹per worker still running: expected to land, or suspected failed›"',
              '  pending_halt: "‹the question you have not yet answered›"',
              '  chat_only_notes: "‹anything said this session that is not yet in Workflowy›"',
              '  next_step: "‹the exact next start or decision, in one line›"',
              '  next_reads: ["[ap:…]"]                    # optional: pages the successor\'s first acts will need',
              '  resume_sentence: "You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. Resuming from [ap:ROOT]."',
              '  successor: {number: NNN, …}               # written once the script has launched it',
            ],
            fields: [
              ['Why it matters', 'The next Conductor reads this block first. Everything else it needs is in the records; this is the part that would otherwise live only in the old conversation.'],
              ['Said only in chat', '`chat_only_notes` is the net for what you said, or the Conductor learned, that is written nowhere else: nothing may slip through a conversation.'],
              ['The rest of the state record', 'Every worker still in flight (with its socket and its session id, entered before the worker is started), the scopes still open, the last decision, the next step, and its own context reading.'],
              ['Where it is written', 'The Handoff module [ap:Q7LJJB] §1; the ConductorState schema [ap:U0PDIS].'],
            ],
          },
          {
            id: 'cd-c-manager', cat: 'cd-both', name: 'The Manager starts a successor', toc: 'A Manager-started successor', cmd: 'oc.sh launch "[ap:ROOT]" --resume --model MODEL --variant LEVEL',
            in: 'A built-in path for an open program that should continue when no current Conductor can do so.',
            lives: 'The Manager supplies the program, explicit successor model and thinking level, and any Briefs for this resume. The launch owner checks Room facts and seats the successor through Core.',
            back: '**The Manager**, on your word or under what you already authorized.',
            brief: [
              {title: 'When it happens', lines: [
                '- **You ask more of a program that has stopped.** Its Conductor finished and closed out; your next request needs a new one.',
                '- **A Conductor died,** or its handoff failed before a successor was seated.',
                '- **A halted program\'s Conductor cannot continue,** and your answer needs someone to act on it.',
              ]},
              {title: 'What is not automatic', lines: [
                'Both handoff and Manager resume require an explicit model and thinking level. The Manager lists the Briefs for this resume (the old one, a fresh one, both or none). The continuation record and Room, not a copied conversation, carry the ongoing work.',
              ]},
            ],
            run: [
              '# a full program',
              'oc.sh launch "[ap:ROOT]" --resume --model MODEL --variant LEVEL --brief "[ap:BRIEF]"',
              '# a quick program: the same command; the script sees that the root is quick and sends the quick start message',
              'oc.sh launch "[ap:ROOT]" --resume --model MODEL --variant LEVEL',
              '# supply the actual provider/model and thinking level under the current resource authority',
            ],
            fields: [
              ['The allocator queue', 'Queue notes, care, class and holds have their own `oc.sh allocator_queue` commands. They are not flags on a launch or resume. Read the recorded queue and choose any separate update from its actual authority.'],
              ['What the new one picks up', 'Whatever the last Conductor saved: its baton, or a quick program\'s `quick_state`. If the old one died before writing it, the new one rebuilds from the records (every worker start is a socket, every ruling a DECISION) and says so in its report.'],
              ['One at a time', 'The launch refuses while another Conductor of the program may still be running, on either backend.'],
              ['Where it is written', 'MANAGING PROGRAMS FROM HERE [ap:8Z49BK], the Program Interface [ap:O2QNOF] and ⚡ QUICK PROGRAM [ap:XUWU84], *Later, from any session*. Code: `scripts/oc_launch.py`.'],
            ],
            fine: [
              '- `--model` and `--variant` are required on every launch and handoff; neither is copied by default.',
              '- MODEL and LEVEL are placeholders for the actual authorized provider/model and thinking level. CAST [ap:DDXU5A] holds the current choices.',
            ],
          },
          {group: 'A quick program', cat: 'cd-quick'},
          {
            id: 'cd-c-quick', cat: 'cd-quick', name: 'A quick program\'s successor', toc: 'Quick: state, then a successor',
            in: 'Its baton is small: one block on the root. A successor reads it and begins by asking where the program stands.',
            lives: 'For a context handoff, the outgoing holder saves [[quick_state|`quick_state`]] and uses the same `oc.sh handoff` act as a full program. A Manager resume uses `oc.sh launch "[ap:ROOT]" --resume --model MODEL --variant LEVEL` when no current Conductor can continue. The successor reads the continuation and the quick page, with managed facts from Room.',
            back: '**The Conductor** saves the continuation and hands off while still holding the seat; **the Manager** owns a later resume.',
            brief: [
              {title: 'What the block holds', lines: [
                'Whether the program is running, done or halted; the note of the piece now in hand; every worker session it started, ids copied; the support it ran (a reading pass, its author forks); the newest Result; the one question for you, when halted; and a short record of what ran.',
              ]},
              {title: 'Why that is enough', lines: [
                'A quick Conductor\'s load is small and its work is one job. The job note, the notes of the later pieces and their Results are the history. `quick_state` only points into them.',
              ]},
            ],
            fields: [
              ['The usual reason for a successor', 'Not a full context: a quick Conductor rarely fills up. It is your next request to a program whose Conductor has finished and closed out. {{cd-reach/cd-r-followup|A follow-up}}'],
              ['After a crash', 'The successor compares the notes and the recorded sessions with what is really running, and never starts a worker while one may still be at work.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84]: *For the Conductor* step 1, *Context*, and *Later, from any session*.'],
            ],
          },
          {group: 'Its forks: one return at a time', cat: 'cd-both'},
          {
            id: 'cd-c-fork', cat: 'cd-both', name: '🍴 A Conductor fork', toc: 'Its forks', cmd: 'oc_seat.sh fork --self --return "[ap:OUTPUT]"',
            in: 'An explicit native self-fork creates a child with role `conductor_fork`, the recorded parent and program, not a new program-seat holder.',
            lives: 'The assigned fork reads the return and current pages it needs, rules and writes within its assigned authority, then leaves an account. Its native conversation inheritance is not a fresh read of mutable Workflowy pages or an inventory of earlier readings. The base reconciles the account before starting what it authorizes.',
            back: '**The Conductor** explicitly starts the fork and retains its actual assignment and completion facts. An authored adoption setting does not start an automatic return action.',
            fields: [
              ['In the App', 'The fork shows for a few minutes beneath its Conductor, with the badge *🍴 Conductor fork*, titled `[ap:PROG]-NNN ▸ 🍴 Conductor fork · ‹what returned›` (`· note` when it was started for a message rather than a return). It never takes its Conductor\'s place in the tree, and never names the program.'],
              ['Steering', 'Send the actual file and caller-chosen kind, for example `oc.sh steer "[ap:ROOT]" --writes --file F`. A question uses `--asks`, a ruling `--rules`; the program recipient resolves through the current holder rather than a guessed fork.'],
              ['Invocation and completion', 'Supply each actual returned output with `--return`. An optional `--note \'short words\'` is inline, short and one line. OpenCode requires the actual plugin-supplied `--before` calling-message boundary, never a guessed ID. The printed session ID and M number identify the assignment; retain its actual completion ring and read the written account with Room facts. A completion ring is not a successful account.'],
              ['Missing integration', 'The automatic return-loop integration remains unresolved: action routing, generated reading packets and delta-reading inventory, typed return-page settlement, next-job dispatch, named wakes and batching, action-level retry/recovery and explicit-call adoption are still substantive requirements. The explicit self-fork and page-blind keyed jobs do not implement that owner. Full requirements remain in the Conductor fork guidance below.'],
              ['On the gauge', 'A fork\'s tokens are the *Conductor fork* slice, right beside *Conductor*. Add the two together when you compare with earlier days: before the forks, *Conductor* held both.'],
              ['Where it is written', '🍴 CONDUCTOR FORK [ap:KBE3LV] in the Toolkit; the specification [ap:CCKOJZ] §9.4 and §9.9. Code: `fork --self` in `scripts/oc_seat.py`; the badge in `transcription-pane/claude_live.py` (`_display_role`, `_lineage`), `opencode_programs.py` (`opencode_row`) and `static/sessions.js` (`nodeRole`); the slice in `scripts/usage_db_sources.py` (`role`).'],
            ],
            fine: [
              '- Not the Manager\'s fork: a [[fork]] is a copy of the Manager\'s conversation, for a job of yours. A Conductor fork is a copy of its Conductor\'s, for one return of its program.',
            ],
          },
          {note: '**A quick program uses the same handoff act.** Its current Conductor saves the quick_state continuation and calls `oc.sh handoff` with the actual handled input, model and thinking level. The act reads the open lifecycle and recorded exclusions, not a separate quick/full handoff mode. A Manager resume remains a distinct route when no current Conductor can continue.'},
          {group: 'When the old one left nothing', cat: 'cd-limit'},
          {note: '**When the continuation is missing, say so.** The successor reads the durable work records and Room for the actual sessions, seat, messages and in-flight work. A missing baton is not proof that the old Conductor died, and an absent fact stays not known. Record before acting so a later successor can distinguish completed work from an unresolved obligation.'},
        ],
      },
      {
        id: 'cd-reach',
        title: 'Reaching it',
        sub: 'Briefs, steers and follow-ups',
        lead: [
          '**There are three ways to tell a Conductor something, and one way it asks back.** A Brief is the talk for the start of a session, written down by the Manager: it quotes your words where it speaks for you and marks its own sentences as its own, and a Conductor cites only the quoted words as yours. A steer drops a message into its conversation while it works. A follow-up is your next request to a quick program. And a Conductor that is unsure **asks the Manager** instead of stopping, and carries on with whatever does not depend on the answer.',
          'Every message says who really sent it. A Conductor acts on *Dan rules:* as your ruling. It takes the Manager\'s own words as words: a question, information or an answer, never a new ruling.',
        ],
        cards: [
          {cat: 'cd-full', title: '📨 A Brief', lines: [
            'The talk you would have with the Conductor at the start of its session, written down by the Manager. It weighs exactly as much as you speaking. Full programs only: in a quick program the job note plays that part.',
          ]},
          {cat: 'cd-both', title: '📨 A steer', lines: [
            'A message put straight into its conversation, labelled with its true sender. A busy Conductor reads it at its next step. It is a Brief by other means.',
          ]},
          {cat: 'cd-quick', title: '↪ A follow-up', lines: [
            'Your next request to a quick program you name, whether it is running, halted or done. Written down first, then sent. It becomes a new leg, never a second job.',
          ]},
        ],
        items: [
          {group: 'From you, through the Manager', cat: 'cd-you'},
          {
            id: 'cd-r-brief', cat: 'cd-full', name: '📨 A Brief',
            in: 'What the Manager tells the Conductor at the start of a session, on your behalf: what matters now, what to do first, what has changed.',
            lives: 'An authored Anchor Point containing the current assignment. Full-program launch takes repeatable `--brief "[ap:BRIEF]"` for the explicit invocation. A root-note registry may record readings as evidence, but it is not an automatic per-invocation Brief writer or managed binding.',
            back: '**The Manager** writes it, normally in your words; the Conductor reads it before its first worker.',
            brief: [
              {title: 'What it is', lines: [
                'A durable stand-in for a conversation. Free prose: two sentences or two pages. One for a single session, or a standing one reused across several. A program can have none.',
              ]},
              {title: 'How much it weighs', lines: [
                'As much as you speaking. The Conductor follows its instructions and takes the freedom it grants. Where it overrides a default of the Toolkit, the override wins. A change it makes to the program\'s settings is still recorded as a DECISION. No Brief can invent a consent you did not give.',
              ]},
              {title: 'Named per session, never inherited', lines: [
                'Each Conductor follows the current contract and reading set named in its continuation and input. A Brief on an earlier row is history, not automatically a current instruction. A Manager resume lists its Briefs explicitly; a handoff points the successor to the saved continuation and may append an explicit note file. The current Room-backed tenure reader returns `briefs_known: false`: the invocation set remains not known unless its actual input supplies it.',
              ]},
            ],
            fields: [
              ['What it can hand over', 'Instructions for the Conductor itself; additions for particular workers (a clause, an attachment); and the shape of the program, as a short *Pieces* block that the Conductor may reshape as the work unfolds.'],
              ['Workers never read it', 'A Brief is for the Conductor. What a worker needs from it, the Conductor (or a prompt author) puts into that worker\'s prompt.'],
              ['A quick program', 'Has no Brief: the job note is its assignment, and a Brief passed at launch is not sent.'],
              ['Where it is written', 'The Program Interface [ap:O2QNOF] §6b; the Universal Brief Template [ap:CDRDBM], *The Pieces block*; MANAGING PROGRAMS FROM HERE [ap:8Z49BK], its section on Briefs.'],
            ],
          },
          {
            id: 'cd-r-steer', cat: 'cd-both', name: '📨 A steer', cmd: 'oc.sh steer "[ap:ROOT]" --rules --file …',
            in: 'A message into the Conductor\'s conversation while it works: a ruling, a correction, an answer, a piece of news.',
            lives: 'It opens with a [[label]] naming its true sender. `Dan rules:` is your ruling, relayed. `Manager-Session-NNN writes:` is the Manager\'s own words, never a ruling.',
            back: '**The Manager** sends it; a script stamps the label from the sender\'s own session, never from a flag.',
            brief: [
              {title: 'What the Conductor does with it', lines: [
                'It treats a steer as a Brief by other means: the same weight, the same limits. It notes in its state that a steer arrived and what it did with it. A change to the program\'s settings still becomes a DECISION.',
              ]},
              {title: 'When it is read', lines: [
                'A busy Conductor reads a steer at its next step. A Claude Conductor in the middle of one long-running command reads it when that command ends. That is why a Conductor waits on its workers in the background, with its turn ended: your message then reaches it at once.',
              ]},
            ],
            run: [
              '# your ruling, relayed by the Manager to the program\'s current Conductor',
              'oc.sh steer "[ap:ROOT]" --rules --file steer.md',
              '# anything that is not a ruling: a question, an answer, a piece of news',
              'oc.sh steer "[ap:ROOT]" --asks --file steer.md',
              '# held until the Conductor\'s current turn has ended, with a copy kept in the program\'s working notes',
              'oc.sh steer "[ap:ROOT]" --rules --queue --record --file steer.md',
            ],
            fields: [
              ['What comes back', 'A [[delivery confirmation]], never an answer. If the Conductor has something to say, it sends a message of its own.'],
              ['How you rule', 'You talk to the Manager. It drafts the message in chat; you say *"send it"*; it goes out as `Dan rules: …`. The Manager never invents a ruling of yours.'],
              ['Where it is written', 'The Program Interface [ap:O2QNOF] §6b; THE SIDE CHANNEL [ap:RIXJ62], *The labels*. Code: `compose` and `voice` in `scripts/oc_steer.py`. In the Jobs tab: {{messages/steer|Steer}}.'],
            ],
            fine: [
              '- You can also steer one of its workers directly (`--sid ‹id›`). That guides how the worker does its job, never what the job is: scope and contract change only through the Conductor.',
            ],
          },
          {table: {
            columns: ['The message opens', 'Who is speaking', 'How the Conductor takes it'],
            rows: [
              ['`Dan rules: … (relayed by Manager-Session-NNN)`', 'You. The Manager passes your ruling on.', 'As your ruling: authority, which it records.'],
              ['`Dan writes: …`', 'You, from your own terminal.', 'Your words: information, a question or an answer.'],
              ['`Manager-Session-NNN writes: …`', 'The Manager, in its own name.', 'A question, information or an answer. Never a new ruling.'],
              ['`Manager-Session-NNN rules, under [ap:X]: …`', 'The Manager, under a delegation you recorded at that handle.', 'A ruling, within that delegation.'],
              ['`… (from Manager-Session-NNN via Inbox-NNN, not Dan; …)`', 'The Manager. The inbox agent only carried it.', 'As the Manager\'s own words. {{ib-relay|What each program receives}}'],
              ['`Inbox-NNN rules, under [ap:9YT8P2]: …`', 'The inbox agent, on a halt that its halt bar clearly answers.', 'A ruling under your standing permission. You or the Manager may override it.'],
              ['`Question from worker on [ap:S] (not Dan).`', 'One of its own workers, asking.', 'It answers at once, in chat.'],
              ['`Seat allocator writes: 🎛️ ALLOCATOR · …`', 'Your seat allocator.', 'Not a Brief: a line it obeys from its next start. {{al-obeys|How programs obey}}'],
            ],
          }},
          {
            id: 'cd-r-followup', cat: 'cd-quick', name: '↪ A follow-up', tag: 'your next request to a quick program',
            in: 'You ask more of a quick program that already exists. It continues that program; it does not start a new one.',
            lives: 'The Manager writes `↪ Follow-up · ‹what›` under the job, your words verbatim, then steers the Conductor: `follow-up [ap:F]: ‹your words›`. The Conductor takes it once and runs it as a new leg.',
            back: '**You** ask; the Manager writes it down and delivers it; the Conductor runs it.',
            brief: [
              {title: 'Written down first', lines: [
                'The note under the job is the request\'s identity from then on. It holds your words whether or not a Conductor is awake to hear them: the message is only the bell.',
              ]},
              {title: 'Running, halted or done', lines: [
                '- **Running:** the Conductor reads it at its next step. It waits behind the piece now in progress: one primary worker at a time.',
                '- **Done:** it reopens the program. If no Conductor is live, the Manager starts a successor, with your words as its authority.',
                '- **Halted:** it waits behind the open question, unless your words answer it. The Manager shows you the question too.',
              ]},
              {title: 'Taken once', lines: [
                'The Conductor records `⚖️ DECISION · follow-up · on [ap:F] · Dan via ‹Manager›`, quoting you: that is your word on scope and writes. A follow-up that a DECISION already cites is never taken twice, however often it arrives.',
              ]},
            ],
            fields: [
              ['Not a second job, not a promotion', 'A request you make of a program is a follow-up. A request you did not make of it is a new job, however close its subject.'],
              ['A sealed program', 'A [[seal|sealed]] program takes none until you reopen it: 🔓 Unseal in the App, or `oc.sh seal "[ap:ROOT]" --reopen`.'],
              ['The status page', 'The steer may carry your words for the allocator in `--queue-note-file` (or `--queue-note` for a short note; `--queue-class`, `--queue-care-file`, `--queue-hold-file`), which adds or updates the program\'s entry. Delivered, the `follow-up [ap:F]:` line lifts a hold whose release is `resume`; `--keep-hold` keeps it.'],
              ['Not the Follow-up of the Jobs tab', 'There, a follow-up is one more message to an idle agent (`oc.sh seat resume`). That is a tool a Conductor may use to run your request. {{jobs/follow-up|Follow-up}} · {{cd-next|The next worker}}'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *Follow-ups: Dan\'s next request*.'],
            ],
            fine: [
              '- A full program has no follow-up notes. More work for it is a new Brief or a steer, and a Manager-started successor when no Conductor is live. {{cd-continue/cd-c-manager|The Manager starts a successor}}',
              '- When a follow-up changes what the program is for, the Manager rewrites the Purpose on its 📇 Card.',
            ],
          },
          {group: 'From it, to the Manager and to you', cat: 'cd-both'},
          {
            id: 'cd-r-asks', cat: 'cd-both', name: '🙋 It asks the Manager', cmd: 'oc.sh steer --manager --asks --file …',
            in: 'A Conductor that is unsure asks instead of [[HALT|halting]], and keeps working on whatever does not depend on the answer.',
            lives: 'A message, not a call that waits: the question and its own recommendation, at most 1,500 characters. The answer comes back as a steer.',
            back: '**The Conductor** asks; the Manager answers, or brings the question to you.',
            brief: [
              {title: 'Why a message, and not a question that waits', lines: [
                'The answer may need you, and that can take a while. So the Conductor does not hold its turn open. It gets a delivery confirmation, carries on with the rest, and is woken by the steer that brings the answer.',
              ]},
              {title: 'What the Manager may answer', lines: [
                'Anything your launch words or a standing delegation already cover. A decision that is new and yours it never invents: it tells the Conductor to carry on with the rest, and brings you the question, drafted for your *"send it"*.',
              ]},
              {title: 'And if nobody answers', lines: [
                'A quick program\'s Conductor with nothing else to do sets a 30-minute timer and ends its turn. No answer by then, or an answer that keeps the question for you: it halts, with the one question and its recommendation. It never sends the question twice.',
              ]},
            ],
            fields: [
              ['Where the question goes', 'To the Manager on duty. While the [[inbox agent]] covers, to the inbox, which batches it for the Manager. {{ib-reaches|What reaches it}}'],
              ['What is not a question', 'A write the job already grants. And a small worry: the Conductor just says it in its messages and its record, where the boom reads it, and you or the Manager may answer by steer.'],
              ['A halt', 'The last resort. In a full program only the piece that needs the answer stops, and the rest goes on.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], step 5; INIT [ap:QE4RXD] §3; THE SIDE CHANNEL [ap:RIXJ62], which owns the 1,500 characters. The 30 minutes are the quick page\'s. In the Jobs tab: {{messages/steer-manager|An agent asks the Manager}}.'],
            ],
          },
          {
            id: 'cd-r-worker', cat: 'cd-both', small: true, name: '💬 A worker asks it', cmd: 'oc.sh ask "[ap:ROOT]" --wait --max 540',
            in: 'A worker with a question for its Conductor asks, and waits for the answer.',
            lives: 'It arrives as `Question from worker on [ap:S] (not Dan).`, only between the Conductor\'s turns, never into one. The Conductor answers at once, in chat, in a few sentences.',
            back: '**A worker** asks; the Conductor answers.',
            fields: [
              ['An answer that changes the contract', 'Is a ruling: the Conductor records it like any other.'],
              ['A question only you can answer', 'The Conductor tells the worker to carry on with the rest, and asks the Manager itself.'],
              ['Where it is written', 'The Program Interface [ap:O2QNOF] §6c; ⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor*. In the Jobs tab: {{questions/ask|Ask}}.'],
            ],
          },
        ],
      },
      {
        id: 'cd-prompts',
        title: 'Who writes the prompts',
        sub: 'the reading pass and its forks',
        lead: [
          '**A worker starts with almost nothing: one prompt. Who writes that prompt is one of the Conductor\'s most important choices.** There are three possible writers: the Conductor itself, the Manager, or a **prompt author**, an agent whose whole job is to read what the worker would have read and write its prompt.',
          'A prompt author inherits already-read background, not a guaranteed warm cache. The heavy reading is done **once**, by a reading pass called a [[pre-pass]], which then stops. Each new prompt is written by a fresh **fork** of that finished reading, with its own socket assigning whose prompt to write and which current inputs to read.',
        ],
        cards: [
          {cat: 'cd-both', title: '1 · The pre-pass reads once', lines: [
            'A session reads the background (what the program is for, the manuals, the Project Map\'s rules and gotchas, the list of code topics), says what it read, and stops. It writes no prompt.',
          ]},
          {cat: 'cd-both', title: '2 · A fork writes one prompt', lines: [
            'For each worker, the Conductor forks the finished reading into a new session and gives it a note: whose prompt, for which agent, and what is new since. The fork writes the worker\'s whole prompt.',
          ]},
          {cat: 'cd-both', title: '3 · The Conductor checks, then starts', lines: [
            'It reads the prompt (purpose, gotchas, contract, test plan, writes), fixes a small slip, and starts the worker on it. The worker runs light: its prompt, and little else.',
          ]},
        ],
        items: [
          {group: 'The three writers', cat: 'cd-both'},
          {table: {
            columns: ['Who writes it', 'When', 'What the worker gets'],
            rows: [
              ['**A prompt author**, the default', 'Whenever choosing the right material is real work: the worker would miss something important without reconnaissance.', 'A whole prompt, from an agent that read what the worker would have read. It carries the two things a light worker loses first: the purpose and the gotchas.'],
              ['**The Conductor**', 'A narrow job whose prompt is obviously sound without reconnaissance. Also when it resumes a worker that already knows the ground.', 'A prompt the Conductor writes, carrying what a full assignment would have, earlier results included.'],
              ['**The Manager**', 'It already wrote the worker\'s prompt as an Anchor Point of its own, and named it in the Brief. In a quick program, the job note itself is the first prompt.', 'That prompt, by handle, with whatever has changed since.'],
            ],
          }},
          {note: '**Your rule for skipping the author:** *"If it\'s truly something where the prompt can obviously be written by a smart frontier model without doing a bunch of reconnaissance ahead of time that consumes tokens, then the Conductor should just write the prompt, or the manager can even pass through the prompt."* It is quoted in the Universal Brief Template [ap:CDRDBM] §2.'},
          {group: 'The pre-pass', sub: 'the reading, done once', cat: 'cd-both'},
          {
            id: 'cd-p-prepass', cat: 'cd-both', name: 'The pre-pass', cmd: 'oc.sh seat dispatch --agent AGENT --socket "[ap:READING]" --program "[ap:ROOT]" --lead --no-wait',
            in: 'One session does the heavy background reading, writes down what it read, and stops. It never writes a prompt.',
            lives: 'Its reading assignment is in its socket, written by the Conductor. Ordinary dispatch names the program and socket; no special pre-pass prompt or reading plan is inserted.',
            back: '**The Conductor** writes its reading assignment; a script starts it.',
            brief: [
              {title: 'Why read once', lines: [
                'Reading is the expensive part of writing a good prompt. A fork holds the completed background already and spends its effort on this one worker\'s prompt. Use actual first-new-call usage for cache and cost evidence; inherited reading is not a cache-hit guarantee.',
              ]},
              {title: 'What it reads, and how that is chosen', lines: [
                'The Conductor chooses the reading and who it will serve together: the program\'s purpose and strategy, its contracts, the manuals its forks will write by, the Project Map with its rules and gotchas, the documentation, the list of code topics.',
                '**The rule that decides:** a pre-pass holds only what its forks\' targets may see. *"Don\'t use a pre-pass if it already has, in what it\'s loaded up, material that should not be available to the target worker."* Telling the author not to pass it on is not enough: *"We don\'t even want the author of the prompt to have that material in mind."* So an auditor\'s prompt author is forked from a clean pre-pass, made before any results existed.',
              ]},
              {title: 'Its reading assignment', lines: [
                '**The dispatch input** names the recorded role, program and socket. The current role for `--lead` is `seat`, not a special pre-pass mode.',
                '**The written assignment,** in its socket, from the Conductor: the standing instructions to read, the background, that this reading will be forked, which jobs its forks will do, the result home and that it writes no prompt itself.',
              ]},
            ],
            runLabel: 'An ordinary lead dispatch for a reading assignment',
            run: [
              '# write the actual reading assignment in [ap:READING] first',
              'oc.sh seat dispatch --agent AGENT --socket "[ap:READING]" --program "[ap:ROOT]" --lead --no-wait',
              '# ring on the actual first-input M number returned by dispatch',
              'oc.sh ring --on M-<n>',
            ],
            fields: [
              ['How many', 'One pre-pass may serve several units and several kinds of fork (prompt authors, a consolidator, a planner) when they share the background. A different model, different background, or material a target may not see: a new one. Which pre-pass each fork uses is the Conductor\'s judgment, every time.'],
              ['Its model', 'A fork keeps its pre-pass\'s model, and may change thinking level. The worker it writes for need not share that model: one Opus author can write one prompt for workers on Opus, Fable and Astra alike.'],
              ['Adding to it', 'New background requires a deliberate reading assignment, or a new reading seat. There is no pre-pass-specific extension act or socket-preserving extension receipt in the current CLI. Generation resume sends no input; {{follow-up|Follow-up}} separates that from an actual instruction. Results remain each fork\'s own reading.'],
              ['Where it is written', 'SEATS [ap:H7FOFB] §4c; PRE-PASS AND FORKS [ap:EVN89Y]; the Universal Brief Template [ap:CDRDBM] §1. Code: `cmd_dispatch`, `cmd_fork` and `cmd_resume` in `scripts/oc_seat.py`.'],
            ],
            fine: [
              '- A pre-pass is an ordinary lead seat whose role is reconnaissance, on the cast agent of the roles it serves. It is not a quick worker, and not a copy of the Manager.',
              '- The reading-only role and any extension authority belong in the assignment. The current parser supplies no special pre-pass extension protection.',
              '- The Conductor waits for it to finish before it forks it, and leaves room in it for one job\'s reading.',
            ],
          },
          {
            id: 'cd-p-fork', cat: 'cd-both', name: 'A fork of it: the prompt author', toc: 'The prompt author', cmd: 'oc_seat.sh fork --base ‹pre-pass id› --socket "[ap:AUTHOR]" --keep-open',
            in: 'A fresh copy of the finished reading, given one job by a note of its own: write this worker\'s whole prompt.',
            lives: 'It inherits the pre-pass\'s conversation, tool results included. The current CLI input names the base, role, new socket and recorded program. The assignment is not pasted into the input: read the current socket for the job and authority. The Conductor writes the specific distinction between the base\'s task and this fork\'s task there; inherited reading is background, not authority to continue the base\'s job.',
            back: '**The Conductor** writes the note and forks; a prompt author writes the prompt.',
            brief: [
              {title: 'What the fork is told', lines: [
                'The Conductor\'s note says exactly whose prompt to write, for which agent, what work that worker is to do, and what the fork must catch up on first: the latest results, and any ruling since. The reading it inherited is orientation; the note is the leading edge.',
              ]},
              {title: 'What it writes', lines: [
                'The worker\'s whole prompt, into the worker\'s socket: the purpose and your definition of done, the gotchas that bear on this job, the contract by handle, a checked starting map for code, the test plan, what the worker may write, and where its result goes. Then it reports in its own socket: what it read, and what the Conductor must settle before it starts the worker.',
              ]},
              {title: 'What it never does', lines: [
                'The worker\'s job. It writes no code plan and judges nothing in advance. It never steers, rules or starts the worker: the Conductor does that.',
              ]},
            ],
            runLabel: 'The short CLI input, and what the Conductor writes in the new socket',
            run: [
              'Fork of BASE_SESSION_ID (worker) for socket [ap:AUTHOR] in program [ap:ROOT]',
              '# The line above describes the current CLI input when the program is recorded.',
              '# The new socket separately supplies the complete assignment:',
              '# whose prompt, for which agent, current permitted history, new inputs, writes and result home.',
              '# It says that inherited reading is background, not the base task or its write authority.',
              '# Read that current socket and follow its assigned reading and work.',
            ],
            fields: [
              ['A new fork for each job', 'Every new prompt forks the pre-pass afresh, never the previous author: each starts from the clean reading, not from another job\'s work. For finishing or correcting the same prompt, include `--keep-open` at fork creation and check the actual Room session before assigning more work to that eligible retained fork. The new assignment does not replace its recorded launch socket.'],
              ['The Conductor\'s check', 'Before it starts the worker it reads the prompt: purpose, definition of done, gotchas, contract and writes, test plan, read restrictions, the starting map, the output asked for. A small slip it fixes itself; a real gap goes back to that fork.'],
              ['A cheaper worker', 'Before a worker on a cheaper model than the author (always before DeepSeek), one fresh session on the worker\'s own model reads the prompt and says what it would have to guess, and the author amends it. That is a [[readiness reading]].'],
              ['Where it is written', 'The prompt-author guidance [ap:24DKOF]; SEATS [ap:H7FOFB] §4c; the author\'s manual [ap:IULRU4]. Code: `cmd_fork` and `dispatch_two_tx` in `scripts/oc_seat.py`.'],
            ],
            fine: [
              '- The two traps the guidance names: a prompt that is an assignment form in prose (every handle, every clause, the Project Map "for reference"), and an author that does the job.',
              '- The Conductor hands these workers no Project Map, SkyView or master specification: the author decides what reaches them, and an implementer gets the purpose distilled.',
            ],
          },
          {group: 'In each mode', sub: 'the same idea, with different paperwork', cat: 'cd-both'},
          {
            id: 'cd-p-full', cat: 'cd-full', name: 'In a full program: the worker\'s full assignment', toc: 'Full: the full assignment',
            in: 'The Conductor first composes everything the worker is owed, then hands that to the author as the thing to turn into a prompt.',
            lives: 'The worker\'s complete assignment (contract, inputs, permitted history, writes, the bar, forbidden reads, the test plan) goes into the author\'s socket as `prompt_for`, never into the worker\'s note. With it: the current running record, and any new rulings.',
            back: '**The Conductor** composes it; a prompt author turns it into the prompt.',
            fields: [
              ['Two records', 'What the worker was owed, and what it was told. Neither changes the program\'s gates or grants.'],
              ['Its history', 'Without a consolidator, every earlier result reaches the author. Once results multiply (about three or more: the template\'s figure), a [[consolidator]] keeps one running record, and the author reads that.'],
              ['Where it is written', 'The prompt-author guidance [ap:24DKOF], *Each assignment*; the Universal Brief Template [ap:CDRDBM] §2 and §6.'],
            ],
          },
          {
            id: 'cd-p-quick', cat: 'cd-quick', name: 'In a quick program: the boom-fed author', toc: 'Quick: the boom-fed author',
            in: 'The job note is the first prompt. For a later worker, a fork of the program\'s one small reading pass writes the prompt.',
            lives: 'One pre-pass per program reads only what stays true from one piece to the next. Each author fork is given the request, the latest leg and the rulings since, and may ask the [[boom]] about older history.',
            back: '**The Conductor** starts both; a prompt author writes the prompt.',
            brief: [
              {title: 'What the quick pre-pass reads', lines: [
                'Only what cannot go stale between legs: the job, above its Result; the SkyView, if the job names one; the parts of the author\'s manual its forks write by; each Project Map at its levels, with its rules and gotchas; for code, the list of topics, by name and description only.',
                'No later leg, no Result, no code, no boom answer: those change, and each fork reads them live.',
              ]},
              {title: 'What a fork is given', lines: [
                'Plain prose, not a full program\'s forms: your request verbatim, with its handle; the worker\'s own note and its agent; the latest leg (its prompt and its Result) and every ruling since; the test plan; what the leg may write.',
              ]},
              {title: 'The boom, by the author\'s judgment', lines: [
                '- **No boom** when its inputs say it all: a direct follow-on, a program of two or three legs.',
                '- **The standing account** for the story of a long program.',
                '- **A question** when the request reaches past the latest leg: about 12 to 25 minutes, by the page\'s own figure.',
                'A quick program has no consolidator: the boom stands in for one.',
              ]},
            ],
            fields: [
              ['The first worker', 'On the fresh and fork routes the job note is its prompt, and it is already running when the Conductor reads in. On the scouted route the Conductor prepares it: its own findings added to the job, or a prompt author\'s instructions appended.'],
              ['Every leg\'s prompt opens', '`Prompt by Conductor -NNN for [ap:‹request›]`, or `Prompt by [ap:‹author socket›] for [ap:‹request›]`: who wrote it, and for which request.'],
              ['When the Conductor writes it itself', 'When it resumes the worker that already knows the ground, and for a narrow request whose prompt is obviously sound. {{cd-next|The next worker}}'],
              ['Where it is written', 'BOOM-FED AUTHOR [ap:A1WY8J]; ⚡ QUICK PROGRAM [ap:XUWU84], *Support* and *The next worker*.'],
            ],
            fine: [
              '- The quick pre-pass runs on a cast agent (`opus55-xhigh` on the page), never a `quick-` one, and lands below about 0.3 of its window, so that its forks have room.',
              '- An author never pastes a boom answer in as the prompt: it cites the records the answer led it to.',
            ],
          },
          {
            id: 'cd-p-spec', cat: 'cd-full', small: true, name: 'A spec author',
            in: 'Optional. Brought in when a contract must be agreed before code, or the work breaks into pieces whose edges need defining.',
            lives: 'Without one, the prompt author plays its part: the prompt is the contract. With one, it writes a [[spec]], which is reviewed and locked before code.',
            back: '**The Conductor** decides, as the work unfolds; a spec author writes it.',
            fields: [
              ['Is it a fork of the pre-pass?', 'Not usually. A spec author is a worker, and its own prompt is written like any other worker\'s. The one that is itself a fork of the pre-pass is the series author of a relay series, which keeps one job for a whole unit: outside this tab.'],
              ['Your words on it', '*"Many, many programs don\'t have specifications; they\'re just prompts explaining what you want to get done… and that\'s okay."*'],
              ['Where it is written', 'The Universal Brief Template [ap:CDRDBM] §3; SEATS [ap:H7FOFB] §4c for the series author.'],
            ],
          },
        ],
      },
      {
        id: 'cd-next',
        title: 'The next worker',
        sub: 'the same one, or a fresh one',
        lead: [
          '**A quick program runs one main worker at a time, but as many in turn as the job needs.** More work arrives in two ways: your [[follow-up request|follow-up]], or a worker that finishes a clean piece and says there is more. Either way the Conductor makes a new note for the piece, then chooses who does it.',
          '**The same worker, if it has room; otherwise a fresh one.** A worker that is full is never pushed. And a second worker never makes the program a full one.',
        ],
        cards: [
          {cat: 'cd-quick', title: 'The same worker, resumed', lines: [
            'When the work is on its ground and actual session/context facts support another assignment. The Conductor sends the new piece\'s complete instruction into that eligible retained conversation. Its existing history is already-read background; current assigned inputs still need reading, and actual native usage establishes cache and cost evidence. Reuse is not a cache-hit guarantee.',
          ]},
          {cat: 'cd-quick', title: 'A fresh worker', lines: [
            'When the old one is at its target or gone, or the work is not on its ground. A prompt author writes its prompt, or the Conductor does for a narrow piece. It starts knowing only that prompt.',
          ]},
          {cat: 'cd-both', title: 'One note per piece', lines: [
            'Each piece of work has a note of its own, with its own prompt and its own Result. One note per piece does not mean one conversation per piece: the same worker can serve several.',
          ]},
        ],
        items: [
          {group: 'One piece to the next', sub: 'what the Conductor does, in order', cat: 'cd-quick'},
          {code: [
            '# 1 · more work arrives: your follow-up, or a Result that says "continues"',
            '# 2 · a new note for the piece, beside the job, under the program\'s root',
            '⚖️ DISPATCHED · RESULT · ‹job› · Leg 2 · ‹agent›',
            '# 3 · read the actual worker facts; missing context or target stays not known',
            'oc.sh room session SID --json',
            '# if continuing is appropriate, F names the piece, authority and result home',
            'oc.sh steer --sid SID --writes --file F',
            '# otherwise start a fresh worker on the actual prepared socket',
            'oc_seat.sh quick --agent ‹worker agent› --socket "[ap:LEG]" --program "[ap:ROOT]" --row CODE --no-wait',
            '# 4 · ring on the actual input M number from the send or launch, then end the turn',
            'oc.sh ring --on M-<n>',
          ]},
          {group: 'Choosing who does it', cat: 'cd-quick'},
          {
            id: 'cd-n-resume', cat: 'cd-quick', name: 'Continue the same worker', toc: 'The same worker', cmd: 'oc.sh steer --sid SID --writes --file F',
            in: 'The worker that did the last piece does the next one, in its own conversation, keeping everything it read and did.',
            lives: 'The work is on its ground and actual context evidence supports continuing. Read `oc.sh room session SID --json`; absent model, window, occupancy or target stays not known. The worker can also report a genuine capacity limit.',
            back: '**The Conductor** judges and writes the explicit instruction file; steering sends that input.',
            brief: [
              {title: 'Why this comes first', lines: [
                'The worker already holds the earlier code, changes and reasons as background. Give it the complete new assignment and current assigned inputs; inherited context is not evidence that mutable sources remain current or that another native call is warm.',
              ]},
              {title: 'The prompt it writes', lines: [
                'Complete by reference, so that a fresh worker could take it over if this one cannot: your request verbatim, with its handle; *your previous leg\'s prompt still binds where unchanged*; every ruling or answer since, by handle; and where the Result goes.',
              ]},
              {title: 'The message the worker gets', lines: [
                'The actual contents of F, not a generated follow-up template. Name the new piece, its authorized socket and result home, the unchanged binding references and any new rulings. Ask the worker to check `context_status` itself. Sending this input does not reassign its stored socket.',
              ]},
            ],
            fields: [
              ['What the read measures', 'Room returns recorded facts for that worker, not the Conductor. Use the reported context timestamp and any recorded target; do not reconstruct missing values. {{cd-context/cd-x-targets|The targets}}'],
              ['A read is not a promise', 'It is evidence before the send, not a guarantee. The worker checks again itself and can land cleanly when it cannot continue reliably. {{cd-next/cd-n-declines|It declines}}'],
              ['Generation resume', '`oc.sh seat resume SID` starts a Claude or Neon generation with NO input. It is not an OpenCode follow-up, a socket assignment or a context-only probe.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *The next worker*, step 1. Code: `oc_steer.run` sends the input; `oc_seat.cmd_resume` owns generation resume. The worker\'s side: FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053]. In the Jobs tab: {{jobs/follow-up|Follow-up}}.'],
            ],
            fine: [
              '- A busy worker takes a supported steer at its next native pause; delivery is not proof of handling.',
              '- Choose the actual message kind. This example sends a work amendment with `--writes`; a question uses its own correlated ask and answer.',
              '- Observe the actual message number with `oc.sh ring --on M-<n>`. Do not invent a completion input from a session id or a generation-resume receipt.',
            ],
          },
          {
            id: 'cd-n-fresh', cat: 'cd-quick', name: 'A fresh worker', cmd: 'oc_seat.sh quick --agent ‹agent› --socket "[ap:LEG]" --program "[ap:ROOT]"',
            in: 'A new conversation takes the next piece, knowing only what its prompt tells it.',
            lives: 'By default its prompt is written by a [[boom-fed author]]: a fork of the program\'s one small reading pass. For a narrow piece whose prompt is obviously sound, the Conductor writes it.',
            back: '**A prompt author**, or the Conductor, writes the prompt; the Conductor starts the worker.',
            brief: [
              {title: 'When', lines: [
                'Actual context or a reported capacity limit means the old worker should land; its conversation is closed; or the next piece is not on its ground. Missing telemetry alone proves neither exhaustion nor room.',
              ]},
              {title: 'What the new worker receives', lines: [
                'The current cmd_quick input names the role and socket, adds the program when supplied, and names any explicit --map handles. The current socket supplies the complete prompt and assigned reads. Authored program maps are not automatically projected from root prose. Declared doctrine, actual loaded instructions and completed reading remain separate facts; the fresh route does not copy the old worker\'s or author\'s conversation.',
              ]},
            ],
            fields: [
              ['The author', 'Reads the latest leg and the rulings since, and may ask the boom about older history. {{cd-prompts/cd-p-quick|The boom-fed author}}'],
              ['Still one at a time', 'A new session is not a new program, and not a second job. It never runs beside the old worker.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84]: *The next worker*, steps 2 and 3, and step 3 of *For the Conductor* (start a worker). Code: `cmd_quick` and `dispatch_two_tx` in `scripts/oc_seat.py`.'],
            ],
            fine: [
              '- If the reading pass cannot start (the Claude quota, or the limit on Claude seats), the Conductor writes that piece\'s prompt itself this once, as fully as an author would, and says so in its record.',
            ],
          },
          {group: 'When a worker fills up', sub: 'three different things; the work stays in place', cat: 'cd-limit'},
          {table: {
            columns: ['What happened', 'What the worker leaves', 'What the Conductor does next'],
            rows: [
              ['**It reached its target with a clean piece done, and more to do.**', 'A `## Result` in its note, marked `continues`: what is done, what is left, the exact next step.', 'A new note for the rest. The same worker only if it still has room; usually a fresh one.'],
              ['**It was interrupted in the middle of a piece.**', '`## PARTIAL` in that same note: what landed, what is uncommitted, where exactly it stopped.', 'No new note. The same piece is finished in the same note: by the same worker if it can continue, else by a replacement.'],
              ['**It was handed a piece, and has no room even to make useful progress.**', 'One line in the note: `⛔ Context used up: no room for useful progress plus landing (‹N›%, target ‹T›%). Start a fresh worker on this socket.`', 'A fresh worker takes that same note. The prompt and every Result stay as they are; an author appends a supplement beneath, if the prompt\'s references will not serve a newcomer.'],
            ],
          }},
          {note: '**Stopping at the target with work left is a good outcome, never a failure.** Your words: *"The Conductor should allow, and let the implementers know, that partials are totally okay."* A worker never cuts scope to finish: it commits what it has, and writes what is done, what is left and the exact next step.'},
          {
            id: 'cd-n-declines', cat: 'cd-quick', small: true, name: 'It declines: no room',
            in: 'A resumed worker that finds no room says so in the note it was handed, and stops. Nothing is lost.',
            lives: 'It declines only when there is no room for useful progress and landing, never because it cannot finish the whole piece. Then it writes the one line: `⛔ Context used up: …`.',
            back: '**The worker**, from its own reading of `context_status`.',
            fields: [
              ['Where it is written', 'FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053] §1; ⚡ QUICK PROGRAM [ap:XUWU84], *The next worker*, step 1.'],
            ],
          },
          {group: 'In a full program', sub: 'the same choice, and three more', cat: 'cd-full'},
          {text: [
            'Between pieces, the next prompt gets its history in one of five ways, and the Conductor chooses each time: the same worker, resumed with a short prompt; a fresh author fork of the same pre-pass, given every earlier result; a fresh pre-pass, when the old one is full, stale, or holds what the next worker may not see; a fresh worker that reads for itself; or a [[consolidator]] first, once results have multiplied. None is the rule. Your words: *"The Conductor can just decide as it wants, or the manager can decide as it wants."* It is written in the Universal Brief Template [ap:CDRDBM] §5.',
          ]},
        ],
      },
      {
        id: 'cd-context',
        title: 'Context',
        sub: 'how full, its target, the handoff',
        lead: [
          '**Every agent can ask "how full am I?" with one tool, `context_status`, called with no arguments.** It knows who is calling: its model and its role. It answers with a measured size, and that agent\'s own [[context target|target]].',
          '**A target, not a wall.** Past its target an agent takes on nothing new: it finishes the thing in hand, then lands or [[handoff|hands off]]. So nobody is ever told a percentage in a prompt: every agent looks its own up.',
        ],
        cards: [
          {cat: 'cd-both', title: 'What is measured', lines: [
            'The size of the conversation as of the agent\'s last completed model call: what that call read. A measurement, never a guess, and never a running total of everything spent.',
          ]},
          {cat: 'cd-both', title: 'Three targets, by role', lines: [
            'A Conductor hands off at its `conductor` target. A Manager hands off at `handoff`. A worker lands at `land_by`. Each is a share of the model\'s real window.',
          ]},
          {cat: 'cd-record', title: 'One table holds the numbers', lines: [
            '`CONTEXT_PROFILES` in `plugins/context-status.ts`, one row per model family. CAST mirrors it. This Help names the table, and never freezes its numbers.',
          ]},
        ],
        items: [
          {group: 'The tool', cat: 'cd-both'},
          {
            id: 'cd-x-status', cat: 'cd-both', name: '`context_status`', toc: 'context_status',
            in: 'One question, no arguments: how full is my conversation, and where is my own target?',
            lives: 'It returns the tokens in use, the true window, the share used, the room left, and a verdict against the caller\'s own target, with the model and the role it worked from.',
            back: '**Every agent** calls it for itself; code works out the answer.',
            brief: [
              {title: 'What it measures', lines: [
                'The last completed model call. On Claude Code: what that call read, cached or not. On OpenCode: the newest finished message\'s total, as OpenCode itself measures it. Either way it is one call\'s size, not the sum of all calls.',
                'So it is a moment old: a tool result that has only just come back is not in it yet. That is why an agent checks before a large read, not after.',
              ]},
              {title: 'How it knows the target', lines: [
                'From the caller\'s own session: which model it runs on, and what it is (a Conductor, a Manager\'s own conversation, a worker). It matches the model against one table and takes the share for that role.',
              ]},
            ],
            runLabel: 'What it returns on Claude Code (shortened; the reading is an example)',
            run: [
              'role: conductor',
              'profile: {name: "Claude Opus 5.5", conductor: 0.7, handoff: 0.6, land_by: 0.65}',
              'window_tokens: 1000000',
              'occupancy_tokens: 420000',
              'fraction_used: 0.42',
              'target: {fraction: 0.7, tokens: 700000, crossed: false}',
              'advice: "OK: below target as of the previous model call; check again before large loads or new work."',
              'profile_authority: "plugins/context-status.ts via oc_common.context_profile/profile_target"',
            ],
            fields: [
              ['When it is called', 'A Conductor: after every worker returns, and before every new start. A worker: early, after each major step, and before any large read.'],
              ['If the answer is "unknown"', 'There is no completed call yet. Unknown is never read as zero.'],
              ['An override, rarely', 'A target stamped on one session at its launch (`--target 0.40`) wins over the table for that session. A program can also record a handoff threshold of its own, by DECISION.'],
              ['Where it is written', 'CONTEXT REGIME [ap:EZ6JGQ]. Code: `plugins/context-status.ts` on OpenCode; `scripts/claude_context_mcp.py` on Claude Code, which reads the same table through `context_profile` and `profile_target` in `scripts/oc_common.py`.'],
            ],
            fine: [
              '- On Claude Code the tool is `mcp__context__context_status`, and the conversation is never compacted. On OpenCode, compaction near the true limit is a safety net, not a plan.',
              '- It is bound to the session that calls it, and cannot be pointed at another agent. To read a worker\'s room from outside, a Conductor uses the resume check. {{cd-next/cd-n-resume|Resume the same worker}}',
            ],
          },
          {
            id: 'cd-x-targets', cat: 'cd-both', name: 'The targets',
            in: 'How full is "full enough to take on nothing more": a share of the window, set per model and per role.',
            lives: 'One table, `CONTEXT_PROFILES`. Each model family has a row: `conductor`, `handoff`, `land_by`, and its real window where the catalogue\'s is wrong. The first row that matches wins; the last row is the fallback.',
            back: '**Code** holds the numbers; you set them, by ruling.',
            brief: [
              {title: 'The three, in words', lines: [
                '- **`conductor`:** where a Conductor hands off. A row that leaves it out gets the larger of 0.70 and its own `handoff`.',
                '- **`handoff`:** where a Manager\'s own conversation hands off.',
                '- **`land_by`:** where a worker stops taking on new work and lands: its Result, or a clean stop with the rest named.',
              ]},
              {title: 'Today\'s rows, as examples only', lines: [
                'On the day this was checked: Claude and most models `0.70 · 0.60 · 0.65`; GPT-6 `0.70 · 0.65 · 0.70`, on a window of 872,000 tokens for GPT-6.2; Grok 4 `0.90` for every role, on a window already cut to 500,000.',
                '**The table is the truth, not this line.** Open it, or CAST, for the current values.',
              ]},
            ],
            fields: [
              ['Why they differ', 'GPT hands off and lands a little later: the table\'s own note says that its readable-prose rule, not an earlier cutoff, is what keeps its long-context prose readable. Grok runs close to a window that its provider already caps where it is still reliable.'],
              ['Never in a prompt', 'A worker is never told a percentage. It calls the tool and gets its own.'],
              ['Where it is written', '`CONTEXT_PROFILES` in `plugins/context-status.ts`: the one machine-readable home, a block of plain data between two `context-profiles` markers. CAST [ap:DDXU5A] mirrors it: the code is changed first. The rule in words: CONTEXT REGIME [ap:EZ6JGQ].'],
            ],
          },
          {group: 'When each one stops', cat: 'cd-both'},
          {
            id: 'cd-x-full', cat: 'cd-full', name: 'A full program\'s Conductor', toc: 'Full: the handoff',
            in: 'At its target it stops opening new work, records where it is, and hands the program to a successor.',
            lives: 'It finishes recording the current step (going a little over for that is fine), starts no new worker, then follows the Handoff module: the baton, its report and `oc.sh handoff` with the actual handled input, model and thinking level.',
            back: '**The Conductor**, on its own reading. You can also say "hand off" at any time.',
            fields: [
              ['What it records', 'In its state record: the share used, the target it resolved, and where that target came from (the model\'s row, a stamp at launch, the program\'s settings, or you).'],
              ['If the tool is unavailable', 'It estimates from what it has read, and errs toward handing off early.'],
              ['Four reasons a session ends', 'Its context target; you say "hand off"; a halt that ends the session; or the final stop, the work done. Only the first two seat a successor.'],
              ['Where it is written', 'CONTEXT REGIME [ap:EZ6JGQ], *Your budget*; the Handoff module [ap:Q7LJJB]. {{cd-continue/cd-c-self|It seats its own successor}}'],
            ],
          },
          {
            id: 'cd-x-quick', cat: 'cd-quick', name: 'A quick program\'s Conductor', toc: 'Quick: save and stop',
            in: 'Its load is small, so this is rare. Told to hand off, it saves the program\'s state, closes its row and stops.',
            lives: 'It saves the continuation in the program\'s records and follows its current covering-stop instructions. Room owns the actual session and seat facts; there is no separate registry-close act. A successor needs an explicit `oc.sh launch "[ap:ROOT]" --resume --model MODEL --variant LEVEL` by its authorized launcher.',
            back: '**The Conductor** saves and stops. Who launches the successor is not settled.',
            fields: [
              ['Why rare', 'It reads three notes at its start, and waits in the background while its workers work. Most quick Conductors finish long before their target.'],
              ['The open point', '{{cd-continue|How it continues}} marks it *Not settled*.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *Context*.'],
            ],
          },
          {
            id: 'cd-x-worker', cat: 'cd-both', small: true, name: 'A worker',
            in: 'At its landing target it takes on nothing new, finishes the piece in hand and writes its Result, saying what remains.',
            lives: 'A clean stop is a Result marked `continues`. Only an interruption inside a piece leaves `PARTIAL`.',
            back: '**The worker**, from its own reading of `context_status`.',
            fields: [
              ['Where it is written', 'A worker\'s own standing instructions (for a quick worker, §7 of its `AGENTS.md`). {{cd-next|The next worker}}'],
            ],
          },
          {group: 'What you can see', cat: 'cd-you'},
          {table: {
            columns: ['Where', 'What it shows', 'Of whom'],
            rows: [
              ['The App: the small pie at the left of a conversation\'s status bar', 'The share of the window used by that session\'s last completed call: green, then orange, then red, with the exact figures on hover.', 'The conversation on screen. The App\'s manual documents it for Managers, for subagents and for ended sessions.'],
              ['The App: the small gauge on a Manager\'s row and badge', 'Live: a pie in a green ring, "live · 42% context" on hover. Closed: a gray ring, with the last share.', 'Claude Managers. No such gauge is documented on a Conductor\'s or a worker\'s row.'],
              ['The phone: Context', 'One line per live Claude Manager (its gauge, its percent, current / allowed), then your subscriptions.', 'Managers. The rest of that page is your plans\' quotas, not a conversation\'s window.'],
              ['A full Conductor\'s state record', 'The share it last recorded, its target, and where the target came from.', 'That Conductor.'],
              ['`oc.sh room session SID --json`', 'The actual session facts, including recorded context tokens, window, timestamp and target when available. Missing values stay not known. It sends nothing.', 'A registered session, from outside.'],
              ['`oc.sh telemetry`', 'Context and time, phase by phase.', 'A program or a session, after the fact.'],
            ],
          }},
          {note: '**Two different things are called "context" in the App.** A conversation\'s context is how full one agent\'s window is: this section. Your subscriptions\' quotas are how much of a plan\'s week is spent: the allocator\'s subject. {{al-reading|The reading}}'},
        ],
      },
      {
        id: 'cd-shape',
        title: 'One shape, start to finish',
        sub: 'an implementation sequence',
        lead: [
          '**The simplest full program: you say what to build, in pieces, and the Conductor supplies everything around the builders.** One implementer works at a time. When it stops with work left, the next one carries on. It is called an [[implementation sequence]], and it puts every section of this tab to work.',
          'You give the [[spine]]: the work you are thinking about. The Conductor adds the support, unasked: a reading pass, prompt authors, helpers, and a consolidator once results multiply. No audit unless you allowed one.',
        ],
        items: [
          {group: 'The sequence', sub: 'an example: the words are the scripts\', the program made up', cat: 'cd-full'},
          {code: [
            '# 1 · you say what to build; a fork writes the program\'s seed and a Brief, and launches Conductor -001',
            'You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. Seeded program at [ap:ROOT]. Registry session number 001. human_present: false. Brief: [ap:BRIEF]. Your model: Claude (anthropic/claude-opus-5-5, xhigh); harness: Claude Code.',
            '# 2 · it reads the core, the root, the SkyView and its Brief, accepts the seed, and proceeds at the first step you authorized',
            '# 3 · a pre-pass reads the background once, says what it read, and stops',
            'oc.sh seat dispatch --agent ‹author agent› --lead --socket "[ap:PREPASS]" --program "[ap:ROOT]" --variant ‹level› --no-wait',
            '# 4 · a fork of it writes implementer 1\'s whole prompt; the Conductor checks it, then starts the implementer',
            'oc_seat.sh fork --base ‹pre-pass id› --socket "[ap:AUTHOR-1]" --no-wait',
            'oc_seat.sh quick --agent ‹implementer agent› --socket "[ap:LEG-1]" --program "[ap:ROOT]" --no-wait',
            '# 5 · the implementer builds in its own worktree and stops at its target with work left:  Leg 1 · continues',
            '# 6 · a new fork of the same pre-pass, given Leg 1\'s Result, writes the next prompt; implementer 2 carries on:  Leg 2 · continues',
            '# 7 · once results reach about three, a consolidator keeps one running record, and the next author reads that',
            '# 8 · the last piece lands:  Leg 3 · done.  An audit runs only if you allowed one',
            '# 9 · the Conductor writes its report and the program\'s card, closes its row and stops',
            '# and whenever a Conductor reaches its context target along the way:',
            'baton  →  Conductor Report  →  oc.sh handoff "[ap:ROOT]" --covers M-<n> --model MODEL --variant LEVEL  →  successor reads the continuation and Room',
          ]},
          {group: 'Who is who', sub: 'the spine is yours; the support is the Conductor\'s', cat: 'cd-full'},
          {table: {
            columns: ['Piece', 'What it does', 'Who chose it'],
            rows: [
              ['**The implementers:** the spine', 'Build, one leg at a time, each in its own git worktree and branch. The Conductor merges the work.', '**You:** what to build, in which pieces, on which models.'],
              ['**The pre-pass**', 'Reads the background once. Every author starts from it.', '**The Conductor**, unasked.'],
              ['**Prompt authors**', 'One fork per leg: the implementer\'s whole prompt.', '**The Conductor**, unasked: recommended before every worker.'],
              ['**Helpers**', 'Legwork for a worker: a sweep, a batch of reads, a test run. Each worker starts its own.', '**The worker.** The model is the current helper choice on CAST.'],
              ['**A consolidator**', 'One running record once results multiply, so that the next author need not read every Result.', '**The Conductor**, only when results reach about three.'],
              ['**A wall-clock optimizer**', 'Looks across the whole program, including tests and fixtures, and rewrites its one hot list with Act-now rulings.', '**The Conductor:** clock mode every few hours beside ongoing work, under the Universal template §7.'],
              ['**An audit**', 'An independent check of the finished work.', '**You:** none unless you allowed one.'],
            ],
          }},
          {note: '**A spec-first variant** puts one more piece in front: a spec author writes the contract, it is reviewed and locked, and only then does the first implementer start. It is for work where a contract must be agreed before code. Other shapes are outside this tab.'},
          {note: '**Where it is written:** the Universal Brief Template [ap:CDRDBM]: *The Pieces block* (a spine, the usual), §4 (implementers; partials are expected), §5 and §6 (history between pieces; the consolidator) and §7 (the wall-clock optimizer). PRE-PASS AND FORKS [ap:EVN89Y]. The spec-first variant: SPEC-FIRST SINGLE UNIT [ap:J5H71G].'},
        ],
      },
      {
        id: 'cd-pages',
        aside: true,
        title: 'Pages, commands and code',
        sub: 'where each rule and number lives',
        items: [
          {group: 'Pages', cat: 'cd-record'},
          {list: [
            ['⚡ QUICK PROGRAM [ap:XUWU84]', 'A quick program\'s whole procedure, for the Manager and the Conductor: the routes, the job, follow-ups, the Conductor\'s six steps, the next worker, promotion, context.'],
            ['INIT [ap:QE4RXD]', 'What every full program\'s Conductor reads first: the required reads, the kind of start, the steps of a resume.'],
            ['The Handoff module [ap:Q7LJJB]', 'How a full Conductor\'s session ends: the baton, its report, seating its successor, the one sentence to paste.'],
            ['The ConductorState schema [ap:U0PDIS]', 'A full program\'s state record: what it holds, and when it is updated.'],
            ['The Program Interface [ap:O2QNOF]', 'The contract between the Manager and a Conductor: the registry (§6), Briefs (§6b), steers to workers and workers\' questions (§6c).'],
            ['CONTEXT REGIME [ap:EZ6JGQ]', 'The context rules: `context_status`, the targets by role, when a Conductor hands off.'],
            ['The Universal Brief Template [ap:CDRDBM]', 'The program as pieces: quick or full, the spine and the support, prompt authors, implementers and partials, the consolidator.'],
            ['SEATS [ap:H7FOFB] §4c · PRE-PASS AND FORKS [ap:EVN89Y]', 'The pre-pass and its forks: what it reads, how it is chosen, the commands.'],
            ['The prompt-author guidance [ap:24DKOF] · BOOM-FED AUTHOR [ap:A1WY8J]', 'How a Conductor commissions a prompt and checks it, in a full program and in a quick one.'],
            ['FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053]', 'A resumed worker\'s side: check the room, read the new note, report there.'],
            ['THE SIDE CHANNEL [ap:RIXJ62]', 'Steers and asks: the sender labels, who may reach whom, where each is recorded.'],
            ['MANAGING PROGRAMS FROM HERE [ap:8Z49BK]', 'The Manager\'s side: launching, the status table, Briefs, answering a Conductor.'],
            ['CAST [ap:DDXU5A]', 'Every registered agent and its model: the default seats, the helper choice, and the mirror of the context targets.'],
          ]},
          {group: 'Commands', cat: 'cd-code'},
          {table: {
            columns: ['Command', 'What it does', 'Who runs it'],
            rows: [
              ['`oc.sh quick …`', 'Makes a quick program and starts its Conductor; fresh and fork also start the first worker, while scouted leaves that to the Conductor. Supply the caller\'s exclusions and authority, and write Purpose separately with card. Typed queue inputs use allocator_queue, not launch flags.', 'The Manager, usually through a fork'],
              ['`oc.sh launch "[ap:ROOT]" --seeded | --resume …`', 'Starts a Conductor on an existing root with an explicit model and thinking level. Seeded launch also requires the recorded kind. A stored resume-release hold is not proof of an automatic release caller; use the allocator\'s actual hold facts.', 'The Manager'],
              ['`oc.sh handoff "[ap:ROOT]" --covers M-<n> --model MODEL --variant LEVEL`', 'The outgoing holder covers its actual input and transfers the program seat to the explicitly selected successor.', 'The Conductor'],
              ['`oc.sh room program "[ap:ROOT]"` and `oc.sh room session SID`', 'Read actual program and session facts. Launch, seating and covering stops own lifecycle changes; there is no registry CLI.', 'The Conductor'],
              ['`oc.sh seat quick | dispatch | fork | resume | info`', 'Start a quick worker or program worker; fork a completed reading base with its own socket; start a native generation with no input; inspect a session. Completion uses a ring on its actual input M number.', 'The Conductor'],
              ['`oc.sh steer "[ap:ROOT]" --rules | --asks --file F`', 'A message into the Conductor\'s conversation.', 'The Manager'],
              ['`oc.sh steer --manager --asks --file F`', 'A question to the Manager on duty.', 'The Conductor; a worker'],
              ['`oc.sh ask "[ap:ROOT]" --wait --max 540`', 'A worker\'s question to its Conductor (steering delivery through Mail; `--wait` observes the correlated answer).', 'A worker'],
              ['`oc.sh card "[ap:ROOT]" --result-file F`', 'Writes the Result on the program\'s 📇 Card, at a done or halted stop; Owed goes beside it as typed items (`--owed-item` with `--owed-owners`, or `--owed-json`), and `--owed-close ID` closes one. The card\'s Workflowy note is a one-way copy of the engine\'s `prog.cards` rows; an unmigrated engine refuses with exit 75 and nothing written.', 'The Conductor'],
              ['`oc.sh card "[ap:ROOT]" --owed-item T --owed-owners dan`', 'Adds one open Owed item to the program\'s 📇 Card: `--owed-owners` names who owes it (`dan` by default, comma-separated), `--owed-kind` and `--owed-urgency` its kind and pace. Only open items that carry Dan count in *Needs you*; `--owed none` clears them all as withdrawn, and prose `Dan:` lines are no longer parsed.', 'The Conductor; the Manager on Dan\'s word'],
              ['`oc.sh card "[ap:ROOT]" --progress-file F`', 'Writes the program\'s rough progress on its 📇 Card at each worker return (an unchanged line is not rewritten). A finished line reads `100% · done — ‹the Conductor\'s one-sentence account of the outcome›`; with no explicit Progress, a done Result supplies its opening sentence, shortened, as a best-effort fallback. Older finished cards get that fallback on read, including a bare `100% · done`; halted leaves the estimate alone. Running and Recently finished show it under the program\'s name: a small bar and the number when it starts with a percentage, then the words, ellipsized; hover for the whole line.', 'The Conductor'],
              ['`context_status`', 'How full the caller is, and its own target. A tool, not a command.', 'Every agent'],
            ],
          }},
          {note: "**Words never go inside a command's quotes.** Anything longer than a short phrase, or carrying $, a backtick or a quote, goes in by file: `--purpose-file F`, or `--purpose-file -` with a quoted heredoc (`<<'EOF'` … `EOF`). Short uncomplicated one-line argv values remain allowed. Exactly two named exceptions stay inline: the Manager self-fork title and the Conductor self-fork note, short and one line in single quotes (apostrophe: `'\\''`), never a file or heredoc. Their unchanged caller proofs refuse if Bash changes the words (Desk-031, [ap:X0ML97]). Every other prose flag has a file twin, and the card's Owed flags have theirs (`--owed-item-file`, `--owed-json-file`, each one item or one array per file); `--owed` itself takes only `none` now, the explicit clear. One stdin source per command."},
          {code: [
            '# A holds Dan\'s words; choose EXCLUSIONS and use the returned root for Purpose',
            'oc.sh quick --parent "[ap:SESS]" --title "Seat cost check" --job job.md --route scouted --row CODE --exclusions EXCLUSIONS --authority-file A',
            'oc.sh card "[ap:ROOT]" --purpose-file - <<\'EOF\'',
            'Dan, Manager-Session-342, 2026-12-03 — "Why did the big seat cost $0.19 a call? Run oc.sh usage, and don\'t lose his words."',
            'EOF',
          ]},
          {group: 'Where each number lives', sub: 'this Help names the owner; it is never the owner', cat: 'cd-record'},
          {table: {
            columns: ['The number or default', 'Its owner'],
            rows: [
              ['Context targets by model and role, and each model\'s real window', '`CONTEXT_PROFILES` in `plugins/context-status.ts`; mirrored on CAST [ap:DDXU5A].'],
              ['Which model a Conductor, a worker, a prompt author or a helper runs on by default', 'CAST [ap:DDXU5A]. A quick launch\'s own fallbacks: ⚡ QUICK PROGRAM [ap:XUWU84], *For the Manager*, and `scripts/oc_quick.py`.'],
              ['A consolidator at about three results; a frontier wall-clock optimizer in clock mode every few hours', 'The Universal Brief Template [ap:CDRDBM]: *The Pieces block*, §6 and §7.'],
              ['A question to a Manager: at most 1,500 characters', 'THE SIDE CHANNEL [ap:RIXJ62], *Who may reach whom*.'],
              ['A quick Conductor\'s 30-minute timer while it waits for an answer', '⚡ QUICK PROGRAM [ap:XUWU84], step 5.'],
              ['A worker\'s question: `--wait --max 540`', '⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor*; the Program Interface [ap:O2QNOF] §6c.'],
              ['Waits: `--max 540` in the foreground, `--max 3000` in the background', '⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor*; SEATS [ap:H7FOFB] §7.'],
              ['About 200K tokens for a full Conductor\'s start-up reads', '⚡ QUICK PROGRAM [ap:XUWU84], *Promotion to the full procedure*, step 5: an estimate, not a limit.'],
              ['A quick pre-pass lands below about 0.3 of its window; a question to the boom takes about 12 to 25 minutes', 'BOOM-FED AUTHOR [ap:A1WY8J] §1 and §2.'],
              ['The App\'s own names, colours, marks, model lists and id grammars', '`GET /api/app/metadata`: one payload built from the owning registries by `transcription-pane/app_metadata.py` (twelve families, `schema_version: 1`, a commit-pinned ETag) and read once per page boot by `static/app-metadata.js`. No browser file keeps a copy of its own.'],
            ],
          }},
          {group: 'Code', cat: 'cd-code'},
          {list: [
            ['`scripts/oc_launch.py`', 'Program birth, seeded launch and Manager resume with explicit model and thinking level.'],
            ['`scripts/oc_common.py`', '`quick_policy` (the one deciding field); `context_profiles`, `context_profile`, `profile_target` and `context_role` (the targets, read from the plugin\'s table).'],
            ['`scripts/oc_quick.py`', 'A quick program\'s birth: its root note (`root_note_text`), its job and its launch.'],
            ['`scripts/oc_handoff.py`', 'The outgoing holder\'s covering stop, successor start, atomic seating and first input, delivery watch and outgoing engine stop.'],
            ['`scripts/oc_seat.py`', '`dispatch_prompt` (a fresh seat, and a pre-pass), `fork_claude_prompt` (a fork of a pre-pass), `quick_prompt` (a quick worker), `follow_up_prompt`, `cmd_resume` and `cmd_resume_claude` (the resume, and its check of the room).'],
            ['`scripts/oc_steer.py`', '`compose` and `voice` (the labels); `run_manager` (a question to the Manager).'],
            ['`plugins/context-status.ts` · `scripts/claude_context_mcp.py`', 'The `context_status` tool on OpenCode and on Claude Code, and the one table of targets.'],
            ['`scripts/claude_headless/seat_prompt.py`', '`NATIVE_CONDUCTOR_RUNTIME`: what a Claude Conductor is told about its harness, the same in both modes.'],
            ['`config/agents.toml` · `agents/prompts/conductor.md`', 'An OpenCode Conductor\'s standing instructions: the `[agents.conductor]` entry, composed from `agents/prompts/conductor.md` by `prompt_composer`.'],
          ]},
        ],
      },
    ],
  }, {
    id: 'archiving',
    title: '🗄️ Archiving and backups',
    columns: ['In plain words', 'Exactly', 'When, and who'],
    jump: true,
    glance: {
      title: 'At a glance',
      sub: 'eight layers: what keeps the work safe, what happens to old material, and what stays yours',
      columns: ['The layer', 'In plain words', 'When', 'What stays yours'],
      rows: [
        {section: 'ab-edge', kind: '1 · Where our system ends', sub: 'ours, and yours', cells: [
          'At **our own scripts and the copies they write**, all on this machine\'s E: drive.',
          'Once a day they leave one set where your own backup tool can take it.',
          '**A copy off this machine:** your own backup tool, your own cloud.',
        ]},
        {section: 'ab-timers', kind: '2 · The timers', sub: 'what runs by itself', cells: [
          'Everything. Linux timers and two Windows tasks: nothing waits for you or an agent.',
          'Every 5 and 15 minutes, every hour, every 6 hours, every day, every week.',
          'Installing them once on a new machine. One command checks each.',
        ]},
        {section: 'ab-files', kind: '3 · File backups', sub: 'WSL, Windows and Git', cells: [
          'Logins, settings, every conversation, the databases and Git, copied to `E:\\WSL-Backup\\`.',
          'Every 15 minutes; the big databases every 6 hours; Git and the rest daily.',
          '**Files that Git ignores:** back them up yourself, repository by repository.',
        ]},
        {section: 'ab-guard', kind: '4 · The delete guard', sub: 'a bad delete, refused', cells: [
          'It reads every agent\'s shell command and refuses a dangerous delete. It kills nothing.',
          'Before the command runs. The agent reads why, and works around it.',
          'Day to day, nothing. The switch, if you ever want it off: it ships enforcing.',
        ]},
        {section: 'ab-tripwire', kind: '5 · The sentinel tripwire', sub: 'a bad delete, caught', cells: [
          'A sentinel file in each precious folder. If one goes, every agent\'s tools are frozen.',
          'Within about 20 milliseconds on WSL, a quarter of a second on E:.',
          'Switching it off before you move a guarded folder yourself.',
        ]},
        {section: 'ab-messages', kind: '6 · How problems surface', sub: 'who is told, and how', cells: [
          'Each layer has its own notice rule. The daily archive sends its actual receipt on every applied run, not only on a failure.',
          'At once for a trip; within the hour for a stale backup; daily for the archive.',
          'Whatever the Manager cannot safely fix on its own.',
        ]},
        {section: 'ab-sessions', kind: '7 · Conversations', sub: 'copied, kept, then trimmed', cells: [
          'Reduced History and live-store backups are separate from F2 native conversation purging.',
          'Capture has its own timer; purge follows session close, actual eligibility and a passed plan notice, not a seal-date clock.',
          '**Actual close and lifecycle facts.** Active session and program marks hold automatic purging.',
        ]},
        {section: 'ab-workflowy', kind: '8 · Workflowy', sub: 'cut, export, delete', cells: [
          'The accepting owner freezes finished pages; explicit cut and attested daily archive have separate selection owners.',
          'Read the actual timer and archive receipt. The intended work-day and release-grace selection remains unresolved.',
          '**Installation**, each **release**, and **the seal** remain separate authorized acts.',
        ]},
      ],
      whyTitle: 'What to hold on to',
      why: [
        '**Our system ends at its own copies, and they all live on this machine.** A copy anywhere else is yours to set up. {{ab-edge|Where our system ends}}',
        '**Three chances against a bad delete.** The guard refuses it, the tripwire freezes it, the backups bring it back. {{ab-how|How it fits together}}',
        '**Nothing is removed before a verified copy exists.** Trimming and archiving both write the copy, read it back, and only then delete. {{ab-sessions|Conversations}} · {{ab-workflowy|Workflowy}}',
        '**No number lives here.** Every schedule and limit belongs to a file or a page, named beside it. {{ab-pages|Pages, commands and code}}',
      ],
    },
    sections: [
      {
        id: 'ab-how',
        title: 'How it fits together',
        sub: 'the big picture, in plain words',
        lead: [
          '**The work is kept safe in three ways, and kept small in two.** A guard reads every agent\'s command and refuses a dangerous delete. A tripwire freezes every agent the moment a precious folder starts to go. And backups on a timer mean that a loss costs minutes, not months.',
          'Conversation trimming and Workflowy archiving have separate owners. Workflowy pages move through an explicit cut or the attested daily job; sealed-kind retention belongs to config/archive.toml. The intended work-day and release-grace selection is not implemented by the current cut or daily path. A release record is not proof that a grace was enforced. Nothing is deleted without the protected verified-export act.',
          'Scheduled jobs, explicit caller acts and your choices are separate. Read the actual receipt for the chosen operation. This tab names each owner; a schedule or an installed file alone does not prove that the operation succeeded.',
        ],
        cards: [
          {cat: 'ab-copy', title: 'What protects the work', lines: [
            'Three layers, so that one bad command costs minutes. The **delete guard** refuses it before it runs. The **sentinel tripwire** catches what the guard cannot see, and freezes every agent. The **backups** bring back what was lost anyway: most things as they were 15 minutes ago.',
          ]},
          {cat: 'ab-archive', title: 'What happens to old material', lines: [
            'Conversation purging uses F2 session facts and per-engine copy rules: Claude and OpenCode keep verified originals; new Neon purges keep reduced History, not new raw originals. Workflowy cutting and protected archival deletion are separate from that process.',
          ]},
          {cat: 'ab-yours', title: 'What stays yours', lines: [
            'Three separate choices. **A copy off this machine:** use your own backup tool. **Files that Git ignores:** account for them repository by repository. **The seal:** your word that a program is over, distinct from session close, conversation purge and Workflowy archive retention.',
          ]},
        ],
        items: [
          {group: 'A day on this machine', sub: 'what runs, and when', cat: 'ab-clock'},
          {code: [
            '# this machine\'s own clock (New York), on any day',
            '# every 15 minutes',
            ':10 :25 :40 :55           History copies every conversation that changed',
            ':00 :15 :30 :45           the backup takes a snapshot: logins, settings, conversations',
            'on its own clock          the usage database: meter readings every 5 minutes, model calls every 15',
            '# every hour',
            ':05                       a copy of your whole Workflowy, as its daemon last saw it',
            ':07                       Windows checks that the backup is fresh and that WSL is up',
            '# four times a day',
            '00:20 06:20 12:20 18:20   the two large databases',
            '# once a day',
            '04:30                     the usage database\'s own copy, into the Manager Library',
            '05:15                     the daily base: everything whole, then Git, then one set for the Library',
            '09:00                     not ours: the developer\'s own backup tool copies the Library to a second disk',
            '14:00                     the Workflowy archive, when its timer is on (19:00 UTC all year: 15:00 in summer)',
            'daily system timer        History\'s sweep: the month\'s image, then trimming held by Keep or ★',
            '# once a week',
            'Sunday 05:45              the backup proves that its copies read back',
            '# always',
            'at every agent command    the delete guard reads it before it runs',
            'at every moment           the tripwire watches 28 sentinel files',
          ]},
          {note: 'Every line with its unit, its command, and how to install and check it: {{ab-timers|The timers}}.'},
          {group: 'Where everything is kept', sub: 'and where our system ends', cat: 'ab-yours'},
          {code: [
            'the WSL home          the live work',
            '      │  every 15 minutes, and slower',
            '      ▼',
            'E:\\WSL-Backup\\        many dated copies',
            '      │  once a day, no logins in it',
            '      ▼',
            'the Manager Library   one set a day',
            '════════ our system ends here ════════',
            '      ┆  your own backup tool',
            '      ▼',
            'another disk          yours',
            '      ┆  your own cloud backup',
            '      ▼',
            'the cloud             yours',
          ]},
          {note: 'The Manager Library is `E:\\__daniel347x\\__Files\\ManagerLibrary\\`. Besides that daily set it holds History\'s monthly images, the full originals of trimmed conversations, the Workflowy archive files and your marks. What each place holds, and for how long: {{ab-edge|Where our system ends}}.'},
          {group: 'Who does what', sub: 'a timer, a guard, the Manager, you', cat: 'ab-copy'},
          {table: {
            columns: ['What', 'Who', 'How'],
            rows: [
              ['Copying files, on time', '**A timer**', '`oc.sh backup`, every 15 minutes and slower. {{ab-files|File backups}}'],
              ['Copying every conversation into History', '**A timer**', '`oc.sh history capture`, every 15 minutes. {{ab-sessions|Conversations}}'],
              ['Refusing a dangerous delete', '**The delete guard**', 'A check on every agent\'s shell command, before it runs. {{ab-guard|The delete guard}}'],
              ['Freezing everything when a guarded folder starts to go', '**The tripwire**', 'Two watchers, always on. One command undoes it. {{ab-tripwire|The sentinel tripwire}}'],
              ['Removing eligible native conversations', '**History\'s daily system timer**', 'The F2 sweep plans eligible closed sessions, sends the plan through Mail and acts on prior plans only after passed delivery and current per-engine checks. {{ab-sessions/ab-s-trim|Trimming}}'],
              ['Moving finished records out of Workflowy', '**The explicit cut owner or attested daily job**', 'An explicit cut names the actual pages and destination. The attested daily job separately runs its selection and protected export. {{ab-workflowy|Workflowy}}'],
              ['Fixing what stops a program from archiving', '**The Manager**', 'Under your standing ruling. {{ab-messages/ab-m-archive|The archive\'s notice}}'],
              ['Recovering after a trip', '**The Manager**, through a worker', 'Under your standing ruling; or it keeps everything frozen for you. {{ab-messages/ab-m-trip|A sentinel trips}}'],
              ['Sealing a program', '**You or the authorized lifecycle owner**', 'The daily archive does not seal open quick programs. A done card is not a sealed Room lifecycle; automatic quick sealing remains unresolved. {{ab-workflowy/ab-y-sealed|A sealed program, whole}}'],
              ['Switching the daily archive on, and each release', '**You**', 'Your recorded word, each time. For the archive it authorizes the commissioning that installs the timer after its checks; nothing switches it on without it. {{ab-workflowy/ab-y-on|The switch, and whether it is on}}'],
              ['A copy off this machine', '**You**', 'Your own backup tool and your own cloud. Not part of this system. {{ab-edge/ab-e-yours|A copy off this machine}}'],
              ['Files that Git ignores', '**You**', 'Repository by repository. {{ab-files/ab-f-ignored|Files that Git ignores}}'],
            ],
          }},
          {note: '**Orange is yours.** Every orange card, heading and row in this tab is something this system does not do: it is yours to set up, to decide or to back up. Blue is a copy we make, pink a guard against a delete, violet old material moving out, cyan a timer or a command, yellow a message or a record, green setting it up and checking it. And every opened row ends with *Where it is written*: the file, and the page, that own the rule.'},
        ],
      },
      {
        id: 'ab-edge',
        title: 'Where our system ends',
        sub: 'ours, and yours',
        lead: [
          '**Our system ends at our own scripts and the copies they write. Every one of those copies is on this machine, on its E: drive.** Getting a copy off this machine, to another disk and to the cloud, is yours to set up, with your own tools. Nothing in this system runs, configures or checks such a tool.',
          'What our scripts do is make that easy and safe. Once a day they leave one complete set, with no logins in it, in a folder your backup tool can copy. And they put it there in a way that a copier never sees half of.',
        ],
        cards: [
          {cat: 'ab-copy', title: 'Ours: the copies on E:', lines: [
            '`E:\\WSL-Backup\\` holds many dated versions, and stays on this machine on purpose. The [[Manager Library]] holds one clean set a day, History\'s images, the full originals of trimmed conversations and the Workflowy archives.',
          ]},
          {cat: 'ab-yours', title: 'Yours: a copy somewhere else', lines: [
            'Another disk, and the cloud. If the E: drive is lost, only your own backup has what was on it. You are encouraged to set one up: the Manager Library is the folder made for it.',
          ]},
          {cat: 'ab-yours', title: 'An example: the developer\'s own', lines: [
            'SyncBack Pro copies the Library to a second disk every morning, and Backblaze uploads that disk to the cloud. It is one person\'s setup, shown as a pattern. **It is not part of this system.**',
          ]},
        ],
        items: [
          {group: 'What our system makes', sub: 'every copy, and where it is', cat: 'ab-copy'},
          {table: {
            columns: ['Where, on E:', 'What is there', 'Written', 'Kept'],
            rows: [
              ['`E:\\WSL-Backup\\`', 'Dated [[snapshot|snapshots]] of the WSL home, the Workflowy cache and Git. Logins included.', 'Every 15 minutes and slower, by `oc.sh backup`.', '8 of 15 minutes, 12 hourly, 8 six-hourly, 14 daily, 8 weekly, 12 monthly.'],
              ['The Library\'s `system-backup\\`', 'One [[Library set]] a day: the same things, smaller, with the logins left out. Once a week also every transcript and the Claude host\'s database.', 'Daily, after 05:15, by `oc.sh backup`.', 'The first set of each of 14 days and of every month.'],
              ['The Library\'s `history\\`', '[[History]]\'s monthly images, and the [[full original]] of every trimmed conversation.', 'Daily, by History\'s system timer; and at each trim.', 'For good.'],
              ['The Library\'s `workflowy\\`', 'The Workflowy [[archive file|archive files]].', 'Daily at 19:00 UTC, by the daily archive.', 'For good.'],
              ['The Library\'s `usage-db\\`', 'The usage database\'s own copy.', 'Daily at 04:30.', 'The newest 14 days, and the first of each month.'],
              ['The Library\'s `app-marks\\` and `item-favorites\\`', 'Your stars, notes, names and cards, and the list of sealed programs.', 'The moment you set one.', 'For good.'],
            ],
          }},
          {group: 'How it is laid out for your backup tool', cat: 'ab-copy'},
          {
            id: 'ab-e-local', cat: 'ab-copy', name: 'Why two places on E:', toc: 'Two places on E:',
            in: 'One keeps many versions close by, logins and all. The other keeps one clean set a day, for whatever backup you run.',
            lives: '`E:\\WSL-Backup\\` sits outside the folder a backup tool would copy, so it never leaves the machine. The Library\'s `system-backup\\` sits inside it, and carries no logins.',
            back: '**Every 15 minutes** and **every day**, by the backup\'s timers.',
            brief: [
              {title: 'Why E:, and not inside WSL', lines: [
                'WSL\'s whole disk is one file on the C: drive. A copy kept inside WSL dies with it. E: is a different physical disk.',
              ]},
              {title: 'Why a folder of its own', lines: [
                'Agents write and clean up in the WSL home, in scratch and in temp folders. None of them ever writes in `E:\\WSL-Backup\\`, so no cleanup aimed at the wrong folder lands there. Only the backup tool deletes in it, through one guarded delete.',
              ]},
              {title: 'Why the versions stay local', lines: [
                'A copy every 15 minutes would churn any cloud backup, and it holds your logins. So the fast versions stay on the machine, and only one set a day, without logins, is put where it can travel.',
              ]},
            ],
            fields: [
              ['No logins in the daily set', 'Credential files are left out, the account tables of OpenCode\'s database are emptied, and known secret values are masked. The scrub is best effort. {{ab-files/ab-f-library|The Library set}}'],
              ['Where it is written', '`config/backup.json`: `local_root`, `library_root`, `library_credentials`. `docs/backup.md`; the backup plan [ap:UT4IK9] §3.1.'],
            ],
          },
          {
            id: 'ab-e-rename', cat: 'ab-copy', name: 'Built aside, then moved in whole', toc: 'The rename into place',
            in: 'Each folder of the daily set is built and checked where your tool is not looking, then moved into the Library in one step.',
            lives: 'Built in `E:\\WSL-Backup\\.staging-library\\`. Moved in by **one rename, under a new dated name**: never an overwrite, and never between 08:45 and 09:15.',
            back: '**Every day**, after the 05:15 run, by the backup script.',
            brief: [
              {title: 'Why', lines: [
                'A backup tool that copies a file while it is being written gets half a file, and then uploads it. A rename on the same disk is instant and all-or-nothing: the copier sees either nothing or the whole folder.',
              ]},
              {title: 'Why never an overwrite', lines: [
                'Every folder gets a new dated name. Nothing a copier may have open is ever replaced, and Windows never has to refuse a rename onto an open file.',
              ]},
              {title: 'Why not around 09:00', lines: [
                'The developer\'s own tool runs at 09:00, and the pause is a constant in the code, set for that tool. A run that lands inside it is recorded and skipped; the hourly timer puts the set in after 09:15.',
              ]},
            ],
            fields: [
              ['One rename a folder', 'The daily set, the new safety exports and each weekly item are separate folders, each moved in by its own rename. Not one rename for everything.'],
              ['Only this set', 'History\'s images, the usage copy and your marks are written a simpler way: a temporary file beside the real one, then a rename. The worst that can leave is a stray temporary file for a day.'],
              ['Where it is written', '`docs/backup.md`, *The Library copy*; the backup plan [ap:UT4IK9] §4.3. Code: `SYNCBACK_WINDOW`, `refuse_in_syncback_window` and `_move_in` in `scripts/oc_backup.py`.'],
            ],
          },
          {group: 'What stays yours', sub: 'not part of this system', cat: 'ab-yours'},
          {mark: 'Yours', note: '**Backing this machine up to somewhere else is yours.** This system makes its copies, puts one clean set a day in the Manager Library, and stops there. Please set up your own backup of your Windows machine to another disk and to the cloud.'},
          {
            id: 'ab-e-yours', cat: 'ab-yours', name: 'A copy off this machine',
            in: 'Another disk and the cloud: set up, run and checked by you, with your own tools.',
            lives: 'Point your tool at the Manager Library, or at the folder above it. Leave `E:\\WSL-Backup\\` out: it holds logins, and it changes every 15 minutes.',
            back: '**You.** Nothing in this system runs it or checks it.',
            brief: [
              {title: 'If the E: drive is lost', lines: [
                'Everything this system keeps is on E:: the snapshots, the Library, the Workflowy archives, the full originals, your marks. No part of the backup copies the Library itself, because the Library is where copies go. So after a lost E: drive, your own backup is the only place those things are.',
              ]},
              {title: 'What none of our copies cover', lines: [
                '- Files that Git ignores. {{ab-files/ab-f-ignored|Files that Git ignores}}',
                '- The Git copies, off this machine: they stay in `E:\\WSL-Backup\\`. What you pushed is on GitHub.',
                '- What the App keeps in the browser\'s own storage: drafts and a few settings.',
              ]},
            ],
            fields: [
              ['Where it is written', '`config/backup.json`: the Library is a destination there, never a source. THE MANAGER LIBRARY [ap:83WM6D]; the backup plan [ap:UT4IK9] §1.'],
            ],
          },
          {
            id: 'ab-e-example', cat: 'ab-yours', name: 'The developer\'s own setup', tag: 'an example, not part of this system',
            in: 'How the developer of this system backs up his own machine. A pattern to copy, to change or to ignore.',
            lives: 'SyncBack Pro mirrors `E:\\__daniel347x\\` to `D:\\Backup\\` every day at 09:00. Backblaze uploads the C: and D: drives continuously.',
            back: '**The developer**, with his own tools. As read on 2026-11-23.',
            brief: [
              {title: 'SyncBack Pro: to a second disk', lines: [
                '- A **Mirror** of `E:\\__daniel347x\\`, which holds the Manager Library, to a dedicated folder on another disk: `D:\\Backup\\`.',
                '- Every day at 09:00.',
                '- **Safe copy** on: each file is written on D: under a temporary name, then renamed, so the cloud tool never uploads a half-written file.',
                '- The repositories folder is left out.',
              ]},
              {title: 'Backblaze: to the cloud', lines: [
                '- Continuous, on the C: and D: drives.',
                '- **E: is not watched.** So the 15-minute versions, and the logins in them, are never uploaded. The Library reaches the cloud through its copy on D:.',
                '- `*.vhdx` is excluded: the WSL disk itself is never uploaded.',
              ]},
              {title: 'One thing to know before you copy it', lines: [
                'A mirror copies deletions too. A file deleted from the Library is gone from the second disk at the next run; after that, only the cloud tool\'s own version history has it.',
              ]},
            ],
            fields: [
              ['Not ours', 'This system never runs, configures or checks either tool. One line of its code knows about them: the pause from 08:45 to 09:15. {{ab-edge/ab-e-rename|Built aside, then moved in whole}}'],
              ['Where it is written', 'The backup plan [ap:UT4IK9] §2 and §4.3, which read the developer\'s settings on 2026-11-23. They live in his own tools: this Help does not follow them.'],
            ],
          },
          {note: 'Workflowy keeps your whole document in its own cloud. That is Workflowy\'s service, not ours: {{ab-workflowy/ab-y-survive|Why a program survives its conversations}}.'},
        ],
      },
      {
        id: 'ab-timers',
        title: 'The timers',
        sub: 'what runs by itself',
        lead: [
          '**Once the system-level pieces are installed, the machine runs all of this by itself.** Linux\'s own scheduler (systemd) starts each job whenever WSL is up, and two Windows tasks run while you are signed in to Windows. Nothing waits for you, for the Manager App or for an agent.',
          'Every time below is this machine\'s own clock, with one exception: the Workflowy archive is fixed in UTC.',
        ],
        cards: [
          {cat: 'ab-clock', title: 'System timers, in WSL', lines: [
            'Seven timers and one always-on service, installed in `/etc/systemd/system`. They survive a wiped home folder. The older per-user timers lived in the home, and vanished with it.',
          ]},
          {cat: 'ab-clock', title: 'Two Windows tasks', lines: [
            'The backup\'s watchdog, every hour, and the tripwire\'s watcher for the E: drive, from sign-in. Both run only while you are signed in to Windows.',
          ]},
          {cat: 'ab-clock', title: 'One job inside the Manager App', lines: [
            'History\'s own daily system timer writes the month\'s image and trims eligible old conversations, with or without the App.',
          ]},
        ],
        items: [
          {group: 'The timetable', sub: 'everything of ours on a clock', cat: 'ab-clock'},
          {table: {
            columns: ['When', 'What runs', 'What it does', 'Its unit'],
            rows: [
              ['**Every 5 minutes**, on its own clock', '`oc.sh usage_db sample`', 'One reading of every subscription meter, into the usage database.', '`usage-db-sample.timer`, a user timer'],
              ['**Every 15 minutes**, at :10 :25 :40 :55', '`oc.sh history capture`', 'Copies every conversation that changed into History.', '`oc-history-capture.timer`'],
              ['**Every 15 minutes**, at :00 :15 :30 :45', '`oc.sh backup run --tier 15m`', 'A snapshot: logins and settings, OpenCode\'s database, Claude\'s transcripts, History\'s database.', '`wsl-backup-15m.timer`'],
              ['**Every 15 minutes**, on its own clock', '`oc.sh usage_db build --since 2h`', 'Loads new model calls into the usage database. Accounting, not conversations.', '`usage-db-build.timer`, a user timer'],
              ['**Every hour**, at :05', '`oc.sh backup run --tier 1h --library-catch-up`', 'A copy of the Workflowy nodes cache. And the Library set, if today\'s is missing.', '`wsl-backup-1h.timer`'],
              ['**Every hour**, at :07', '`wsl_backup_watchdog.ps1 -Run`', 'A Windows notification if the backup is stale, an alarm is latched, or WSL is down.', 'The Windows task `wsl-backup-watchdog`'],
              ['**Every 6 hours**: 00:20, 06:20, 12:20, 18:20', '`oc.sh backup run --tier 6h`', 'The usage database and the Claude host\'s database.', '`wsl-backup-6h.timer`'],
              ['**Every day**, 04:30', '`oc.sh usage_db backup`', 'The usage database\'s own copy, into the Manager Library.', '`usage-db-backup.timer`, a user timer'],
              ['**Every day**, 05:15', '`oc.sh backup run --tier daily --library`', 'The daily base, then Git, then the Library set.', '`wsl-backup-daily.timer`'],
              ['**Every day**, 19:00 UTC', '`oc.sh archive_daily --apply`, owned by job:oc-archive-daily', 'The attested service runs open-program cuts, due sealed archives, governed cleanup and one Mail receipt. It neither freezes pages nor seals programs; an ordinary caller uses the preview or status read.', '`oc-archive-daily.timer`'],
              ['**Every day**, with or without the App', '`oc.sh history sweep`', 'The month\'s image in the Library, then trimming held by Keep or a program ★.', '`oc-history-sweep.timer`'],
              ['**Every week**, Sunday 05:45', '`oc.sh backup verify`', 'Proves that every kind of copy reads back.', '`wsl-backup-weekly.timer`'],
              ['**Always on**', 'The tripwire\'s watcher', 'Watches the 17 sentinels in the WSL home.', '`oc-tripwire.service`'],
              ['**From sign-in**, always', '`oc_tripwire_watch.ps1 -Run`', 'Watches the 11 sentinels on the E: drive.', 'The Windows task `oc-tripwire-e`'],
            ],
          }},
          {note: '**One time is in UTC.** The Workflowy archive runs at 19:00 UTC all year: 14:00 in New York in winter, 15:00 in summer. Everything else follows this machine\'s own clock.'},
          {note: '**After an outage:** inspect the actual timer trigger, service result and archive receipt. The current daily report does not establish a complete missed-run account; missed-slot diagnosis remains unresolved. Other timers have their own persistence and startup rules.'},
          {note: '**Other clocks have their own owners.** Distribution maintenance, native upgrade checks and engine startup/recovery are outside this archive schedule. The retired OpenCode wake timer is not a current recovery owner. The developer\'s own backup tool is separate: {{ab-edge/ab-e-example|The developer\'s own setup}}.'},
          {group: 'On a brand-new system', sub: 'install each once, then check it', cat: 'ab-check'},
          {table: {
            columns: ['Layer', 'Install it', 'Check it', 'Healthy looks like'],
            rows: [
              ['**The backup**', '`oc.sh backup init`, then `oc.sh backup units --install`', '`oc.sh backup status`', 'Its first line ends `OK`.'],
              ['**The backup\'s watchdog**', 'From Windows PowerShell, not as administrator: `wsl_backup_watchdog.ps1 -Install`', 'The same script with `-Status`; `-Test` shows one notification.', 'A notification appears.'],
              ['**History\'s 15-minute copy**', '`oc.sh history install-capture` is a combined History capture/sweep, daily archive and census installation, not this pair alone', '`oc.sh history status`', 'Read the actual History result; installation is not a capture receipt'],
              ['**The usage database**', '`oc.sh usage_db timers --install`', '`oc.sh usage_db timers`', 'Three timers, each with a next run.'],
              ['**The daily archive**', '`oc.sh history install-capture`, the combined installer on the operator\'s actual authority', '`oc.sh archive_daily --status`', 'Returned systemd facts for timer and service; a printed status is not an archive-health verdict or a delivered receipt'],
              ['**The tripwire**', '`oc.sh tripwire install --mode halt`, then `oc.sh tripwire place`', '`oc.sh tripwire status`', 'It ends `All sentinels present and watched.`'],
              ['**The delete guard**', 'Nothing to install: it comes with the Claude host\'s hook and the OpenCode plugin, enforcing. The live switch outranks the default', '`oc.sh delete_guard status`', '`delete guard: enforce (repository default)`'],
            ],
          }},
          {note: '**What the installers need:** WSL with systemd, and your passwordless `sudo`. They call it themselves, so run them as yourself, never as root. The whole order for a new machine is the setup checklist [ap:MESGYS], rows 14, 14b and 14c.'},
          {note: '**The installer is combined.** It handles History capture, History sweep, daily archive and census timer pairs and enables missing or inactive timers. Inspect its actual effects before choosing the authorized act. Status reports systemd facts, not permission to enable anything: {{ab-workflowy/ab-y-on|The switch, and whether it is on}}.'},
          {group: 'Where it is written', cat: 'ab-tell'},
          {note: 'Each schedule is owned by its unit file: `scripts/systemd/` for the seven system timers, `usage_db timers --install` for the three user timers, `scripts/windows/` for the two Windows tasks. The archive\'s hour is its timer\'s own `OnCalendar` line in `scripts/systemd/oc-archive-daily.timer`. Why system timers: `docs/backup.md`, *Schedules and alarms*. What starts after a restart: the startup page [ap:5BMTLI].'},
        ],
      },
      {
        id: 'ab-files',
        title: 'File backups',
        sub: 'WSL, Windows and Git',
        lead: [
          '**One tool, `oc.sh backup`, copies what would hurt to lose into `E:\\WSL-Backup\\`: a folder on a different physical disk from WSL\'s own, where no agent\'s cleanup reaches.** The small, precious things are copied whole every 15 minutes, the two large databases every 6 hours, Git and the rest once a day.',
          'Each run makes one dated [[snapshot]], and older ones are [[thinning|thinned]], so you can go back 15 minutes, a few hours, a day, a week or a month. If the WSL home were wiped, as it was on 23 November 2026, you would lose at most 15 minutes of most things.',
        ],
        cards: [
          {cat: 'ab-copy', title: 'On the WSL side', lines: [
            'Your logins and settings, OpenCode\'s database, Claude\'s transcripts and History\'s database, every 15 minutes. The usage and Claude host databases, every 6 hours. The facts needed to rebuild the machine, once a day.',
          ]},
          {cat: 'ab-copy', title: 'On the Windows side', lines: [
            'Your whole Workflowy as its daemon last saw it, every hour. The daemon\'s settings and safety copies, and five Startup shortcuts, once a day. And every Git clone on the E: drive, once a day.',
          ]},
          {cat: 'ab-yours', title: 'What stays yours', lines: [
            '**Files that Git ignores.** The Git backup skips them on purpose. If a repository keeps something precious in an ignored file, backing it up is yours, repository by repository.',
          ]},
        ],
        items: [
          {group: 'What is copied', sub: 'the complete list', cat: 'ab-copy'},
          {table: {
            columns: ['Group', 'What is copied', 'From', 'How often'],
            rows: [
              ['**A**', 'Logins, settings and small state. All of `~/.config`; `~/.claude.json`, `~/.claude` (without its transcripts), `~/.claude-third` and `~/.claude-work`; `~/.codex` and `~/.codex-2`; `~/.ssh`, `~/.databucket` and `~/.amr`; the companion\'s and the proxy\'s state folders under `~/.local/state`; `.bashrc`, `.profile`, `.bash_logout`, `.gitconfig`, `.tmux.conf`, `.bash_history` and `~/AGENTS.md`.', 'WSL', 'Every 15 minutes, whole'],
              ['**B**', 'OpenCode\'s database, which holds every OpenCode conversation (under `~/.local/share/opencode/`).', 'WSL', 'Every 15 minutes'],
              ['**C**', 'Claude Code\'s transcripts, `~/.claude/projects`, and the Claude host\'s run folders.', 'WSL', 'Every 15 minutes: the files changed since the [[daily base]]'],
              ['**D**', 'History\'s database.', 'WSL', 'Every 15 minutes, when it changed'],
              ['**E**', 'The usage database: every model call and every meter reading.', 'WSL', 'Every 6 hours'],
              ['**F**', 'The Claude host\'s database: its record of every Claude session. About 32 GB.', 'WSL', 'Every 6 hours'],
              ['**G**', 'The Workflowy nodes cache: your whole Workflowy as its daemon last saw it. One file, from `%LOCALAPPDATA%\\workflowy-mcp\\`.', 'Windows, C:', 'Every hour'],
              ['**H**', 'The Workflowy daemon\'s settings, `archive_folder.json` and `broker_token`, and its own safety copies, `nexus_backups\\`.', 'Windows, C:', 'Every day'],
              ['**I**', 'The facts to rebuild the machine: the versions of OpenCode, Claude Code, uv, Node and the global npm packages; the lists of installed packages and systemd units; four `/etc` files; three ignored files of the companion\'s own repository; the uncommitted work in the checkouts under the home folder. And five Windows Startup shortcuts.', 'WSL and Windows', 'Every day'],
              ['**J**', 'The Claude Code program itself, and the known-good copy kept for a rollback.', 'WSL', 'Every day, when its version changed'],
              ['**K**', 'Every Git clone under `__repos`: its history and its uncommitted work.', 'The E: drive', 'Every day'],
              ['**L**', 'The engine\'s Library folder, `ManagerLibrary\\engine`: each program\'s diary and shape, exports of the engine\'s journal.', 'The Manager Library, on E:', 'Every day'],
            ],
          }},
          {note: '**The daily run at 05:15 copies A to D again, whole.** That is the daily base. Every exact path is in one file: `groups` in `config/backup.json`.'},
          {note: '**Deliberately not copied:** installed programs and caches. OpenCode, Node, the Python tools and `~/.cache` are reinstalled from the setup checklist [ap:MESGYS], at the versions that group I recorded. Copying them would cost gigabytes and protect nothing.'},
          {note: '**A database in use is never copied as a raw file.** SQLite\'s own online backup writes a consistent copy onto the Linux disk first; it is checked, and only then compressed onto E:.'},
          {group: 'Where it goes, and how long it is kept', cat: 'ab-copy'},
          {
            id: 'ab-f-snapshots', cat: 'ab-copy', name: 'Snapshots, and the ladder', toc: 'Snapshots and the ladder',
            in: 'Each run writes one dated folder. Old ones are thinned on a ladder: recent history is dense, old history is sparse.',
            lives: '`E:\\WSL-Backup\\snapshots\\`, one folder a run. Kept: 8 of 15 minutes, 12 hourly, 8 six-hourly, 14 daily, 8 weekly and 12 monthly.',
            back: '**At the end of each run**, by the backup script.',
            brief: [
              {title: 'A restore point on its own', lines: [
                'Each kept snapshot can be restored by itself. Where it holds only what changed, it names the daily base it rests on, and that base is kept for as long as anything needs it.',
              ]},
              {title: 'The one guarded delete', lines: [
                'The tool deletes only its own dated folders, inside a folder that carries its marker file, and at most 4 snapshots a run. Nothing else on this machine should ever delete in `E:\\WSL-Backup\\`.',
              ]},
            ],
            fields: [
              ['Groups on their own schedule', 'E and F: the newest 4, then the first of each of 7 days (F also of 4 weeks). G: the newest 24, then 14 days and 8 weeks. K: 14 days and 4 weeks. J: the newest 2.'],
              ['Where it is written', '`config/backup.json`: `ladder`, `max_removals_per_run`, and each group\'s `retention`. `docs/backup.md`, *Where it goes* and *The guards*. Code: `plan_thinning` and `guarded_delete` in `scripts/oc_backup.py`.'],
            ],
          },
          {
            id: 'ab-f-library', cat: 'ab-copy', name: 'The Library set: once a day, no logins', toc: 'The Library set',
            in: 'One smaller copy a day, made for whatever off-machine backup you run.',
            lives: 'In the Manager Library\'s `system-backup\\` folder: groups A, B, the changed part of C, G, H\'s settings and I. On the first run of each week, also every transcript and the Claude host\'s database.',
            back: '**Every day**, right after the 05:15 run. The hourly timer catches up a missed one.',
            brief: [
              {title: 'What "no logins" means', lines: [
                'Credential files are left out. The account tables in OpenCode\'s database are emptied. Every known secret value is masked wherever else it appears, and then every byte is searched for each value.',
                '**The scrub is best effort.** A value it still finds is noted in the set\'s own record, and the copy goes in anyway.',
              ]},
              {title: 'The safety copies', lines: [
                'Each new file in the daemon\'s `nexus_backups\\` also goes once into the Library\'s `exports\\` folder, and is never rotated out there.',
              ]},
            ],
            fields: [
              ['The switch', '`library_credentials` in `config/backup.json`: `none` today. It is yours to change, never an agent\'s.'],
              ['Kept', 'The first set of each of the newest 14 days and of every month; 4 of each weekly item.'],
              ['Git is not in it', 'The Git copies stay in `E:\\WSL-Backup\\` only.'],
              ['How it is put there', '{{ab-edge/ab-e-rename|Built aside, then moved in whole}}'],
              ['Where it is written', '`docs/backup.md`, *The Library copy*; 🛡️ THE SAFETY NET [ap:SDSOWU]. `config/backup.json`: `library_retention`.'],
            ],
          },
          {group: 'Git', sub: 'standard fare, and one thing that is yours', cat: 'ab-copy'},
          {mark: 'Yours', note: '**Files that Git ignores are yours to back up, repository by repository.** The Git backup skips them on purpose. If a repository keeps something you could not recreate in an ignored file, that file is in no copy this system makes.'},
          {
            id: 'ab-f-git', cat: 'ab-copy', name: 'K · Every Git clone, once a day', toc: 'K · Git',
            in: 'Each repository\'s whole history, and the work you have not committed yet.',
            lives: 'For every ordinary clone under `__repos`: its Git store (commits, branches, reflogs, stashes, the staging area), and each checkout\'s uncommitted changes and new files. 14 daily and 4 weekly copies.',
            back: '**Every day** at 05:15, by a system timer.',
            brief: [
              {title: 'Standard fare', lines: [
                'Git already keeps history, and what you push is on GitHub. This adds the part that lives only on this machine: unpushed branches, stashes, the staging area and uncommitted edits. For most repositories that is all you need.',
              ]},
              {title: 'What it skips, on purpose', lines: [
                '- **Files that Git ignores.** {{ab-files/ab-f-ignored|Files that Git ignores}}',
                '- Dependencies, build output and caches: `node_modules`, `build`, `dist`, `.venv`, `__pycache__`, `tmp`, `oc-scratch` and the like.',
                '- Checkouts that live under a temporary folder.',
              ]},
            ],
            fields: [
              ['A repository it misses', 'Once: a warning in `oc.sh backup status`. The others still get fresh copies, and its last good copy is kept. Twice in a row: `status` turns red.'],
              ['Only on E:', 'The Git copies never enter the Library, and the optional second copy on another disk is off (`second_root`). A lost E: drive loses them; GitHub keeps what you pushed.'],
              ['Getting one back', '`oc.sh backup restore K --from ‹snapshot› --repo ‹name› --to ‹new folder›`. The steps after it: `docs/backup.md`, *Git recovery (K)*.'],
              ['Where it is written', '`config/backup.json`, `groups.K`; `docs/backup.md`, *Git data (K)*. Code: `pack_git_group` in `scripts/oc_backup.py`.'],
            ],
          },
          {
            id: 'ab-f-ignored', cat: 'ab-yours', name: 'Files that Git ignores', tag: 'yours, repository by repository',
            in: 'Whatever a repository\'s `.gitignore` leaves out is in no Git copy: not in the history, and not in the daily backup.',
            lives: 'Skipped by default. `allow_ignored` in `config/backup.json` can name exact files to include, one repository at a time. It is empty today.',
            back: '**You**, for each repository that needs it.',
            brief: [
              {title: 'Why they are skipped', lines: [
                'Ignored files are mostly things you can rebuild (dependencies, caches, build output) and sometimes secrets you would not want copied around. A tool cannot tell which of them is precious. You can.',
              ]},
              {title: 'What to do', lines: [
                '- Look at each repository\'s `.gitignore`, and ask what in it you could not recreate.',
                '- Back those files up with your own tool. Or map the repository\'s path to their exact names in `allow_ignored`.',
                '- A name there does not override the excluded folders.',
              ]},
            ],
            fields: [
              ['What this system saves anyway', 'The ignored repository-local file saved every day in group I: `packages/seatbases.json`.'],
              ['Where it is written', '`docs/backup.md`, *Git data (K)*. `config/backup.json`: `groups.K.allow_ignored` and `groups.I.repo_local`.'],
            ],
          },
          {group: 'Getting it back', cat: 'ab-check'},
          {
            id: 'ab-f-restore', cat: 'ab-check', name: 'Restoring', cmd: 'oc.sh backup restore GROUP --from SNAPSHOT --to NEW_FOLDER',
            in: 'Any group comes back from any snapshot, into a new folder beside the live one. Nothing live is overwritten.',
            lives: 'You look in the side folder and copy back what you need. Only the four databases can go back in place, and only while the program that owns them is stopped.',
            back: '**You**, or a Manager you ask. After a tripwire trip, the recovering worker may.',
            run: [
              '# any group, into a new side folder',
              'oc.sh backup restore B --from 20261124T0430Z-15m --to /mnt/c/tmp/restore-b',
              '# a database back in place (B, D, E or F): refused while its owner runs',
              'oc.sh backup restore B --from 20261124T0430Z-15m --in-place',
              '# one Git repository',
              'oc.sh backup restore K --from 20261124T1015Z-daily-git --repo my-repo --to /mnt/c/tmp/recover-repo',
            ],
            fields: [
              ['In place', 'It names what to stop, and stops nothing itself. The current database is moved aside under a new name, never deleted.'],
              ['A whole lost home', 'The order of steps is the backup plan [ap:UT4IK9] §6.2.'],
              ['Where it is written', '`docs/backup.md`, *Restore*; 🛡️ THE SAFETY NET [ap:SDSOWU], *After a loss without a trip*.'],
            ],
          },
          {group: 'Is it working?', cat: 'ab-tell'},
          {code: [
            '# oc.sh backup status   (a real reading of 2026-11-24, shortened)',
            'WSL backup · /mnt/e/WSL-Backup · OK',
            '  last good run   20261125T0130Z-15m, 3 min ago (28.7 s)',
            '  last daily base 20261124T1840Z-daily, 6.9 h ago',
            '  A small and critical: registries, logins, ac 3 min ago · full 197 MB packed',
            '  B OpenCode database                          3 min ago · packed 17 MB packed',
            '  F Claude host database (every host session,  130 min ago · packed 6,048 MB packed',
            '  G Workflowy nodes cache: the snapshot the da 28 min ago · 40 MB packed',
            '  K local Git stores and working changes       407 min ago · full 750 MB packed · 14 repositories, 1 changed worktree',
            '  snapshots 57 · 84.0 GB · 7.2 TB free',
            '  Library         20261124T1846Z-library 6.8 h ago (5 daily) · 56 exports · 10.7 GB · credentials none',
            '  verify          20261124T0916Z-verify ok, 0.7 d ago (455.5 s)',
          ]},
          {
            id: 'ab-f-status', cat: 'ab-tell', name: 'One command', cmd: 'oc.sh backup status',
            in: 'One screen: the last good run, the age of every group, the Library set, the last verify. Its first line ends `OK`, or says what is wrong.',
            lives: 'It turns red when a copy is older than its limit: 45 minutes for the 15-minute groups, 150 for the hourly one, 7 hours for the six-hourly, 26 hours for the daily ones and the Library set, 8 days for the verify.',
            back: '**You**, or anyone, at any time. It changes nothing.',
            fields: [
              ['When it is red', 'You are told, and no agent is. {{ab-messages|How problems surface}}'],
              ['Where it is written', '`stale_minutes` in `config/backup.json`; `docs/backup.md`, *Schedules and alarms*.'],
            ],
          },
          {
            id: 'ab-f-verify', cat: 'ab-tell', small: true, name: 'The weekly verify', cmd: 'oc.sh backup verify',
            in: 'A backup that cannot be read back is not a backup. Once a week every kind of copy is read back.',
            lives: 'Every packed file\'s checksum; each database unpacked and checked; each repository\'s newest Git store through `git fsck`; the Library\'s sets too. About 7 minutes.',
            back: '**Every week**, Sunday 05:45, by a system timer. By hand at any time.',
            fields: [
              ['Where it is written', '`docs/backup.md`, *Verify (weekly)*. Code: `verify_backup` in `scripts/oc_backup.py`.'],
            ],
          },
          {
            id: 'ab-f-alarm', cat: 'ab-tell', small: true, name: 'The shrink alarm', cmd: 'oc.sh backup ack',
            in: 'If something being backed up suddenly shrinks or disappears, the tool stops thinning. A deletion can never rotate the good copies out.',
            lives: 'A folder with over 30 % fewer files, a database over 30 % smaller, or a required source missing: the alarm is latched, and all thinning stops until you clear it.',
            back: '**At every run**, by the backup script. **You** clear it: check the sources, then `oc.sh backup ack`.',
            fields: [
              ['Where it is written', '`shrink` in `config/backup.json`; `docs/backup.md`, *Schedules and alarms*. Code: `shrink_alarms` in `scripts/oc_backup.py`.'],
            ],
          },
        ],
      },
      {
        id: 'ab-guard',
        title: 'The delete guard',
        sub: 'a bad delete, refused',
        lead: [
          '**Before any agent\'s shell command runs, a guard reads it. If the command holds a recursive delete that might reach something precious, the guard refuses that one command. It kills nothing.**',
          'The agent gets a refusal in place of the command\'s output: *we did not run it, here is why, here is what to do*. It follows that reason and the owning cleanup or Desk route, never rephrasing a refused delete to evade the guard.',
        ],
        cards: [
          {cat: 'ab-guard', title: 'What it refuses', lines: [
            'It checks recursive-delete targets against protected roots, History-managed stores, disposable folders and exact recorded backup decisions. A target it cannot resolve is refused rather than guessed.',
          ]},
          {cat: 'ab-guard', title: 'What happens next', lines: [
            'Nothing in the command runs. History-managed stores use History cleanup, not a backup approval. Other denials go to the Desk; an approved backup decision admits only its verified target and never overrides protected roots.',
          ]},
          {cat: 'ab-guard', title: 'Its blind spot', lines: [
            'A delete hidden inside a script that the command runs. The guard reads the command\'s text, not the script. That is what the tripwire is for.',
          ]},
        ],
        items: [
          {group: 'What the agent reads', sub: 'in place of the command\'s output', cat: 'ab-guard'},
          {list: [
            ['A protected-root refusal', 'Nothing in this command ran. A protected root cannot be approved through `oc.sh backup decide`. Read the actual refusal and ask the Desk if review is needed; do not rephrase the command to evade the guard.'],
            ['A History-managed refusal', 'Use `oc.sh history purge --key K [--apply]` with the actual History key, or leave session-local files to History lifecycle cleanup. A backup decision cannot approve this store, and this refusal does not send a Desk notice.'],
          ]},
          {group: 'What it catches', cat: 'ab-guard'},
          {
            id: 'ab-g-refuses', cat: 'ab-guard', name: 'A recursive delete, outside the allowed folders', toc: 'What it refuses',
            in: 'A command that recursively deletes a target outside its actual disposable-folder or recorded-decision allowance.',
            lives: 'It reads the command as the shell would, works out each target, and compares it with the allowed folders. A target it cannot work out without running the command is refused.',
            back: '**On every agent shell command**, before it runs, by the guard.',
            brief: [
              {title: 'The deletes it looks for', lines: [
                '`rm -r`, `rmdir -p`, `find … -delete`, `xargs rm -r`, `git clean -fd`, `rsync --delete`, `rimraf`, Node\'s recursive remove, PowerShell\'s `Remove-Item -Recurse`, and Python\'s `shutil.rmtree` in code the shell runs. Also inside `bash -c`, `eval`, a `trap` and a heredoc.',
              ]},
              {title: 'Where a delete is allowed', lines: [
                'Under `/tmp`, `/mnt/c/tmp` and `/var/tmp`; inside a project\'s folder under `oc-scratch`; a folder `mktemp` made in the same command; a worktree under `oc-worktrees`, and `git worktree remove`; `~/.cache`; and build output inside a repository: `node_modules`, `__pycache__`, `build`, `dist` and the like.',
                '**Never, whatever else allows it:** `/`, the home folder, `~/.config`, `~/.local`, `~/.claude`, `/home`, `/mnt` or a whole drive.',
              ]},
              {title: 'It reads the shell as the shell does', lines: [
                'The command that wiped the home on 23 November 2026 set `HOME` to a temporary folder for one command, then ran `rm -rf "$HOME"` after a `;`. A setting made that way lasts for its own command only, so the `rm` deleted the real home. The guard knows that rule, and refuses that command.',
              ]},
            ],
            fields: [
              ['When it cannot tell', 'It refuses. A target built from another command\'s output, from input or from an unknown variable is never let through on a guess.'],
              ['Review scope', 'A default refusal may be reviewed for a verified backup decision. Protected roots and History-managed stores are not made deletable by such a decision.'],
              ['Its cost', 'A command with no delete word in it, about 97 % of them, is passed by one quick pattern check.'],
              ['Where it is written', '`docs/delete-guard.md`, *What it refuses* and *How often it fires*. Code: `scripts/claude_headless/delete_guard.py` and `delete_guard_shell.py`.'],
            ],
          },
          {
            id: 'ab-g-blind', cat: 'ab-guard', name: 'What it cannot see', toc: 'Its blind spot',
            in: 'A delete that is not written in the command itself.',
            lives: 'A delete inside a script the command runs (`python3 cleanup.py`, `bash x.sh`); one written to a file now and run later; a deliberately disguised one.',
            back: '**Nobody**, at this layer. The tripwire and the backups stand behind it.',
            fields: [
              ['Why it does not read the script', 'It is a quick check of the common case. Your words: *"what we suspect is the more common case of dangerous bash calls directly executed as a tool call."*'],
              ['What stands behind it', '{{ab-tripwire|The sentinel tripwire}}, then the backups: {{ab-files|File backups}}.'],
              ['Where it is written', '`docs/delete-guard.md`, *What no text guard sees*.'],
            ],
          },
          {group: 'After a refusal', cat: 'ab-guard'},
          {
            id: 'ab-g-reviewer', cat: 'ab-guard', name: 'Desk review and recorded decisions',
            in: 'The Desk reviews a non-managed denial through the existing Mail and backup-decision owners.',
            lives: 'The hook sends one call-keyed notice for non-managed denials. The asking session may send a correlated question to the Desk. A justified default-path delete uses a recorded backup decision with current disk witnesses and live-holder checks; no private reviewer verdict or approval window is consulted.',
            back: '**The Desk** under its standing authority; **the primary Manager** for an explicit escalation.',
            brief: [
              {title: 'What the agent does', lines: [
                'It reads the refusal code. For a non-managed review, `oc.sh ask "role:desk" --file Q --key K` uses the actual question file and caller key. An urgent primary question uses the explicit Manager route. Managed stores instead use History cleanup.',
              ]},
              {title: 'The approved delete', lines: [
                '`oc.sh backup decide --action delete --by-role ROLE --by-ref REF --reason-file R --apply PATH` records and executes an approved delete. ROLE, REF, R and PATH are the actual authority, reference, reason file and canonical target. A recorded decision can also be executed through `oc.sh backup apply-decisions DECISION_ID`.',
              ]},
              {title: 'The answer', lines: [
                'The recipient answers with `oc.sh room answer M-<n> --file A`, using the actual ask number and answer file. The asker reads Room and may arm `oc.sh ring --on M-<n>` on that actual input for a later wake; it does not poll a private review record.',
              ]},
            ],
            fields: [
              ['No approval', 'No decision is inferred from silence or a chat line. A changed witness, live holder or unreadable decision store is reported, not treated as approval.'],
              ['Protected and managed paths', 'A backup decision does not override a protected root or a History-managed store. A managed refusal points to History and suppresses the Desk notice.'],
              ['Where it is written', '`docs/delete-guard.md`, *An approved delete* and *When the guard says no*. Code: `scripts/claude_headless/delete_guard.py`, `scripts/oc_delete_guard.py` and `scripts/backup/decisions.py`.'],
            ],
          },
          {group: 'Where it lives', cat: 'ab-check'},
          {
            id: 'ab-g-hooks', cat: 'ab-clock', name: 'Where it hooks in',
            in: 'At the three native shell-hook routes, for workers, Conductors and Managers.',
            lives: '**Claude Code:** the host\'s pre-tool hook. **OpenCode:** the Effect-native execute.before plugin and its bridge. **Neon:** its pre-tool hook. All use the shared path policy, live mode and backup-decision owner.',
            back: '**On every call**, by code. No agent can skip it.',
            fields: [
              ['Claude Code', 'The host\'s hook that runs before each tool call. A refusal is answered as a denied permission, with the message.'],
              ['OpenCode', '`plugins/delete-guard.ts`. If its check cannot run, the delete is refused, never passed unread.'],
              ['Neon', 'The host verifies the bound hook identity and delegates the shell check to the shared guard.'],
              ['Where it is written', '`docs/delete-guard.md`, *Hooks and failures*.'],
            ],
          },
          {
            id: 'ab-g-switch', cat: 'ab-check', name: 'The switch', cmd: 'oc.sh delete_guard mode off|shadow|enforce',
            in: 'One live mode for all three hook routes, read through Room.delete_guard_mode at each check.',
            lives: '`off` bypasses checking; `shadow` records what it would refuse without denying; `enforce` denies a refused check. An absent or unreadable mode is reported as not known and enforces fail-closed. A mode change is read at the next check and needs no code restart.',
            back: '**You**, or the Manager on your word.',
            fields: [
              ['Mode and code are distinct', 'A mode update is a Room-backed state act. Activating changed guard code still follows its host or OpenCode plugin load seam; changing the mode does not reload code.'],
              ['Is it working?', '`oc.sh delete_guard status` reads the live mode, static path policy and active backup decisions. A corrupt or unreadable source is named rather than reported as a healthy empty result.'],
              ['Where it is written', '`docs/delete-guard.md`, *Identity and mode*. N-3 operations.delete_guard_mode in engine.sqlite3 is the live fact; `config/delete-guard.json` owns static path policy, not a second mode switch.'],
            ],
          },
          {code: [
            '# read current facts; this does not run a delete',
            'oc.sh delete_guard mode',
            'oc.sh delete_guard status',
          ]},
        ],
      },
      {
        id: 'ab-tripwire',
        title: 'The sentinel tripwire',
        sub: 'a bad delete, caught',
        lead: [
          '**A [[sentinel]] is a small read-only file in each folder whose loss would hurt most. Nothing ever touches it. So if one is deleted or moved, something is destroying that folder, and every agent\'s running tools are frozen at once.**',
          'It catches what the delete guard cannot see: a delete inside a script, or one made from Windows. It is blunt on purpose. No agent should ever be removing those folders, so it stops everything first, and lets someone look.',
        ],
        cards: [
          {cat: 'ab-guard', title: 'What it watches', lines: [
            '28 sentinel files: 17 in the WSL home and its key folders, 11 on the E: drive (its top folders, the Manager Library, the backup folder, and five repositories\' Git stores).',
          ]},
          {cat: 'ab-guard', title: 'How fast', lines: [
            'From the delete to everything frozen: about 12 to 20 milliseconds on WSL, about a quarter of a second on E:. Measured by its drill. No real trip has happened yet.',
          ]},
          {cat: 'ab-guard', title: 'What a trip does', lines: [
            'It freezes each agent\'s tools by exact process, records what it did, pauses the backup and archive timers, interrupts every running turn, pops up a window for you and messages the Manager. Nothing is killed, and one command undoes it.',
          ]},
        ],
        items: [
          {group: 'A trip, in order', sub: 'what happens when a sentinel goes', cat: 'ab-guard'},
          {code: [
            '# the moment a sentinel is deleted or moved',
            '1 · freeze      each agent\'s running tools, by exact process id, shells first',
            '2 · record      what went, how and when, and every frozen process',
            '3 · pause       the backup, History and archive timers',
            '4 · name        the suspected culprit, while its process still exists',
            '5 · interrupt   every running turn, which ends its current command',
            '6 · tell        a pop-up for you, then one message to the Manager',
            '# afterwards, when someone has looked',
            'oc.sh tripwire resume',
          ]},
          {group: 'The freeze, and how fast', cat: 'ab-guard'},
          {
            id: 'ab-w-freeze', cat: 'ab-guard', name: 'What is frozen, and what is not', toc: 'The freeze',
            in: 'Every tool that an agent is running stops where it stands. The agents themselves, and everything that could tell them what happened, keep running.',
            lives: 'A stop signal goes to each process beneath every agent session: to one exact process id, and only if it is still the process that was planned. The Claude host, the OpenCode server, the proxy and the Manager App are exempt.',
            back: '**At the event**, within milliseconds, by the tripwire.',
            brief: [
              {title: 'Frozen, not killed', lines: [
                'A frozen process keeps its memory and its place, and `oc.sh tripwire resume` continues it. Killing happens only afterwards, by choice, and only to a named deleter: `oc.sh tripwire resume --kill-culprits`.',
              ]},
              {title: 'Also frozen', lines: [
                'A recursive delete running outside any agent, if it touches the guarded folder. And History\'s sweep, so that no trim runs while everything is frozen.',
              ]},
              {title: 'Why the sessions stay up', lines: [
                'So that every agent can still be interrupted, and told. A frozen host could deliver nothing.',
              ]},
            ],
            fields: [
              ['Never by name', 'No signal is ever sent to "anything called …": only to an exact process id whose start time still matches.'],
              ['The timers it pauses', 'The backup\'s five, History\'s 15-minute copy, the daily archive, the usage database\'s daily copy and the strand timer: so that no thinning rotates a good copy out, and nothing new starts. `resume` restarts exactly the ones it stopped.'],
              ['The interrupt has a cost', 'It ends the command that each running turn was in. `resume` cannot bring that command back: it has to be run again.'],
              ['Where it is written', '`docs/tripwire.md`, *What fires on an event* and *Freeze first, then record, then interrupt*. Code: `plan_freeze`, `pause_timers`, `interrupt_turns` and `Watcher.trip` in `scripts/oc_tripwire.py`.'],
            ],
          },
          {
            id: 'ab-w-speed', cat: 'ab-guard', name: 'How fast it fires',
            in: 'The time from the delete of a sentinel to every tool frozen.',
            lives: '**On WSL: 12 to 20 milliseconds.** The kernel itself reports the delete; nothing polls. **On E:: 200 to 265 milliseconds,** because Windows sees it and passes it into WSL.',
            back: '**Measured** by the drill, on test sentinels. No real trip has happened yet.',
            fields: [
              ['First in line', 'On E: the file is named `+OC-SENTINEL-DO-NOT-DELETE`: the `+` sorts first, so a delete that walks the folder reaches it first.'],
              ['Where it is written', '`docs/tripwire.md` gives 12 to 15 ms on WSL and 200 to 265 ms from E:. The newest drill report, of 2026-11-24, measured 19.5 ms on WSL. The drill is `oc.sh tripwire drill`, and each one writes its own report.'],
            ],
          },
          {group: 'What it watches', cat: 'ab-guard'},
          {table: {
            columns: ['Side', 'The sentinel', 'In these folders'],
            rows: [
              ['**WSL** · 17', '`OC-SENTINEL-DO-NOT-DELETE`', 'The home folder; `.ssh`; `.config` and its `opencode`, `opencode-companion` and `systemd`; `.local` and its `bin`, `share`, `share/opencode`, `state` and `state/opencode-companion`; `.claude` and `.claude/projects`; `.claude-third`; `.claude-work`; `.opencode`.'],
              ['**The E: drive** · 11', '`+OC-SENTINEL-DO-NOT-DELETE`', '`E:\\__daniel347x` and, inside it, `__Dan_Root`, `__Dan_Root\\__repos`, `__Files` and `__Files\\ManagerLibrary`; `E:\\WSL-Backup`; and the `.git` folder of `opencode-companion`, `workflowy-nexus-mcp-tools`, `manager-sessions`, `samplemealplan` and `quick-worker`.'],
            ],
          }},
          {note: 'The list is `/etc/oc-tripwire/sentinels.toml`. Only a sentinel\'s deletion or move is watched, and its folder\'s: a change to its contents is not.'},
          {group: 'Where it runs', cat: 'ab-clock'},
          {
            id: 'ab-w-wsl', cat: 'ab-clock', name: 'In WSL: a system service', cmd: 'oc-tripwire.service',
            in: 'One always-on watcher for the WSL home, started with WSL and restarted if it ever stops.',
            lives: 'It asks the Linux kernel to report any delete or move in the guarded folders. It runs as root, from a copy kept outside the home, so it still works with the home gone.',
            back: '**Always on**, as a system service.',
            fields: [
              ['Where it is written', '`docs/tripwire.md`, *What runs where*. Code: `Watcher.run` in `scripts/oc_tripwire.py`; the installed copy is `/usr/local/lib/oc-tripwire/oc_tripwire.py`.'],
            ],
          },
          {
            id: 'ab-w-windows', cat: 'ab-clock', name: 'On Windows: a sign-in task', cmd: 'oc-tripwire-e',
            in: 'WSL cannot see a delete on the E: drive. So a small Windows watcher does, and passes a trip into WSL.',
            lives: 'A PowerShell script, started at sign-in, watches each E: sentinel and its folder. A delete from WSL, from Explorer or into the Recycle Bin all count. It hands the trip to the WSL watcher, which does the freezing.',
            back: '**From sign-in**, for as long as you are signed in to Windows.',
            fields: [
              ['Only while you are signed in', 'The task runs in your own Windows session. Signed out, the E: sentinels are not watched.'],
              ['If it cannot reach WSL', 'It shows its own pop-up, *SENTINEL TRIPWIRE . E: . WSL NOT REACHED*, which says that nothing was frozen.'],
              ['A Windows program cannot be frozen', 'The agents freeze anyway. The culprit may then go unnamed.'],
              ['Where it is written', '`docs/tripwire.md`, *The E: path, end to end* and *Known limits*. Code: `scripts/windows/oc_tripwire_watch.ps1`.'],
            ],
          },
          {group: 'After a trip', cat: 'ab-check'},
          {
            id: 'ab-w-resume', cat: 'ab-check', name: 'Resuming', cmd: 'oc.sh tripwire resume',
            in: 'One command continues everything it froze, restarts the timers it paused and puts the sentinels back.',
            lives: '`resume` alone when no deleter is named. `resume --kill-culprits` first kills the named deleter\'s tools, then continues the rest. Each interrupted agent then needs a message to carry on.',
            back: '**The Manager**, through a worker, under your standing ruling. Or **you**.',
            fields: [
              ['Who decides', '{{ab-messages/ab-m-trip|A sentinel trips}}'],
              ['Refused while a deleter lives', '`resume` alone will not continue a named recursive delete that is still there. `resume --force` continues everything, when you have judged it harmless.'],
              ['Restoring what went', '{{ab-files/ab-f-restore|Restoring}}'],
              ['Where it is written', '`docs/tripwire.md`, *After a trip*; 🛡️ THE SAFETY NET [ap:SDSOWU], *After a sentinel trip*.'],
            ],
          },
          {mark: 'Yours', note: '**Before you move or delete a guarded folder yourself, switch the tripwire off:** `oc.sh tripwire mode off`. A move made in Windows Explorer trips it like any other, and so does re-cloning one of the five repositories. Afterwards, `oc.sh tripwire mode halt` and `oc.sh tripwire place` put it back.'},
          {
            id: 'ab-w-modes', cat: 'ab-check', small: true, name: 'Its three modes', cmd: 'oc.sh tripwire mode off|observe|halt',
            in: 'Off, watching only, or live.',
            lives: '`off`: a trip is logged, and nothing else. `observe`: it is recorded and announced, and nothing is frozen. `halt`: everything above. Live in `halt` on both sides.',
            back: '**You**, or the Manager on your word.',
            fields: [
              ['Two meanings of one word', 'The tripwire calls what it does a *halt*. That is not a Conductor\'s [[HALT]], which is a question for you.'],
              ['Is it working?', '`oc.sh tripwire status` must end *All sentinels present and watched.* `oc.sh tripwire drill` proves the whole path on test sentinels, and touches nothing real.'],
              ['Where it is written', '`docs/tripwire.md`, *Commands*.'],
            ],
          },
          {code: [
            '# oc.sh tripwire status   (a real reading of 2026-11-24, shortened)',
            'Sentinel tripwire · mode HALT (config /etc/oc-tripwire/sentinels.toml) · service active',
            'Watcher: running, pid 1350865 · armed 2026-11-24T11:55:45.165Z in mode halt · 36 watches',
            '  ✅ present · watched · /home/daniel347x/OC-SENTINEL-DO-NOT-DELETE',
            '  … and 16 more',
            'E: watcher (Windows): running, pid 63848 · task Running · armed 2026-11-24T11:55:47.405Z in mode halt · heartbeat 117 s ago',
            '  ✅ present · watched · /mnt/e/__daniel347x/+OC-SENTINEL-DO-NOT-DELETE',
            '  … and 10 more',
            'All sentinels present and watched.',
          ]},
          {mark: 'Today', note: '**Drilled, not yet seen live.** No real trip has happened on either side, and the OpenCode side of the freeze and the interrupt has been tested against a stand-in server only. *Ends when* a real trip, or a live drill on OpenCode, shows it.'},
        ],
      },
      {
        id: 'ab-messages',
        title: 'How problems surface',
        sub: 'who is told, and how',
        lead: [
          '**Each layer speaks up in its own way, and only when something is wrong. A quiet day sends nothing.**',
          'Some of it reaches you directly: a pop-up, a Windows notification, an amber box in the App. Some reaches the Manager, which then fixes what it safely can under two standing rulings of yours, and brings you the rest. And one thing reaches only the agent concerned.',
        ],
        cards: [
          {cat: 'ab-tell', title: 'Straight to you', lines: [
            'The tripwire\'s pop-up on your screen. A Windows notification from the backup\'s watchdog. An amber 💾 box in the Manager App.',
          ]},
          {cat: 'ab-tell', title: 'To the Manager', lines: [
            'A tripwire trip, at once. The daily archive\'s notice, when a program was held or failed. The Manager then acts under your standing rulings.',
          ]},
          {cat: 'ab-tell', title: 'To the agent alone', lines: [
            'A refused delete is the agent\'s own answer. Nobody else is told. `oc.sh delete_guard status` lists them all.',
          ]},
        ],
        items: [
          {group: 'Which event tells whom', cat: 'ab-tell'},
          {table: {
            columns: ['When this happens', 'Who hears, and how', 'What they may do'],
            rows: [
              ['**A sentinel trips**', '**You:** a pop-up on top of everything, *SENTINEL TRIPWIRE · HALT*. **The Manager:** one message, straight to the [[primary]], never through the inbox\'s batch.', 'Recover and resume when it is reasonably safe, or keep everything frozen for you. {{ab-messages/ab-m-trip|A sentinel trips}}'],
              ['**The E: watcher cannot reach WSL**', '**You:** its own pop-up, which says that nothing was frozen.', 'Look. If WSL was simply down, no agent was running.'],
              ['**The daily archive holds or fails a program**', '**The Manager on duty:** one notice naming every such program, with its size and the cause. While the [[inbox agent]] covers, it goes to the inbox first.', 'Fix what stops the program from archiving. {{ab-messages/ab-m-archive|The archive\'s notice}}'],
              ['**The backup goes stale, a source shrinks, a verify fails, or the Library set is missing**', '**You, and no agent.** `oc.sh backup status` turns red. The App shows an amber 💾 box once that trouble, timed from its native onset timestamps, has held five unbroken minutes; a timestamp-less red problem, and a distinct status-read error, show at once. Within the hour the Windows watchdog notifies.', 'Run `oc.sh backup status`, or ask a Manager to.'],
              ['**WSL itself is down**', '**You:** the Windows watchdog\'s notification. It is the one check that works without WSL.', 'Start WSL.'],
              ['**History\'s 15-minute copy fails or goes stale**', '**You:** the same 💾 box in the App.', '`oc.sh history status` says why.'],
              ['**The delete guard refuses a command**', '**Only the agent that ran it:** the refusal is the command\'s answer.', 'Work around it, or wait for the reviewer. {{ab-guard/ab-g-reviewer|The reviewer}}'],
            ],
          }},
          {
            id: 'ab-m-memory', cat: 'ab-tell', name: 'A command runs out of memory', cmd: 'oc.sh memory_cap --status',
            in: 'Each conversation shares a budget across its running commands. At 64 GiB Linux can slow them down; at the 80 GiB hard limit it can kill a process, not the conversation.',
            lives: 'The command shows the kill. A separate watcher tells the Manager on duty, through the inbox while it covers. Slowdown alone sends nothing.',
            back: '**After a kill**, the Manager can wait, tell you, consult the Conductor, or resume and clean up if safe.',
            fields: [
              ['On a new machine', '`oc.sh memory_cap --install`, then the runtime activation in setup [ap:MESGYS].'],
              ['Where it is written', '`docs/command-memory-cap.md`; 🛡️ THE SAFETY NET [ap:SDSOWU].'],
            ],
          },
          {group: 'What the Manager may fix itself', sub: 'two standing rulings of yours', cat: 'ab-tell'},
          {
            id: 'ab-m-trip', cat: 'ab-tell', name: 'A sentinel trips', tag: 'your standing ruling for a real trip',
            in: 'The Manager is told at once, with everything it needs, and with your permission to recover on your behalf.',
            lives: 'One message labelled `Sentinel tripwire writes:`: what went, what was frozen, the suspected culprit, where the record is, and your ruling word for word. It asks the Manager to start a worker on Claude Opus 5.5 at max thinking.',
            back: '**At the trip**, by the tripwire. **The Manager** then acts, or keeps everything frozen for you.',
            brief: [
              {title: 'Your ruling', lines: [
                '*"to just use its best judgment whether to keep things halted for me to return or whether it\'s reasonably safe to do a restore and manage the resumption of everything itself on my behalf, just to keep things moving."*',
                '*"Because if this happens in the middle of the night, I don\'t want to lose the whole night if possible."*',
              ]},
              {title: 'What the worker may do', lines: [
                'Look carefully at what happened. Restore deleted material from the backups. Cross-check everything. Resume the frozen programs when, in its best judgment, that is reasonably safe. Or keep everything frozen until you return.',
              ]},
              {title: 'Why a worker, and why max thinking', lines: [
                'The Manager\'s own conversation may be nearly full, and this has to be right. So it starts a fork, or launches a quick program through a fork when its own context is low.',
              ]},
            ],
            fields: [
              ['Not through the inbox', 'A trip is an emergency: it goes to the current primary itself, whoever covers the Manager\'s messages.'],
              ['A drill', 'A drill composes the same message, says that it is a drill and authorizes nothing, and sends none.'],
              ['Where it is written', 'Your ruling [ap:9P73OJ]; 🛡️ THE SAFETY NET [ap:SDSOWU], *After a sentinel trip*; `docs/tripwire.md`, *After a trip*. Code: `compose_messages` in `scripts/oc_tripwire.py`; `TRIPWIRE_SENDER` in `scripts/oc_steer.py`.'],
            ],
          },
          {
            id: 'ab-m-archive', cat: 'ab-tell', name: 'The archive\'s notice', tag: 'your standing ruling on archive failures',
            in: 'On every applied run, one Mail notice goes to role:inbox with its actual archive outcomes, including holds and failures. A preview writes a report but sends no notice.',
            lives: 'The daily receipt records cut, sealed archive, development cleanup and Mail outcomes. It is a factual receipt, not a ruling, an automatic problem classification or proof of handling.',
            back: '**The attested daily job** sends; **the actual recipient and Manager** judge what needs action under your ruling.',
            brief: [
              {title: 'Your ruling', lines: [
                '*"I want the Manager empowered every time it learns a program failed to archive. Use your judgment to decide what\'s a real problem. If the fix is dangerous or unclear, or there\'s real ambiguity, halt and show it to me. Otherwise just make the fix."*',
              ]},
              {title: 'In practice', lines: [
                'Read the actual failure and its owner before acting under your ruling. Use the current cast and actual authority, not a model fixed in this guide. A reported hold does not authorize a runtime repair or prove that the next archive run will succeed.',
              ]},
              {title: 'Which holds are worth a message', lines: [
                'Every applied run sends its one receipt; current run_daily does not implement the old size/age suppression or quiet-run silence. Read each returned reason and actual freeze, session, retention or ledger fact. Missing work-day and release-grace selection remains unresolved, not an ordinary wait certified by this receipt.',
              ]},
            ],
            fields: [
              ['Its road', 'The recorded recipient is role:inbox. Inbox custody, onward relay and an answer are separate facts; automatic timed batching is not proved. {{ib-reaches|What reaches it}}'],
              ['Delivery evidence', 'Read the actual Mail row and receipt. An M number or successful send is not proof of handling; no separate pending-notice startup reader is implied.'],
              ['Check at any time', '`oc.sh archive_daily --status` prints systemd timer/service facts only. Read the actual daily report for archive outcomes.'],
              ['While the timer is off', 'A disabled timer is not a past-result reader and does not authorize installation to clear an old warning. Any actual service run and its Mail receipt must be read separately.'],
              ['Where it is written', 'Your ruling [ap:G5MLJR]; MANAGING PROGRAMS FROM HERE [ap:8Z49BK], *Archiving a live program*. Code: the daily run and its Mail receipt in `scripts/oc_archive_daily.py`; the Workflowy size budget and its notice in `scripts/oc_wfsize.py`.'],
            ],
          },
          {group: 'Straight to you', cat: 'ab-tell'},
          {
            id: 'ab-m-box', cat: 'ab-tell', name: 'The amber 💾 box', tag: 'in the Manager App',
            in: 'A compact expandable amber item in the desktop title bar (right of the pane toggles), or part of the one-line phone warning strip, when the backup or History\'s copy is in trouble.',
            lives: '*WSL backup needs attention*. Click the desktop item or tap the phone\'s **⚠️ N warnings ▾** strip for the original problem lines and the one command, `oc.sh backup status`, in a scrollable overlay over the panes. A single phone warning takes the same one line as several; tap again, tap outside or press Escape to close. Its five-minute display grace is stateless over the problem\'s native onset timestamps: it appears once that recorded trouble has held five unbroken minutes; a timestamp-less red problem, and a distinct status-read error, appear immediately, and the box goes at the first good reading.',
            back: '**Once a minute**, the Manager App looks. It never acts.',
            fields: [
              ['Why five minutes', 'A display grace over the recorded onset timestamps (a passed due ring\'s `passed_at`, the failed run, verify or Library receipt\'s `finished_at`, a strict alarm\'s `raised_at`, systemd\'s `ExecMainExitTimestamp` as `units[u].exited_at`, or History\'s recorded failure time or capture-staleness onset). A timestamp-less red problem shows at once; nothing is remembered in the browser across a reload.'],
              ['What it cannot show', 'WSL itself being down: then the App is down too. The Windows watchdog covers that.'],
              ['Where it is written', 'The App\'s README, *The backup box*; `docs/backup.md`, *Schedules and alarms*. Code: `GRACE_MS` and `POLL_MS` in `static/backup-warning.js`.'],
            ],
          },
          {
            id: 'ab-m-native', cat: 'ab-tell', name: 'The amber 🧬 item', tag: 'in the Manager App',
            in: 'The third compact item in the desktop title bar (right of the 💾 backup item), or one more row in the phone\'s one-line warning strip, when `oc.sh native status` has something open: an unknown native item, a service holding names its declaration does not account for, or an installed runtime binary with no conclusive check.',
            lives: '*Runtime compatibility needs review*. Click the desktop item or tap the phone\'s **⚠️ N warnings ▾** strip for one line per item, four at most and then "and N more", and the one command, `oc.sh native status`, in a scrollable overlay over the panes. It shows at the first good reading with an item, stays through a failed read, and goes at the first good empty one.',
            back: '**Once a minute**, the Manager App reads `GET /api/native/status`. It never acts and never blocks anything.',
            fields: [
              ['Why three missed polls hide it', 'Because unknown is not a problem: a read that cannot answer shows nothing new and clears nothing, and three in a row take the item away.'],
              ['What it cannot do', 'Refuse an update, a launch, a close or a send; it only names what is open. The minute check tells the Manager on duty, and this tells you.'],
              ['Where it is written', 'The App\'s README, *The runtime-compatibility item*; `docs/architecture/opc-runtime-compat.md`. Code: `POLL_MS` in `static/native-warning.js`, `native_status.py`, and the shared mount in `static/titlebar-item.js`.'],
            ],
          },
          {
            id: 'ab-m-watchdog', cat: 'ab-tell', name: 'The Windows watchdog', cmd: 'wsl-backup-watchdog',
            in: 'An hourly look from outside WSL: the one check that still works when WSL is gone or its timers have vanished.',
            lives: 'A Windows notification when the newest good backup run is over 45 minutes old, when an alarm is latched, or when WSL is down.',
            back: '**Every hour** at :07, by a Windows task, while you are signed in.',
            fields: [
              ['Try it', 'Its script with `-Test` shows one notification. With `-Status` it shows the task and its last check.'],
              ['Where it is written', '`docs/backup.md`, *Schedules and alarms*. Code: `scripts/windows/wsl_backup_watchdog.ps1`.'],
            ],
          },
          {note: 'How a message reaches the Manager on duty, and what the inbox does with it, is the 📥 Inbox tab\'s subject: {{ib-reaches|What reaches it}} · {{ib-batch|The batch}}.'},
        ],
      },
      {
        id: 'ab-sessions',
        title: 'Conversations',
        sub: 'copied, kept, then trimmed',
        lead: [
          '**Capture, backup and purge are different acts.** History keeps reduced conversations; backups copy live stores; F2 can remove an eligible native conversation after session close and its actual checks.',
          'Claude and OpenCode purges retain verified full originals. A new Neon purge keeps reduced History, not a new raw original. Session closure, program lifecycle, marks and native-use facts come from Room; no seven-day seal-date clock decides this removal.',
        ],
        cards: [
          {cat: 'ab-copy', title: '1 · The compact history: always', lines: [
            'Every 15 minutes, every conversation that changed is copied into [[History]]: prompts, answers, tool names and short previews. With or without the App. It is kept for good.',
          ]},
          {cat: 'ab-copy', title: '2 · The full copy: backed up, never moved', lines: [
            'The live stores themselves, OpenCode\'s database and Claude\'s transcripts, are in the 15-minute backup. The live conversations stay exactly where they are.',
          ]},
          {cat: 'ab-archive', title: '3 · The removal: current F2 eligibility', lines: [
            'The sweep distinguishes planning from deletion. A passed plan notice permits later per-engine checks; it is not deletion success. The purged fact records the completed native removal.',
          ]},
        ],
        items: [
          {group: 'The three, side by side', cat: 'ab-copy'},
          {table: {
            columns: ['', '1 · The compact history', '2 · The full copy', '3 · The removal'],
            rows: [
              ['**What it does**', 'Copies a reduced version into History\'s own database.', 'Copies the live stores, whole, into the backup.', 'Purges eligible native Claude, OpenCode or Neon material through its F2 owner.'],
              ['**Which conversations**', 'Every one that changed, open ones included.', 'All of them.', 'Closed eligible sessions, including recorded freestanding work and qualifying done sessions of an open program; actual marks and other holds still apply.'],
              ['**When**', 'Every 15 minutes, at :10 :25 :40 :55.', 'Every 15 minutes. The Claude host\'s database: every 6 hours.', 'A later F2 sweep after a prior plan notice is passed and current execution checks succeed.'],
              ['**What the copy holds**', 'Prompts, answers, tool names, short input previews. No thinking, no tool outputs.', 'Everything.', 'Claude and OpenCode: verified originals. New Neon purges: reduced History, not a new raw archive.'],
              ['**Does the live conversation stay?**', 'Yes.', 'Yes.', 'Not after a confirmed purge. The retained readable copy and restore support are per-engine.'],
              ['**Who runs it**', 'A system timer: `oc.sh history capture`.', 'A system timer: `oc.sh backup`.', 'History\'s daily system timer: `oc.sh history sweep`.'],
            ],
          }},
          {group: 'The two copies', cat: 'ab-copy'},
          {
            id: 'ab-s-capture', cat: 'ab-copy', name: 'The compact history', cmd: 'oc.sh history capture',
            in: 'A permanent, readable record of every conversation, small enough to keep for years.',
            lives: 'Each run copies every conversation changed since its last copy, open ones included, into History\'s database: prompts, answers, and each tool call\'s name, status and a 120-character preview of its input.',
            back: '**Every 15 minutes**, by a system timer. It needs neither the App nor an agent.',
            brief: [
              {title: 'What it is for', lines: [
                'It is what 📦 History in the Programs pane shows, and what an agent reads once the live copy is gone. A conversation is exposed for about 15 minutes at most: the time before its first copy.',
              ]},
              {title: 'Not the usage database', lines: [
                'A second 15-minute job loads the token counts of every model call into the usage database. That one is accounting: which model, how many tokens, what it cost. It holds no conversation.',
              ]},
              {title: 'The monthly image', lines: [
                'Once a day History\'s system timer rewrites the current month\'s image in the Manager Library, `session-history-YYYY-MM.jsonl.gz`, independently of the App. History can be rebuilt from those images alone.',
              ]},
            ],
            fields: [
              ['What it leaves out', 'Thinking, tool outputs and attachments. Those are in the live copy, or in the full original of a trimmed conversation.'],
              ['What it has not copied yet', '`oc.sh uncaptured --backend all` lists the conversations History still lacks. It changes nothing.'],
              ['Is it working?', '`oc.sh history status`: `capture_timer` reads `enabled`, `capture_state` reads `ok`, and turns `stale` past 45 minutes.'],
              ['Where it is written', '`docs/session-history.md`; HOW THE MANAGER APP KEEPS ITS HISTORY [ap:BZ38US]. Code: `capture` in `scripts/oc_history.py`; `scripts/systemd/oc-history-capture.timer`.'],
            ],
          },
          {
            id: 'ab-s-full', cat: 'ab-copy', name: 'The full copy, in the backup', toc: 'The full copy',
            in: 'The complete conversations, thinking and tool outputs included, are backed up as files and databases while they stay live.',
            lives: 'OpenCode\'s database, and Claude Code\'s transcripts and run folders: every 15 minutes. The Claude host\'s database: every 6 hours. Once a day and once a week, into the Library set too.',
            back: '**Every 15 minutes**, by the backup\'s timer.',
            fields: [
              ['Nothing moves', 'This is a backup, not archiving: the live conversations are not touched.'],
              ['The detail', 'Groups B, C and F: {{ab-files|File backups}}.'],
              ['Where it is written', '`docs/backup.md`, *What is copied, and how often*.'],
            ],
          },
          {group: 'The removal', sub: 'trimming', cat: 'ab-archive'},
          {
            id: 'ab-s-trim', cat: 'ab-archive', name: 'Trimming',
            in: 'F2 removes eligible native conversation material using actual Room facts, with per-engine preservation and deletion checks.',
            lives: 'Session close records pending purge work. sweep_purges recovers interrupted deleting rows, checks prior planned rows against their plan notice, then plans eligible pending or withdrawn rows and sends one Mail notice to role:inbox. There is no seven-day seal clock.',
            back: '**Every day**, by History\'s system timer, with or without the App.',
            brief: [
              {title: 'What the current predicate checks', lines: [
                '- A close request must be recorded, no seat held, no active message and no waiting ring.',
                '- A recorded freestanding session may qualify. For an open program, the session must be done with no owed work; a sealed lifecycle satisfies that program check. Unknown program facts hold.',
                '- Active session and program star/Keep marks hold automatic purge; a Workflowy tag or authored note is not that typed mark.',
                '- Native process/drain, shared-native use and per-engine execution checks are separate from planning. Unknown required facts hold.',
                '- A restored Claude or OpenCode purge is recorded restored and does not re-enter the automatic pending/planned path.',
                '- Special protection inferred from a pre-pass, parked base, PARTIAL socket or authored retention list is not supplied by this predicate; that intended authored protection remains unresolved.',
              ]},
              {title: 'Delivery is not deletion', lines: [
                'A planned row waits while its notice is waiting, passing or not known. passed allows the later execution checks; returned becomes plan_returned and is not automatically reissued. A current hold can withdraw the plan. A newly made plan is not executed in the same sweep.',
              ]},
              {title: 'What a trim keeps', lines: [
                'Reduced History remains readable. Claude and OpenCode have verified originals; new Neon purges have reduced History only. Marks keep their own identities and owners. A preserved copy is not permission to resume an ended session.',
              ]},
              {title: 'If anything fails', lines: [
                'Before deletion, a failed required capture, original verification or current eligibility check holds the act. Once a deletion has begun, its recorded deleting state and exact recovery path remain authoritative; do not infer that every native byte survived an interrupted purge.',
              ]},
            ],
            fields: [
              ['A ★ on a session', 'Active session and program marks are read by Room.trim_facts and hold the automatic purge. Their display role does not cancel that retention fact.'],
              ['A quick program', 'A held quick lead\'s covering `--done` auto-seals an open, unpaused program with no Keep mark; it declares the whole program finished. Use `--waiting` while the program continues. Non-lead workers retain ordinary done covering closes. The purge owner checks actual session/program facts; the daily Workflowy archive does not seal open quick programs. {{ab-workflowy/ab-y-sealed|A sealed program, whole}}'],
              ['Where it is written', '`docs/session-history.md`, *Purging a live copy*; [ap:BZ38US]. Code: history_trim.sweep_purges, _eval_planning_predicate, _execute_rowed_purge and restore_purged; oc_history.sweep owns capture and period publication.'],
            ],
          },
          {
            id: 'ab-s-restore', cat: 'ab-archive', name: 'Bringing one back', cmd: 'oc.sh history restore KEY',
            in: 'Restore recovers supported original bytes; it does not launch work, reopen a core-closed session or prove a native resume.',
            lives: 'Use the actual key. restore_purged requires a purged F2 row when one exists. Claude restore is files-only, with no host-row reinstatement; OpenCode imports missing original sessions parent-first without overwriting live data. Successful supported restores record restored.',
            back: '**You**, or a Manager you ask.',
            fields: [
              ['Afterwards', 'Claude/OpenCode restoration updates the purge and History restoration facts after verified recovery; the restore itself sends no new assignment. Read its actual outcome before any separate lifecycle act.'],
              ['Neon', 'New post-cutover purges have no original: restore returns antigravity_not_archived and directs you to reduced History. A kept pre-cutover original can be restored files-only, readable but not resumable, without recreating host rows.'],
              ['Where it is written', '[ap:BZ38US], *The two kinds of reimport*; `docs/session-history.md`, *Full originals*.'],
            ],
          },
          {mark: 'Today', note: '**A Claude Code restore is proven in tests only.** Your own check of one real restore, on your own login, is still owed. *Ends when* you have resumed one restored Claude conversation.'},
          {group: 'Why keep them at all', cat: 'ab-copy'},
          {text: [
            '**The Programs pane is built on these records.** It shows the sessions that ran for every program, live or long finished, with their rounds, your stars and your notes. History shows an archived program in full, without Workflowy. And they are what you debug from.',
            'What they are not is something a program needs in order to keep running: {{ab-workflowy/ab-y-survive|Why a program survives its conversations}}.',
          ]},
        ],
      },
      {
        id: 'ab-workflowy',
        title: 'Workflowy',
        sub: 'cut, export, delete',
        lead: [
          '**Workflowy holds the authored work record; Room holds managed state.** The accepting owner freezes finished pages. An explicit cut, export and protected delete can move selected material into an archive file while preserving read-only handles. The intended work-day and release-grace eligibility remains unresolved in the current selection paths.',
          '**The cut** moves actual selected pages within Workflowy; **the export** writes a verified file; **the delete** removes the exported subtree through its protected owner. The attested daily job separately selects and runs its pipeline. `oc.sh archive_daily --status` reads systemd facts, not a result or proof of installation: {{ab-workflowy/ab-y-on|Installation and status}}.',
        ],
        cards: [
          {cat: 'ab-archive', title: '1 · The cut', lines: [
            'An explicit cut names actual frozen pages and exactly one destination. The daily job separately selects registered roots using freeze facts and Room.open_sessions holds. Neither path implements the intended work-day or release-grace wait; that selection feature remains unresolved. Moving selected pages does not move the live root or leave Workflowy.',
          ]},
          {cat: 'ab-archive', title: '2 · The export', lines: [
            'That Dock is written to one new archive file in the Manager Library, and the file is verified. The pieces are now in both places.',
          ]},
          {cat: 'ab-archive', title: '3 · The delete', lines: [
            'Only after a verified export, with the expected number of nodes, and the daemon\'s word that every frozen page in it is unchanged, is the Dock deleted from Workflowy. Its handles still open, read-only, from the file.',
          ]},
        ],
        items: [
          {group: 'Why archive Workflowy', cat: 'ab-archive'},
          {
            id: 'ab-y-survive', cat: 'ab-copy', name: 'Why a program survives its conversations', toc: 'Programs live in Workflowy',
            in: 'Authored work records and managed state have different owners. Keeping the work record is not proof that every conversation can be discarded or rebuilt.',
            lives: 'Workflowy holds authored prompts, Results, decisions, Brief documents and registry notes. Room holds actual program lifecycle and session/socket bindings. An authored registry row is not a managed binding or proof of what a particular invocation read.',
            back: '**A design boundary, not a recovery receipt.** Automatic registry/archive projection and per-invocation Brief projection remain unresolved.',
            fields: [
              ['What does need a conversation', 'Resuming one particular conversation that has ended, and reading exactly what was said in it.'],
              ['Who backs Workflowy up', 'Workflowy keeps your document in its own cloud: their service, not ours. This system adds an hourly copy of the whole tree as its daemon last saw it: group G of {{ab-files|File backups}}.'],
              ['In the Conductors tab', 'The program outlives every conversation: {{cd-continue|How it continues}}.'],
              ['Where it is written', '[ap:BZ38US], *Why everything lines up again: native ids*; the Program Interface [ap:O2QNOF] §6 for the registry.'],
            ],
          },
          {note: '**Why archive it anyway: size, and independence.** A long program piles up thousands of nodes and tens of megabytes, and every refresh of the Workflowy daemon\'s cache pays for every node. An archive file takes them out of the document, and gives the program a copy on your own disk.'},
          {group: 'The frozen state', sub: 'two marks, and who sets them', cat: 'ab-archive'},
          {note: '**A page leaves Workflowy only when nothing can write to it any more, and nothing has tried.** "Cannot write" is the frozen state: a mark on the page that the Workflowy daemon enforces. Nothing is guessed from a note, a title or a list.'},
          {
            id: 'ab-y-frozen', cat: 'ab-archive', name: 'Frozen and pinned: the two marks', toc: 'Frozen and pinned',
            in: 'Two tags at the end of a page\'s name. `#frozen`: this page, and everything under it, is finished. `#pinned`: this page will still be written.',
            lives: 'The daemon refuses every agent write to a [[frozen page]] or beneath it, and it refuses to freeze anything that holds a [[pinned page]]. A page with neither mark is simply live: writable, and never moved by the cut.',
            back: '**At every write**, by the Workflowy daemon. No agent or script has to remember.',
            brief: [
              {title: 'What a freeze changes', lines: [
                'Only writes. The page keeps its place, its handle and its content, and reads exactly as before. One command unfreezes it.',
              ]},
              {title: 'What is refused', lines: [
                'Editing its name or its note. Adding anything under it. Moving a page into it, or out of its inside. Deleting it. And changing `#frozen` or `#pinned` with an ordinary tag command or a rename: only the freeze and pin commands change those two.',
              ]},
              {title: 'What still works', lines: [
                'Reading it. Completing it, or uncompleting it. Adding or removing any other tag. And moving the frozen page as a whole: it stays frozen.',
              ]},
              {title: 'A pin beats a freeze', lines: [
                'A freeze whose pages include a pinned one is refused, and names the pin. Pins are for pages that live long: a job that takes follow-ups, a page a halted program will write when it resumes.',
              ]},
              {title: 'No mark is not a verdict', lines: [
                'An unmarked page stays in Workflowy because nothing says it is finished. That is the safe side, never a failure. It is not a licence to archive it either: unknown stays.',
              ]},
            ],
            fields: [
              ['Never frozen', 'A program\'s own root. A page mapped from source code. And a program\'s `📁 Working notes` or `📚 Doctrine pointers` container: the finished pages inside it are frozen one by one.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §4. Code: `freeze_state.py` in the Workflowy daemon (NEXUS); `scripts/oc_freeze.py`.'],
            ],
          },
          {
            id: 'ab-y-who', cat: 'ab-archive', name: 'Who freezes a page, and when', toc: 'Who freezes',
            in: 'The act that finishes a piece of work freezes it. Nothing is frozen by a guess, and the cut never freezes anything.',
            lives: 'The accepting owner freezes the actual accepted scope using its actual evidence. Script-owned write-once records use their own finishing act. The daily archive does not freeze pages or reconstruct acceptance from headings.',
            back: '**At each finishing act**, by the accepting owner or actual record writer.',
            brief: [
              {title: 'The acts', lines: [
                '- **A closing summary is accepted** (a [[FINAL]]): the whole unit or wave it closes.',
                '- **A running summary is accepted** (a PREFIX): the earlier summary and the work behind it, never the newest work.',
                '- **A result is accepted**, in a program without summaries: that result.',
                '- **A specification is locked:** its reviews and decisions, never the specification, which can still be revised.',
                '- **A Conductor Report is published:** the report, and its page for you.',
                '- **A question and answer, or a steer record, is finished:** the actual record owner freezes the completed record, not an unfinished exchange inferred from a send.',
              ]},
              {title: 'Selection is not acceptance', lines: [
                'There is no automatic completion scanner in the current daily path. Use the current writer-at-the-act freeze owners and actual supporting evidence: {{ab-workflowy/ab-y-finished|Finished, or still live}}.',
              ]},
              {title: 'Programs from before the frozen state', lines: [
                'An authorized owner must identify the actual finished scope and evidence before an explicit freeze. Age, a title or an old record shape is not an automatic backfill decision; missing acceptance stays unresolved.',
              ]},
              {title: 'Your own hand', lines: [
                'Type `#frozen` at the end of a page\'s name, or delete it. The daemon notices at its next cache refresh: a typed tag is taken as a freeze, a deleted one as an unfreeze, and both are recorded.',
              ]},
            ],
            fields: [
              ['The order', 'First the title or status changes, then the freeze. Tidying moves come before the freeze: a frozen page refuses moves inside it.'],
              ['A wrong freeze', 'Costs one refused write and an unfreeze. The page never left Workflowy.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §7; CONSOLIDATION [ap:VL689Q] §3, *The freeze*. The companion CLI delegates explicit freeze acts through scripts/oc_freeze.py to the NEXUS freeze owner.'],
            ],
          },
          {
            id: 'ab-y-refused', cat: 'ab-tell', name: 'A refused write: what it means', toc: 'A refused write',
            in: 'An agent tried to write to a frozen page. Nothing was written, and nothing is broken.',
            lives: 'The refusal is named `frozen_target`. It says which frozen page stopped the write, when and why that page was frozen, and what to do next.',
            back: '**At the write**, by the daemon. **The agent** then does one of two things.',
            brief: [
              {title: 'What the agent does', lines: [
                '- **The page is its own, and its work continues:** it unfreezes the page with a reason, then writes.',
                '- **Otherwise:** it leaves the page alone and carries on in a new page that cites it.',
              ]},
              {title: 'What is never done', lines: [
                'History that an accepted record covers is not reopened. And a frozen record is not unfrozen just to tidy its wording: a correction goes in a new page beside it.',
              ]},
              {title: 'What a refusal leaves behind', lines: [
                'The attempt is recorded, and the page is now [[contested]]. The cut will not move a contested page until someone settles it: its owner unfreezes it, or the freeze is reaffirmed.',
              ]},
            ],
            fields: [
              ['Three edges', 'Changing a frozen Dock\'s local or favorite setting is refused. So is a touch of a frozen page. And a hand edit the daemon has not yet seen can make an agent\'s tag change look like a rename, which is refused: the safe direction.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §4.4; UNIVERSAL RULES [ap:93GK36], R5. Every agent\'s instructions carry it: `agents/prompts/worker_doctrine.md`, staged to `~/AGENTS.md`.'],
            ],
          },
          {note: '**The commands, and the daemon\'s own verbs.** Naming a command here is not a go-ahead to run it: all but the listings change a mark or the daemon\'s record.'},
          {list: [
            ['`oc.sh freeze "[ap:X]" … --basis CODE`', 'Freezes finished pages. The basis code says why: `accepted_final`, `behind_prefix`, `accepted`, `locked_lineage`, `write_once` or `backfill`. `--basis-ref` names the record the freeze rests on.'],
            ['`oc.sh unfreeze "[ap:X]" … --reason-file F`', 'Reopens a page whose work continues. A page that is only inside a frozen page is refused, naming the page to unfreeze.'],
            ['`oc.sh pin "[ap:X]" … --reason-file F` · `oc.sh unpin`', 'Marks a page that will still be written, so that it cannot be frozen; or clears the mark.'],
            ['`oc.sh card "[ap:PROG]" --result-file F --halted --pin "[ap:X]"`', 'The one act at a halt: the card is written, and each named page is pinned for the resume. `--pin` repeats.'],
            ['`oc.sh frozen "[ap:PROG]" [--all] [--json]`', 'A pure Room plus NEXUS listing: program metadata, frozen roots, unmarked anomalies, pins, release and reported problems. It computes no work-day eligibility, ripe count or journal plan.'],
            ['`oc.sh release "[ap:PROG]" --reason-file F [--revoke]`', 'Records your word for a program that is not running: {{ab-workflowy/ab-y-release|A release, a seal, or waiting}}. The caller is attested; no actor flag supplies your identity.'],
            ['The daemon\'s verbs, for agents', '`node.freeze`, `node.unfreeze`, `node.pin`, `node.unpin`, `node.freeze.reaffirm`, `node.freeze.release` and `node.freeze.release_revoked` change a mark or the record. `node.freeze.status` and `node.activity` only read. `node.freeze.verify` reads, and records a page it finds changed as contested.'],
          ]},
          {group: 'The wait', sub: 'work days, a release, a seal', cat: 'ab-archive'},
          {
            id: 'ab-y-window', cat: 'ab-archive', name: 'Work days, and the two-day wait', toc: 'Work days',
            in: 'The policy intent is to wait for two complete work days after freezing, not merely two idle calendar days.',
            lives: 'That policy defines a work day as a New York calendar day containing real program work; today is incomplete. Current explicit cut and daily selection do not implement that journal-based wait. It remains unresolved, not guaranteed by a freeze mark, release record or timer.',
            back: '**Policy intent, not implemented eligibility.** The current listing reads recorded facts only.',
            brief: [
              {title: 'What counts as work', lines: [
                'Under the intended policy: a job page created, a result written or a decision recorded, excluding the maintenance acts below. This is not a classification produced by current frozen_report.',
              ]},
              {title: 'What does not', lines: [
                '- A Conductor keeping its own records: its state, the Ledger, the card, its list of sessions, its reports and settings.',
                '- A question and its answer, or a steer.',
                '- A write to the program\'s root page itself.',
                '- Freezing, unfreezing, pinning and releasing, and the few writes a frozen page still allows.',
                '- The archive\'s own moves and deletes.',
              ]},
              {title: 'So an idle program never empties by itself', lines: [
                'That is the intended work-day rule, not a current enforcement receipt. The daily selector checks registered roots, pins, contests and actual session-socket overlap; it does not count work days or apply release grace.',
              ]},
              {title: 'If the journal has a gap', lines: [
                'The intended rule would keep uncertain days from shortening the wait. No missing journal fact may be reconstructed from a title, note or transcript; the implementation gap remains explicit.',
              ]},
            ],
            fields: [
              ['The intended numbers', 'Two work days, New York time, from MasterSpec [ap:NMAS6N] §5. A policy value alone does not establish a current reader or enforcement path.'],
              ['See recorded facts', '`oc.sh frozen "[ap:PROG]"` uses frozen_report: Room program metadata and NEXUS freeze status, with no write-journal read or work-day calculation.'],
              ['Current source', '`scripts/oc_freeze.py` frozen_report; `scripts/oc_archive_daily.py` _plan_and_cut_open_program; `scripts/oc_archive_cut.py` apply_cut. Release-grace selection is likewise unresolved.'],
            ],
          },
          {
            id: 'ab-y-release', cat: 'ab-yours', name: 'A release, a seal, or waiting', toc: 'Release, seal or wait', cmd: 'oc.sh release "[ap:PROG]" --reason-file F',
            in: 'For a program that is not running, waiting, releasing frozen pages and sealing the program are different choices. A release is a daemon record, not a move or an automatic seal; read the actual frozen state and program lifecycle.',
            lives: 'A [[release]] records your word for one program; the record is not an archive move, a seal or proof of a completed wait. The two-day grace is policy intent. Current explicit cut and daily selection do not enforce it; grace selection remains unresolved.',
            back: '**You**, or the Manager on your standing word. Never a sweep, a timer or a Conductor.',
            brief: [
              {title: 'A release', lines: [
                'The CLI records the actual release word through NEXUS. The current App server release branch sends only program_handle, while node.freeze.release requires program, by and reason. That App route is unresolved, not a verified release or Undo receipt; menu presentation does not establish successful delivery.',
                '- The intended release policy covers material frozen before the release, after its grace; current cut and daily selection do not enforce that eligibility.',
                '- Work-based automatic cancellation is policy intent, not established by the current selector or a stored release timestamp.',
                '- `--revoke` undoes it for whatever has not moved.',
                '- The rest of the program stays in Workflowy, and can resume.',
              ]},
              {title: 'A seal', lines: [
                'A starred program also has **✓ Keep** in its **⋯** menu in Programs and Running, or in the selection bar\'s **Actions ▾**; **Remove Keep** undoes that same card mark without removing its star. The daily archive reads active Room keep marks before choosing a sealed program to archive. Keep is not a Workflowy pin, a star or a seal.',
                'Your word that the program is over is recorded as lifecycle. Conversation capture and purge have their own F2 owners and actual session facts, not a seal-triggered one-week clock. Whole-program Workflowy archiving separately checks sealed retention, Keep and open sessions. {{ab-sessions/ab-s-trim|Trimming}}',
                'And a seal is not a to-do list. It archives the record; it does not do what the program\'s card still asks of you under *Owed*.',
              ]},
              {title: 'A pause', lines: [
                'The App pause/unpause route calls programs.set_pause. That owner writes display-only paused_until, pause_why and pause_ref fields, with program-row existence as its state precondition. Clearing a pause does not launch work.',
                '- A display-only pause is not an archive hold. Carry selects Room open programs and program Keep marks, not the pause fields.',
                '- Automatic clearing on new work, UI grouping/disablement and lifecycle admission are separate features; this setter alone does not prove them. Their unverified behavior remains unresolved.',
                '- From a terminal, on your word: `oc.sh pause "[ap:PROG]" --until T` with the actual expiry, or `oc.sh pause "[ap:PROG]" --forever`. `oc.sh pause "[ap:PROG]" --clear` lifts it; `oc.sh pause "[ap:PROG]" --status` reads it. Put a longer reason in `--why-file F`; `--ref "[ap:WORD]"` can name the actual record of your word.',
              ]},
              {title: 'Waiting', lines: [
                'Nothing happens and nothing is lost. The program stays as large as it is.',
              ]},
              {title: 'No release by the calendar', lines: [
                'An idle-release policy value is not an automatic age-based release owner. Current explicit cut and daily selection do not apply that policy or print a computed eligibility decision from it. Idle time is not evidence.',
              ]},
            ],
            fields: [
              ['The grace', 'The intended policy is two calendar days after release for material frozen before it, ending on real work. A stored release or UI action does not prove that selection or cancellation was enforced.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §5.5 is the policy. scripts/oc_freeze.py delegates the release record to NEXUS; scripts/oc_archive_cut.py and scripts/oc_archive_daily.py own their distinct current selections.'],
            ],
          },
          {group: 'Stage 1 · The cut', cat: 'ab-archive'},
          {
            id: 'ab-y-cut', cat: 'ab-archive', name: 'The cut', cmd: 'oc.sh archive_cut "[ap:PROG]" --pages PAGE --target DOCK',
            in: 'An explicit caller-named set of frozen pages moves into the actual selected earlier-record Dock. Moving those pages does not move the program root.',
            lives: 'Supply the program, every actual page handle, and exactly one destination choice: an existing `--target DOCK`, or `--create-target --parent PARENT`. Default is a preview; `--apply` performs the moves after validation. A move preserves handles.',
            back: '**The program holder or primary holder** chooses the pages and destination; **code** validates the actual request.',
            run: [
              'oc.sh archive_cut "[ap:PROG]" --pages PAGE --target DOCK',
              'oc.sh archive_cut "[ap:PROG]" --pages PAGE --create-target --parent PARENT',
            ],
            brief: [
              {title: 'What may move', lines: [
                'Each named page must be a registered frozen root without pins, register mismatch or an enclosing frozen root; `freeze.verify` must confirm it unchanged. The pages must not overlap one another, contain the destination, or name the program root.',
                'The writer freezes finished work at the act that accepts it. The explicit cut does not discover completion from a title, accept a piece of work or freeze it for you.',
              ]},
              {title: 'Selection is explicit', lines: [
                'A work-day or release policy is not an automatic selection made by this CLI. Choose the actual pages under the governing instruction; a bare program handle is not a complete cut request. Missing selection facts remain unresolved, not guessed.',
              ]},
              {title: 'Which way it goes', lines: [
                '**The selected frozen material moves out; the live root stays.** The separate `--move-root-to DOCK` mode explicitly moves the program root and can run without a page selection. Carrying live work from an old Manager Session uses {{ab-workflowy/ab-y-carry|carry_forward}} instead.',
              ]},
              {title: 'Before any move', lines: [
                'Code attests the caller, reads the Room program and ledger, resolves all page and destination ancestry, and checks the daemon freeze facts before creating a Dock or moving anything. A retry with an existing target recognizes pages already directly under that target.',
              ]},
            ],
            fields: [
              ['Nothing has left yet', 'After the cut everything is still in Workflowy, and still readable. The moved pages stay frozen, so writes to them are refused as before. The cut only moves pages within Workflowy: the export and the delete are later stages.'],
              ['Complete inputs', 'PAGE and DOCK are placeholders for actual handles; `--pages` can name several pages, and `--handles` is its alias. Creation requires the actual parent, with optional `--name TITLE`. Add `--apply` only for the chosen act.'],
              ['A preview is not a write-free read', 'It performs no page move or creation, but freeze verification can mark changed material contested. `oc.sh frozen "[ap:PROG]"` is the pure Room plus NEXUS listing.'],
              ['Offline placement attestation', '`--attest-snapshot FILE --attest-dock DOCK` reads a retained pre-cut inventory to build a placement event; `--attest-apply` appends it. This is not an offline cut planner or proof of current freeze eligibility.'],
              ['Target and export', '`oc.sh archive_cut target "[ap:PROG]" DOCK` records the verified earlier-record target. `oc.sh archive_cut export DOCK` previews protected export and deletion; `--apply` performs that separate act.'],
              ['Where it is written', '`scripts/oc_archive_cut.py`: `apply_cut`, `set_cut_target`, `export_cut_dock`, `run_attestation` and the explicit CLI parsers.'],
            ],
          },
          {
            id: 'ab-y-finished', cat: 'ab-archive', name: 'Finished, or still live: how it is told', toc: 'Finished, or still live',
            in: 'The owner identifies accepted work and freezes it at the act that records acceptance. A cut does not decide that a page is finished.',
            lives: 'Use the current freeze, pin and unfreeze owners with the actual evidence and reason. Untouched time, a title or a Result-shaped heading is not a new acceptance act.',
            back: '**The writer or accepting owner**, at the act; **NEXUS** owns the freeze register and fingerprints.',
            brief: [
              {title: 'Freeze the actual accepted scope', lines: [
                '`oc.sh freeze "[ap:PAGE]" --basis CODE --basis-ref "[ap:EVIDENCE]"` names the page, the actual basis code and the record supporting it. The CLI attests the caller and delegates to NEXUS; it does not scan prose for a substitute acceptance decision.',
              ]},
              {title: 'Work that continues', lines: [
                'A page that will still be written is pinned. If your own frozen page needs continuing work, unfreeze it with the actual reason first. Otherwise leave accepted history closed and write a new page that cites it.',
              ]},
              {title: 'When the facts cannot be read', lines: [
                'An unreadable register, a pin, mismatch or failed fingerprint verification is reported by its current owner. Do not treat missing facts as permission to move or delete the material.',
              ]},
            ],
            fields: [
              ['Whole subtrees', 'A frozen page leaves with everything beneath it, and never without its frozen root.'],
              ['Read the register', '`oc.sh frozen "[ap:PROG]"` reads Room and node.freeze.status. The listing is not an acceptance writer or a missing-page completion scanner.'],
              ['Where it is written', '`scripts/oc_freeze.py` delegates freeze-family acts to NEXUS. The daemon owns node.freeze.status and node.freeze.verify; the explicit cut checks those recorded facts.'],
            ],
          },
          {group: 'Stage 2 · The export', cat: 'ab-archive'},
          {
            id: 'ab-y-export', cat: 'ab-archive', name: 'The export',
            in: 'The earlier-record Dock is written to one new file on E:, and the file is checked.',
            lives: '`export_cut_dock` writes the actual Dock through node.export, checks its verified reply, node identity, byte size and node_count against the decoded file, and installs a new archive. An existing file is not overwritten: collisions use -retry-N.',
            back: '**The role:primary explicit export act**, or **the attested daily job** after its cut, checks the actual Dock.',
            fields: [
              ['Still in Workflowy', 'After the export the pieces are in both places.'],
              ['If the check fails', 'No archive deletion follows an unverified export. Temporary pre-delete output is cleaned by its owner; after a deletion attempt, a verified export kept on refusal or a lost reply remains recovery evidence. Inspect the actual receipt rather than assuming a retry succeeded.'],
              ['Where it is written', '`scripts/oc_archive_cut.py` export_cut_dock; `scripts/oc_archive_daily.py` _plan_and_cut_open_program. The explicit preview is `oc.sh archive_cut export DOCK`; the chosen act adds --apply.'],
            ],
          },
          {group: 'Stage 3 · The delete', cat: 'ab-archive'},
          {
            id: 'ab-y-delete', cat: 'ab-archive', name: 'The delete',
            in: 'Only now do the pieces leave Workflowy, and the document gets smaller.',
            lives: 'The verified file and its node_count are checked, then a witness cache refresh precedes archive_delete. That owner checks current freeze/register/pin facts and supplies the verified export to NEXUS. A failed or uncertain deletion is not a success; the verified export is kept and the actual outcome is reported.',
            back: '**The protected archive_delete owner**, called by the explicit export or attested daily job.',
            fields: [
              ['What you can still do', 'Open any archived [[Anchor Point|handle]]: it reads from the file, under a ⚠️ ARCHIVED banner. Search and render with the archives included. You cannot edit it.'],
              ['No reference breaks', 'A move keeps every handle, and an archived handle still opens. So nothing that cites those pages goes dead.'],
              ['If a frozen page changed', 'A *changed* or unknown answer deletes nothing, and a daemon that does not know the check yet deletes nothing either.'],
              ['Where it is written', '`scripts/oc_archive_cut.py` export_cut_dock; `scripts/oc_freeze.py` check_frozen and archive_delete. No archive action is authorized merely by reading this guide.'],
            ],
          },
          {group: 'All three, once a day', cat: 'ab-clock'},
          {note: '**Is it on?** `oc.sh archive_daily --status` prints systemd\'s own facts for the timer and service. An enabled timer, a successful service and a committed archive receipt are different observations; none is inferred from another. {{ab-workflowy/ab-y-on|Installation and status}}'},
          {code: [
            '# oc-archive-daily.service runs archive_daily --apply as its attested job',
            '1 · cut      eligible registered frozen roots of open programs, with actual Room session holds',
            '2 · archive  due sealed programs, using their declared kind retention and keep marks',
            '3 · clean    registered development artifacts for archived sealed programs',
            '4 · report   one Mail receipt to role:inbox, recording facts rather than judging them',
            '5 · retain   a bounded number of daily report files',
          ]},
          {
            id: 'ab-y-daily', cat: 'ab-clock', name: 'The daily archive', cmd: 'oc.sh archive_daily',
            in: 'The preview is a caller command. Applying the daily pipeline belongs to the attested job:oc-archive-daily, launched by its systemd service.',
            lives: 'In order: open-program frozen-root cuts and protected export; due sealed archives; registered dev_artifacts cleanup; one Mail receipt to role:inbox; report retention. It does not freeze pages or seal programs.',
            back: '**The attested service** applies; **the caller** can preview or read systemd status.',
            run: [
              'oc.sh archive_daily',
              'oc.sh archive_daily --status',
            ],
            brief: [
              {title: 'Open programs', lines: [
                'The job selects registered frozen roots and holds anything overlapping an actual Room.open_sessions socket. Every unclosed session holds, including an OpenCode process whose state is not known. The recorded earlier-record target is verified live; unreadable target facts hold the cut rather than selecting another destination by guess.',
              ]},
              {title: 'Sealed programs', lines: [
                'Room lifecycle must already be sealed. The job reads sealed_at and archive_sealed_after_days[kind] from config/archive.toml, checks active keep marks and open sessions, then delegates the protected export and deletion. Missing kind or retention is a reported hold, not a default.',
              ]},
              {title: 'Who may apply', lines: [
                'The --apply path attests the actual job:oc-archive-daily identity through the operating system. A caller does not become that job by copying its command or supplying a label. A manual explicit cut-Dock export uses the separately attested archive_cut export act.',
              ]},
            ],
            fields: [
              ['Each receipt says', 'The actual cut, sealed archive, cleanup and Mail outcomes, with holds or failures. A receipt is not a ruling or an activation claim.'],
              ['Without --apply', 'A preview, not a pure status read: no page moves or deletion, but freeze verification can record a contest, and the run writes its own report.'],
              ['Status', 'oc.sh archive_daily --status prints systemd facts only. It does not read the latest report and infer that every archive act succeeded.'],
              ['Its records', 'Daily report files and the cuts.jsonl receipt ledger; confirmed sealed deletion also records the typed program archive.'],
              ['Where it is written', '[ap:8Z49BK], *Archiving a live program*; the Engine Room map [ap:K8FSEV], its 📦 ARCHIVING entry. Code: `scripts/oc_archive_daily.py` (`run_daily`, `systemd_status`, `format_receipt_body`); its timer is `scripts/systemd/oc-archive-daily.{timer,service}`.'],
            ],
          },
          {
            id: 'ab-y-on', cat: 'ab-yours', name: 'The switch, and whether it is on', toc: 'The switch', cmd: 'oc.sh history install-capture',
            in: 'Installation, enabling a timer, starting a service and proving its acts succeeded are distinct. Changing the installed schedule remains an authorized operator act.',
            lives: 'oc.sh history install-capture installs the combined History capture, daily archive and census units. It is not an archive-only switch; read the installer\'s actual effects before choosing that act.',
            back: '**The authorized operator** installs; **systemd** owns the service and timer facts.',
            brief: [
              {title: 'Read the actual unit state', lines: [
                'oc.sh archive_daily --status prints systemd properties for oc-archive-daily.timer and oc-archive-daily.service: identity, active/substate, result and trigger times where recorded. A scheduled time is not proof of an archive result or a delivered receipt.',
              ]},
              {title: 'Read the actual schedule and policy', lines: [
                'The timer file owns its OnCalendar value; config/archive.toml owns sealed-kind retention. A status hint is not authority to enable units, seal a program or change a retention value.',
              ]},
              {title: 'The job identity', lines: [
                'The service supplies the operating-system attestation for the daily apply path. The preview remains separate; an ordinary caller is not instructed to invoke a job-owned apply command directly.',
              ]},
              {title: 'Switching it off again', lines: [
                '`sudo systemctl disable --now oc-archive-daily.timer`. The script has no command of its own for that.',
              ]},
            ],
            fields: [
              ['Is it on?', 'oc.sh archive_daily --status. Report only the returned systemd facts; missing observations stay not known.'],
              ['Where it is written', 'scripts/history_capture_units.py installs the combined units; scripts/oc_archive_daily.py reads status and owns the attested pipeline; scripts/systemd/oc-archive-daily.{timer,service} declares its schedule and execution.'],
            ],
          },
          {
            id: 'ab-y-sealed', cat: 'ab-archive', name: 'A sealed program, whole', toc: 'A sealed program',
            in: 'A program already recorded sealed can be exported and removed as one root. Sealing and archive retention are separate acts.',
            lives: 'The daily job reads sealed_at and the program kind\'s retention from config/archive.toml; it does not turn a done quick card into a seal. The explicit manual owner is oc.sh archive_sealed, with preview by default and --apply for the authorized act.',
            back: '**You or the authorized owner** seals. **The daily job or explicit archive owner** checks the actual archive request.',
            brief: [
              {title: 'What the archive checks', lines: [
                'Room lifecycle must be sealed, active Room keep marks must be absent, and Room.open_sessions must have no unclosed session, including one whose process is not known. The daily job additionally checks the declared retention interval after sealed_at; that interval is not an automatic-sealing age.',
              ]},
              {title: 'Checked twice', lines: [
                'The export is compared with the program as it was read before, and again after the cache is refreshed. If anything changed in between, nothing is deleted, and the next run tries again.',
              ]},
            ],
            fields: [
              ['Then its conversations', 'F2 session close, plan delivery and per-engine checks govern purge, not elapsed time after the seal: {{ab-sessions/ab-s-trim|Trimming}}.'],
              ['Explicit manual form', 'oc.sh archive_sealed "[ap:PROG]" previews one actual sealed root; --apply executes its protected export and deletion as the primary holder. This is not a batch seal operation.'],
              ['A seal is not a to-do list', 'It archives the record. It does not do what the program\'s card still asks of you: {{ab-workflowy/ab-y-release|A release, a seal, or waiting}}.'],
              ['Where it is written', 'scripts/oc_archive_sealed.py: export_sealed_root and record_sealed_receipt. scripts/oc_archive_daily.py reads the kind retention from config/archive.toml.'],
            ],
          },
          {mark: 'Not yet', note: '**An archived program cannot be resumed.** Its record is read-only, and bringing a program\'s record back into Workflowy under its original handles is designed, not built. Archived material can be copied back as new nodes with new handles: that lifts knowledge out, it does not carry a program on. So seal a program when it is truly over.'},
          {code: [
            '# oc.sh archive_schedule --status   (as read on 2026-11-26, with the timer off; shortened)',
            'Archive: ⚠️ the archive timer is disabled: oc.sh archive_schedule --install; the 2026-11-25 19:00 UTC slot did not run … · held 43.9 MiB in 8 programs …',
            '  ⚠️  the archive timer is disabled: oc.sh archive_schedule --install',
            '  held since 2026-11-24 · 1.4 MiB · [ap:RJWKG8] 🔁 PROGRAM · … · no keep list recorded (keep_writable absent or null)',
            '# historical output only: the removed command in this sample is not a current switch or repair',
            '# the last line is kept from the run of 2026-11-24, in the old cut\'s words: nothing to fix',
            '# historical alternative from the same old formatter, not current status output:   Archive: ✅ daily timer on, the newest due slot ran',
          ]},
          {group: 'Old Manager Sessions', cat: 'ab-archive'},
          {
            id: 'ab-y-carry', cat: 'ab-archive', name: 'Old Manager Sessions', cmd: 'oc.sh carry_forward --from BLOCK --to DOCK',
            in: 'A block of old Manager Sessions is archived in one go. What is still live moves forward first, and the rest goes to one file.',
            lives: 'Room open programs and program keep marks select automatic carry candidates; actual --handles add explicit pages. Maximal roots move with handles unchanged into an acknowledged carry container. The remainder must have only sealed and unkept programs before protected verified-export deletion. A done card alone is not sealed lifecycle.',
            back: '**The attested role:primary holder**, using actual source, destination and selections; no timer is implied.',
            runLabel: 'Preview one block · retries name the acknowledged container and actual carry set',
            run: [
              'oc.sh carry_forward --from BLOCK --to DOCK',
              'oc.sh carry_forward --from BLOCK --container DOCK --handles PAGE',
              'oc.sh carry_forward --from BLOCK --container DOCK --handles-none',
            ],
            brief: [
              {title: 'The check: can this block go?', lines: [
                'Without --apply, read the Room inventory, maximal carry roots, subsumed handles and retry hint. This is not a pure status read: it refreshes the cache, validates topology and freeze locks and writes its own receipt. No carry move or archive deletion occurs in that preview.',
              ]},
              {title: 'What moves forward', lines: [
                '- Programs recorded open in Room and programs named by active program keep marks.',
                '- Additional actual pages supplied with --handles; duplicate or overlapping explicit handles are refused before any move.',
                '- Candidates collapse to maximal roots, so a carried ancestor includes its descendants. Extra pages are not inferred from prose, an agenda or an authored outside-page list.',
              ]},
              {title: 'What is archived', lines: [
                'The verified remainder of the one source block. Every remaining Room program must already be sealed and unkept; unknown or open lifecycle is not inferred finished from a card or note.',
              ]},
              {title: 'What the plan rests on', lines: [
                'Room program lifecycle and active program keep marks, actual Workflowy ancestry, explicit handles and NEXUS freeze locks. Missing required facts remain reported problems, not a model judgment or inferred completion.',
                'This is not the old note-based planner. The caller still chooses the actual block, destination and explicit extra pages; the command does not discover every outside dependency from instructions or conversation history.',
              ]},
              {title: 'Why there is no range form', lines: [
                'A block is one source subtree. Use exactly one destination: --to creates a carry container when needed; --container names the existing container for a retry. No session-number range or prior-plan token is a current argument.',
              ]},
            ],
            fields: [
              ['This is the one that carries forward', 'Here, and only here, the live work moves, and the finished work stays behind to be archived.'],
              ['Complete retry identity', 'A --container retry requires the actual --handles selection or explicit --handles-none. A positively archived source is accepted only on that verified retry path; missing source is not proof that it was archived. Add --apply only for the actual authorized act.'],
              ['A frozen page inside', 'The block is deleted only after the daemon\'s `freeze.verify` answers equal for it, naming its verified file. A daemon that does not know that check deletes nothing: the file is kept, and the run stops with that reason.'],
              ['Before effects', 'The source, destination, selected ancestry and freeze locks are checked before container creation or moves. Moves are sequential and stop on an unconfirmed result. The current path has no calendar blackout or old stored-plan age check.'],
              ['Where it is written', '`scripts/oc_carry_forward.py` carry, move_forward, archive_block and main; `scripts/oc_freeze.py` archive_delete. Receipts retain the actual selection and outcome.'],
            ],
          },
          {group: 'How many files', sub: 'today, and the plan', cat: 'ab-tell'},
          {text: [
            'One file for each archived piece, each sealed program and each block of old sessions: a few new files a day, 207 of them on 2026-11-24. That is not a problem. Measured that day, each read costs about 2 milliseconds more with 178 files, and about 9 with 1,000. What grows the Workflowy daemon\'s memory is the total amount archived, not the number of files. The measurement is [ap:X6ZCP8].',
          ]},
          {mark: 'Not yet', note: '**Monthly merging is planned, not built.** A closed month\'s files are to be merged into one verified file, so that the count stays in the hundreds: about a hundred files a year, by the design. It belongs to unified archiving [ap:ZN65YR], which is halted and waiting for its restart; the to-do is [ap:BBUMVS]. Until then, every piece keeps its own file.'},
          {mark: 'Today', note: '**The daily run is interim.** Unified archiving [ap:ZN65YR] is meant to replace it with its own daily run and one file a month, so the commands on this page may change. It carries today\'s files forward: nothing archived now is lost. *Ends when* unified archiving lands.'},
        ],
      },
      {
        id: 'ab-pages',
        aside: true,
        title: 'Pages, commands and code',
        sub: 'where each rule and number lives',
        items: [
          {group: 'Pages', cat: 'ab-tell'},
          {list: [
            ['🛡️ THE SAFETY NET [ap:SDSOWU]', 'The backups, the delete guard and the tripwire on one page: how they fit, and what to do after a trip or a loss.'],
            ['The backup plan [ap:UT4IK9]', 'Why each choice was made; the developer\'s own external setup as read on 2026-11-23 (§2, §4.3); a whole lost home (§6.2).'],
            ['Your ruling for a real trip [ap:9P73OJ] · your ruling on archive failures [ap:G5MLJR]', 'What the Manager may do on your behalf, in your words.'],
            ['📦 ARCHIVING, the whole picture [ap:8AWIWO]', 'Conversations and Workflowy together: what you can do, how the seal ties them, scale at a year.'],
            ['MasterSpec · Safe Workflowy archiving [ap:NMAS6N]', 'The frozen state as specified: the two marks, the journal and work days, releases, the cut, and what is checked before the daily archive is switched on (§11).'],
            ['HOW THE MANAGER APP KEEPS ITS HISTORY [ap:BZ38US]', 'The three copies of a conversation, trimming, restoring one, why everything lines up by id.'],
            ['THE MANAGER LIBRARY [ap:83WM6D]', 'Its folders, its settings, a move to another machine.'],
            ['Archiving a live program [ap:6DVSJP]', 'The cut, for you: what moves, what stays, and why.'],
            ['MANAGING PROGRAMS FROM HERE [ap:8Z49BK], *Archiving a live program*', 'The Manager\'s own procedure for a cut, the daily run and its notices.'],
            ['The setup checklist [ap:MESGYS]', 'A brand-new machine, row by row: 14, 14b and 14c are the timers, the backup and the tripwire.'],
            ['Unified archiving [ap:ZN65YR] · its to-do [ap:BBUMVS] · the measurement [ap:X6ZCP8]', 'The long term: one file a month. Halted, waiting for its restart.'],
            ['In the repository', '`docs/backup.md`, `docs/tripwire.md`, `docs/delete-guard.md`, `docs/session-history.md` and `docs/usage-db.md`.'],
          ]},
          {group: 'Commands', sub: 'each through oc.sh', cat: 'ab-clock'},
          {table: {
            columns: ['Command', 'What it does', 'Does it change anything?'],
            rows: [
              ['`oc.sh backup status`', 'The backup on one screen: every group\'s age, the Library set, the last verify.', 'No'],
              ['`oc.sh backup verify`', 'Reads every kind of copy back. About 7 minutes.', 'No'],
              ['`oc.sh backup restore GROUP --from SNAPSHOT --to FOLDER`', 'Brings one group back from one snapshot.', 'It writes a new side folder. `--in-place` replaces a stopped database.'],
              ['`oc.sh backup ack`', 'Clears a latched shrink alarm, after you have checked the sources.', 'Yes: thinning resumes'],
              ['`oc.sh tripwire status`', 'Both watchers, every sentinel, the mode, any trip.', 'No'],
              ['`oc.sh tripwire resume` · `mode` · `place` · `drill`', 'Continue after a trip; switch it off, to watching or live; put sentinels back; prove the path on test files.', 'Yes, except `drill`, which touches nothing real'],
              ['`oc.sh delete_guard status`', 'The switch, and the last day\'s refusals and verdicts.', 'No'],
              ['`oc.sh delete_guard mode off|shadow|enforce`', 'Sets the switch, for both backends at once.', 'Yes'],
              ['`oc.sh history status`', 'History\'s size, its last 15-minute copy and its last sweep.', 'No'],
              ['`oc.sh uncaptured --backend all`', 'The conversations History does not hold yet.', 'No'],
              ['`oc.sh history restore KEY`', 'Makes one trimmed conversation live again.', 'Yes'],
              ['`oc.sh archive_daily --status`', 'Print systemd facts for the timer and service, not an inferred successful archive result.', 'No'],
              ['`oc.sh history install-capture`', 'Install the combined History capture, daily archive and census units.', 'Yes: a combined installation, on the operator\'s actual authority'],
              ['`oc.sh archive_daily`', 'Preview open-program cuts, due sealed archives and cleanup.', 'Writes a report and can record freeze contests; --apply belongs to the attested daily job'],
              ['`oc.sh archive_cut "[ap:PROG]" --pages PAGE --target DOCK`', 'Preview the actual named pages and destination. Creation instead uses --create-target --parent PARENT.', 'Freeze verification can record contests; --apply performs the explicit moves'],
              ['`oc.sh frozen "[ap:PROG]"`', 'Read Room program facts and the NEXUS freeze register.', 'No acceptance or mark write'],
              ['`oc.sh freeze "[ap:PAGE]" --basis CODE [--basis-ref AP]`', 'Freeze the actual accepted scope with its basis. Unfreeze, pin and unpin take handles and --reason-file F.', 'Yes: the mark and the daemon record'],
              ['`oc.sh release "[ap:PROG]" --reason-file F [--revoke]`', 'Record or revoke the actual release word through the attested caller.', 'Yes: a daemon release record, not a move'],
              ['`oc.sh records_check "[ap:PROG]"`', 'Every record of a program that does not parse, with its exact repair.', 'No'],
              ['`oc.sh carry_forward --from BLOCK --to DOCK`', 'Preview the actual Room inventory, maximal roots and retry identity for one source block.', 'Refreshes the cache, validates freeze locks and writes a receipt; --apply performs moves and protected archive deletion'],
            ],
          }},
          {group: 'Where each number lives', sub: 'this Help names the owner; it is never the owner', cat: 'ab-tell'},
          {table: {
            columns: ['The number or setting', 'Its owner'],
            rows: [
              ['Every schedule in WSL', 'The unit files: `scripts/systemd/` for the system timers; `scripts/oc_usage_db.py` writes the three usage timers.'],
              ['The Workflowy archive\'s hour, 19:00 UTC', '`scripts/systemd/oc-archive-daily.timer` (its `OnCalendar` line).'],
              ['The two Windows tasks: hourly at :07; at sign-in', '`scripts/windows/wsl_backup_watchdog.ps1` and `scripts/windows/oc_tripwire_watch.ps1`.'],
              ['What each backup group copies; the ladder; when `status` turns red; the shrink alarm\'s 30 %; the Library\'s rotation', '`config/backup.json`.'],
              ['The pause from 08:45 to 09:15', '`SYNCBACK_WINDOW` in `scripts/oc_backup.py`.'],
              ['The sentinels, and the tripwire\'s mode', '`/etc/oc-tripwire/sentinels.toml` on this machine. For a new install: `PROPOSED_FOLDERS` and `PROPOSED_WINDOWS_FOLDERS` in `scripts/oc_tripwire.py`.'],
              ['How fast the tripwire fires', '`docs/tripwire.md`, and each drill\'s own report.'],
              ['The reviewer\'s 15 minutes, its 24 hours and its model; the guard\'s default, `enforce`', '`config/delete-guard.json`.'],
              ['Conversation purge eligibility', 'Room.trim_facts and F2 history_trim predicates, plan notices and per-engine execution checks; not a removed seal-age or enable setting.'],
              ['History\'s copy turning stale at 45 minutes', '`CAPTURE_STALE_MINUTES` in `scripts/oc_history.py`.'],
              ['Sealed-program retention after sealed_at', '`archive_sealed_after_days` by kind in `config/archive.toml`, read at the daily act; no automatic seal is implied.'],
              ['The two work days and their time zone; a release\'s two-day grace', '`window_work_days`, `day_zone` and `release_grace_days` in `config/session-history.json`.'],
              ['The names of the two marks, `#frozen` and `#pinned`', '`freeze_tag` and `pin_tag`, settings of the Workflowy daemon.'],
              ['Daily archive reports kept: 30', '`DEFAULT_DAILY_REPORTS_KEEP` in `scripts/oc_archive_daily.py`.'],
              ['The App box\'s five-minute display grace; the watchdog\'s 45', 'the stateless native onset timestamps and `GRACE_MS` in `static/backup-warning.js`; `scripts/windows/wsl_backup_watchdog.ps1`.'],
              ['The inbox\'s batch', 'The 📥 Inbox tab: {{ib-batch|The batch}}.'],
              ['The number of archive files, and what each read costs', 'The measurement [ap:X6ZCP8]; the to-do [ap:BBUMVS].'],
            ],
          }},
          {group: 'Code', cat: 'ab-clock'},
          {list: [
            ['`scripts/oc_backup.py` · `config/backup.json`', 'The backup: its groups, `plan_thinning`, `guarded_delete`, `shrink_alarms`, `run_library` and `_move_in` (the Library set), `verify_backup`, `restore_in_place`, `status_report`.'],
            ['`scripts/systemd/` · `scripts/windows/` · `scripts/sudoers/`', 'The unit files as shipped; the backup\'s watchdog and the tripwire\'s E: watcher; the one narrow sudo rule that group I needs.'],
            ['`scripts/oc_tripwire.py` · `scripts/windows/oc_tripwire_watch.ps1`', 'The tripwire: `Watcher.run` and `Watcher.trip`, `plan_freeze`, `pause_timers`, `interrupt_turns`, `compose_messages`; the drill is `scripts/oc_tripwire_drill.py`.'],
            ['`scripts/claude_headless/delete_guard.py` · `delete_guard_shell.py` · `scripts/backup/decisions.py`', 'The shared guard, shell reader and recorded approval owner. `plugins/delete-guard.ts` is its OpenCode side; `scripts/oc_delete_guard.py` is the bridge and CLI.'],
            ['`scripts/oc_history.py` · `config/session-history.json`', 'History: `capture` (the 15-minute copy), `sweep` (the daily run), `trim_plan`, `write_originals` and `prune` (trimming), `export_archive` (the monthly image).'],
            ['`scripts/oc_uncaptured.py` · `scripts/oc_usage_db.py`', 'What History lacks; the usage database, its timers and its own copy.'],
            ['`scripts/oc_archive_daily.py`', 'The daily archive: `run_daily`, `format_receipt_body`, `systemd_status`, `write_daily_report` and `prune_daily_reports`; its timer (`scripts/systemd/oc-archive-daily.{timer,service}`) and its Mail receipt.'],
            ['`scripts/oc_archive_cut.py` · `scripts/oc_archive_sealed.py`', 'Explicit apply_cut, set_cut_target, export_cut_dock and placement attestation; sealed export_sealed_root and record_sealed_receipt.'],
            ['`scripts/oc_freeze.py`', 'Attested freeze-family acts, frozen_report and the verified-export archive_delete owner. Writers freeze accepted work at the act.'],
            ['`scripts/oc_carry_forward.py` · `scripts/oc_records_check.py`', 'Old Manager Sessions; and every record of a program that does not parse.'],
            ['`transcription-pane/static/backup-warning.js`', 'The App\'s amber 💾 box.'],
          ]},
        ],
      },
    ],
  }, {
    id: 'glossary',
    title: 'Glossary',
    intro: 'Every internal word the entries use. A dotted underline anywhere in Help is one of these: point at it, or tap it.',
    glossary: [
      {title: 'Editing in the Manager App', terms: [
        {term: 'After ---', text: 'Type `---` or three dots (`...`, or `…` if your iPhone converts them) on a line by themselves. Refine cleans only the text after the last such line outside code fences. A selection takes priority; without either, Refine cleans the whole box. The same rule applies when you choose After ---, then Send or Save.'},
        {term: 'Refine thinking warning', text: 'Orange glow means xhigh; a thick red glow means max. High and below look the same as before. The warning is on the button before you click. The note writer and Read Aloud use their own thinking settings; Refine & Blocks shows the higher of its two levels. Nothing is blocked.'},
      ]},
      {title: 'Where answers live', terms: [
        {term: 'Anchor Point', also: ['AP', 'Anchor Points', 'handle'], text: 'A Workflowy node with a handle you can cite, `[ap:XXXXXX]`. Results are written into Anchor Points, so a result is found again by its handle. Often written AP.'},
        {term: 'Session Dock', text: 'A Manager Session\'s own place in Workflowy, `Manager-Session-NNN`. Everything that Manager conversation makes lands there: sockets, fork Results, Q&As.'},
        {term: 'Socket', text: 'The Anchor Point made for one run of one worker. Its note is the worker\'s prompt, and the worker writes its `## Result` into the same note.'},
        {term: '`## Result`', also: ['Result', '## PARTIAL', 'PARTIAL'], text: 'The heading under which a worker writes its finished answer into its socket. `## PARTIAL` is the same for interrupted work: what landed, and what remains.'},
        {term: '🍴 Result', text: 'The Anchor Point in the session Dock where a fork saves its report: what it did, any programs it engaged or launched, and its For the human link.'},
        {term: '💬 Q&A', also: ['Q&A'], text: 'The Anchor Point `oc.sh ask` creates for one question and its answer, word for word.'},
        {term: 'Human account', also: ['human accounts', '🗣️ For the human'], text: 'A short plain-words page a worker or a Conductor writes for you beside its technical result, titled `🗣️ For the human` and tagged `prog-human`.'},
        {term: 'Navigator account', also: ['Navigator', 'Navigator accounts'], text: 'In a full program, the human account written by its Navigator: the role that reads the technical record and says what it amounts to.'},
      ]},
      {title: 'Agents and conversations', terms: [
        {term: 'Manager', text: 'The agent you talk to. One Manager conversation is one Manager Session, with its own session Dock.'},
        {term: 'Session', also: ['cc-', 'ses_'], text: 'One agent conversation. Its engine is the Room-recorded `engine` field: Claude Code (your Max logins) or OpenCode (every other model). Its id is given by the engine (`cc-…`, `agy-…` or `ses_…`), and the prefix does not decide the engine.'},
        {term: 'Top-level session', text: 'A session a script starts, with its own id, context and history. It can outlive whoever started it, and it sends no notice when it stops. A subagent is the opposite: it runs inside its parent\'s conversation.'},
        {term: 'Seat', text: 'Any top-level worker session a script starts for a job: a quick worker, a program worker, a helper. In the seat allocator, a seat is what fills a role: a model at a thinking level, written by its agent name (`sol61-xhigh`) or as `model@level` (`gpt-6.1-sol@xhigh`).'},
        {term: 'Lead seat', text: 'A program worker that may run helpers of its own.'},
        {term: 'Helper', also: ['helpers'], text: 'A quick worker started by another worker for one piece of legwork. Its lead collects its result. A helper never starts helpers.'},
        {term: 'Agent name', text: 'The name of a registered agent, which fixes a model and a thinking level: `quick-opus55-xhigh` is a quick worker on Claude Opus 5.5 at xhigh.'},
        {term: 'Turn', also: ['round'], text: 'Everything an agent does between one incoming message and going quiet: its replies and its tool calls. The boom and the App call a turn a round.'},
        {term: 'Reply', also: ['final message', 'assistant message'], text: 'One piece of text an agent writes during a turn. There can be several, split around tool calls. The final message is the last one.'},
        {term: 'Busy', also: ['idle'], text: 'Busy: the agent is in a turn. Idle: it has stopped and waits for input. In between: its turn has ended, but background tasks of its own still run (a Conductor waiting on its worker). `ask` treats that as free; a wait on it rings only once those tasks end too.'},
        {term: 'Trimmed', also: ['trimming'], text: 'An old conversation is trimmed: archived to History, and its live copy removed. It can still be read, but not asked or sent a follow-up.'},
      ]},
      {title: 'Jobs and programs', terms: [
        {term: 'Job', text: 'Work you hand to an agent: you ask it to do something, not to tell you about something. Nearly always a [[fork]] takes it, whatever you call it; otherwise it is a worker the Manager writes a prompt for (a quick worker), or a program (a quick program or a full program), which a fork usually starts.'},
        {term: 'Quick worker', text: 'A fresh agent started on a socket the Manager writes. One agent, one result. Not a program.'},
        {term: 'Fork', also: ['fork worker', 'fork it', 'engage', 'Universal Engage tool', 'Universal Program tool'], text: 'A copy of the Manager\'s conversation, started by one call (`oc.sh seat quick --fork-self`), whatever you call it: "engage …", "fork it", "fork boom", the Universal Engage tool or the Universal Program tool. It knows everything the Manager knew, and does the job asked just before the call, deciding as it goes: it answers it itself, asks or tells the programs the topic belongs to, follows up with a program you named, makes an [[offer]] to one it chose, or launches quick programs (a full program only on your words). Its report\'s [[Programs block]] names each program it touched. Not a program itself.'},
        {term: 'Offer', text: 'A fork\'s request to a program it chose, which you did not name, to take your request as its follow-up: an `oc.sh ask` to its Conductor beginning `Offer from fork`. TAKE: the fork writes the follow-up and steers it. DECLINE, with a reason, or no answer: the fork still owns your request, and starts a new quick program, tries another program, or brings it back to the Manager.'},
        {term: 'Programs block', also: ['Programs:'], text: 'The lines in a fork\'s report naming every program it engaged, resumed, created or was declined by, or `none`: an authored duty. `oc.sh seat report` renders structured program rows, not a parsed prose block; an empty array renders `- none`. The Manager adds every actual program to its table of phrases.'},
        {term: 'oc.sh engage', also: ['engagement card'], text: 'One look at each program before a fork engages it: its state, Conductor, workers, card, questions asked, company-facing, and every move open now with its exact command. Seconds; it sends and writes nothing.'},
        {term: 'Program', text: 'Work owned by a Conductor, with a root of its own in Workflowy that holds its records. It outlives any one conversation and is listed among the programs.'},
        {term: 'Quick program', text: 'The simplest program: one bounded job, a Conductor, and one worker at a time.'},
        {term: 'Full program', text: 'A program run by the whole procedure, with whichever pieces the work needs: several workers side by side, units grouped in waves, a specification, independent audits, a Navigator. It can also be small: a promoted quick program is usually one worker and one report.'},
        {term: 'Conductor', text: 'The agent that owns a program: it starts the workers, reads their results and decides what happens next. Its successive conversations are numbered -001, -002 and so on.'},
        {term: 'Conductor fork', also: ['Conductor forks'], text: 'A Conductor\'s fork of itself, started at a return of its program: it reads what came back, rules, writes the next job and ends with a short account to its Conductor. It is the Conductor at work for that one return: not a second Conductor, and not the Manager\'s [[fork]].'},
        {term: 'Program root', also: ['root'], text: 'The program\'s home in Workflowy. Its note holds the registry and the program\'s settings; its results sit beneath it.'},
        {term: 'Registry', text: 'A program\'s authored Conductor-session list may remain in its root note, but the live tenure reader is Room-backed. The authored root-note list is not a managed session binding or an invocation reading set; the packet uses actual tenure and report facts and reports Room-backed Brief assignments as not known.'},
        {term: 'ConductorState', text: 'A full program\'s state record, kept by its Conductor: what is in flight, the last decision, the next step.'},
        {term: '`quick_state`', also: ['quick_state'], text: 'A quick program\'s state record, in its root\'s note: running, done or halted; its workers; the newest Result; and, when halted, the one question for you.'},
        {term: 'Policy', also: ['StageConfiguration'], text: 'A program\'s settings, in its root\'s note. A quick program\'s holds its profile (`quick`), its job, route, Project Maps and worker agent; it has no cap on how many workers it may start in turn. Its formal name is StageConfiguration. The allocator reads a program\'s cast here, with its Brief, and never binds a seat the program rules out.'},
        {term: '📇 Card', also: ['Card'], text: 'A program\'s summary for you, shown in the App: its Purpose, its Conductor\'s rough Progress, its Result, and what is Owed — typed items with owners, each written and closed, so only open items that carry Dan count in Needs you. Its Reports section and the 📑 icon in Running, Recently finished and Programs list up to ten newest reports with full wrapping names and creation times labelled ET (or unavailable): hover or tap, open a name in a new browser tab, choose View for its record, or tap an identifier to copy it; a missing address stays visible.'},
        {term: 'SkyView', text: 'A program\'s page on what you want from it: what you are trying to get, how you will use the result, and at what scale.'},
        {term: 'Brief', also: ['Briefs', 'current Briefs'], text: 'An authored assignment document. Full-program launch takes repeatable `--brief` for its explicit invocation; a continuation names its actual reading set. An authored registry row is not a managed invocation assignment. The live Room-backed packet reader reports Briefs as not known rather than reconstructing them; per-invocation projection remains unresolved.'},
        {term: 'Continuation', also: ['leg', 'continuation leg'], text: 'A leg is one stretch of work on a job by one worker. When a quick program\'s worker stops with more to do, its Conductor starts a continuation leg on a new socket: the same worker if it has room, else a fresh one.'},
        {term: 'Promotion', text: 'A quick program\'s Conductor turning it, in place, into a full program, when the work would be better split or needs the full procedure.'},
        {term: 'Program worker', also: ['dispatch'], text: 'A worker a Conductor starts inside its program, with `oc.sh seat dispatch`.'},
        {term: 'Follow-up', also: ['resume'], text: 'One more message to an idle agent in its own conversation (`oc.sh seat resume`), pointing it at a new socket. The agent keeps what it knows.'},
        {term: 'Unit', also: ['wave'], text: 'In a full program, a unit is one planned piece of work, and a wave is a group of units.'},
        {term: '📁 Working notes', also: ['Working notes'], text: 'A program\'s place for side material: recorded steers, Q&As, reconnaissance.'},
        {term: 'Project Map', also: ['Project Maps'], text: 'A project\'s page of pointers: where its documentation and its code live.'},
        {term: 'Slice Catalog', also: ['Slice Catalogs'], text: 'A project\'s list of its code topics, each one a tag that selects the code for it. `beacon.snippet` is the tool that reads one function from the code, live from disk.'},
      ]},
      {title: 'The boom', terms: [
        {term: 'Boom', text: 'A look at programs from outside: `oc.sh view`. It reads their records and changes nothing in them. Compact: one line per program. Verbose: a program\'s standing account (with `--no-summary`, the same view without it, and no model), or the answer to a question. Named-program: one program in its Conductors\' own words.'},
        {term: 'Standing account', also: ['account'], text: 'What a verbose boom shows about a program when no question is asked: what it is for, the story so far and its status, written from its own records (its packet, earlier-record Docks included) by the sealed writer, kept current and shown at once. A question is answered by tool mode instead.'},
        {term: 'Sealed writer', text: 'The one Claude call that writes a program\'s standing account. It has no tools: it reads what it is handed (the frame, then the packet whole or a gatherer\'s selection from it) and replies once. It never gets the references block or the table of contents, since it could not open what they point at. A question never calls it.'},
        {term: 'Gatherer', text: 'An agent chosen from the `boom_gatherers` seat ladder on [ap:UM3CSW] (skipping walled families up front; `--research-agent` requests an agent, subject to the current stage choice) that works before the answer is written, and never answers itself. For the standing account it runs only when a program is too big to read whole (over 300K tokens), and selects the evidence. For a question, in tool mode, it always runs, first: it brings what lies outside the program\'s records (code, session histories, answers from the program\'s agents), and selects from the records too when they are over the size. Either way it is handed the whole packet as a file, with the frame, the references block and the packet\'s table of contents inline in its first message, and it hands back a list (its manifest) that Python renders.'},
        {term: 'Answering agent', text: 'In tool mode, the agent that answers: a fresh seat selected through `choose_boom_seat` for the current `boom_answerers` role on [ap:UM3CSW] for every question; `--answer-agent` requests an agent, not a fixed model default. It starts holding the frame, the references block, an index of the program\'s sessions, the program\'s records (whole, or the gatherer\'s selection from them) and the gatherer\'s hand-off; it may look further and ask the program\'s agents, and only reads. It writes its answer to `answer.md` (and optional `unchecked.md`).'},
        {term: 'Packet', also: ['deterministic packet', 'packet file'], text: 'The boom\'s selected program evidence, built for both modes from live-only inventory and eligible cut-ledger earlier records, with explicit owned references, archive omissions and source gaps. It is not a complete archived-body or invocation-reading inventory. Its sections carry selected orientation, history, current overlays and newest messages; Room-backed invocation Briefs remain not known. What a record merely references is not fetched into it.'},
        {term: 'Frame', also: ['always-read frame'], text: 'The 📇 Card plus the packet\'s selected orientation records, shaped by the frame builder and supplied limit. Selected SkyView and quick assignment records are distinct from an invocation reading set: live invocation Brief projection is not known. Explicit non-Room fixture Brief items do not prove live projection. The common frame is placed inline for the boom readers, not left only in a file.'},
        {term: 'References block', also: ['Part A'], text: 'A second always-read block, right after the frame: every Anchor Point, Dock, slice group, parcel and file path a program\'s StageConfiguration (a quick program\'s policy) names (Part A), then the curated DECISION list. Reference lines only, never a record\'s text. Every gatherer and tool mode\'s answering agent get it; the standing account\'s writer never does, having no tools to follow a reference.'},
        {term: 'Curated DECISION list', text: 'In the references block: one line for each DECISION that brings in something new, with its handle, its name and only the Anchor Points or file paths it names that the packet neither carries nor names elsewhere. Never the DECISION\'s body.'},
        {term: 'Table of contents', also: ['packet-toc.md'], text: 'The gatherer\'s map of the packet file: one line per block (its block id, line range, size, kind, handle and title), grouped by section and Conductor. Inline in a gatherer\'s first message up to 132,000 characters, whole in `packet-toc.md` beside the packet. Over the budget its oldest DECISION and FINAL lines fold last, and the current records are never folded. Only gatherers get it.'},
        {term: 'Block id', also: ['B0001'], text: 'The id of one block of the packet file: `B0001`, `B0002` … in file order, the first field of the block\'s own heading and of its line in the table of contents. It belongs to one build\'s file and is never cited outside it. A delta\'s changes file numbers its blocks `C0001` …'},
        {term: 'Inline packet', text: 'In tool mode, under the threshold: when the packet file is at most 264,000 characters, the gatherer\'s first message carries the whole packet too, byte for byte the file. Never when the gatherer selects, and never for the standing account.'},
        {term: 'Earlier-record Dock', also: ['earlier-record Docks', 'earlier record'], text: 'A Dock that an archive cut left beside a long program\'s root, holding its finished material. It is the program\'s own history: both the standing account and a question\'s agents read it, archived or not.'},
        {term: 'Manifest', also: ['hand-off list'], text: 'The gatherer\'s hand-off: one file listing, a line an item, what to pass on (`ap HANDLE`, `file PATH`, `symbol NAME`, a `render` window …). Python fetches every item and puts its text in the last reader\'s prompt. It is a list, not a write-up.'},
        {term: 'Dossier', text: 'In tool mode, the gatherer\'s one file of its own words: its summaries, each labelled as its own with the handles it covers, and the answers it got from the program\'s agents, word for word.'},
        {term: 'Delta', text: 'An update of a big program\'s standing account (over 300K tokens only): the previous account, whole, plus what the gatherer picks from the records changed since it. After three deltas, or a day, the next update is a full account again. A question asked again, or nearly again, past its hour also comes back as a delta when the records changed: one answering agent brings the stored answer up to date from the changes, with no gatherer; after three in a row the next is a full build, and age alone never forces one.'},
        {term: 'Ceiling', text: 'The most the last reader\'s prompt may be: 700K tokens for the standing account\'s writer, 1½ × the size (375K by default) for tool mode\'s answering agent. Over it the gatherer trims its list once, then the oldest evidence is dropped; the frame never is.'},
        {term: 'DECISION', also: ['DECISIONs'], text: 'A program\'s recorded decision or ruling: an Anchor Point tagged `prog-decision`. Every DECISION is in the packet whole, never left out for size.'},
        {term: 'FINAL', also: ['FINALs', 'PREFIX'], text: 'A consolidator\'s record of a closed chain, unit or wave: what matters most from it, carried forward. A scope still open has a current PREFIX instead. A gatherer that selects reads these first.'},
        {term: 'Other-sources index', also: ['sessions index'], text: 'In tool mode, a list built by script, never by an agent, of the program\'s sessions: each with its role, its model and whether it is live idle, live busy or trimmed. Both tool-mode agents start with it, right after the references block, which carries what the program\'s settings and DECISIONs name. The standing account gets none.'},
        {term: 'Chained ask', text: 'A question to an agent in the middle of its work, put through its Conductor: the Conductor decides whether to pause the agent, asks it, resumes it, and replies with its answer and its own words.'},
        {term: 'Tool mode', text: 'How the boom answers every question: the gatherer, then an answering agent that may look further and ask the program\'s own agents. About 15 minutes a question; `--tools SIZE` chooses how much it is handed whole.'},
        {term: 'Thread', text: 'The earlier questions about a program, from every asker, with their answers. A new question gets the one it repeats or nearly repeats, and those whose answers looked into what it asks, attached whole.'},
        {term: 'Boom cache', text: 'Boom metadata has SQLite authority; immutable content and permanent question history live on disk. `Boom.drive_step` runs retention in its service pass: seven-day idle selection uses the non-standing account\'s recorded activity stamps and separate program gathering stamps; 30-day terminal-run pruning excludes account-referenced runs; optional detail uses `boom_detail_retention_s` from configuration and preserves the newest published and newest run per account. Account and run waiter checks hold alive or not-known waiters, not a blanket all-program hold for every file. Local reclaim persists a missing permanent question record before reclaiming an eligible non-standing account; standing accounts are excluded from that idle sweep. The permanent question history is not swept by these steps. `oc.sh view "[ap:PROG]" --asked` lists stored answered questions; `oc.sh view --answer RUN` reads one verified stored result.'},
        {term: 'Markdown modal', also: ['BOOM tab'], text: 'The panel docked in Workflowy that renders Markdown. The named-program boom pushes a program\'s human accounts into its BOOM tab.'},
      ]},
      {title: 'Messages and waking', terms: [
        {term: 'Steer', text: 'A one-way message into an agent\'s conversation (`oc.sh steer`). It gets a delivery confirmation, never an answer.'},
        {term: 'Label', text: 'The opening words of a steer or a question, saying who really sent it. `Dan rules: …` appears only when a Manager (or its fork) relays your ruling.'},
        {term: 'Delivery confirmation', text: 'The status line a steer prints once the message has reached the agent\'s conversation (✅), or is held for its next step (✅ pending, ⏳ queued). It carries no answer.'},
        {term: 'Doorbell', text: 'Whatever wakes the Manager when work it started stops: a `covered:M-‹n›` ring (`oc.sh ring`), a fork\'s completion ring, or a kept `--wait` observation.'},
        {term: 'Wait', text: 'Waking when another session finishes: arm `oc.sh ring --on M-‹n›` on its input message (or `--wait` / `--wait-on` on `oc.sh ask` and `oc.sh view`) and end your turn.'},
        {term: 'ROUTE', text: 'The line at the top of a fork\'s report, just after its handle: what it did about programs already running on the same ground. PROCEED, PROCEED+NOTE, STEERED (it passed the request to the program that owns the subject), WAITING, or ASK DAN.'},
        {term: 'Receipt', text: 'A word the scripts use for several things, none of them an answer: a fork\'s result Anchor Point; the id of a sent message, which `--wait-on` takes to re-attach; the record of a test run. This Help says *report* and *delivery confirmation* instead.'},
      ]},
      {title: 'The allocator: the reading', terms: [
        {term: 'Subscription', also: ['subscriptions', 'family', 'families', 'subscription family'], text: 'A declared subscription family and its actual accounts. Provider, model and family identities come from `config/allocator-providers.json`; a model\'s maker is not the plan that carried a call. Posture preserves provider evidence without producing a family band.'},
        {term: 'Login', also: ['logins'], text: 'An actual registered account on a provider. Use its recorded label and observation; neither a historical account list nor an absent label proves a current identity.'},
        {term: 'Window', also: ['windows', 'window kind', 'five-hour window', 'weekly window', 'monthly window'], text: 'A provider-reported allowance with its own identity, unit, usage and reset. Current observations retain each window separately; missing values remain unknown, not an inferred common period.'},
        {term: 'Point', also: ['points'], text: 'One percent of one login\'s window. Claude\'s three logins make 300 points a week; Kimi\'s one login, 100 a month. Lines and burns are in points an hour.'},
        {term: 'Line', also: ['pace line', 'steady pace', 'line less buffer'], text: 'Policy pace to an aim: remaining percent divided by hours left. Current `usage_db_quota.display_pace` uses the latest stored provider window, target 100% unless `--aim` is explicit; `oc.sh usage_db pace --aim 95 --json` requests 95%. It is display-only, not a band or an allocator directive.'},
        {term: 'Refilled', text: 'The allocation policy\'s near-reset calculation: a long window within 3 hours of reset uses `95 ÷ (hours left + period)`. Current display pace does not synthesize that refill or a future reset; automatic production remains unresolved.'},
        {term: 'Burn', also: ['burns', 'six-hour burn', 'one-hour burn'], text: 'The intended meter movement per hour inside one reset period. Current posture supplies recorded spend but no automatic burn history; reset-segmented burn remains unresolved, not zero.'},
        {term: 'Ratio', also: ['ratios'], text: 'The allocation policy\'s burn divided by line, with its stated Claude reserve/share adjustment. Current posture emits neither ratio nor share-adjusted burn.'},
        {term: 'Band', also: ['bands', 'cold', 'on line', 'hot'], text: 'The policy classification: cold below ratio 0.7, on line through 1.3, hot above it, or wall. Current posture does not compute it; missing band evidence is not available room.'},
        {term: 'Wall', text: 'The allocation policy\'s near-limit condition, distinguished from a provider refusal and a start-admission gate. Current posture reports actual windows and errors but no automatic wall classification.'},
        {term: 'Decided by', also: ['primary window'], text: 'The policy rule for selecting a family\'s worst window band, using the primary window to break a tie. Current posture emits no decided-by result; configuration alone is not a computed comparison.'},
        {term: 'Your lane', also: ['lane', 'buffer', 'Claude buffer'], text: 'The policy reserve for your own Claude use, separate from program allocation. Current posture reports outside-program spend without subtracting the policy\'s 10 points a day or synthesizing a reserve-adjusted ratio.'},
        {term: 'Programs\' share', also: ['programs\' burn'], text: 'The policy\'s program share of Claude API dollars, used to apportion a measured burn. Current posture records program and outside-program USD/calls; it does not compute that quota-share result.'},
        {term: 'Peak hours', also: ['peak'], text: 'A provider\'s declared price clock, distinct from model-maker identity or launch admission. Current posture does not raise a band during a peak. Follow the actual provider evidence and current authorized seat policy.'},
        {term: 'Stale meter', also: ['stale', 'stale meters'], text: 'An observation too old or unsuccessful for the decision. Read actual status, source and observation time; unknown is never room. A posture band is not manufactured for it.'},
        {term: 'Meter wake', text: 'A provider-specific renewal act, not a universal automatic repair. The deliberate Grok form is `oc.sh usage --provider grok --renew`; ordinary usage reads have no background meter wake, and unsupported credential recovery remains unresolved.'},
        {term: 'Ledger estimate', text: 'An estimate derived from recorded calls rather than a provider-reported allowance. It must retain its actual source and limitations; it is not a substitute for the fresh pool observation required at a start.'},
        {term: 'Role group', also: ['role groups', 'landed'], text: 'An allocation-policy grouping, not a current title classifier. Posture groups recorded spend by the actual Room session role or not recorded; it infers neither a five-group role nor a landed status.'},
        {term: 'Login proposal', also: ['proposal'], text: 'A stay, switch or rescue decision under the allocator\'s current job rules. Posture reports actual selected logins, not a computed proposal; automatic proposal production remains unresolved.'},
        {term: 'Banked reset', also: ['banked resets'], text: 'A saved provider reset that needs your own authorized click, never inferred capacity. Missing banked-reset observations or display owners remain unresolved; a command name alone does not prove them.'},
      ]},
      {title: 'The allocator: deciding and telling', terms: [
        {term: 'Allocator', also: ['Allocator-NNN', 'Allocator-001', 'Allocator-002', 'allocator agent'], text: 'The standing `role:allocator` holder. `config/standing_roles.toml` declares its Dock, template, ladder, row and pass instructions; `oc.sh standing holder allocator` reads its actual holder from Room. A historical session or model is not current identity.'},
        {term: 'Wake', also: ['wakes'], text: 'One pass of the allocator, about every 50 minutes: read, judge, decide, act, record, set the next timer. Each leaves a `⏱️ HH:MM UTC` record under its page.'},
        {term: 'Covering', also: ['starting', 'overdue', 'stopped'], text: 'The standing-agent display\'s observation of a held role and its process. For allocator facts, `oc.sh standing holder allocator --json` reads held or no_holder, process, deadline and stand-down through Room; unknown process evidence remains not known.'},
        {term: 'Posture', also: ['postures'], text: 'Allocation policy read through Room.allocator, distinct from the evidence report `oc.sh posture` (schema `oc-posture/1`). A displayed message or note is not a second policy store.'},
        {term: 'Status page', also: ['allocator queue', 'allocator-queue'], text: 'The one-way display mirror [ap:153CP4] of the typed allocator queue, holds and spikes in engine.sqlite3. Read it through Room or `oc.sh allocator_queue show`; change it through the typed writer, not by editing mirror YAML. A missing entry is not a recorded class or care.'},
        {term: 'Class', also: ['critical', 'important', 'background'], text: 'How much a program matters under its chosen policy. A new queue entry requires explicit class and care; absent class is not recorded, and ordinary is not an accepted class alias.'},
        {term: 'Care', also: ['strict', 'careful', 'flexible'], text: 'The explicit queue choice among strict, careful, flexible and open, interpreted by the allocator\'s job rules. Missing care stays not recorded, not flexible by inference.'},
        {term: 'Hold', text: 'A typed hold with its actual reason, release kind and state. Timed and sealed releases have explicit transactional owners; automatic resume release is not established. An authorized lift needs the real program and reason.'},
        {term: 'Hold release', also: ['release:', 'released hold', 'released holds'], text: 'The explicit release chosen when creating a hold: resume, dan, sealed with actual blockers, or at a UTC time. The typed store owns release acts; automatic launch or steer release is not established by the current callers. Read the actual hold state. Not the archive\'s release.'},
        {term: 'Unlined', also: ['unlined: true'], text: 'A status-page entry for a program that runs on your terms: the allocator does not govern it and sends it no line. Neither a hold nor a release, so nothing lifts it.'},
        {term: 'Governed at defaults', also: ['governance'], text: 'A policy concept, not a current posture classification. A missing queue entry supplies no class, care or unlined choice; the reader does not synthesize important/flexible from activity.'},
        {term: 'Done, dormant', also: ['dormant'], text: 'A work description that must not replace current Room lifecycle, shows or pause facts. A done card is not automatic queue removal; seal owns its explicit cleanup.'},
        {term: 'Planned spike', also: ['spike', 'spikes'], text: 'A typed record of intended heavy use, with programs, families, starts_at, release_by, pace and state. Posture reports it; automatic line lowering and spend-based start recognition remain unresolved, not supplied by the mirror.'},
        {term: 'Runaway spike', also: ['runaway'], text: 'The policy\'s exceptional measured burn increase. Current posture supplies no automatic runaway classification or last-hour cause list. Do not infer one from missing burn; the substantive detection feature remains unresolved.'},
        {term: 'Drift', text: 'Current posture lists stored contradictions: a sealed program still queued, an active hold without a reason, or a spike stored as expired. It does not infer inactivity, governance or a release from prose.'},
        {term: 'Seat ladder', also: ['seat ladders', 'ladder', 'ladders', 'rung', 'rungs', 'preferred', 'acceptable', 'last resort'], text: 'Typed seats and role mappings, read through Room.allocator_ladders in preferred, acceptable and last-resort order. 🪜 SEAT LADDERS [ap:UM3CSW] is a one-way mirror, not a launch reader or fallback cache.'},
        {term: 'Allocator line', also: ['🎛️ ALLOCATOR line'], text: 'A directive committed with policy and core Mail by Allocator.commit_directive_and_notify. Use `oc.sh allocator actuate steer "[ap:ROOT]" --decision D --expected-version V` with actual decision JSON and current version; a plain labeled steer is not a policy writer.'},
        {term: 'Lines N', also: ['lines', 'primary worker', 'primary workers'], text: 'In a line, a ceiling on the program\'s running primary workers: the roles your ladders map to implementers. Never a target.'},
        {term: 'Closed', also: ['closed:', 'closed subscriptions'], text: 'In a line, the subscriptions on which no new seat starts. Each line\'s list replaces the last; `closed: none` opens them all.'},
        {term: 'Default seats', also: ['seats:'], text: 'In a line, the seat for a role from its next start: swappable for another on the same ladder, the same class or cheaper.'},
        {term: 'Advice', text: 'One or two priced sentences after a line, then three fixed sentences. Best effort: a program\'s Brief and its settings win.'},
        {term: 'Default steps', also: ['default step'], text: 'The allocator\'s rule for each band: at a wall, close the subscription; hot, a cheaper seat, then one worker fewer, then a pause; cold with room to spare, step up. Its job page §P4; it may depart from them with a stated reason.'},
        {term: 'Dwell', text: 'At most one change to a program in 3 hours, unless a wall, a measured runaway, a reset or your word forces it.'},
        {term: 'Start ramp', text: 'A program\'s first 3 hours after a start or a restart: never stepped up, checked at every wake.'},
        {term: 'Never lines', also: ['never-lines'], text: 'What the allocator never does, checked before anything is sent: never stop, launch, halt or seal a program; never a seat off your ladders or against your rules; no DeepSeek in its peak hours.'},
        {term: 'Menu', also: ['recipe', 'recipes', 'shape library'], text: 'The priced menu [ap:XSCRU6]: 14 recipes (Q, S, B) and 5 modifiers, priced at one decimal in points from real programs. It prices a choice; it never forecasts a program.'},
        {term: 'Seed advice', also: ['Allocator seed advice'], text: 'A launching fork\'s recorded judgment in the Brief: recipe, seats, lines and a price. It declares neither exclusions nor typed queue policy; those require their actual launch or queue acts.'},
        {term: 'Launch posture line', also: ['posture line'], text: 'Start choice uses choose_seat over declared exclusions, closures and typed ladders, with no band ranking. An explicit model is admitted as requested or refused by name, not silently swapped after a warning.'},
        {term: 'Login switch', text: 'An actual selection act: `oc.sh claude_accounts use LABEL` for new Claude work; `oc.sh chatgpt_accounts use LABEL` for GPT selection. The allocator decides under its job rules, not an emitted posture proposal. Resident account behavior requires its own actual owner evidence.'},
        {term: 'Manager notice', also: ['notice', 'notices'], text: 'The allocator\'s message to the Manager: at most one a wake, only when something needs it. It arrives as *Seat allocator writes:*.'},
        {term: 'Dry run', also: ['freeze'], text: 'The allocator deciding and recording as live, but sending no line and switching no login; the Manager still gets its notices. *Freeze* returns it to a dry run.'},
      ]},
      {title: 'The inbox', terms: [
        {term: 'Inbox agent', also: ['inbox', 'Inbox-NNN', 'Inbox-001'], text: 'The actual role:inbox holder, declared by config/standing_roles.toml and read through Room. Its model, session and authority are actual recorded facts. The inbox CLI reads core messages and explicitly transfers custody; automatic batch, halt and watch behavior require their own verified owners.'},
        {term: 'Primary', also: ['primary Manager', 'the primary'], text: 'The actual role:primary holder, not the inbox or a sub-session. On steer, `--manager primary` explicitly addresses that role; the sender supplies its actual kind and file.'},
        {term: 'Item', also: ['items', '📥N'], text: 'An actual inbox message identified by its Mail M number. Read its recipient, sender, state, passed_to and source root through Room; a body label is not identity.'},
        {term: 'Disposition', also: ['dispositions'], text: 'The actual handling, answer, ruling or custody act for a message. Delivery state alone does not prove it. Automatic private inbox disposition is not established by the current CLI.'},
        {term: 'Halt bar', also: ['its halt bar', 'the halt bar'], text: 'The substantive halt instructions on the protected inbox job page [ap:Z08PJ3]. They do not establish an executable disposition writer or supply missing authority; an actual answer or ruling needs its own recorded owner.'},
        {term: 'Keeper', also: ['the keeper', 'its keeper', 'the engine\'s keeper'], text: 'The oc-engine.service loop over Mail.step. Mail owns due-message delivery attempts and settlement. The loop does not establish private inbox batch scheduling, conversation answer parsing or watch coverage.'},
        {term: 'Watch', also: ['the watch', '#mgr-watch'], text: 'An assigned program-health or quota observation job. Use its actual instructions and session; automatic inbox substitution or finding-to-batch scheduling is not established by a page tag, directory label or deadline.'},
        {term: 'Batch', also: ['batches'], text: 'A selected group of messages or work. The inbox can explicitly relay actual passed source roots through Desk.record_inbox_relay. A typed Desk run is a separate record; grouping alone establishes no automatic timer or answer fan-out.'},
        {term: 'Batch window', text: 'A grouping schedule requiring an actual policy and scheduling owner. No fixed private inbox duration is established here. An at:T ring and log --window T are actual wake and selection facts, not an automatic batch policy.'},
        {term: 'Desk', also: ['the Desk', 'Desk-NNN', 'Desk ruling', 'Desk rulings', 'Desk decision', 'Desk decisions'], text: 'Your Manager memory\'s proxy for you, with recorded runs, custody and rulings. A proxy ruling is not Dan\'s words. Read the actual Desk records and authority; an inbox relay does not itself start or finish a ruling. In the App: View ⋯ → ⚖️ Desk decisions, or the ruling\'s compact conversation link.'},
        {term: 'Evidence level', also: ['evidence levels', 'L1 to L6'], text: 'Where a piece of evidence lives, fixed by its source: L1 your own words, L2 the Manager\'s Anchor Points, L3 program records, L4 claims, L5 the Desk\'s rulings, L6 your Anchor Docks. A Desk ruling is always L5, and never rests on another ruling; it rests on quotations checked word for word at their levels, and on facts with pointers.'},
        {term: 'Answer line', also: ['answer lines', 'reply grammar'], text: 'Authored answer text, not a conversation-parsing command. An ask answer is explicitly recorded with `oc.sh room answer M-<n> --file A`, using the original ask number and actual file.'},
        {term: 'Relay', also: ['relayed', 'fan-out'], text: 'An explicit inbox custody transfer to role:desk or role:primary, with actual passed message roots, destination, key and optional body. It records one Mail steer and typed Desk relay rows; it is not answer fan-out in the primary\'s name.'},
        {term: 'Urgent', also: ['straight through'], text: 'An actual condition requiring the responsible recipient. The caller uses the supported route under its real authority. A phrase, queue class or wait mark is not proof of an automatic classifier, primary redirect or completed escalation.'},
      ]},
      {title: 'Program shapes', terms: [
        {term: 'Pre-pass', also: ['pre-passes'], text: 'An ordinary lead seat whose socket assigns a program\'s heavy reading and its own Result, not prompt writing or consolidation. A completed reading can be forked for each later job. Start with `oc.sh seat dispatch --agent AGENT --socket "[ap:READING]" --program "[ap:ROOT]" --lead`; the reading role is explicit instruction, not a special parser mode.'},
        {term: 'Pre-pass fork', also: ['author fork', 'author forks', 'forks of a pre-pass'], text: 'A new session holding a finished pre-pass\'s whole reading, given one job by its own socket. It keeps the pre-pass\'s model and may change its thinking level. Not the Manager\'s fork, which copies the Manager\'s own conversation. `oc.sh seat fork --base ‹id›`.'},
        {term: 'Clean pre-pass', text: 'A pre-pass made before any results exist and never extended with them, so the auditors\' prompt authors forked from it hold nothing an auditor may not see.'},
        {term: 'Prompt author', also: ['prompt authors'], text: 'The agent that reads what a worker would read and writes that worker\'s whole prompt: its purpose, its gotchas, a checked starting map, the contract by handle. Usually a pre-pass fork. It never does the worker\'s job.'},
        {term: 'Spec author', also: ['spec authors'], text: 'The agent that writes a spec when a contract must be agreed before code. Optional in a full program; in a relay series, the series author.'},
        {term: 'Spec', also: ['specs', 'UnitSpec', 'specification'], text: 'A written contract for one unit (a UnitSpec), a wave or a whole program, agreed before code. Many programs have none: the prompt is the contract.'},
        {term: 'Spec audit', also: ['LOCK', 'locked'], text: 'The review of a spec before code. Its GO leads to LOCK, the Conductor\'s DECISION that freezes the spec; after that only a revision (REVISE) changes it.'},
        {term: 'RTM', also: ['rows', 'the rows'], text: 'Your words as rows: written down when written for you, set against each other, their questions sent to the Manager before the draft, and traced to the spec. On by default for a new spec; an option in every shape. Worker clause RTM [ap:FHHTZB].'},
        {term: 'Implementer', also: ['implementers'], text: 'The worker that builds the code, one leg at a time, in its own worktree.'},
        {term: 'Worktree', also: ['worktrees'], text: 'A separate checkout of the repository on its own branch, so each worker builds without touching `main` or anyone else\'s work. The Conductor merges it.'},
        {term: 'Frontier', also: ['frontier model', 'frontier implementer', 'route: frontier'], text: 'The strongest models, Claude Opus and GPT Sol, as against a cheap implementer such as DeepSeek. `route: frontier` gives one piece to a stronger implementer.'},
        {term: 'DeepSeek', also: ['ds41'], text: 'DeepSeek V4.1 Flash, a cheap Chinese model, at max: ordinary helpers use CAST\'s four subscription pools by room left at start, not a fixed Go default; its separate outage order applies when those routes cannot start or answer. An agent request can join the matching pooled ladder group rather than pin a pool. The default helper; an implementer only in a relay series or in a program you name for it; never in a company-facing program.'},
        {term: 'Company-facing', also: ['company-facing program'], text: 'A program configured with `rule:no_chinese` where no model made in China may run. DeepSeek, GLM and Kimi are left out there; CAST and the seat ladders name its seats.'},
        {term: 'Readiness reading', also: ['readiness reader', 'readiness readings'], text: 'Before anyone builds, one fresh session on the implementer\'s own model reads the plan as the implementer will and says what it would have to guess. The plan\'s author answers by amending it. READINESS READING [ap:31ZMEB].'},
        {term: 'Acceptance tests', also: ['acceptance test', 'acceptance files'], text: 'Tests a GPT test author writes from the contract before any leg builds, each failing at the base for its stated reason, committed (that commit is called T). No leg may edit them.'},
        {term: 'Test author', text: 'A GPT session, Sol 6.1 at max, that writes a unit\'s acceptance tests from its contract, in two passes, before the legs. It decides no behaviour.'},
        {term: 'Piece', also: ['pieces', 'piece plan'], text: 'One planned step of a unit, with its own done-when, small enough that two or three fit one leg. The piece plan is the unit\'s work as ordered pieces.'},
        {term: 'Zero-decision', also: ['zero-decision spec'], text: 'A spec or prompt that leaves the leg no design decision: the exact files, every symbol with its signature, every data shape with an example, the call sites and each edge case, chosen in advance.'},
        {term: 'Landing', also: ['land', 'lands'], text: 'A leg finishing: its work committed, its Result written. A relay series checks every landing by script; with DeepSeek outside a relay, the Conductor checks it by hand.'},
        {term: 'Departure', also: ['departures'], text: 'Anything a leg did not do exactly as its prompt said, and any decision its prompt did not make, declared one line each in its Result. The adjudicator rules on each.'},
        {term: 'Piece check', also: ['piece checker', 'check_due'], text: 'One GPT session that checks one finished, doubted piece before later pieces build on it, and ends with one line: accept, repair (cheap or frontier), or contract.'},
        {term: 'Step-up', also: ['step-up seat', 'step up', 'stepped up'], text: 'A stronger GPT seat that takes over a piece a cheap leg hands up or cannot finish. A stepped-up piece never goes back to the cheap seat.'},
        {term: 'Step-down', also: ['step-down legs', 'step-down seat'], text: 'In a relay series, the legs\' default seat: an ordered list of cheap agents, DeepSeek first, the next tried when one fails to start.'},
        {term: 'Split audit', also: ['finder', 'adjudicator', 'audit pair'], text: 'An audit in two halves: a finder (GPT) lists everything that might matter and passes no verdict; an adjudicator (Claude) judges each finding against the program\'s bar and writes the one verdict.'},
        {term: 'Verdict', also: ['GO', 'AMEND'], text: 'An audit\'s one ruling: GO (the work stands) or AMEND (repairs first, through a remediation chain).'},
        {term: 'Blind-first', text: 'The finder\'s mode for a cheap implementer\'s work: it writes and runs its own tests of the contract, with the legs\' test changes undone, before it reads their tests or story.'},
        {term: 'Remediation chain', also: ['remediation', 'chain'], text: 'The repairs after an AMEND: rounds of fixes, each closed by a focused recheck, at soft targets of five chains and six rounds a chain.'},
        {term: 'Relay series', also: ['series', 'oc.sh relay'], text: 'A unit\'s pieces built by cheap legs on one standing prompt, up to sixteen legs a series, with a script, `oc.sh relay`, starting and checking each leg and no Conductor between. Every fact of it is a `relay_*` row in `engine.sqlite3` (`RelayStore`), and its Workflowy sockets, pages and report are one-way copies. Not the inbox\'s relay of an answer line.'},
        {term: 'Standing prompt', text: 'A relay series\' one prompt, written by the series author and free of state, read by every leg of the series. No leg edits it; the relay checks its hash.'},
        {term: 'Series author', text: 'In a relay series, the one Claude seat that holds the unit\'s design from the first draft to the last series: a fork of the pre-pass that writes the spec, the standing prompt and every test and audit prompt, and answers every report.'},
        {term: 'Pre-screen', text: '`oc.sh relay prescreen`: the facts at a series\' end, gathered by script before any auditor reads, with no model. Evidence, never a verdict.'},
        {term: 'Consolidator', also: ['consolidators'], text: 'Once results multiply, the agent that keeps the program\'s running record (a PREFIX), so the next prompt author reads one record instead of every result, and writes the FINAL when a scope closes.'},
        {term: 'Wall-clock optimizer', also: ['test analyst', 'test sidecar'], text: 'A frontier clock-mode seat that looks across the whole program for shorter wall-clock time, including tests and fixtures, reading, waits, hand-overs, audits, seats and the Conductor. It runs every few hours beside ongoing work, rewrites the one hot list and sends Act-now rulings to the Conductor. The Universal template [ap:CDRDBM] §7 and manual [ap:3XGMY1] own the role; old display names remain aliases, not a cheap sidecar policy.'},
        {term: 'Planner', also: ['planners', 'spine planner', 'support planner'], text: 'An agent for a planning job: the spine planner proposes or checks the primary pieces, the support planner the assistance around them. Most programs need neither at the start.'},
        {term: 'Heavy path', text: 'A worker dispatched to read its own manual, clauses and material, with no prompt author. Kept as an exception, its reason written down; never for a DeepSeek leg.'},
        {term: 'Brief Template', also: ['Brief Templates', 'Universal Brief Template'], text: 'Reusable Brief wording for a program\'s shape, cited by handle in a Brief and followed by its Conductor: the Universal Brief Template [ap:CDRDBM], its DeepSeek variant [ap:64LSA4], RELAY SERIES [ap:L3WEGW].'},
        {term: 'CAST', text: 'The authored cast guide [ap:DDXU5A]: the helper policy, four DeepSeek subscription pools chosen by room left at start and the separate outage order; the DeepSeek routes, and where DeepSeek may implement: a relay series\' step-down legs (under RELAY SERIES), or a program you name for it (under the DeepSeek template\'s guardrails).'},
        {term: 'Outage order', also: ['fallback', 'fallbacks'], text: 'The seats tried next, in order, when one fails to start or is refused (an outage, a quota, a 402). CAST names them, for helpers and for DeepSeek.'},
        {term: 'Thinking level', also: ['level', 'levels'], text: 'How hard a model thinks: low, medium, high, xhigh or max. The agent name carries it: `quick-sol61-high` is GPT-6.1 Sol at high.'},
      ]},
      {title: 'Conductors', terms: [
        {term: 'Start message', also: ['start messages', 'ignition'], text: 'The one short, fixed message a script sends to begin a Conductor\'s conversation: which page to follow, which program, the session\'s number, and for a quick program its job. The scripts and the Toolkit call it the ignition.'},
        {term: 'INIT', also: ['Conductor initialization'], text: 'The page a full program\'s Conductor reads first, at every start: [ap:QE4RXD]. It lists the required reads, works out what kind of start this is, and gives the steps of a resume.'},
        {term: 'Quick page', also: ['the quick page'], text: '⚡ QUICK PROGRAM [ap:XUWU84]: the one page that is a quick program\'s whole procedure, read by the Manager before it launches one and by its Conductor at every start, in place of INIT.'},
        {term: 'Profile', also: ['profile: quick', 'profile: minimal'], text: 'The first setting of a program\'s policy, which fixes its mode. `profile: quick` is a quick program. A promoted program is usually `profile: minimal`: the full procedure in its smallest shape, one worker and one report.'},
        {term: 'Handoff', also: ['hand off', 'hands off', 'handing off', 'Handoff module'], text: 'The current program-seat holder saves the continuation and report, then uses `oc.sh handoff "[ap:ROOT]" --covers M-<n> --model MODEL --variant LEVEL` to transfer the open program. The input number, provider/model and thinking level are explicit; quick and full programs use the same act. Procedure: the Handoff module [ap:Q7LJJB].'},
        {term: 'Baton', also: ['the baton', 'handoff block'], text: 'What a stopping Conductor leaves for the next: in a full program, the `handoff:` block of its ConductorState (why it stopped, where, what is still running, any question you have not answered, what was said only in chat, the next step); in a quick program, its `quick_state`.'},
        {term: 'Successor', also: ['successors', 'predecessor'], text: 'The next Conductor conversation of the same program, under the next number in its registry. One Conductor runs a program at a time.'},
        {term: 'Context target', also: ['context targets', 'target', 'targets', 'land_by', 'landing target'], text: 'The share of its real window at which an agent takes on nothing new: a Conductor hands off at its `conductor` target, a Manager at `handoff`, a worker lands at `land_by`. Set per model in `CONTEXT_PROFILES` (`plugins/context-status.ts`) and mirrored on CAST. A target, not a wall.'},
        {term: '`context_status`', text: 'The tool every agent calls, with no arguments, to learn how full its conversation is and where its own target lies. It measures the agent\'s last completed model call, and knows the caller\'s model and role.'},
        {term: 'HALT', also: ['halts', 'halted'], text: 'A Conductor stopping a piece of work, or its program, on a question only you can answer. It asks the Manager first, and halts only what needs the answer. A halted quick program shows its one question on its card.'},
        {term: '`human_present`', text: 'A setting on each Conductor start: whether a person is in the conversation. Scripts set it false: no start-up questions, the status published, the work continued on existing authority. It is never extra permission.'},
        {term: 'Boom-fed author', also: ['boom-fed authors'], text: 'In a quick program, the prompt author for every new worker after the first: a fork of the program\'s one small pre-pass, given the request and the latest leg, which may ask the boom about older history. It stands in for a consolidator.'},
        {term: 'Conductor Report', also: ['Conductor Reports'], text: 'The report a full program\'s Conductor publishes when its numbered session ends: what ran and what changed, with a short For the human page beneath it, linked from its row in the registry.'},
        {term: 'Follow-up request', also: ['follow-up requests', '↪ Follow-up'], text: 'Your next request to an existing quick program, written down under its job as `↪ Follow-up · …` and steered to its Conductor, which runs it as a new leg. Not the Follow-up of the Jobs tab, which is one more message to an idle agent.'},
        {term: 'Spine', also: ['support', 'assisting agents'], text: 'The spine is the work you are thinking about, usually the implementers. The support is what makes it succeed (a pre-pass, prompt authors, helpers, a consolidator), supplied by the Conductor without being asked.'},
        {term: 'Implementation sequence', text: 'The simplest full program: one implementer after another on one job, each leg\'s prompt written by a new fork of the same pre-pass.'},
        {term: 'Seal', also: ['sealed', 'unseal', 'Program Seal'], text: 'Closing a program for good, from the App or with `oc.sh seal`. A sealed program runs nothing and takes no follow-up until you reopen it.'},
        {term: 'Paused', also: ['pause', 'unpause', '⏸ Pause', '▶ Unpause'], text: 'Your word that a program is set aside on purpose, not over: **⏸ Pause** in its ⋯ menu, **▶ Unpause** to lift it (or `oc.sh pause`). While paused it is never sealed by age or offered for seal, and what it waits on you for stays on its card. Your own Seal ends it, and so does picking the program back up. Not the seal queue\'s *Seals are paused* bar, and not the allocator\'s pause line.'},
      ]},
      {title: 'Archiving and backups', terms: [
        {term: 'Snapshot', also: ['snapshots'], text: 'One run of the backup: a dated folder in `E:\\WSL-Backup\\snapshots\\`, a restore point on its own.'},
        {term: 'Backup group', also: ['backup groups'], text: 'One kind of thing the backup copies, lettered A to L, each on its own schedule: `groups` in `config/backup.json`.'},
        {term: 'Daily base', text: 'The 05:15 snapshot, which holds groups A to D whole. The 15-minute snapshots after it carry only the transcripts changed since.'},
        {term: 'Thinning', also: ['thinned'], text: 'How the backup drops old snapshots, so that recent history is dense and old history sparse: it keeps 8 of 15 minutes, 12 hourly, 8 six-hourly, 14 daily, 8 weekly and 12 monthly (`ladder` in `config/backup.json`).'},
        {term: 'Shrink alarm', text: 'The backup\'s latch when something it copies suddenly shrinks by over 30 % or disappears: all thinning stops, so a deletion never rotates the good copies out. Cleared with `oc.sh backup ack`.'},
        {term: 'Verify', also: ['weekly verify', 'the verify'], text: 'The backup\'s weekly run, Sunday 05:45, that reads every kind of copy back: each packed file\'s checksum, each database, each Git store.'},
        {term: 'Watchdog', also: ['backup watchdog'], text: 'The hourly Windows task that shows a notification when the backup is over 45 minutes stale, an alarm is latched, or WSL is down. The one check that works without WSL. Not the inbox\'s watch.'},
        {term: 'Manager Library', also: ['Library', 'the Library'], text: '`E:\\__daniel347x\\__Files\\ManagerLibrary\\`: History\'s images and full originals, the Workflowy archive files, your marks, the usage database\'s copy and the backup\'s daily set. The one folder made to be copied off the machine.'},
        {term: 'Library set', also: ['daily set'], text: 'The backup\'s once-a-day copy into the Manager Library\'s `system-backup\\` folder, with the logins left out: made for whatever off-machine backup you run.'},
        {term: 'External backup', also: ['off-machine backup'], text: 'Your own copy of this machine somewhere else: another disk, the cloud. Run with your own tools. Not part of this system.'},
        {term: 'Sentinel', also: ['sentinels', 'sentinel file', 'sentinel files'], text: 'A small read-only file, `OC-SENTINEL-DO-NOT-DELETE`, in each folder whose loss would hurt most. Nothing ever touches it, so if it goes, something is deleting that folder.'},
        {term: 'Tripwire', also: ['sentinel tripwire'], text: 'The watcher that freezes every agent\'s tools the moment a sentinel is deleted or moved: a system service for the WSL home, a Windows sign-in task for the E: drive.'},
        {term: 'Trip', also: ['trips', 'tripwire halt'], text: 'What happens when a sentinel goes: each agent\'s running tools frozen by exact process, the backup and archive timers paused, running turns interrupted, a pop-up for you and a message to the Manager. The tripwire\'s own word for it is a halt; it is not a Conductor\'s HALT. Undone with `oc.sh tripwire resume`.'},
        {term: 'Delete guard', text: 'The check on every agent\'s shell command: it refuses a recursive delete that it cannot prove sits in a scratch, temp, worktree, build or cache folder, says why, and kills nothing.'},
        {term: 'Guard reviewer', also: ['reviewer'], text: 'The Claude agent that judges each refused delete in the background: ALLOW lets that same command run once within 15 minutes; DENY keeps it refused.'},
        {term: 'History', also: ['📦 History'], text: 'The App\'s own permanent record of every conversation, in compact form: prompts, answers, tool names and short previews. A database in WSL, with a monthly image in the Manager Library. It is what 📦 History in the Programs pane shows.'},
        {term: 'History capture', also: ['capture'], text: 'The copy of every changed conversation into History, every 15 minutes, by a system timer: `oc.sh history capture`. It needs neither the App nor an agent.'},
        {term: 'History sweep', also: ['daily sweep'], text: 'History\'s daily owner captures content and publishes period images, then runs F2 recovery, prior-plan execution after a passed plan notice, and new planning with Mail. Session/program facts, marks and per-engine checks govern native purge; a seal date is not its clock.'},
        {term: 'Full original', also: ['full originals'], text: 'A verified Claude or OpenCode native conversation original kept before purge. Restore recovers supported bytes, not a new session generation or assignment. New Neon purges retain reduced History only; kept pre-cutover Neon originals have files-only historical restoration.'},
        {term: 'Archive cut', also: ['cut', 'the cut', 'cuts'], text: 'An explicit actual page selection and one destination, validated against Room and NEXUS freeze facts. It moves pages within Workflowy, not the live root or an archive file. Intended work-day selection remains unresolved.'},
        {term: 'Daily archive', also: ['daily archive run'], text: 'The attested job:oc-archive-daily pipeline: open-program cuts, due sealed archives, development cleanup, one Mail receipt to role:inbox and report retention. It freezes and seals nothing. Read systemd facts with oc.sh archive_daily --status; a timer state is not an archive-result receipt.'},
        {term: 'Archive file', also: ['archive files'], text: 'One verified export of a Workflowy subtree, in the Manager Library\'s `workflowy\\` folder. Its nodes still open by handle, read-only.'},
        {term: 'Close evidence', text: 'The actual acceptance or finishing record used by the accepting owner to freeze its finished scope. A Result-shaped heading, quote, age or silence is not a substitute acceptance act.'},
        {term: 'Frozen page', also: ['frozen pages', 'frozen state'], text: 'A page marked `#frozen`: finished, with everything under it. It stays in place and readable, and the Workflowy daemon refuses every agent write to it. One command unfreezes it. Not the tripwire\'s freeze, which stops processes.'},
        {term: 'Pinned page', also: ['pinned pages'], text: 'A page marked `#pinned`: it will still be written, so it cannot be frozen, and neither can anything that holds it. Not the 📌 pin on a program in the App.'},
        {term: 'Work day', also: ['work days'], text: 'The intended New York calendar-day measure of real program work, excluding bookkeeping and maintenance. The intended two-work-day selection remains unresolved in current explicit cut and daily paths; frozen_report reads no write journal.'},
        {term: 'Release', also: ['releases', 'released'], text: 'Your release record in the NEXUS freeze owner, separate from a seal, move or delete. Intended grace and work-based cancellation do not follow merely from storing the record; the current archive selection gap remains unresolved.'},
        {term: 'Contested', text: 'A frozen page that something tried to write, or that changed outside the daemon. The cut never moves it until it is settled: unfrozen, or its freeze reaffirmed.'},
        {term: 'Held program', also: ['held programs'], text: 'An actual reported archive hold, such as unreadable freeze or session facts, a pin, contest, keep mark, retention gap or ledger problem. Read the owner\'s receipt and actual reason. Not the allocator\'s hold.'},
        {term: '`carry_forward`', also: ['carry_forward'], text: 'The primary-holder command using Room lifecycle and program keep marks plus explicit carry handles. Maximal carried roots keep their handles; the sealed, unkept remainder is exported and deleted through the protected archive owner. Retry names the actual container and selection.'},
      ]},
    ],
  }],
};
