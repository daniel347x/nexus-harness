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
  checked: '2026-12-15 · Destination 2 help-content cleanup: retired internal symbols removed, affected entries updated for the Room-recorded `engine` field, the daily archive in `scripts/oc_archive_daily.py`, and the stateless native-onset backup warning against `docs/backup.md` and `static/backup-warning.js`; 2026-12-08 · one-line phone warning strip and scrollable overlay against `phone-warning-stack.js`, `phone-warning-stack.css` and `backup-warning.js`; '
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
    + 'its bell (`oc_inbox_agent.bell`, `watch`, `ring_facts`, `oc_launch.inbox_watch`, `oc_seat.forklift_wait`, `oc.sh doorbells`), its halt bar and `rule N` '
    + '(its job page\'s *The halt bar*), its hourly check-in while no `#mgr-watch` page is open (`finding`, `oc_managers.current_watch`), '
    + 'Inbox-001\'s start-up [ap:P4IUX5] and the Standing agents history (`standing-agents.js`); '
    + '2026-11-22 · quick program legs and forklift stop delivery against companion commits `e72f0491`, `441b4a20` and `9790e5d1`; '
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
    + '(*Fork* with Dan\'s six names, *Forklift*, *Offer*, *Programs block*, *oc.sh engage*), against `oc_seat.py` (`manager_fork_prompt`, '
    + '`launch_doctrine`, `fork_wait`), `oc_engage.py` and `oc_view_cache.py` on `main` at `3acf3a2d`.'
    + ' 2026-11-25 · the Jobs · Questions · Messages tab rewritten in the Conductors tab\'s shape (its glance of six questions, six sections, a worked example, '
    + 'three asides: the one fork and its family, what comes back, again or later, the boom\'s history, `oc.sh engage`), against the shipped-behaviour page [ap:E4TLRL] '
    + 'and, where they differ, the code on `main` at `9dcbab2b`: `oc_seat.py` (`manager_fork_prompt`, `cmd_report`, `fork_wait`, `cmd_fork_reads`), `oc_engage.py`, '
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
        '**Say it your way.** "Engage …", "fork it", "forklift …", "fork boom", the Universal Engage tool, the Universal Program tool: all one thing.',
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
          '**You say what you want, in your own words, and the Manager makes one call.** "Engage …", "fork it", "forklift …", "fork boom", the Universal Engage tool, the Universal Program tool: all six mean the same thing. The Manager starts a [[fork]], a copy of your conversation with it, and is back with you in seconds.',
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
            '# 2 · the Manager makes one call, in the background, and is back with you in seconds',
            "oc.sh seat quick --fork-self --row CODE --title 'Phone paging: done, and what is left'",
            '# 3 · the fork checks its room, reads its routing reads, and finds the programs the topic belongs to',
            'oc.sh seat fork-reads --group routing',
            '# 4 · one look at each program: its state, its Conductor, its card, what was asked, and every move open now',
            'oc.sh engage "[ap:PROG]"',
            '# 5 · it chooses, program by program: read the record, ask an agent, ask the boom, tell, follow up, offer, resume, start',
            'oc.sh ask "[ap:PROG]" --max 540 --when-idle 300',
            'oc.sh view "[ap:PROG]" -v --no-modal --hint-file - --wait 3000 --keep-under "[ap:RESULT]"',
            '# 6 · it saves its report, with a Programs: line for every program it touched, and its For the human page',
            'oc.sh seat report --receipt "[ap:RESULT]" --title "‹title›" --human-file ‹human file› --report-file ‹report file›',
            '# 7 · the call rings; the Manager reads the report, puts each program in its list, and tells you',
            '# 8 · later: the same fork can be asked again, and its page is found again',
            'oc.sh ask ‹fork id› --max 540 --when-idle 300',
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
          'It may answer you itself; ask, tell, follow up with or resume your programs; ask the boom; or start quick programs (a full program only on your words). **"Forklift" and "fork boom" stay your words:** a forklift is a fork that launched a program, or one you asked to launch one; a fork boom is a fork whose job is a question to the boom.',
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
            id: 'fork', cat: 'forklift', name: '🍴 A fork', tag: 'one call, whatever you call it', cmd: 'oc.sh seat quick --fork-self',
            in: '"Engage …", "fork it", "forklift …", "fork boom", the Universal Engage or Program tool: any of them, or none. Your request is already in the conversation.',
            lives: 'The Manager makes one call in its background. The fork, a copy of the conversation, checks its room, reads what it needs and does the job, deciding as it goes.',
            back: 'Its report and a For the human page, in its result page. The call itself is the bell.',
            brief: [
              {title: 'What you gain', lines: [
                'A [[fork]] is a copy of the Manager\'s conversation, set to work. There is no prompt to write: one call, so it is much faster on the clock and much cheaper in the Manager\'s own tokens. And nothing is lost in a retelling: it has 100% of what the Manager knew at that moment, your own words included.',
              ]},
              {title: 'What it may turn into', lines: [
                '- **It answers you itself**, when it can.',
                '- **It asks, tells, follows up with or resumes the programs your topic belongs to.** {{jobs/fork-programs|A fork that engages your programs}}',
                '- **It asks the boom.** {{jobs/fork-boom|A fork boom}}',
                '- **It starts zero, one or several quick programs**; a full program only when your words ask for one. {{jobs/forklift|A forklift}}',
                'Which of these, and for which programs, is its own judgment, made as it goes. One duty is fixed: its report names every program it touched.',
              ]},
              {title: 'What it costs', lines: [
                'It starts as full as the Manager is. Every step it takes re-reads that long conversation, so it is a little more expensive per step, and a fork of a nearly full Manager has little room. So its first act is to check: too full to do the job properly, it chooses for itself how to go on (*First, your room*, below).',
              ]},
            ],
            run: [
              '# one call, in the Manager\'s background: the call itself is the doorbell',
              "oc.sh seat quick --fork-self --row CODE --title '‹what›'",
              '# with the hint that you asked for a program:',
              "oc.sh seat quick --fork-self --forklift --title '‹what›'",
            ],
            fields: [
              ['Your six names', '"Engage …", "fork it", "forklift …", "fork boom", the Universal Engage tool and the Universal Program tool all mean this one call. `--forklift` is only a hint that you asked for a program: the fork reads its launch reads at once, and its row defaults to `FORKLIFT.seed_launch`. Without it, `--row` is required (a fork boom\'s is `MGR_TOOL.boom`).'],
              ['Two named inline exceptions', "The Manager self-fork title and the Conductor self-fork note stay short, one line, and single-quoted: `--title 'Dan'\\''s $58'` shows the apostrophe escape. No file or heredoc form for those two: their caller proofs refuse if Bash changes the words. Desk-031 decided this under [ap:9CZAZP], ruling [ap:X0ML97], not Dan."],
              ['The prompt goes in', 'Nothing is written for it: no socket and no job text. Its job is what was asked just before the call, and `--title` names it. The script finds its own call in the Manager\'s conversation and sends the copy one fixed first message (`You are a FORK …`): the job, what it may turn into, its reads, and how to report.'],
              ['First, your room', 'Its first act is `context_status`. Too full to do the job properly, the choice is its own: (a) a quick, narrow version, saying what it left out; (b) a thorough prompt, in an Anchor Point in the session Dock, for a fresh top-level quick worker that takes its role, its report naming that worker\'s id and wait line; or (c), only when it is approaching 70%, back to the Manager at once, saying there is not enough room.'],
              ['Its reads', 'The call gathers two groups of reads as the fork starts and saves each as a file. *Routing*: 🚦 PARALLEL PROGRAMS, PROGRAM ENGAGEMENT and the two program views (`oc.sh view --running --records`, `oc.sh view --recent 30 --records`). *Launch*: posture, Manager and host health, the codebook, ⚡ QUICK PROGRAM\'s Manager part, the Project Maps index, the shape library, the seed-advice rules, the seat ladders and the launch doctrine. The fork reads routing before it routes and launch before it launches: `oc.sh seat fork-reads --group routing|launch|all` waits for them and lists the files.'],
              ['The long answer lives', 'Its result page, `🍴 Result · ‹title›` (with the hint, `🚜 Forklift · ‹title›`): the call creates it in the Manager\'s [[session Dock]] before the first message and prints its handle. The fork saves its report and its For the human page there with `oc.sh seat report`. {{back/fork-report|The report}}'],
              ['What comes back', 'Its final message: the result page\'s handle, then the report, under 20,000 characters. The doorbell prints it; the Manager reads the page. {{back|What comes back}}'],
              ['The doorbell', 'The call itself, run in the Manager\'s background: it rings when the fork is done, or, when it launched one quick program, as that program\'s bell says. {{back/fork-bell|The bell}}'],
              ['Where it is written', 'The fork\'s first message: `manager_fork_prompt` in `scripts/oc_seat.py`; the call: `cmd_quick` and `start_manager_fork`; its reads: `READS` in `scripts/oc_fork_packet.py`. The guidelines: PROGRAM ENGAGEMENT [ap:FWSV8B]. The Manager\'s side: `NATIVE_RUNTIME` in `scripts/claude_headless/manager.py`.'],
            ],
            fine: [
              '- Refused, with `Nothing started`, for anyone but a Manager (a fork never forks); past 65% of the Manager\'s context (`--allow-high-context` forks anyway, with one ⚠️ line); with 12 forks already live; for a call that already made a fork; and with `--socket`, `--no-wait`, `--timeout`, `--force` or a seat flag. The fallback is a quick worker with the context written into its socket.',
              '- `--variant` sets another thinking level. `--model anthropic/…` (Claude only) sets another model, which costs one full re-read of the conversation. `--login parent|default|LABEL` picks the Claude login.',
              '- A fork may start helpers. It never talks to you, edits no Residue or Board, and steers, seals, resumes or cancels nothing beyond your request.',
              '- **Its session\'s title is still** `Manager-Session-NNN ▸ ⚡ quick fork worker · ‹title›`, and `… ▸ 🚜 forklift · ‹title›` with the hint. Its result page is retitled `🚜 Forklift · …` once it has launched a program.',
              '- With no certain session Dock, or a Workflowy failure, the call makes no result page, and the fork creates its own.',
              '- An OpenCode Manager\'s fork gets the same first message, reads and bell (`oc_manager_fork.start`).',
              '- The held-back reads are saved as `‹fork id›.‹group›.md` beside a receipt; the newest 300 forks are kept.',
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
              'oc.sh ask "[ap:PROG]" --max 540 --when-idle 300 <<\'EOF\'',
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
              ['Where it is written', 'PROGRAM ENGAGEMENT [ap:FWSV8B] (§1 which programs, §3 to know, §4 to tell, §5 to do and the offer, §6 before you report); the fork\'s first message, *What this fork may turn into* (`manager_fork_prompt` in `scripts/oc_seat.py`); ⚡ QUICK PROGRAM [ap:XUWU84], *Follow-ups*; 🚦 PARALLEL PROGRAMS [ap:8TRTVQ] for a program whose current work the request overlaps.'],
            ],
            fine: [
              '- The offer has no code of its own: it is an ordinary `oc.sh ask` with a fixed text, so its 💬 Q&A is filed in the program offered.',
              '- An agent of a program being engaged never uses this page: it asks the boom directly. {{questions/boom-inside|The boom, from inside a program}}',
              '- A running program whose current work the request overlaps gets it relayed by 🚦 PARALLEL PROGRAMS, which lets its Conductor absorb, schedule or decline it.',
              '- Everything here is a guideline, not a requirement: the fork has wide latitude. The `Programs:` lines are the one fixed duty.',
            ],
          },
          {
            id: 'forklift', cat: 'forklift', name: '🚜 A fork that launches: a forklift', toc: '🚜 A forklift', tag: 'your word for a fork that starts a program', cmd: 'oc.sh seat quick --fork-self --forklift',
            in: '"Forklift …", or run, kick off, launch or start a program. Or nothing at all: any fork may launch when the work needs a program.',
            lives: 'The fork prepares and launches: zero, one or several quick programs, or a full program when your words ask for one. Its result page becomes `🚜 Forklift · …`.',
            back: 'Its report: what it started and why, each new program on a `created` line. The program\'s own result comes later, from the program.',
            brief: [
              {title: 'Why we forklift to start a program', lines: [
                '- **Your words go straight in.** You have to explain a program to the Manager anyway, and that explanation is the best source material there is. A [[forklift]] is a copy of that conversation: a straight line from your words to the program, with nothing watered down.',
                '- **It spares the Manager\'s context.** Once a program exists, the program is the source of truth. Setting it up in a fork costs the same as doing it in the Manager, without filling the Manager\'s own conversation.',
                '- **It knows how, and its checks are done for it.** Every fork\'s call gathers the know-how for starting a program and the usual checks as it starts, so a fork never has to look them up round trip by round trip; the forklift hint has it read them in its first batch, so it reads only what this program needs, planned in one go.',
                '- **A quick worker would water it down.** The Manager would have to write it a prompt: an intermediary between your words and the program. Why not avoid it?',
              ]},
              {title: 'Good to know', lines: [
                '- **"Forklift" is your word, not a separate tool.** A forklift is a fork that launched a program, or one you asked to launch one (the call\'s `--forklift` hint). Any fork may launch on its own judgment; the hint only says you asked, so it reads its launch reads at once.',
                '- **None, one or several.** Usually none or one quick program; two or more when the work truly divides; a full program only when your words ask for one. Each new program gets a descriptive name of 4 to 20 words, which the Manager uses with you.',
                '- **It prepares, and it may dig.** It does its own preparation and can read and look things up to set the program up well. Usually that takes 3 to 5 minutes, occasionally 15 to 20.',
                '- **Catch it in time, and it can still be steered.** While it is still preparing, a message from you reaches it: the Manager sends it as a steer (see Messages). You would not usually ask it a question.',
                '- **Its report matters, but it is not the program\'s result.** It is the result of its effort to start the program. It may hold gotchas or details worth reading. The program itself is beyond this Help: programs come in many shapes. For the simplest, see Quick program, below.',
              ]},
            ],
            run: [
              '# one call, in the background: the call itself is the doorbell',
              "oc.sh seat quick --fork-self --forklift --row FORKLIFT.seed_launch --title '‹what›'",
              '# --forklift is only the hint: without it, any fork may still launch',
              '# to be woken by the quick program instead of by the launch, add:  --doorbell program',
            ],
            fields: [
              ['The prompt goes in', 'Nothing is written for it. The conversation up to the call (your request and your go) is the request. After its launch reads, the fork writes each program\'s own records itself, exactly as the Manager would: a quick program\'s job, or everything a full program starts from.'],
              ['The long answer lives', 'Its result page, retitled `🚜 Forklift · ‹title›` once a program it launched has a Conductor (named so from the start with the hint). `oc.sh seat report` saves the report and its short For the human page together. The report gives its [[ROUTE]], a Purpose paragraph for each program it launched, its `Programs:` lines (a `created` line for each new program), the program and worker handles, and any choices, issues, or question for you.'],
              ['What comes back', 'Its final message: the same report, the page\'s handle first. For a forklift the chat copy is nearly the whole report.'],
              ['The doorbell', 'The call, once. Nothing launched, or a full program: it rings when the fork ends, each launch with a `🚀 launched: ‹Conductor id› · ‹root› · full` line. One quick program: by `--doorbell` (by default its report\'s `RING:` line decides). Two or more: once, when the fork ends, with every launch line. {{back/fork-bell|The bell}}'],
              ['Steering it', 'While it prepares: `oc.sh steer "[ap:REPORT]" --sid ‹fork id› --socket "[ap:REPORT]" --rules --record --file …`, where REPORT is its result page. Once it has launched, steer the program\'s Conductor instead.'],
              ['Where it is written', 'The fork\'s first message (`manager_fork_prompt`) and the launch doctrine it reads before any launch (`launch_doctrine`); the bell (`fork_wait`); the retitle (`cmd_report`, by `launched_conductors`): all in `scripts/oc_seat.py`. The overlap rules: 🚦 PARALLEL PROGRAMS [ap:8TRTVQ]. Launching a quick program: ⚡ QUICK PROGRAM [ap:XUWU84], *For the Manager*; PROGRAM ENGAGEMENT [ap:FWSV8B] §5.'],
            ],
            fine: [
              '- Its call gathers the usual checks as it starts (quota, the health of the hosts, programs already running on the same ground), and the fork reads them before it launches. Its ROUTE line says what it did about any overlap: PROCEED (it launched), PROCEED+NOTE (launched, with one spot named for care), STEERED → a program (a running program already owns the subject, so it passed your request to that program\'s Conductor instead), WAITING for a named event (it launches the program with that event as its gate; if the event is far off, it launches nothing), or ASK DAN (two of your requests contradict; it launched nothing and asks).',
              '- A reported STEERED, ASK DAN or far-off WAITING route ends cleanly, with the outcome first. The Manager tells you what happened in one line. Missing Results and unconfirmed launches still need attention.',
              '- **What "forklift" means in every view:** a fork that launched a program, by the `launched_by` its Conductor records, never by a title: the running list (`oc.sh view`), `oc.sh doorbells`, and the App\'s *Forklifts* rows and Running strip. The App sees `launched_by` only on Claude Conductors: a program launched onto an OpenCode Conductor leaves its fork a plain fork in the App.',
              '- The App lists a fork under *Quick workers and helpers*, and under *Forklifts* once it has launched; there are no *Forks* rows of their own.',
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
              ['The doorbell', 'The fork call\'s own ring, as for any fork. It finishes with `oc.sh seat report --no-human`: a boom-only result, no For the human page, its `Programs:` lines naming each program it asked (`engaged … · asked the boom (run ‹id›, 🧾 [ap:…])`).'],
              ['Where it is written', 'The fork\'s first message, *Your report* (`manager_fork_prompt` in `scripts/oc_seat.py`, which states the byte-for-byte rule and `--no-human`); PROGRAM ENGAGEMENT [ap:FWSV8B] §3; THE BOOM [ap:2BZ6DY].'],
            ],
            fine: [
              '- The byte-for-byte copy is the fork\'s instruction, in its first message; the script checks the report\'s shape, not the copy.',
              '- When several programs were asked the same thing, the report gives each answer in full, then the fork\'s own short comparison, marked as its own.',
              '- With no question to draw on, the Manager simply runs a plain boom itself.',
            ],
          },
          {note: '**The forklift is the default.** Ask the Manager to run, kick off, launch or start a quick or a full program and it forks, whether or not you say "forklift", and the fork launches it. The Manager prepares and launches one itself only when you ask it to, or when a fork can\'t take it (the call is refused, or a full program comes too late in the Manager\'s window). Any fork may launch a program on its own judgment; the forklift hint only says you asked for one.'},
          {group: 'Workers the Manager writes for', sub: 'one agent, one result · not programs', cat: 'worker'},
          {
            id: 'quick-worker', cat: 'worker', name: '⚡ Quick worker', cmd: 'oc.sh seat quick',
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
              '# then, in the background, the wait that rings when the worker stops',
              'oc.sh seat wait ‹id› --max 3000',
            ],
            fields: [
              ['The prompt goes in', 'The socket: an Anchor Point the Manager creates in its session Dock before the call, titled `⚡ QUICK · ‹what›`, with the whole prompt as its note. The script writes nothing in Workflowy. It sends one fixed first message that names the socket and any [[Project Map|Project Maps]].'],
              ['The long answer lives', 'In that same socket, under `## Result`, for good. No new Anchor Point is made.'],
              ['What comes back', 'Its final message, and only that one. By its instructions it is "one short summary of what you wrote into the socket", then `done`, `partial` or `failed` and the socket\'s handle. Everything it wrote before was working notes between tool calls; they stay in its history (`oc.sh peek --sid ‹id›`).'],
              ['The doorbell', 'Only a wait the Manager started: a session of its own sends no notice when it stops. `oc.sh seat wait ‹id›` ends then and prints the end of that final message. The wait ending means the worker stopped, not that the job succeeded: read the socket.'],
              ['Where it is written', 'Its standing instructions: `agents/prompts/quick_worker_doctrine.md`, the quick worker doctrine (`QUICK_RULES`), staged to `~/.local/share/opencode-companion/quick-worker/AGENTS.md`. Code: `scripts/oc_seat.py` (`cmd_quick`, `start_quick`, `cmd_wait`).'],
            ],
            fine: [
              '- Without `--no-wait` the start itself waits, up to 540 s.',
              '- `--row CODE` is required when the Manager starts it: what kind of work the session is, for the usage records (`oc.sh stamp --rows` lists every code). A missing or unknown code is refused before anything starts, with every option printed. A helper or a program worker gets its row by default.',
              '- The wait prints the last 1,500 characters of the final message; 20,000 when it is a Manager that waits; `--tail N` sets it.',
              '- The start is refused while another session on the same socket is busy (`--force` overrides).',
              '- Which engine an agent runs on is its Room-recorded `engine` field, not the prefix of its id: a Claude agent (`quick-opus55-…`, `quick-haiku55-…`) runs on Claude Code; any other runs on OpenCode. The engine gives the id (`cc-…`, `agy-…` or `ses_…`).',
              '- A worker starts its own [[helper|helpers]] the same way, with `--parent-seat ‹its own id›`. A helper never starts helpers.',
              '- A Manager wait ends cleanly for stopped, still running (re-arm) or handed over (stop here): read its first outcome line, not just exit 0. Other callers retain 2 still running; real needs attention stays 4 and unknown stays 5.',
            ],
          },
          {
            id: 'subagent', cat: 'worker', small: true, name: '🤖 `manager-quick` subagent', toc: '🤖 Subagent', tag: 'the same worker, run as a child of the Manager\'s own conversation',
            in: '"Use a subagent." Only then: it is never the Manager\'s own choice.',
            lives: 'The Manager writes a socket and runs a child of its own conversation on it, with its own tool rather than a script.',
            back: 'Its final reply, in the completion notice; its `## Result` in the socket.',
            brief: [
              {title: 'When', lines: [
                'Only when you ask for a subagent. The Manager\'s default is the quick worker above: a session of its own, with its own id, that any later Manager can wait on or ask.',
              ]},
              {title: 'What is different', lines: [
                '- It is the simplest to start and to steer: no script, and its completion notice is built in, so there is no wait to start.',
                '- It leaves no record beyond its socket, and on Claude it has no id: `oc.sh ask` cannot reach it afterwards.',
                '- On Claude it runs on the Manager\'s own model, so every child spends Claude quota.',
              ]},
            ],
            fields: [
              ['How it starts', 'By the Manager only, with a tool of its own, not a command. Claude Code: the `Agent` tool with `subagent_type: "manager-quick"` (or `manager-quick-medium`, `-high`, `-xhigh`, `-max` for another thinking level) and `run_in_background: true`. OpenCode: the `subagent` tool with `agent: manager-quick`.'],
              ['The prompt goes in', 'A socket, written by the Manager. The `Agent` call\'s own prompt only names it. No script is involved.'],
              ['The long answer lives', 'In the socket, under `## Result`.'],
              ['What comes back', 'Its final reply: a short completion, delivered in the notice that wakes the Manager. The Manager then reads the socket.'],
              ['The doorbell', 'The completion notice (Claude Code\'s task notification; OpenCode\'s subagent return). A later Manager re-attaches with `oc.sh seat wait --socket "[ap:JOB]"`: for a Claude child it reads the socket every 90 s until a `## Result` or `## PARTIAL` holds still.'],
              ['Where it is written', 'Code: `scripts/claude_headless/quick_agent.py` builds the Claude child\'s definition at every Manager launch, from the quick worker\'s own instructions; on OpenCode, `manager-quick` in `config/agents.toml`, rendered in memory by `agent_catalog` and `prompt_composer`.'],
            ],
            fine: [
              '- It cannot start subagents of its own. Its helpers are ordinary sessions started with `oc.sh seat quick --helper`.',
              '- It is never used inside a program.',
              '- On OpenCode the child is a real `ses_…` session; its model comes from `config/agents.toml` or the `subagent` call.',
            ],
          },
          {group: 'Programs', sub: 'what a fork starts', cat: 'quick-program'},
          {
            id: 'quick-program', cat: 'quick-program', name: '⚡ Quick program', tag: 'generally started by a fork (a forklift)', cmd: 'oc.sh quick',
            in: '"Run it as a quick program", or nothing: a fork starts one when the work needs it.',
            lives: 'A job note, a [[Conductor]] that owns it, and one worker at a time, in a program root of its own that keeps every record.',
            back: 'The Conductor\'s closing message: the outcome and the newest Result\'s handle. The [[📇 Card]] keeps the result.',
            brief: [
              {title: 'What it is', lines: [
                'The shape of programs is beyond this Help. But in the simplest case, a [[quick program]] is a Conductor with one worker: one bounded job, light records, and a Conductor that owns what happens next.',
              ]},
              {title: 'Why it is here: the fork\'s doorbell', lines: [
                'A fork that launches one quick program, started with `--doorbell program`, waits on that program\'s one Conductor and rings at its first stop. So the Manager is woken by the program\'s result, not by its launch.',
                '**The caveat.** A quick program can continue itself: a further worker on the same job (a [[continuation|continuation leg]]), or [[promotion]] to a full program. The bell waits through further legs, because they run inside the same Conductor conversation. But a Conductor that hands over to a successor, when its context is full or after a promotion, stops while the program goes on. So the bell can ring before the work is done. That is part of the nature of a program.',
              ]},
            ],
            run: [
              '# usually run for you by a fork, after its launch reads; the Manager can run it too, in the background',
              '# the words go in files, never in the command\'s quotes: A holds Dan\'s words, P the Purpose',
              'oc.sh quick --parent "‹session Dock›" --title "…" --job FILE --route fresh|scouted|fork --row CODE --authority-file A --purpose-file P',
              '# the doorbell is a wait on the Conductor, not on the worker',
              'oc.sh seat wait ‹Conductor id› --max 3000',
            ],
            fields: [
              ['The prompt goes in', 'A file (`--job FILE`). The script creates the program\'s root, its 📇 Card and the job Anchor Point `⚡ QUICK · ‹title›`, whose note is the job file word for word: it is the contract, the first worker\'s prompt and the place of its result. Then, on the fresh and fork routes, it starts the first worker, and last the Conductor.'],
              ['The long answer lives', 'Under the program\'s root, for good. The first worker writes `## Result` into the job itself; each later leg writes into a new socket beside it. The Conductor keeps the newest one named in the program\'s state record ([[quick_state|`quick_state`]]) and writes the Card\'s Result.'],
              ['What comes back', 'The Conductor\'s closing message: one line with the outcome and the newest Result\'s handle. The wait adds `📌 result [ap:…] · quick_state ‹state› · program [ap:ROOT]`.'],
              ['The doorbell', 'A wait on the Conductor: yours (`oc.sh seat wait ‹Conductor id›`), or the fork\'s `--doorbell program`. It rings when the Conductor\'s conversation stops: no turn running and no background task of its own.'],
              ['The routes', 'Who writes the first worker\'s prompt is the whole difference. `fresh`: a new worker reads the job and chooses its own reading. `scouted`: the Conductor scouts first, adds its findings to the job, then starts the worker. `fork`: the worker is a fork of the Manager\'s conversation (OpenCode Managers only, with `--fork-from ses_…`).'],
              ['Your next request', 'To a program you name, it is a follow-up: a new leg of the same program, even when it is done. To a program a fork chose for you, it is an offer, which its Conductor may decline. {{jobs/fork-programs|Follow-up or offer}}'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84]. Code: `scripts/oc_quick.py`; the bell\'s result line is `quick_result` in `scripts/oc_seat.py`.'],
            ],
            fine: [
              '- One primary worker at a time. When a worker stops with more to do, the Conductor starts the next leg on a new socket, as many legs as the work needs.',
              '- When the rest of the work would be better split, or needs the full procedure, the Conductor promotes the program in place, without asking: same root, same contract, same results.',
              '- `--authority-file A` carries your launch words (a file; `--authority` stays for a short line): who asked for it, in which session, and when.',
              '- `--row CODE` is required: the job\'s kind of work, for the usage records, which the Conductor passes on to the workers it starts.',
              '- A worker asks its Conductor with `oc.sh ask "[ap:PROG]" --when-idle 300` (a Conductor in the middle of a turn is waited for, up to five minutes). The Conductor asks the Manager with `oc.sh steer --manager --asks`.',
              '- A quick program takes no second job: a new job is a new program. Your next request to the same program is a follow-up, which continues it as a new leg, even when it is done.',
              '- A fork names each program it starts with a descriptive phrase of 4 to 20 words, on a `created` line of its report; the Manager uses that phrase with you.',
            ],
          },
          {group: 'Inside a program', sub: 'its Conductor\'s tools, shown for the larger picture', cat: 'program-worker'},
          {
            id: 'program-worker', cat: 'program-worker', name: '🧭 Program worker', cmd: 'oc.sh seat dispatch',
            in: 'Nothing: the program\'s Conductor starts it, not you.',
            lives: 'The Conductor writes a socket inside the program and starts a worker on it, then waits in the background.',
            back: 'To the Conductor: its final message. Its `## Result` stays in the socket, under the program\'s root.',
            brief: [
              {title: 'A cue into the larger picture', lines: [
                'Workers also run inside programs, started by the program\'s Conductor, not by you. A full program has many shapes: [[unit|units]], waves, independent checks, each with workers of its own. A quick program starts with one worker and may go on to use several, one after another, and its Conductor knows how to promote it to a full program.',
              ]},
            ],
            run: [
              '# the Conductor writes the socket, then:',
              'oc.sh seat dispatch --agent ‹agent› --socket "[ap:S]" --program "[ap:PROG]" --no-wait',
              'oc.sh seat wait ‹id› --max 3000',
            ],
            fields: [
              ['The prompt goes in', 'The socket, written by the Conductor before the call. The first message is fixed: read the Primary Worker Clause (the standing instructions every program worker reads), then read the socket and follow it exactly.'],
              ['The long answer lives', 'In the socket itself, under the program\'s root.'],
              ['What comes back', 'Its final message, to the Conductor. The Conductor judges the work from the socket, never from the message.'],
              ['The doorbell', 'Not you: the Conductor\'s own background wait on the worker.'],
              ['Where it is written', 'The Primary Worker Clause and the Conductors\' pages ({{cd-how|🎼 Conductors}}). Code: `scripts/oc_seat.py` (`cmd_dispatch`, `dispatch_prompt`).'],
            ],
            fine: [
              '- `--lead` starts a [[lead seat]]: a worker that may run helpers of its own.',
              '- The agent must be one registered for program work; a quick worker\'s agent is refused.',
              '- A Claude agent runs on Claude Code, any other on OpenCode; the engine comes from the Room-recorded `engine` field, never from an id prefix.',
            ],
          },
          {
            id: 'follow-up', cat: 'follow-up', name: '↩ Follow-up', tag: 'more work for an agent, or a program, that already knows the ground', cmd: 'oc.sh seat resume',
            in: 'Usually nothing: a Conductor sends it to one of its own workers. The Manager can, for more on the same ground.',
            lives: 'One more message to an idle agent, in its own conversation: read this new socket. It keeps everything it already read and did.',
            back: 'The follow-up\'s final message, to the sender\'s wait; its `## Result` in the socket it named.',
            brief: [
              {title: 'What it is', lines: [
                'One more message to an agent that has finished and sits idle, in its own conversation: it is told to read a new socket and follow it. It suits a small next step on the same ground: a correction, one more check, an extra feature. No warm-up and no re-reading.',
              ]},
              {title: 'When a fresh agent is better', lines: [
                'When the next step is large, needs a different role, or needs independence (an auditor must never be the agent that did the work). And when the agent\'s context is too full: the call then refuses.',
              ]},
              {title: 'A program, rather than one agent', lines: [
                'More work for a running program goes to its Conductor. While a Conductor is live, the Manager steers it (see Messages). When none can continue, `oc.sh launch "[ap:PROG]" --resume --authority-file A --model …` seats the next Conductor, which takes the next number in the program\'s [[registry]] and carries on from its records.',
              ]},
            ],
            run: [
              '# write the new socket first, then:',
              'oc.sh seat resume ‹cc-… | ses_…› --socket "[ap:NEXT]" --no-wait',
              'oc.sh seat wait ‹id› --max 3000',
            ],
            fields: [
              ['Who sends it', 'Usually a program\'s Conductor, to one of its workers. The Manager can too. It reaches any idle agent that is not a Manager: a program worker, a quick worker, a helper, a fork.'],
              ['The prompt goes in', 'The socket named with `--socket`: a new one for a further job, or the same one to finish an interrupted piece. The message itself is fixed: "FOLLOW-UP from your conductor … Your earlier work is above; the socket named here is this run\'s instruction."'],
              ['The long answer lives', 'In the socket the follow-up named. A further job never reports in the agent\'s first socket.'],
              ['What comes back', 'Only the follow-up\'s final message, to the sender\'s wait.'],
              ['How it is recorded', 'The script writes nothing in Workflowy; it only stamps the message as a follow-up. The Conductor notes the new socket and the agent\'s id in the program\'s state record ([[ConductorState]]; in a quick program, [[quick_state|`quick_state`]]).'],
              ['Not your follow-up to a program', 'Your next request to a quick program is a `↪ Follow-up` note under its job, delivered by a steer: {{cd-reach/cd-r-followup|A follow-up}}. A question for a fork that already handled something similar is an ask: {{later/fork-again|The same fork again}}.'],
              ['Where it is written', 'FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053], the agent\'s side. Code: `scripts/oc_seat.py` (`cmd_resume`, `follow_up_prompt`).'],
            ],
            fine: [
              '- Refused for a busy agent: wait for it first.',
              '- Refused (exit 3) for an agent at or past its context target, its model\'s `land_by` in the one table of targets (`CONTEXT_PROFILES` in `plugins/context-status.ts`, mirrored on CAST [ap:DDXU5A]): today 65% of its window for Claude and most models, 70% for GPT-6, 90% for Grok. It says not to resume that agent, and to start a fresh one with the rest of the work as its task. `--force` sends anyway.',
              '- Refused for a Manager conversation, and for a conversation already [[trimmed]] to History (it is simply not found).',
              '- Without `--no-wait` the call itself waits, up to 540 s, and prints the final message\'s last 1,500 characters.',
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
          '**What wakes the Manager is the fork\'s bell:** the call itself, ringing once when the fork is done, or, when it launched one quick program, when that program stops. The Manager reads the report and tells you what came of it. A job\'s last message is a summary of its page: the report itself is the record.',
        ],
        cards: [
          {cat: 'forklift', title: '📋 The report', lines: [
            'On the fork\'s result page: what it did and why, the answer in the words of whoever gave it, what it created, and what is owed to you. Beside it, a short For the human page that stands alone.',
          ]},
          {cat: 'quick-program', title: '🗂️ Every program, by name', lines: [
            'One `Programs:` line for each program the fork touched, with its handle and the phrase you will know it by. A report without them is refused before anything is written.',
          ]},
          {cat: '', title: '🔔 The bell', lines: [
            'One bell for every fork. It rings once: when the fork is done, or when the quick program it launched stops. Still running at its limit, it prints the line that re-arms it.',
          ]},
        ],
        items: [
          {group: 'The report', sub: 'saved once, read by the Manager, kept for good', cat: 'forklift'},
          {
            id: 'fork-report', cat: 'forklift', name: '📋 The report', cmd: 'oc.sh seat report',
            in: 'Nothing: the fork writes it when it is done.',
            lives: 'The fork saves its report and its For the human page together, onto the result page the call made for it.',
            back: 'Its final message: the page\'s handle, then the report. The Manager reads the page and tells you.',
            brief: [
              {title: 'What it holds, in order', lines: [
                '- the result page\'s handle;',
                '- `ROUTE: …` and one sentence comparing it with what else is running;',
                '- `Worker: ‹fork id› · fork of Manager-Session-NNN (…)` (`forklift of` when the call carried the hint): the id the Manager uses to ask it again;',
                '- a Purpose paragraph for each program it launched;',
                '- the `Programs:` lines;',
                '- a line `For the human →`, linking the page for you;',
                '- the rest: what it did and why, the answer in the words of whoever gave it, **Records** (every handle and run id it made or used) and **Owed** (each program\'s question to you, your decisions, work it could start and did not);',
                '- a `RING:` line, last, when its launch doctrine asks for one.',
              ]},
              {title: 'The For the human page', lines: [
                'Short, and it stands alone: what the fork did or found, each program it created by its phrase, and anything you must decide. The Manager quotes it and links it to you. `oc.sh human "[ap:RESULT]"` prints it again whenever you want it.',
              ]},
            ],
            run: [
              '# inside the fork, last: both files written first, in one Bash call',
              'oc.sh seat report --receipt "[ap:RESULT]" --title "‹title›" --human-file ‹human file› --report-file ‹report file›',
              '# a fork boom: its boom\'s output already appended byte for byte, no human page',
              'oc.sh seat report --receipt "[ap:RESULT]" --title "‹title›" --no-human --report-file ‹report file›',
            ],
            fields: [
              ['The prompt goes in', 'Nothing: it is the fork\'s own last step.'],
              ['The long answer lives', 'On the result page: the command appends the report below the page\'s first line, creates its one `🗣️ For the human` child (tagged `prog-human`) with a `Full record →` link back, and fills that child\'s handle into the report\'s `For the human →` line.'],
              ['What comes back', 'Exactly the command\'s output, as the fork\'s final message, under 20,000 characters: the page\'s handle first, then the report from `ROUTE:` on. The bell prints it.'],
              ['Refused', 'A report that does not start with `ROUTE:`; without `--no-human`, one with no human page or not exactly one `For the human →` line; and one with no `Programs:` line followed by a `- ` line: "the fix is one line under `Programs:`: `- none · ‹why›`. Nothing was written."'],
              ['The retitle', 'When a program the fork launched has a Conductor (by the `launched_by` it records, from the `Worker:` line\'s id), the page is renamed `🚜 Forklift · ‹title›`, its handle and tags kept. It comes last, and a failure is one ⚠️ line, never a failed report.'],
              ['Where it is written', 'The fork\'s first message, *Your report* (`manager_fork_prompt`); the command: `cmd_report` and `PROGRAMS_BLOCK` in `scripts/oc_seat.py`. PROGRAM ENGAGEMENT [ap:FWSV8B] §7. The Manager\'s side: *What comes back* in `NATIVE_RUNTIME`, `scripts/claude_headless/manager.py`.'],
            ],
            fine: [
              '- The result page starts with one stub line naming the fork (`Created by …`). Only that line, after the fork has ended, means it stopped before reporting.',
              '- A fork whose room was too short for the job says so here: what it left out, the fresh worker it handed the job to (with that worker\'s wait line), or that it gave the job back to the Manager. {{jobs/fork|First, your room}}',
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
                'A fork may start quick programs you never named. Without a line for each, the Manager would not know they exist, and neither would you. So the one fixed duty of every fork is this block, and the report command refuses a report without it.',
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
              ['The prompt goes in', 'Nothing: the fork writes it, below the Purpose paragraphs and above `For the human →`.'],
              ['The long answer lives', 'In the report, and in the Manager\'s table of program phrases (`🏷️ Program phrases in use · Manager-Session-NNN`), which its Residue points at.'],
              ['What comes back', 'One line a program. A fork asked again ends its reply with its own `Programs:` lines too.'],
              ['The phrase', 'A program you named keeps the phrase you have been using. A program the fork created gets a descriptive name of 4 to 20 words: the Manager uses it with you.'],
              ['Where it is written', 'PROGRAM ENGAGEMENT [ap:FWSV8B] §7; the fork\'s first message, *Your report*; the refusal: `PROGRAMS_BLOCK` and `cmd_report` in `scripts/oc_seat.py`. The Manager\'s side: *What comes back* in `NATIVE_RUNTIME` (`scripts/claude_headless/manager.py`): "Add every program on its `Programs:` lines to your phrase table at once."'],
            ],
            fine: [
              '- A line is the record of what happened, not a plan: a program offered and declined is a `declined` line, with what the fork did instead.',
              '- A fork whose room was too short, and which touched no program, writes `- none · ‹why›`.',
            ],
          },
          {group: 'The bell', sub: 'one bell for every fork', cat: 'forklift'},
          {
            id: 'fork-bell', cat: 'forklift', name: '🔔 The bell', tag: 'the call itself, ringing once', cmd: 'oc.sh seat wait --fork ‹id› --max 3000',
            in: 'Nothing: the Manager runs the call in its background, and that is the bell.',
            lives: 'The call watches the fork. It rings once: when the fork is done, or, for one quick program it launched, as the report\'s `RING:` line or `--doorbell` says.',
            back: 'The fork\'s final message, and a `🚀 launched:` line for each program it launched.',
            brief: [
              {title: 'When it rings', lines: [
                '- **The fork launched nothing** (whatever its ROUTE): when it ends, with its final message.',
                '- **One full program:** at its launch, when the fork ends.',
                '- **One quick program:** by `--doorbell`. The default, `auto`, follows the report\'s last line: `RING: NOW · why` rings when the fork ends; `RING: AT END · why` waits for the program to stop, then rings with the fork\'s report first and the Conductor\'s closing message after it. `launch` rings now; `program` waits for the program\'s stop.',
                '- **Two or more programs:** once, when the fork ends, with every launch line.',
              ]},
              {title: 'What its outcome means', lines: [
                'Ended with its own report: exit 0. A reported STEERED, WAITING or ASK DAN route ends cleanly too, with the outcome first. No report: needs attention (exit 4). Still running at its limit: it prints the line that re-arms it (exit 2; 0 for a Manager). Handed over to a newer Manager: 9.',
              ]},
            ],
            run: [
              '# the call itself is the bell; past its 3,000 s it prints the re-arm:',
              'oc.sh seat wait --fork ‹fork id› --max 3000',
              '# with the doorbell choice kept, when one was asked:',
              'oc.sh seat wait --fork ‹fork id› --doorbell program --max 3000',
            ],
            fields: [
              ['The prompt goes in', 'Nothing. `--doorbell none|auto|launch|program` on the call picks when it rings; `none` returns as soon as the fork has started.'],
              ['The long answer lives', 'On the fork\'s result page. The bell carries the final message, not the page.'],
              ['What comes back', 'The fork\'s final message, up to 20,000 characters, then a `🚀 launched: ‹Conductor id› · ‹root› · quick|full` line for each launch; with `RING: AT END` or `--doorbell program`, the Conductor\'s closing message after it.'],
              ['While the inbox covers', 'A fork that waits for its quick program\'s end claims that stop from the [[inbox agent]] and brings it with its report. The stop counts as delivered only once its text is in the Manager\'s conversation; otherwise the inbox\'s batch carries it. Without a covering inbox, `auto` rings when the fork ends. {{doorbells|Doorbells}}'],
              ['Where it is written', '`fork_wait` in `scripts/oc_seat.py` (`forklift_wait` is the older name); the bell table of the contract [ap:NO3P6I] §2.7; the Manager\'s side: *The call is the doorbell* in `NATIVE_RUNTIME`, `scripts/claude_headless/manager.py`.'],
            ],
            fine: [
              '- `--forklift ‹id›` is the older spelling of the re-arm. Once the bell has moved to a Conductor, the re-arm is a plain wait on that Conductor.',
              '- A Conductor the fork created that never started, with none that did, is needs attention (exit 4).',
              '- `oc.sh doorbells` lists every fork still at work with its re-arm line.',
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
              'oc.sh ask ‹fork id, from its report\'s Worker: line› --max 540 --when-idle 300 <<\'EOF\'',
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
              '- A fork\'s own page names the line to use: `oc.sh view "[ap:RESULT]"` ends with `oc.sh ask ‹fork id› --max 540 --when-idle 300`.',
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
              '- The same question within the hour is answered from the stored result; `--refresh` asks again. Fork result pages come from one cached search of the Manager Sessions, renewed every six hours (`--refresh` renews it).',
              '- The finder comes from the `helpers` seat ladder on [ap:UM3CSW] (the coldest open DeepSeek subscription pool by posture room, or its `company_facing` order under `--no-chinese`; `--find-agent AGENT` or `OC_VIEW_FIND_AGENT` overrides rung 0). A search takes from one to about ten minutes. Finding nothing on a question that matters: once more with `--find-agent quick-opus55-high`.',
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
            '`oc.sh view "[ap:PROG]" --asked` lists every question asked about a program, by anyone; `oc.sh view --answer RUN` reads one, exactly as stored. No model, nothing built.',
          ]},
        ],
        items: [
          {group: 'Ask an agent', cat: 'ask'},
          {
            id: 'ask', cat: 'ask', name: '💬 Ask', cmd: 'oc.sh ask',
            in: '"Ask the Conductor of the paging work why it stopped", or a follow-on for a fork that already did the work.',
            lives: 'The question goes into that agent\'s conversation once its turn has ended. It answers in chat; its work is unchanged.',
            back: 'The whole answer: every message of the agent\'s turn, the last marked final. A word-for-word [[💬 Q&A]] is filed too.',
            brief: [
              {title: 'What it is for', lines: [
                'A question to an agent that already holds the context: usually one that has finished its job (a quick worker, a fork, a forklift), or a program\'s Conductor. It changes nothing in the agent\'s job.',
              ]},
              {title: 'Only when the agent is free', lines: [
                '`ask` never puts a question into a turn in progress. An agent in the middle of a turn is refused before anything is sent, with three ways forward: the same command with `--when-idle 300`, ready to run (it waits up to five minutes for the turn to end, then sends); asking its Conductor to pass the question on; or reading its history.',
                'An agent whose turn has ended but which still waits on background tasks of its own (a Conductor waiting on its worker) is free: it is asked at once.',
                'Why: a question slipped into a running turn competes with the work in hand, and its answer cannot be told apart from that work.',
              ]},
              {title: 'Why every message is taken', lines: [
                'Here the answer *is* the chat. An agent often writes part of an answer, makes a tool call, and goes on. So `ask` takes every message of the [[turn]] the question opened, each under a short label: `assistant message 0`, `assistant message 1`, …, `assistant message final`. A tool result, or a background task finishing inside that turn, is a step of it, not its end.',
              ]},
            ],
            run: [
              'oc.sh ask ‹cc-… | ses_… | "[ap:SOCKET]" | "[ap:PROG]"› --max 540 <<\'EOF\'',
              'Your question.',
              'EOF',
              '# an agent in the middle of a turn is refused; add --when-idle 300 to wait up to five minutes for it (a worker asking its Conductor always does)',
            ],
            fields: [
              ['Who can be asked', 'Any agent that is not a Manager and still has its conversation, once its turn has ended: a quick worker, helper, fork or forklift, finished ones included; a program worker; a Conductor (`"[ap:PROG]"` means the program\'s current Conductor). A socket\'s handle means the newest session on that socket.'],
              ['Who can ask', 'Anyone. The question is labelled with who really asks, from the asker\'s own session, never from a flag: a Manager\'s reads `Dan\'s question (relayed by Manager-Session-NNN).`; anyone else\'s reads `Question from ‹who› (not Dan).`'],
              ['The prompt goes in', 'The question, on stdin (a quoted heredoc) or with `--file F`. The script puts its fixed words in front: a question only; answer it here, in chat, in a few sentences or more if the question needs them, not in an Anchor Point; it changes nothing in your job.'],
              ['The long answer lives', 'In the call\'s output, whole. The script also creates a `💬 Q&A · ‹first words›` Anchor Point the moment the question is sent, and fills it in with the answer, word for word. Its last output line names it.'],
              ['What comes back', 'The answer itself: every message of the turn the question opened, oldest first, labelled when there are several. One header line says who answered and how long it took.'],
              ['The doorbell', 'The call\'s own end. Run in the background, it wakes the caller with the whole answer in its output.'],
              ['Where it is written', 'Code: `scripts/oc_ask.py` (`ask`, `send_claude`, `send_opencode`, `combined`, `check_answer`, `context_guard`; where the Q&A goes: `qa_home`, `asked_from_outside`, `write_pointer`). THE SIDE CHANNEL [ap:RIXJ62], who may reach whom.'],
            ],
            fine: [
              '- With nothing sent, an agent in the middle of a turn gives a proven Manager a clean deferred outcome (exit 0); other callers retain exit 4 and `⛔ REFUSED: ‹id› is in the middle of a turn. Nothing sent.`, then the three ways forward. Other refusals stay non-zero: a Manager (Managers are steered: see Messages); a conversation already [[trimmed]] to History; a Claude `manager-quick` child, which has no id to ask; a Claude session the host has lost sight of.',
              '- `--when-idle SECONDS` looks every 2 s, within `--max`, and sends the moment the turn ends; if it never does, the same refusal. So the refusal\'s ready-to-run line also raises `--max` to at least 540: up to 300 s for the turn, the rest for the answer. A Conductor has no one to relay for it: wait for it, or read its history.',
              '- An agent near the end of its context: at its handoff line (60% of its window for Claude and most models) one ⚠️ line, then it sends; at its land-by line (65%; 70% for GPT-6, 90% for Grok) it refuses (exit 4), because an answer cut off mid-turn is what this guards against. `--force-context` sends anyway.',
              '- `--check-answer` (the boom\'s agents always pass it): when the question may have landed in a running turn, or other work has come in since, an [[answer checker]] looks every five minutes and takes the answer once the agent has finished it, with a line naming the `--wait-on` for its later messages. `--check-model` chooses its model (default Claude Haiku 5.5 at xhigh).',
              '- A finished Claude agent whose process has ended is resumed, under the same id, to answer.',
              '- An answer over 40,000 bytes prints its first 4,000 characters and the path of a file holding all of it. The 💬 Q&A still holds the whole answer.',
              '- **Where the Q&A goes.** An asker outside the program it asks (a Manager\'s fork, another program\'s agent, a quick worker or one of the boom\'s own agents, none of which belongs to that program) has its Q&A filed **in that program**: under the asked session\'s socket, else the program\'s [[📁 Working notes]] (else its root). One line `💬 Q&A [ap:…] · asked [ap:PROG] · "‹first words›"` is added once to the asker\'s own result page or socket, and the call\'s footer names it. Otherwise: under the asker\'s own socket (a worker asking its Conductor); else a fork\'s own result page; else the target\'s socket; else the program\'s Working notes; else the asking Manager\'s session Dock. A Manager asking into a program also gets a one-line `💬 Q&A pointer` in its session Dock. `--no-record` writes none.',
              '- **The offer travels as an ask.** A fork offering your request to a program it chose asks that program\'s Conductor with a fixed text beginning `Offer from fork`, so its Q&A is filed in the program offered. {{jobs/fork-programs|The offer}}',
              '- **A fork can be asked again** by its id, from its report\'s `Worker:` line. {{later/fork-again|The same fork again}}',
              '- At once it prints `📨 sent …` with a `--wait-on` line. A proven Manager gets a clean exit for answered, not yet or a typed mid-turn deferral: read the outcome and re-arm only when needed. Other callers retain 0 answered, 2 not yet and 4 busy. Other refusals or real needs attention stay 4; unknown stays 5. Never resend a sent question.',
              '- On OpenCode the question is queued, so a turn that began a moment before finishes first. On Claude, once the host has been restarted with this change (its health then shows `send_only_if_idle`), the host checks and sends in one step, and a turn that begins anyway also finishes before the question is read. The rare question that lands inside a turn all the same: see Edge cases.',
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
              ['What it is handed', 'The program\'s own records (its [[packet]], earlier-record Docks included) behind the always-read [[frame]]: the 📇 Card whole, the SkyView, the current Briefs.', 'The same records behind the same frame. Its agents also get the [[references block]] (what the program\'s settings and DECISIONs name outside it), an index of the program\'s sessions, your question and its thread.'],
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
              ['The prompt goes in', 'Nothing: no question, and no socket. The boom builds the writer\'s prompt itself, from the program\'s own records (its [[packet]], [[earlier-record Dock|earlier-record Docks]] included) behind the always-read [[frame]]: the 📇 Card whole, the SkyView and the current Briefs. Up to about 300K tokens the writer reads the whole program; over that, a [[gatherer]] (from the `boom_gatherers` ladder) first selects about 450K; never more than 700K. Every stage of it: *The boom, stage by stage*.'],
              ['The long answer lives', 'In the command\'s output, and in the boom\'s cache on disk, where a program\'s newest standing account is always kept. A question\'s answer is kept for good, and as a `🧾 Answer` node (under each `--keep-under` socket, else the run\'s own `🧰 Boom answer` socket).'],
              ['What comes back', 'For each program: its Card, its Conductors\' newest words and its busy sessions, then the account. The account is the sealed writer\'s one reply, whole.'],
              ['The doorbell', 'With `--wait`, the call returns with the finished account in its output. Past the wait it exits 2 and prints a `--wait-on RUN` line: run that to keep waiting.'],
              ['Where it is written', 'THE BOOM [ap:2BZ6DY]. Code: `scripts/oc_view_summary.py` (`summarize_rows`), `scripts/oc_view_run.py` (`observe`).'],
            ],
            fine: [
              '- The writer is Claude Opus 5.5 at high by default (`--summary-model`; refused beside a question, which never calls it).',
              '- A cached account shows at once, with the last hour\'s Conductor messages appended, while a new one is built behind it. `--refresh` forces a rebuild.',
              '- Looking again shows the stored account, with no model call, while nothing in the program has changed; changes in its records buy at most one new account an hour.',
              '- On a program too big to read whole, the gatherer\'s own socket, `🔬 Boom research · ‹program›`, appears in the session Dock of the Manager who asked (in tool mode, at every question). It holds the gatherer\'s brief, never the answer. The gatherer may ask the program\'s current Conductor, and that question is recorded as a 💬 Q&A. Both modes share the `boom_gatherers` seat ladder on [ap:UM3CSW] (walled families skipped up front; `--research-agent AGENT` or `OC_VIEW_RESEARCH_AGENT` overrides rung 0); `--no-chinese` uses the ladder\'s `company_facing` order and starts only allow-listed non-Chinese providers.',
              '- What that gatherer is handed: the frame inline in its first message, as the writer gets it; then, for the gatherer alone, the [[references block]] and the packet\'s [[table of contents]]; and the whole packet as a file. The writer gets the frame and the gatherer\'s selection, never the references or the table: it has no tools to follow them.',
              '- `--no-summary` leaves the account out: everything else in the block, at once, with no model (the No-summary boom, next).',
              '- A Manager\'s own foreground wait stops at 30 s: it runs every verbose boom in the background.',
              '- Without `--wait`, while an account is still being built, the call makes a `⏳ Boom wait · ‹program›` marker in the Manager\'s session Dock and prints the wait that rings when it is ready. The marker never holds the account: rerun the same view to read it.',
            ],
          },
          {
            id: 'no-summary-boom', cat: 'boom', name: '📋 No-summary boom', tag: 'the verbose boom without its account: instant, no model', cmd: 'oc.sh view -v --no-summary',
            in: '"What moved in the last hour?", "What is its Conductor doing right now?"',
            lives: 'The verbose boom with the account left out, read straight from the sessions and the records: no model, nothing written or kept.',
            back: 'For each program: its [[📇 Card]], whole (the very short summary every program keeps), its Conductors\' newest words and latest tool call, its busy sessions. No account.',
            brief: [
              {title: 'Why so much in so little: the card', lines: [
                'The heart of each block is the program\'s [[📇 Card]], printed whole: a very short summary that is already built into every program. It has four short fields, kept with `oc.sh card`: **Purpose** (a paragraph), **Progress** (its Conductor\'s one-line rough estimate), **Result** (a paragraph) and **Owed** (a few one-line items). Each field draws a warning past 700 characters and is refused past 1,400, so the card stays short by design. It is not the program\'s root note, which can run to hundreds of KB (Sample Swarm\'s is about 197 KB). Each paragraph prints as one line, so a line can run to about 1,000 characters.',
                'The card is read from the engine\'s own records (`prog.cards` in `engine.sqlite3`), and its Workflowy note is a one-way copy of them: a hand edit to that note changes nothing, and the next write puts it back. Each Owed item is a typed record, not a sentence — owners (`--owed-owners`), a kind and an urgency — so *Needs you* counts the open items that carry Dan, while an item owed only to the Manager or a Conductor stays on the card and never moves the program.',
              ]},
              {title: 'What it is', lines: [
                'The verbose boom with the account left out: everything else it shows, read straight from the sessions and the program\'s own records. No model is called, no agent is started or asked, no account is shown or built. So it comes back in seconds, every time, for every program at once.',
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
              ['What it shows', 'One line per program active in the window (48 hours, or `--since`), running ones first, as the compact boom lists them. Each running or needs-you program (with `--all`, every one; or each program named) opens into a block: its line; its records line (SkyView, the newest Briefs, its [[policy|settings]], a quick program\'s job and state, its seal; `unknown` when the root note is too big to read cheaply); its 📇 Card (Purpose, Progress, Result, Owed: four short fields, printed whole, not the root note); the current Conductor\'s five newest messages, and every message of its newest round, with its latest tool call; the previous Conductor\'s closing turn, ending with its handoff message; and up to eight busy sessions, each with its newest line.'],
              ['Where it comes from', 'The sessions\' own histories (OpenCode\'s database, Claude Code\'s transcripts) and live states, the local Card, seal and star stores, History\'s list of programs, and one read of each shown program\'s root note from the Workflowy daemon\'s cache, never a live read.'],
              ['The long answer lives', 'Only in the output. Nothing is written, cached or pushed to the Markdown modal.'],
              ['What comes back', 'Those blocks, each message cropped to its first and last 350 characters around a `… [middle cropped] …` mark (the handoff message to 700 and 900; a short message prints whole): about 1,500 to 2,500 tokens a program, however big the program. No account, and no last-hour appendix: that belongs to the account.'],
              ['What it costs', 'Seconds (measured: 8 to 10, the session reads). No tokens, no quota, no agent woken.'],
              ['The doorbell', 'Nothing to wait for: it returns in seconds.'],
              ['Where it is written', 'Code: `scripts/oc_view_now.py` (`build_now`, `program_detail`, `program_block`).'],
            ],
            fine: [
              '- `--no-summary` needs `-v` to mean anything: on the compact list it changes nothing, since that never calls a model.',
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
                '- **Then the [[answering agent]]** (from the `boom_answerers` seat ladder on [ap:UM3CSW], Claude Opus 5.5 at xhigh by default), a fresh one for every question. Its first message already holds the always-read [[frame]] (the 📇 Card whole, the [[SkyView]] and the current [[Brief|Briefs]]), the [[references block]] (what the program\'s settings and its DECISIONs name outside it), an [[other-sources index]] of the program\'s sessions, the records (whole, or the gatherer\'s selection; the [[earlier-record Dock|earlier-record Docks]] that archiving cut out of a long program included, as for the standing account), and the gatherer\'s hand-off. It looks further only where the answer turns on it (Workflowy, the code through [[Project Map|Project Maps]], [[Slice Catalog|Slice Catalogs]] and `beacon.snippet`, files, session histories), only ever reading, and writes by the sealed writer\'s own rules.',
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
              ['The long answer lives', 'The output, and a record kept for good (`oc.sh view --answer RUN` prints it; `oc.sh view "[ap:PROG]" --asked` lists every question asked), with its `🧾 Answer` node: under each `--keep-under` socket, else the run\'s own `🧰 Boom answer` socket. What it was built from ages out after seven idle days.'],
              ['What comes back', 'The whole answer from the answering agent\'s `answer.md` file (labelled partial, with `unchecked.md` shown verbatim if written, or with the typed incomplete category if the turn ended on attention or gone).'],
              ['What it costs', 'Measured on real questions: the answering agent about 0.01 to 0.02 points of a Max login\'s week; the gatherer about 0.2 to 0.5 points of the Grok pool, where 100% is a hard stop. Ten questions a day: about 0.1 to 0.2 of a Claude point and 2 to 5 Grok points. Each ask also wakes the agent asked, which rewrites its prompt cache once (often 200K to 400K tokens), on its own subscription.'],
              ['The doorbell', 'With `--wait`, the call returns with the answer in its output. Past the wait it exits 2 and prints a `--wait-on RUN` line, which keeps the size and every choice: run that, never the question again.'],
              ['Where it is written', 'Specification: [ap:GMOCN3]; asked again, the [[delta]]: B3\'s record [ap:RBFGIX]. Code: `scripts/oc_view_answer.py` (the answering agent), `oc_view_research.py` (the gatherer), `oc_view_story.py` (the packet, the frame, the table of contents), `oc_view_sources.py` (the references block and the index), `oc_view_run.py` (the build), `oc_view_summary.py` (the question selector: `combine_questions`), `oc_view_cache.py` (asked again: `question_action`).'],
            ],
            fine: [
              '- Each agent and model has its own flag, which wins over its environment twin: `--answer-agent` (`OC_VIEW_ANSWER_AGENT`, else the `boom_answerers` ladder on [ap:UM3CSW]) · `--research-agent`, the gatherer (`OC_VIEW_RESEARCH_AGENT`, else the `boom_gatherers` ladder on [ap:UM3CSW]) · `--helper-agent`, the gatherer\'s helpers (`OC_VIEW_HELPER_AGENT`; CAST\'s default, `quick-ds41go-flash`) · `--combiner-model`, the question selector (`OC_VIEW_COMBINER_MODEL`; `claude-opus-5-5:xhigh`) · `--check-model`, the answer checker in the agents\' asks (`OC_VIEW_CHECK_MODEL`; `claude-haiku-5-5:xhigh`). An unknown agent warns and takes the ladder; a model that is not Claude is refused for the sealed calls.',
              '- Refused, in one line: a question with no program named, or several (a question goes to one program), `--tools` with no question (the standing account needs no tools), a handle after `--tools` (an invalid size), and `--summary-model` beside a question (that names the standing account\'s writer, which a question never calls). `--answer-agent`, `--helper-agent`, `--combiner-model` and `--check-model` belong to a question and are refused without one. `--no-summary` wins: nothing runs.',
              '- The size is a cost knob, not part of the question: a stored answer is shown whatever size is asked, and names the size it was built at; asked again after its hour at a larger size, it is rebuilt in full rather than brought up to date; `--refresh --tools 300K` asks again, bigger, at once. An older answer to the same words, written without tools, is stored apart and only ever stands in.',
              '- **The earlier questions it brings ([[thread]]):** the program\'s newest ten questions, from every asker, each marked by who asked, are read whole, with their answers, by one call on Opus 5.5 at xhigh (the question selector), in the foreground, before anything starts. It returns the question this one repeats or nearly repeats (`base`) and every other whose answer *looked into* what this one asks (`related`); a mere mention never counts, an explicit reference always does. Both travel whole to the agents. Past 80K tokens over the ten, no call is made and the gatherer chooses. Up to 40 older questions are offered to the gatherer one line each, so nothing asked is out of reach. `--standalone` is accepted and ignored: every question joins the program\'s shared history.',
              '- **Its sockets.** `🔬 Boom research · ‹program›` (the gatherer\'s) and `🧰 Boom answer · ‹program›` (the answering agent\'s) appear in the session Dock of the Manager who asked. Each holds its agent\'s brief. With no `--keep-under`, the answer\'s `🧾 Answer` node is written beneath `🧰 Boom answer`.',
              '- **What it writes in the program:** only the 💬 Q&As of its asks. The boom\'s agents belong to no program, so each of their asks is filed in the program asked (under the asked session\'s socket, else its 📁 Working notes), with one pointer line in their own socket; a [[chained ask]] leaves the Conductor\'s own 💬 Q&A under the asked worker\'s socket. It changes nothing else there. The question history itself is kept on disk, outside Workflowy. While one of the program\'s agents answers, the program looks busy (a seal attempted then refuses).',
              '- Seat lifecycle and fallbacks: seats are chosen once up front from their ladders on [ap:UM3CSW] (`boom_gatherers`, `boom_answerers`, `helpers`), skipping walled families (no open rung starts nothing); a Claude answerer keeps its Max quota precheck (at 97% or more it fails and waits an hour). Success is decided from the typed turn end and consumed deliverable (manifest, `answer.md`, or finder lines), never error wording: a clean missing deliverable nudges the same seat once when its backend supports follow-ups, otherwise the next open rung is tried once (at most two seats per role).',
              '- On a company-facing program (rule:no_chinese), and with `--no-chinese`: no Chinese model anywhere, helpers `quick-haiku55-high` only, no web lookups. Elsewhere the agents may look up public references on the web, never with the program\'s content in the query.',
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
            lives: 'The boom\'s question history, read from disk: no build, no model, no write. Seconds.',
            back: 'One row a question, newest first: when, who asked, its first words, the answer\'s size and its `🧾 Answer` node.',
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
              ['The prompt goes in', 'Nothing: only the program\'s handle. `--since T` (an ISO time, or `7d`, `12h`) and `--limit N` (30 by default; 0 for all) narrow it.'],
              ['The long answer lives', 'Each answer in a permanent record of its own on disk, never swept, and in its `🧾 Answer` node.'],
              ['What comes back', 'A head line, `N stored questions about [ap:PROG], newest first:`, then one row each: `‹run id› · ‹date time›Z · ‹who asked› ‹session› · "‹first 160 characters›…" · ‹size› · ‹[ap:node] | no node›`.'],
              ['Who asked', 'A kind: `manager`, `fork`, `conductor`, `prompt_author`, `worker`, `lead_seat`, `helper`, `inbox`, `session` or `unknown`, with `own` when the asker belongs to the program asked. Your questions read as `manager`, `fork` or `unknown`. The boom\'s prompts name an agent asker; yours read as they always did.'],
              ['Where it is written', 'THE BOOM, FROM INSIDE A PROGRAM [ap:NPXTVF] §5. Code: `show_asked` and `asker_of` in `scripts/oc_view_run.py`, `route_history` in `scripts/oc_view.py`; the asker\'s kind: `agent_asker` in `scripts/oc_view_cache.py`.'],
            ],
            fine: [
              '- The records live under `~/.local/state/opencode-companion/view-summaries/v2/‹program›/questions/`, one file a run. What an answer was built from still ages out after seven idle days; the question and its answer never do.',
              '- A program\'s first history read fills in any record its older answers lack.',
            ],
          },
          {
            id: 'answer', cat: 'boom', name: '🧾 One answer, and its node', toc: '🧾 One answer', cmd: 'oc.sh view --answer RUN',
            in: '"Show me that answer again", by its run id from the list or from the answer\'s own header.',
            lives: 'The stored question and answer, exactly as stored: never built, never summarized. `--keep-under` writes it as a node where you want it.',
            back: 'The question and its answer, whole; past 400 lines, its head and tail, with where the whole text is.',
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
              ['What comes back', '`--answer`: the stored question and answer (`--json`: the whole record). `--keep-under` adds `🧾 Answer [ap:…] under [ap:S]`; while the answer is still being built, `🧾 Answer under [ap:S]: written when run ‹id› publishes it.`'],
              ['Where it is written', 'THE BOOM, FROM INSIDE A PROGRAM [ap:NPXTVF] §3 and §5. Code: `show_answer` and `keep_answer` in `scripts/oc_view_run.py`; `oc.sh view --help`.'],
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
              'ask · bash …/scripts/oc.sh ask "[ap:ROOT]" --max 540 --when-idle 300 · ‹note›',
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
                'The question window offers a model and thinking level for the answering agent and the question gatherer, from the boom’s permitted cast (one select per role, grouped by model, Default preselected). Choosing nothing keeps the boom’s own defaults; a choice applies to a new question only — the same question answered within the hour, or one already building, returns its original agents.',
              ]},
            ],
            fields: [
              ['How it runs', 'Nothing to run yourself. The App\'s server runs `oc.sh view --json` for the list and `oc.sh view --json -v "[ap:PROG]"` for a program.'],
              ['The cast list', 'The offered agents and the resolved defaults come from the server (`POST /api/boom`, mode `cast`), built from the CLI’s own registry and standing rulings — GPT-6.2 aliases and retired files are never offered, and a company-facing program is offered no Chinese-provider model.'],
              ['The long answer lives', 'On screen and in the boom’s existing account and question history. A new question’s answer is kept by the CLI for good.'],
              ['What comes back', 'A program\'s Card, its standing account from the boom\'s cache, its Conductors\' latest words and its busy sessions.'],
              ['The doorbell', 'No Manager message: the App observes its requested build in the background. Its answer joins the question list when ready; after leaving the page, Fetch the latest picks it up.'],
              ['Where it is written', 'Code: `transcription-pane/boom_bridge.py`, `static/boom.js`, `static/boom-question.js`.'],
            ],
            fine: [
              '- The server keeps a program’s payload for 10 minutes; Fetch the latest skips that reuse. Run a new standing account deliberately rebuilds it.',
              '- Opening a program can start a background build of its standing account, exactly as a verbose boom would.',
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
            id: 'steer', cat: 'steer', name: '📨 Steer', cmd: 'oc.sh steer',
            in: '"Tell the paging Conductor: skip the phone layout for now." Then "send it".',
            lives: 'The Manager sends one message into the agent\'s conversation, labelled with who really sent it. The agent reads it at its next step.',
            back: 'A [[delivery confirmation]], nothing more. If the agent needs to reply, it sends a steer of its own.',
            brief: [
              {title: 'What it is', lines: [
                'The one-way call: you tell a live agent something. A correction, a ruling, a piece of news. The message opens with a [[label]] naming its true sender; `Dan rules: …` appears only when a Manager (or its fork) relays your ruling. It carries your words, quoted, and at most one plain sentence of what they decide. Anything the Manager adds is its own part, in a labelled block below your words.',
              ]},
              {title: 'Why nothing comes back', lines: [
                'A steer does not wait. The agent reads it at its next step and carries on with its work; whatever it then writes belongs to its job, not to you. To get an answer, the question has to be an ask (`oc.sh ask`). If the agent has something to say, it steers back: to the Manager, or to the Conductor that steered it.',
              ]},
            ],
            run: [
              '# to a program\'s Conductor',
              'oc.sh steer "[ap:PROG]" --file steer.md --rules',
              '# to one worker inside a program: add its id',
              'oc.sh steer "[ap:PROG]" --sid ‹id› --file steer.md --rules',
              '# to a quick worker, a fork or a forklift: its own socket or result Anchor Point, and its id',
              'oc.sh steer "[ap:RESULT]" --sid ‹id› --socket "[ap:RESULT]" --rules --record --file steer.md',
            ],
            fields: [
              ['The prompt goes in', 'The message: `--file F`, or `--file -` for stdin. No socket. One of two flags says what it is: `--rules` for a ruling, `--asks` for anything else (a question, a piece of news). Beside a ruling of yours, `--adds-file F` carries the Manager\'s own reading of it, sent below your words under its own label; it goes with `--rules` alone, never with `--under` or `--asks`. A ruling of yours that quotes nothing is sent as written, with a warning.'],
              ['The long answer lives', 'Nowhere: a steer collects no answer. Into a program, your words and the Manager\'s steers are kept as a `📨 Steer · …` Anchor Point even without `--record`: in the program\'s [[📁 Working notes]], or under a worker\'s socket. That includes a primary or sub-session Manager\'s own words, delegated rulings, its reading below your words, and its fork or forklift relays. Other senders still use `--record`. The report writer\'s list of your words remains yours alone.'],
              ['What comes back', 'The delivery confirmation: one status line. ✅ `delivered`: the message is in the agent\'s conversation. ✅ `pending`, or ⏳ `queued`: it is held for the agent\'s next step. ✅ `acknowledged`: a Claude agent echoed it and is reading it now. Every one of them means the steer worked; none is an answer.'],
              ['The doorbell', 'Nothing. A reply, if there is one, arrives later as a steer into the sender\'s own conversation.'],
              ['Where it is written', 'THE SIDE CHANNEL [ap:RIXJ62], *The labels*. Code: `scripts/oc_steer.py` (`compose`, `voice`). In the Conductors tab: {{cd-reach/cd-r-steer|A steer}}.'],
            ],
            fine: [
              '- A steer wakes an idle Conductor or Manager. An idle worker, fork or forklift is refused unless `--force`: nobody is waiting on it. A busy agent reads the steer at its next step.',
              '- `--queue` holds the message until the agent\'s current turn has ended, then sends it.',
              '- A steer arms no doorbell: to know when the agent stops, start a wait on it.',
              '- Exit 0 delivered, pending or queued · 1 refused, not sent or not confirmed (also: delivered, but `--record` failed) · 2 and 5 only with `--queue`: nothing was sent.',
            ],
          },
          {
            id: 'steer-manager', cat: 'steer', name: '🙋 An agent asks the Manager', cmd: 'oc.sh steer --manager',
            in: 'Nothing: a Conductor, a worker or a fork asks. The Manager may bring the question to you.',
            lives: 'It arrives in the Manager\'s conversation as `Conductor -NNN of [ap:P] writes: …`, and is recorded: in the program, or under the asking worker\'s socket.',
            back: 'To the sender: a delivery confirmation. The Manager\'s answer is one steer in return.',
            brief: [
              {title: 'What it is', lines: [
                'How a question travels *up*. `oc.sh ask` refuses a Manager. So an agent that needs the Manager, or you, steers its question in, and the answer goes back the same way: as a steer.',
              ]},
              {title: 'Why a message and not a question', lines: [
                'The answer may take a while: the Manager may need you. So the sender does not hold its turn open for it. It gets a delivery confirmation, carries on with whatever does not depend on the answer, and is woken by the steer that brings it.',
              ]},
            ],
            run: [
              '# a Conductor or a worker, to the Manager that owns its program',
              'oc.sh steer --manager --file question.md --asks',
            ],
            fields: [
              ['Who sends it', 'A Conductor, a worker, a helper or a fork: each may only ask. Another Manager may send one too. Plain `--manager` reaches the Manager that is on duty for you now; while the [[inbox agent]] covers, it reaches the inbox instead, which batches the question for the Manager. {{ib-reaches|What reaches the inbox}}'],
              ['The prompt goes in', 'The question: `--file F` or stdin, with `--asks`.'],
              ['The long answer lives', 'The question is always recorded: a Conductor\'s in its program\'s [[📁 Working notes]], a worker\'s under its own socket. The Manager\'s answer lands in the sender\'s conversation.'],
              ['What comes back', 'A delivery confirmation. Later, the Manager\'s one steer in return: to the program (`oc.sh steer "[ap:PROG]"`), or to the worker that asked (`--sid ‹id›`).'],
              ['The doorbell', 'The sender is woken by the answering steer. A quick program\'s Conductor with nothing else to do sets `oc.sh timer 30m` and ends its turn; with no answer by then, it halts with its question and its recommendation.'],
              ['Where it is written', 'THE SIDE CHANNEL [ap:RIXJ62], *Who may reach whom* (the 1,500 characters). Code: `run_manager` in `scripts/oc_steer.py`. In the Conductors tab: {{cd-reach/cd-r-asks|It asks the Manager}}.'],
            ],
            fine: [
              '- A question to a Manager from anyone but a Manager is capped at 1,500 characters; detail goes by handle.',
              '- `--manager NNN` names one Manager Session by its number.',
              '- An answer to a worker that has already ended its turn is refused unless `--force`: an idle worker is not woken by default.',
            ],
          },
        ],
      },
      {
        id: 'example',
        title: 'One request, start to finish',
        sub: 'a worked example',
        lead: [
          '**You ask about two things at once, and name only one program.** The fork asks the program you named, offers the other request to a program it chose, which declines, starts a quick program instead, and reports. Every line below is in the scripts\' own form; the programs, ids and handles are made up.',
        ],
        items: [
          {group: 'The sequence', sub: 'what runs, in order', cat: 'forklift'},
          {code: [
            '# you:  "Engage the phone paging work and the archive timer. Is paging done? And fix the timer\'s missed run."',
            '# the Manager, in its background, and back with you at once:',
            "oc.sh seat quick --fork-self --row CODE --title 'Paging status and the archive timer'",
            '🍴 Result · Paging status and the archive timer  [ap:R7K2QF]',
            '# the fork: its room first, then its routing reads, then one look at each program',
            'oc.sh seat fork-reads --group routing',
            'oc.sh engage "[ap:PAGING]" "[ap:ARCHIVE]"',
            '# paging, which you named: its Conductor is idle, so the fork asks it; the Q&A is filed in that program',
            'oc.sh ask "[ap:PAGING]" --max 540 --when-idle 300',
            '# the timer: you named no program; the fork chose the archiving program, and offers it your request',
            'oc.sh ask "[ap:ARCHIVE]" --max 540 --when-idle 300',
            'Offer from fork cc-… (Manager-Session-NNN): Dan did not name your program; I chose it for his request below. Reply TAKE and I record it as your follow-up, or DECLINE: ‹your reason›.',
            '# its Conductor answers:  DECLINE: this program only cuts records; the timer is not its work',
            '# so the request stays the fork\'s: it reads its launch group, then starts a quick program for the timer',
            'oc.sh seat fork-reads --group launch',
            '# A holds Dan\'s words, P the Purpose: words go in files, never in the command\'s quotes',
            'oc.sh quick --parent "‹session Dock›" --title "Archive timer missed run fix" --job FILE --route fresh --row CODE --authority-file A --purpose-file P',
            '# last, its report and its For the human page, together',
            'oc.sh seat report --receipt "[ap:R7K2QF]" --title "Paging status and the archive timer" --human-file ‹human file› --report-file ‹report file›',
            '# the bell rings; the Manager reads the page, adds the three programs to its list, and tells you',
          ]},
          {group: 'The report\'s head', sub: 'as the Manager reads it', cat: 'forklift'},
          {code: [
            '[ap:R7K2QF]',
            'ROUTE: PROCEED · nothing else running touches the archive timer',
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
            'oc.sh ask cc-… --max 540 --when-idle 300',
            '# or the boom: the same words within the hour come back as stored; later, brought up to date',
            'oc.sh view "[ap:PAGING]" -v --no-modal --hint-file - --wait 3000',
          ]},
          {note: '**Where it is written:** PROGRAM ENGAGEMENT [ap:FWSV8B] (§2 the look, §3 to know, §5 the offer, §7 the report); the fork\'s first message (`manager_fork_prompt` in `scripts/oc_seat.py`); ⚡ QUICK PROGRAM [ap:XUWU84], *For the Manager*.'},
        ],
      },
      {
        id: 'boom-stages',
        title: 'The boom, stage by stage',
        sub: 'what each of its readers receives',
        lead: [
          '**Two modes, one material.** This page follows a verbose boom from your command to the model\'s prompt: what each of its readers is handed, in what order, inline or in a file, and where a threshold applies. It repeats the boom\'s entries under *Questions or looks* on purpose, from this one direction.',
          '- **Ask a question and a tool-using agent answers it** ([[tool mode]]). **Ask nothing and you get the program\'s [[standing account]]:** the same call, but its writer has no tools and only summarizes what it is given.',
          '- **Both are fed the same material:** the same [[packet]] of the program\'s own records, [[earlier-record Dock|earlier-record Docks]] included, behind the same [[frame]] (the 📇 Card whole, the SkyView, the current Briefs). The readers that have tools also get the [[references block]], and tool mode adds its sessions index, your question and its thread†.',
          '- **These are the only two boom modes that call a frontier model.** The question selector, the answer checker and `--find` are small calls of their own, beside the main path. A question asked again past its hour, when the program\'s records changed, is tool mode too, on a shorter path: one answering agent and no gatherer (the delta, stage 4). The compact boom, the No-summary boom and the named-program boom call no model at all.',
        ],
        cards: [
          {cat: 'boom', title: 'No question: the standing account', lines: [
            'Two readers. **The writer** (the [[sealed writer]], Claude Opus 5.5 at high): one call, no tools, always. **Its gatherer** (from the `boom_gatherers` ladder on [ap:UM3CSW], the same ladder as tool mode): only when the program is over 300K tokens; it selects what the writer reads.',
          ]},
          {cat: 'boom', title: 'A question: tool mode', lines: [
            'Two readers, always both, on a new question. **The [[gatherer]]** (from the `boom_gatherers` ladder on [ap:UM3CSW]) goes first, on one of two jobs: `outside` when the program is at or under the threshold, `select` when it is over. **The [[answering agent]]** (from the `boom_answerers` ladder on [ap:UM3CSW], Claude Opus 5.5 at xhigh by default) then answers, with tools. Asked again with the records changed: the answering agent alone, bringing the stored answer up to date (a [[delta]]).',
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
            '- **The program\'s own material only.** Every record in the program\'s tree, archived ones included, and in its [[earlier-record Dock|earlier-record Docks]]. A record outside the tree is read only when the program owns it by name: what its root note\'s seed names (the SkyView, the plan, the Ledger, the ConductorState, the StageConfiguration), the Briefs and reports on its registry, a quick program\'s job, and what its state record points at.',
            '- **Nothing merely referenced is ever rendered into it:** not what a DECISION names, not what the StageConfiguration names. Those reach the readers only as reference lines (stage 3).',
            '- **Its sections, in order:** a title line and a line on the source order; `## Registry spine`, one line per Conductor; `## Orientation`, the frame (stage 2); `## Chronological history`, oldest first, by Conductor; `## Plan and current record overlays`; `## Current Conductor/primary-worker material`, the newest messages in whole rounds; `## Source qualifications`, one line for every omission, window and unread note.',
            '- **History** holds earlier Conductors\' Briefs, Conductor Reports, [[DECISION|DECISIONs]], your Authorization, the consolidators\' [[FINAL|FINALs]] (and an open scope\'s current PREFIX), leg Results, human accounts and working notes. An earlier, archived or completed plan, scope or Ledger sits here too, labelled `(not current)`.',
            '- **The overlays are only what is live now:** the live plan, scopes and Ledger; the one live ConductorState (the root\'s direct child that carries the record; every other copy is history, labelled a copy); the StageConfiguration; the program root.',
            '- **Guaranteed, whatever the size:** Conductor Reports, DECISIONs, the Authorization, FINALs and current PREFIXes, leg Results, every overlay, and earlier plans, scopes and Ledgers. None is ever left out for size.',
            '- **Soft:** working notes (a leg\'s prompt above its Result is one), ConductorState copies, old unlinked Briefs, and a scope\'s newest human account when no record links to it. (A human account that a report, a DECISION or another primary record links to is kept; a worker\'s unlinked one is left out.) Soft blocks go in only while the packet stays within a soft target: 400,000 characters, or 1,200,000 for a program a week old or with a hundred DECISIONs, scopes and FINALs. Each one left out is named in Source qualifications. On a long program the guaranteed records alone pass the target, so every soft block is left out.',
            '- **One more cut, in both modes:** a plan or scope note over 100,000 characters keeps only its plan-like sections, and its block says which lines.',
          ]},
          {group: 'Stage 2 · The always-read frame', sub: 'identical for every reader, always inline', cat: 'boom'},
          {text: [
            '- **What is in it, each part whole, the Card first:** the [[📇 Card]] (its Purpose; then its Result and Owed, marked as a dated snapshot); the [[SkyView]] the program\'s root note names; every current [[Brief]] (all the Briefs on the newest Conductor\'s registry row: older ones are history in the packet); and, for a quick program, its original assignment (the job note above its first Result).',
            '- **Always inline in the prompt, never only in a file.** The writer and the answering agent find it at the head of their one message. A gatherer finds it in its first message, under `# The frame`: Python appends it there itself, word for word, so no gatherer has to open a file to learn what the program is for. (The packet file carries it too, under `## Orientation`.)',
            '- **Who gets it: every reader, the same text.** The standing account\'s writer (under 300K, over it, and on a delta), its gatherer when one runs, tool mode\'s gatherer on either job, and the answering agent.',
            '- **It never depends on a gatherer.** Python places it at the head of the last reader\'s prompt, whatever the gatherer picked. (If the gatherer\'s selection happens to hold the same text word for word, it is not repeated.)',
            '- **The fallback, for a frame of extraordinary size only.** It fires when the frame passes half the build\'s ceiling: 770,000 characters for the standing account; 412,500 for tool mode at its default size (247,500 at `medium`, 99,000 at `small`). Then every current Brief but the newest becomes one reference line; if that is not enough, the newest Brief and then the SkyView are cropped to their head and tail around a line naming the whole text. The Card and a quick program\'s assignment are never cropped, and the packet file keeps every text whole. For scale: the frame of MCI, a long-running program, is about 65,000 characters.',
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
            '- **The question\'s delta.** Asked again past its hour (or nearly again: the selector\'s `base`), with the program\'s records changed since the stored answer: one answering agent (from `boom_answerers`, Claude Opus 5.5 at xhigh by default) and **no gatherer**. It is handed the stored answer verbatim, the table of contents of what changed, the changes themselves inline when they are at most 50K tokens, else as `changes.md`, the whole current packet as a file, and the related answers; its brief says *merge, never append*, and its answer ends with `## What changed since the earlier answer`. A full build replaces it after three deltas in a row, on a partial or failed earlier answer, a swept cut, a larger size, `--refresh`, or changes over the ceiling; age alone never does. Nothing changed: no model at all, the stored answer with the line *Nothing in the program\'s records has changed since this answer*.',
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
          'A [[doorbell]] is what wakes the Manager when work it started stops: nearly always a wait running in the background. It carries what the call printed: a job\'s final message, or a question\'s whole answer. A steer has none.',
        ],
        items: [
          {table: {
            columns: ['The wait', 'Rings when', 'Carries'],
            rows: [
              ['`oc.sh seat wait ‹id›`: on a quick worker, a quick program\'s Conductor or a program worker', 'that session stops', 'the end of its final message'],
              ['A fork call, in the background: any fork, a forklift or a fork boom', 'once: when the fork ends; for one full program, at its launch; for one quick program it launched, when that program stops if its `RING: AT END` line or `--doorbell program` says so', 'its final message, the result page\'s handle first, with a `🚀 launched:` line for each launch; waiting on a quick program, that Conductor\'s closing message after it'],
              ['A `manager-quick` subagent', 'it finishes: the notice is built in', 'its final reply'],
              ['`oc.sh ask`, `oc.sh view … --wait`, `oc.sh view --find`', 'the call ends', 'the whole answer'],
              ['A steer', 'never: it has no doorbell', 'nothing; a reply is a steer back'],
            ],
          }},
          {text: [
            '**A ring gives the outcome, not a verdict on the job.** Still running needs a re-arm; handed over belongs to the newer Manager; stopped means read the job\'s Anchor Point.',
            '**Where you see it.** The text lands in the Manager\'s conversation as the result of a background task. The Manager App shows that a doorbell woke the Manager (a 🔔 on that round), not the text itself: the Manager reads the result and tells you.',
            '**A session of its own never rings by itself.** A quick worker, a program worker and a Conductor send no notice when they stop. Only a wait someone started brings the news.',
            '**The engine\'s [[keeper]] watches every program the Manager starts.** Every Conductor start (`oc.sh quick`, `oc.sh launch`, a fork\'s, a self-resume) registers the program with it, whether or not the [[inbox agent]] covers, and prints `📥 The engine watches [ap:PROG] …` in place of the 🛎️ line. The Manager does not arm a separate wait: a stop that changed the program\'s state reaches the primary at once or in the inbox\'s batch, as the delivery table says. While the keeper is down, the start says so and the Manager arms its own wait too. A fork\'s own `--fork-self` call remains its doorbell. A fork waiting for its quick program\'s end (`RING: AT END` or `--doorbell program`) can claim that stop and bring it with its own report. The stop counts as delivered only once the stop\'s own text is in the Manager\'s conversation (on Claude Code, once the Manager has read the call\'s output; its notice only points to it). If the call ends before the program stops, or if its report never reaches the Manager, the inbox\'s batch carries the stop. {{ib-reaches/ib-r-finish|A program finishing}}',
          ]},
          {group: 'Fine print'},
          {text: [
            '- `oc.sh seat wait ‹id›` prints the last 1,500 characters of the final message; 20,000 when it is a Manager that waits; `--tail N` sets it. A fork call prints up to 20,000.',
            '- `oc.sh seat wait --socket "[ap:JOB]"` waits on whatever runs on that socket. For a Claude `manager-quick` child, which has no id, it reads the socket every 90 s until a `## Result` or `## PARTIAL` holds still, then prints the last 1,500 characters of that section.',
            '- Manager notifications end cleanly for stopped, still running or handed over: read the first outcome, re-arm only still running and stop on handover. Other callers and internal waits retain 2 running and 9 handed over. Refused launches, missing Results and real errors stay non-zero; genuine needs attention stays 4 and unknown stays 5, never done.',
            '- A wait that runs out prints one 🛎️ line with the exact command that re-arms it; a fork\'s is `oc.sh seat wait --fork ‹id› --max 3000`. {{back/fork-bell|The bell}}',
            '- `oc.sh doorbells` lists the waits that are running, and every fork, forklift and quick worker still at work, each with its re-arm line; under a heading of its own, the engine\'s keeper (live or down) and the programs it watches.',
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
            ['Asking an agent that is in the middle of its work', '`ask` refuses it before anything is sent, and prints the three ways forward: the same command with `--when-idle 300`, ready to run; its Conductor, to pass the question on; and its history, to read. Very rarely a turn begins in the instant between the check and the send (on Claude, a background task finishing, until the host is restarted with its idle-only send). Then the fixed words ask the agent to answer right away and carry on; everything it writes after the question in that turn is taken, and with `--check-answer` the answer is taken as soon as it is finished, without waiting for the turn to end. To tell a working agent something, steer it.'],
            ['A fork still at work', 'While a fork prepares, usually for a few minutes, a change of mind goes to the fork itself, as a steer. Once it has launched, steer the program\'s Conductor instead; `oc.sh doorbells` lists a fork that is still at work. A steer brings nothing back by itself: the fork\'s report still comes at the end, with its bell.'],
            ['A fork that stopped to ask you', 'Its report ends with the question, and the call rings cleanly with ASK DAN. Your answer goes back as a plain message into the fork\'s own conversation (`oc.sh claude follow-up cc-… --prompt-file F --no-wait`: not the Follow-up of the Jobs section, which sends a fixed text); then its doorbell is re-armed with `oc.sh seat wait --fork ‹id› --max 3000`.'],
            ['A program the fork chose said no', 'Its Conductor declined the offer, with a reason, or did not answer within the wait. Your request stays the fork\'s: it starts a new quick program, tries another program that fits, or brings it back to the Manager with what it tried. The report says so on a `declined` line.'],
            ['A fork that stopped before reporting', 'Its result page holds only its first line, `Created by …`, after the fork has ended, and its bell says it needs attention (exit 4). Read its history (`oc.sh peek --sid ‹id›`), and start a new fork for what is left.'],
            ['A doorbell that rings before the program is done', 'A fork\'s `--doorbell program` (or its `RING: AT END`) rings when the quick program\'s Conductor first stops. A Conductor that hands over to a successor, because its context is full or after promoting the job to a full program, stops while the program goes on.'],
            ['"Nothing has changed", on a running quick program', 'Rare. The boom reads a program\'s root note as one record, and a running quick program\'s Conductor rewrites its state there as it works. So a question asked again about a running quick program nearly always finds a change, and is brought up to date rather than shown unchanged.'],
            ['Asking an agent that finished long ago', 'A finished agent can still be asked, until its conversation is [[trimmed]] to History. After that it can be read, not asked. A Claude `manager-quick` subagent can never be asked: it has no id.'],
            ['A very long answer to `ask`', 'Over 40,000 bytes, the output shows the first 4,000 characters and the path of a file that holds all of it. The 💬 Q&A still has the whole answer.'],
            ['Managers can\'t be asked', 'They are steered (`oc.sh steer --manager --asks`), and they answer by steering back.'],
            ['A named-program boom on a long program with no Navigator', 'With no Navigator account to show, the Markdown modal gets every human account the program has: a hundred or more on a long one. `--no-modal` skips the push; `--modal navigator` shows only Navigator accounts.'],
            ['Forking a Manager that is nearly full', 'Past 65% of the Manager\'s context the fork call refuses, because the fork would start nearly full too (`--allow-high-context` forks anyway). The fallback is a quick worker with the context written into its socket. A fork that does start and finds itself too full chooses for itself: a narrow version of the job, a thorough prompt for a fresh quick worker that takes its role, or, only when it is approaching 70%, the job handed straight back to the Manager. {{jobs/fork|First, your room}}'],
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
              ["`oc.sh seat quick --fork-self --row CODE --title '…'`", 'Starts a fork: one call, whatever you call it. The call is its bell.', 'The Manager'],
              ['`oc.sh seat fork-reads --group routing|launch|all`', 'Waits for the fork\'s saved reads and lists them; exit 2 names what is missing.', 'A fork'],
              ['`oc.sh engage "[ap:PROG]" …`', 'One look at each program, with every move open now.', 'A fork; the Manager'],
              ['`oc.sh seat report --receipt "[ap:R]" …`', 'Saves a fork\'s report and its For the human page; refuses a report without `Programs:` lines.', 'A fork'],
              ['`oc.sh seat wait --fork ‹id› --max 3000`', 'Re-arms a fork\'s bell.', 'The Manager'],
              ['`oc.sh ask ‹id› | "[ap:PROG]" --max 540 --when-idle 300`', 'A question to one agent; an offer; the same fork again.', 'Anyone (a Manager is never asked: it is steered)'],
              ['`oc.sh view …`', 'The boom: a look, a question, `--asked`, `--answer RUN`, `--find`, a program or a fork\'s page.', 'The Manager, a fork, a program\'s agents'],
              ['`oc.sh human "[ap:RESULT]"`', 'Prints a fork\'s For the human page (or a program\'s).', 'Anyone'],
              ['`oc.sh seat quick --agent … --socket "[ap:JOB]"`', 'Starts a quick worker on a socket.', 'The Manager; a worker, for its helpers'],
              ['`oc.sh quick …`', 'Makes a quick program and starts its Conductor.', 'A fork; the Manager'],
              ['`oc.sh steer …`', 'A message into an agent\'s conversation; with `--manager --asks`, a question up to the Manager.', 'The Manager; any agent, to the Manager'],
              ['`oc.sh doorbells`', 'Every wait running, and every fork and quick worker still at work, each with its re-arm line.', 'The Manager'],
            ],
          }},
          {group: 'Code', cat: 'forklift'},
          {list: [
            ['`scripts/oc_seat.py`', '`cmd_quick` and `start_manager_fork` (the fork call), `manager_fork_prompt` (its first message), `launch_doctrine`, `cmd_fork_reads`, `cmd_report` and `PROGRAMS_BLOCK` (the report), `fork_wait` (the bell), `launched_conductors` (what makes a fork a forklift).'],
            ['`scripts/oc_fork_packet.py`', '`READS`: the fork\'s held-back reads, and how they are saved.'],
            ['`scripts/oc_manager_fork.py`', 'The same fork for an OpenCode Manager.'],
            ['`scripts/claude_headless/manager.py`', '`NATIVE_RUNTIME`: what the Manager is told about the fork call, what comes back, and the bell.'],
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
        {section: 'al-you', kind: '1 · You say it', sub: 'your words, on two pages', cells: [
          '**You**, to the Manager, who writes it down in your words.',
          'Whenever you say it. Nothing waits on you.',
          'The **status page**: your programs in order, how much each matters, holds and notes. Your **seat ladders**: which models may fill each role, best first.',
        ]},
        {section: 'al-reading', kind: '2 · The meters are read', sub: 'measured spend against a steady pace', cells: [
          '**Scripts**, no model: `oc.sh posture`.',
          'Every meter every 5 minutes; a fresh reading at every wake.',
          'One word per subscription: **cold**, **on line**, **hot** or **wall**. It compares how fast the last six hours went with the steady pace that would use 95% exactly by its reset. And who spent it.',
        ]},
        {section: 'al-decides', kind: '3 · The allocator decides', sub: 'one Opus agent, by default steps', cells: [
          '**Allocator-NNN**: one Claude Opus 5.5 session at max, alone on the job.',
          'About every 50 minutes: one *wake*.',
          'For each program, in your order: how many workers at once, which subscriptions are closed to it, which seats by default. And which Claude and ChatGPT login takes new work.',
        ]},
        {section: 'al-sends', kind: '4 · It tells whoever must act', sub: 'only when something changes', cells: [
          '**The allocator**, by message.',
          'A program at most once in 3 hours; a quiet wake sends nothing. The Manager at most once a wake.',
          'A one-line order to a program\'s [[Conductor]]; a login switch; a notice to the Manager when something needs you; a record of every wake.',
        ]},
        {section: 'al-obeys', kind: '5 · The programs obey', sub: 'at their next start', cells: [
          'Each program\'s [[Conductor]]; a [[forklift]] launching a new program.',
          'From the Conductor\'s next start of a worker. Nothing running is stopped.',
          'Its next workers: how many, on which subscriptions and seats. A new program starts from *seed advice* written into its [[Brief]] from the same reading.',
        ]},
      ],
      whyTitle: 'How it decides',
      why: [
        '**Measured, not forecast.** Every decision starts from what the meters really moved in the last six hours, never from a guess at a program\'s future. A wrong call is cheap: the next wake sees what followed. {{al-reading|The reading}}',
        '**An agent decides: no solver, no objective function.** The script computes the bands and proposes logins. The allocator applies the default steps on its job page (hot: a cheaper seat first, then one worker fewer, then a pause) and may depart from them only with a stated reason. {{al-decides|What it decides}}',
        '**Several logins, several windows:** every window of every login is measured on its own; the logins of one window kind are added; a subscription reads as its worst window. {{al-windows|Your windows question}}',
        '**Live since 18 November 2026, about 14:40 UTC.** What is proven, what has not happened yet, what is still open: {{al-today|Where it stands}}',
      ],
    },
    sections: [
      {
        id: 'al-how',
        title: 'How it works',
        sub: 'the five steps, one level down',
        lead: [
          '**The allocator is one Opus agent that reads the meters about every 50 minutes and tells each program how hard it may run.** It does not plan your week or forecast your programs. It measures how fast each subscription was really spent in the last six hours, compares that with the steady pace that would use 95% of it exactly by its reset, and moves programs down when a subscription runs ahead of that pace, up when room would go unused.',
          'This page walks the five steps of the table above one level down: the page each of your words lands on, the field it becomes, the command that computes or sends, and who reads it next. Each step ends with a link to its exact rules, its numbers and its code.',
        ],
        cards: [
          {cat: 'al-once', title: 'What you do', lines: [
            'Say what matters to the Manager: the order of your programs, a hold and why, a heavy day ahead. Edit your seat ladders when you want other models in a role. Nothing else: no program waits on you.',
          ]},
          {cat: 'al-correct', title: 'What the allocator does', lines: [
            'At every wake it reads, judges and records; only when a program\'s posture changes does it send that program\'s Conductor one line. It picks the Claude and ChatGPT login for new work, and tells the Manager what needs you.',
          ]},
          {cat: 'al-program', title: 'What it never does', lines: [
            'Stop, launch, resume, halt or seal a program; spend a banked reset; name a seat that is off your ladders or against your rules (no model made in China in a company-facing program, no DeepSeek in its peak hours).',
          ]},
        ],
        items: [
          {group: 'Step 1 · You say it', sub: 'your words land on two pages', cat: 'al-once'},
          {text: [
            '**You tell the Manager; your words go on the status page.** 🎛️ ALLOCATOR QUEUE ([ap:153CP4]) holds one entry per program, in your order, the most important first, as YAML a script reads: `program` (its root), `words` (a short name), `class` (`critical`, `important` or `background`), `care` (`strict`, `careful`, `flexible` or `open`), `hold` (with why, and its `release:`, what ends it), `unlined` (runs on your terms, sent no line) and `note` (your nuance, in your words); and at the top, `spikes:` for a heavy day you plan. One writer, `oc.sh allocator_queue`, keeps it current: a full program\'s launch adds its entry, a resume lifts a hold that a resume releases, a seal removes the entry. The Manager writes your words the moment you speak (`--queue-note-file` at a launch, or `--queue-note` for a short note; `oc.sh allocator_queue set --note-file` after). A running program with no entry is still governed, at `important, flexible`, below every listed one.',
            '**You edit your seat ladders,** yourself or through the Manager. 🪜 SEAT LADDERS ([ap:UM3CSW]) lists, for each kind of role, the seats you allow in three rungs (preferred, acceptable, last resort), which role uses which ladder, and the rules that are never traded.',
            '**A ruling for the allocator itself** (*go live*, *freeze*, a hold, a pin) goes to it as a message from the Manager: `oc.sh steer --sid ‹allocator id› --rules`. It records the ruling at the top of its page and obeys it until you lift it.',
            'What each field changes, and how to say it: {{al-you|What you say}}.',
          ]},
          {group: 'Step 2 · The meters are read', sub: 'every five minutes; a fresh reading at each wake', cat: 'al-ask'},
          {text: [
            '**Two timers keep a ledger.** Every 5 minutes `usage-db-sample` reads every subscription\'s meter (each login\'s percent used in each of its windows, and when that window resets) into the usage database, `usage.sqlite`, table `quota_readings`. Every 15 minutes `usage-db-build` loads every model call, with its program, its role and its price at list rates.',
            '**`oc.sh posture` turns that ledger into one table,** read-only, in a few seconds. For each window of each login: a [[line]], the points an hour that would land it on 95% exactly at its reset, and a [[burn]], the points an hour it really moved over the last hour and the last six. For each subscription: their [[ratio]] and its [[band]] (cold, on line, hot or wall), and which window *decided* it. Beside that: which login each subscription would rather use for new work, and each program\'s spend in the last six hours, by role.',
            '**Neon is account-aware, with an hourly native allowance.** The sampler and App reuse one saved observation per account; at most one actual `agy usage --json` command runs each hour in total, failures included. Native help exposes only the currently signed-in account. Other accounts keep their last figures and original times, shown as historical when old. A pooled token estimate is separate diagnostic evidence, never another named allowance; missing burn stays unknown, not zero. Desktop **Usage** and phone **Context** show the same account evidence. This cadence is the operator-selected interval, not vendor policy.',
            'Each formula, one by one: {{al-reading|The reading}}. Several logins and windows at once: {{al-windows|Your windows question}}. One real reading with every number traced: {{al-example|A worked example}}.',
          ]},
          {group: 'Step 3 · The allocator decides', sub: 'one Opus 5.5 agent, about every 50 minutes', cat: 'al-correct'},
          {text: [
            '**Allocator-NNN is one Claude Code session on Opus 5.5 at max,** with its own page in the 🎛️ ALLOCATOR Dock ([ap:5HJ140]) and its whole instruction on one job page ([ap:51IP7G]). Allocator-001 ran its first wakes dry and went live at about 14:40 UTC on 18 November; Allocator-002 has covered since about 14:53 (its first wake at 15:00).',
            '**One wake, in order:** read the posture first, then the status page, then, for each running program that is neither held nor unlined, listed or not, the cheapest record that places it (its spend, its own latest words, its state record); judge each subscription by its band; settle the logins; decide each program\'s posture by the default steps; act; write a ⏱️ record of the wake; set a timer for the next one, 50 minutes off (sooner near a reset or a wall).',
            '**The default steps, in one line:** at a wall, close that subscription to the program; when hot, the lowest program in your order steps down first (a cheaper seat, then one worker fewer, then a pause); when cold with room that would go unused, step up in your order; otherwise send nothing.',
            'The rules, with their numbers: {{al-decides|What it decides}}.',
          ]},
          {group: 'Step 4 · It tells whoever must act', sub: 'a line, a login, a notice: only on a change', cat: 'al-program'},
          {text: [
            '**To a program\'s Conductor: one line,** only when that program\'s posture changes, at most once in 3 hours, about eight a day across all programs. Sent with `oc.sh steer "[ap:ROOT]" --allocator`, it arrives as *Seat allocator writes: 🎛️ ALLOCATOR · run · …*: how many workers at most, which subscriptions are closed, which seats by default, then a sentence or two of priced advice.',
            '**Logins:** it moves new Claude work with `oc.sh claude_accounts use ‹login›` and the ChatGPT account with `oc.sh chatgpt_accounts use ‹login›`. While it covers, the Manager no longer switches logins.',
            '**Neon stays yours to switch.** Enroll a label with `oc.sh subscriptions enroll neon:LABEL`. You sign in at your keyboard through the official `agy acp --login` flow, then `oc.sh subscriptions use neon:LABEL --mode record` records your declaration for future readings. That metadata action changes no authentication and is not native identity verification; older unattributed readings are not assigned retroactively. No program or App signs in or rotates accounts. Hand fallback: `oc.sh usage_neon --account neon:LABEL --import-reading /absolute/reading.json --json`.',
            '**To the Manager:** at most one batched notice a wake, only when something needs it (a start worth making, a wall, a runaway it paused, a login moved, a planned spike, the status page out of date). It arrives as *Seat allocator writes: …*, and the Manager acts as it judges and brings you what needs you.',
            '**To a forklift that asks:** seed advice for the program it is launching. **To itself:** a ⏱️ record of every wake, quiet ones included, under its page.',
            'Each message, word for word: {{al-sends|What it sends}}.',
          ]},
          {group: 'Step 5 · The programs obey', sub: 'at the next start, never by stopping work', cat: 'al-program'},
          {text: [
            '**A Conductor obeys a line from its next start of a worker.** It keeps the line in its program\'s state record (the `allocator:` block of its [[ConductorState]], or `quick_state.allocator` in a quick program), so a successor obeys it too. Running workers land on the seats they started on.',
            '**A fork that launches a program (a forklift) seeds it from the same reading:** its call gathers `oc.sh posture` and the priced menu as it starts, among its launch reads; it writes an *Allocator seed advice* block, the cast and the lines into the new program\'s [[Brief]].',
            '**A quick launch prints its seats\' posture:** one line naming each seat\'s subscription and band, and a warning that names the next open seat when one reads hot or wall.',
            'How each one reads it: {{al-obeys|How programs obey}}.',
          ]},
          {group: 'Who decides what', sub: 'code, the allocator\'s judgment, or you', cat: 'al-layer'},
          {table: {
            columns: ['What', 'Who decides', 'How'],
            rows: [
              ['Your programs\' order, how much each matters, how careful each must be, holds, notes, heavy days ahead', '**You**', 'Said to the Manager; written on the status page.'],
              ['Which models may fill each role, best first', '**You**', 'Your seat ladders page.'],
              ['How fast each subscription is being spent against its pace: line, burn, ratio, band', '**Code**', '`oc.sh posture`: arithmetic on the meter readings. No model.'],
              ['Which login should take new work', '**Code proposes; the allocator decides**', 'A sort in `oc.sh posture`; the allocator runs the switch.'],
              ['Each program\'s posture: how many workers, closed subscriptions, default seats, its next Conductor', '**The allocator**, by judgment', 'The default steps on its job page; it may depart from them with a stated reason.'],
              ['Whether a meter reading is too old to trust: over 15 minutes old, or a failed read', '**Code**', '`oc.sh posture` flags it *stale*, and still prints its band.'],
              ['Whether a jump is a measured runaway, and which programs drew it', '**Code**', '`oc.sh posture` lists it under `runaways`, each program with its last-hour spend.'],
              ['What a stale meter means for a decision (unknown, never room), pausing a measured runaway, how long a change must stand', '**The allocator**, by judgment', 'Rules on its job page.'],
              ['Starting, halting or sealing a program; spending a banked reset', '**You and the Manager**', 'Never the allocator: it only suggests.'],
              ['How a program shapes its work under its line', '**Its Conductor**', 'It obeys the line at its next start.'],
            ],
          }},
          {note: '**Code or judgment: every entry in this tab says which.** The scripts measure and propose; nothing in them decides a program\'s posture. Every rule that decides is the allocator\'s own, written on its job page and applied by an Opus agent that may depart from it with a stated reason. Each entry\'s third column, *Who works it out*, says which it is.'},
        ],
      },
      {
        id: 'al-you',
        title: 'What you say',
        sub: 'your words, where they land, what each changes',
        lead: [
          '**Everything you tell the allocator goes through the Manager onto one of two pages, and the allocator reads both at every wake.** You never have to edit a field by hand: the Manager writes your words, in your words, the moment you say them.',
        ],
        cards: [
          {cat: 'al-once', title: 'The status page', lines: [
            'Your programs in order, the most important first, each with how much it matters (class), how careful it must be (care), a hold with its reason, or a note in your words; and any heavy day you plan (spikes). 🎛️ ALLOCATOR QUEUE, [ap:153CP4].',
          ]},
          {cat: 'al-format', title: 'The seat ladders', lines: [
            'For each kind of role, the seats you allow, best first, in three rungs; which role uses which ladder; and the rules that are never traded. 🪜 SEAT LADDERS, [ap:UM3CSW].',
          ]},
        ],
        items: [
          {group: 'On the status page', sub: 'one entry per program, in your order', cat: 'al-once'},
          {
            id: 'al-order', cat: 'al-once', name: 'Your order', toc: 'Order',
            in: 'Which program matters most. The list\'s order is the only priority.',
            lives: 'First = most important. When a subscription runs hot, the lowest program steps down first; when room would go unused, the highest steps up first.',
            back: '**You**, through the Manager; the allocator applies it.',
            brief: [
              {title: 'What it changes', lines: [
                'When a subscription runs hot, the allocator steps down the lowest-ranked program whose step would save at least 0.2 points an hour on it: stepping a program that draws nothing achieves nothing. When a subscription is cold with room that will expire before its reset, it steps programs up in your order.',
              ]},
              {title: 'How you say it', lines: [
                '"Put Conversation view first." The Manager moves the entry; the next wake works from the new order.',
              ]},
            ],
            runLabel: 'How it is written',
            run: [
              'allocator_queue:              # schema allocator-queue/2; first = most important',
              '  - program: "[ap:ZN65YR]"',
              '    words: unified archiving',
              '  - program: "[ap:6MU3WV]"',
              '    words: conversation view',
            ],
            fields: [
              ['Read by', '`oc.sh posture`, which prints each program\'s place beside its spend (`#2 important/open`), then the allocator.'],
              ['A program not on the page', 'Governed at defaults while it runs: `important, flexible`, below every listed entry, marked *governed at defaults*. A quick program gets an entry only when its launch or a follow-up carries your words.'],
              ['Stands', 'Until you change it.'],
            ],
            fine: [
              '- The Manager rewrites the page; it never appends history.',
              '- Code: `Room.allocator_queue` over `engine.sqlite3` (`alloc_queue`); the order reaches Workflowy only as the one-way post-commit mirror [ap:153CP4]. The steps that use it are the allocator\'s: job page [ap:51IP7G] §5 and §P4.',
            ],
          },
          {
            id: 'al-class', cat: 'al-once', name: 'Class', tag: '`critical` · `important` · `background`',
            in: 'How much a program matters.',
            lives: '**critical**: never paused on a forecast, keeps one worker at a wall, never stepped down for a planned spike. **important**: the default. **background**: runs only on room that would otherwise go unused.',
            back: '**You**; the allocator applies it, by judgment.',
            brief: [
              {title: 'What each word does', lines: [
                '- **critical**: never paused on a forecast. At a wall it keeps one worker on the cheapest seat that still runs; with none left, it is paused at the measured wall and the Manager is told. It is not stepped down for a planned spike (the lowered line itself is the same for every program on that subscription).',
                '- **important**: the default. Paused only at a measured wall or for a measured runaway, never on a forecast.',
                '- **background**: runs only on room that would otherwise expire unused.',
              ]},
            ],
            fields: [
              ['Default', '`important`. The old allocator\'s `ordinary` reads as important.'],
              ['Stands', 'Until you change it.'],
            ],
            fine: [
              '- Code: `alloc_queue.class` in `engine.sqlite3`, read by `Room.allocator_queue`; `Allocator` is the sole writer, and the page is a one-way mirror. What each class does is the allocator\'s rule: job page §P3 and §P4.',
            ],
          },
          {
            id: 'al-care', cat: 'al-once', name: 'Care', tag: '`strict` · `careful` · `flexible` · `open`',
            in: 'How careful a program must be: how far down a ladder its seats may go.',
            lives: 'From `strict` (the cast as written) to `open` (last resorts too); default `flexible`. When hot: `open` lets its implementers drop to last-resort seats; `careful` and `strict` cost it a worker instead.',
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
            lives: 'Never started or resumed by the allocator, and sent no line; mentioned to the Manager when room would go unused. Its `release:` names what ends it, and a released hold is lifted without you.',
            back: '**You** set it; code reports when its release is met; the allocator lifts it.',
            brief: [
              {title: 'What releases it', lines: [
                '- `release: resume`, the default: a real resume of the program later than `held_at`. That is a resumed launch, a delivered steer to its halted Conductor or one that restarts its ended Claude Conductor, a delivered `follow-up [ap:F]:` steer, or an unseal. A Conductor\'s own handoff (`--self-resume`) is not a resume: it neither lifts the hold nor counts as its release.',
                '- `release: dan`: only you lift it. `release: sealed [ap:X]`: when that program is sealed. `release: at ‹UTC time›`: at that time.',
              ]},
              {title: 'Who lifts it', lines: [
                'A resume lifts a `release: resume` hold as it happens, and says so; `--keep-hold` keeps it. Any hold whose release is met but still stands, the reading lists under `released_holds` with its command, and the allocator runs that `oc.sh allocator_queue lift` itself at its next wake, with no confirmation, and says so in its notice.',
              ]},
              {title: 'Off the queue instead', lines: [
                '`unlined: true` marks a program that runs on your terms: the allocator does not govern it and sends it no line. It is neither a hold nor a release, so nothing lifts it.',
              ]},
            ],
            runLabel: 'How it is written',
            run: [
              '  - program: "[ap:GRC9YD]"',
              '    words: daemon fixes',
              '    class: important',
              '    care: open',
              '    hold: "until Dan\'s combined attended install restart ([ap:M0I0DE]); an allocator line must not wake its idle Conductor"',
              '    release: dan                    # resume (the default) · dan · sealed [ap:X] · at ‹UTC time›',
              '    held_at: 2026-11-27T13:33:00Z   # stamped on every new or replaced hold',
            ],
            fields: [
              ['A long park', 'A hold whose reason says so.'],
              ['A hold with no `held_at`', 'Written before holds were dated: it stays held until a real resume or a `lift`, and the reading says so.'],
              ['Stands', 'Until its release is met, or you lift it.'],
            ],
            fine: [
              '- A hold set at a launch or a steer by `--queue-hold` always takes `release: resume`; another release is set with `oc.sh allocator_queue hold --release …` or `set --release …`.',
              '- The reading flags a held program that is running before its release, a hold with no reason, and a hold that names a program since sealed; the allocator tells the Manager.',
              '- Code: `alloc_holds` and `alloc_hold_blockers` in `engine.sqlite3`, read by `Room.allocator_holds`; the release clock is `Allocator.reconcile_step`\'s. `scripts/oc_allocator_queue.py` (`lifecycle`, `run`) is a thin CLI over it.',
            ],
          },
          {
            id: 'al-note', cat: 'al-once', name: 'Note',
            in: 'One line of nuance, in your words.',
            lives: 'What a field would get wrong: *"Speed. Everything else is blocked on this"* allows faster seats when ChatGPT is cold; *"it\'s got to be done perfectly"* keeps its auditor seats from stepping down.',
            back: '**You**; the allocator reads it as you meant it.',
            runLabel: 'How it is written',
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
              '- No code reads a note: the script prints it for the allocator.',
            ],
          },
          {
            id: 'al-spike', cat: 'al-once', name: 'A heavy day ahead', toc: 'Planned spike', tag: 'a planned spike, `spikes:`',
            in: 'You plan heavy use: hold room back for it.',
            lives: 'From when it is written until a named program spends (from `from` − 2 h on) or `release_by` passes: each covered login\'s line × `pace`. A login that resets before `from` keeps its full line.',
            back: '**Code** lowers the line and restores it when the spike starts or expires; the allocator removes an expired entry and reports.',
            brief: [
              {title: 'What it does', lines: [
                'From the moment it is written until it starts or expires, every covered window\'s line is multiplied by `pace`, so the bands read hotter and programs step down at their next starts: room is saved for the spike. A window that resets before `from` is not held back, since its room would expire anyway. The lowered line is the same for every program on that subscription: the allocator simply does not step a critical program down for a spike (its rule, not the code\'s).',
              ]},
              {title: 'How it ends', lines: [
                '**Started:** from the first wake at which a named program spends again after `from` minus 2 hours, the full lines return. **Never came:** at `release_by` with no such spend, the lowered line ends, and the allocator removes the entry and tells the Manager how many points it freed. **Moved:** the Manager edits `from` and `release_by`.',
              ]},
            ],
            runLabel: 'How it is written',
            run: [
              'spikes:',
              '  - for: [unified archiving, conversation view, daemon fixes]',
              '    from: 2026-11-19 14:00 UTC',
              '    pace: 0.3                 # today\'s pace as a share of normal: "a third of one seventh"',
              '    release_by: 2026-11-20 14:00 UTC',
              '    why: "two or three big programs fire up in a day or two"',
            ],
            fields: [
              ['In code', '`spike_state`: *pending* before `from`, *late* past it with no spend, *started* once a named program spends after `from` − 2 h, *expired* past `release_by`. The line is lowered while pending or late; the LOWERED column of the reading shows it.'],
              ['The fit check', 'When a spike appears, the allocator prices its programs at their last active day and tells the Manager, in the same wake, whether it fits before the next reset, and if not, the ways out. Its judgment, not code.'],
              ['Stands', 'Until it starts, or until `release_by`.'],
            ],
            fine: [
              '- `on: [claude, chatgpt]` limits it to those subscriptions; by default it covers every subscription whose reset falls after `from`.',
              '- Several spikes in force: a login takes the lowest `pace`.',
              '- Never used so far: the page reads `spikes: []`.',
              '- Code: `scripts/oc_posture.py` (`spike_state`, `spike_factor`, the lowered line in `build_posture`).',
            ],
          },
          {group: 'On the seat ladders', sub: 'the seats you allow, per role', cat: 'al-format'},
          {
            id: 'al-ladders', cat: 'al-format', name: 'Your seat ladders', toc: 'Seat ladders',
            in: 'For each kind of role, the models you allow, best first.',
            lives: 'Three rungs: `preferred`, `acceptable`, `last_resort`; a seat on no rung never runs there. A hot subscription moves a role down to its next rung on an open one; the `rules:` are never traded.',
            back: '**You** edit it; the allocator and quick launches read it.',
            brief: [
              {title: 'What it is for', lines: [
                'When the allocator moves a role off a hot or closed subscription, it takes the next rung of that role\'s ladder on an open one; when room would go unused, it may move a role up. It never names a seat that is not on the role\'s ladder.',
              ]},
              {title: 'The rules, never traded', lines: [
                'No model made in China in a restricted/company-facing program (example: `rule:no_chinese`); deciding roles on Claude unless the ladder lists another model; maker and adjudicator from different families; Grok never above GLM for implementers; OpenRouter only for the named cash seats.',
              ]},
            ],
            runLabel: 'How it is written',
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
              ['Which role uses which ladder', 'The page\'s `roles:` map. A line names roles by these names (`prompt author`, `findings auditor`).'],
              ['Read by', 'The allocator at every wake; a quick launch\'s posture check, live (else from the old allocator\'s cached copy).'],
              ['Stands', 'Until you edit it.'],
            ],
            fine: [
              '- The page\'s `pools:` block (`claude_reserve_points_a_day: 10`, `openrouter_dollars_a_day: 20`, `wallets: off`) is read by no code today: the Claude lane of 10 points a day is a constant in `oc_posture.py`, with the same value.',
              '- The page still opens with *Manager placeholders for Dan to correct*.',
              '- Code: `scripts/oc_seat_posture.py` (`read_ladders`, `next_open`). The schema `seat-ladders/1` is the old allocator\'s, unchanged.',
            ],
          },
          {group: 'To the allocator itself', sub: 'rulings, and checking it is on duty', cat: 'al-command'},
          {
            id: 'al-ruling', cat: 'al-once', name: 'A ruling', tag: '*go live*, *freeze*, a hold, a pin',
            in: 'Your word to the allocator itself.',
            lives: 'The Manager relays it as a message: `oc.sh steer --sid ‹allocator id› --rules`. The allocator writes it at the top of its page and obeys it until you lift it.',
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
            id: 'al-duty', cat: 'al-command', name: 'Is it on duty?', cmd: 'oc.sh allocator_agent status',
            in: 'Is an allocator covering right now?',
            lives: '*covering* · *starting* · *overdue* · *stopped* (exit 0 · 3 · 4 · 5).',
            back: '**Code** answers; the Manager restarts an overdue allocator.',
            run: [
              'oc.sh allocator_agent status',
              '# Allocator: covering · Allocator-002 cc-3265c824-… · page [ap:MS6ARY] · last wake 2026-11-18 20:20 UTC; next 2026-11-18 21:10 UTC · host: alive (ready)',
            ],
            fields: [
              ['Covering', 'Its last wake set a next one, and that time has not passed by more than 10 minutes.'],
              ['Starting', 'Launched, no wake yet, within 65 minutes.'],
              ['Overdue', 'More than 10 minutes past its next wake, or no wake for the longer of 65 minutes and its own interval plus 10; or the Claude host no longer holds the session (*its timer is gone*).'],
              ['Stopped', 'It stood down: a handoff, or the Manager\'s stop (a record only: nothing is stopped).'],
              ['Who checks', 'The Manager, at session start and every check-in (`oc.sh managers` prints the same line). Overdue or stopped while it is meant to run: it starts the next Allocator-NNN.'],
            ],
            fine: [
              '- After a Claude host restart the allocator\'s 50-minute timer is gone: the Manager restarts it.',
              '- A handoff: at 30% of its context window, or after 24 hours, the allocator starts its successor (`oc.sh allocator_agent start --successor-of ‹its id›`) and stands down.',
              '- Code: `scripts/oc_allocator_agent.py` (`status`, `beat`, `start`, `stop`; `COVER_WITHIN` 65 min, `OVERDUE_AFTER` 10 min, `STARTING_GRACE` 65 min). Its record: `~/.local/state/opencode-companion/allocator-agent/state.json`.',
            ],
          },
          {group: 'What the Manager does', sub: 'between you and the allocator', cat: 'al-once'},
          {list: [
            ['Writes your words', 'onto the status page, the moment you say them, in your words: `--queue-note-file` (or `--queue-note` for a short note) at a launch or a follow-up, `oc.sh allocator_queue set --note-file` otherwise. Launches, resumes and seals keep the rest of the page current by themselves. It rewrites; it never appends history.'],
            ['Relays your rulings', 'to the allocator as a message: go live, freeze, a hold, a pin.'],
            ['Keeps it running', 'checks `oc.sh allocator_agent status` at session start and every check-in, and restarts it when it is overdue or stopped.'],
            ['Answers its notices', 'fixes the status page when it has drifted, weighs a suggested start, and brings you what needs you.'],
            ['No longer switches logins', 'one decider per budget: while the allocator covers, login selection is the allocator\'s. The Manager switches only on your direct word, and writes it on the status page so the allocator matches it. A Manager\'s own same-model fork keeps the Manager\'s login while it has room: the fork following the Manager, not a switch.'],
            ['Still its alone', 'a GPT turn stuck in backoff, any restart, a banked reset (your click), every launch and seal, and every question to you.'],
          ]},
        ],
      },
      {
        id: 'al-reading',
        title: 'The reading',
        sub: 'measured spend against a steady pace',
        lead: [
          '**The reading answers one question for each subscription: is it being spent faster or slower than the steady pace that would use 95% of it exactly by its reset?** It is plain arithmetic on the meter readings, done by a script with no model, `oc.sh posture`, in a few seconds. It writes nothing.',
          '- **Per login and window:** the [[line]] is that steady pace, in points an hour; the [[burn]] is what the meter really moved, in points an hour, over the last six hours (and the last one).',
          '- **Per subscription:** the lines and burns of the logins that share a window kind are added; burn ÷ line is the [[ratio]], which gives the [[band]]; the subscription takes the band of its worst window, and names it: *decided by*.',
          '- **A point** is one percent of one login\'s window. Claude\'s three logins make 300 points a week; Kimi\'s one login, 100 a month.',
        ],
        cards: [
          {cat: 'al-ask', title: 'The one formula', lines: [
            '`ratio = six-hour burn ÷ line`, each summed over the logins of one window. **cold** under 0.7 · **on line** 0.7 to 1.3 · **hot** over 1.3 · **wall** when every login of the window is at 92% or more.',
          ]},
          {cat: 'al-correct', title: 'Claude, the one exception', lines: [
            'Your own Claude use (your Managers, their forks and jobs, the allocator\'s own wakes among them) is your lane: 10 points a day come off Claude\'s line, and only the programs\' share of the burn is set against the rest.',
          ]},
        ],
        items: [
          {group: 'Per login, per window', sub: 'one row for each window of each login', cat: 'al-ask'},
          {
            id: 'al-line', cat: 'al-ask', name: 'Line', tag: 'the steady pace',
            in: 'The steady pace that would use 95% of a login\'s window exactly by its reset.',
            lives: '`max(95 − used, 0) ÷ hours left`, in points an hour. A weekly or monthly login within 3 hours of its reset: `95 ÷ (hours left + period)`.',
            back: '**Code**: `oc.sh posture`.',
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
              ['Used', 'The meter\'s percent used. For Grok\'s meter while its newest reading has failed (status not ok), an estimate: its last good percent plus the tokens spent since, at 15,600,000 tokens a point.'],
              ['Several logins', 'A window\'s line is the **sum** of its logins\' lines: {{al-windows/al-w-logins|several logins, one window}}.'],
              ['A planned spike', 'Multiplies the line by its `pace` until it starts or expires: the LOWERED column.'],
            ],
            fine: [
              '- The refill rule needs a window longer than a day (`period > 24`) with under 3 hours left (`REFILL_WITHIN_H = 3.0`): a five-hour window never refills this way.',
              '- `--aim N` reads against another aim, for one reading only.',
              '- Code: `scripts/oc_posture.py` (`login_line`, `read_logins`, `AIM = 95.0`).',
            ],
          },
          {
            id: 'al-burn', cat: 'al-ask', name: 'Burn', tag: 'what the meter really moved',
            in: 'How fast the meter really moved, in points an hour, over the last hour and the last six.',
            lives: '`(used now − used then) ÷ hours between`, from the last reading at or before 1 or 6 hours ago, **inside the current period only**.',
            back: '**Code**: the usage database\'s pace report.',
            brief: [
              {title: 'Never across a reset', lines: [
                'A window\'s readings are cut into periods wherever the percent falls, a reset time passes, or the reset time jumps by more than 6 hours (a banked reset). The starting reading is taken only inside the current period, so right after a reset the six-hour burn is measured over the shorter time since it. Kimi\'s five-hour window, reset at 17:58, had its six-hour burn measured over 2.3 hours at 20:23.',
              ]},
              {title: 'Why six hours decide', lines: [
                'Only the six-hour burn sets a band. The one-hour burn is printed beside it and the allocator uses it to spot a runaway, or work that has already finished, but it never sets a band: one busy hour should not swing a subscription.',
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
              '- The lookbacks are 1, 6 and 24 hours (`BURN_LOOKBACKS`); the reading uses the first two.',
              '- A meter in credits (GLM) or dollars (Ollama) is stored in percent like every other. The pace report turns its movement into credits or dollars (× limit ÷ 100, in `_pace_from_segment`), and `read_logins` turns it back (× 100 ÷ limit): the two cancel, so the burn is points an hour.',
              '- Code: `scripts/usage_db_quota.py` (`_segments`, `_reset_moved`, `_burns`, `_pace_from_segment`, `pace_report`); the reading takes them in `read_logins`.',
            ],
          },
          {group: 'Per subscription', sub: 'logins added, windows compared', cat: 'al-ask'},
          {
            id: 'al-band', cat: 'al-ask', name: 'Ratio and band', tag: 'cold · on line · hot',
            in: 'Is this window running ahead of its pace, or behind it? One word.',
            lives: '`ratio = Σ burn_h6 ÷ Σ line`. **cold** under 0.7 · **on line** 0.7 to 1.3 · **hot** over 1.3 · **wall**: next entry.',
            back: '**Code**: `oc.sh posture`.',
            brief: [
              {title: 'What each word means for you', lines: [
                '- **cold**: well under pace; room will go unused at the reset. The allocator may step programs up.',
                '- **on line**: within 30% of pace either way. Nothing is sent.',
                '- **hot**: over 1.3 times the pace; kept up, it reaches 95% before its reset. The allocator steps the lowest program down.',
                '- **wall**: no login left with room: {{al-reading/al-wall|Wall}}.',
              ]},
              {title: 'Only six hours set it', lines: [
                'The one-hour ratio is printed beside it (RATIO 6h · 1h) and never sets a band. At 20:23 on 18 November ChatGPT\'s one-hour ratio was 3.24, which would be hot; its six-hour ratio was 0.83: on line. The busy hour was two quick programs the Manager had started, both already landed.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'ratio = Σ burn_h6 ÷ Σ line                     # over the logins of one window kind',
              'band  = cold if ratio < 0.7 · on line if ratio ≤ 1.3 · hot otherwise',
              '# no ratio (no line left after Claude\'s lane) while programs still burn → hot',
            ],
            fields: [
              ['Constants', '`COLD_BELOW = 0.7`, `HOT_OVER = 1.3`.'],
              ['A stale meter', 'Flagged *(stale)*, and banded all the same: treating it as unknown is the allocator\'s rule, not the code\'s. {{al-reading/al-stale|Stale meters}}'],
            ],
            fine: [
              '- Code: `scripts/oc_posture.py` (`family_table`, `_band`, `BANDS`).',
            ],
          },
          {
            id: 'al-wall', cat: 'al-ask', name: 'Wall',
            in: 'A window with no login left to move to.',
            lives: 'Every login of the window at 92% or more (95 − 3), or at 100%. Tested before the ratio.',
            back: '**Code**.',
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
              '- The design pages speak of a wall *per family*; the code tests each window kind, and the subscription then takes its worst window.',
              '- Code: `scripts/oc_posture.py` (`_band`, `WALL_MARGIN`).',
            ],
          },
          {
            id: 'al-decided', cat: 'al-ask', name: 'Decided by',
            in: 'A subscription with several windows reads as its worst one, and names it.',
            lives: 'The worst band wins (cold < on line < hot < wall). A tie goes to the primary window: weekly for Claude, ChatGPT, Grok, GLM and Open Design; monthly for Kimi, Ollama, Go and Command Code.',
            back: '**Code**.',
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
              '- Code: `scripts/oc_posture.py` (`family_table`, `BANDS`) and `config/allocator-providers.json` (`subscription_families.*.primary_window` via `allocator_providers.primary_windows()`).',
            ],
          },
          {
            id: 'al-claude', cat: 'al-correct', name: 'Claude: your lane', tag: 'the buffer and the programs\' share',
            in: 'Your own Claude use is kept out: Claude is judged on its programs only, against its line less 10 points a day.',
            lives: '`ratio = (burn_h6 × programs\' share) ÷ (line − 10 ÷ 24)`. The share: programs\' Claude API dollars ÷ all Claude API dollars, last six hours.',
            back: '**Code**: `oc.sh posture`.',
            brief: [
              {title: 'Why', lines: [
                'Your Managers, their forks and their jobs run on Claude too, and the allocator governs none of them: they are your lane. The allocator\'s own wakes are in it as well: it is started as a Manager\'s quick worker, so its calls are a Manager job (session root `job:manager-label:…`), not a program, about 1.3 points a day at the rate of 18 November. So 10 points a day (0.4167 an hour) are set aside for that lane from Claude\'s line, and only the programs\' part of the burn is set against what is left. A lane that spends more than its 10 a day still moves the meter: Claude\'s line shrinks, Claude can read hot with no program to blame, and the allocator tells the Manager so.',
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
              ['As printed', 'The LINE column shows the whole line (0.9); the band adds *(programs 0.5, line less buffer 0.5)*.'],
              ['The constant', '`BUFFER_POINTS_A_DAY = 10.0`, in the code. The ladders page\'s `claude_reserve_points_a_day: 10` says the same, but nothing reads it.'],
              ['On the pages', 'The job page says *the programs\' own burn*; no allocator page says it is measured by API-dollar share. {{al-pages|Pages and the code}}'],
            ],
            fine: [
              '- A call belongs to a program when its session is stamped with one, or names a program root. Otherwise it falls in a lane by its root: `manager:` → Managers, `job:manager-label:` → Manager jobs, `job:manager:` → forks, else other.',
              '- A quick program is a program here, listed on the status page or not: its Claude spend counts in the programs\' share.',
              '- Calls are loaded every 15 minutes, so the share can lag the meter by up to 15 minutes.',
              '- Code: `scripts/oc_posture.py` (`family_table`, `aggregate_spend`, `program_key`, `outside_lane`, `BUFFER_POINTS_A_DAY`).',
            ],
          },
          {
            id: 'al-peak', cat: 'al-ask', name: 'Peak hours',
            in: 'Hours when a provider counts every call double.',
            lives: 'In its peak a subscription reads one band hotter: GLM (z.ai) on weekdays 06:00–10:00 UTC; Go (DeepSeek) on weekdays 01:00–04:00 and 06:00–10:00 UTC, on its estimated band.',
            back: '**Code**; the allocator\'s rule also keeps DeepSeek seats out of the peak.',
            brief: [
              {title: 'DeepSeek in its peak', lines: [
                'Go has no real meter: its band comes from an estimate of our own calls, and is lifted in its peak like GLM\'s. What keeps DeepSeek seats out of the peak is a rule of the allocator\'s (among its *never* lines: no DeepSeek in its peak hours) and of the helper cast. `oc.sh usage` shows the peak as *⏰ ×2 peak*.',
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
              '- Code: `scripts/oc_posture.py` (`_band`) and `config/allocator-providers.json` (`subscription_families.*.peak_band_bump` via `allocator_providers.peak_families()`; clocks via `usage_db_prices` `PEAK_CLOCKS`).',
            ],
          },
          {
            id: 'al-stale', cat: 'al-ask', name: 'Stale meters',
            in: 'A meter that could not be read recently.',
            lives: 'Stale: its reading is over 15 minutes old, or not ok. The code flags it and still prints a band; **the allocator treats it as unknown, never as room.**',
            back: '**Code** flags it; the allocator\'s rule decides.',
            brief: [
              {title: 'It heals itself', lines: [
                'Every ordinary meter read wakes a stale meter that knows how: Grok\'s with one tiny Grok call; Open Design\'s by reading its billing again with the saved login; the Go and Command Code ledger by loading the calls, once its last load is 45 minutes old. The reading says *meter wake in flight; retry about HH:MM*, and the next sample is current. Claude and ChatGPT renew their own logins. Kimi, z.ai, Ollama and OpenRouter have no wake.',
              ]},
              {title: 'If it does not', lines: [
                'Still stale at the allocator\'s next read after a wake, it runs `oc.sh usage --wake ‹provider›` once, and treats the meter as unknown until it reads current.',
              ]},
            ],
            fields: [
              ['Seen live', '18 November: Grok\'s meter stale for 181 minutes at 19:26 UTC, read as unknown; current again by 20:18 ([ap:AIKX9G], [ap:MYTJDR]).'],
              ['The DeepSeek estimates', 'Their age is the age of the last call load, and calls load every 15 minutes, so Go\'s and Command Code\'s estimates read *STALE* for a few minutes of most quarter-hours, and for those minutes the allocator counts their bands as unknown. That is normal, not a fault.'],
            ],
            fine: [
              '- A wake claims the meter (a lock and a marker) and starts one worker in the background. Each wake has its own limits: Grok\'s gives up after 4 minutes, the call load after 16, Open Design\'s after 1; after a failure, Grok and the call load wait 15 minutes before the next try, Open Design 5.',
              '- Code: `scripts/oc_posture.py` (`STALE_AFTER`, `stale` in `read_logins`); the ledger\'s own 45 minutes: `STALE_AFTER` in `scripts/oc_usage_ledger.py`. The rule: job page §1.',
            ],
          },
          {group: 'Who spent it, and which login', cat: 'al-ask'},
          {
            id: 'al-spend', cat: 'al-ask', name: 'Who spent it',
            in: 'Each program\'s spend in the last six hours, by subscription and by role.',
            lives: 'A program\'s points = its API dollars × (points the meter moved ÷ the subscription\'s API dollars), six hours. Roles in five groups; *landed* = no call in 15 minutes.',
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
              ['The five groups', '*conductor* · *authors* (prompt authors, pre-passes) · *auditors* · *doing* (implementers, repair legs, quick workers) · *other*: by the session\'s row code first, then its role, then its agent and title.'],
              ['Outside programs', 'Managers, Manager jobs, forks and other, per subscription.'],
            ],
            fine: [
              '- API dollars at list prices only share the meter out between programs; the meter is the measure.',
              '- Code: `scripts/oc_posture.py` (`aggregate_spend`, `role_group`, `GROUPS`, `LANDED_AFTER`).',
            ],
          },
          {
            id: 'al-proposal', cat: 'al-ask', name: 'The login proposal',
            in: 'Which login should take new work: the script\'s suggestion.',
            lives: '*Stay*, unless the selected login crosses 95% within 50 minutes at its burn, or another login would lose room soon: then *switch*. The second is a rescue, printed as a switch whose reason says how many points would be lost. A sort, not a solve; no memory.',
            back: '**Code** proposes; the allocator decides.',
            brief: [
              {title: 'Claude: three logins', lines: [
                'Switch when the selected login crosses now, to another login under 90% with at least 10 points left to 95%, the soonest reset first. Rescue early to another login that resets within 36 hours, sooner than the selected one, and would otherwise lose 15 points or more. Else stay.',
              ]},
              {title: 'ChatGPT: two accounts', lines: [
                'Switch when the selected one crosses now, if the other has at least 10 points. Rescue when the other resets within 24 hours and would lose 20 points or more; a week not yet started (0%, no burn) never counts as expiring. Else stay, naming when it will cross.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'crosses now = used ≥ 95, or (95 − used) ÷ burn_h6 ≤ 50 minutes',
              'room lost   = max(0, (95 − used) − burn_h6 × hours_left)       # if new work stays off it',
            ],
            fields: [
              ['Which login is selected', 'Claude: the selection file, `claude-account.json`. ChatGPT: the billing account of the newest GPT call.'],
              ['What the allocator adds', 'Memory: a switch it did not make stands for six hours unless a wall forces otherwise; a rescue at most once per reset. {{al-decides/al-logins|Logins}}'],
            ],
            fine: [
              '- Code: `scripts/oc_posture.py` (`propose_logins`, `_room_lost`, `selected_logins`).',
            ],
          },
          {group: 'The command', cat: 'al-command'},
          {
            id: 'al-posture', cat: 'al-command', name: 'oc.sh posture', cmd: 'oc.sh posture',
            in: 'The whole reading, in one table.',
            lives: 'Read-only, a few seconds. `--json` (schema `oc-posture/1`), `--at TIME` replays a past moment.',
            back: '**Code**: the allocator runs it first at every wake; forklifts and quick launches too; you may.',
            run: [
              'oc.sh posture                                    # the table',
              'oc.sh posture --json                             # the same, for a script',
              'oc.sh posture --at 2026-11-18T20:23:28Z          # a replay: now = that moment',
            ],
            fields: [
              ['Reads', 'The usage database, as one read-only snapshot; the status page, live; `oc.sh view --json` for which programs run; the program cards (done, halted, resumed).'],
              ['Prints', 'Per subscription and login: used, reset, LINE, LOWERED (a spike), BURN 1h · 6h, RATIO 6h · 1h, BAND and *decided by*; then balances, the login proposals, spikes, each program\'s six-hour spend by role group with its governance (*governed*, *governed at defaults*, *done, dormant* or *not governed*) and any hold\'s release, spend outside programs, drift, released holds and measured runaways.'],
              ['Governed', 'A program that is running (a call in the last 15 minutes, or a busy session; never a registry row alone), not held, not unlined and not sealed. One with no entry ranks below every listed one, as `important, flexible`.'],
              ['Options', '`--aim 95`, `--buffer 10`, `--next-wake 50`, `--no-view`, `--no-queue`.'],
            ],
            fine: [
              '- A replay is exact for the meters. Calls load up to 15 minutes late, so a replay can count calls that had not arrived at that moment, and a program\'s share can move a little.',
              '- A replay reads today\'s status page (its order, holds and notes), not the page as it stood then, and no `oc.sh view`: whether a program was running comes from its calls alone.',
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
          '**Four rules, all of them code (`oc.sh posture`):**',
          '- **1 · Every window of every login is measured on its own:** its own percent used, its own reset, its own burn, measured only since its own last reset. Nothing is averaged across windows or across time.',
          '- **2 · Logins are added, window kind by window kind.** The weekly windows of Claude\'s three logins make one row: their lines are summed, their burns are summed, and that one ratio is banded. Not the selected login, not the best one: the sum.',
          '- **3 · A subscription reads as its worst window,** and names it: *decided by monthly*. A tie goes to its primary window.',
          '- **4 · A call drains the plan it was sent through, never the model\'s maker.** GLM sent through z.ai counts against GLM; GLM sent through a DeepSeek plan counts against that plan.',
        ],
        cards: [
          {cat: 'al-ask', title: 'Why different lengths need no rule of their own', lines: [
            'The line already spreads each window\'s room over the hours left in *that* window. A five-hour window has a big line (Kimi\'s: 32.7 points an hour) and a month a tiny one (0.16), and each burn is compared only with its own line.',
          ]},
          {cat: 'al-correct', title: 'What it does not do', lines: [
            'Project one window onto another: spending a five-hour window also spends the week only as each meter moves. And see Go and Command Code directly: they have no meter, so their bands come from an estimate of our own calls. (Open Design has had a real weekly meter since the evening of 18 November.)',
          ]},
        ],
        items: [
          {group: 'Your cases, one by one', cat: 'al-ask'},
          {
            id: 'al-w-logins', cat: 'al-ask', name: 'Several logins, one window kind', toc: 'Several logins',
            in: 'Three Claude logins, each with its own weekly reset.',
            lives: 'One row, Claude weekly: Σ lines, Σ burns, one ratio. A login at 95% or more adds no line but still counts toward a wall.',
            back: '**Code**.',
            brief: [
              {title: 'What that means', lines: [
                'The three logins are one pool of *points an hour that still land every login at 95% by its own reset*. A login near its reset counts as refilled, so its last few points are not mistaken for room. One spent login is not a wall while another has room: new work moves to the login with room instead.',
              ]},
            ],
            runLabel: 'Example: 18 November, 20:23 UTC',
            run: [
              'personal  (95 − 58) ÷  96.609 h = 0.383',
              'third     (95 − 88) ÷  82.609 h = 0.085',
              'work      (95 − 44) ÷ 115.609 h = 0.441',
              'Claude weekly line = 0.383 + 0.085 + 0.441 = 0.909 an hour',
              'Claude weekly burn = 0.0 + 0.0 + 0.836 = 0.836 an hour',
            ],
            fields: [
              ['ChatGPT', 'The same, over its two accounts: 0.049 + 0.555 = 0.604.'],
            ],
            fine: [
              '- Code: `scripts/oc_posture.py` (`family_table`: `line = sum(…)`, `burn_h6 = sum(…)`).',
            ],
          },
          {
            id: 'al-w-windows', cat: 'al-ask', name: 'Several windows on one login', toc: 'Several windows',
            in: 'Kimi\'s five-hour and monthly windows; GLM\'s five-hour and weekly.',
            lives: 'Each window kind is banded on its own; the subscription takes the worst, a tie going to its primary window.',
            back: '**Code**.',
            runLabel: 'Example: Kimi, 18 November, 20:23 UTC',
            run: [
              '5h            line 32.66   burn 4.54   ratio 0.14   cold',
              'monthly       line  0.16   burn 0.25   ratio 1.58   hot',
              'monthly:code  line  0.16   burn 0.25   ratio 1.58   hot     (Kimi reports its code quota apart)',
              '→ kimi hot (decided by monthly): the worst band; a tie; the primary window',
            ],
            fields: [
              ['GLM', 'Five hours and a week, in credits (28,000 and 140,000), scaled to points by 100 ÷ limit. That evening both cold; the tie went to the primary: *glm cold (decided by weekly)*.'],
              ['A whole worked trace', '{{al-example|A worked example}}.'],
            ],
            fine: [
              '- Code: `scripts/oc_posture.py` (`family_table`) and `config/allocator-providers.json` (`allocator_providers.primary_windows()`).',
            ],
          },
          {
            id: 'al-w-lengths', cat: 'al-ask', name: 'Windows of different lengths', toc: 'Different lengths',
            in: 'Five hours, a week, a month: how are they compared?',
            lives: 'They never are. Each burn is compared only with its own window\'s line, and that line already spreads the window\'s room over its own hours left.',
            back: '**Code**.',
            brief: [
              {title: 'Kimi, the same evening', lines: [
                'Five-hour window: 84 points of room over 2.6 hours, a line of 32.66 an hour, so a burn of 4.54 is cold. Month: 77 points of room over 484 hours, a line of 0.16, so a burn of 0.25 is hot. At that rate the month reaches 95% in about 306 hours, near 1 December, before its 9 December reset.',
              ]},
            ],
          },
          {
            id: 'al-w-route', cat: 'al-ask', name: 'One model, several plans', toc: 'GLM on several plans',
            in: 'GLM sent through z.ai, through Go, through Command Code, through Ollama.',
            lives: 'Counted by the call\'s route, never by the model: z.ai → GLM; Go → Go; Command Code → Command Code; Ollama → Ollama.',
            back: '**Code**.',
            brief: [
              {title: 'Why the route', lines: [
                'The same model sold by several plans drains whichever plan carried the call. The reading knows the plan by the call\'s OpenCode provider: the route it went out on.',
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
            lives: 'A plan with a meter (Kimi, z.ai, Ollama): the meter moves with every model, so its burn holds them all. A plan without one (Go, Command Code): its estimate adds the models up, each against its own allowance, and that estimate is banded. A model the plan\'s settings give no allowance is not counted at all.',
            back: '**Code**.',
            fine: [
              '- The programs\' shares of a metered plan are then set by the API dollars on that route.',
              '- A call on a model with no allowance in the plan\'s settings counts for nothing in the estimate; `oc.sh usage` adds a note saying how many such calls there were. Command Code\'s settings list four models. A call with no price row counts as zero, with a note too.',
              '- Code: `scripts/oc_usage_ledger.py` (`_share_used`).',
            ],
          },
          {
            id: 'al-w-deepseek', cat: 'al-ask', name: 'The DeepSeek plans', toc: 'DeepSeek plans',
            in: 'Go and Command Code: each with its own five-hour, weekly and monthly allowance, estimated. Open Design: a real weekly meter.',
            lives: '**Banded from an estimate.** Go and Command Code have no real meter: every 5 minutes each window\'s percent is worked out from our own calls at list prices and stored; the reading bands each window that has a reset like a meter, labelled *estimated*, the month breaking a tie. Open Design is banded from its own meter, its week deciding.',
            back: '**Code**.',
            brief: [
              {title: 'The estimate, exactly', lines: [
                'For each window: the sum, over the models used, of the dollars spent on that model in the window divided by that model\'s allowance in dollars; divided by the window\'s share; capped at 100%. Our own calls at list prices only: work on the same account from anywhere else is not seen.',
              ]},
              {title: 'Ollama and Open Design are different', lines: [
                'Ollama Cloud Max has a real monthly meter, in dollars. Open Design has had a real meter since the evening of 18 November (commit `d538f79a`): one weekly Coding Plan window in credits, with the provider\'s own reset, read through the saved Open Design login. It reports no five-hour or monthly window. Both are banded like any other subscription; Open Design\'s two wallets (subscription and recharge) show as balances, never as room.',
              ]},
            ],
            runLabel: 'Exactly',
            run: [
              'window % = Σ_models (USD on the model ÷ its allowance in USD) ÷ window share × 100    (at most 100)',
              'Go Plus:      deepseek-v4.1-flash 200 · deepseek-v4-pro 60 · glm-5.3-flash 180 · glm-5.3 120 · kimi-k3.1-pro 60 …',
              '              window shares: five hours 0.2 · a week 0.5 · a month 1',
              'Command Code: deepseek flash 100 · flash-fast 60 · glm-5.3-flash 100 · ling-3.1-flash 100',
              'Open Design:  its month is still estimated (deepseek-v4.1-flash 600), shown in oc.sh usage, never banded',
              '# 18 November, 20:23 UTC: Go five hours 0.64% · week 22.2% · month 13.39%',
            ],
            fine: [
              '- An estimate\'s age is the age of the last call load. The reading calls it stale 15 minutes after that load, and calls load every 15 minutes, so the estimates read *STALE* for a few minutes of most quarter-hours: normal, not a fault. The ledger wakes a load itself only after 45 minutes.',
              '- A window with no reset has no line and no band. Go\'s five hours and Command Code\'s five hours and week are first-use windows: each opens on the first call that spends allowance after the last one ended, and has no band until then.',
              '- Until the evening of 18 November (commit `776b38dc`) these plans had no band: spend in API dollars only. Open Design was banded from an estimate too, until its meter arrived (`d538f79a`); while that meter is configured, the reading never uses its estimate.',
              '- Code: `scripts/oc_usage_ledger.py` (`_share_used`, `window_bounds`, `ledger_usage`); Open Design\'s meter, `scripts/oc_usage_opendesign.py`; the reading skips its estimate in `read_logins` (`scripts/oc_posture.py`).',
            ],
          },
          {
            id: 'al-w-not', cat: 'al-correct', name: 'What it does not handle', toc: 'Not handled',
            in: 'The cases the reading leaves out.',
            lives: 'No projection from one window to another; no meter for Claude\'s five-hour limit; the Fable weekly sub-cap skipped; banked resets kept out of the bands.',
            back: '**Nobody**, today.',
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
          '**One real reading, followed number by number.** `oc.sh posture` printed the table below at 20:22:49 UTC on 18 November 2026; its JSON at 20:23:28 UTC gives the figures traced here from the raw meter rows. Every number can be worked out again from the formulas in {{al-reading|The reading}}.',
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
          {group: 'The reading, as printed', sub: 'Claude and Kimi rows; the other subscriptions below', cat: 'al-command'},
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
          {group: 'Run it again yourself', cat: 'al-command'},
          {code: [
            'oc.sh posture --at 2026-11-18T20:23:28Z            # the table, as of that moment',
            'oc.sh posture --at 2026-11-18T20:23:28Z --json     # the figures, to two decimals',
          ]},
          {note: '**A replay is exact for the meters, not quite for the programs\' share.** Every meter figure replays exactly. But calls load up to 15 minutes late, so a replay counts calls that had not yet arrived at that moment: replayed at 20:41, Claude\'s dollars read $129.27 instead of $124.57, and its ratio 0.95 instead of 0.96. The figures on this page are the live ones. A replay also reads today\'s status page, not the page as it stood then, and no `oc.sh view`: a program counts as running from its calls alone.'},
        ],
      },
      {
        id: 'al-decides',
        title: 'What it decides',
        sub: 'an agent\'s default steps; no solver',
        lead: [
          '**Nothing here is optimized.** There is no solver and no objective function. The allocator is an Opus agent that reads the bands and applies the default steps on its job page, program by program in your order, and may depart from them only with a stated reason. In your words to it: *"Your job is to decide." "It\'s just best effort." "It just has to be in the right direction."*',
          'Every rule on this page is the allocator\'s, not the code\'s: written on its job page ([ap:51IP7G]), applied by judgment, and checked against its *never* lines before anything is sent.',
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
          {group: 'The default steps', sub: 'program by program, in your order', cat: 'al-correct'},
          {table: {
            columns: ['Band', 'The default step', 'Its limits'],
            rows: [
              ['**Wall**', 'Close that subscription to the program (`closed:`); each of its roles on it moves to the next rung of its ladder on an open subscription.', 'A critical program keeps one worker on the cheapest seat that still runs; with none, it is paused at the measured wall and the Manager is told.'],
              ['**Hot**', 'The lowest-ranked program whose step would save at least 0.2 points an hour on that subscription goes first. (a) A cheaper rung for the role drawing most, deciding seats before doing seats: its Conductor to Kimi at the next handoff, its prompt authors from max to xhigh (or the Conductor writing the obvious prompts itself); then doing seats, Fast to ordinary, then down the ladder as its care allows. (b) One worker fewer, never below one for a program that is not background. (c) A pause.', 'One notch per program per dwell; two in the same line when the ratio is over 2. Stop when the priced saving brings the ratio under 1.3. Auditors step down only at a wall. Never a pause for a critical program; an important one only at a measured wall.'],
              ['**Cold**, with room that will expire', 'Step up in your order: one more worker (up to its Brief\'s ceiling, else 2), a dearer rung (Fast where its note asks for speed, max for deciding seats), an opening offered in the advice, a background program allowed to start, a held program mentioned to the Manager.', 'One step per program per dwell. Never a step up in a program\'s first 3 hours.'],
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
            lives: 'In its first 3 hours: never stepped up, checked at every wake. Its posture comes from what it spent an hour on its last active day; tightened once in those 3 hours if it burns over twice that.',
            back: '**The allocator**, by its rule.',
            brief: [
              {title: 'Why', lines: [
                'A restart reads cold for its first two hours, then can burn at five times the line: the design\'s replays showed it. So a program\'s own past spend sets its posture, not the cool meters.',
              ]},
            ],
            runLabel: 'How a start is priced',
            run: ['oc.sh allocator telemetry costs --since ‹its last active day›     # the old allocator\'s telemetry, kept for this'],
          },
          {
            id: 'al-runaway', cat: 'al-correct', name: 'A runaway spike',
            in: 'A login suddenly burning far faster than its work explains.',
            lives: 'One-hour burn over 3 × the six-hour burn **and** at least 3 points an hour, on a fresh meter. The reading names the programs drawing it; the allocator pauses the one drawing it at once and tells the Manager in the same wake. No login is switched to keep it burning.',
            back: '**Code** measures it; **the allocator** pauses it, by its rule.',
            brief: [
              {title: 'The pause', lines: [
                'A `pause` line at once, like a wall: it need not wait out the 3 hours between lines to one program, or the dwell. Never to a critical program, and never on a forecast: only on a runaway the reading has measured. A program it does not govern (held or unlined) is left to the Manager. Halt and stop stay yours. Its own next `run` line ends the pause.',
              ]},
            ],
            fields: [
              ['In code', '`runaways` in `build_posture`: a fresh window with `burn_h1 >= 3` and `burn_h1 > 3 × burn_h6`, each program with its last-hour spend (`usd_h1`), largest first; the text reading prints *Measured runaway:*. The reading sends nothing.'],
              ['Seen live', '18 November, 19:26 UTC: Claude\'s one-hour burn 3.3 against a six-hour 1.0, a spike by the formula. Its cause was finished work, so nothing was done ([ap:AIKX9G]).'],
            ],
            fine: [
              '- Whether a runaway\'s pause counts toward the fleet\'s eight lines a day is not settled: {{al-today|Where it stands}}.',
              '- Code: `scripts/oc_posture.py` (`build_posture`, `render`); the rule: job page §2, §6 and §9.',
            ],
          },
          {
            id: 'al-logins', cat: 'al-correct', name: 'Logins',
            in: 'Which Claude login and which ChatGPT account take new work.',
            lives: 'It follows the reading\'s proposal (stay, or switch: at 95%, or early to rescue room about to expire), adds its own memory, and runs the switch.',
            back: '**Code** proposes; **the allocator** decides.',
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
            lives: 'It never launches, resumes or halts. A start, a halt, a hold worth lifting before its release: told to the Manager, priced; a hold whose release is met it lifts itself. An opening (room that would expire): offered in a line\'s advice, priced.',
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
            lives: 'Before binding anything it reads the program\'s cast (its [[policy|StageConfiguration]] and its [[Brief]]): it never binds a seat or opens a subscription the program excludes.',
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
                '- Never a seat off your ladders or against your rules: no model made in China in a company-facing program; Fable and Astra only where you named them; Grok never above GLM for implementers; GPT never in a deciding seat; no DeepSeek in its peak hours (weekdays 01:00–04:00 and 06:00–10:00 UTC).',
                '- Never lower an audit you fixed; never send `halt` or `stop`; at most one question boom a day, never one on a held or quick program.',
              ]},
            ],
            fine: ['- Its job page, *Never*, and the default steps\' never-lines (§P4).'],
          },
          {group: 'Not a solver', cat: 'al-layer'},
          {note: '**Checked in the code:** `oc_posture.py` imports only the usage database\'s reader (and `oc_common`, to read the status page); `oc_allocator_agent.py` imports nothing of the old allocator; the launch-time check imports only `oc_posture`\'s route table. Nothing on the new path imports the old plan solver (HiGHS), its loop, its compiler or its cockpit. What decides instead: the steps above, by an agent, against measured bands. The old machine: {{al-old|Old and new}}.'},
        ],
      },
      {
        id: 'al-sends',
        title: 'What it sends',
        sub: 'a line, a login, a notice: word for word',
        lead: [
          '**The allocator speaks only when something changes.** A quiet wake sends nothing: of Allocator-002\'s first seven wakes on 18 November, five sent nothing at all. Everything it sends goes through `oc.sh steer`, labelled as its own: *Seat allocator writes: … (from Seat allocator, not Dan)*. It never speaks in your voice.',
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
            id: 'al-run', cat: 'al-program', name: 'A line: run', toc: 'A run line', cmd: 'oc.sh steer "[ap:ROOT]" --allocator --writes --record',
            in: 'How hard a program may run from its Conductor\'s next start.',
            lives: '`🎛️ ALLOCATOR · run · ‹program› [ap:ROOT] · lines N · closed: … · seats: ‹role› ‹seat› · conductor ‹seat› at the next handoff · why: … · look ‹time› UTC`, then advice.',
            back: '**The allocator** writes it; the Conductor obeys it.',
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
            runLabel: 'The first live line, word for word',
            run: [
              'Seat allocator writes: 🎛️ ALLOCATOR · run · conversation view [ap:6MU3WV] · lines 1 · closed: none · seats: prompt author opus55-xhigh · conductor kimi31-max at the next handoff · why: Claude is hot (programs may draw about 0.5 points an hour; your last active day drew about 1.9 an hour at two lines, a third of it an Opus Conductor); ChatGPT, Grok, Kimi, GLM and Go have room · look 2026-11-18 15:00 UTC',
              'Advice: write the obvious prompts yourself and keep Claude for verdicts, the fidelity audit and the Phase 1 checkpoint (its Opus max audit is about 1.5 Claude once). Dan asked to test DeepSeek here: a relay series of DeepSeek legs on Go, run off-peak (never weekdays 01:00–04:00 or 06:00–10:00 UTC), costs about 0.2 Claude and 1 Go a leg (designed, not yet measured), against about 1.5 Claude a leg on per-unit split audits.',
              'This advice is best effort, not an order: fit it to your real program. It never asks you to stop running work, to add work, or to match any count. Before a dearer seat or more lines than this line allows, ask the Manager (oc.sh steer --manager --asks).',
              '(from Seat allocator, not Dan)',
            ],
            fields: [
              ['The command', '`oc.sh steer "[ap:ROOT]" --allocator --writes --record --file ‹file›`: delivered into the Conductor\'s conversation, and kept as a `📨 Steer` record in the program\'s working notes.'],
              ['When', 'Only when that program\'s posture changes; at most one in 3 hours to one program; about eight a day in all, unless walls or resets force more. Never to a held program.'],
              ['A field appears', 'Only when it binds or advises. A field left out stays as it was.'],
              ['How it is read', '{{al-obeys|How programs obey}}'],
            ],
            fine: [
              '- The `why` names each hot or closed subscription plainly ("Claude and Grok are hot").',
              '- Roles carry the ladders page\'s names (`prompt author`, `findings auditor`); a role the line does not name keeps its cast.',
              '- `audit …` is no longer sent: audits are priced in advice, never bound. An older line that carries one keeps its meaning.',
              '- Code: the label comes from `oc.sh steer --allocator` (`scripts/oc_steer.py`); the grammar is the job page\'s §9 A and the Allocator lines page [ap:1Z061L].',
            ],
          },
          {
            id: 'al-pause', cat: 'al-program', name: 'A line: pause', toc: 'A pause',
            in: 'Start nothing new: a subscription has no room for this program now.',
            lives: '`🎛️ ALLOCATOR · pause · ‹program› [ap:ROOT] · why: ‹one clause› · look ‹time› UTC`, then a fixed paragraph. No advice. Running work lands.',
            back: '**The allocator**; its own next `run` line lifts it.',
            brief: [
              {title: 'When', lines: [
                'As the last of the hot steps, at a measured wall, or at once for a measured runaway the program draws: never for a critical program, never on a forecast, and for an important one only at a measured wall or for a runaway. A pause is about the fleet\'s budget, never the program\'s work.',
              ]},
            ],
            runLabel: 'How it is written',
            run: [
              '🎛️ ALLOCATOR · pause · ‹program words› [ap:ROOT] · why: ‹one clause› · look ‹YYYY-MM-DD HH:MM› UTC',
              'Start nothing new, support workers included; let running work land and record it, then end your turn. A run line from me, or the Manager on Dan\'s word, wakes you. This pause is about the fleet\'s budget, not your program\'s work. If a piece must start for a reason I cannot see (a deadline Dan gave you, a fix another program waits on), ask the Manager (oc.sh steer --manager --asks).',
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
            back: '**The allocator**, on the reading\'s proposal; then a line in its next notice.',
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
              '- Code: the proposal is `propose_logins` in `scripts/oc_posture.py`; the switch commands are `oc.sh claude_accounts` and `oc.sh chatgpt_accounts`.',
            ],
          },
          {group: 'To the Manager', cat: 'al-once'},
          {
            id: 'al-notice', cat: 'al-once', name: 'A notice to the Manager', toc: 'A notice', cmd: 'oc.sh steer --manager primary --asks --allocator --record',
            in: 'Something needs the Manager, or you.',
            lives: 'At most one batched notice a wake, for: a start worth making, a wall, a runaway paused, a login moved, a planned spike, drift on the status page, its own status-page edits, a program stuck.',
            back: '**The allocator** sends it; **the Manager** acts as it judges.',
            runLabel: 'How it is written',
            run: [
              '🎛️ Allocator-‹NNN› → Manager · ‹start? | wall | login | spike | drift | stuck› · ‹headline›',
              '- Saw: ‹readings at one decimal›',
              '- Did (or would): ‹act›',
              '- Your move: ‹the one act›',
              'Record: [ap:WAKE]',
            ],
            fields: [
              ['A move, as it would read', '*"ask Dan whether Conversation view restarts now: it would run Claude lean, ChatGPT normal, 2 lines, about 1.5 ChatGPT and 0.5 Claude points an hour"* (the job page\'s own example).'],
              ['Drift', 'Where the status page and the machines disagree: a full program running but not listed; a listed one with no calls for 24 hours and no hold, unless it waits on you, resumed within 3 hours, is done or is unlined; a held one running before its release; a hold with no reason, or one whose blocker is sealed. Told within a day.'],
              ['Its three mechanical edits', 'Through `oc.sh allocator_queue`, each said as a fact in its next notice: remove a sealed program\'s entry (a backstop: the seal removes it already), remove a spike past its `release_by`, and lift a hold whose release is met. Everything else it leaves to the Manager.'],
              ['While the inbox covers', 'The notice reaches the [[inbox agent]] instead, `--manager primary` or not, and rides its next batch to the Manager; a runaway spike goes straight through. {{ib-reaches/ib-r-allocator|The allocator\'s notices}}'],
            ],
            fine: [
              '- The code lists drift (`oc.sh posture`, *Drift*); the allocator judges it. A program just added, before its first call, reads as *no calls for 24 hours*, and it says so.',
              '- Four notices on 18 November, to 21:15 UTC: [ap:H6BL8I], [ap:WR6RW7], [ap:IGLQ51], [ap:6L5UGM].',
              '- Code: drift in `build_posture` (`scripts/oc_posture.py`); the notice: job page §9 C and §P5c.',
            ],
          },
          {group: 'To a forklift, and to itself', cat: 'al-layer'},
          {
            id: 'al-answer', cat: 'al-program', name: 'An answer to a forklift', toc: 'A forklift\'s question',
            in: 'Seed advice for a program a forklift is launching, when it asks.',
            lives: 'The same block the forklift would write itself: a priced recipe, seats, lines, a cost.',
            back: '**The allocator**, when asked; the forklift never has to ask.',
            run: ['oc.sh ask ‹allocator id› --when-idle 300 --max 540'],
            fields: [
              ['The block', '{{al-obeys/al-o-seed|A forklift\'s seed step}}'],
            ],
            fine: ['- None has been asked yet.'],
          },
          {
            id: 'al-record', cat: 'al-layer', name: 'Its own record',
            in: 'What every wake leaves behind.',
            lives: 'A ⏱️ child of its page for every wake (readings, logins, each program, what it sent, drift, cost, next wake), and a state block at the top of its page: its successor\'s handoff.',
            back: '**The allocator**; `oc.sh allocator_agent beat` registers each wake.',
            run: [
              'oc.sh allocator_agent beat --session ‹its id› --page "[ap:PAGE]" --next 50m     # registers the wake',
              'oc.sh timer 50m --label "allocator wake"                                            # in the background: the next wake',
            ],
            fields: [
              ['Where', 'Its page in the 🎛️ ALLOCATOR Dock ([ap:5HJ140]): Allocator-002 is [ap:MS6ARY].'],
              ['A real one', '*⏱️ 20:19 UTC · quiet: Conversation view\'s Grok implementer runs; Kimi hot from its Conductor as planned, not stepped; allocator Help added to the page; nothing to send* ([ap:MYTJDR]).'],
              ['The state block', 'Mode; your words in force; pins; the spike in force; each governed program\'s posture and when it last changed; lines sent today; questions open with the Manager.'],
            ],
            fine: [
              '- Fifty minutes keeps its prompt cache warm. Sooner when a reset is due within the hour (five minutes after it), a login nears its wall (15 minutes) or a spike starts.',
              '- The timer is not in `oc_allocator_agent.py`: the agent sets it itself after `beat`.',
              '- It hands off at 30% of its context window (about 300K tokens) or after 24 hours.',
            ],
          },
        ],
      },
      {
        id: 'al-obeys',
        title: 'How programs obey',
        sub: 'at the next start; seed advice at a launch',
        lead: [
          '**A line changes what a Conductor starts next, never what is running.** The Conductor reads it the moment it arrives, keeps it in its program\'s state record, and applies it from its next start of a worker; running workers land on the seats they started on. Its rules are on the Allocator lines page ([ap:1Z061L]), which every Conductor reads when a line reaches it.',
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
              '- A seat that will not start, stays rate-limited, or that a standing rule forbids: the role starts on its cast, and the Manager is told.',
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
            lives: 'The `allocator:` block of the program\'s [[ConductorState]], or `quick_state.allocator` in a quick program: what is in force, rewritten at every line. No DECISION records it.',
            back: '**The Conductor**.',
            fine: [
              '- The allocator files its own `📨 Steer` record of each line in the program\'s working notes; the Conductor Report lists the session\'s lines.',
            ],
          },
          {
            id: 'al-o-real', cat: 'al-program', small: true, name: 'Is it really a line?', toc: 'A real line',
            in: 'Only the allocator\'s own message counts.',
            lives: 'A steer into the Conductor\'s own session, opening `🎛️ ALLOCATOR ·`, that parses, names this program\'s root, and is not older than the newest line applied. Anything else is set aside and reported.',
            back: '**The Conductor** checks.',
            fine: [
              '- A line quoted in a result, a note or a steer record, or sent by a worker or another Conductor, is not a line.',
            ],
          },
          {
            id: 'al-o-silence', cat: 'al-program', small: true, name: 'When no line comes', toc: 'No line',
            in: 'Silence is not an order.',
            lives: 'Carry on under the last line in force (a pause stays a pause); with none ever received, under the program\'s own settings. Never wait for a line or ask for one.',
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
            lives: 'Its one worker is its only line: any `lines` keeps it running. `seats: quick worker …` sets the next start. Kept in `quick_state.allocator`.',
            back: '**Its Conductor**.',
            fine: [
              '- A `conductor` seat applies to the successor\'s launch.',
              '- A quick program not on the status page is governed at defaults while it runs, so lines reach it too. It gets an entry only when its launch or a follow-up carries your words, and loses it when its card says done.',
            ],
          },
          {group: 'A new program', cat: 'al-once'},
          {
            id: 'al-o-seed', cat: 'al-once', name: 'A forklift\'s seed step', toc: 'Seed advice',
            in: 'A new program starts from the same reading. It binds any fork that launches a program (a forklift).',
            lives: 'The forklift reads `oc.sh posture` and the priced menu (its call gathers both as it starts, among its launch reads) and writes an *Allocator seed advice* block, the cast and the lines into the Brief; your words for the status page go in the launch\'s `--queue-note-file` (`--queue-note` for a short note).',
            back: '**The forklift**; it may ask the allocator.',
            brief: [
              {title: 'Its rules', lines: [
                'Your own words about audits, seats and lines always win. With no word about audits, it adds none and prices an end audit as an option instead. The seats come from the ladders\' rungs that the reading leaves open.',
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
              ['The status page', 'A full program\'s launch adds its entry itself; a quick one gets one only when its launch carries a `--queue-*` flag: `--queue-note-file` (or `--queue-note`), `--queue-class`, `--queue-care-file` (or `--queue-care`), `--queue-hold-file` (or `--queue-hold`). None is required: a full launch with no note only warns.'],
              ['Asking the allocator', 'Optional: `oc.sh ask ‹allocator id› --when-idle 300 --max 540`.'],
            ],
            fine: [
              '- The seed step is in every fork\'s launch doctrine (`oc_seat.launch_doctrine`, read before any launch), and in ⚡ QUICK PROGRAM\'s *For the Manager*; the block\'s rules are the job page\'s §P5a.',
            ],
          },
          {group: 'A quick launch', cat: 'al-command'},
          {
            id: 'al-o-launch', cat: 'al-command', name: 'The posture a quick launch prints', toc: 'At a quick launch',
            in: 'A warning when a seat\'s subscription runs hot.',
            lives: '`oc.sh quick` and `oc.sh seat quick` print each seat\'s subscription and band; a hot or wall one adds a ⚠️ line naming the next open seat on that role\'s ladder. It warns; it never refuses.',
            back: '**Code**.',
            runLabel: 'What it prints',
            run: [
              '🎛️ posture 20:49 UTC · Conductor claude on line · worker claude on line',
              '# and, for a seat whose subscription reads hot or wall:',
              '⚠️🎛️ the worker\'s subscription family grok reads HOT on the allocator\'s posture: the next open seat on the implementers ladder [ap:UM3CSW] is ‹seat› (‹how to start it›). Starting as asked (this warns, never refuses); relaunch with that seat unless this one is deliberate.',
            ],
            fields: [
              ['Which seats', 'A quick program\'s Conductor, and its worker on the fresh route (a forked worker takes the Manager\'s model and is not checked); a fresh quick worker. Not a helper.'],
              ['The next open seat', 'The first on that role\'s ladder (preferred, then acceptable, then last resort) whose subscription is known and neither hot nor at a wall. A subscription with no stored reading (OpenRouter) counts as open. A quick program\'s Conductor is never offered Kimi: its four seats are kept for full programs.'],
            ],
            fine: [
              '- The ladders are read live (8 seconds at most), else from the old allocator\'s cached copy.',
              '- Printed since 20:03 UTC on 18 November.',
              '- Code: `scripts/oc_seat_posture.py` (`posture_lines`, `next_open`, `read_bands`), called by `oc_quick.py` and `oc_seat.py`.',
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
          '**Plainly, as the code stands.** *Code* means `oc.sh posture` computes it. *Judgment* means a rule on the allocator\'s job page, applied by the agent. *No* means nothing handles it today.',
        ],
        items: [
          {group: 'Several logins, windows and plans', cat: 'al-ask'},
          {table: {
            columns: ['Case', 'Covered?', 'How, exactly'],
            rows: [
              ['**Several logins of one subscription**, each with its own reset', '**Yes**: code', 'Per window kind, their lines and burns are summed; a login near its reset counts as refilled. {{al-windows/al-w-logins|Several logins}}'],
              ['**Several windows on one login** (five hours, a week, a month)', '**Yes**: code', 'Each banded on its own; the worst decides, a tie going to the primary window.'],
              ['**GLM on a DeepSeek plan**', '**Yes**, whose quota it is: code', 'By the call\'s route: GLM through Go drains Go, through Command Code drains Command Code, through Ollama drains Ollama, through z.ai drains GLM.'],
              ['**Several models on one plan**', '**Yes**: code', 'Kimi, z.ai, Ollama: the meter moves with every model. Go, Command Code: their estimate adds each model against its own allowance; a model the plan\'s settings give no allowance is not counted.'],
              ['**Spending one window also spends another**', '**Only as the meters move**', 'No projection from one window onto another.'],
            ],
          }},
          {group: 'The DeepSeek plans, and peak hours', cat: 'al-correct'},
          {table: {
            columns: ['Case', 'Covered?', 'How, exactly'],
            rows: [
              ['**Go (DeepSeek)**: its quota', '**Partly**: an estimate, banded', 'No real meter. Its five-hour, weekly and monthly windows are worked out from our own calls at list prices every 5 minutes and banded, labelled *estimated*; its five-hour window opens on first use and has no band until a call opens it. Work on the account from anywhere else is not seen.'],
              ['**Command Code**', '**Partly**: an estimate, banded', 'As for Go; its week opens on first use too.'],
              ['**Open Design**', '**Yes**: code, from a real meter', 'Since the evening of 18 November (commit `d538f79a`): one weekly Coding Plan window in credits, with its provider\'s reset. It reports no five-hour or monthly window; its monthly estimate shows only in `oc.sh usage`, never in a band.'],
              ['**DeepSeek\'s peak hours** (weekdays 01:00–04:00 and 06:00–10:00 UTC)', '**Yes**: code and judgment', 'Go\'s estimated band reads one band hotter in its peak, and the allocator names no DeepSeek seat then. Command Code, Open Design and Ollama have no peak clock.'],
              ['**GLM\'s peak hours** (weekdays 06:00–10:00 UTC)', '**Yes**: code', 'One band hotter.'],
            ],
          }},
          {group: 'Meters, spikes and lanes', cat: 'al-ask'},
          {table: {
            columns: ['Case', 'Covered?', 'How, exactly'],
            rows: [
              ['**A stale meter**', '**Yes**: code flags and heals it, judgment acts', 'Flagged after 15 minutes; its band is still printed; the allocator treats it as unknown, never room. Go\'s and Command Code\'s estimates read stale for a few minutes of most quarter-hours, since calls load every 15 minutes; their ledger wakes a load itself only after 45. Grok and Open Design wake themselves; Claude and ChatGPT renew their logins; Kimi, z.ai, Ollama and OpenRouter have no wake.'],
              ['**A runaway spike**', '**Yes**: code measures, judgment pauses', 'One-hour burn over 3 × the six-hour and at least 3 points an hour, on a fresh meter: `runaways` in `oc.sh posture`, with the programs drawing it. The allocator pauses the one drawing it at once.'],
              ['**A heavy day you plan**', '**Yes**: code', 'The status page\'s `spikes:` lower each covered line by its `pace`. Never used yet.'],
              ['**Your own Claude use**', '**Yes**: code', '10 points a day off Claude\'s line; only the programs\' share of the burn counted, a share taken by API dollars at list prices. The allocator\'s own wakes count in your lane, as a Manager job.'],
              ['**Claude\'s five-hour session limit**', '**No**', 'Not metered.'],
              ['**Fable\'s weekly sub-cap**', '**No**', 'Its meter window is skipped.'],
              ['**Banked resets, Claude extra usage, Kimi\'s wallet**', '**No**: your clicks', 'In no band. Banked resets show only in `oc.sh usage`; Claude extra usage and OpenRouter credits show as balances.'],
              ['**A ChatGPT week not yet started**', '**Partly**', 'The login proposal never counts it as expiring; the line counts its room in full.'],
            ],
          }},
          {group: 'Programs and logins', cat: 'al-program'},
          {table: {
            columns: ['Case', 'Covered?', 'How, exactly'],
            rows: [
              ['**A running program not on the status page**', '**Yes**: code', 'Governed at defaults: `important, flexible`, below every listed entry, marked *governed at defaults*. Running means a call in the last 15 minutes or a busy session. Only an unlisted full program is drift.'],
              ['**A finished program still listed**', '**Yes**: code', 'A done card with no sign of running reads *done, dormant*: not governed, not drift. Its entry goes at seal.'],
              ['**A hold whose release has come**', '**Yes**: code and judgment', 'A real resume lifts a `release: resume` hold at once; any other met release the reading lists under `released_holds`, and the allocator lifts it.'],
              ['**A login switch\'s memory** (six hours; once per reset)', '**By judgment**', 'The script has no memory: the allocator\'s rule.'],
              ['**Kimi\'s four seats at once**', '**Yes**: code, at launch', 'Not in the reading. A Kimi Code launch, or an idle Kimi seat\'s resume, is refused at four open seats (no override), naming each one counted; an unknown count warns and lets the launch proceed. `oc.sh kimi_seats` prints the count.'],
              ['**A program just added, before its first call**', '**By judgment**', 'The code lists it as drift (*no calls for 24 h*); the allocator recognises it.'],
              ['**Fresh calls**', '**Up to 15 minutes late**', 'Meters every 5 minutes, calls every 15: a program\'s spend can lag its meter.'],
              ['**Many programs at once**', '**By judgment**', 'No solver: one agent, in your order. The design says a fit check may return past about six programs.'],
            ],
          }},
        ],
      },
      {
        id: 'al-today',
        title: 'Where it stands',
        sub: 'what is proven, what has not happened, what is open',
        lead: [
          '**Live since about 14:40 UTC on 18 November 2026,** on the Manager\'s ruling under your delegation (*"Let\'s bring it live"*): at that moment the Manager\'s own quota loop and its login switching stood down. Allocator-002 has covered since about 14:53 (its first wake at 15:00).',
          '**How to read the marks.** **Today** is true now and says what ends it. **Not yet** has never happened so far. **Not settled** is still open. Each names its evidence by handle. As of 21:54 UTC on 18 November.',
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
          {mark: 'Not yet', note: '**No planned spike, no mechanical edit of the status page by the allocator, no forklift question.** No spike written; the allocator has removed no entry or spike and lifted no hold; no forklift has asked it for seed advice.'},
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
          {note: '**No solver is on the decision path. Checked in the code:** `oc_posture.py` imports only the usage database\'s reader (`usage_db_quota`, which itself reads only configuration: the 95% aim and the peak clocks) and `oc_common`, to read the status page; `oc_allocator_agent.py` imports nothing of the old allocator; `oc_seat_posture.py` imports only `oc_posture`\'s route table. Nothing imports the plan solver (`oc_allocator_plan`), its loop, its compiler or its cockpit.'},
          {note: '**The old commands still answer, and nothing runs them.** `oc.sh allocator` still takes its old verbs (`status`, `why`, `what-if`, `act`, `freeze` …), but no timer runs a look: the last 15-minute look on disk is from 09:15 UTC on 18 November. One old command is still used on purpose: `oc.sh allocator telemetry costs`, to price a start.'},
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
              ['`oc.sh posture`', 'The reading. Read-only. `--json` (schema `oc-posture/1`), `--at TIME` (a replay), `--aim`, `--buffer`, `--no-view`, `--no-queue`.', 'The allocator, first at every wake; a forklift; a quick launch; you'],
              ['`oc.sh allocator_queue show` · `check`', 'The status page\'s entries; a prompt to reread a note older than your newest recorded ruling on that program. Read-only.', 'The allocator; the Manager; you'],
              ['`oc.sh allocator_queue add` · `set` · `hold` · `lift` · `remove` · `move` · `spike add` · `spike remove`', 'Edits one entry of the live status page by search and replace, printing it before and after; re-reads and retries once; warns, never refuses. Only `--note`/`--note-file` and `--why`/`--why-file` carry words; the file form takes anything, and `-` reads stdin.', 'Launches, resumes and seals, by themselves; the Manager, for your words; the allocator, for its three mechanical edits'],
              ['`oc.sh allocator_agent status`', 'Who is on duty: covering · starting · overdue · stopped.', 'The Manager; you'],
              ['`oc.sh allocator_agent start --page "[ap:P]"`', 'Starts the next Allocator-NNN on Opus 5.5 max; refused while another covers, unless `--successor-of` names it.', 'The Manager; the allocator at its handoff'],
              ['`oc.sh allocator_agent beat` · `stop`', 'Registers a wake · records a stand-down (it stops nothing).', 'The allocator'],
              ['`oc.sh usage`', 'Every meter, banked resets, the DeepSeek plans\' estimates. `--wake ‹provider›` wakes a stale meter.', 'The allocator; you'],
              ['`oc.sh steer "[ap:ROOT]" --allocator --writes --record`', 'Delivers a line to a Conductor.', 'The allocator'],
              ['`oc.sh steer --manager primary --asks --allocator --record`', 'Delivers a notice to the Manager.', 'The allocator'],
              ['`oc.sh claude_accounts use` · `oc.sh chatgpt_accounts use`', 'Moves new Claude work · the ChatGPT selector.', 'The allocator; the Manager only on your word'],
              ['`oc.sh timer 50m --label "allocator wake"`', 'The next wake, in the background.', 'The allocator'],
              ['`oc.sh allocator telemetry costs --since ‹day›`', 'A program\'s measured spend an hour on one day: the price of a start.', 'The allocator'],
            ],
          }},
          {group: 'Files and timers', cat: 'al-format'},
          {table: {
            columns: ['Where', 'What'],
            rows: [
              ['`~/.local/state/opencode-companion/usage.sqlite`', 'The usage database: `quota_readings` (the meters), `calls`, `sessions`, `programs`.'],
              ['`usage-db-sample` (5 min) · `usage-db-build` (15 min)', 'The systemd timers: the meter sampler; the call loader.'],
              ['`~/.local/state/opencode-companion/allocator-agent/state.json`', 'Who covers: each session\'s page, last and next wake, successor, stand-down.'],
              ['`~/.local/state/opencode-companion/claude-account.json`', 'Which Claude login takes new work.'],
              ['`~/.config/opencode-companion/subscriptions.json`', 'Every login and plan.'],
              ['`config/allocator-providers.json`', 'The 95% aim; the peak clocks.'],
            ],
          }},
          {group: 'Pages', cat: 'al-once'},
          {list: [
            ['🎛️ ALLOCATOR Dock [ap:5HJ140]', 'Its session pages, each with its ⏱️ wake records: Allocator-001 [ap:Z2LHDI], Allocator-002 [ap:MS6ARY].'],
            ['The job page [ap:51IP7G]', 'The agent\'s whole instruction: every rule in *What it decides*.'],
            ['The status page [ap:153CP4]', 'Your order and your words.'],
            ['The seat ladders [ap:UM3CSW]', 'Your seats, role by role.'],
            ['The menu [ap:XSCRU6]', 'Prices at one decimal; the recipes a forklift seeds from.'],
            ['Allocator lines [ap:1Z061L]', 'How a Conductor obeys a line.'],
          ]},
          {group: 'Code', cat: 'al-layer'},
          {list: [
            ['`scripts/oc_posture.py`', '`build_posture`, `read_logins`, `login_line`, `family_table`, `_band`, `aggregate_spend`, `propose_logins`, `spike_state`, `hold_release`.'],
            ['`scripts/oc_allocator_queue.py`', '`run`, `edit`, `lifecycle`, `check`: the thin CLI over `Allocator` for the typed queue, called by the launch, resume and seal events.'],
            ['`scripts/engine/alloc/`', '`Allocator` (sole writer: `commit_directive_and_notify`, `commit_look_checkpoint`, `begin/attach/finish/resolve_external_actuation`), `Room.allocator*` reads, and the one-way post-commit mirrors [ap:153CP4] and [ap:UM3CSW].'],
            ['`scripts/usage_db_quota.py`', '`pace_report`, `_segments`, `_burns`.'],
            ['`scripts/oc_allocator_agent.py`', '`status`, `beat`, `start`, `stop`.'],
            ['`scripts/oc_seat_posture.py`', '`posture_lines`, `next_open`, `read_bands`.'],
            ['`scripts/oc_usage_ledger.py` · `scripts/oc_usage_opendesign.py`', 'Go\'s and Command Code\'s estimates; Open Design\'s real meter.'],
          ]},
        ],
      },
      {
        id: 'al-pages',
        aside: true,
        title: 'Pages and the code',
        sub: 'where a page says otherwise',
        lead: [
          '**This tab follows the code.** These are the places where an allocator page, read on its own, would tell you something else. They are listed so that a page cannot mislead you.',
        ],
        items: [
          {group: 'The pages the allocator runs on', cat: 'al-once'},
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
              ['Job page, *Start-up*', '`allocator_agent` and `posture` *are used only once they exist*.', 'Both exist.'],
              ['Job page, *Why you exist*', 'Its list of plans.', 'It leaves out Ollama Cloud, Command Code and Open Design.'],
              ['Job page §6, *Starts*', '*For a long hold off the queue (MCI)*: tell the Manager when it is a good time to reconsider MCI.', 'MCI is on the status page as `unlined`: not a hold, and sent no line.'],
              ['Seat ladders [ap:UM3CSW], `pools:`', '`claude_reserve_points_a_day: 10`, `openrouter_dollars_a_day: 20`, `wallets: off`.', 'Read by no code. The 10 a day is a constant in `oc_posture.py`.'],
              ['Allocator lines [ap:1Z061L] §1', 'A line arrives as *Dan writes: … (relayed by Manager-Session-NNN)*, or *the allocator\'s own label once the steer tool has one*.', 'The label exists: *Seat allocator writes: … (from Seat allocator, not Dan)*.'],
              ['Allocator lines §7', 'Tell the Manager, *so the allocator can be set to match*, with `allocator hold`, `allocator pin`.', 'Those are the old allocator\'s commands. A hold or pin is now your word, relayed to the agent.'],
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
    title: '📥 Inbox · batched Manager messages',
    columns: ['In plain words', 'Exactly', 'Who does it'],
    jump: true,
    glance: {
      title: 'At a glance',
      sub: 'five steps, from a program\'s message to its answer',
      columns: ['Step', 'Who does it', 'When', 'What comes out'],
      rows: [
        {section: 'ib-reaches', kind: '1 · A message arrives', sub: 'a program writes to the Manager', cells: [
          'A [[Conductor]] or a worker, with a plain `oc.sh steer --manager`; a program, when it stops (the engine\'s [[keeper]]); the Seat allocator, with its notices.',
          'Whenever it writes, while the inbox covers. When it does not cover, the message goes straight to the primary.',
          'An [[item]] in the inbox\'s conversation, `📥7`, labelled with its true sender. The sender gets its [[delivery confirmation]], as always.',
        ]},
        {section: 'ib-sorts', kind: '2 · The inbox sorts it', sub: 'bookkeeping settled, the rest held', cells: [
          '**Inbox-NNN**: one cheap standing session (Grok 4.7 by default), alone on the job.',
          'Within 20 minutes of the message.',
          'Bookkeeping settled; a halt its [[halt bar]] clearly answers, ruled on under your standing permission; everything else held for the batch, the default; an urgent one sent on at once.',
        ]},
        {section: 'ib-batch', kind: '3 · One batch goes to the primary', sub: 'about every 15 minutes', cells: [
          'The engine\'s [[keeper]]: a script, no model.',
          '15 minutes after the first message held, always; at once for an urgent one. Nothing held, nothing sent.',
          'One message to the [[primary]], `📦 Batch B0007 · N items`, delivered once its turn has closed.',
        ]},
        {section: 'ib-answer', kind: '4 · The primary answers once', sub: 'in its own chat, no tool call', cells: [
          '**The primary Manager**: the one that decides, with you.',
          'In its next reply.',
          'One line per item: `B0007.1 → [ap:PROG]: …`, `B0007.2 (noted)`, or `B0007 (hold)`.',
        ]},
        {section: 'ib-relay', kind: '5 · Each answer goes out', sub: 'in the primary\'s own words', cells: [
          'The keeper again: a script, word for word.',
          'As soon as it has read the reply.',
          'One message per answer line, to its program, under the primary\'s own label; the inbox is named only in its closing brackets.',
        ]},
      ],
      whyTitle: 'Why it works this way',
      why: [
        '**One wake answers many messages.** Every message that wakes the primary makes it read its whole conversation again, hundreds of thousands of tokens. One batch about every 15 minutes, answered in one reply with no tool call, turns many wakes into one. {{ib-batch|The batch}}',
        '**The inbox decides only what its halt bar clearly answers.** It settles bookkeeping and, best effort, rules on a halt its [[halt bar]] clearly answers, under your standing permission and labelled so. Everything in doubt goes to the primary: holding is the default. {{ib-sorts|What it settles}}',
        '**Urgent things skip the wait:** a finish, HALT, death or error stop of a program you are waiting on or of a critical one, and its question, which goes to the [[Desk]] first and reaches the primary at once if the Desk does not take it; a message for you or an RTM halt; the allocator\'s money warnings and runaway spike; the tripwire; the engine check. Nothing else: the delivery table says so. {{ib-sorts/ib-s-urgent|Urgent}}',
        '**When it is not covering, messages go straight to the primary.** `oc.sh standing health` says whether it covers. {{ib-fallback|When it is not covering}} · {{ib-today|Where it stands}}',
      ],
    },
    sections: [
      {
        id: 'ib-how',
        title: 'How it works',
        sub: 'what the inbox is, and one message\'s path',
        lead: [
          '**The inbox is one cheap standing session that takes the programs\' messages to the Manager, so that the primary Manager does not wake for each one.** It settles the bookkeeping itself and, best effort, rules on what its [[halt bar]] clearly answers; it holds everything else and sends the primary one batch about every 15 minutes. The primary answers the whole batch in one reply in its own chat, and a script sends each answer to its program, in the primary\'s own words.',
          'It runs the way the allocator does: its own page and its own job page, outside any Manager Session, started and checked with `oc.sh standing` and `oc.sh inbox_agent`. It is not a sub-session. While no `#mgr-watch` page is open, it is also the [[watch]]: about hourly it checks that every program is alive, and quota, and puts what it finds in the batch.',
        ],
        cards: [
          {cat: 'ib-in', title: 'What reaches it', lines: [
            'What programs send the Manager with a plain `oc.sh steer --manager`: Conductors\' and workers\' questions, reports and handoffs; a program\'s stop, through the engine\'s [[keeper]]; and the Seat allocator\'s notices. Your own words to the Manager never do. {{ib-reaches|What reaches it}}',
          ]},
          {cat: 'ib-sort', title: 'What it does itself', lines: [
            'Bookkeeping: an acknowledgement, a report that needs no reply or a progress note, settled with a few words in its history. And, best effort, a ruling on a halt its [[halt bar]] clearly answers, under your standing permission and labelled so. {{ib-sorts|What it settles}}',
          ]},
          {cat: 'ib-answer', title: 'What it never does', lines: [
            'Decide what its halt bar does not clearly answer, or settle a program\'s finish; write the primary\'s words or yours; launch, stop, seal or restart anything; switch a login. In doubt, it holds the message for the primary.',
          ]},
        ],
        items: [
          {group: 'One message, start to end', sub: 'an example as it would read: the formats are the code\'s, the words and times made up', cat: 'ib-batch'},
          {code: [
            '# 1 · a Conductor asks; the inbox receives it as item 7',
            'Conductor -001 of [ap:PROG] writes: 📥7 · Unit 3 needs a second reviewer; may I start one? (from Conductor -001 of [ap:PROG], not Dan; reply with oc.sh steer "[ap:PROG]")',
            '# 2 · the inbox holds it for the batch',
            'oc.sh inbox_agent hold 7 --text-file F --recommends-file R    # F holds: Unit 3 asks to start a second reviewer.  R holds: a Haiku reviewer',
            '# 3 · at 14:27 the keeper sends the batch, once the primary\'s turn has closed',
            'Inbox-001 writes: 📦 Batch B0007 · 1 item · Inbox-001 · 14:27 UTC',
            'B0007.1 · Conductor -001 of [ap:PROG] · 📥7 14:12 · Unit 3 asks to start a second reviewer. Recommends: a Haiku reviewer',
            'Reply in your own chat, one line per item: …',
            '(from Inbox-001, not Dan)',
            '# 4 · the primary answers in its own chat; any other line of its reply is ignored',
            'B0007.1 → [ap:PROG]: Yes: one Haiku reviewer for unit 3.',
            '# 5 · the keeper sends that line on, and the Conductor receives',
            'Manager-Session-306 writes: Yes: one Haiku reviewer for unit 3. (from Manager-Session-306 via Inbox-001, not Dan; reply with oc.sh steer --manager)',
          ]},
          {group: 'Who does what', sub: 'code, the inbox, the primary, or you', cat: 'ib-answer'},
          {table: {
            columns: ['What', 'Who', 'How'],
            rows: [
              ['Which messages reach the inbox', '**Code**', 'While it covers or is starting, a program\'s plain `--manager` and the allocator\'s notices go to it (`oc_managers.current_target`); what the delivery table sends at once from its sender goes straight to the primary.'],
              ['Whether a message is bookkeeping or needs a decision', '**The inbox**, by its job page', 'Its rules are on its job page [ap:Z08PJ3]. Unsure, it holds: a wrong hold costs one line in a batch; a wrong settle loses a question.'],
              ['Whether a message goes at once', '**Code**: the delivery table', '`config/delivery.toml`, read by `engine.seats.policy`: the [[urgent]] cases go at once, the rest in the batch or only in the log; a message no row names goes in the batch.'],
              ['When a batch goes out', '**Code**', 'The engine\'s keeper: 15 minutes from the first message held, always (the `window` line of `config/delivery.toml`), at once for an urgent one.'],
              ['A program\'s stop', '**Code**: the engine\'s keeper', 'Held for the batch with what the script found, or sent at once as the delivery table says; it wakes the inbox only for a HALT.'],
              ['A halt the halt bar clearly answers', '**The inbox**, under your standing permission', 'Best effort, as `Inbox-NNN rules, under [ap:9YT8P2]:`; in any doubt it holds the halt for the primary.'],
              ['Every other answer, ruling and grant', '**The primary**, with you', 'One line per item, in its own chat.'],
              ['What each program receives', '**Code**', 'Each answer line word for word, under the primary\'s own label. A line the primary did not write is never sent.'],
              ['Starting, replacing and stopping the inbox', '**The Manager**, with you', '`oc.sh standing hand-over inbox` and `oc.sh standing stop inbox`; at its context target the inbox hands over to its successor itself, and the engine\'s keeper hands over a holder proved gone.'],
            ],
          }},
        ],
      },
      {
        id: 'ib-reaches',
        title: 'What reaches it',
        sub: 'while it covers; everything else as before',
        lead: [
          '**While the inbox covers, it takes every program\'s question and report instead of the primary.** Each message arrives exactly as it would have reached the Manager, labelled with its true sender, with its item number in front: `Conductor -001 of [ap:PROG] writes: 📥7 · …`. Programs\' stops join them through the engine\'s [[keeper]], and so do its own check-in\'s findings while it is the [[watch]]. Everything else reaches the primary Manager as it always did.',
        ],
        items: [
          {group: 'It takes', cat: 'ib-in'},
          {
            id: 'ib-r-program', cat: 'ib-in', name: 'A program\'s message to the Manager', toc: 'A program\'s message', cmd: 'oc.sh steer --manager',
            in: 'What a Conductor, a worker or a helper sends the Manager: a question, a report, a handoff, a request for a grant.',
            lives: 'A plain `oc.sh steer --manager` from anyone but a Manager, while the inbox covers or is starting.',
            back: '**Code** routes it; the inbox reads it.',
            fields: [
              ['How it arrives', '`Conductor -001 of [ap:PROG] writes: 📥7 · ‹its words› (from Conductor -001 of [ap:PROG], not Dan; reply with oc.sh steer "[ap:PROG]")`: the sender\'s own label, unchanged, its item number first.'],
              ['What the sender gets', 'Its [[delivery confirmation]], as before. The answer comes later: the primary\'s words, relayed by the inbox.'],
              ['Recorded', 'As before: a Conductor\'s in its program\'s [[📁 Working notes]], a worker\'s under its own socket.'],
            ],
            fine: [
              '- Capped at 1,500 characters, as a message to a Manager is; detail goes by handle.',
              '- Code: `oc_managers.current_target`, `oc_steer.run_inbox`, `oc_inbox_agent.admit` and `arrived`.',
            ],
          },
          {
            id: 'ib-r-allocator', cat: 'ib-in', name: 'The allocator\'s notices', cmd: 'oc.sh steer --manager primary --allocator',
            in: 'The Seat allocator\'s notice to the Manager: a start worth making, a wall, a login moved, a program stuck.',
            lives: 'Goes to the inbox while it covers, even though it names `--manager primary`. Its money warnings and its runaway spike go straight to the primary.',
            back: '**Code** routes it; the inbox holds it.',
            fields: [
              ['How it arrives', '`Seat allocator writes: 📥8 · … (from Seat allocator, not Dan)`.'],
              ['Why by code', 'The allocator\'s job page still says `--manager primary`: the route is in the code, so the page needs no change.'],
            ],
          },
          {
            id: 'ib-r-finish', cat: 'ib-in', name: 'A program finishing',
            in: 'A quick or full program\'s Conductor stopping: a clean finish, a HALT, a PARTIAL, a stop without a Result or a HALT, or gone.',
            lives: 'The engine\'s [[keeper]] holds it for the next batch, or sends it at once as the delivery table says (for a program you are marked as waiting on, or a critical one): a clean finish as `[ap:X] finished, Result ready`, so the primary relays it; any other stop with what the script found. Never settled silently.',
            back: '**Code**: the keeper puts it in the batch; the primary relays it.',
            fields: [
              ['How it is watched', 'Every Conductor start (`oc.sh quick`, `oc.sh launch`, a forklift\'s, a self-resume) registers its program with the engine for the Manager on duty, whether or not the inbox covers, and prints `📥 The engine watches [ap:PROG] … for the Manager on duty: … arm no doorbell of your own.` in place of the 🛎️ line. Anything else: `oc.sh inbox_agent watch ‹id›`.'],
              ['When it rings', 'Only when the program\'s state changed: a new Result, a HALT, a PARTIAL, a question, a death. A turn that changed nothing after a relay, an `oc.sh ask` or a resume is only logged; after your word or a Manager\'s, it rings once; in doubt, it rings.'],
              ['A HALT', 'While the inbox covers, wakes it for its [[halt bar]]: it rules on it, or leaves it held for the batch. Any other stop is held by script, without waking the inbox.'],
              ['A forklift\'s own call', 'Its `--fork-self` call stays the Manager\'s doorbell. When it waits for its quick program\'s end (`RING: AT END` or `--doorbell program`), it can claim the stop from the inbox and bring it with its own report. If it cannot claim the stop, it rings when the fork ends. The inbox counts the stop as delivered only once the stop\'s own text is in the Manager\'s conversation (on Claude Code, once the Manager has read the call\'s output; its notice only points to it). If the call ends before the program stops, or if its report never reaches the Manager, the inbox\'s batch carries the stop.'],
              ['Not covering', 'The engine still watches, for the Manager on duty: its stops still reach the primary at once or in the batch. Only while the keeper is down does the Manager arm its own doorbells.'],
            ],
            fine: [
              '- The keeper looks at each watched Conductor every pass and follows a handover to the program\'s newest Conductor; a repeat never rings.',
              '- `oc.sh inbox_agent watches` and `oc.sh doorbells` list what it watches, and whether the keeper is live.',
              '- Code: `engine.switchboard.watches`; `oc_inbox_agent.watch`, `ring`, `ring_facts`; `oc_launch.inbox_watch`; `oc_seat.fork_wait` (`forklift_wait` is its older name).',
            ],
          },
          {
            id: 'ib-r-checkin', cat: 'ib-in', name: 'Its own hourly check-in', toc: 'Its check-in', cmd: 'oc.sh inbox_agent finding KEY --text-file F',
            in: 'While no `#mgr-watch` page is open, the inbox is the [[watch]]: about hourly it checks that every program is alive, and quota.',
            lives: 'Each finding (a program stuck or stalled, a HALT nobody asked about, a quota line crossed) is held for the batch once; a quiet check sends nothing.',
            back: '**The inbox** checks; the batch carries what it finds.',
            fields: [
              ['Who is the watch', '`oc.sh managers` says so: `Watch: the inbox agent Inbox-NNN, as no sub-session carries #mgr-watch`. A `#mgr-watch` page, once open, is the watch instead.'],
              ['The primary\'s own check-in', 'Stops once the watch covers (its check-in not late, and the keeper running); until then the primary keeps checking.'],
            ],
            fine: [
              '- The engine\'s [[keeper]] wakes it when its check-in is due, every 50 minutes; it ends each check with `oc.sh standing done watch check-in`, which sets the next. Its first check records what has already stopped as known.',
              '- Quota is the allocator\'s while the allocator covers.',
              '- Code: `oc_inbox_agent.finding`, `oc_managers.current_watch`; its job page [ap:Z08PJ3], *The hourly check-in*.',
            ],
          },
          {
            id: 'ib-r-replies', cat: 'ib-in', name: 'Replies to the primary', small: true,
            in: 'A program answering something the primary sent it directly.',
            lives: 'While the inbox covers, the primary\'s own messages to programs end `reply with oc.sh steer --manager`, so the reply is batched too.',
            back: '**Code** writes that route; the program follows it.',
          },
          {
            id: 'ib-r-inbox', cat: 'ib-in', name: 'A word to the inbox itself', small: true, cmd: 'oc.sh steer --manager inbox',
            in: 'The primary telling the inbox something about its own work.',
            lives: 'Reaches the inbox while it covers, is starting or is overdue (a word wakes an overdue inbox); never a stopped one.',
            back: '**The primary** sends it; the inbox does what it says.',
          },
          {group: 'Still straight to the primary', cat: 'ib-answer'},
          {table: {
            columns: ['What', 'Where it goes', 'Why'],
            rows: [
              ['Your own words to the Manager', 'The primary, as always', 'You talk to the Manager; the inbox takes only what programs send.'],
              ['`--manager primary` from anyone but the allocator', 'The primary itself', 'The watch\'s escalations use it, and so do the inbox\'s own batches.'],
              ['A Manager\'s own plain `--manager`', 'The current primary', 'A Manager never reaches the inbox by accident.'],
              ['A fork\'s own call (`--fork-self`)', 'The Manager', 'It stays the Manager\'s doorbell, one for every fork; programs\' finishes go to the batch.'],
              ['Watch-coverage notices', 'The current primary', 'Only the primary can stop or restore its own check-in.'],
            ],
          }},
        ],
      },
      {
        id: 'ib-sorts',
        title: 'What it settles',
        sub: 'and what it never decides',
        lead: [
          '**Every message gets exactly one [[disposition]] within 20 minutes.** The inbox reads it and runs one command: settle it, answer it, rule on a clear halt, hold it for the batch, or send it on at once. It decides only what its [[halt bar]] clearly answers, as its own ruling under your standing permission, and holds everything in doubt for the primary. Holding is the default.',
          'Its whole instruction is its job page, [ap:Z08PJ3]: short, concrete rules written for a cheap model. A message left longer than 20 minutes makes it read overdue, and messages then go straight to the Manager again.',
        ],
        items: [
          {group: 'Bookkeeping: it settles it', cat: 'ib-sort'},
          {
            id: 'ib-s-done', cat: 'ib-sort', name: 'Settle it', cmd: 'oc.sh inbox_agent done N --note-file F',
            in: 'An acknowledgement, a report that needs no reply, a progress note, a record-only report, a queue confirmation.',
            lives: 'Settled with a few words in its history. Nothing is sent; the primary never sees it.',
            back: '**The inbox**, by its job page.',
            fields: [
              ['Unsure', 'It holds instead: a wrong hold costs one line in a batch; a wrong settle loses a question.'],
              ['Never a finish', 'A program\'s finish is never settled here: the engine\'s [[keeper]] holds it for the batch as `[ap:X] finished, Result ready` (or sends it at once, as the delivery table says), so the primary relays it.'],
            ],
          },
          {
            id: 'ib-s-reply', cat: 'ib-sort', name: 'Answer it from the record', small: true, cmd: 'oc.sh inbox_agent reply N --file F',
            in: 'A question it can answer without deciding anything: where a record is, or that the question is batched for the Manager.',
            lives: 'One message to the sender\'s own route, labelled as its own: `Inbox-NNN writes: …`. Kept rare: each one wakes a Conductor.',
            back: '**The inbox**; never a ruling.',
          },
          {group: 'A halt its bar clearly answers', cat: 'ib-sort'},
          {
            id: 'ib-s-halt', cat: 'ib-sort', name: 'Rule on a clear halt', toc: 'A clear halt', cmd: 'oc.sh inbox_agent rule N --file F', tag: 'by its halt bar, under your standing permission',
            in: 'A program\'s HALT or question that its [[halt bar]] clearly answers.',
            lives: 'Its own ruling, best effort, sent as `Inbox-NNN rules, under [ap:9YT8P2]: …`: under your standing permission, never as the primary\'s words or yours. Anything in doubt is held for the batch.',
            back: '**The inbox**, by that bar; doubt means batch.',
            fields: [
              ['The bar', 'It rules only when the halt clearly asks just to look (diagnose, reproduce, measure: always yes), widens a route or a stop the Conductor set for itself, or is answered by its own recommendation. Never your guardrails (irreversible loss, shared databases, live deployments, credentials, money, another person\'s work), a fix that is really a new project, a ceiling you fixed yourself, a conflict, or anything it is unsure of. The whole bar: its job page [ap:Z08PJ3], *The halt bar*.'],
              ['What the program does', 'Records it as a DECISION under your standing permission, clears only that pause and carries on. You or the primary may override it.'],
            ],
            fine: [
              '- Logged `ruled` in its history; the steer is recorded in the program\'s working notes.',
              '- Code: `oc_inbox_agent.reply` with `rules` (the `rule` verb); `oc_steer` (`INBOX_PERMISSION`) refuses any other ruling from the inbox.',
            ],
          },
          {group: 'Anything in doubt: it holds it for the primary', cat: 'ib-batch'},
          {
            id: 'ib-s-hold', cat: 'ib-batch', name: 'Hold it for the batch', cmd: 'oc.sh inbox_agent hold N --text-file F --recommends-file R',
            in: 'Anything in doubt: a question, a request for a grant or a permission, a HALT the bar does not clearly answer, a handoff asking for a successor, an act only the primary does (a launch, a seal, a restart, a login), the allocator\'s notices.',
            lives: 'One or two lines the primary can answer without opening anything, every handle the sender gave kept, and the sender\'s recommendation when it gave one.',
            back: '**The inbox** writes the summary; the batch carries it.',
            fields: [
              ['What the primary reads', 'The inbox\'s summary, not the whole message: its handles lead to the original, which stays recorded where the sender\'s messages always are.'],
            ],
          },
          {
            id: 'ib-s-urgent', cat: 'ib-batch', name: 'Send it on at once', toc: 'Urgent', cmd: 'oc.sh inbox_agent hold N --urgent --text-file F',
            in: 'What the delivery table sends at once: the few things that must not wait for the batch.',
            lives: 'A finish, HALT, death or error stop (a turn that ended on an error) of a program you are waiting on (the Manager\'s mark, `oc.sh standing wait-on`) or of a critical one (its status-page entry says `class: critical`), and that program\'s question, which goes to the [[Desk]] first; a message addressed to you (it opens `MESSAGE FOR DAN` or `For Dan`) and an `RTM question · halt`; the allocator\'s money warnings (paid overage possible, a banked click needed, spend near a limit you set) and its runaway spike; the tripwire; the engine check.',
            back: '**Code**, by the delivery table; the inbox adds `--urgent` only for one of these in a message\'s own words; the keeper sends it.',
            fields: [
              ['How each arrives', 'A message for you, an RTM halt, the allocator\'s money warnings and runaway spike, and the tripwire go straight to the primary from their sender, whoever is on duty: they never reach the inbox. A program\'s finish, HALT, PARTIAL, death or error stop goes at once from the engine\'s [[keeper]], a copy to the primary first. A program\'s question goes at once to the [[Desk]] first: a watch\'s question ring, and a message the inbox holds from a program you are waiting on, or a critical one, sent at once by `hold` itself (a HALT it states only in words counts as its question). Whatever the Desk does not take reaches the primary at once. `hold --urgent` keeps the copy first, for a message\'s own at-once words.'],
              ['The engine check', 'When `oc-engine` has not passed for five minutes (hung, stopped, restarting, or its store unreadable), the engine check (`oc-engine-check.timer`, every minute, outside the keeper) tells the primary at once, and once more when passes resume. It never waits for the batch: the keeper that sends the batch is what stopped.'],
            ],
            fine: [
              '- Those and nothing else: everything else waits for the batch, even when it sounds important, and a message no row names goes in the batch.',
              '- The table is `config/delivery.toml`; `oc.sh standing delivery` prints it in words. Code reads `class: critical` from 🎛️ ALLOCATOR QUEUE [ap:153CP4], at most every five minutes; a program\'s finish sent at once ends your wait on it.',
              '- Code: `engine.seats.policy.classify`; `oc_inbox_agent.hold` (`delivery_of`).',
            ],
          },
          {group: 'Never', cat: 'ib-answer'},
          {list: [
            ['Decide beyond its halt bar', 'Everything in doubt goes to the primary. A halt it rules on is one its [[halt bar]] clearly answers, under your standing permission, labelled `Inbox-NNN rules, under [ap:9YT8P2]:`.'],
            ['Speak for the primary or for you', 'Only the engine\'s keeper sends the primary\'s answers, word for word from its reply.'],
            ['Settle a program\'s finish', 'Every finish rides the batch, so the primary relays it.'],
            ['Act on programs', 'Never launch, stop, interrupt, resume, seal or restart anything, switch a login, or edit a program\'s records or the status page.'],
            ['Write to the primary outside a batch', 'Except an urgent message.'],
            ['Start helpers', 'It works alone.'],
          ]},
        ],
      },
      {
        id: 'ib-batch',
        title: 'The batch',
        sub: 'about every 15 minutes, always',
        lead: [
          '**The first message held opens a [[batch window]]; when it closes, one [[batch]] carries everything held.** The window is 15 minutes, always. The engine\'s [[keeper]], a background service with no model, sends the batch to the current primary once the primary\'s turn has closed, so it never lands in the middle of your conversation. Nothing held: nothing is sent.',
        ],
        items: [
          {
            id: 'ib-b-window', cat: 'ib-batch', name: 'The window',
            in: 'How long held messages wait to go to the primary together.',
            lives: '15 minutes from the first message held, always. Later messages join the open window.',
            back: '**Code**: the delivery table\'s `window` line, read when the window opens.',
            fields: [
              ['Where it is set', 'One line of the delivery table, `config/delivery.toml`: the table of what reaches you at once, in the batch or only in the log. `oc.sh standing delivery` prints it in words. Claude running hot does not change it.'],
              ['No idle wakes', 'Nothing is armed for the batch: the engine\'s [[keeper]] sends it, and an empty inbox sends nothing. A program\'s stop is held for the batch by script and wakes the inbox only for a HALT; while it is the [[watch]], its hourly check-in is its one regular wake.'],
            ],
            fine: [
              '- A delivery table that cannot be read keeps 15 minutes.',
              '- Items the primary left without an answer open a new 15-minute window.',
              '- Code: `oc_inbox_agent.hold`, `engine.seats.policy.window`, `engine.seats.queue.due`.',
            ],
          },
          {
            id: 'ib-b-urgent', cat: 'ib-batch', name: 'Urgent: at once',
            in: 'An [[urgent]] item in the inbox\'s queue: a program\'s stop or a held message the delivery table sends at once.',
            lives: 'Goes out as `⚡ Urgent B0007` at once, without waiting for the window or for the primary\'s turn to close, nor for an earlier batch\'s reply, with whatever else waits.',
            back: '**Code**: the delivery table classes it; the keeper sends it.',
          },
          {
            id: 'ib-b-message', cat: 'ib-batch', name: 'What the primary reads',
            in: 'One message, labelled as the inbox\'s own.',
            lives: '`📦 Batch B0007 · N items · Inbox-NNN · HH:MM UTC`, then a line per item: its id `B0007.N`, sender and program, `📥N` and the time, the inbox\'s summary, the sender\'s recommendation, how often it was asked before; then the reply format.',
            back: '**Code** writes it from what the inbox held.',
            fields: [
              ['Its size', 'Up to 8,000 characters (a program\'s own message to a Manager stops at 1,500), so the primary rarely has to open anything.'],
              ['When', 'Once the primary\'s turn has closed: never into your conversation in progress. A primary still mid-turn is tried again every 30 seconds until its turn closes.'],
              ['Recorded', 'Each batch is kept under the inbox\'s session page as `📨 Steer · for the Manager …`.'],
            ],
            fine: [
              '- Code: `engine.seats.batch.advance` (one step each pass of the keeper; `oc.sh inbox_agent tick` runs it by hand), `compose_batch`; the 8,000 is `oc_steer.INBOX_CAP`.',
            ],
          },
        ],
      },
      {
        id: 'ib-answer',
        title: 'How the primary answers',
        sub: 'one reply in its own chat; only this batch\'s lines go out',
        lead: [
          '**The primary answers a whole batch in one reply in its own chat, with no tool call.** One line per item, each starting with the batch\'s id. The engine\'s [[keeper]] reads that reply from the primary\'s conversation and sends each [[answer line]] to its program; every other line is ignored, so the primary can think aloud or talk to you around them.',
        ],
        items: [
          {group: 'The answer lines', cat: 'ib-answer'},
          {
            id: 'ib-a-writes', cat: 'ib-answer', name: 'An answer', cmd: 'B0007.N → [ap:PROG]: your words',
            in: 'The primary\'s words to the program that asked.',
            lives: 'Sent as `Manager-Session-NNN writes: … (from Manager-Session-NNN via Inbox-NNN, not Dan; reply with oc.sh steer --manager)`.',
            back: '**The primary** writes it; **code** sends it word for word.',
            fields: [
              ['To whom', 'The program\'s current Conductor; or, when the item came from a worker and the line names that worker\'s program, the worker itself.'],
              ['Recorded', 'Each one, as a `📨 Steer` in the program\'s working notes or under the worker\'s socket.'],
            ],
          },
          {
            id: 'ib-a-rules', cat: 'ib-answer', name: 'A ruling of its own', cmd: 'B0007.N → [ap:PROG] (rules, under [ap:X]): your words',
            in: 'The primary ruling in its own name, under a delegation you recorded.',
            lives: 'Sent as `Manager-Session-NNN rules, under [ap:X]: …`, the same as if the primary had sent it itself, the inbox named in the tail.',
            back: '**The primary** rules; **code** keeps its label.',
          },
          {
            id: 'ib-a-dan', cat: 'ib-answer', name: 'Your ruling, relayed', cmd: 'B0007.N → [ap:PROG] (Dan rules): your words',
            in: 'A ruling of yours the primary passes on: your words, quoted, and at most one plain sentence of what they decide.',
            lives: 'Sent as `Dan rules: … (relayed by Manager-Session-NNN via Inbox-NNN)`.',
            back: '**You** rule; the primary writes the line; **code** sends it.',
            fields: [
              ['Its own reading', 'Anything the primary adds goes on a second line for the same item and program, in the same reply: `B0007.N → [ap:PROG] (adds): its words`. It is sent in the same message as your ruling, below your words, labelled `Manager-Session-NNN adds (its reading, not Dan\'s):`.'],
              ['An `(adds)` line alone', 'With no `(Dan rules)` line for that item and program, it goes out as the primary\'s own words: `Manager-Session-NNN writes: …`.'],
            ],
          },
          {
            id: 'ib-a-noted', cat: 'ib-answer', name: 'Noted', small: true, cmd: 'B0007.N (noted)',
            in: 'Nothing to send: the primary has read it.',
            lives: 'The item is settled; no message goes out.',
            back: '**The primary**.',
          },
          {
            id: 'ib-a-hold', cat: 'ib-answer', name: 'Not now', small: true, cmd: 'B0007 (hold)',
            in: 'Keep the items for later.',
            lives: 'Every item without an answer line stays open and rides the next batch.',
            back: '**The primary**.',
          },
          {group: 'The guard', sub: 'nothing is guessed', cat: 'ib-batch'},
          {
            id: 'ib-a-guard', cat: 'ib-batch', name: 'Only this batch\'s lines go out', toc: 'Only its lines',
            in: 'What the keeper takes from the primary\'s reply.',
            lives: 'Only lines that start with this batch\'s id in one of the forms above. Every other line is ignored; a line naming an item the batch does not have is reported, never sent.',
            back: '**Code**: it never guesses.',
            fields: [
              ['No answer line at all', 'The keeper asks the primary once, in one short message, and never guesses. A second reply without one leaves the items for the next batch.'],
              ['An item with no line', 'It rides the next batch, marked with how often it was asked before.'],
              ['Never twice', 'A line already sent is never sent again.'],
            ],
            fine: [
              '- `->`, `⟶` and `=>` read as the arrow; `(no reply)` and `(done)` as `(noted)`. A line may start with a bullet or a quote mark.',
              '- Code: `engine.seats.batch.parse_reply` (`REPLY_LINE`), `advance`.',
            ],
          },
        ],
      },
      {
        id: 'ib-relay',
        title: 'What each program receives',
        sub: 'the primary\'s words and label; the inbox only in the tail',
        lead: [
          '**Each answer line becomes one [[relay]]: a message to its program under the primary\'s own label, byte for byte.** The inbox is named only in the closing brackets. A Conductor always sees who decided (the primary, or you through it) and who carried it (the inbox), and replies the usual way, which brings its reply to the inbox for the next batch.',
        ],
        items: [
          {table: {
            columns: ['The primary writes', 'The program receives'],
            rows: [
              ['`B0007.1 → [ap:PROG]: Yes, start it.`', '`Manager-Session-306 writes: Yes, start it. (from Manager-Session-306 via Inbox-001, not Dan; reply with oc.sh steer --manager)`'],
              ['`B0007.2 → [ap:PROG] (rules, under [ap:X]): Pause unit 4.`', '`Manager-Session-306 rules, under [ap:X]: Pause unit 4. (from Manager-Session-306 via Inbox-001, not Dan; reply with oc.sh steer --manager)`'],
              ['`B0007.3 → [ap:PROG] (Dan rules): Ship it tonight.`', '`Dan rules: Ship it tonight. (relayed by Manager-Session-306 via Inbox-001)`'],
              ['`B0007.3 → [ap:PROG] (Dan rules): Ship it tonight.` with a second line, `B0007.3 → [ap:PROG] (adds): I read tonight as before the 22:00 UTC backup.`', 'One message, your words first: `Dan rules: Ship it tonight.`, then `Manager-Session-306 adds (its reading, not Dan\'s): I read tonight as before the 22:00 UTC backup.`, then `(relayed by Manager-Session-306 via Inbox-001)`'],
              ['`B0007.4 (noted)`', 'Nothing: the item is settled.'],
              ['`B0007 (hold)`', 'Nothing yet: every item without a line rides the next batch.'],
            ],
          }},
          {
            id: 'ib-l-label', cat: 'ib-relay', name: 'The label',
            in: 'Who decided, and who carried it.',
            lives: 'The primary\'s own head (`Manager-Session-NNN writes:`, `… rules, under [ap:X]:` or `Dan rules:`) and a tail naming the inbox: `(from Manager-Session-NNN via Inbox-NNN, not Dan; …)` or `(relayed by Manager-Session-NNN via Inbox-NNN)`.',
            back: '**Code**: the inbox cannot change it.',
            fields: [
              ['Only from code', 'The relay is reachable only from the inbox\'s own script, never as a command-line flag: nobody can type a message in the primary\'s name through it.'],
              ['Read as before', 'The head is unchanged, so whatever reads a message\'s sender from its head reads these as it always did.'],
            ],
            fine: [
              '- Code: `oc_steer.voice` (`relay`), `oc_steer.compose` (`via`), `LABEL_TAIL`.',
            ],
          },
          {
            id: 'ib-l-own', cat: 'ib-relay', name: 'The inbox\'s own words', small: true,
            in: 'What the inbox says for itself: a bookkeeping answer, a ruling on a clear halt, or a batch.',
            lives: 'Labelled as its own: `Inbox-NNN writes: … (from Inbox-NNN, not Dan; …)`, or for a ruling `Inbox-NNN rules, under [ap:9YT8P2]: …`. Never the primary\'s words or yours.',
            back: '**The inbox**.',
          },
        ],
      },
      {
        id: 'ib-fallback',
        title: 'When it is not covering',
        sub: 'overdue or stopped: messages go straight to the primary',
        lead: [
          '**When the inbox is not covering, every message goes straight to the current primary.** An inbox that stops answering reads overdue within 20 minutes; from then on, messages go to the primary.',
        ],
        items: [
          {table: {
            columns: ['Status', 'Programs\' messages go to', 'What makes it so'],
            rows: [
              ['**covering**', 'The inbox', 'Past its first 30 minutes, nothing late, and its session alive.'],
              ['**starting**', 'The inbox', 'Its first 30 minutes after a handover (the role\'s grace).'],
              ['**overdue**', 'The current primary', 'A message waiting 20 minutes for its disposition; a due batch not out 10 minutes after its time; its session gone (the engine\'s keeper then hands the role over).'],
              ['**stopped**', 'The current primary', 'Stood down, or never started.'],
            ],
          }},
          {text: [
            '**What it already held stays held.** Those messages wait in its queue (`oc.sh inbox_agent queue`) and go out in the next batch, which the engine\'s [[keeper]] sends whether or not the inbox is awake, or move to its successor at a handoff.',
            '**The programs the engine watches stay watched:** the watches are the Manager on duty\'s, so their stops still reach the primary at once or in the batch. Only while the keeper is down do new launches print the 🛎️ line again, with the Manager arming its own doorbells; `oc.sh inbox_agent watches` lists the programs already watched.',
            '**`oc.sh managers` shows it.** Its `Inbox:` line reads overdue with the reason, and `Programs ask:` names whoever takes the messages now.',
          ]},
        ],
      },
      {
        id: 'ib-start',
        title: 'Starting and checking it',
        sub: 'the start line, its status, oc.sh managers, its history in the App',
        lead: [
          '**The Manager starts the inbox with you; then it is checked like the allocator.** One command starts it; `status` says whether it covers; `oc.sh managers` shows it beside the allocator; its history shows what became of every message, and in the App, **Programs → Standing agents → 📥 Inbox → 📜 History** shows it to you.',
        ],
        items: [
          {group: 'Start and check', cat: 'ib-you'},
          {
            id: 'ib-c-start', cat: 'ib-you', name: 'Start it', cmd: 'oc.sh standing hand-over inbox',
            in: 'Starts the next Inbox-NNN, or the first, on a new page of its own.',
            lives: 'The first seat on the inbox\'s ladder that is not hot or at its wall, registered as **starting**; Grok 4.7 when the ladder cannot be read. Never two at once: the handover stands the last holder down.',
            back: '**The Manager**, with you.',
            run: [
              'bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh standing hand-over inbox',
              '# then: starting for its first 30 minutes, then covering',
              'oc.sh standing health inbox',
            ],
            fields: [
              ['Its page', 'A new page in the 📥 INBOX Dock with the next number, `Inbox-NNN`, its note the inbox\'s launch template [ap:MUYUJ9]; `--page "[ap:P]"` names one instead. Its job page [ap:Z08PJ3] is its whole instruction.'],
              ['Its first turn', 'It reads its job page, checks that it holds the role (`oc.sh standing holder inbox`) and settles what was waiting; it arms nothing in the background: the engine\'s [[keeper]] sends its batches, watches the programs and wakes it for its hourly check-in.'],
              ['Covering', 'Starting for its first 30 minutes (the role\'s grace), then covering; programs\' messages reach it from the start. It reads overdue only for a message left 20 minutes, a batch not out 10 minutes after its time, or a session its backend calls gone.'],
              ['Never two', 'The role has one holder at a time: the handover ends the last tenure and sends the old holder one stand-down line. The shim `oc.sh inbox_agent start` refuses while an inbox covers or is starting, unless `--successor-of` names it.'],
              ['Its shim', '`oc.sh inbox_agent start [--page "[ap:P]"] [--model kimi | --model gpt | --agent quick-…] [--successor-of ID]` runs the same handover.'],
            ],
            fine: [
              '- `--agent quick-…` starts another seat, `--carry FILE` hands the successor a short note, `--to SESSION` adopts a session already running, `--dry-run` says what would happen. The shim\'s `--model kimi` is Kimi, `--model gpt` GPT-6.1 Sol; an unknown `--model` warns and leaves the pick to the ladder.',
              '- The ladder is SEAT LADDERS [ap:UM3CSW]. A standing quick seat on its own usage row, `MGR_TOOL.inbox`, with a context target of 30%.',
              '- Code: `engine.seats.handover` (`oc.sh standing hand-over`); `oc_inbox_agent.start` (the shim) and `agent_for`; `[role.inbox]` in `config/standing_roles.toml`.',
            ],
          },
          {
            id: 'ib-c-status', cat: 'ib-you', name: 'Is it covering?', cmd: 'oc.sh inbox_agent status',
            in: 'Whether the inbox is taking the programs\' messages now.',
            lives: '**covering** · **starting** · **overdue** · **stopped** (exit 0 · 3 · 4 · 5), with who, its page and why.',
            back: '**Code**, from its state and its session\'s liveness.',
            runLabel: 'How it reads',
            run: [
              'Inbox: covering · Inbox-001 ses_… · page [ap:P4IUX5] · Inbox-001 since 14:05 UTC; 2 waiting, batch due 14:27 UTC · host: alive (OpenCode)',
            ],
            fields: [
              ['In the App', 'Programs → Standing agents: its row shows the same status word, and ▤ (on the phone **Chat ›**) opens its conversation.'],
              ['Every role at once', '`oc.sh standing health` reads the inbox beside the allocator, the primary and the watch. Every role reads **unknown** while the engine\'s keeper has not run for five minutes (`oc.sh managers` says so first); this status then reads stopped.'],
              ['JSON', '`--json`: `status`, `session`, `page`, `title`, `agent`, `last_wake_at`, `next_wake_at`, `due_at`, `wakes`, `host`, `reason`, `open`, `unhandled`, `out` (the batch out with the primary), `watching` (the programs the engine watches).'],
              ['Overdue or stopped', 'Messages go straight to the primary: {{ib-fallback|When it is not covering}}.'],
            ],
          },
          {
            id: 'ib-c-managers', cat: 'ib-you', name: 'Beside everything else', cmd: 'oc.sh managers',
            in: 'The Manager directory: who takes what.',
            lives: 'An `Inbox:` line, the same status line, under `Allocator:`; `Programs ask:` naming the inbox while it covers; and `Watch:` naming it while it is the [[watch]].',
            back: '**Code**.',
            fields: [
              ['JSON', '`oc.sh managers --json` carries `inbox_agent`, `programs_ask` with id `inbox` while it covers, and `watch` with kind `inbox` while it is the watch.'],
            ],
          },
          {group: 'What it did', cat: 'ib-record'},
          {
            id: 'ib-c-log', cat: 'ib-record', name: 'Its history', cmd: 'oc.sh inbox_agent log',
            in: 'Every message in, and what became of it.',
            lives: 'One line an event: in, held, urgent, settled, answered or ruled by the inbox, batch sent, answered by the primary, relayed, noted; and the engine\'s watches: each program\'s new input and its cause, each ring, each turn end only logged. `--since 2h` (6 hours and newest 50 events by default; `0` or `all` for everything), `--all` (or `--limit 0`) for every event in the window, `-v` for low-level engine journal lines, `--json`.',
            back: '**Code** writes it as it goes; anyone reads it.',
            runLabel: 'How it reads (an example)',
            run: [
              '## 2026-11-19 (UTC)',
              '14:12 📥7 in · Conductor -001 of [ap:PROG] · Unit 3 needs a second reviewer; may I start one?',
              '14:12 ⏸ 7 held for the next batch · Unit 3 asks to start a second reviewer.',
              '14:20 📥8 in · Conductor -001 of [ap:DOCS] · Leg 2 landed; nothing needed.',
              '14:20 ✓ 8 settled, no reply · leg 2 landed',
              '14:27 📦 B0007 → Manager-Session-306 · items 7',
              '14:31 💬 B0007 answered by the primary · 1 line(s)',
              '14:31 ➜ B0007 → [ap:PROG] · writes · Yes: one Haiku reviewer for unit 3.',
            ],
            fields: [
              ['In the App', '**Programs → Standing agents → 📥 Inbox → 📜 History** (on the phone **History ›**): **Items** (each message, from in to relayed), **Batches** (each batch as the primary read it, its reply, its relays) and **Log** (every event), over 24 h, 7 days or all.'],
              ['In Workflowy', 'After each batch, the day\'s history is copied under the inbox\'s session page as `📜 Inbox log · YYYY-MM-DD`: open it in the App\'s 📄 View. Each batch is kept there too, as `📨 Steer · for the Manager …`.'],
              ['What is open now', '`oc.sh inbox_agent queue`: the messages the next batch carries.'],
              ['On disk', 'The engine\'s store, `~/.local/state/opencode-companion/engine/engine.sqlite3`: who holds the inbox, its queue (open messages, batches, the batch window), the watches and the journal. The history is `~/.local/state/opencode-companion/inbox-agent/log.jsonl`, only ever appended to, read with the store\'s journal.'],
            ],
          },
          {
            id: 'ib-c-desk', cat: 'ib-record', name: 'The Desk\'s decisions', cmd: 'oc.sh desk history --since 24h',
            in: 'Every ruling the [[Desk]] made on the batches\' questions, newest first, whatever its outcome.',
            lives: 'In the App: **View ⋯ → ⚖️ Desk decisions**, on the desktop and the phone. A Desk message in the conversation shows a compact title wrapping to three lines per ruling: **ℹ️** information, or **✋** only for an active card that is yours to decide, its program and **View ↗**. One tap opens its whole card, scrolled to and highlighted. Any `DR-YYYYMMDD-NNN` id in a Manager reply opens it too. The Manager receives the whole stamped record; source Copy stays exact. In View, **✋** waits on you, **ℹ️** reached the Manager with no decision needed, **☑️** was decided without being sent there, **Sent to you** filters by that routing rather than delivery, and an orange ring on **ℹ️** in either view means worth your attention, still no decision needed. Under the question, **💡 What is being asked** opens the report’s plain-words lead (closed by default), or a quiet line says when it started or why it did not; the top right offers **Report ↗** in a new tab, **⏳** while writing, or **Generate report** for any card without one, which starts it without confirmation, refreshes the card and keeps any refusal in that quiet line.',
            back: '**Code** reads the ruling files; nothing here changes a ruling.',
            fields: [
              ['Filters', 'The window (hour, 6 hours, day, week, all), outcome (settled, going ahead, decided, a card for you, to the Manager, parked, returned), and under **More** the state, program, evidence and words. A direct ruling link clears filters that would hide it.'],
              ['The levels', 'A ruling is always L5 (*a proxy ruling · Not Dan*). Beside it, one badge per [[evidence level]] it rests on, with its count: green **L1 · Dan\'s own words**, then L2 to L6, and the facts apart; *none of Dan\'s own words* when its quotations are all below L1. Its fold lists each grill note with its own badge, **✓ verified** and when the words were said. A ruling with no such data shows no badge.'],
              ['Evidence filter', '*Rests on Dan\'s own words (L1)*, *Quoted words below L1 only*, or *No quoted words* (facts, or nothing).'],
              ['Overrule', '`oc.sh desk overrule DR-…`, for you or the Manager to run; the view only shows it. A returned, overruled or wiped ruling has none.'],
              ['On disk', 'nexus-data, `memory/rulings/YYYY/MM/DD/DR-*.md`, one record each; `oc.sh desk history --json` reads every one (`desk settled` lists only the settled).'],
            ],
            fine: [
              '- The App\'s server runs `oc.sh desk history --json` off the request thread and reuses a window\'s reading for 15 seconds; ↻ reads again. A narrower window shows at once from a wider one already read.',
              '- Code: `scripts/oc_desk.py` (`cmd_history`, over `read_rulings`); `transcription-pane/desk_history.py`; `static/desk-history.js`.',
            ],
          },
          {
            id: 'ib-c-stop', cat: 'ib-you', name: 'Stop or replace it', small: true, cmd: 'oc.sh standing stop inbox',
            in: 'A stand-down: messages go straight to the primary at once.',
            lives: 'Stands the role down, with no successor; it ends no process. `oc.sh inbox_agent stop --session ID`, naming the holder, is its shim. To replace it instead: `oc.sh standing hand-over inbox`. At its context target (30%) the inbox runs `oc.sh standing hand-over inbox --carry FILE` itself. The queue is the role\'s, so its open messages go on to the next holder; the watches are the Manager on duty\'s and need no moving.',
            back: '**The Manager**; the inbox at its own handoff.',
          },
        ],
      },
      {
        id: 'ib-today',
        title: 'Where it stands',
        sub: 'whether it covers now, and what follows',
        lead: [
          '**Whether the inbox covers is a reading, never a fact written here.** `oc.sh standing health` reads it beside the other standing roles, `oc.sh inbox_agent status` reads it alone, and in the App **Programs → Standing agents** shows the same word on its 📥 Inbox row. What follows from each reading:',
        ],
        items: [
          {table: {
            columns: ['It reads', 'Programs\' messages go to', 'The batch and the programs\' stops'],
            rows: [
              ['**covering** · **starting**', 'The inbox, tagged 📥N', 'The engine\'s keeper sends the batch and watches the programs; a HALT wakes the inbox for its [[halt bar]].'],
              ['**overdue** · **stopped**', 'The current primary', 'The keeper still sends what the inbox held, and the programs\' stops still reach the primary at once or in the batch.'],
              ['**unknown**', 'The current primary', 'The keeper has not run for five minutes (`oc.sh inbox_agent status` reads stopped): nothing sends the batch or watches the programs, so each launch prints the 🛎️ line and the Manager arms its own doorbells until it runs again (`oc.sh engine status`).'],
            ],
          }},
          {note: '**Who keeps it covering.** At its context target the inbox hands over to its successor itself; the engine\'s [[keeper]] hands the role over when its holder is proved gone or its seat is at its wall, at most once in 30 minutes, and the primary hears of it in the next batch. A role stood down stays down: starting it again is the Manager\'s, with you. {{ib-start/ib-c-start|Start it}}'},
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
              ['`oc.sh standing hand-over inbox`', 'Hands the inbox to the next Inbox-NNN: `--agent quick-…`, `--page "[ap:P]"`, `--carry FILE`, `--to SESSION`. `oc.sh inbox_agent start` is its shim (`--model kimi` or `gpt`, `--successor-of ID`).', 'The Manager, with you; the inbox at its handoff'],
              ['`oc.sh standing stop inbox`', 'A stand-down, no successor (it ends no process); `oc.sh inbox_agent stop --session ID` is its shim.', 'The Manager'],
              ['`oc.sh standing health` · `holder inbox`', 'Every standing role\'s reading (covering · starting · overdue · stopped · unknown) · who holds the inbox now.', 'You; the Manager'],
              ['`oc.sh inbox_agent status`', 'covering · starting · overdue · stopped (exit 0 · 3 · 4 · 5); `--json`.', 'You; the Manager'],
              ['`oc.sh standing delivery` · `wait-on "[ap:PROG]"`', 'The delivery table in words · the mark that you are waiting on a program, so its finish, HALT, death or error stop goes at once, and its question at once to the Desk first (`--clear` ends it).', 'Anyone · the Manager'],
              ['`oc.sh managers`', 'Its `Inbox:` line; `Programs ask:` naming it while it covers.', 'You; the Manager'],
              ['`oc.sh inbox_agent log` · `queue`', 'Its history · what the next batch carries.', 'Anyone'],
              ['`oc.sh inbox_agent watches` · `watch`', 'The engine\'s keeper and the programs it watches · one registered by hand.', 'You; the Manager'],
              ['`oc.sh inbox_agent done` · `reply` · `rule` · `hold`', 'Its dispositions, one per message.', 'The inbox'],
              ['`oc.sh inbox_agent finding`', 'A check-in finding, held for the batch once.', 'The inbox'],
              ['`oc.sh inbox_agent tick`', 'One pass of the batch by hand (send it, read the primary\'s reply, send each answer on); `--now` sends what waits at once. The engine\'s keeper runs the same pass every five seconds.', 'The keeper; by hand, anyone'],
              ['`oc.sh inbox_agent beat`', 'Whether this session holds the inbox.', 'The inbox'],
              ['`oc.sh steer --manager inbox`', 'A word to the inbox itself.', 'The primary'],
            ],
          }},
          {group: 'Pages', cat: 'ib-record'},
          {list: [
            ['📥 INBOX Dock', 'Under the Manager Sessions root, beside 🎛️ ALLOCATOR: the inbox\'s session pages, each with its `📜 Inbox log` and its batches.'],
            ['The job page [ap:Z08PJ3]', 'The inbox\'s whole instruction: what it settles, its halt bar, what it holds, its bell, its hourly check-in, what it never does.'],
            ['Inbox-001 [ap:P4IUX5]', 'The first session page: its note is the launch prompt (settle the queue, arm the bell, start the check-in).'],
            ['The launch template [ap:MUYUJ9]', 'Each new Inbox-NNN page\'s note, its number filled in by the handover.'],
            ['The status page [ap:153CP4]', 'Where `class: critical` is read for an urgent message.'],
            ['Programs → Standing agents', 'In the App: its status, its conversation and its 📜 History (Items · Batches · Log).'],
          ]},
          {group: 'Code', cat: 'ib-batch'},
          {list: [
            ['`scripts/oc_inbox_agent.py`', '`status`, `start`, `beat`, `stop`, `hold`, `done`, `reply` (and `rule`), `finding`, `watch`, `ring`, `tick`, `publish`.'],
            ['`scripts/engine/seats/batch.py`', '`advance` (the batch, one step each pass of the keeper), `compose_batch`, `parse_reply`.'],
            ['`scripts/engine/switchboard/watches.py`', 'The engine\'s watches: every Conductor start registered, a stop rung only when the program\'s state changed.'],
            ['`config/delivery.toml`', 'The batch window and what goes at once, in the batch or only in the log (`engine.seats.policy`).'],
            ['`scripts/oc_steer.py`', '`run_inbox` (a message to the inbox), `voice` and `compose` (the relay\'s label), `manager_reply` (the reply route while it covers).'],
            ['`scripts/oc_managers.py`', '`current_target` (who programs reach), `inbox_target` (`--manager inbox`), `current_watch` (the `Watch:` line), the `Inbox:` line.'],
            ['`scripts/oc_launch.py`', '`inbox_watch`: every Conductor start registered with the engine\'s watches.'],
            ['`scripts/oc_standing.py`', '`oc.sh standing`: `holder`, `hand-over`, `stop`, `health`, `delivery`, `wait-on`.'],
            ['`scripts/engine/seats/`', '`handover` (a handover), `health` (the reading), `policy` (the delivery table), `queue` (the inbox\'s queue); `[role.inbox]` in `config/standing_roles.toml`.'],
            ['`~/.local/state/opencode-companion/engine/engine.sqlite3`', 'The engine\'s store: who holds the inbox, its queue, the watches, the journal.'],
            ['`~/.local/state/opencode-companion/inbox-agent/log.jsonl`', 'Its history.'],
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
          'Up to sixteen legs a [[relay series|series]], step-up legs included, on one [[standing prompt]]: cheap step-down legs (DeepSeek first), GPT for a step-up or a frontier piece. The relay, a script, starts and checks each leg, with no Conductor between.',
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
        '**A pre-pass reads once.** Every fork inherits its whole reading, so each prompt author, the consolidator and every later planner starts warm instead of reading it all again. {{ps-full|The full program}}',
        '**A cheap implementer builds exactly what it reads.** With DeepSeek the decisions move into the plan, the tests come first, a reader checks each prompt, and the work is checked from outside. {{ps-deepseek|With DeepSeek}}',
        '**The relay runs many cheap legs on one prompt.** A script makes the checks a Conductor would make by hand, so the Conductor wakes once a series, or at the first real trouble. {{ps-relay|The relay series}}',
        '**Every seat here names its page.** Seats move on CAST and the seat ladders, so each row says where its seat is set: read that page for today\'s seat. {{ps-where|Where each seat is set}}',
      ],
    },
    sections: [
      {
        id: 'ps-full',
        title: 'The full program',
        sub: 'with pre-passes · frontier implementers',
        lead: [
          '**The full program as it runs today: the Universal Brief Template [ap:CDRDBM].** You give the spine, the work you are thinking about (usually its implementers, sometimes a spec author or an auditor). The [[Conductor]] completes the support from the template\'s defaults without being asked: a [[pre-pass]], [[prompt author|prompt authors]], helpers almost always, a [[consolidator]] once results multiply, the [[test analyst]] above two implementers. An audit runs only when you allowed one.',
          '**Read once, fork for each job.** The pre-pass reads the heavy background and stops. Each prompt author, the consolidator and every planner after the first is a new [[pre-pass fork|fork]] of that finished reading, so it starts warm. The workers run light: each is a fresh quick worker on the prompt a fork wrote for it.',
        ],
        cards: [
          {cat: 'ib-in', title: 'Forks of a pre-pass', lines: [
            'Every prompt author (a new fork for each job; one fork writes both halves of a [[split audit]]), the consolidator, and every planner after the first. A fork keeps its pre-pass\'s model and may change its [[thinking level]]. Auditors\' prompt authors fork a [[clean pre-pass]].',
          ]},
          {cat: 'ib-answer', title: 'Fresh sessions, each on a written prompt', lines: [
            'The workers: the implementers, a spec author run light, the auditors, a [[readiness reading|readiness reader]], the test analyst and the helpers. Each starts with nothing but its prompt. The Conductor and the [[Navigator]] are seats of their own.',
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
            id: 'ps-f-prepass', cat: 'ib-in', name: 'Pre-pass', cmd: 'oc.sh seat dispatch --lead --pre-pass',
            in: 'Reads the heavy background once (the purpose, the contracts, the manuals its forks will play, the Project Map, the code) and stops. It writes no prompt itself.',
            lives: 'Claude Opus 5.5 · max, then xhigh.',
            back: 'The seat ladders [ap:UM3CSW], `spec_authors` (role `pre-pass / base`); how it runs: SEATS [ap:H7FOFB] §4c.',
            brief: [
              {title: 'Why', lines: [
                'Reading is the expensive part of every author\'s job. Done once, every fork inherits the whole reading conversation and starts its job warm, instead of each author paying for the same reading again.',
              ]},
            ],
            fields: [
              ['Started by', 'The Conductor, as a lead seat marked pre-pass. It waits until the reading has finished before it forks it.'],
              ['Its record', 'A `Pre-pass · ‹unit or group›` socket in the [[Working notes]] of the smallest scope it serves. Its `## Result` says what it read and left out, the contract revisions and the repository pin.'],
              ['Which one', 'The Conductor\'s judgment, every fork. One pre-pass may serve every job; a new one is made for more room, other reading, material a target may not see, or another model. Each choice is a line in its [[ConductorState]].'],
            ],
            fine: [
              '- A pre-pass serves the roles that share its model: a fork keeps that model and may change only its thinking level. A role whose seat is another model gets its own pre-pass.',
              '- More reading, on purpose: `oc.sh seat resume ‹id› --extend --socket "[ap:…]"`, on an extension job. Later forks inherit it; earlier forks do not change.',
            ],
          },
          {
            id: 'ps-f-author', cat: 'ib-in', name: 'Prompt author', cmd: 'oc.sh seat fork --base ‹pre-pass id›', tag: 'a fork of the pre-pass',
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
              ['Between legs', 'The same worker resumed, a fresh author fork given every earlier result, a fresh pre-pass, a full seat, or a consolidator first: the Conductor chooses each time and records it in a line.'],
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
            lives: 'Kimi K3.1 Pro · max first, then Claude Opus 5.5 · xhigh; a quick program takes Opus first.',
            back: 'The seat ladders [ap:UM3CSW], `conductor`.',
          },
          {
            id: 'ps-f-test', cat: 'ib-record', name: 'Test analyst', small: true, tag: 'above two implementers',
            in: 'Reads where the program\'s test time went and rewrites its hot list for the prompt authors\' test plans; started beside long waits, never holding up the next worker.',
            lives: 'DeepSeek V4.1 Flash · max, on Go, first.',
            back: 'The seat ladders [ap:UM3CSW], `test_sidecars`; when: the Universal template [ap:CDRDBM] §7.',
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
            lives: 'DeepSeek V4.1 Flash · max, on Go (`quick-ds41go-flash`), then its [[outage order]]; in a [[company-facing]] program, Claude Haiku 5.5 · max.',
            back: 'CAST [ap:DDXU5A], its helper paragraph: the one place that names them.',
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
          {note: '**Unchanged from the full program:** the consolidator, the test analyst, the Navigator, the planners and the helpers. The rows ([[RTM]]) stay an option, on by default for a new spec. {{ps-full|The full program}}'},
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
          '**For a unit that needs several cheap legs: the Brief Template RELAY SERIES [ap:L3WEGW], cited beside the Universal template.** Cheap legs, DeepSeek first, take the unit\'s [[piece|pieces]] in order, on one frontier-written [[standing prompt]] per [[relay series|series]]. The relay, a script, starts each leg and checks every landing with no Conductor between, then closes the series with a free [[pre-screen]] and a split audit. The Conductor wakes once a series, or at the first real trouble.',
          '**Doubt goes up to a frontier model, never down.** Unsure finished work goes to the audit; a piece a leg hands up goes to the GPT step-up seat; a doubted high-risk piece that later pieces build on stops the series for one [[piece check]].',
        ],
        cards: [
          {cat: 'ib-relay', title: 'Seats, until the ladders have their rows', lines: [
            'The step-down and step-up seats have no ladder rows yet (`step_down`, `step_up`), so a series is armed with the template\'s interim lists. `series_authors` and `test_authors` are on the ladders now, each starting at the template\'s interim seat: Claude Opus 5.5 · max for the series author, GPT-6.1 Sol · max for the test author.',
          ]},
          {cat: 'ib-batch', title: 'What the script holds', lines: [
            'No seat of its own: `oc.sh relay start` runs the lists it is armed with, each tried in order when one fails to start. A used-up step-up list never falls back to the step-down list: the series finishes what does not depend on that piece, then waits.',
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
            lives: 'CAST\'s helper default: DeepSeek V4.1 Flash · max, on Go.',
            back: 'The relay guidance [ap:24ZVP5], *Arming*; CAST [ap:DDXU5A].',
          },
          {group: 'The legs', sub: 'the relay runs them', cat: 'ib-answer'},
          {
            id: 'ps-r-relay', cat: 'ib-batch', name: 'The relay', cmd: 'oc.sh relay start', tag: 'a script, no model',
            in: 'Starts each leg on its seat, runs fixed checks on every landing (each with one action: flag, back, step up or stop), and at the series\' end runs the pre-screen and the audit pair. One background wait is the Conductor\'s only wake. Every fact is committed to the `relay_*` tables in `engine.sqlite3` by one typed verb — `relay land` for a leg\'s hand-up (including `--step-up`, `--doubts` and `--flag-detail`), `relay piece-check submit`, `relay audit finder-complete`, `relay audit verdict` — and the Workflowy sockets, pages and report are one-way copies; before the relay\'s migration every one of those writes exits 75 and nothing is written.',
            lives: 'No model: the seats are the lists it is armed with.',
            back: 'Its code: `scripts/oc_relay.py` (`record_submission`, `cast_from_args`, `start_with_fallback`, `next_seat`) over `scripts/engine/relay/store.py` (`RelayStore`); the relay guidance [ap:24ZVP5].',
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
            id: 'ps-r-check', cat: 'ib-answer', name: 'Piece check', cmd: 'oc.sh relay piece-check submit', tag: 'when the relay stops `check_due`',
            in: 'A planned or doubted high-risk piece with pieces still to build on it stops the series; one GPT session checks that piece and ends with one line: accept, repair (cheap or frontier), or contract. The checker commits that line itself through `oc.sh relay piece-check submit` — a typed row, never a title the relay reads.',
            lives: 'GPT-6.1 Sol · max, never the series\' finder\'s session.',
            back: 'The seat ladders [ap:UM3CSW], `findings` (role `piece checker`); the relay guidance [ap:24ZVP5], *The piece check*.',
          },
          {group: 'Back end', sub: 'closing each series', cat: 'ib-sort'},
          {
            id: 'ps-r-prescreen', cat: 'ib-batch', name: 'Pre-screen', cmd: 'oc.sh relay prescreen', tag: 'a script, no model',
            in: 'The facts at the series\' end, before any auditor reads: the done-when trace, the base tests run blind, test integrity, every departure and unsure item, a process scan. Evidence, never a verdict.',
            lives: 'No model, no cost.',
            back: 'Its code: `scripts/oc_relay.py` (`build_prescreen`); the relay template [ap:L3WEGW], *The series audit*.',
          },
          {
            id: 'ps-r-finder', cat: 'ib-sort', name: 'Finder, blind-first', cmd: 'oc.sh relay audit finder-complete',
            in: 'Starts in the blind worktree (the head with the series\' test changes undone), writes and runs its own tests of the contract, and only then reads the legs\' tests and story. It commits its finish through `oc.sh relay audit finder-complete`; only then does the adjudicator start.',
            lives: 'GPT-6.1 Sol · max; the same in a company-facing program.',
            back: 'The seat ladders [ap:UM3CSW], `findings`; FINDINGS AUDITOR [ap:0D68PV] §2a; armed with `--finder-agent`.',
          },
          {
            id: 'ps-r-adj', cat: 'ib-sort', name: 'Adjudicator', cmd: 'oc.sh relay audit verdict',
            in: 'Rules on every finding and every departure and marks each repair cheap or frontier. GO: the next series. AMEND: a remediation chain, whose rounds may run as short series of their own. Its verdict, confidence and Work Order items are one typed row — `--verdict`, `--confidence` and `--work-order-json` — and its page title is a copy of them.',
            lives: 'Claude Opus 5.5 · max.',
            back: 'The seat ladders [ap:UM3CSW], `deciding`; ADJUDICATOR [ap:7NE7MN] §2a; armed with `--adjudicator-agent`.',
            fields: [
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
            in: 'Arms each series with one command and one background wait, rules on every stop by [[DECISION]], and calibrates each verdict. Nothing per leg.',
            lives: 'Kimi K3.1 Pro · max first; a critical program keeps it on Claude Opus 5.5 · xhigh.',
            back: 'The seat ladders [ap:UM3CSW], `conductor`; the relay template [ap:L3WEGW], *Care*.',
            fine: [
              '- A critical program runs at [[care]] `careful` and holds its Conductor on Claude with an exception in its settings, `conductor: {only: [opus55-xhigh]}`: under `careful` the ladder\'s preferred Conductor is Kimi alone.',
            ],
          },
          {note: '**As in the full program:** the helpers (CAST [ap:DDXU5A]), the test analyst (by time and test volume, never per leg), the Navigator, and the consolidator: at most one [[PREFIX]] a series, none when every unit runs in series, and the [[FINAL]] at the unit\'s close.'},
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
              ['A prompt author', 'A full seat, started fresh for each prompt, reading everything itself.', 'A fork of a finished pre-pass, warm from its first call.'],
              ['The reading', 'Paid by every author, every time.', 'Paid once; every fork inherits it.'],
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
            ['🪜 SEAT LADDERS [ap:UM3CSW]', 'Your page. Every role\'s seats in three rungs (preferred, acceptable, last resort), and `roles:`, which role uses which ladder. The rows this tab names: `conductor`, `implementers`, `prompt_authors`, `consolidators`, `spec_authors`, `series_authors`, `test_authors`, `planners`, `findings`, `deciding`, `navigators`, `test_sidecars`. The `implementers` note: DeepSeek is on no implementer ladder; it implements through the relay\'s step-down row, and outside a relay only in a program you name, under the DeepSeek template.'],
            ['✅ CAST [ap:DDXU5A]', 'Every agent and its model; its helper paragraph, the one place that names the helpers and their order; *Fallbacks*: where DeepSeek may implement, its step-up `quick-sol61-high`, and its seats under every guardrail of the DeepSeek template.'],
            ['🧱 UNIVERSAL BRIEF TEMPLATE [ap:CDRDBM]', 'The full program\'s pieces, when each runs, and the line that sends a Conductor to the DeepSeek template.'],
            ['🐋 … DEEPSEEK IMPLEMENTERS [ap:64LSA4]', 'What DeepSeek adds, item by item, and its knobs, its cast by ladder row among them.'],
            ['🔁 RELAY SERIES [ap:L3WEGW]', 'The relay\'s shape, its cast (the interim step-down and step-up lists among them) and *The series audit*; its guidance [ap:24ZVP5] for the front end, the piece check and the stops.'],
            ['PRE-PASS AND FORKS [ap:EVN89Y] · SEATS [ap:H7FOFB] §4c', 'What forks from a pre-pass, and how one is started, forked and extended.'],
            ['READINESS READING [ap:31ZMEB]', 'Which legs get a reading, on which seat, and how its author answers.'],
          ]},
          {group: 'The code', cat: 'ib-batch'},
          {list: [
            ['`scripts/oc_seat.py`', '`dispatch --lead --pre-pass` starts a pre-pass; `fork --base` forks it (`fork_claude` on Claude Code); `resume --extend` adds reading on purpose.'],
            ['`scripts/oc_relay.py`', 'The relay. `cast_from_args` and `leg_agents` take the armed lists; `start_with_fallback` tries each in order; `defer_step_up` makes the series wait rather than step down; `next_seat` picks each leg\'s pieces; `build_prescreen` and `run_audit_pair` close the series. No seat is written into it.'],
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
          'One field on the [[program root|root]] decides, and a script reads it. A quick program can be **promoted** in place.',
        ]},
        {section: 'cd-start', kind: '2 · How does it start?', sub: 'one short message, then its reads', cells: [
          '*Follow the quick page; here is the program and its job.* Three reads, and it is ready.',
          '*Follow INIT; here is the program*, its Briefs and its model. The core pages, then the records.',
          'A **script** writes the message, never an agent. It only points: rules on pages, state in the program.',
        ]},
        {section: 'cd-continue', kind: '3 · How does it continue?', sub: 'itself, or the Manager', cells: [
          'Its state is one block on the root. A successor reads it and asks: where does the program stand?',
          'At its target it writes a **baton**, publishes its report, and seats its own successor.',
          'The Conductor seats its successor, or the Manager starts one. **The same start message either way.**',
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
          'Its load is small. Told to hand off, it saves its state, closes its row and stops.',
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
            '# A holds Dan\'s words, P the Purpose, Q the note for the allocator: words go in files, never in the command\'s quotes',
            'oc.sh quick --parent "‹session Dock›" --title "…" --job FILE --route scouted --row CODE --authority-file A --purpose-file P [--queue-note-file Q]',
            '# 2 · the script makes the program\'s root and its job note, then starts Conductor -001 with one fixed message',
            'You are the CONDUCTOR. Read [ap:XUWU84] and follow it. Quick program at [ap:ROOT]; its job is [ap:JOB]. Read all three in full, in one parallel batch. Registry session number 001. human_present: false.',
            '# 3 · the Conductor reads those three, then each Project Map\'s rules; it prepares the first prompt and starts one worker',
            '#     (on the fresh and fork routes the launch has already started that worker, and the job note is its prompt)',
            'oc_seat.sh quick --agent ‹worker agent› --socket "[ap:JOB]" --program "[ap:ROOT]" --row CODE --no-wait',
            '# 4 · it waits in the background with its turn ended, so that a message from you still reaches it at once',
            'oc_seat.sh wait ‹worker id› --max 3000',
            '# 5 · the worker writes its Result into the job note; the Conductor reads it and decides',
            '#     done: it writes the program\'s state and its card, closes its row and stops',
            '#     continues: a new note for the next piece, and the next worker (the same one, if it has room)',
            '#     it needs you: it asks the Manager first; with no answer, it halts on one question',
          ]},
          {group: 'Who does what', sub: 'you, the Manager, a script, the Conductor, a worker', cat: 'cd-both'},
          {table: {
            columns: ['What', 'Who', 'How'],
            rows: [
              ['Saying what the program is for, and judging what comes back', '**You**', 'To the Manager, in your own words. Your launch words are kept on the program as its authority.'],
              ['Writing the job (quick) or the seed and the Briefs (full), and launching', '**The Manager**, usually through a fork', '`oc.sh quick` for a quick program; `oc.sh launch` for a full one. {{jobs/forklift|Forklift}}'],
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
          {note: '**Quick or full: every row in this tab says which, by its colour.** Green rows are a quick program\'s, violet rows a full program\'s, blue rows hold in both. The third column always says who does it: you, the Manager, a script, the Conductor, a prompt author or a worker. And every opened row ends with *Where it is written*: the page, and the code, that own the rule.'},
        ],
      },
      {
        id: 'cd-modes',
        title: 'Two modes',
        sub: 'quick, full, and promotion',
        lead: [
          '**A Conductor runs a program in one of two modes: quick or full.** A quick program is one bounded job with light records. A full program is the whole procedure, with whichever pieces the work needs. One field on the program\'s root says which, and a script reads it: the Conductor never has to work out which mode it is in.',
          'A quick program that turns out to need more is **promoted** in place by its own Conductor: the same root, the same job, the same results. Only the procedure and its records change.',
        ],
        cards: [
          {cat: 'cd-quick', title: '⚡ A quick program', lines: [
            'One bounded job. One worker at a time, as many in turn as the job needs. Its settings and its state are two small blocks in the root\'s note. No independent audit: you or the Manager judge the result. Its whole procedure is one page.',
          ]},
          {cat: 'cd-full', title: '🧭 A full program', lines: [
            'Work that needs the full procedure: several workers side by side, a specification to agree before code, independent audits, or roles that must not see each other\'s work. It keeps a state record of its own, and the Manager speaks to it through Briefs.',
          ]},
          {cat: 'cd-both', title: '⬆ Promotion', lines: [
            'When a quick job would be served better by workers in parallel or a locked contract, its Conductor switches the root to the full procedure itself, without asking. A second worker alone never promotes a program.',
          ]},
        ],
        items: [
          {group: 'What decides the mode', cat: 'cd-both'},
          {
            id: 'cd-m-field', cat: 'cd-both', name: 'The one deciding field', toc: 'The deciding field',
            in: 'One setting in the root\'s note says "this is a quick program". Everything else follows from it.',
            lives: '`profile: quick`, the first line of the root\'s [[policy|`policy:`]] block. Exactly that word: any other value, or none, is a full program.',
            back: '**A script** reads it at every launch, before it writes the start message.',
            brief: [
              {title: 'Why one field', lines: [
                'The launch script reads the root\'s note first and looks at this one field. `quick`: it sends the quick start message. Anything else: the full one. So the Conductor is told which page to follow before it has read a word, and who started it (the Manager, a forklift, or the outgoing Conductor) changes nothing.',
              ]},
              {title: 'What it is not', lines: [
                'Not the root\'s title, not the ⚡ in it, and not a flag in the Conductor\'s state record: [[ConductorState]] has no such field. While a program is quick it has no ConductorState at all. Its state is the [[quick_state|`quick_state`]] block beside the policy.',
              ]},
            ],
            runLabel: 'How it is written (a quick program\'s root note, shortened)',
            run: [
              'policy:',
              '  profile: quick',
              '  job: "[ap:JOB]"',
              '  route: scouted',
              '  maps: ["[ap:MAP]"]',
              '  worker: quick-opus55-xhigh',
              '  row: "IMPL.primary"',
              '  authority: "Dan, Manager-Session-NNN, ‹date› — \'‹your words›\'"',
              '# and beside it, where the program stands',
              'quick_state:',
              '  state: running',
              '  active_socket: "[ap:JOB]"',
              '  worker_sessions: ["cc-…"]',
              '  result: null',
              '  question: null',
              '  record: "‹one short paragraph: what ran, and what came of it›"',
            ],
            fields: [
              ['A root that is not quick', 'Gets the full start message, and its Conductor reads INIT. That is also what a promoted program is.'],
              ['A root that cannot be read', 'No launch at all: the script stops before it reserves a number or creates a session.'],
              ['Started by hand', 'A Conductor that is handed INIT and lands on a quick root is sent to the quick page by INIT\'s opening lines. {{cd-start/cd-s-hand|Started by hand}}'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *Its StageConfiguration*; the catalogue of settings [ap:QZHOPS], *Quick programs*. Code: `quick_policy` in `scripts/oc_common.py`, read by `run` in `scripts/oc_launch.py`.'],
            ],
            fine: [
              '- The comparison is exact: `quick`, in lower case, after trimming spaces. `Quick` or `quik` is not a quick program.',
              '- `oc.sh launch --quick` only asserts that the root is one: it refuses a root whose policy does not say so.',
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
              ['**When its Conductor is full**', 'It saves its state, closes its row and stops.', 'It writes a baton and seats its own successor. {{cd-continue|How it continues}}'],
            ],
          }},
          {group: 'Promotion', sub: 'a quick program becomes a full one, in place', cat: 'cd-quick'},
          {
            id: 'cd-m-promote', cat: 'cd-quick', name: 'Promotion to the full procedure', toc: 'Promotion',
            in: 'The job has outgrown one worker at a time: its Conductor turns the program into a full one, where it stands.',
            lives: 'One edit of the root\'s note: `profile: quick` becomes an ordinary profile (normally `profile: minimal`), and [[quick_state|`quick_state`]] becomes `quick_history`. From that edit on, every start of this root is a full start.',
            back: '**The Conductor**, without asking you or the Manager.',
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
            runLabel: 'The five steps, in order',
            run: [
              '# 1 · the DECISION, beneath the root, with its For the human child',
              '⚖️ DECISION · promote to the full procedure · on [ap:‹what showed it›] · conductor · ‹why, in a line›',
              '# 2 · a ConductorState beneath the root: what is in flight, the last decision, the next step',
              '# 3 · the switch: one edit of the root note',
              'policy:        profile: quick   becomes   profile: minimal, unless the work needs more     (job, maps and authority carried over)',
              'quick_state:   becomes   quick_history:   with   state: promoted',
              'oc.sh allocator_queue add "[ap:ROOT]"     # right after the switch: a full program\'s status-page entry (--note-file for your words; --note for a short note)',
              '# 4 · the root is retitled:   ⚡ QUICK PROGRAM · ‹title›   becomes   PROGRAM · ‹title›',
              '# 5 · continue here if there is room for the full start-up reads; otherwise hand over to a successor, which starts under INIT',
            ],
            fields: [
              ['What carries over', 'The job, as contract and Brief. Every landed Result, in order. Your decisions: scope, writes, the worker, no audit you did not allow, and your or the Manager\'s judgment of the result.'],
              ['What a promoted program is', 'Usually still small. `profile: minimal` is the full procedure in its smallest shape: one worker, one report, your acceptance. It grows only if the work needs more.'],
              ['Continue or hand over', 'If the Conductor has room for a full Conductor\'s start-up reads (about 200K tokens, the quick page\'s own estimate) and for the work ahead, it does those reads and carries on. Otherwise it runs the self-resume script, and its successor starts as a full program\'s Conductor.'],
              ['Half done', 'A promotion found half done is finished first, by whichever Conductor finds it.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *Promotion to the full procedure*; INIT [ap:QE4RXD], its opening lines; the catalogue of settings [ap:QZHOPS] for `profile: minimal`.'],
            ],
            fine: [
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
            '*Follow INIT. Seeded program at ‹root›* (later: *Resuming from ‹root›*), then its Briefs and its model.',
            'About fifteen core pages in one batch, then the root, its state record, the SkyView and its Briefs.',
          ]},
        ],
        items: [
          {group: 'The start message', sub: 'the scripts and the Toolkit call it the ignition', cat: 'cd-both'},
          {code: [
            '# a full program, its first session',
            'You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. Seeded program at [ap:ROOT]. Registry session number 001. human_present: false. Brief: [ap:BRIEF]. Your model: Claude (anthropic/claude-opus-5-5, xhigh); harness: Claude Code.',
            '# a full program, a later session',
            'You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. Resuming from [ap:ROOT]. Registry session number 004. human_present: false. Brief: [ap:BRIEF]. Your model: Claude (anthropic/claude-opus-5-5, xhigh); harness: Claude Code.',
            '# a quick program, its first session',
            'You are the CONDUCTOR. Read [ap:XUWU84] and follow it. Quick program at [ap:ROOT]; its job is [ap:JOB]. Read all three in full, in one parallel batch. Registry session number 001. human_present: false.',
            '# a quick program, a later session',
            'You are the CONDUCTOR. Read [ap:XUWU84] and follow it. Resuming quick program at [ap:ROOT]; its job is [ap:JOB]. Read all three in full, in one parallel batch. Registry session number 002. human_present: false.',
          ]},
          {
            id: 'cd-s-message', cat: 'cd-both', name: 'The start message',
            in: 'A signpost, not a prompt: who you are, which page to follow, which program.',
            lives: 'Fixed words with four slots: the page, the program, the session\'s number, and whether a person is present. A full program\'s adds its Briefs and its model; a quick program\'s adds the job.',
            back: '**A script** composes and sends it. No agent, and no model.',
            brief: [
              {title: 'Why so short', lines: [
                'Everything a Conductor needs is already written down: how to conduct, on the Toolkit\'s pages; what this program is and where it stands, in the program. So the message only has to point. A longer one would be a second copy of the instructions, and the two would drift apart.',
              ]},
              {title: 'The same words, whoever starts it', lines: [
                'The Manager launching a program, a fork launching one, or a Conductor seating its own successor: all go through the same script, which writes the same message for the same root. Only the session\'s number and, for a full program, the Briefs and the model line can differ. {{cd-continue|How it continues}}',
              ]},
            ],
            fields: [
              ['The page', 'INIT [ap:QE4RXD] for a full program; ⚡ QUICK PROGRAM [ap:XUWU84] for a quick one. The script picks it from the root\'s one deciding field. {{cd-modes/cd-m-field|The one deciding field}}'],
              ['The verb', '*Seeded program at* for a full program\'s first session, *Resuming from* for every later one; *Quick program at* and *Resuming quick program at* for a quick one.'],
              ['The number', 'The session\'s number in the program\'s [[registry]], three digits: 001, 002 and so on. It is in the session\'s title too, `[ap:ROOT]-002`. A number is never used twice.'],
              ['`human_present`', 'Whether a person is in the conversation. A script start says `false`: the Conductor asks no start-up questions, publishes its status and proceeds on the authority it already has. It is never extra permission: a real question for you still stops the piece that needs it.'],
              ['Briefs and the model', 'Full programs only. `Brief: [ap:X].` names what this session reads first (`Briefs:` for several). `Your model: … harness: …` tells the Conductor which model it runs on, because one core page has a different version for some models (a DeepSeek or Grok Conductor reads its own block in place of the usual page on its authority).'],
              ['A quick program gets neither', 'Its job note stands in for the Brief, so a Brief passed at launch is not sent, and the script says so.'],
              ['Where it is written', 'Code: `compose_ignition`, `compose_quick_ignition` and `_ignition_stamp` in `scripts/oc_launch.py`. The pages: INIT [ap:QE4RXD], *Your model* and §3; ⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor*.'],
            ],
            fine: [
              '- The model line is left out when the script cannot tell the model\'s family; the Conductor then reads the ordinary core.',
              '- After its reads, the Conductor acknowledges its number with `oc.sh registry activate "[ap:ROOT]" --number N`. On a scripted start it never allocates a number itself.',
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
                'The guidance for a prompt author, a reading pass, a test analyst or a planner, the first time it uses one. A job that needs no support reads nothing more.',
              ]},
            ],
            fields: [
              ['Then, before it starts anything', 'It checks where the program stands: sealed (it stops), done (a follow-up still owed reopens it), halted (is the question answered?), running (is a worker still at work?). It never starts a worker while one may still be running.'],
              ['The goal', 'Elapsed time, from your go to useful work. Few reads are the means, not the point: the context and the checks the job really needs stay in.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor*, and its step 1.'],
            ],
            fine: [
              '- A start message that names no job: the Conductor reads the root, then the job its policy names.',
              '- The root keeps only the live rows of the registry. Closed rows are in an archive that a Conductor never loads at start.',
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
                '- **The program.** Its state record ([[ConductorState]]), its settings, its [[SkyView]], and any Brief on its own row not yet read.',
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
              '- No handoff block on a resume means the outgoing Conductor died: the new one rebuilds from the records, and says so in its report.',
            ],
          },
          {
            id: 'cd-s-hand', cat: 'cd-both', small: true, name: 'Started by hand',
            in: 'You can still start a Conductor yourself, with one sentence. It is the fallback, not the usual way.',
            lives: '`You are the CONDUCTOR. Read [ap:QE4RXD] and follow it.` With `Resuming from [ap:ROOT].` added, it resumes that program.',
            back: '**You**, in a new conversation, and only when a script could not.',
            fields: [
              ['On a quick root', 'INIT\'s opening lines send it to the quick page: before the full reads, it checks whether the root\'s policy says `profile: quick`.'],
              ['Naming itself', 'A hand-started Conductor registers and titles its own session, unasked.'],
              ['Where it is written', 'INIT [ap:QE4RXD], its opening lines and §3; the Handoff module [ap:Q7LJJB] §6, *The one sentence*.'],
            ],
          },
          {note: '**The start message is the same for a Manager launch and for a self-resume.** What differs between them is what the new Conductor has to pick up: {{cd-continue|How it continues}}.'},
        ],
      },
      {
        id: 'cd-continue',
        title: 'How it continues',
        sub: 'itself, or the Manager',
        lead: [
          '**A Conductor\'s conversation ends; the program goes on.** The next Conductor gets the next number and the same kind of start message. There are two ways to start it, and both are built in: the outgoing Conductor seats its own successor, or the Manager starts one.',
          '**The start message is the same either way. What differs is what the new Conductor has to pick up.** In a planned handoff the outgoing one writes down where it stopped. If it died first, the new one rebuilds from the records. That gap, not a worse opening message, is the real weakness.',
        ],
        cards: [
          {cat: 'cd-full', title: 'It seats its own successor', lines: [
            'At its [[context target]], a full program\'s Conductor saves a [[baton]], publishes its report and runs one script: a [[self-resume]]. The [[successor]] gets the same model, and the Briefs and authority of the outgoing row.',
          ]},
          {cat: 'cd-you', title: 'The Manager starts one', lines: [
            'Whenever there is a reason to continue and no live Conductor: your follow-up to a program that stopped, a Conductor that died, a handoff that failed. The Manager chooses the model and the Briefs; nothing is copied by default.',
          ]},
          {cat: 'cd-both', title: 'Either way', lines: [
            'One Conductor at a time. The next number in the registry. The same start message for the same root. What the new one knows comes from the records, not from the old conversation.',
          ]},
        ],
        items: [
          {group: 'Side by side', cat: 'cd-both'},
          {table: {
            columns: ['', 'The Conductor seats its successor', 'The Manager starts a successor'],
            rows: [
              ['**When**', 'At its context target, or when you say "hand off".', 'A reason to continue and no live Conductor: a follow-up, a death, a failed handoff.'],
              ['**The command**', '`oc_self_resume.sh "[ap:ROOT]"`', '`oc.sh launch "[ap:ROOT]" --resume --authority-file A --model … --variant …`'],
              ['**The start message**', 'The script\'s, for this root.', 'The same.'],
              ['**The model**', 'The outgoing Conductor\'s own, read from its row.', 'Chosen by the Manager: the launch has no default model.'],
              ['**Briefs and authority**', 'Carried forward from the outgoing row, and nothing more.', 'Whatever the Manager lists for the new row: the old Brief, a fresh one, both, or none.'],
              ['**What it picks up**', 'A baton written a moment ago.', 'Whatever the last Conductor saved. Nothing, if it died: the new one rebuilds from the records, and says so.'],
              ['**The old row**', 'Closed and moved to the registry\'s archive once the successor is bound.', 'The launch refuses while another Conductor of the program may still be running.'],
            ],
          }},
          {group: 'A full program', cat: 'cd-full'},
          {
            id: 'cd-c-self', cat: 'cd-full', name: 'It seats its own successor', toc: 'Self-resume', cmd: 'oc_self_resume.sh "[ap:ROOT]"',
            in: 'At its context target the Conductor hands the program to a fresh conversation of itself.',
            lives: 'It overwrites its state record with a [[baton|handoff block]], publishes its [[Conductor Report]], then runs one script, which starts session NNN+1 and sends it the start message.',
            back: '**The Conductor**; a script does the launch.',
            brief: [
              {title: 'In order', lines: [
                '- **The baton.** It overwrites its state record with a handoff block: why it stopped, where, what is still running, any question you have not answered, anything said only in chat, and the next step.',
                '- **Its report.** It publishes this session\'s Conductor Report, with a short For the human page, and links it in the registry.',
                '- **The script.** It runs `oc_self_resume.sh`. The script writes the next row, creates the session on the same model and thinking level, sends the start message, binds the new id, and closes the old row.',
                '- **Its last words.** *"State saved … Successor seated … nothing to paste."* Then it stops.',
              ]},
              {title: 'What the successor inherits, and what it does not', lines: [
                'The outgoing row\'s authority and Briefs, and nothing more. A self-resume grants no new permission, changes no setting and lifts no halt: a question you have not answered travels with the baton.',
              ]},
            ],
            run: [
              '# the outgoing Conductor, from its own turn',
              'bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_self_resume.sh "[ap:ROOT]"',
              '# it is oc.sh launch --self-resume;  add  --brief "[ap:X]"  only when the Manager left a fresh Brief for the next round',
            ],
            fields: [
              ['If the script fails', 'A failure does not prove that nothing was launched. The Conductor looks at what the script did before anything else, and reconciles a successor that exists instead of replacing it. Only once it has established that none was created does it print the one sentence for you to paste.'],
              ['One at a time', 'The script treats the newest bound row as the caller, which may be busy. Any other busy row of the program refuses the launch.'],
              ['Where it is written', 'The Handoff module [ap:Q7LJJB], §1 to §5; the Program Interface [ap:O2QNOF] §1. Code: `scripts/oc_self_resume.sh`, which runs `scripts/oc_launch.py` with `--self-resume`.'],
            ],
            fine: [
              '- A halt that ends the session, or the final stop, is not a context handoff: the Conductor closes its own row and seats nobody.',
              '- A doorbell on the outgoing Conductor rings at this stop, while the program goes on. {{edges|Edge cases}}',
              '- A wait of the old Conductor\'s that rings afterwards wakes it once: it says that its successor owns that worker, and stops.',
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
            id: 'cd-c-manager', cat: 'cd-both', name: 'The Manager starts a successor', toc: 'A Manager-started successor', cmd: 'oc.sh launch "[ap:ROOT]" --resume',
            in: 'A built-in path, not a workaround: whenever a program should continue and no Conductor of it is live.',
            lives: 'The Manager reserves the next row, names the Briefs that row reads and chooses the model. The script sends the same start message: *Resuming from ‹root›*.',
            back: '**The Manager**, on your word or under what you already authorized.',
            brief: [
              {title: 'When it happens', lines: [
                '- **You ask more of a program that has stopped.** Its Conductor finished and closed out; your next request needs a new one.',
                '- **A Conductor died,** or its handoff failed before a successor was seated.',
                '- **A halted program\'s Conductor cannot continue,** and your answer needs someone to act on it.',
              ]},
              {title: 'What is not automatic', lines: [
                'A self-resume copies the outgoing row\'s Briefs and model. A Manager launch copies nothing: the Manager lists the Briefs for the new row (the old one, a fresh one, both or none) and names the model. That is a choice each time, and it is where your newest words get in.',
              ]},
            ],
            run: [
              '# a full program',
              'oc.sh launch "[ap:ROOT]" --resume --authority-file A --model anthropic/claude-opus-5-5 --variant xhigh --brief "[ap:BRIEF]"',
              '# a quick program: the same command; the script sees that the root is quick and sends the quick start message',
              'oc.sh launch "[ap:ROOT]" --resume --authority-file A --model anthropic/claude-opus-5-5 --variant xhigh',
              '# either one may add [--queue-note-file Q] (or --queue-note for a short note) [--keep-hold]',
            ],
            fields: [
              ['The status page', 'The resume lifts a hold whose release is `resume`; `--keep-hold` keeps it through this resume. `--queue-note-file` (or `--queue-note`), `--queue-class`, `--queue-care-file` (or `--queue-care`) and `--queue-hold-file` (or `--queue-hold`) carry your words onto the program\'s entry; none is required.'],
              ['What the new one picks up', 'Whatever the last Conductor saved: its baton, or a quick program\'s `quick_state`. If the old one died before writing it, the new one rebuilds from the records (every worker start is a socket, every ruling a DECISION) and says so in its report.'],
              ['One at a time', 'The launch refuses while another Conductor of the program may still be running, on either backend.'],
              ['Where it is written', 'MANAGING PROGRAMS FROM HERE [ap:8Z49BK], its status table and its section on Briefs; the Program Interface [ap:O2QNOF] §6 and §6b; ⚡ QUICK PROGRAM [ap:XUWU84], *Later, from any session*. Code: `run` in `scripts/oc_launch.py`.'],
            ],
            fine: [
              '- `--model` is required on every launch except a self-resume: the script has no default model.',
              '- The model shown is the quick page\'s own example for the default Claude Conductor. CAST [ap:DDXU5A] holds the current choices.',
            ],
          },
          {group: 'A quick program', cat: 'cd-quick'},
          {
            id: 'cd-c-quick', cat: 'cd-quick', name: 'A quick program\'s successor', toc: 'Quick: state, then a successor',
            in: 'Its baton is small: one block on the root. A successor reads it and begins by asking where the program stands.',
            lives: 'The outgoing Conductor writes [[quick_state|`quick_state`]], closes its row and stops. The successor gets *Resuming quick program at ‹root›; its job is ‹job›* and starts at step 1 of the quick page.',
            back: '**The Conductor** saves its state; the successor is launched with `--resume`.',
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
            in: 'A Conductor that works with forks handles each return in a [[Conductor fork|fork of itself]]. The fork is the Conductor at work, not a second Conductor.',
            lives: 'The fork reads what came back, rules, writes the next job and ends with a short account. The Conductor keeps the account, starts what it names and waits: its own conversation now reads as the program\'s log, one account per return.',
            back: '**The Conductor** forks itself at a return; the fork does that return\'s work, then ends.',
            fields: [
              ['In the App', 'The fork shows for a few minutes beneath its Conductor, with the badge *🍴 Conductor fork*, titled `[ap:PROG]-NNN ▸ 🍴 Conductor fork · ‹what returned›` (`· note` when it was started for a message rather than a return). It never takes its Conductor\'s place in the tree, and never names the program.'],
              ['Steering', 'Steer and ask the program as before: `oc.sh steer "[ap:ROOT]"` reaches the Conductor itself, which relays what bears on the return in hand. Do not steer a fork yourself.'],
              ['On the gauge', 'A fork\'s tokens are the *Conductor fork* slice, right beside *Conductor*. Add the two together when you compare with earlier days: before the forks, *Conductor* held both.'],
              ['Where it is written', '🍴 CONDUCTOR FORK [ap:KBE3LV] in the Toolkit; the specification [ap:CCKOJZ] §9.4 and §9.9. Code: `fork --self` in `scripts/oc_seat.py`; the badge in `transcription-pane/claude_live.py` (`_display_role`, `_lineage`), `opencode_programs.py` (`opencode_row`) and `static/sessions.js` (`nodeRole`); the slice in `scripts/usage_db_sources.py` (`role`).'],
            ],
            fine: [
              '- Not the Manager\'s fork: a [[fork]] or a [[forklift]] is a copy of the Manager\'s conversation, for a job of yours. A Conductor fork is a copy of its Conductor\'s, for one return of its program.',
            ],
          },
          {mark: 'Not settled', note: '**Who starts a quick Conductor\'s successor when its context is full.** The quick page says: save `quick_state`, close your row and stop; *"a successor is launched with `oc_launch --resume`"*. It does not say by whom. A Claude Conductor\'s own standing instructions, the same in both modes, tell it to seat its successor itself with the self-resume script. The launch script accepts either on a quick root and sends the same quick start message. Which is meant is yours to rule: this Help states the page\'s rule and does not choose.'},
          {group: 'When the old one left nothing', cat: 'cd-limit'},
          {note: '**A Conductor that died wrote no baton.** The next one finds no handoff block. It rebuilds where the program stands from the records themselves (every worker start is a socket, every ruling a DECISION, every Result is in its note), and says so in its report. Nothing that was written down is lost; what lived only in the dead conversation is. That is why a Conductor records before it acts: a worker is entered in its state before it is started.'},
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
            lives: 'An ordinary Anchor Point at the program\'s root, `📨 Brief · ‹program› · ‹for -NNN | standing› · rev N`. The session\'s row in the [[registry]] lists the Briefs it reads, and the start message names them.',
            back: '**The Manager** writes it, normally in your words; the Conductor reads it before its first worker.',
            brief: [
              {title: 'What it is', lines: [
                'A durable stand-in for a conversation. Free prose: two sentences or two pages. One for a single session, or a standing one reused across several. A program can have none.',
              ]},
              {title: 'How much it weighs', lines: [
                'As much as you speaking. The Conductor follows its instructions and takes the freedom it grants. Where it overrides a default of the Toolkit, the override wins. A change it makes to the program\'s settings is still recorded as a DECISION. No Brief can invent a consent you did not give.',
              ]},
              {title: 'Named per session, never inherited', lines: [
                'Each Conductor reads the Briefs its own row lists. A Brief on an earlier row is history it may look at, not an instruction it owes. So when the Manager starts a successor, it decides again what that one reads. A self-resume carries the outgoing row\'s list forward.',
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
            id: 'cd-r-worker', cat: 'cd-both', small: true, name: '💬 A worker asks it', cmd: 'oc.sh ask "[ap:ROOT]" --max 540 --when-idle 300',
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
          'A prompt author does not start cold each time. The heavy reading is done **once**, by a reading pass called a [[pre-pass]], which then stops. Each new prompt is written by a fresh **fork** of that finished reading: a copy that already holds the background and is told, by a note of its own, exactly whose prompt to write.',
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
            id: 'cd-p-prepass', cat: 'cd-both', name: 'The pre-pass', cmd: 'oc_seat.sh dispatch --lead --pre-pass',
            in: 'One session does the heavy background reading, writes down what it read, and stops. It never writes a prompt.',
            lives: 'Its own prompt is a small reading assignment in its socket, written by the Conductor. A script starts it with a fixed message: read the standing worker instructions, then your socket; plan your reading, then read.',
            back: '**The Conductor** writes its reading assignment; a script starts it.',
            brief: [
              {title: 'Why read once', lines: [
                'Reading is the expensive part of writing a good prompt. Done once and then copied, it lets every prompt author start warm: it holds the background already, and spends its effort on this one worker\'s prompt.',
              ]},
              {title: 'What it reads, and how that is chosen', lines: [
                'The Conductor chooses the reading and who it will serve together: the program\'s purpose and strategy, its contracts, the manuals its forks will write by, the Project Map with its rules and gotchas, the documentation, the list of code topics.',
                '**The rule that decides:** a pre-pass holds only what its forks\' targets may see. *"Don\'t use a pre-pass if it already has, in what it\'s loaded up, material that should not be available to the target worker."* Telling the author not to pass it on is not enough: *"We don\'t even want the author of the prompt to have that material in mind."* So an auditor\'s prompt author is forked from a clean pre-pass, made before any results existed.',
              ]},
              {title: 'Its own prompt, in two parts', lines: [
                '**The fixed part,** from the script: who it is, that nothing comes before this message, and to read the standing worker instructions and then its socket.',
                '**The written part,** in its socket, from the Conductor: a short assignment naming what to read, that it is a pre-pass which will be forked, which jobs its forks will do, and that it writes no prompt itself.',
              ]},
            ],
            runLabel: 'The fixed message a pre-pass receives',
            run: [
              'You are a LEAD SEAT (session ‹id›) in program [ap:ROOT], started fresh: there is no seat base, so nothing comes before this message; your role and your instructions are in your socket.',
              'Read [ap:6EKDRI], then read [ap:PREPASS] and follow it exactly.',
              '# [ap:6EKDRI] is the Primary Worker Clause: the standing instructions every program worker reads',
              '# then one more paragraph, PLAN, THEN READ: write your reading list first, with a reason for each read, then make every read in one go',
            ],
            fields: [
              ['How many', 'One pre-pass may serve several units and several kinds of fork (prompt authors, a consolidator, a planner) when they share the background. A different model, different background, or material a target may not see: a new one. Which pre-pass each fork uses is the Conductor\'s judgment, every time.'],
              ['Its model', 'A fork keeps its pre-pass\'s model, and may change thinking level. The worker it writes for need not share that model: one Opus author can write one prompt for workers on Opus, Fable and Astra alike.'],
              ['Adding to it', 'New background that a later job needs is added on purpose (`oc_seat.sh resume ‹id› --extend`), or a new pre-pass is made. Results are never added to it: each fork reads them as that job\'s own reading.'],
              ['Where it is written', 'SEATS [ap:H7FOFB] §4c; PRE-PASS AND FORKS [ap:EVN89Y]; the Universal Brief Template [ap:CDRDBM] §1. Code: `dispatch_prompt` and `PLAN_THEN_READ` in `scripts/oc_seat.py`.'],
            ],
            fine: [
              '- A pre-pass is an ordinary lead seat whose role is reconnaissance, on the cast agent of the roles it serves. It is not a quick worker, and not a copy of the Manager.',
              '- A pre-pass cannot be sent more work by mistake: `resume` refuses it unless `--extend` says the extension is on purpose.',
              '- The Conductor waits for it to finish before it forks it, and leaves room in it for one job\'s reading.',
            ],
          },
          {
            id: 'cd-p-fork', cat: 'cd-both', name: 'A fork of it: the prompt author', toc: 'The prompt author', cmd: 'oc_seat.sh fork --base ‹pre-pass id› --socket "[ap:AUTHOR]"',
            in: 'A fresh copy of the finished reading, given one job by a note of its own: write this worker\'s whole prompt.',
            lives: 'It inherits the pre-pass\'s whole conversation, tool results included. Its one new message says: all of that is already read, and its task is not yours; your job is the note of your own socket. The note is included in the message.',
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
            runLabel: 'The message a fork receives, after the pre-pass\'s whole conversation',
            run: [
              'You are a FORK (session ‹id›) of ‹pre-pass id› in program [ap:ROOT]. Everything above this message is ‹pre-pass id›\'s conversation: its reading and its work, carried into this session. Treat it as already read, and do not continue the base\'s own task. The base\'s socket [ap:PREPASS] is not yours to write. Your job is the note of [ap:AUTHOR]: read it in full now and follow it exactly.',
              '--- your socket\'s note, as of your start ---',
              '‹the Conductor\'s assignment: whose prompt, for which agent, the latest results, the rulings since›',
              '--- end of your socket\'s note ---',
              'Read it again only if you have reason to think it has changed.',
              'It is your assignment and your authority, and it says where your report goes.',
              '# then PLAN, THEN READ, as for the pre-pass',
            ],
            fields: [
              ['A new fork for each job', 'Every new prompt forks the pre-pass afresh, never the previous author: each starts from the clean reading, not from another job\'s work. Only finishing or correcting the same prompt resumes the same fork.'],
              ['The Conductor\'s check', 'Before it starts the worker it reads the prompt: purpose, definition of done, gotchas, contract and writes, test plan, read restrictions, the starting map, the output asked for. A small slip it fixes itself; a real gap goes back to that fork.'],
              ['A cheaper worker', 'Before a worker on a cheaper model than the author (always before DeepSeek), one fresh session on the worker\'s own model reads the prompt and says what it would have to guess, and the author amends it. That is a [[readiness reading]].'],
              ['Where it is written', 'The prompt-author guidance [ap:24DKOF]; SEATS [ap:H7FOFB] §4c; the author\'s manual [ap:IULRU4]. Code: `fork_claude_prompt` in `scripts/oc_seat.py`.'],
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
            'When the work is on its ground and a check shows it has room. The Conductor writes the new piece\'s prompt itself and sends it into the same conversation. No warm-up, and nothing read twice.',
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
            '# 3 · is the work on the current worker\'s ground? then check its room; this sends nothing',
            'oc_seat.sh resume ‹worker id› --socket "[ap:LEG]" --check-only',
            '# a real reading: 43% used, against a landing target of 70%',
            '🧮 ses_… · seat · quick-sol61-fast-max|openai/gpt-6.1-sol-fast · context 374,498 / 872,000 tokens = 43% (land_by 70%)',
            '# exit 0, room: the Conductor writes the piece\'s prompt and resumes that same conversation',
            'oc_seat.sh resume ‹worker id› --socket "[ap:LEG]" --no-wait',
            '# exit 3, at or past its target: a fresh worker instead, its prompt written by a boom-fed author',
            'oc_seat.sh quick --agent ‹worker agent› --socket "[ap:LEG]" --program "[ap:ROOT]" --row CODE --no-wait',
            '# 4 · either way, it waits in the background by the worker\'s id, with its turn ended',
            'oc_seat.sh wait ‹worker id› --max 3000',
          ]},
          {group: 'Choosing who does it', cat: 'cd-quick'},
          {
            id: 'cd-n-resume', cat: 'cd-quick', name: 'Resume the same worker', toc: 'The same worker', cmd: 'oc_seat.sh resume ‹id› --socket "[ap:LEG]"',
            in: 'The worker that did the last piece does the next one, in its own conversation, keeping everything it read and did.',
            lives: 'Two conditions: the work is on its ground (the Conductor\'s judgment), and `--check-only` exits 0 (its room, against its own landing target). Then the Conductor writes the piece\'s prompt and resumes it there.',
            back: '**The Conductor** judges and writes the prompt; a script checks the room and sends.',
            brief: [
              {title: 'Why this comes first', lines: [
                'The worker already holds the ground: the code it read, what it changed, and why. A short prompt is enough, and nothing is read twice.',
              ]},
              {title: 'The prompt it writes', lines: [
                'Complete by reference, so that a fresh worker could take it over if this one cannot: your request verbatim, with its handle; *your previous leg\'s prompt still binds where unchanged*; every ruling or answer since, by handle; and where the Result goes.',
              ]},
              {title: 'The message the worker gets', lines: [
                'Fixed words from the script, pointing at the new note: *"FOLLOW-UP from your conductor … Your earlier work is above; the socket named here is this run\'s instruction. First … check your context with context_status. Then read your current socket … and follow it."* So the worker checks its own room too, before it begins.',
              ]},
            ],
            fields: [
              ['What the check measures', 'That worker\'s conversation, not the Conductor\'s: the size of its last completed call, against its model\'s landing target. {{cd-context/cd-x-targets|The targets}}'],
              ['Exit 0 is not a promise', 'It is a look before the send, not a guarantee. The worker checks again itself, and may still decline. {{cd-next/cd-n-declines|It declines}}'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84], *The next worker*, step 1. Code: `cmd_resume`, `cmd_resume_claude` and `follow_up_prompt` in `scripts/oc_seat.py`. The worker\'s side: FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053]. In the Jobs tab: {{jobs/follow-up|Follow-up}}.'],
            ],
            fine: [
              '- A busy worker is refused: a follow-up goes only to an idle one.',
              '- `--force` sends past the target. The quick procedure never tells the Conductor to use it.',
              '- On OpenCode the refusal reads *"Fork a fresh seat with the continuation as its task"*. In a quick program that means: start the right replacement. It never means a copy of the full worker.',
            ],
          },
          {
            id: 'cd-n-fresh', cat: 'cd-quick', name: 'A fresh worker', cmd: 'oc_seat.sh quick --agent ‹agent› --socket "[ap:LEG]" --program "[ap:ROOT]"',
            in: 'A new conversation takes the next piece, knowing only what its prompt tells it.',
            lives: 'By default its prompt is written by a [[boom-fed author]]: a fork of the program\'s one small reading pass. For a narrow piece whose prompt is obviously sound, the Conductor writes it.',
            back: '**A prompt author**, or the Conductor, writes the prompt; the Conductor starts the worker.',
            brief: [
              {title: 'When', lines: [
                'The old worker is at or past its target (the check exits 3). Its conversation is gone. Or the next piece is not on its ground.',
              ]},
              {title: 'What the new worker receives', lines: [
                'One fixed message: *"You are a QUICK WORKER … Your socket is ‹leg›: its note is your prompt. Read it in full and follow it"*, and the program\'s Project Maps to render before it acts. Nothing of the old worker\'s conversation, and nothing of the author\'s.',
              ]},
            ],
            fields: [
              ['The author', 'Reads the latest leg and the rulings since, and may ask the boom about older history. {{cd-prompts/cd-p-quick|The boom-fed author}}'],
              ['Still one at a time', 'A new session is not a new program, and not a second job. It never runs beside the old worker.'],
              ['Where it is written', '⚡ QUICK PROGRAM [ap:XUWU84]: *The next worker*, steps 2 and 3, and step 3 of *For the Conductor* (start a worker). Code: `quick_prompt` in `scripts/oc_seat.py`.'],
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
            lives: 'It finishes recording the current step (going a little over for that is fine), starts no new worker, then follows the Handoff module: the baton, its report, the self-resume script.',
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
            lives: 'It writes [[quick_state|`quick_state`]], runs `oc.sh registry close "[ap:ROOT]" --number N`, and stops. A successor is launched with `--resume`, and starts at step 1 of the quick page.',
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
              ['`oc_seat.sh resume ‹id› --socket "[ap:S]" --check-only`', 'One line: that session\'s tokens, its window, the share used and its landing target. It sends nothing.', 'Any worker, from outside.'],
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
            'oc_seat.sh dispatch --agent ‹author agent› --lead --pre-pass --socket "[ap:PREPASS]" --program "[ap:ROOT]" --variant ‹level› --no-wait',
            '# 4 · a fork of it writes implementer 1\'s whole prompt; the Conductor checks it, then starts the implementer',
            'oc_seat.sh fork --base ‹pre-pass id› --socket "[ap:AUTHOR-1]" --no-wait',
            'oc_seat.sh quick --agent ‹implementer agent› --socket "[ap:LEG-1]" --program "[ap:ROOT]" --no-wait',
            '# 5 · the implementer builds in its own worktree and stops at its target with work left:  Leg 1 · continues',
            '# 6 · a new fork of the same pre-pass, given Leg 1\'s Result, writes the next prompt; implementer 2 carries on:  Leg 2 · continues',
            '# 7 · once results reach about three, a consolidator keeps one running record, and the next author reads that',
            '# 8 · the last piece lands:  Leg 3 · done.  An audit runs only if you allowed one',
            '# 9 · the Conductor writes its report and the program\'s card, closes its row and stops',
            '# and whenever a Conductor reaches its context target along the way:',
            'baton  →  Conductor Report  →  oc_self_resume.sh "[ap:ROOT]"  →  Conductor -002:  Resuming from [ap:ROOT]',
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
              ['**A test analyst**', 'Reads where the test time went, and rewrites the hot list for the next prompts.', '**The Conductor:** by default above two implementers.'],
              ['**An audit**', 'An independent check of the finished work.', '**You:** none unless you allowed one.'],
            ],
          }},
          {note: '**A spec-first variant** puts one more piece in front: a spec author writes the contract, it is reviewed and locked, and only then does the first implementer start. It is for work where a contract must be agreed before code. Other shapes are outside this tab.'},
          {note: '**Where it is written:** the Universal Brief Template [ap:CDRDBM]: *The Pieces block* (a spine, the usual), §4 (implementers; partials are expected), §5 and §6 (history between pieces; the consolidator) and §7 (the test analyst). PRE-PASS AND FORKS [ap:EVN89Y]. The spec-first variant: SPEC-FIRST SINGLE UNIT [ap:J5H71G].'},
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
              ['`oc.sh quick …`', 'Makes a quick program (its root, card and job) and starts its Conductor; on the fresh and fork routes, its first worker too. With a `--queue-*` flag, it also writes the program\'s status-page entry.', 'The Manager, usually through a fork'],
              ['`oc.sh launch "[ap:ROOT]" --seeded | --resume …`', 'Starts a Conductor on an existing root: reserves the row, creates the session, sends the start message, binds its id. A full program\'s launch writes its status-page entry; a resume lifts a `release: resume` hold unless `--keep-hold`.', 'The Manager'],
              ['`oc_self_resume.sh "[ap:ROOT]"`', 'The same launch, by the outgoing Conductor, for its own successor.', 'The Conductor'],
              ['`oc.sh registry activate | close | read "[ap:ROOT]" --number N`', 'A Conductor acknowledges its row, closes it at a stop, or reads one row.', 'The Conductor'],
              ['`oc_seat.sh quick | dispatch | fork | resume | wait | info`', 'Start a quick worker, a program worker or a pre-pass; fork a pre-pass; resume an idle worker; wait on a session; look at one.', 'The Conductor'],
              ['`oc.sh steer "[ap:ROOT]" --rules | --asks --file F`', 'A message into the Conductor\'s conversation.', 'The Manager'],
              ['`oc.sh steer --manager --asks --file F`', 'A question to the Manager on duty.', 'The Conductor; a worker'],
              ['`oc.sh ask "[ap:ROOT]" --max 540 --when-idle 300`', 'A worker\'s question to its Conductor, which waits for the answer.', 'A worker'],
              ['`oc.sh card "[ap:ROOT]" --result-file F`', 'Writes the Result on the program\'s 📇 Card, at a done or halted stop; Owed goes beside it as typed items (`--owed-item` with `--owed-owners`, or `--owed-json`), and `--owed-close ID` closes one. The card\'s Workflowy note is a one-way copy of the engine\'s `prog.cards` rows; an unmigrated engine refuses with exit 75 and nothing written.', 'The Conductor'],
              ['`oc.sh card "[ap:ROOT]" --owed-item T --owed-owners dan`', 'Adds one open Owed item to the program\'s 📇 Card: `--owed-owners` names who owes it (`dan` by default, comma-separated), `--owed-kind` and `--owed-urgency` its kind and pace. Only open items that carry Dan count in *Needs you*; `--owed none` clears them all as withdrawn, and prose `Dan:` lines are no longer parsed.', 'The Conductor; the Manager on Dan\'s word'],
              ['`oc.sh card "[ap:ROOT]" --progress-file F`', 'Writes the program\'s rough progress on its 📇 Card at each worker return (an unchanged line is not rewritten). A finished line reads `100% · done — ‹the Conductor\'s one-sentence account of the outcome›`; with no explicit Progress, a done Result supplies its opening sentence, shortened, as a best-effort fallback. Older finished cards get that fallback on read, including a bare `100% · done`; halted leaves the estimate alone. Running and Recently finished show it under the program\'s name: a small bar and the number when it starts with a percentage, then the words, ellipsized; hover for the whole line.', 'The Conductor'],
              ['`context_status`', 'How full the caller is, and its own target. A tool, not a command.', 'Every agent'],
            ],
          }},
          {note: "**Words never go inside a command's quotes.** Anything longer than a short phrase, or carrying $, a backtick or a quote, goes in by file: `--purpose-file F`, or `--purpose-file -` with a quoted heredoc (`<<'EOF'` … `EOF`). Short uncomplicated one-line argv values remain allowed. Exactly two named exceptions stay inline: the Manager self-fork title and the Conductor self-fork note, short and one line in single quotes (apostrophe: `'\\''`), never a file or heredoc. Their unchanged caller proofs refuse if Bash changes the words (Desk-031, [ap:X0ML97]). Every other prose flag has a file twin, and the card's Owed flags have theirs (`--owed-item-file`, `--owed-json-file`, each one item or one array per file); `--owed` itself takes only `none` now, the explicit clear. One stdin source per command."},
          {code: [
            '# A holds Dan\'s words, written first; the Purpose comes on stdin, so it is the one stdin source',
            'oc.sh quick --parent "[ap:SESS]" --title "Seat cost check" --job job.md --route scouted --row CODE --authority-file A --purpose-file - <<\'EOF\'',
            'Dan, Manager-Session-342, 2026-12-03 — "Why did the big seat cost $0.19 a call? Run oc.sh usage, and don\'t lose his words."',
            'EOF',
          ]},
          {group: 'Where each number lives', sub: 'this Help names the owner; it is never the owner', cat: 'cd-record'},
          {table: {
            columns: ['The number or default', 'Its owner'],
            rows: [
              ['Context targets by model and role, and each model\'s real window', '`CONTEXT_PROFILES` in `plugins/context-status.ts`; mirrored on CAST [ap:DDXU5A].'],
              ['Which model a Conductor, a worker, a prompt author or a helper runs on by default', 'CAST [ap:DDXU5A]. A quick launch\'s own fallbacks: ⚡ QUICK PROGRAM [ap:XUWU84], *For the Manager*, and `scripts/oc_quick.py`.'],
              ['A consolidator at about three results; a test analyst above two implementers', 'The Universal Brief Template [ap:CDRDBM]: *The Pieces block*, §6 and §7.'],
              ['A question to a Manager: at most 1,500 characters', 'THE SIDE CHANNEL [ap:RIXJ62], *Who may reach whom*.'],
              ['A quick Conductor\'s 30-minute timer while it waits for an answer', '⚡ QUICK PROGRAM [ap:XUWU84], step 5.'],
              ['A worker\'s question: `--max 540 --when-idle 300`', '⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor*; the Program Interface [ap:O2QNOF] §6c.'],
              ['Waits: `--max 540` in the foreground, `--max 3000` in the background', '⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor*; SEATS [ap:H7FOFB] §7.'],
              ['About 200K tokens for a full Conductor\'s start-up reads', '⚡ QUICK PROGRAM [ap:XUWU84], *Promotion to the full procedure*, step 5: an estimate, not a limit.'],
              ['A quick pre-pass lands below about 0.3 of its window; a question to the boom takes about 12 to 25 minutes', 'BOOM-FED AUTHOR [ap:A1WY8J] §1 and §2.'],
              ['The App\'s own names, colours, marks, model lists and id grammars', '`GET /api/app/metadata`: one payload built from the owning registries by `transcription-pane/app_metadata.py` (twelve families, `schema_version: 1`, a commit-pinned ETag) and read once per page boot by `static/app-metadata.js`. No browser file keeps a copy of its own.'],
            ],
          }},
          {group: 'Code', cat: 'cd-code'},
          {list: [
            ['`scripts/oc_launch.py`', '`run` (a launch, a resume, a self-resume); `compose_ignition`, `compose_quick_ignition` and `_ignition_stamp` (the start message).'],
            ['`scripts/oc_common.py`', '`quick_policy` (the one deciding field); `context_profiles`, `context_profile`, `profile_target` and `context_role` (the targets, read from the plugin\'s table).'],
            ['`scripts/oc_quick.py`', 'A quick program\'s birth: its root note (`root_note_text`), its job and its launch.'],
            ['`scripts/oc_self_resume.sh`', 'The wrapper a Conductor runs to seat its successor.'],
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
          'Each layer speaks up in its own way, and only when something is wrong.',
          'At once for a trip; within the hour for a stale backup; daily for the archive.',
          'Whatever the Manager cannot safely fix on its own.',
        ]},
        {section: 'ab-sessions', kind: '7 · Conversations', sub: 'copied, kept, then trimmed', cells: [
          'Copied and backed up while they stay live. Removed only from a sealed program.',
          'Copied every 15 minutes. Removed a week after the seal.',
          '**The seal.** And a ★ on a program keeps its conversations live.',
        ]},
        {section: 'ab-workflowy', kind: '8 · Workflowy', sub: 'cut, export, delete', cells: [
          'Finished pages are frozen. After two work days untouched, they move into archive files.',
          'Once a day while its timer is on: the cut, the export and the delete, in one run.',
          '**Switching the daily archive on**, each **release**, and **the seal** on a full program.',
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
          'Old material does not pile up either. The conversations of a program you have sealed are removed from OpenCode and Claude Code a week later, and a finished program record leaves Workflowy once it is frozen and has stayed untouched through two work days of its program (a daily run takes it, whenever the archive\'s timer is on). Nothing goes before a verified copy exists, and everything stays readable.',
          'All of it runs by itself. This tab takes the eight layers of the table above one at a time. Each section opens with the short answer. The rows under it open to the details, the exact paths and commands, and the file or page that owns each number.',
        ],
        cards: [
          {cat: 'ab-copy', title: 'What protects the work', lines: [
            'Three layers, so that one bad command costs minutes. The **delete guard** refuses it before it runs. The **sentinel tripwire** catches what the guard cannot see, and freezes every agent. The **backups** bring back what was lost anyway: most things as they were 15 minutes ago.',
          ]},
          {cat: 'ab-archive', title: 'What happens to old material', lines: [
            'It moves out of the way, and stays readable. A sealed program\'s conversations are trimmed after a week: History keeps a compact copy for good, and a full copy goes to E: first. Finished Workflowy pages are frozen first, then move into archive files once a day while the archive\'s timer is on, and every handle still opens.',
          ]},
          {cat: 'ab-yours', title: 'What stays yours', lines: [
            'Three things. **A copy off this machine:** every copy we make lives on its E: drive. **Files that Git ignores,** repository by repository. And **the seal:** it is your word that a program is over, and only then are its conversations trimmed and its whole record archived.',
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
              ['Removing a sealed program\'s old conversations', '**History\'s daily system timer**', 'Its sweep, 7 days after the later of the seal and Keep-rule activation; Keep or a program ★ holds it. {{ab-sessions/ab-s-trim|Trimming}}'],
              ['Moving finished records out of Workflowy', '**A timer**', '`oc.sh archive_schedule --apply`, once a day while its timer is on. {{ab-workflowy|Workflowy}}'],
              ['Fixing what stops a program from archiving', '**The Manager**', 'Under your standing ruling. {{ab-messages/ab-m-archive|The archive\'s notice}}'],
              ['Recovering after a trip', '**The Manager**, through a worker', 'Under your standing ruling; or it keeps everything frozen for you. {{ab-messages/ab-m-trip|A sentinel trips}}'],
              ['Sealing a program', '**You**', 'A done quick program seals itself after two quiet days. {{ab-workflowy/ab-y-sealed|A sealed program, whole}}'],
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
              ['**Every day**, 19:00 UTC', '`oc.sh archive_schedule --apply`', 'The Workflowy archive: cut, sweep, export, delete. It runs `oc.sh archive_daily --apply --sweep-apply`, so the sweep freezes too. It fires only while this timer is enabled.', '`oc-archive-daily.timer`'],
              ['**Every day**, with or without the App', '`oc.sh history sweep`', 'The month\'s image in the Library, then trimming held by Keep or a program ★.', '`oc-history-sweep.timer`'],
              ['**Every week**, Sunday 05:45', '`oc.sh backup verify`', 'Proves that every kind of copy reads back.', '`wsl-backup-weekly.timer`'],
              ['**Always on**', 'The tripwire\'s watcher', 'Watches the 17 sentinels in the WSL home.', '`oc-tripwire.service`'],
              ['**From sign-in**, always', '`oc_tripwire_watch.ps1 -Run`', 'Watches the 11 sentinels on the E: drive.', 'The Windows task `oc-tripwire-e`'],
            ],
          }},
          {note: '**One time is in UTC.** The Workflowy archive runs at 19:00 UTC all year: 14:00 in New York in winter, 15:00 in summer. Everything else follows this machine\'s own clock.'},
          {note: '**After the machine was off:** the backup, History and usage-copy timers run a missed job as soon as WSL is back. The archive does not catch up: its next run reports the missed day. And after a Windows restart, WSL starts only when something opens it; the timers then start by themselves.'},
          {note: '**Not ours, and not here.** The distribution\'s own timers (package updates, log rotation). Two timers of ours that have nothing to do with safety: `oc-strands`, every 2 minutes, wakes OpenCode sessions that a restart left waiting, and `oc-upgrade-watch`, Sunday 12:00, checks for upgrades. And the developer\'s own backup tool at 09:00: {{ab-edge/ab-e-example|The developer\'s own setup}}.'},
          {group: 'On a brand-new system', sub: 'install each once, then check it', cat: 'ab-check'},
          {table: {
            columns: ['Layer', 'Install it', 'Check it', 'Healthy looks like'],
            rows: [
              ['**The backup**', '`oc.sh backup init`, then `oc.sh backup units --install`', '`oc.sh backup status`', 'Its first line ends `OK`.'],
              ['**The backup\'s watchdog**', 'From Windows PowerShell, not as administrator: `wsl_backup_watchdog.ps1 -Install`', 'The same script with `-Status`; `-Test` shows one notification.', 'A notification appears.'],
              ['**History\'s 15-minute copy**', '`oc.sh backup units --install`, the same step as the backup; `oc.sh history install-capture` installs that pair alone', '`oc.sh history status`', '`"capture_timer":"enabled"`, `"capture_state":"ok"`'],
              ['**The usage database**', '`oc.sh usage_db timers --install`', '`oc.sh usage_db timers`', 'Three timers, each with a next run.'],
              ['**The daily archive**', '`oc.sh archive_schedule --install`. **This switches it on:** it enables the timer and starts it in one step', '`oc.sh archive_schedule --status`', 'On: `Archive: ✅ daily timer on, the newest due slot ran`. Off: `⚠️ the archive timer is disabled`, the expected reading while it is off on purpose'],
              ['**The tripwire**', '`oc.sh tripwire install --mode halt`, then `oc.sh tripwire place`', '`oc.sh tripwire status`', 'It ends `All sentinels present and watched.`'],
              ['**The delete guard**', 'Nothing to install: it comes with the Claude host\'s hook and the OpenCode plugin, enforcing. The live switch outranks the default', '`oc.sh delete_guard status`', '`delete guard: enforce (repository default)`'],
            ],
          }},
          {note: '**What the installers need:** WSL with systemd, and your passwordless `sudo`. They call it themselves, so run them as yourself, never as root. The whole order for a new machine is the setup checklist [ap:MESGYS], rows 14, 14b and 14c.'},
          {note: '**Installing the daily archive is switching it on.** No form of that command only installs. Whenever the timer is off, `--status` prints `⚠️ the archive timer is disabled: oc.sh archive_schedule --install`. That line is a reading, not an instruction: {{ab-workflowy/ab-y-on|The switch, and whether it is on}}.'},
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
          'The agent gets an answer in place of the command\'s output: *we did not run it, here is why, here is what to do*. It reads that, and works around it. Nothing else in its conversation changes, and nobody else is disturbed.',
        ],
        cards: [
          {cat: 'ab-guard', title: 'What it refuses', lines: [
            'A recursive delete (`rm -r`, `rmtree`, `find -delete`, `git clean` and their cousins), unless it can prove that every target sits in a scratch, temp, worktree, build or cache folder.',
          ]},
          {cat: 'ab-guard', title: 'What happens next', lines: [
            'Nothing in the command runs. A reviewing agent judges the refusal in the background. If it says ALLOW, the agent may run the same command once more, and it goes through.',
          ]},
          {cat: 'ab-guard', title: 'Its blind spot', lines: [
            'A delete hidden inside a script that the command runs. The guard reads the command\'s text, not the script. That is what the tripwire is for.',
          ]},
        ],
        items: [
          {group: 'What the agent reads', sub: 'in place of the command\'s output', cat: 'ab-guard'},
          {list: [
            ['The refusal, for a delete of the home folder', 'Refused by the delete guard: `rm -r ${HOME}`: /home/daniel347x (your home folder) is not inside a scratch, temp or worktree folder. Nothing in this command ran. Deletes are allowed inside: … A reviewing agent is checking this exact command now (review R0123456789, usually within two minutes): run `oc.sh delete_guard wait R0123456789` to get its verdict. If it says ALLOW, run exactly the same command again from the same folder within 15 minutes and it will run once. If it says DENY, do not delete it: work inside your own scratch or worktree, or report it to whoever started you. Never rephrase a refused delete to get past the guard.'],
          ]},
          {group: 'What it catches', cat: 'ab-guard'},
          {
            id: 'ab-g-refuses', cat: 'ab-guard', name: 'A recursive delete, outside the allowed folders', toc: 'What it refuses',
            in: 'Any command that deletes a whole folder tree, unless every target is provably somewhere disposable.',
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
              ['How often', 'Replayed over every past shell call: about one refusal for every 8 or 9 hours that a program is active. Most are false alarms, which is the reviewer\'s work.'],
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
            id: 'ab-g-reviewer', cat: 'ab-guard', name: 'The reviewer',
            in: 'A second opinion on every refusal, so that a false alarm costs the agent a minute or two, not its job.',
            lives: 'A Claude model, never GPT, judges the exact command in the background: ALLOW or DENY, with a reason. ALLOW lets that same command run **once**, within 15 minutes. DENY keeps it refused for 24 hours.',
            back: '**At each refusal**, by a reviewing agent that the guard starts.',
            brief: [
              {title: 'What the agent does', lines: [
                'It runs `oc.sh delete_guard wait ‹review id›` to learn the verdict. On ALLOW, it runs exactly the same command again from the same folder. On DENY, it does not delete, and finds another way. It is told never to rephrase a refused delete to get past the guard.',
              ]},
              {title: 'Why in the background', lines: [
                'The refusal has to be instant, and the same on both backends. A check that waited for a model would hold the agent\'s turn open, and a restart could lose the verdict.',
              ]},
            ],
            fields: [
              ['No answer', 'A reviewer that fails, times out or answers unclearly leaves the command refused.'],
              ['Which model', 'Claude Opus 5.5 at max, then at xhigh. It sees the command, its folder, the guard\'s reason and who is asking. It has no tools.'],
              ['Where it is written', '`docs/delete-guard.md`, *The reviewer*. `config/delete-guard.json` owns the 15 minutes, the 24 hours and the model. Code: `scripts/claude_headless/delete_guard_review.py`.'],
            ],
          },
          {group: 'Where it lives', cat: 'ab-check'},
          {
            id: 'ab-g-hooks', cat: 'ab-clock', name: 'Where it hooks in',
            in: 'In both places where an agent can run a shell command, and for every role: workers, Conductors and Managers alike.',
            lives: '**Claude Code:** the Claude host\'s hook on every Bash call. **OpenCode:** a plugin on every shell call. Both apply the same rules.',
            back: '**On every call**, by code. No agent can skip it.',
            fields: [
              ['Claude Code', 'The host\'s hook that runs before each tool call. A refusal is answered as a denied permission, with the message.'],
              ['OpenCode', '`plugins/delete-guard.ts`. If its check cannot run, the delete is refused, never passed unread.'],
              ['Where it is written', '`docs/delete-guard.md`, *The two hooks*.'],
            ],
          },
          {
            id: 'ab-g-switch', cat: 'ab-check', name: 'The switch', cmd: 'oc.sh delete_guard mode off|shadow|enforce',
            in: 'One switch for both backends, read at every command, so a change needs no restart.',
            lives: '`off`: nothing is read or refused. `shadow`: it logs what it would refuse, and refuses nothing. `enforce`: it refuses, and is the shipped default. The live switch outranks that default.',
            back: '**You**, or the Manager on your word.',
            fields: [
              ['On a brand-new system', 'Nothing to install or activate: the guard comes with the Claude host\'s hook and the OpenCode plugin, and enforces from the first command.'],
              ['Is it working?', '`oc.sh delete_guard status`: the mode and whether it came from the repository default or the switch, then the last day\'s refusals and verdicts.'],
              ['Where it is written', '`docs/delete-guard.md`, *The switch*. `config/delete-guard.json` holds the default, `enforce`; the live switch is a small file in the companion\'s state folder.'],
            ],
          },
          {code: [
            '# oc.sh delete_guard status   (a real reading of 2026-11-24, shortened)',
            'delete guard: enforce (switch)',
            'last 24 h: refused 3 · would refuse (shadow) 0 · allowed after review 0 · refused after a DENY 0 · verdicts ALLOW 0 / DENY 3 / failed 0 · pending 0',
            '  2026-11-24 06:11 refused … rm -rf /mnt/e/__delete_guard_probe_zz',
            '      why: /mnt/e/__delete_guard_probe_zz is not inside a scratch, temp or worktree folder',
            '  2026-11-24 06:11 verdict DENY (claude-opus-5-5 max) …',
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
                'The Manager\'s own conversation may be nearly full, and this has to be right. So it forks a worker, or forklifts a quick program when its own context is low.',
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
            in: 'After each daily run, one message names every program that was held, that failed, or that is still large. A clean run sends nothing.',
            lives: '`Daily archive writes: … Daily archive needs attention · ‹day› UTC · N items`, then each program with its size in Workflowy and the cause. It is not cropped.',
            back: '**After each daily run**, by the archive script. **The Manager** fixes what it names.',
            brief: [
              {title: 'Your ruling', lines: [
                '*"I want the Manager empowered every time it learns a program failed to archive. Use your judgment to decide what\'s a real problem. If the fix is dangerous or unclear, or there\'s real ambiguity, halt and show it to me. Otherwise just make the fix."*',
              ]},
              {title: 'In practice', lines: [
                'The Manager repairs the program\'s records itself, whether its Conductor is alive or not, or forklifts a program on Claude Opus 5.5 to do it. The next daily run archives whatever is then clean.',
              ]},
              {title: 'Which holds are worth a message', lines: [
                'A real error (a quick program\'s records that do not parse, a freeze register or journal the daemon cannot read, a failed `freeze.verify`) is named at every run. Any other hold, such as a daemon that does not know the freeze verbs yet or live sessions that cannot be read, is named only once the program is large and has been held about a day. An ordinary wait, such as a frozen page still waiting out its window or a done quick program not yet quiet for two days, is never named.',
              ]},
            ],
            fields: [
              ['Its road', 'To the Manager on duty. While the inbox agent covers, to the inbox, which passes it to the primary in its next batch. {{ib-reaches|What reaches it}}'],
              ['If it cannot be delivered', '`oc.sh archive_schedule --pending` shows it at the next Manager\'s start.'],
              ['Check at any time', '`oc.sh archive_schedule --status`, or the `Archive:` line of `oc.sh managers`.'],
              ['While the timer is off', 'No run, so no notice. `--status` still lists the holds of the last scheduled run. Lines about a missing keep list, or a state note that would not parse, are the old cut\'s, and the cut no longer reads either. Do not repair them, and do not install the timer to clear them.'],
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
          '**Three different things happen to a conversation, on three different clocks. A compact copy is made every 15 minutes. The whole conversation is backed up where it stands. And, much later, the live conversations of a sealed program are removed.**',
          'Keep them apart: the first two only copy. Nothing is taken out of OpenCode or Claude Code until a program has been [[seal|sealed]] for a week. Even then, a full copy is written to E: and read back first.',
        ],
        cards: [
          {cat: 'ab-copy', title: '1 · The compact history: always', lines: [
            'Every 15 minutes, every conversation that changed is copied into [[History]]: prompts, answers, tool names and short previews. With or without the App. It is kept for good.',
          ]},
          {cat: 'ab-copy', title: '2 · The full copy: backed up, never moved', lines: [
            'The live stores themselves, OpenCode\'s database and Claude\'s transcripts, are in the 15-minute backup. The live conversations stay exactly where they are.',
          ]},
          {cat: 'ab-archive', title: '3 · The removal: only after a seal', lines: [
            'A week after a program is sealed, its conversations are [[trimmed]]: a full original goes to E:, is read back, and only then is the live copy deleted.',
          ]},
        ],
        items: [
          {group: 'The three, side by side', cat: 'ab-copy'},
          {table: {
            columns: ['', '1 · The compact history', '2 · The full copy', '3 · The removal'],
            rows: [
              ['**What it does**', 'Copies a reduced version into History\'s own database.', 'Copies the live stores, whole, into the backup.', 'Deletes the live conversation from OpenCode or Claude Code.'],
              ['**Which conversations**', 'Every one that changed, open ones included.', 'All of them.', 'Only a sealed program\'s. Never a Manager\'s, never one outside a program.'],
              ['**When**', 'Every 15 minutes, at :10 :25 :40 :55.', 'Every 15 minutes. The Claude host\'s database: every 6 hours.', 'Daily, once the seal is 7 days old.'],
              ['**What the copy holds**', 'Prompts, answers, tool names, short input previews. No thinking, no tool outputs.', 'Everything.', 'Everything, as one [[full original]] on E:, written before the delete.'],
              ['**Does the live conversation stay?**', 'Yes.', 'Yes.', '**No.** History\'s copy and the full original stay.'],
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
            in: 'The old conversations of a finished program are removed from OpenCode and Claude Code, so that the live stores stay small.',
            lives: 'Once 7 days have passed since the later of a program\'s seal and Keep-rule activation, and it carries no Keep or program ★, the daily sweep writes each eligible conversation to E: as a full original, reads it back, and only then deletes the live copy. New programs are not starred automatically. History keeps its own copy for good, marked *trimmed*.',
            back: '**Every day**, by History\'s system timer, with or without the App.',
            brief: [
              {title: 'What is never trimmed', lines: [
                '- A Manager\'s own conversations.',
                '- A conversation outside any program.',
                '- Anything of a program that is not sealed, or was reopened.',
                '- A program with a ★ on it, or tagged `#oc-persist`.',
                '- Anything still running or waiting.',
                '- A conversation you brought back by hand.',
              ]},
              {title: 'What a trim keeps', lines: [
                'History\'s compact copy, for good. The full original, in the Library\'s `history\\full-originals\\`. And every mark: stars, notes and names are tied to the conversation\'s own id, so they keep working.',
              ]},
              {title: 'If anything fails', lines: [
                'The conversation stays live. A full original that cannot be written, or cannot be read back, means a skip, never a delete.',
              ]},
            ],
            fields: [
              ['A ★ on a session', 'It means *find this again*, not *keep this live*: it does not hold a trim. Only a ★ on the program does.'],
              ['The switch', '`trim_enabled` in `config/session-history.json`: on. The 7 days are `trim_sealed_days`, beside it.'],
              ['A quick program', 'It seals itself two quiet days after it is done. So its conversations leave nine or ten days after it went quiet. {{ab-workflowy/ab-y-sealed|A sealed program, whole}}'],
              ['Where it is written', '`docs/session-history.md`, *Trimming: archive first, Dan\'s switch*, its rules R1 to R7; [ap:BZ38US]. Code: `trim_plan`, `write_originals` and `prune` in `scripts/oc_history.py`.'],
            ],
          },
          {
            id: 'ab-s-restore', cat: 'ab-archive', name: 'Bringing one back', cmd: 'oc.sh history restore KEY',
            in: 'A trimmed conversation can be made live again, and resumed, from its full original.',
            lives: 'The key is History\'s own: `opencode:ses_…` or `claude:cc-…`. A conversation that is still live is compared, never overwritten. To only read a trimmed one, nothing needs restoring: History shows it.',
            back: '**You**, or a Manager you ask.',
            fields: [
              ['Afterwards', 'History clears the *trimmed* mark, and the automatic sweep leaves a conversation you restored alone.'],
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
          '**A program keeps its whole record in Workflowy, so Workflowy is where finished material piles up. A finished page is frozen, and once it has stayed untouched through two work days of its program, it can move out of Workflowy into an archive file on E:. It stays readable by the same handle.**',
          'Archiving a running program has three stages, and they are three different things. **The cut** moves the ripe frozen pages aside. **The export** writes them to a file. **The delete** takes them out of Workflowy. Each is explained on its own below, and one daily run does all three. It runs only while its timer is on, and `oc.sh archive_schedule --status` says whether it is: {{ab-workflowy/ab-y-on|The switch, and whether it is on}}.',
        ],
        cards: [
          {cat: 'ab-archive', title: '1 · The cut', lines: [
            'A script moves a running program\'s frozen pages that have waited out their window into a new Dock beside it. It never decides what is finished: a freeze does. The program stays where it is, and keeps running. Nothing has left Workflowy yet.',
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
            in: 'You could lose every conversation and, by design, most programs would carry on.',
            lives: 'A program\'s [[registry]], its state, its [[Brief|Briefs]], every worker\'s prompt and every Result are Workflowy records. The next Conductor starts from those, not from an old conversation.',
            back: '**By design**, not by test: nobody has deleted the conversations to prove it.',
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
            lives: 'A Conductor freezes at each acceptance, right after it changes the title. The scripts freeze the records they write once. The [[freeze sweep]] freezes what a program\'s own records already show finished. And you can type the tag yourself.',
            back: '**At each act**, by whoever performs it: a Conductor, a script, the sweep, or you.',
            brief: [
              {title: 'The acts', lines: [
                '- **A closing summary is accepted** (a [[FINAL]]): the whole unit or wave it closes.',
                '- **A running summary is accepted** (a PREFIX): the earlier summary and the work behind it, never the newest work.',
                '- **A result is accepted**, in a program without summaries: that result.',
                '- **A specification is locked:** its reviews and decisions, never the specification, which can still be revised.',
                '- **A Conductor Report is published:** the report, and its page for you.',
                '- **A question and its answer, or a steer, is recorded:** `oc.sh ask` and `oc.sh steer` freeze their own record once it is complete.',
              ]},
              {title: 'The sweep', lines: [
                'It reads a program\'s own records and lists what they show finished, with whatever holds each page back. It only reports, unless it is told to apply, as the daily archive\'s own run tells it: {{ab-workflowy/ab-y-finished|Finished, or still live}}.',
              ]},
              {title: 'Programs from before the frozen state', lines: [
                'A backfill freezes their finished records, in one pass. A running program\'s Conductor is asked first, page by page, and nothing is guessed for a Conductor that cannot be reached.',
              ]},
              {title: 'Your own hand', lines: [
                'Type `#frozen` at the end of a page\'s name, or delete it. The daemon notices at its next cache refresh: a typed tag is taken as a freeze, a deleted one as an unfreeze, and both are recorded.',
              ]},
            ],
            fields: [
              ['The order', 'First the title or status changes, then the freeze. Tidying moves come before the freeze: a frozen page refuses moves inside it.'],
              ['A wrong freeze', 'Costs one refused write and an unfreeze. The page never left Workflowy.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §7; CONSOLIDATION [ap:VL689Q] §3, *The freeze*. Code: `freeze_record` in `scripts/oc_steer.py`; `freeze_qa` in `scripts/oc_ask.py`; `scripts/oc_freeze_sweep.py`.'],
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
            ['`oc.sh frozen "[ap:PROG]" [--all] [--json]`', 'A summary: ripe and waiting counts for the program\'s frozen roots, any root needing attention, the top 20 ripe roots with the complete work days each has waited (`--all` for every frozen root), its pins, its release, and the journal lines counted and left out.'],
            ['`oc.sh freeze_sweep "[ap:PROG]" [--apply]`', 'A listing: what the records show finished, and what holds each page. `--apply` freezes the pages nothing holds.'],
            ['`oc.sh release "[ap:PROG]" --by Dan --reason-file F [--revoke]`', 'Records your word for a program that is not running: {{ab-workflowy/ab-y-release|A release, a seal, or waiting}}.'],
            ['The daemon\'s verbs, for agents', '`node.freeze`, `node.unfreeze`, `node.pin`, `node.unpin`, `node.freeze.reaffirm`, `node.freeze.release` and `node.freeze.release_revoked` change a mark or the record. `node.freeze.status` and `node.activity` only read. `node.freeze.verify` reads, and records a page it finds changed as contested.'],
          ]},
          {group: 'The wait', sub: 'work days, a release, a seal', cat: 'ab-archive'},
          {
            id: 'ab-y-window', cat: 'ab-archive', name: 'Work days, and the two-day wait', toc: 'Work days',
            in: 'A frozen page waits until its program has really worked on two more days. Idle time does not count, so a holiday moves nothing.',
            lives: 'The daemon keeps a journal of every agent write, accepted or refused. A [[work day]] of a program is a calendar day, New York time, with at least one write of real work. A frozen page has waited once two complete work days lie after the day it was frozen. Today never counts as complete.',
            back: '**Counted at each plan**, from the journal, by the script. Nobody keeps a list.',
            brief: [
              {title: 'What counts as work', lines: [
                'A job page created, a result written, a decision recorded: any accepted write in the program that is not on the list below.',
              ]},
              {title: 'What does not', lines: [
                '- A Conductor keeping its own records: its state, the Ledger, the card, its list of sessions, its reports and settings.',
                '- A question and its answer, or a steer.',
                '- A write to the program\'s root page itself.',
                '- Freezing, unfreezing, pinning and releasing, and the few writes a frozen page still allows.',
                '- The archive\'s own moves and deletes.',
              ]},
              {title: 'So an idle program never empties by itself', lines: [
                'No work days, no wait completed. Its frozen pages stay until it resumes and works, until you seal it, or until you release it.',
              ]},
              {title: 'If the journal has a gap', lines: [
                'Pages wait longer. A missing day never makes a page leave sooner.',
              ]},
            ],
            fields: [
              ['The numbers', 'Two work days, New York time: `window_work_days` and `day_zone` in `config/session-history.json`.'],
              ['See it for one program', '`oc.sh frozen "[ap:PROG]"` summarizes ripe and waiting counts, any root needing attention, and the top 20 ripe roots with the work days each has waited (`--all` for every frozen root), alongside the work days themselves.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §5. Code: `work_days`, `waited` and `program_facts` in `scripts/oc_freeze.py`.'],
            ],
          },
          {
            id: 'ab-y-release', cat: 'ab-yours', name: 'A release, a seal, or waiting', toc: 'Release, seal or wait', cmd: 'oc.sh release "[ap:PROG]" --by Dan --reason-file F',
            in: 'For a full program that is not running, you choose one of three. **Wait:** everything stays. **Release:** its frozen pages may leave. **Seal:** the whole program leaves. At the daily archive, a quick program is not cut: Release moves no pages there; Keep is what stops its automatic seal. A manual archive cut can still use a quick program\'s release.',
            lives: 'A [[release]] records your word for one program. Two calendar days later, each page frozen before it may be cut, if it is still frozen, unchanged, uncontested, unpinned and free of live work. A release moves nothing by itself: a cut still has to run.',
            back: '**You**, or the Manager on your standing word. Never a sweep, a timer or a Conductor.',
            brief: [
              {title: 'A release', lines: [
                'For a full program, choose **📤 Release** beside Seal in its **⋯** menu in Programs or Running, or select several and use **Actions ▾ → Release**: after a two-day grace, its already-frozen finished pages may leave when the daily archive runs; unfinished and pinned pages stay, and later work cancels the release. **Revoke release** undoes a Release recorded here while its record is kept; for a release made elsewhere, use `--revoke` on the command below.',
                '- It covers only what was frozen **before** it.',
                '- **Work ends it.** One write of real work in the program, and the program counts as running again: the two work days apply.',
                '- `--revoke` undoes it for whatever has not moved.',
                '- The rest of the program stays in Workflowy, and can resume.',
              ]},
              {title: 'A seal', lines: [
                'A starred program also has **✓ Keep** in its **⋯** menu in Programs and Running, or in the selection bar\'s **Actions ▾**; **Remove Keep** undoes that same card mark without removing its star. Keep puts an otherwise finished card in Needs you and prevents the daily archive from automatically sealing a done quick program; it does not pin Workflowy pages or block your manual Seal or Release.',
                'Your word that the program is over. Its conversations are copied into History at once, and trimmed a week later ({{ab-sessions/ab-s-trim|Trimming}}), whatever the daily archive does. Its Workflowy record leaves whole at the next archive run: the daily one, or one run by hand on your word. So a timer that is off does not make a seal harmless.',
                'And a seal is not a to-do list. It archives the record; it does not do what the program\'s card still asks of you under *Owed*.',
              ]},
              {title: 'A pause', lines: [
                'A program you will come back to: choose **⏸ Pause** in its **⋯** menu in Programs or Running, on the desktop or the phone. One press, no confirmation; **▶ Unpause**, first in the same **⋯**, lifts it the same way and starts nothing. While it is [[paused]] it is never sealed by age, never offered for seal and never archived with an old Manager Session; its row reads **⏸ paused · since …** and its card sits in the cards\' own **Paused** group. What it was waiting on you for stays on its card, and comes back to Needs you when you unpause.',
                '- **Release still works** on a paused full program, and **your own 🔒 Seal** still works and ends the pause. A paused quick program offers no Release: nothing of a quick program leaves before its seal. **✓ Seal and accept** is not offered while it is paused.',
                '- **It ends** when you unpause it, when you seal it, or when the program is picked back up: resumed, or working again (a socket created or a program session started). Never by age or silence.',
                '- **⏸ Pause is greyed out** while something in the program is working (*Working now: pause it once its work stops*), or once its record has left Workflowy; a sealed program has none (Unseal it first). The writer refuses in the same words.',
                '- From a terminal, on your word only: `oc.sh pause "[ap:PROG]" --by Dan` · `--undo` · `--status`.',
              ]},
              {title: 'Waiting', lines: [
                'Nothing happens and nothing is lost. The program stays as large as it is.',
              ]},
              {title: 'No release by the calendar', lines: [
                'A setting exists to release idle programs after a number of days, `idle_release_after_days`. It is off, and this build does not apply it even when it is set: the cut only prints that it is set. Idle time is not evidence.',
              ]},
            ],
            fields: [
              ['The grace', 'Two calendar days: `release_grace_days` in `config/session-history.json`.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §5.5; [ap:8Z49BK], *Archiving a live program*. Code: `release_state` in `scripts/oc_archive_cut.py`; `scripts/oc_freeze.py`.'],
            ],
          },
          {group: 'Stage 1 · The cut', cat: 'ab-archive'},
          {
            id: 'ab-y-cut', cat: 'ab-archive', name: 'The cut', cmd: 'oc.sh archive_cut "[ap:PROG]"',
            in: 'A program\'s frozen pages, once they have finished their wait, are moved whole into a new Dock beside it. The program does not move.',
            lives: 'A new [[earlier-record Dock]], `‹program› · earlier record, cut at -NNN`, is created next to the program\'s root, and each ripe frozen subtree is moved into it. A move keeps every handle.',
            back: '**By hand**, at a wave boundary. The daily run does the same, whenever its timer is on.',
            brief: [
              {title: 'What may move', lines: [
                'Only a **frozen** page: marked `#frozen`, or held frozen by the daemon, with no frozen page between it and the program root. It must have waited two complete work days after its freeze day (by default), or have a recorded release whose grace has passed with no work write since; the daemon must still verify it unchanged; it must hold no pinned page; and it must not overlap the page a live session was sent to write, in either direction: that page is not inside it, and it is not beneath that page. A session whose state cannot be told counts as live, and a page that merely sits beside a live worker\'s page is not held by it.',
                'A page is frozen because it is finished. The **freeze sweep** (`oc.sh freeze_sweep`) is what freezes finished pages from the program\'s own records: the cut never decides that something is finished.',
              ]},
              {title: 'What it never reads', lines: [
                'No keep list, no list of open work, no state note, no title. Only the mark, the daemon\'s register and journal, the pins, a release, and who is live.',
              ]},
              {title: 'Which way it goes', lines: [
                '**The frozen material moves out. The live program stays in place,** under the same root, the same handle and the same registry.',
                'Carrying live work forward into the current Manager Session is a different command, for old Manager Sessions: {{ab-workflowy/ab-y-carry|Old Manager Sessions}}.',
              ]},
              {title: 'Checked again at the last moment', lines: [
                'Just before each move, the script asks the daemon\'s freeze facts again. A page no longer frozen, contested, changed, pinned, or with a live session\'s page inside it or above it, stays where it is.',
              ]},
              {title: 'Only a running full program', lines: [
                'A [[quick program]] is never cut. When it is done, it is archived whole: {{ab-workflowy/ab-y-sealed|A sealed program, whole}}.',
              ]},
            ],
            fields: [
              ['Nothing has left yet', 'After the cut everything is still in Workflowy, and still readable. The moved pages stay frozen, so writes to them are refused as before. The cut only moves pages within Workflowy: the export and the delete are later stages.'],
              ['By hand', '`oc.sh archive_cut "[ap:PROG]"` previews: it prints what would move, what stays, and why. `--apply` moves.'],
              ['A preview is not a write-free read', 'It moves nothing and writes no page. But to plan, it asks the daemon to check that every frozen page it considers is still exactly as it was frozen, and a page found changed is marked [[contested]] then and there. The mark is true, and it stays until the page is unfrozen or its freeze reaffirmed.'],
              ['Reads that write nothing', '`oc.sh frozen` and `oc.sh freeze_sweep` without `--apply`. And `oc.sh archive_cut "[ap:PROG]" --snapshot FILE`, which plans from a saved copy without the daemon: with no register and no journal in a file, it shows nothing as ripe.'],
              ['Where it is written', 'Archiving a live program [ap:6DVSJP]; MANAGING PROGRAMS FROM HERE [ap:8Z49BK], *Archiving a live program*. Code: `ripeness`, `plan_cut` and `apply_cut` in `scripts/oc_archive_cut.py`.'],
            ],
          },
          {
            id: 'ab-y-finished', cat: 'ab-archive', name: 'Finished, or still live: how it is told', toc: 'Finished, or still live',
            in: 'By a freeze, never by the cut. A page is finished once it is frozen. The cut then moves it only after its two work days, and only if nothing has tried to write it.',
            lives: 'The act that accepts a piece of work **freezes it**: an accepted [[FINAL]] freezes the scope it closes, and a recorded steer or question and answer freezes itself. The **freeze sweep** freezes what the program\'s own records already show finished, from [[close evidence]], and a page left untouched in the program\'s Working notes for five work days. A wrong freeze costs one refused write and an unfreeze; the page never left.',
            back: '**At each act**, by the script that records it; **the sweep** before each daily plan: the timer\'s run applies it, and a run typed by hand only lists unless `--sweep-apply` is given.',
            brief: [
              {title: 'What the sweep freezes', lines: [
                '- A piece whose own closing record is an accepted [[FINAL]]: the scope it closes. A closing record still marked as a draft counts only with the decision that accepted it, at the same revision. A title alone never counts.',
                '- Steer and closed records, finished Navigator accounts and Conductor Reports, one work day old.',
                '- A worker\'s page whose newest real marker heading (`## Result`, `## PARTIAL` or `## Continuation`) is a Result, untouched for two work days. A heading inside a quoted or fenced example does not count. The title is never read for state.',
                '- A completed decision, a settled verdict or a completed handoff, wherever it is filed, untouched for two work days. Not one whose own record says it is a draft or partial, and not a verdict still pending.',
                '- Any other page directly in the program\'s Working notes, whatever its title, once five complete work days have passed since anything under it was written. Never the Working notes folder itself, and never a page deeper down by this rule.',
              ]},
              {title: 'What it never freezes', lines: [
                '- **Control records:** the state record, the settings, the Ledger, the registry and every part of its sessions archive, the card.',
                '- **A pinned page**, or anything that holds one.',
                '- **A live worker\'s page**, anything that encloses it, and everything beneath it. A session whose state cannot be told counts as live. A page beside it is not held.',
                '- **Anything in a program with no work day** since the page was last written.',
              ]},
              {title: 'When the facts cannot be read', lines: [
                'The cut does not guess. A program whose freeze register, journal or live sessions cannot be read is held whole, and the Manager is told why: {{ab-messages/ab-m-archive|The archive\'s notice}}.',
              ]},
            ],
            fields: [
              ['Whole subtrees', 'A frozen page leaves with everything beneath it, and never without its frozen root.'],
              ['No model is asked', 'The same records give the same freezes, and the same freeze facts the same plan.'],
              ['By hand', '`oc.sh freeze_sweep "[ap:PROG]"` prints summary counts, the top 25 actionable candidates, blocking holds (pin, live socket, facts unreadable) and live sessions, and changes nothing (`--all` lists every match, including already frozen and window holds). `--apply` freezes the matches nothing holds.'],
              ['Its list can fall short', 'The sweep reads records as best it can, and it errs toward not freezing, so a missed page simply stays. It can miss a result written in an unusual shape, a finished decision whose title still carries a status word such as HELD, and an acceptance worded unusually. A record inside an accepted piece, or inside a closed audit Dock directly under the program\'s root, is not listed by itself: it freezes with that piece or Dock, and waits with it when something holds it. Deeper down an audit Dock never closes whole: each settled verdict in it is taken on its own.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §7; [ap:8Z49BK], *Archiving a live program*. Code: `close_evidence`, `matches`, `gate` and `sweep` in `scripts/oc_freeze_sweep.py`; `socket_overlap` in `scripts/oc_freeze.py`; `ripeness` in `scripts/oc_archive_cut.py`.'],
            ],
          },
          {group: 'Stage 2 · The export', cat: 'ab-archive'},
          {
            id: 'ab-y-export', cat: 'ab-archive', name: 'The export',
            in: 'The earlier-record Dock is written to one new file on E:, and the file is checked.',
            lives: 'The Workflowy daemon writes the Dock, and everything under it, to a file in the Library\'s `workflowy\\` folder, and reports it verified, with its node count. A file is never overwritten: a repeat cut gets a dated name.',
            back: '**In the daily run**, for every pending cut at once, whenever its timer is on.',
            fields: [
              ['Still in Workflowy', 'After the export the pieces are in both places.'],
              ['If the check fails', 'An export that holds fewer nodes than the cut recorded is thrown away, and tried again at the next run. Nothing is deleted.'],
              ['Where it is written', '[ap:8Z49BK], *Archiving a live program*. Code: `export_pending` in `scripts/oc_archive_daily.py`; `archive_target` in `scripts/oc_archive_cut.py`.'],
            ],
          },
          {group: 'Stage 3 · The delete', cat: 'ab-archive'},
          {
            id: 'ab-y-delete', cat: 'ab-archive', name: 'The delete',
            in: 'Only now do the pieces leave Workflowy, and the document gets smaller.',
            lives: 'The Dock is deleted only when its export came back verified, with exactly the number of nodes that the cut recorded, and after the one cache refresh the daemon\'s `freeze.verify` answers *equal* for every frozen page in it. The delete names that verified file, so the daemon refuses it if anything changed.',
            back: '**In the daily run**, right after each verified export, whenever its timer is on.',
            fields: [
              ['What you can still do', 'Open any archived [[Anchor Point|handle]]: it reads from the file, under a ⚠️ ARCHIVED banner. Search and render with the archives included. You cannot edit it.'],
              ['No reference breaks', 'A move keeps every handle, and an archived handle still opens. So nothing that cites those pages goes dead.'],
              ['If a frozen page changed', 'A *changed* or unknown answer deletes nothing, and a daemon that does not know the check yet deletes nothing either.'],
              ['Where it is written', '[ap:6DVSJP], *Why*; 📦 ARCHIVING, the whole picture [ap:8AWIWO]. Code: `export_pending` in `scripts/oc_archive_daily.py`; `check_frozen` and `archive_delete` in `scripts/oc_freeze.py`.'],
            ],
          },
          {group: 'All three, once a day', cat: 'ab-clock'},
          {note: '**Is it on?** `oc.sh archive_schedule --status` says, and it changes nothing. `Archive: ✅ daily timer on, the newest due slot ran` means the run below happens every day. `⚠️ the archive timer is disabled: oc.sh archive_schedule --install` means the timer is off: nothing is frozen by the sweep, cut, exported or deleted by itself, and that warning, with the missed slot it reports, is expected for as long as the timer is off on purpose. A warning while the timer is on (a run that failed, a slot that did not run, a notice that reached no Manager) is a real fault, and the Manager looks into it. Switching it on is yours to authorize, and its checks come first: {{ab-workflowy/ab-y-on|The switch, and whether it is on}}.'},
          {code: [
            '# every day at 19:00 UTC, while the timer is on:     oc.sh archive_schedule --apply',
            '# which claims the day and runs:                     oc.sh archive_daily --apply --sweep-apply',
            '1 · sweep    every running full program: freezes what its records show finished and nothing holds',
            '2 · plan     which frozen pages have waited out their window, and why the others still wait',
            '3 · cut      each plan that is not held: its ripe frozen pages move into an earlier-record Dock',
            '4 · seal     each quick program that is done and has been quiet for two days',
            '5 · export   every pending cut and every sealed program, each to a new file',
            '6 · delete   each of them, only after its export is verified and its frozen pages verify unchanged',
            '7 · report   one line a program; a notice to the Manager if anything was held',
          ]},
          {
            id: 'ab-y-daily', cat: 'ab-clock', name: 'The daily archive', cmd: 'oc.sh archive_daily --apply',
            in: 'One run wraps the sweep, the cut, the export and the delete. It happens every day while the archive\'s timer is on, and not at all while it is off.',
            lives: 'When it runs, at 19:00 UTC: for each running full program, it plans and cuts when the plan is not held and at least 1 MiB has ripened, then applies the freeze sweep for the next day, even after a held or failed plan. Nothing frozen today can ripen today. It seals the quick programs that are done and quiet. Then it exports and deletes every pending cut and every sealed program, in one batch, checking each frozen page after its one cache refresh.',
            back: '**Every day**, by a system timer, while that timer is enabled. No Manager has to check in.',
            brief: [
              {title: 'When a program is cut', lines: [
                'Every freeze fact reads: the daemon\'s register, the journal of work days, `freeze.verify` and who is live. At least 1 MiB of frozen pages has ripened. Anything else is held, or listed with its frozen pages still waiting and why.',
              ]},
              {title: 'What it never does', lines: [
                'It never freezes anything unless `--sweep-apply` is given: `--apply` alone never does. The timer\'s run gives both, so a scheduled run freezes, and a run typed by hand with `--apply` alone does not. It never moves a program\'s root. And it never deletes a frozen page without a verified copy and the daemon\'s confirmation that the page is unchanged.',
              ]},
              {title: 'A cut made by hand', lines: [
                'It waits for the next daily run, or for `oc.sh archive_daily --export-only --apply`.',
              ]},
            ],
            fields: [
              ['Each line says', 'What moved or would, the frozen pages still waiting and why, and what the sweep froze or would freeze, with what held the rest.'],
              ['Without `--apply`', 'A preview: it moves, seals, exports and deletes nothing. It is not write-free: it checks every frozen page as the cut\'s preview does, so a changed page is marked contested, and it leaves a report of its own that `--status` then reads as the newest run.'],
              ['Not a status command', '`oc.sh archive_schedule` with no flag runs this same preview. The read-only one is `oc.sh archive_schedule --status`.'],
              ['Is it working?', '`oc.sh archive_schedule --status`: the timer, the last run, and what is being held.'],
              ['Its records', 'One report a run, and a ledger of every cut, export and delete, in the companion\'s state folder: `archive/daily/` and `archive/cuts.jsonl`.'],
              ['Where it is written', '[ap:8Z49BK], *Archiving a live program*; the Engine Room map [ap:K8FSEV], its 📦 ARCHIVING entry. Code: `scripts/oc_archive_daily.py` (`run_daily`, `systemd_status`, `format_receipt_body`); its timer is `scripts/systemd/oc-archive-daily.{timer,service}`.'],
            ],
          },
          {
            id: 'ab-y-on', cat: 'ab-yours', name: 'The switch, and whether it is on', toc: 'The switch', cmd: 'oc.sh archive_schedule --install',
            in: 'The daily archive runs only while its timer is on. Switching it on is your decision. One command does it, and it is run only after a set of checks.',
            lives: '`oc.sh archive_schedule --install` enables the timer and starts it in the same step. No form of it only installs. So that command **is** the switch, even where a status line offers it as a repair.',
            back: '**You** decide. The command is run on your word, or by the commissioning you have authorized, once the checks below have passed. No status hint turns it on, and no agent does on its own.',
            brief: [
              {title: 'What must be true first', lines: [
                '- The daemon runs the frozen state and keeps its journal, and every agent has been told what a refusal means.',
                '- The Git checkpoint is in place: where the nexus-data export is set up, nothing is deleted before what is leaving has been committed to that repository on this machine, and a commit that fails deletes nothing. It has no remote: history here, not a copy off this machine.',
                '- The numbers are the approved ones: two work days, a two-day grace, and no release by the calendar. A done quick program still seals itself after two quiet days.',
                '- One attended run: the sweep is applied, the cut\'s plan is read, then the cut, the export and the delete are applied, and what ran and what stayed held is written down.',
              ]},
              {title: 'What it does not wait for', lines: [
                'The older programs do not have to be brought up to the frozen state first, and nothing waits for that work to be certified. What is unclear in an old program simply stays in Workflowy. A release you have not given is not given, and no seal is assumed.',
              ]},
              {title: 'The sweep freezes in the daily run', lines: [
                'The timer\'s run adds `--sweep-apply`, so each day\'s sweep freezes what nothing holds. The question that kept it off is settled: a live worker\'s page now holds everything beneath it, as well as everything that encloses it.',
              ]},
              {title: 'While it is off', lines: [
                '`--status` prints `⚠️ the archive timer is disabled: oc.sh archive_schedule --install`, and adds that the last slot did not run. Both are expected. The command it names is not a repair: it is the switch.',
              ]},
              {title: 'While it is on', lines: [
                '`--status` opens with `Archive: ✅ daily timer on, the newest due slot ran`, then the next run and what is held. A warning there is then a real fault: a run that failed, a slot that did not run, or a notice that reached no Manager.',
              ]},
              {title: 'Switching it off again', lines: [
                '`sudo systemctl disable --now oc-archive-daily.timer`. The script has no command of its own for that.',
              ]},
            ],
            fields: [
              ['Is it on?', '`oc.sh archive_schedule --status`, or the `Archive:` line of `oc.sh managers`.'],
              ['Old lines under the status', 'Its *held since* lines are kept from the last scheduled run, however long ago that was. Lines about a missing keep list, or a state note that would not parse, are the old cut\'s. The cut no longer reads either: do not repair them.'],
              ['Where it is written', 'MasterSpec [ap:NMAS6N] §11; `docs/nexus-data.md` for the Git checkpoint. Code: `scripts/oc_archive_daily.py` (`systemd_status`) and `scripts/systemd/oc-archive-daily.{timer,service}`.'],
            ],
          },
          {
            id: 'ab-y-sealed', cat: 'ab-archive', name: 'A sealed program, whole', toc: 'A sealed program',
            in: 'Sealing a program is your word that it is over. At the next archive run its whole record is exported, verified, and taken out of Workflowy.',
            lives: 'No cut is needed: the whole root goes to one file. A done [[quick program]] seals itself once it has been quiet for two days; the daily run does that, so not while its timer is off. A [[full program]] waits for your seal.',
            back: '**You** seal. **The next archive run** exports and deletes: the daily one, or one run by hand while the timer is off.',
            brief: [
              {title: 'What holds a quick program back', lines: [
                'An explicit Keep mark. A pause you set (⏸). A follow-up still owed. One of its sessions still busy. Fewer than two quiet days.',
              ]},
              {title: 'Checked twice', lines: [
                'The export is compared with the program as it was read before, and again after the cache is refreshed. If anything changed in between, nothing is deleted, and the next run tries again.',
              ]},
            ],
            fields: [
              ['Then its conversations', 'A week after the seal they are trimmed: {{ab-sessions/ab-s-trim|Trimming}}.'],
              ['While the timer is off', '`oc.sh archive_daily --sealed-only --apply` archives the sealed programs by hand, on your word. It skips the cuts, but it also seals the done quick programs that have been quiet for two days.'],
              ['A seal is not a to-do list', 'It archives the record. It does not do what the program\'s card still asks of you: {{ab-workflowy/ab-y-release|A release, a seal, or waiting}}.'],
              ['Where it is written', '[ap:8AWIWO], *What you can do with archiving*; [ap:8Z49BK], *Archiving a live program*. Code: `archive_batch`, `self_seal`, `stage` and `commit_staged` in `scripts/oc_archive_sealed.py`; its `QUIET_SECONDS` owns the two days.'],
            ],
          },
          {mark: 'Not yet', note: '**An archived program cannot be resumed.** Its record is read-only, and bringing a program\'s record back into Workflowy under its original handles is designed, not built. Archived material can be copied back as new nodes with new handles: that lifts knowledge out, it does not carry a program on. So seal a program when it is truly over.'},
          {code: [
            '# oc.sh archive_schedule --status   (as read on 2026-11-26, with the timer off; shortened)',
            'Archive: ⚠️ the archive timer is disabled: oc.sh archive_schedule --install; the 2026-11-25 19:00 UTC slot did not run … · held 43.9 MiB in 8 programs …',
            '  ⚠️  the archive timer is disabled: oc.sh archive_schedule --install',
            '  held since 2026-11-24 · 1.4 MiB · [ap:RJWKG8] 🔁 PROGRAM · … · no keep list recorded (keep_writable absent or null)',
            '# the first two lines are expected while the timer is off; the command they name is the switch, not a repair',
            '# the last line is kept from the run of 2026-11-24, in the old cut\'s words: nothing to fix',
            '# with the timer on and its last slot run, the first line opens instead:   Archive: ✅ daily timer on, the newest due slot ran',
          ]},
          {group: 'Old Manager Sessions', cat: 'ab-archive'},
          {
            id: 'ab-y-carry', cat: 'ab-archive', name: 'Old Manager Sessions', cmd: 'oc.sh carry_forward --from … --to …',
            in: 'A block of old Manager Sessions is archived in one go. What is still live moves forward first, and the rest goes to one file.',
            lives: 'Live or uncertain work moves into the current session\'s Dock, handles unchanged. Everything else, finished programs included, is exported to one file, `manager-sessions-NNN-MMM.json`, verified twice, then deleted. A block holding a frozen page is deleted only after the daemon confirms that page is unchanged, naming its verified file.',
            back: '**The Manager**, by hand, when a block is ready. It is on no timer.',
            brief: [
              {title: 'The check: can this block go?', lines: [
                'Run it without `--apply`, on one old session Dock, or on one container that holds only old session Docks. It prints the whole plan and changes nothing in Workflowy: every program in the block on one of two lists, *moves forward* or *archived with the block*, each with its size and its reason.',
              ]},
              {title: 'What moves forward', lines: [
                '- A program that is not finished, or that it cannot judge.',
                '- A finished one that still owes you something besides its seal, has a Keep mark, owes a quick follow-up, or may have a live session.',
                '- Any page that Residue, the Manager\'s agenda, still points at, and anything you name with `--forward`.',
                '- The pages outside its own root that a program moving forward still writes.',
                '- The newest curation checkpoint.',
              ]},
              {title: 'What is archived', lines: [
                'Everything else in the block: the sessions\' own pages, and the finished programs that only await a seal. Those can still be sealed afterwards, never resumed.',
              ]},
              {title: 'What the plan rests on', lines: [
                'Records, read the same way every time: each program\'s card and status, its seal, Residue and the Board, Keep marks, a check for live sessions, and each program\'s own list of outside pages it still writes (`keep_writable`, in its state note). No model is asked, so the same records give the same plan.',
                'But it is only as good as those records. It is **not** the frozen state\'s proof: the cut reads no such note, and this command still does. A stale list moves the wrong pages forward, or leaves behind one the program still writes. And a page in the block that a program *outside* the block still writes is not seen at all, unless Residue points at it or you pass `--forward`. So read the plan before you apply it.',
              ]},
              {title: 'Why there is no range form', lines: [
                'A block is one Workflowy subtree: the command exports, verifies and deletes exactly one. A range of sessions becomes a block only once its Docks sit in one container, and `--apply` accepts only a dry run of that same block. A range check would be a second plan, one the real run never uses and could contradict. So: one Dock at a time, or the container.',
              ]},
            ],
            fields: [
              ['This is the one that carries forward', 'Here, and only here, the live work moves, and the finished work stays behind to be archived.'],
              ['Always a dry run first', 'Without `--apply` it prints the plan, writes nothing in Workflowy and contests nothing. `--apply` needs that dry run from the last 24 hours, and stops if anything it showed moving forward would now be archived.'],
              ['A frozen page inside', 'The block is deleted only after the daemon\'s `freeze.verify` answers equal for it, naming its verified file. A daemon that does not know that check deletes nothing: the file is kept, and the run stops with that reason.'],
              ['When it will not start', 'Never within an hour before 19:00 UTC or while the daily run works, nor during a Seal all. While the archive\'s timer is off its 19:00 slot never runs, so `--apply` answers *not now* from 18:00 UTC to midnight UTC, every day.'],
              ['Where it is written', 'The Engine Room map [ap:K8FSEV], its 📦 ARCHIVING entry; [ap:8AWIWO]. Code: `Planner`, `keep_targets` and `window_problem` in `scripts/oc_carry_forward.py`.'],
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
              ['`oc.sh archive_schedule --status`', 'The daily archive: its timer, its last run, what is held.', 'No'],
              ['`oc.sh archive_schedule --install`', 'Enables and starts the daily archive\'s timer.', 'Yes: it switches the daily archive on. Only on Dan\'s word, or in the commissioning he has authorized'],
              ['`oc.sh archive_daily` · `oc.sh archive_cut "[ap:PROG]"`', 'A preview of what the daily run, or one cut, would do.', 'It writes no page, but it is not write-free: a frozen page found changed is marked contested. `--apply` moves, exports and deletes; `archive_daily --sweep-apply` also freezes'],
              ['`oc.sh frozen "[ap:PROG]"` · `oc.sh freeze_sweep "[ap:PROG]"`', 'What is frozen and how long it has waited; what the records show finished, and what holds it.', 'No. `freeze_sweep --apply` freezes'],
              ['`oc.sh freeze` · `unfreeze` · `pin` · `unpin`', 'Set or clear the two marks, each with its reason (`--reason-file F`, or `--reason` for a short one).', 'Yes: the mark on the page, and the daemon\'s record of it'],
              ['`oc.sh release "[ap:PROG]" --by … --reason-file F`', 'Records your word that a stopped program\'s frozen pages may leave after the grace.', 'Yes: one line in the daemon\'s record. It moves nothing'],
              ['`oc.sh records_check "[ap:PROG]"`', 'Every record of a program that does not parse, with its exact repair.', 'No'],
              ['`oc.sh carry_forward --from … --to …`', 'The plan for archiving a block of old Manager Sessions.', 'No: a dry run without `--apply`, and it contests nothing'],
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
              ['Trimming\'s 7 days and its switch; the sweep\'s 24 hours', '`config/session-history.json`.'],
              ['History\'s copy turning stale at 45 minutes', '`CAPTURE_STALE_MINUTES` in `scripts/oc_history.py`.'],
              ['A done quick program\'s two quiet days', '`QUIET_SECONDS` in `scripts/oc_archive_sealed.py`.'],
              ['The smallest cut worth making, 1 MiB', '`--min-mib` in `scripts/oc_archive_daily.py`.'],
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
            ['`scripts/claude_headless/delete_guard.py` · `delete_guard_shell.py` · `delete_guard_review.py`', 'The delete guard: the rules, the shell reader, the reviewer. `plugins/delete-guard.ts` is its OpenCode side; `scripts/oc_delete_guard.py` is `oc.sh delete_guard`.'],
            ['`scripts/oc_history.py` · `config/session-history.json`', 'History: `capture` (the 15-minute copy), `sweep` (the daily run), `trim_plan`, `write_originals` and `prune` (trimming), `export_archive` (the monthly image).'],
            ['`scripts/oc_uncaptured.py` · `scripts/oc_usage_db.py`', 'What History lacks; the usage database, its timers and its own copy.'],
            ['`scripts/oc_archive_daily.py`', 'The daily archive: `run_daily`, `format_receipt_body`, `systemd_status`, `write_daily_report` and `prune_daily_reports`; its timer (`scripts/systemd/oc-archive-daily.{timer,service}`) and its Mail receipt.'],
            ['`scripts/oc_archive_cut.py` · `scripts/oc_archive_sealed.py`', 'The cut: `ripeness`, `plan_cut`, `apply_cut`, `read_move_evidence`, `archive_target`. Sealed programs, whole: `archive_batch`, `self_seal`, `stage`, `commit_staged`.'],
            ['`scripts/oc_freeze.py` · `scripts/oc_freeze_sweep.py`', 'The frozen state: its commands, the work-day reader (`work_days`, `program_facts`), who is live and where they write (`live_sessions`, `live_sockets`, `socket_overlap`), the checked delete (`archive_delete`); the sweep\'s rules and gates (`close_evidence`, `matches`, `gate`).'],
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
        {term: 'Session Dock', text: 'A Manager Session\'s own place in Workflowy, `Manager-Session-NNN`. Everything that Manager conversation makes lands there: sockets, fork Results, forklift reports, Q&As.'},
        {term: 'Socket', text: 'The Anchor Point made for one run of one worker. Its note is the worker\'s prompt, and the worker writes its `## Result` into the same note.'},
        {term: '`## Result`', also: ['Result', '## PARTIAL', 'PARTIAL'], text: 'The heading under which a worker writes its finished answer into its socket. `## PARTIAL` is the same for interrupted work: what landed, and what remains.'},
        {term: '🍴 Result', text: 'The Anchor Point a fork call creates in the session Dock, for the fork to write its result into. Renamed `🚜 Forklift · …` once the fork has launched a program.'},
        {term: '🚜 Forklift report', also: ['Forklift report'], text: 'A fork\'s result Anchor Point once the fork has launched a program (`oc.sh seat report` renames its `🍴 Result`), or from the start when the call carried the forklift hint. The fork fills it with what it started (the program\'s root, job and ids), or why it started nothing. It reports the starting of a program; it is not the program\'s result.'},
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
        {term: 'Answer checker', text: 'In `oc.sh ask --check-answer`: a small sealed model (Claude Haiku 5.5 at xhigh by default) that looks every five minutes, when a question may have landed in a running turn or other work has come in since, and says whether the agent has finished its answer. If it has, exactly those messages are the answer.'},
        {term: 'Trimmed', also: ['trimming'], text: 'An old conversation is trimmed: archived to History, and its live copy removed. It can still be read, but not asked or sent a follow-up.'},
      ]},
      {title: 'Jobs and programs', terms: [
        {term: 'Job', text: 'Work you hand to an agent: you ask it to do something, not to tell you about something. Nearly always a [[fork]] takes it, whatever you call it; otherwise it is a worker the Manager writes a prompt for (a quick worker), or a program (a quick program or a full program), which a fork usually starts.'},
        {term: 'Quick worker', text: 'A fresh agent started on a socket the Manager writes. One agent, one result. Not a program.'},
        {term: 'Fork', also: ['fork worker', 'fork it', 'engage', 'Universal Engage tool', 'Universal Program tool'], text: 'A copy of the Manager\'s conversation, started as a worker by one call, whatever you call it: "engage …", "fork it", "forklift …", "fork boom", the Universal Engage tool or the Universal Program tool. It knows everything the Manager knew, and does the job asked just before the call, deciding as it goes: it answers it itself, asks or tells the programs the topic belongs to, follows up with a program you named, makes an [[offer]] to one it chose, or launches quick programs (a full program only on your words). Its report\'s [[Programs block]] names each program it touched. Not a program itself.'},
        {term: 'Forklift', text: 'Your word for a fork that launched a program, or one you asked to launch one (the call\'s `--forklift` hint). Any fork may launch; the hint only says you asked for a program.'},
        {term: 'Offer', text: 'A fork\'s request to a program it chose, which you did not name, to take your request as its follow-up: an `oc.sh ask` to its Conductor beginning `Offer from fork`. TAKE: the fork writes the follow-up and steers it. DECLINE, with a reason, or no answer: the fork still owns your request, and starts a new quick program, tries another program, or brings it back to the Manager.'},
        {term: 'Programs block', also: ['Programs:'], text: 'The lines near the top of a fork\'s report naming every program it engaged, resumed, created or was declined by, or `none`. The Manager adds each to its table of program phrases at once; `oc.sh seat report` refuses a report without it.'},
        {term: 'oc.sh engage', also: ['engagement card'], text: 'One look at each program before a fork engages it: its state, Conductor, workers, card, questions asked, company-facing, and every move open now with its exact command. Seconds; it sends and writes nothing.'},
        {term: 'Subagent', also: ['manager-quick'], text: 'A worker run as a child of the Manager\'s own conversation, through the Manager\'s own subagent tool (`Agent`, on Claude Code). `manager-quick` is the one the Manager uses, and only when you ask for a subagent.'},
        {term: 'Program', text: 'Work owned by a Conductor, with a root of its own in Workflowy that holds its records. It outlives any one conversation and is listed among the programs.'},
        {term: 'Quick program', text: 'The simplest program: one bounded job, a Conductor, and one worker at a time.'},
        {term: 'Full program', text: 'A program run by the whole procedure, with whichever pieces the work needs: several workers side by side, units grouped in waves, a specification, independent audits, a Navigator. It can also be small: a promoted quick program is usually one worker and one report.'},
        {term: 'Conductor', text: 'The agent that owns a program: it starts the workers, reads their results and decides what happens next. Its successive conversations are numbered -001, -002 and so on.'},
        {term: 'Conductor fork', also: ['Conductor forks'], text: 'A Conductor\'s fork of itself, started at a return of its program: it reads what came back, rules, writes the next job and ends with a short account to its Conductor. It is the Conductor at work for that one return: not a second Conductor, and not the Manager\'s [[fork]].'},
        {term: 'Program root', also: ['root'], text: 'The program\'s home in Workflowy. Its note holds the registry and the program\'s settings; its results sit beneath it.'},
        {term: 'Registry', text: 'The list of a program\'s Conductor sessions, kept in the root\'s note: one row per session, with its number, id and state.'},
        {term: 'ConductorState', text: 'A full program\'s state record, kept by its Conductor: what is in flight, the last decision, the next step.'},
        {term: '`quick_state`', also: ['quick_state'], text: 'A quick program\'s state record, in its root\'s note: running, done or halted; its workers; the newest Result; and, when halted, the one question for you.'},
        {term: 'Policy', also: ['StageConfiguration'], text: 'A program\'s settings, in its root\'s note. A quick program\'s holds its profile (`quick`), its job, route, Project Maps and worker agent; it has no cap on how many workers it may start in turn. Its formal name is StageConfiguration. The allocator reads a program\'s cast here, with its Brief, and never binds a seat the program rules out.'},
        {term: '📇 Card', also: ['Card'], text: 'A program\'s summary for you, shown in the App: its Purpose, its Conductor\'s rough Progress, its Result, and what is Owed — typed items with owners, each written and closed, so only open items that carry Dan count in Needs you. Its Reports section and the 📑 icon in Running, Recently finished and Programs list up to ten newest reports with full wrapping names and creation times labelled ET (or unavailable): hover or tap, open a name in a new browser tab, choose View for its record, or tap an identifier to copy it; a missing address stays visible.'},
        {term: 'SkyView', text: 'A program\'s page on what you want from it: what you are trying to get, how you will use the result, and at what scale.'},
        {term: 'Brief', also: ['Briefs', 'current Briefs'], text: 'A program\'s written assignment for its Conductor. Each Conductor\'s row in the registry lists the Briefs it works from; the current Briefs are the current Conductor\'s.'},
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
        {term: 'Gatherer', text: 'An agent chosen from the `boom_gatherers` seat ladder on [ap:UM3CSW] (skipping walled families up front; overridable with `--research-agent`) that works before the answer is written, and never answers itself. For the standing account it runs only when a program is too big to read whole (over 300K tokens), and selects the evidence. For a question, in tool mode, it always runs, first: it brings what lies outside the program\'s records (code, session histories, answers from the program\'s agents), and selects from the records too when they are over the size. Either way it is handed the whole packet as a file, with the frame, the references block and the packet\'s table of contents inline in its first message, and it hands back a list (its manifest) that Python renders.'},
        {term: 'Answering agent', text: 'In tool mode, the agent that answers: a fresh seat chosen from the `boom_answerers` seat ladder on [ap:UM3CSW] (Claude Opus 5.5 at xhigh by default) for every question. It starts holding the frame, the references block, an index of the program\'s sessions, the program\'s records (whole, or the gatherer\'s selection from them) and the gatherer\'s hand-off; it may look further and ask the program\'s agents, and only reads. It writes its answer to `answer.md` (and optional `unchecked.md`).'},
        {term: 'Packet', also: ['deterministic packet', 'packet file'], text: 'The one text file the boom builds from a program at every build, the same for both modes: the program\'s own records only (its tree, its earlier-record Docks and the records it owns by name), each as a block under a heading, in order: the frame, the history, the current overlays, the newest messages. What a record merely references is never rendered into it.'},
        {term: 'Frame', also: ['always-read frame'], text: 'What every reader of a boom gets first, inline in its prompt and never only in a file: the 📇 Card whole, the SkyView, every current Brief and, for a quick program, its original assignment. It is the same text for the standing account\'s writer, either gatherer and the answering agent.'},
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
        {term: 'Boom cache', text: 'Where the boom keeps its accounts, on disk. What an answer was built from is swept seven days after its last use; a program\'s newest standing account is always kept, and every question with its answer is kept for good (`oc.sh view --asked`, `--answer`).'},
        {term: 'Markdown modal', also: ['BOOM tab'], text: 'The panel docked in Workflowy that renders Markdown. The named-program boom pushes a program\'s human accounts into its BOOM tab.'},
      ]},
      {title: 'Messages and waking', terms: [
        {term: 'Steer', text: 'A one-way message into an agent\'s conversation (`oc.sh steer`). It gets a delivery confirmation, never an answer.'},
        {term: 'Label', text: 'The opening words of a steer or a question, saying who really sent it. `Dan rules: …` appears only when a Manager (or its fork) relays your ruling.'},
        {term: 'Delivery confirmation', text: 'The status line a steer prints once the message has reached the agent\'s conversation (✅), or is held for its next step (✅ pending, ⏳ queued). It carries no answer.'},
        {term: 'Doorbell', text: 'Whatever wakes the Manager when work it started stops: a background wait, a fork call, a subagent\'s completion notice. Its text is what that call printed.'},
        {term: 'Wait', text: '`oc.sh seat wait ‹id›`: a background command that ends when a session stops, and prints the end of that session\'s final message.'},
        {term: 'ROUTE', text: 'The line at the top of a fork\'s report, just after its handle: what it did about programs already running on the same ground. PROCEED, PROCEED+NOTE, STEERED (it passed the request to the program that owns the subject), WAITING, or ASK DAN.'},
        {term: 'Receipt', text: 'A word the scripts use for several things, none of them an answer: a fork\'s result Anchor Point; the id of a sent message, which `--wait-on` takes to re-attach; the record of a test run. This Help says *report* and *delivery confirmation* instead.'},
      ]},
      {title: 'The allocator: the reading', terms: [
        {term: 'Subscription', also: ['subscriptions', 'family', 'families', 'subscription family'], text: 'One plan with all its logins, as the allocator counts it: Claude (three Max logins), ChatGPT (two), Grok, Kimi, GLM on z.ai, Ollama and Open Design; and Go and Command Code, which have no meter and are banded from estimates. The code calls it a family: `allocator_providers.meter_families()` names them by meter and `call_families()` by a call\'s route, from `config/allocator-providers.json`.'},
        {term: 'Login', also: ['logins'], text: 'One account on one plan: `personal`, `work` and `third` for Claude; `personal` and `work` for ChatGPT; `main` for a plan with one account. Each has its own meter.'},
        {term: 'Window', also: ['windows', 'window kind', 'five-hour window', 'weekly window', 'monthly window'], text: 'One limit of a login\'s meter, with its own reset: `5h`, `weekly`, `monthly` (Kimi also reports `monthly:code`). Each window is read on its own; the windows of one kind are added across logins.'},
        {term: 'Point', also: ['points'], text: 'One percent of one login\'s window. Claude\'s three logins make 300 points a week; Kimi\'s one login, 100 a month. Lines and burns are in points an hour.'},
        {term: 'Line', also: ['pace line', 'steady pace', 'line less buffer'], text: 'The steady pace that would land a login at 95% exactly at its reset: `max(95 − used, 0) ÷ hours left`, in points an hour (`login_line` in `oc_posture.py`). A window\'s line is the sum over its logins. Not the same as an allocator line (a message) or lines N (a ceiling).'},
        {term: 'Refilled', text: 'A weekly or monthly login within 3 hours of its reset, counted as already refilled: its line is `95 ÷ (hours left + period)` (`REFILL_WITHIN_H = 3.0`).'},
        {term: 'Burn', also: ['burns', 'six-hour burn', 'one-hour burn'], text: 'The points an hour a meter really moved over the last six hours (or the last one), never across a reset: `burn_h6` and `burn_h1`, from `_burns` and `_segments` in `usage_db_quota.py`.'},
        {term: 'Ratio', also: ['ratios'], text: 'Six-hour burn ÷ line, each summed over a window\'s logins; for Claude, the programs\' burn ÷ the line less your lane. `ratio` in `oc_posture.py`. The one-hour ratio, `ratio_h1`, is printed and never sets a band.'},
        {term: 'Band', also: ['bands', 'cold', 'on line', 'hot'], text: 'One word per window and per subscription: cold (ratio under 0.7), on line (0.7 to 1.3), hot (over 1.3), or wall. `_band`, `COLD_BELOW`, `HOT_OVER` in `oc_posture.py`.'},
        {term: 'Wall', text: 'Every login of a window at 92% or more (95 − 3), or at its limit (`WALL_MARGIN = 3.0`). The allocator then closes that subscription to programs.'},
        {term: 'Decided by', also: ['primary window'], text: 'The window whose band is the subscription\'s: the worst, a tie going to the primary window (weekly for Claude, ChatGPT, Grok, GLM and Open Design; monthly for Kimi, Ollama, Go and Command Code). `decided_by`, `allocator_providers.primary_windows()` (`config/allocator-providers.json`).'},
        {term: 'Your lane', also: ['lane', 'buffer', 'Claude buffer'], text: 'Your own Claude use (your Managers, their forks and their jobs, the allocator\'s own wakes included), which the allocator does not govern: 10 points a day (0.4167 an hour) come off Claude\'s line for it, and only the programs\' share of the burn is set against the rest. `BUFFER_POINTS_A_DAY = 10.0`, a constant in `oc_posture.py`.'},
        {term: 'Programs\' share', also: ['programs\' burn'], text: 'Of all Claude API dollars in the last six hours, the part spent by programs. Claude\'s burn × that share is the programs\' burn. `claude_program_share_h6`, `programs_burn_h6`.'},
        {term: 'Peak hours', also: ['peak'], text: 'Hours a provider counts every call double: z.ai weekdays 06:00–10:00 UTC (GLM reads one band hotter); Go weekdays 01:00–04:00 and 06:00–10:00 UTC (on its estimated band; and the allocator names no DeepSeek seat then). `allocator_providers.peak_families()` (`config/allocator-providers.json`); `PEAK_CLOCKS` in `usage_db_prices.py`.'},
        {term: 'Stale meter', also: ['stale', 'stale meters'], text: 'A meter whose reading is over 15 minutes old, or not ok: flagged, and still banded, by the code; unknown, never room, to the allocator. `STALE_AFTER`, `stale`.'},
        {term: 'Meter wake', text: 'A reader renewing a stale meter by itself: one tiny Grok call for Grok, a fresh billing read for Open Design, a call load for the Go and Command Code ledger; by hand, `oc.sh usage --wake ‹provider›`.'},
        {term: 'Ledger estimate', text: 'For Go and Command Code, which have no meter: a window\'s percent worked out from our own calls at list prices, model by model against each model\'s allowance. Stored every 5 minutes and banded by the reading, labelled *estimated* (`_share_used` in `oc_usage_ledger.py`).'},
        {term: 'Role group', also: ['role groups', 'landed'], text: 'Who in a program spent it: conductor, authors, auditors, doing, other. A group is *landed* when its last call is over 15 minutes old. `role_group`, `GROUPS`, `LANDED_AFTER`.'},
        {term: 'Login proposal', also: ['proposal'], text: 'The reading\'s suggestion of which login should take new work: stay, or switch, at 95% or early to rescue room about to expire (a rescue prints as a switch). A sort with no memory: `propose_logins`.'},
        {term: 'Banked reset', also: ['banked resets'], text: 'A saved reset on a Claude login, which you may spend with a click. Never counted as room by the allocator; only `oc.sh usage` shows them.'},
      ]},
      {title: 'The allocator: deciding and telling', terms: [
        {term: 'Allocator', also: ['Allocator-NNN', 'Allocator-001', 'Allocator-002', 'allocator agent'], text: 'One Claude Code session on Opus 5.5 at max that decides, alone on the job, numbered as each hands over to the next. Its page is in the 🎛️ ALLOCATOR Dock; `oc_allocator_agent.py` keeps who covers; its usage row is `MGR_TOOL.allocator`.'},
        {term: 'Wake', also: ['wakes'], text: 'One pass of the allocator, about every 50 minutes: read, judge, decide, act, record, set the next timer. Each leaves a `⏱️ HH:MM UTC` record under its page.'},
        {term: 'Covering', also: ['starting', 'overdue', 'stopped'], text: 'Whether an allocator is on duty, from `oc.sh allocator_agent status`: covering, starting, overdue or stopped (exit 0, 3, 4, 5).'},
        {term: 'Posture', also: ['postures'], text: 'A program\'s standing orders from the allocator: `run` or `pause`, its lines, its closed subscriptions, its default seats, its next Conductor. Also the name of the reading, `oc.sh posture` (schema `oc-posture/1`).'},
        {term: 'Status page', also: ['allocator queue', 'allocator-queue'], text: 'Your overlay on the programs the allocator governs: in order, each with class, care, a hold and its release, a note or `unlined`, and any planned spikes. 🎛️ ALLOCATOR QUEUE [ap:153CP4], YAML schema `allocator-queue/2`, read by `parse_queue`, written by `oc.sh allocator_queue`. A running program with no entry is governed at defaults.'},
        {term: 'Class', also: ['critical', 'important', 'background'], text: 'How much a program matters: critical (never paused on a forecast), important (the default), background (only room that would go unused). `ordinary` reads as important.'},
        {term: 'Care', also: ['strict', 'careful', 'flexible'], text: 'How far down a ladder a program\'s seats may go, from strict (the cast as written) to open (last resorts too); the default is flexible. It decides whether a hot subscription costs a program a cheaper seat or a worker.'},
        {term: 'Hold', text: 'Your hold on one program, with why and what releases it (`release:`; `held_at` dates it): the allocator never starts or resumes it and sends it no line, and lifts it once its release is met.'},
        {term: 'Hold release', also: ['release:', 'released hold', 'released holds'], text: 'What ends a hold: `resume` (the default: a real resume later than `held_at`), `dan`, `sealed [ap:X]` or `at ‹UTC time›`. `hold_release` in `oc_posture.py`; a met one stands in `released_holds` with its `lift` command. Not the archive\'s release.'},
        {term: 'Unlined', also: ['unlined: true'], text: 'A status-page entry for a program that runs on your terms: the allocator does not govern it and sends it no line. Neither a hold nor a release, so nothing lifts it.'},
        {term: 'Governed at defaults', also: ['governance'], text: 'A running program with no status-page entry, governed as `important, flexible` and ranked below every listed entry: `governance` in `oc.sh posture`. Running means a call in the last 15 minutes or a busy session.'},
        {term: 'Done, dormant', also: ['dormant'], text: 'A program whose card says done and that shows no sign of running: not governed and not drift; its entry goes at seal.'},
        {term: 'Planned spike', also: ['spike', 'spikes'], text: 'Heavy use you plan: from when it is written until a named program spends (from `from` − 2 h on) or `release_by` passes, each covered line is multiplied by `pace`. `spikes:` on the status page; `spike_state`, `spike_factor`.'},
        {term: 'Runaway spike', also: ['runaway'], text: 'A login burning far faster than its work explains: one-hour burn over 3 × the six-hour burn, and at least 3 points an hour, on a fresh meter. `runaways` in `oc.sh posture` names the programs drawing it; the allocator pauses the one drawing it at once, never a critical one.'},
        {term: 'Drift', text: 'Where the status page and the machines disagree: a full program running but not listed, a listed one quiet for 24 hours with no hold (not one waiting on you, done or unlined), a held one running, a hold whose reason looks met. `drift[]` in `oc.sh posture`.'},
        {term: 'Seat ladder', also: ['seat ladders', 'ladder', 'ladders', 'rung', 'rungs', 'preferred', 'acceptable', 'last resort'], text: 'For one kind of role, the seats you allow in three rungs: preferred, acceptable, last resort; a seat on no rung never runs there. 🪜 SEAT LADDERS [ap:UM3CSW], schema `seat-ladders/1`; its `roles:` say which role uses which ladder.'},
        {term: 'Allocator line', also: ['🎛️ ALLOCATOR line'], text: 'The allocator\'s one-line message to a Conductor, `🎛️ ALLOCATOR · run|pause · …`, then advice: binding, default, advice. Sent with `oc.sh steer --allocator`; obeyed by the rules of the Allocator lines page [ap:1Z061L].'},
        {term: 'Lines N', also: ['lines', 'primary worker', 'primary workers'], text: 'In a line, a ceiling on the program\'s running primary workers: the roles your ladders map to implementers. Never a target.'},
        {term: 'Closed', also: ['closed:', 'closed subscriptions'], text: 'In a line, the subscriptions on which no new seat starts. Each line\'s list replaces the last; `closed: none` opens them all.'},
        {term: 'Default seats', also: ['seats:'], text: 'In a line, the seat for a role from its next start: swappable for another on the same ladder, the same class or cheaper.'},
        {term: 'Advice', text: 'One or two priced sentences after a line, then three fixed sentences. Best effort: a program\'s Brief and its settings win.'},
        {term: 'Default steps', also: ['default step'], text: 'The allocator\'s rule for each band: at a wall, close the subscription; hot, a cheaper seat, then one worker fewer, then a pause; cold with room to spare, step up. Its job page §P4; it may depart from them with a stated reason.'},
        {term: 'Dwell', text: 'At most one change to a program in 3 hours, unless a wall, a measured runaway, a reset or your word forces it.'},
        {term: 'Start ramp', text: 'A program\'s first 3 hours after a start or a restart: never stepped up, checked at every wake.'},
        {term: 'Never lines', also: ['never-lines'], text: 'What the allocator never does, checked before anything is sent: never stop, launch, halt or seal a program; never a seat off your ladders or against your rules; no DeepSeek in its peak hours.'},
        {term: 'Menu', also: ['recipe', 'recipes', 'shape library'], text: 'The priced menu [ap:XSCRU6]: 14 recipes (Q, S, B) and 5 modifiers, priced at one decimal in points from real programs. It prices a choice; it never forecasts a program.'},
        {term: 'Seed advice', also: ['Allocator seed advice'], text: 'The block a fork that launches a program (a forklift) writes into its Brief, or a quick program\'s job, from `oc.sh posture` and the menu: a recipe, seats, lines and a price.'},
        {term: 'Launch posture line', also: ['posture line'], text: 'What `oc.sh quick` and `oc.sh seat quick` print: each seat\'s subscription and band, and a ⚠️ line naming the next open seat when one reads hot or wall. `posture_lines` in `oc_seat_posture.py`.'},
        {term: 'Login switch', text: 'A move of the login new work uses: Claude with `oc.sh claude_accounts use` (new work only), ChatGPT with `oc.sh chatgpt_accounts use` (every running GPT session\'s next calls). Made by the allocator on the reading\'s proposal; by the Manager only on your word.'},
        {term: 'Manager notice', also: ['notice', 'notices'], text: 'The allocator\'s message to the Manager: at most one a wake, only when something needs it. It arrives as *Seat allocator writes:*.'},
        {term: 'Dry run', also: ['freeze'], text: 'The allocator deciding and recording as live, but sending no line and switching no login; the Manager still gets its notices. *Freeze* returns it to a dry run.'},
      ]},
      {title: 'The inbox', terms: [
        {term: 'Inbox agent', also: ['inbox', 'Inbox-NNN', 'Inbox-001'], text: 'One cheap standing session (Grok 4.7 on OpenCode by default) that takes the programs\' messages and stops to the Manager while it covers, settles the bookkeeping, rules, best effort, on what its halt bar clearly answers, and batches everything else to the primary. While no `#mgr-watch` page is open it is also the watch. Numbered as each hands over to the next; its pages are in the 📥 INBOX Dock; `oc_inbox_agent.py` keeps who covers; its usage row is `MGR_TOOL.inbox`.'},
        {term: 'Primary', also: ['primary Manager', 'the primary'], text: 'The current Manager Session\'s own conversation: the Manager you talk to, not a sub-session and not the inbox. `oc.sh steer --manager primary` reaches it directly.'},
        {term: 'Item', also: ['items', '📥N'], text: 'One message to the inbox, numbered as it arrives: it reads `‹sender› writes: 📥7 · …`, and the inbox names it by that number.'},
        {term: 'Disposition', also: ['dispositions'], text: 'What the inbox does with one message, within 20 minutes: settle it (`done`), answer it (`reply`), rule on a clear halt (`rule`), hold it for the batch (`hold`), or send it on at once (`hold --urgent`). Holding is the default.'},
        {term: 'Halt bar', also: ['its halt bar', 'the halt bar'], text: 'The test the inbox applies to a program\'s HALT or question before it rules itself: only a request to look, a route or stop the Conductor set for itself, or a halt answered by its own recommendation; never your guardrails, a new project, a ceiling you fixed, a conflict or a doubt. Doubt means batch. Its ruling reads `Inbox-NNN rules, under [ap:9YT8P2]:`. On its job page [ap:Z08PJ3], *The halt bar*.'},
        {term: 'Keeper', also: ['the keeper', 'its keeper', 'the engine\'s keeper'], text: 'The engine\'s keeper: one background service with no model (`oc-engine.service`; `oc.sh engine status`) that makes a pass every five seconds. It watches every program the Manager starts (every Conductor start registers one) and rings only when a program\'s state changed: at once to the primary, or held for the batch, as the delivery table says (a stop wakes the inbox only for a HALT). It sends the batch when its window closes, once the primary\'s turn has closed, reads the reply and sends each answer line on, and wakes the [[watch]] for its hourly check-in. `oc.sh inbox_agent watches` and `oc.sh doorbells` show it, live or down.'},
        {term: 'Watch', also: ['the watch', '#mgr-watch'], text: 'Your about-hourly check that every program is alive, and quota, so the primary need not wake for it: a `#mgr-watch` sub-session page when one is open, else the inbox, whose findings ride its batch. `oc.sh managers` names it on its `Watch:` line.'},
        {term: 'Batch', also: ['batches', 'B0007'], text: 'The inbox\'s one message to the primary carrying everything held: `📦 Batch B0007 · N items` (`⚡ Urgent` for an urgent one), a line per item, `B0007.1`, `B0007.2` … Not a boom packet\'s block id, which looks the same.'},
        {term: 'Batch window', text: 'How long held messages wait to go to the primary together: 15 minutes from the first one held, always. The `window` line of the delivery table, `config/delivery.toml`, sets it.'},
        {term: 'Desk', also: ['the Desk', 'Desk-NNN', 'Desk ruling', 'Desk rulings', 'Desk decision', 'Desk decisions'], text: 'Your Manager memory\'s proxy for you: a fresh frontier session for each of the inbox\'s batches that rules on the programs\' questions on your behalf, labelled *a proxy ruling for Dan, by the Desk. Not Dan. Level 5.* Each ruling is one file in nexus-data (`memory/rulings/…/DR-…md`) with its outcome (settled, going ahead, decided, a card for you, to the Manager, parked, returned), its state and what it rests on. `oc.sh desk overrule DR-…` overrules one. In the App: View ⋯ → ⚖️ Desk decisions, or the ruling\'s compact conversation link.'},
        {term: 'Evidence level', also: ['evidence levels', 'L1 to L6'], text: 'Where a piece of evidence lives, fixed by its source: L1 your own words, L2 the Manager\'s Anchor Points, L3 program records, L4 claims, L5 the Desk\'s rulings, L6 your Anchor Docks. A Desk ruling is always L5, and never rests on another ruling; it rests on quotations checked word for word at their levels, and on facts with pointers.'},
        {term: 'Answer line', also: ['answer lines', 'reply grammar'], text: 'One line of the primary\'s reply to a batch, the only kind the keeper sends: `B0007.N → [ap:PROG]: …` (with `(rules, under [ap:X])` or `(Dan rules)` after the handle), `B0007.N (noted)` or `B0007 (hold)`.'},
        {term: 'Relay', also: ['relayed', 'fan-out'], text: 'One answer line sent on by the keeper, word for word, under the primary\'s own label, with the inbox named only in the tail: `(from Manager-Session-NNN via Inbox-NNN, not Dan; …)` or `(relayed by Manager-Session-NNN via Inbox-NNN)`.'},
        {term: 'Urgent', also: ['straight through'], text: 'A message that reaches the primary at once instead of in the batch, as the delivery table says (`config/delivery.toml`; `oc.sh standing delivery`): a finish, HALT, death or error stop of a program you are waiting on or of a critical one, and its question, which goes to the Desk first and reaches the primary at once if the Desk does not take it; a message addressed to you, or an `RTM question · halt`; the allocator\'s money warnings and runaway spike; the tripwire; the engine check. No other exceptions.'},
      ]},
      {title: 'Program shapes', terms: [
        {term: 'Pre-pass', also: ['pre-passes'], text: 'A session that does a program\'s heavy reading once and then stops, writing no prompt or consolidation itself (only its own `## Result`, saying what it read). Each prompt-author, consolidator or later planner job runs in a new fork of its finished reading. `oc.sh seat dispatch --lead --pre-pass`.'},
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
        {term: 'DeepSeek', also: ['ds41'], text: 'DeepSeek V4.1 Flash, a cheap Chinese model, at max: every `ds41` agent, `quick-ds41go-flash` on your OpenCode Go plan first. The default helper; an implementer only in a relay series or in a program you name for it; never in a company-facing program.'},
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
        {term: 'Test analyst', also: ['test sidecar'], text: 'A cheap quick worker that reads where a program\'s test time went and rewrites its hot list for the prompt authors\' test plans. On by default above two implementers.'},
        {term: 'Planner', also: ['planners', 'spine planner', 'support planner'], text: 'An agent for a planning job: the spine planner proposes or checks the primary pieces, the support planner the assistance around them. Most programs need neither at the start.'},
        {term: 'Heavy path', text: 'A worker dispatched to read its own manual, clauses and material, with no prompt author. Kept as an exception, its reason written down; never for a DeepSeek leg.'},
        {term: 'Brief Template', also: ['Brief Templates', 'Universal Brief Template'], text: 'Reusable Brief wording for a program\'s shape, cited by handle in a Brief and followed by its Conductor: the Universal Brief Template [ap:CDRDBM], its DeepSeek variant [ap:64LSA4], RELAY SERIES [ap:L3WEGW].'},
        {term: 'CAST', text: 'The page of every registered agent and its model, [ap:DDXU5A]: the helper default and its outage order, the DeepSeek routes, and where DeepSeek may implement: a relay series\' step-down legs (under RELAY SERIES), or a program you name for it (under the DeepSeek template\'s guardrails).'},
        {term: 'Outage order', also: ['fallback', 'fallbacks'], text: 'The seats tried next, in order, when one fails to start or is refused (an outage, a quota, a 402). CAST names them, for helpers and for DeepSeek.'},
        {term: 'Thinking level', also: ['level', 'levels'], text: 'How hard a model thinks: low, medium, high, xhigh or max. The agent name carries it: `quick-sol61-high` is GPT-6.1 Sol at high.'},
      ]},
      {title: 'Conductors', terms: [
        {term: 'Start message', also: ['start messages', 'ignition'], text: 'The one short, fixed message a script sends to begin a Conductor\'s conversation: which page to follow, which program, the session\'s number, and for a quick program its job. The scripts and the Toolkit call it the ignition.'},
        {term: 'INIT', also: ['Conductor initialization'], text: 'The page a full program\'s Conductor reads first, at every start: [ap:QE4RXD]. It lists the required reads, works out what kind of start this is, and gives the steps of a resume.'},
        {term: 'Quick page', also: ['the quick page'], text: '⚡ QUICK PROGRAM [ap:XUWU84]: the one page that is a quick program\'s whole procedure, read by the Manager before it launches one and by its Conductor at every start, in place of INIT.'},
        {term: 'Profile', also: ['profile: quick', 'profile: minimal'], text: 'The first setting of a program\'s policy, which fixes its mode. `profile: quick` is a quick program. A promoted program is usually `profile: minimal`: the full procedure in its smallest shape, one worker and one report.'},
        {term: 'Handoff', also: ['hand off', 'hands off', 'handing off', 'Handoff module'], text: 'A Conductor ending its conversation so that a successor can carry on: it saves the baton, publishes its report and, in a full program, seats its successor. Its procedure is the Handoff module [ap:Q7LJJB].'},
        {term: 'Baton', also: ['the baton', 'handoff block'], text: 'What a stopping Conductor leaves for the next: in a full program, the `handoff:` block of its ConductorState (why it stopped, where, what is still running, any question you have not answered, what was said only in chat, the next step); in a quick program, its `quick_state`.'},
        {term: 'Self-resume', also: ['self-resumes', 'oc_self_resume.sh'], text: 'A Conductor starting its own successor with one script, `oc_self_resume.sh`: the next number in the registry, its own model, and its row\'s Briefs and authority carried forward.'},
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
        {term: 'History sweep', also: ['daily sweep'], text: 'History\'s daily system-timer job: it rewrites the month\'s image in the Manager Library, then trims eligible conversations. A sealed program waits 7 days after the later of its seal and Keep-rule activation, and Keep or a program ★ holds it. It runs with or without the App.'},
        {term: 'Full original', also: ['full originals'], text: 'A whole conversation, thinking and tool outputs included, saved to the Manager Library just before trimming removes its live copy. `oc.sh history restore` brings it back to life from there.'},
        {term: 'Archive cut', also: ['cut', 'the cut', 'cuts'], text: 'Stage one of archiving a running program: its frozen pages that have waited two work days, and that nothing has tried to write, are moved, whole, into an earlier-record Dock beside it. The program stays where it is, and nothing has left Workflowy yet.'},
        {term: 'Daily archive', also: ['daily archive run'], text: 'The run at 19:00 UTC that sweeps every running full program and cuts its ripe frozen pages, seals the quick programs that are done and quiet, then exports and deletes every pending cut and every sealed program. The timer starts `oc.sh archive_schedule --apply`, which runs `oc.sh archive_daily --apply --sweep-apply`, so its sweep freezes as well as lists. It runs only while its timer is on: `oc.sh archive_schedule --status` says whether it is.'},
        {term: 'Archive file', also: ['archive files'], text: 'One verified export of a Workflowy subtree, in the Manager Library\'s `workflowy\\` folder. Its nodes still open by handle, read-only.'},
        {term: 'Close evidence', text: 'What the freeze sweep takes as proof that a piece of a program finished: an accepted FINAL, a real `## Result` with no later `## PARTIAL`, a completed decision, a settled verdict or a handoff, or a record written once and closed. A heading or a record inside a quoted or fenced example is never proof.'},
        {term: 'Frozen page', also: ['frozen pages', 'frozen state'], text: 'A page marked `#frozen`: finished, with everything under it. It stays in place and readable, and the Workflowy daemon refuses every agent write to it. One command unfreezes it. Not the tripwire\'s freeze, which stops processes.'},
        {term: 'Pinned page', also: ['pinned pages'], text: 'A page marked `#pinned`: it will still be written, so it cannot be frozen, and neither can anything that holds it. Not the 📌 pin on a program in the App.'},
        {term: 'Work day', also: ['work days'], text: 'A calendar day, New York time, on which a program wrote real work: not its Conductor\'s own bookkeeping, not an answer to a question, not a freeze. A frozen page waits two complete work days before it may be cut.'},
        {term: 'Release', also: ['releases', 'released'], text: 'Your recorded word that a stopped full program\'s frozen pages may leave: `oc.sh release`. They become eligible two calendar days later, and a cut still has to run. Work in the program ends it. Not a seal. At the daily archive, a quick program is not cut: Release moves no pages there; Keep is what stops its automatic seal. A manual archive cut can still use a quick program\'s release.'},
        {term: 'Contested', text: 'A frozen page that something tried to write, or that changed outside the daemon. The cut never moves it until it is settled: unfrozen, or its freeze reaffirmed.'},
        {term: 'Freeze sweep', text: 'The script that freezes what a program\'s own records already show finished, and a page left untouched in its Working notes for five work days: `oc.sh freeze_sweep`. It only reports unless it is told to apply, as the daily archive\'s own run tells it, and it can only freeze.'},
        {term: 'Held program', also: ['held programs'], text: 'A program the daily archive would not cut, with the reason: a fact it cannot read (the freeze register, the journal, who is live, a quick program\'s records), or a daemon that does not know the freeze verbs yet. The Manager fixes what can be fixed under your standing ruling. Not the allocator\'s hold.'},
        {term: '`carry_forward`', also: ['carry_forward'], text: 'The command that archives a block of old Manager Sessions: live work moves into the current session, handles unchanged, and the rest goes to one file. Run by hand, never by a timer.'},
      ]},
    ],
  }],
};
