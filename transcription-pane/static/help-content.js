'use strict';

// The Help modal's content (help.js renders it; the ❓ Help button on the desktop header and the /m top row opens it).
// Data only, top to bottom as the modal shows it:
//   glance   the organizing table, always at the top: {title, sub, columns, rows: [{section, kind, sub, cells}], whyTitle, why}.
//   tabs[0]  the three kinds: {id, title, columns, sections}. `columns` names the three cells every entry answers when
//            closed. A section is {id, title, sub, lead?, cards?, items, aside?}; an item is one of
//              {group, sub?, cat?}                  a heading inside the section
//              {note}                               a plain line, not expandable
//              {table: {columns, rows}} · {text: [...]} · {list: [[name, text] ...]}
//              an entry: {id, cat, name, toc?, cmd?, tag?, small?, in, lives, back, brief?, run?, fields?, fine?}
//            An entry's `brief` is [{title, lines}] (why, the trade-off), `run` the command lines ("# " starts a remark),
//            `fields` [[label, text] ...], `fine` the fine print. `cat` picks its colour (help.css); `toc` is a shorter
//            name for the table of contents.
//   tabs[1]  the Glossary: {id, title, intro?, glossary: [{title, terms: [{term, also?, text}]}]}.
// Lists of lines are paragraphs, a line starting "- " a bullet. Text takes `code`, **bold**, *italic* and [[term]] (or
// [[term|shown]]): a Glossary term, defined on hover or tap; tests/help-modal.html fails a [[term]] the Glossary lacks.
// Keep every line true of today's code: when a way of handing an agent work, asking it or telling it something changes,
// change it here with the other documentation (❓ IN-APP HELP [ap:41RJSJ] in the Manager App's Dock [ap:3FAH7A]).
window.opcHelpContent = {
  checked: '2026-11-14 · against `scripts/oc_seat.py`, `oc_quick.py`, `oc_ask.py`, `oc_steer.py`, `oc_socket_wait.py`, `oc_view*.py`, '
    + '`scripts/claude_headless/quick_agent.py`, the Manager\'s instructions and the Program Conductor Toolkit; 2026-11-15 · `ask` against the rebuilt `oc_ask.py`, '
    + 'and the boom against the built `oc.sh view --help`: every question in tool mode, its times and costs as measured live; '
    + 'again that evening, the boom\'s two modes, `-v --no-summary` and `ask`, against `oc_view*.py` and `oc_ask.py` as built; '
    + '2026-11-16 · what the boom\'s readers receive, stage by stage, against `oc_view_story.py`, `oc_view_research.py`, `oc_view_sources.py`, `oc_view_run.py`, '
    + '`oc_view_summary.py`, `oc_view_answer.py`, `oc_view_cache.py` and `oc_pack.py` at `75603a9`.',
  glance: {
    title: 'At a glance',
    sub: 'three kinds, one rule each',
    columns: ['Kind', 'Modes', 'The long answer lives', 'What comes back to the caller'],
    rows: [
      {section: 'jobs', kind: 'A job', sub: 'an agent works for you', cells: [
        'quick worker · fork · forklift · quick program · subagent (and inside programs: program worker, follow-up)',
        'an **[[Anchor Point]]**: the `## Result`, the `🍴 Result`, the `🚜 Forklift` report, or a quick program\'s job and [[📇 Card]]',
        'its **final message only**. By instruction, that is a summary of what it wrote, with the Anchor Point\'s handle. It is a digest, not a second answer: read the Anchor Point',
      ]},
      {section: 'questions', kind: 'A question or a look', sub: 'you ask an agent, or look at programs', cells: [
        '`ask` · every [[boom]] · `--find` · the App\'s Boom pane',
        'the **call\'s output**, in the caller\'s conversation',
        'the **whole answer**. The copies some of them save (`ask`\'s [[💬 Q&A]], a fork boom\'s 🍴 Result) are word for word',
      ]},
      {section: 'messages', kind: 'A message', sub: 'you tell an agent something', cells: [
        '`steer`, and `steer --manager` (how an agent puts a question to the Manager)',
        'the **target\'s conversation**',
        'a **[[delivery confirmation]]** only. Any reply comes back as a steer from the other side',
      ]},
    ],
    whyTitle: 'Why each rule',
    why: [
      '**A job:** the agent works through many tool calls, and it was told that the Anchor Point is the answer. So its earlier messages are working notes. They stay in its history (`oc.sh peek`) and nobody collects them. Its last message is a summary, so that is the only one taken.',
      '**A question:** the answer is the chat itself, and it can be split around tool calls. So `ask` takes every reply of the turn.',
      '**A boom:** with no question, the writer makes no tool calls, so its one reply is everything there is. With a question (tool mode), the answering agent may make tool calls to find the answer: a small job *inside* the question, wholly contained by the boom. You still only ask, and the answer still comes back in the output: every reply of that turn.',
    ],
  },
  tabs: [{
    id: 'kinds',
    title: 'Jobs · Questions · Messages',
    columns: ['The prompt goes in', 'The long answer lives', 'What comes back'],
    sections: [
      {
        id: 'jobs',
        title: 'Jobs',
        sub: 'an agent works for you',
        lead: [
          '**A job is work you hand to an agent.** You are asking it to *do* something, not to tell you about something. A job is one of two things: a worker, or a program.',
        ],
        cards: [
          {cat: 'worker', title: 'A worker: a quick worker or a fork worker', lines: [
            'One agent, one result. **A worker is not a program.** It has no Conductor and no root of its own: its one record is the Anchor Point holding its result, in the Manager\'s [[session Dock]]. It is not in the list of programs. The App files it under *Quick workers and helpers* (a forklift under *Forklifts*), and `oc.sh view` calls it a Manager job, listed by name only while it runs.',
          ]},
          {cat: 'quick-program', title: 'A program: a quick program or a full program', lines: [
            'A [[Conductor]] owns the work, in a [[program root|root]] of its own that keeps every record. It is in the list of programs, with its [[📇 Card]], and it can still be found after its conversations are gone. **Typically, to run a program, you forklift it.**',
          ]},
        ],
        items: [
          {group: 'Workers', sub: 'one agent, one result · not programs', cat: 'worker'},
          {
            id: 'quick-worker', cat: 'worker', name: '⚡ Quick worker', cmd: 'oc.sh seat quick',
            in: 'A [[socket]] the Manager writes. Its note is the prompt.',
            lives: 'Its `## Result`, in that same socket.',
            back: 'Its final message: a short summary that names the socket.',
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
            ],
            fine: [
              '- Without `--no-wait` the start itself waits, up to 540 s.',
              '- `--row CODE` is required when the Manager starts it: what kind of work the session is, for the usage records (`oc.sh stamp --rows` lists every code). A missing or unknown code is refused before anything starts, with every option printed. A helper or a program worker gets its row by default.',
              '- The wait prints the last 1,500 characters of the final message; 20,000 when it is a Manager that waits; `--tail N` sets it.',
              '- The start is refused while another session on the same socket is busy (`--force` overrides).',
              '- A Claude agent (`quick-opus55-…`, `quick-haiku55-…`) runs on Claude Code and gets a `cc-…` id. Any other runs on OpenCode and gets a `ses_…` id.',
              '- A worker starts its own [[helper|helpers]] the same way, with `--parent-seat ‹its own id›`. A helper never starts helpers.',
              '- The wait exits 0 stopped · 2 still running (start the same wait again) · 4 needs attention · 5 unknown.',
              '- Code: `scripts/oc_seat.py` (`cmd_quick`, `start_quick`, `cmd_wait`).',
            ],
          },
          {
            id: 'subagent', cat: 'worker', small: true, name: '🤖 `manager-quick` subagent', toc: '🤖 Subagent', tag: 'the same worker, run as a child of the Manager\'s own conversation',
            in: 'A socket the Manager writes; its tool call names it.',
            lives: 'Its `## Result`, in that socket.',
            back: 'Its final reply, in the completion notice.',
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
            ],
            fine: [
              '- It cannot start subagents of its own. Its helpers are ordinary sessions started with `oc.sh seat quick --helper`.',
              '- It is never used inside a program.',
              '- On OpenCode the child is a real `ses_…` session; its model comes from the agent file `agents/agent/manager-quick.md` or the `subagent` call.',
              '- Code: `scripts/claude_headless/quick_agent.py` builds the Claude child\'s definition at every Manager launch, from the quick worker\'s own instructions.',
            ],
          },
          {
            id: 'fork-worker', cat: 'worker', name: '🍴 Fork worker', cmd: 'oc.sh seat quick --fork-self',
            in: 'Nothing. The conversation so far is the job; the call only gives it a title.',
            lives: 'Its `🍴 Result`, an Anchor Point the call creates in the [[session Dock]].',
            back: 'Its final message, the Result\'s handle on its first line.',
            brief: [
              {title: 'What you gain', lines: [
                'A [[fork]] is a copy of the Manager\'s conversation, set to work. There is no prompt to write: one call, so it is much faster on the clock and much cheaper in the Manager\'s own tokens. And nothing is lost in a retelling: it has 100% of what the Manager knew at that moment.',
              ]},
              {title: 'What it costs', lines: [
                'It starts as full as the Manager is. Fork a Manager that is running out of context and the fork is running out too: it has less room and less time to work. Every step it takes re-reads that long conversation, so it is a little more expensive.',
              ]},
            ],
            run: [
              '# one call, in the background: the call itself is the doorbell',
              'oc.sh seat quick --fork-self --row CODE --title "‹what›"',
            ],
            fields: [
              ['The prompt goes in', 'No socket and no job text. The job is what was asked just before the call, and `--title` names it. The script finds its own call in the Manager\'s conversation and sends the copy one fixed first message (`You are a FORK …`).'],
              ['The long answer lives', '`🍴 Result · ‹title›`: the call creates it in the Manager\'s session Dock and prints its handle at once. The fork writes its result there, and there it stays.'],
              ['What comes back', 'Its final message. By its instructions it is short, under 20,000 characters, with the Result\'s handle on the first line. The doorbell prints that message; the Manager reads the Anchor Point.'],
              ['The doorbell', 'The call itself: run in the background, it ends when the fork stops and prints the fork\'s final message.'],
            ],
            fine: [
              '- Refused for anyone but a Manager; when the Manager is past 65% of its context (`--allow-high-context` forks anyway); and with 12 forks already live.',
              '- `--row CODE` is required, as for a quick worker; a forklift\'s is `FORKLIFT.seed_launch`, a fork boom\'s `MGR_TOOL.boom`.',
              '- `--variant` sets another thinking level. `--model anthropic/…` (Claude only) sets another model, which costs one full re-read of the conversation. `--doorbell none` rings nothing.',
              '- A fork never forks, and starts no program: only a forklift does. It may start helpers.',
              '- Only a background call is a doorbell. It watches for 3,000 s, then exits 2 and prints the line that re-arms it: `oc.sh seat wait ‹id› --max 3000 --tail 20000`.',
              '- Code: `scripts/oc_seat.py` (`start_manager_fork`, `fork_receipt`, `manager_fork_prompt`, `fork_doorbell`).',
            ],
          },
          {group: 'Programs', sub: 'starting one'},
          {
            id: 'forklift', cat: 'forklift', name: '🚜 Forklift', tag: 'the way to start a program', cmd: 'oc.sh seat quick --fork-self --forklift',
            in: 'Nothing. It is a fork: your request, in your own words, is already in the conversation.',
            lives: 'Its `🚜 Forklift` report: what it started, and what it found on the way. The program\'s own result comes later, from the program.',
            back: 'That report, as its final message.',
            brief: [
              {title: 'Why we forklift to start a program', lines: [
                '- **Your words go straight in.** You have to explain a program to the Manager anyway, and that explanation is the best source material there is. A [[forklift]] is a copy of that conversation: a straight line from your words to the program, with nothing watered down.',
                '- **It spares the Manager\'s context.** Once a program exists, the program is the source of truth. Setting it up in a fork costs the same as doing it in the Manager, without filling the Manager\'s own conversation.',
                '- **It knows how.** A plain fork would first have to look up how to start a program: extra tool calls. The forklift is handed that know-how.',
                '- **A quick worker would water it down.** The Manager would have to write it a prompt: an intermediary between your words and the program. Why not avoid it?',
              ]},
              {title: 'Good to know', lines: [
                '- **It prepares, and it may dig.** It does its own preparation and can read and look things up to set the program up well. Usually that takes 3 to 5 minutes, occasionally 15 to 20.',
                '- **Catch it in time, and it can still be steered.** While it is still preparing, a message from you reaches it: the Manager sends it as a steer (see Messages). You would not usually ask it a question.',
                '- **Its report matters, but it is not the program\'s result.** It is the result of its effort to start the program. It may hold gotchas or details worth reading.',
                '- **The program itself** is beyond this Help: programs come in many shapes. For the simplest, see Quick program, below.',
              ]},
            ],
            run: [
              '# one call, in the background: the call itself is the doorbell',
              'oc.sh seat quick --fork-self --forklift --row FORKLIFT.seed_launch --title "‹what›"',
              '# to be woken by the quick program instead of by the launch, add:  --doorbell program',
            ],
            fields: [
              ['The prompt goes in', 'Nothing is written for it. The conversation up to the call (your request and your go) is the request. The forklift then writes the program\'s own records itself, exactly as the Manager would: a quick program\'s job, or everything a full program starts from.'],
              ['The long answer lives', '`🚜 Forklift · ‹title›`: the call creates it in the session Dock and prints its handle. The forklift fills it in: its [[ROUTE]] line, the program\'s Purpose, its root, its job, the ids of its Conductor and worker, anything else it created, and the minor issues and choices it made. Or, when it launched nothing, why: the message it passed on, the event it waits for, or its question for you.'],
              ['What comes back', 'Its final message: the same report, the Anchor Point\'s handle first. For a forklift the chat copy is nearly the whole report.'],
              ['The doorbell', 'The call, once. By default (`--doorbell launch`) it rings when the forklift ends, with its final message and a `🚀 launched: ‹Conductor id› · ‹root› · quick|full` line. With `--doorbell program` it does not ring at the launch: it goes on waiting, now on the quick program\'s Conductor, and rings when that Conductor stops (see Quick program). `--doorbell none`: nothing.'],
              ['Steering it', 'While it prepares: `oc.sh steer "[ap:REPORT]" --sid ‹forklift id› --socket "[ap:REPORT]" --rules --record --file …`, where REPORT is its `🚜 Forklift` Anchor Point. Once it has launched, steer the program\'s Conductor instead.'],
            ],
            fine: [
              '- Before launching it checks quota, the health of the hosts, and programs already running on the same ground. Its ROUTE line says what it did about any overlap: PROCEED (it launched), PROCEED+NOTE (launched, with one spot named for care), STEERED → a program (a running program already owns the subject, so it passed your request to that program\'s Conductor instead), WAITING for a named event (it launches the program with that event as its gate; if the event is far off, it launches nothing), or ASK DAN (two of your requests contradict; it launched nothing and asks).',
              '- When nothing was launched (STEERED, ASK DAN, a far-off WAITING) the call exits 4: a normal outcome, not a failure.',
              '- A full program\'s bell rings at its launch only, whether `--doorbell` says launch or program.',
              '- The call watches for 3,000 s in all, then exits 2 and prints the line that re-arms it: `oc.sh seat wait --forklift ‹id› --max 3000` (with `--doorbell program` if that was asked), or, once the bell has moved to the Conductor, a plain wait on the Conductor.',
              '- Code: `scripts/oc_seat.py` (`manager_fork_prompt`, `forklift_wait`); the overlap rules are 🚦 PARALLEL PROGRAMS [ap:8TRTVQ].',
            ],
          },
          {note: '**You don\'t have to forklift.** The Manager can do the work itself, or start a quick or a full program itself: "kick off", "launch" or "start" without the word "forklift" means the Manager does it. A quick worker can be asked to start one too (a plain fork cannot: it leaves that to the forklift). The forklift is the usual way, not the only one.'},
          {
            id: 'quick-program', cat: 'quick-program', name: '⚡ Quick program', tag: 'generally kicked off by a forklift', cmd: 'oc.sh quick',
            in: 'A job file. The script makes the program, its job Anchor Point and a [[Conductor]] that owns the job.',
            lives: 'Each worker\'s `## Result`, under the program\'s root, and the [[📇 Card]].',
            back: 'The Conductor\'s closing message: the outcome, and the newest Result\'s handle.',
            brief: [
              {title: 'What it is', lines: [
                'The shape of programs is beyond this Help. But in the simplest case, a [[quick program]] is a Conductor with one worker: one bounded job, light records, and a Conductor that owns what happens next.',
              ]},
              {title: 'Why it is here: the forklift\'s doorbell', lines: [
                'A forklift started with `--doorbell program` waits on the quick program\'s one Conductor and rings at its first stop. So the Manager is woken by the program\'s result, not by its launch.',
                '**The caveat.** A quick program can continue itself: a further worker on the same job (a [[continuation|continuation leg]]), or [[promotion]] to a full program. The bell waits through further legs, because they run inside the same Conductor conversation. But a Conductor that hands over to a successor, when its context is full or after a promotion, stops while the program goes on. So the bell can ring before the work is done. That is part of the nature of a program.',
              ]},
            ],
            run: [
              '# usually run for you by a forklift; the Manager can run it too, in the background',
              'oc.sh quick --parent "‹session Dock›" --title "…" --job FILE --route fresh|scouted|fork --row CODE --authority "…" --purpose "…"',
              '# the doorbell is a wait on the Conductor, not on the worker',
              'oc.sh seat wait ‹Conductor id› --max 3000',
            ],
            fields: [
              ['The prompt goes in', 'A file (`--job FILE`). The script creates the program\'s root, its 📇 Card and the job Anchor Point `⚡ QUICK · ‹title›`, whose note is the job file word for word: it is the contract, the first worker\'s prompt and the place of its result. Then, on the fresh and fork routes, it starts the first worker, and last the Conductor.'],
              ['The long answer lives', 'Under the program\'s root, for good. The first worker writes `## Result` into the job itself; each later leg writes into a new socket beside it. The Conductor keeps the newest one named in the program\'s state record ([[quick_state|`quick_state`]]) and writes the Card\'s Result.'],
              ['What comes back', 'The Conductor\'s closing message: one line with the outcome and the newest Result\'s handle. The wait adds `📌 result [ap:…] · quick_state ‹state› · program [ap:ROOT]`.'],
              ['The doorbell', 'A wait on the Conductor: yours (`oc.sh seat wait ‹Conductor id›`), or the forklift\'s `--doorbell program`. It rings when the Conductor\'s conversation stops: no turn running and no background task of its own.'],
              ['The routes', 'Who writes the first worker\'s prompt is the whole difference. `fresh`: a new worker reads the job and chooses its own reading. `scouted`: the Conductor scouts first, adds its findings to the job, then starts the worker. `fork`: the worker is a fork of the Manager\'s conversation (OpenCode Managers only, with `--fork-from ses_…`).'],
            ],
            fine: [
              '- One primary worker at a time. When a worker stops with more to do, the Conductor starts the next leg on a new socket, up to `--continuations` further workers (10 by default: a backstop against a runaway program, not a work limit).',
              '- When the rest of the work would be better split, or needs the full procedure, the Conductor promotes the program in place, without asking: same root, same contract, same results.',
              '- `--authority` carries your launch words: who asked for it, in which session, and when.',
              '- `--row CODE` is required: the job\'s kind of work, for the usage records, which the Conductor passes on to the workers it starts.',
              '- A worker asks its Conductor with `oc.sh ask "[ap:PROG]" --when-idle 300` (a Conductor in the middle of a turn is waited for, up to five minutes). The Conductor asks the Manager with `oc.sh steer --manager --asks`.',
              '- A quick program that is done takes no second job: start a new one.',
              '- Code: `scripts/oc_quick.py`; the bell\'s result line is `quick_result` in `scripts/oc_seat.py`; the procedure is ⚡ QUICK PROGRAM [ap:XUWU84].',
            ],
          },
          {group: 'Inside a program', sub: 'its Conductor\'s tools, shown for the larger picture'},
          {
            id: 'program-worker', cat: 'program-worker', name: '🧭 Program worker', cmd: 'oc.sh seat dispatch',
            in: 'A socket the program\'s Conductor writes.',
            lives: 'Its `## Result`, in that socket, inside the program.',
            back: 'Its final message, to the Conductor\'s wait. The Conductor reads the socket.',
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
            ],
            fine: [
              '- `--lead` starts a [[lead seat]]: a worker that may run helpers of its own.',
              '- The agent must be one registered for program work; a quick worker\'s agent is refused.',
              '- A Claude agent runs on Claude Code (`cc-…`), any other on OpenCode (`ses_…`).',
              '- Code: `scripts/oc_seat.py` (`cmd_dispatch`, `dispatch_prompt`).',
            ],
          },
          {
            id: 'follow-up', cat: 'follow-up', name: '↩ Follow-up', tag: 'more work for an agent, or a program, that already knows the ground', cmd: 'oc.sh seat resume',
            in: 'A socket the sender names: a new one for more work, or the same one to finish an interrupted piece. The agent keeps everything it already read and did.',
            lives: 'Its `## Result`, in the socket the follow-up names.',
            back: 'The final message of the follow-up.',
            brief: [
              {title: 'What it is', lines: [
                'One more message to an agent that has finished and sits idle, in its own conversation: it is told to read a new socket and follow it. It suits a small next step on the same ground: a correction, one more check, an extra feature. No warm-up and no re-reading.',
              ]},
              {title: 'When a fresh agent is better', lines: [
                'When the next step is large, needs a different role, or needs independence (an auditor must never be the agent that did the work). And when the agent\'s context is too full: the call then refuses.',
              ]},
              {title: 'A program, rather than one agent', lines: [
                'More work for a running program goes to its Conductor. While a Conductor is live, the Manager steers it (see Messages). When none can continue, `oc.sh launch "[ap:PROG]" --resume --authority "…" --model …` seats the next Conductor, which takes the next number in the program\'s [[registry]] and carries on from its records.',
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
            ],
            fine: [
              '- Refused for a busy agent: wait for it first.',
              '- Refused (exit 3) for an agent at or past its context target: 65% of its window for Claude and most models, 70% for GPT-6, 90% for Grok. It says not to resume that agent, and to start a fresh one with the rest of the work as its task. `--force` sends anyway.',
              '- Refused for a Manager conversation, and for a conversation already [[trimmed]] to History (it is simply not found).',
              '- Without `--no-wait` the call itself waits, up to 540 s, and prints the final message\'s last 1,500 characters.',
              '- A quick program that is done takes no second job. Start a new one.',
              '- Code: `scripts/oc_seat.py` (`cmd_resume`, `follow_up_prompt`); the agent\'s side is FOLLOW-UP ON AN EXISTING SEAT [ap:BQP053].',
            ],
          },
        ],
      },
      {
        id: 'questions',
        title: 'Questions or looks',
        sub: 'you ask an agent, or look at programs',
        cards: [
          {cat: 'ask', title: 'Ask: one agent answers', lines: [
            '`oc.sh ask` continues the conversation of one agent that already holds the context: a quick worker, a fork, or an agent inside a program.',
          ]},
          {cat: 'boom', title: 'A boom: look at programs, or ask about one', lines: [
            '`oc.sh view` reads programs from outside and changes nothing in them. **Look**, with no question: what their records say, at once. **Ask**, with a question about one program: agents with tools dig for the answer, about 15 minutes. The table under *The boom* sets the two side by side; what each is handed, from your command to the model\'s prompt, is its own section: *The boom, stage by stage*.',
          ]},
        ],
        items: [
          {group: 'Ask an agent', cat: 'ask'},
          {
            id: 'ask', cat: 'ask', name: '💬 Ask', cmd: 'oc.sh ask',
            in: 'Your question, on stdin or in a file. Nobody writes a socket.',
            lives: 'The call\'s output. A word-for-word copy goes into a [[💬 Q&A]] Anchor Point.',
            back: 'The whole answer: every message of the agent\'s turn, the last marked final.',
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
            ],
            fine: [
              '- Refused, with nothing sent: an agent in the middle of a turn (exit 4: `⛔ REFUSED: ‹id› is in the middle of a turn. Nothing sent.`, then the three ways forward); a Manager (Managers are steered: see Messages); a conversation already [[trimmed]] to History; a Claude `manager-quick` child, which has no id to ask; a Claude session the host has lost sight of.',
              '- `--when-idle SECONDS` looks every 2 s, within `--max`, and sends the moment the turn ends; if it never does, the same refusal. So the refusal\'s ready-to-run line also raises `--max` to at least 540: up to 300 s for the turn, the rest for the answer. A Conductor has no one to relay for it: wait for it, or read its history.',
              '- An agent near the end of its context: at its handoff line (60% of its window for Claude and most models) one ⚠️ line, then it sends; at its land-by line (65%; 70% for GPT-6, 90% for Grok) it refuses (exit 4), because an answer cut off mid-turn is what this guards against. `--force-context` sends anyway.',
              '- `--check-answer` (the boom\'s agents always pass it): when the question may have landed in a running turn, or other work has come in since, an [[answer checker]] looks every five minutes and takes the answer once the agent has finished it, with a line naming the `--wait-on` for its later messages. `--check-model` chooses its model (default Claude Haiku 5.5 at xhigh).',
              '- A finished Claude agent whose process has ended is resumed, under the same id, to answer.',
              '- An answer over 40,000 bytes prints its first 4,000 characters and the path of a file holding all of it. The 💬 Q&A still holds the whole answer.',
              '- Where the Q&A goes: under the asker\'s own socket; else a fork\'s own 🍴 Result; else the target\'s socket; else, for a program, its [[📁 Working notes]]; else the asking Manager\'s session Dock. `--no-record` writes none.',
              '- At once it prints `📨 sent …` with a `--wait-on` line. Exit 0 answered · 2 not yet (run the `--wait-on` line; never resend) · 4 refused (in the middle of a turn, or past its land-by line) or needs attention · 5 unknown.',
              '- On OpenCode the question is queued, so a turn that began a moment before finishes first. On Claude, once the host has been restarted with this change (its health then shows `send_only_if_idle`), the host checks and sends in one step, and a turn that begins anyway also finishes before the question is read. The rare question that lands inside a turn all the same: see Edge cases.',
              '- Code: `scripts/oc_ask.py` (`ask`, `send_claude`, `send_opencode`, `combined`, `check_answer`, `context_guard`, `qa_home`).',
            ],
          },
          {group: 'The boom', sub: 'look at programs, or ask about one', cat: 'boom'},
          {table: {
            columns: ['', 'Look: no question', 'Ask: a question'],
            rows: [
              ['The command', '`oc.sh view` (one line a program) · `oc.sh view -v` (each program\'s [[standing account]]) · `-v --no-summary` (the same, without the account)', '`oc.sh view "[ap:PROG]" -v --hint-file -`: exactly one named program. `--tools SIZE` only sets the size.'],
              ['Who answers', 'The [[sealed writer]]: one Claude call with no tools, on the program\'s own records. With `--no-summary`, no model at all.', '[[Tool mode]]: the [[gatherer]], then a fresh [[answering agent]], both with tools. They read further (the code, session histories) and may ask the program\'s own agents.'],
              ['Kept current', 'By itself: once a record changes, the next look builds a new account behind the old one, at most once an hour (on a big program, by a delta).', 'Never on its own: a stored answer is shown again as it is. `--refresh` asks again.'],
              ['How long', 'At once, from the cache. Nobody has to ask: looking is enough.', 'About 15 minutes: run it in the background.'],
              ['The program', 'Left alone: looking messages none of its sessions. (On a program too big to read whole, the account\'s gatherer may ask its Conductor.)', 'Asked: both agents may ask its agents, and a [[chained ask]] pauses a worker.'],
              ['What it is handed', 'The program\'s own records (its [[packet]], earlier-record Docks included) behind the always-read [[frame]]: the 📇 Card whole, the SkyView, the current Briefs.', 'The same records behind the same frame. Its agents also get the [[references block]] (what the program\'s settings and DECISIONs name outside it), an index of the program\'s sessions, your question and its thread.'],
            ],
          }},
          {note: '**Why two modes.** The standing account is written from the program\'s own records alone, so the boom knows exactly when it goes stale (a record changed) and can keep it current with nobody asking: it is ready the moment you look, for every program. A question gains from what no record holds (the code as it is now, session histories, what the program\'s agents know). An answer drawn from those has no such signal, so it is asked on purpose, takes minutes, and is kept until you ask again.'},
          {note: '**What each reader is handed, stage by stage:** the packet, the always-read frame, the references block, the table of contents, the thresholds, and how the gatherer\'s list becomes the writer\'s or the answering agent\'s prompt, are set out in their own section, *The boom, stage by stage*.'},
          {
            id: 'compact-boom', cat: 'boom', name: '💥 Compact boom', cmd: 'oc.sh view',
            in: 'Nothing: there is no question.',
            lives: 'The call\'s output. Nothing is written.',
            back: 'One line per program active in the last 48 hours, running ones first.',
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
            ],
            fine: [
              '- `--since 6h` changes the window; `--all` lists every finished program and the idle Manager jobs too.',
              '- Code: `scripts/oc_view_now.py`.',
            ],
          },
          {
            id: 'verbose-boom', cat: 'boom', name: '💥 Verbose boom', tag: 'no question: the standing account; a question goes to tool mode', cmd: 'oc.sh view -v',
            in: 'Nothing. A question (`--hint`) goes to tool mode, next.',
            lives: 'The call\'s output, and the [[boom cache|boom\'s disk cache]] until seven days after its last use. No Anchor Point.',
            back: 'Each program\'s Card and its Conductors\' newest words, then its [[standing account]], whole.',
            brief: [
              {title: 'What it is', lines: [
                'A written account of a program, from outside it: its [[standing account]]. One Claude call reads the program\'s records and writes what it is for, the story so far and its status, kept current and shown at once. Its opening sentences say what needs you, so *what needs my decision?* needs no question.',
              ]},
              {title: 'With a question', lines: [
                '`--hint "…"` asks one program, and every question goes to tool mode (next): agents with tools dig for the answer, about 15 minutes. Why: agents that can look further and ask the program\'s own agents answer better than a writer that only reads the records, and a question asked on purpose is worth the minutes. Looking stays instant.',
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
              ['The prompt goes in', 'Nothing: no question, and no socket. The boom builds the writer\'s prompt itself, from the program\'s own records (its [[packet]], [[earlier-record Dock|earlier-record Docks]] included) behind the always-read [[frame]]: the 📇 Card whole, the SkyView and the current Briefs. Up to about 300K tokens the writer reads the whole program; over that, a [[gatherer]] (Grok) first selects about 450K; never more than 700K. Every stage of it: *The boom, stage by stage*.'],
              ['The long answer lives', 'In the command\'s output, and in the boom\'s cache on disk, kept while it is used and swept seven days after its last use. No Anchor Point holds it, unless a fork boom copies it into one.'],
              ['What comes back', 'For each program: its Card, its Conductors\' newest words and its busy sessions, then the account. The account is the sealed writer\'s one reply, whole.'],
              ['The doorbell', 'With `--wait`, the call returns with the finished account in its output. Past the wait it exits 2 and prints a `--wait-on RUN` line: run that to keep waiting.'],
            ],
            fine: [
              '- The writer is Claude Opus 5.5 at high by default (`--summary-model`; refused beside a question, which never calls it).',
              '- A cached account shows at once, with the last hour\'s Conductor messages appended, while a new one is built behind it. `--refresh` forces a rebuild.',
              '- Looking again shows the stored account, with no model call, while nothing in the program has changed; changes in its records buy at most one new account an hour.',
              '- On a program too big to read whole, the gatherer\'s own socket, `🔬 Boom research · ‹program›`, appears in the session Dock of the Manager who asked (in tool mode, at every question). It holds the gatherer\'s brief, never the answer. The gatherer may ask the program\'s current Conductor, and that question is recorded as a 💬 Q&A. `--research-agent AGENT` chooses the gatherer (here Grok 4.7 at high); `--no-chinese` keeps every agent to models allowed on company-facing programs.',
              '- What that gatherer is handed: the frame inline in its first message, as the writer gets it; then, for the gatherer alone, the [[references block]] and the packet\'s [[table of contents]]; and the whole packet as a file. The writer gets the frame and the gatherer\'s selection, never the references or the table: it has no tools to follow them.',
              '- `--no-summary` leaves the account out: everything else in the block, at once, with no model (the No-summary boom, next).',
              '- A Manager\'s own foreground wait stops at 30 s: it runs every verbose boom in the background.',
              '- Without `--wait`, while an account is still being built, the call makes a `⏳ Boom wait · ‹program›` marker in the Manager\'s session Dock and prints the wait that rings when it is ready. The marker never holds the account: rerun the same view to read it.',
              '- Code: `scripts/oc_view_summary.py` (`summarize_rows`), `scripts/oc_view_run.py` (`observe`).',
            ],
          },
          {
            id: 'no-summary-boom', cat: 'boom', name: '📋 No-summary boom', tag: 'the verbose boom without its account: instant, no model', cmd: 'oc.sh view -v --no-summary',
            in: 'Nothing: no question, and no model is called.',
            lives: 'The call\'s output. Nothing is written or kept.',
            back: 'For each program: its [[📇 Card]], whole (the very short summary every program keeps), its Conductors\' newest words and latest tool call, its busy sessions. No account.',
            brief: [
              {title: 'Why so much in so little: the card', lines: [
                'The heart of each block is the program\'s [[📇 Card]], printed whole: a very short summary that is already built into every program. It has three short fields, kept with `oc.sh card`: **Purpose** (a paragraph), **Result** (a paragraph) and **Owed** (a few one-line items). Each field draws a warning past 700 characters and is refused past 1,400, so the card stays short by design. It is not the program\'s root note, which can run to hundreds of KB (Sample Swarm\'s is about 197 KB). Each paragraph prints as one line, so a line can run to about 1,000 characters.',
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
              ['What it shows', 'One line per program active in the window (48 hours, or `--since`), running ones first, as the compact boom lists them. Each running or needs-you program (with `--all`, every one; or each program named) opens into a block: its line; its records line (SkyView, the newest Briefs, its [[policy|settings]], a quick program\'s job and state, its seal; `unknown` when the root note is too big to read cheaply); its 📇 Card (Purpose, Result, Owed: three short fields, printed whole, not the root note); the current Conductor\'s five newest messages, and every message of its newest round, with its latest tool call; the previous Conductor\'s closing turn, ending with its handoff message; and up to eight busy sessions, each with its newest line.'],
              ['Where it comes from', 'The sessions\' own histories (OpenCode\'s database, Claude Code\'s transcripts) and live states, the local Card, seal and star stores, History\'s list of programs, and one read of each shown program\'s root note from the Workflowy daemon\'s cache, never a live read.'],
              ['The long answer lives', 'Only in the output. Nothing is written, cached or pushed to the Markdown modal.'],
              ['What comes back', 'Those blocks, each message cropped to its first and last 350 characters around a `… [middle cropped] …` mark (the handoff message to 700 and 900; a short message prints whole): about 1,500 to 2,500 tokens a program, however big the program. No account, and no last-hour appendix: that belongs to the account.'],
              ['What it costs', 'Seconds (measured: 8 to 10, the session reads). No tokens, no quota, no agent woken.'],
              ['The doorbell', 'Nothing to wait for: it returns in seconds.'],
            ],
            fine: [
              '- `--no-summary` needs `-v` to mean anything: on the compact list it changes nothing, since that never calls a model.',
              '- `--no-summary` wins over every other account option: beside it, a question, `--tools` or `--refresh` starts nothing.',
              '- The boom\'s own agents (the gatherer, the answering agent) may only look this way: a build asked for by one of them is refused, because a summary build from inside one would recurse.',
              '- `oc.sh view --json -v --no-summary` gives the same view as one JSON object: each program\'s `detail` holds its records line, its Conductors\' messages and latest tool call and its busy sessions, with `summary.status` `disabled`.',
              '- Code: `scripts/oc_view_now.py` (`build_now`, `program_detail`, `program_block`).',
            ],
          },
          {
            id: 'tool-mode', cat: 'boom', name: '🧰 Tool mode', tag: 'every question about one program, answered by agents that dig', cmd: 'oc.sh view "[ap:PROG]" -v --hint-file -',
            in: 'Your question about one named program (`--hint`, or on stdin).',
            lives: 'The call\'s output and the boom\'s disk cache, like any boom answer. No Anchor Point.',
            back: 'The whole answer: every message the answering agent wrote, each under a short label when there are several.',
            brief: [
              {title: 'What it is for', lines: [
                'A real research question about one program: what happened, why, what a term means, what the code does now. Two agents with tools work on it, one after the other, and both may dig: read further, and ask the program\'s own agents, who hold what they read and did, which no record carries. Quality comes first: it takes minutes, not seconds. Every question to the boom is answered this way; with no question, the boom shows the standing account, as above. `--tools SIZE` only chooses the size.',
              ]},
              {title: 'A small job inside the question', lines: [
                'To answer, the agents make tool calls: a little job of their own. But all of that stays inside the boom. You still only ask a question, and the answer still comes back in the output.',
              ]},
              {title: 'Who does what', lines: [
                '- **First the [[gatherer]]** (Grok 4.7 at xhigh), always. It is handed the same thing whatever the size: the program\'s whole [[packet]] as a file, and inline in its first message the [[frame]], the [[references block]], the sessions index and the packet\'s [[table of contents]] (a small packet is inline too). The size only decides its job. When the program fits the size (below), the answering agent gets all of its records, so the gatherer\'s job is what lies outside them (`outside`): the code, session histories, the material the program uses, and answers from the program\'s agents. When the program does not fit, it also selects from the records for your question (`select`). It hands over a list of what bears on the question (records, summaries labelled as its own, the agents\' answers word for word), measured to fit, and Python fetches each item. It never answers.',
                '- **Then the [[answering agent]]** (Claude Opus 5.5 at xhigh), a fresh one for every question. Its first message already holds the always-read [[frame]] (the 📇 Card whole, the [[SkyView]] and the current [[Brief|Briefs]]), the [[references block]] (what the program\'s settings and its DECISIONs name outside it), an [[other-sources index]] of the program\'s sessions, the records (whole, or the gatherer\'s selection; the [[earlier-record Dock|earlier-record Docks]] that archiving cut out of a long program included, as for the standing account), and the gatherer\'s hand-off. It looks further only where the answer turns on it (Workflowy, the code through [[Project Map|Project Maps]], [[Slice Catalog|Slice Catalogs]] and `beacon.snippet`, files, session histories), only ever reading, and writes by the sealed writer\'s own rules.',
              ]},
              {title: 'Asking the program\'s agents', lines: [
                'Both agents are told to ask: the Conductor first, or the agent that did the work when it clearly knows better, and more than once when that helps. An agent in the middle of its work is never interrupted: the question goes to its Conductor, which decides whether to pause it, asks it, resumes it and replies with its answer (a [[chained ask]]). Every answer is labelled as that agent\'s word.',
              ]},
              {title: 'What to expect', lines: [
                '- **About 15 minutes a question,** on a small program or a large one, its asks included: an ask takes from seconds to two or three minutes, one through a Conductor about four. Most of the time is the gatherer\'s. Run it in the background.',
                '- **While it works,** the boom shows a labelled stand-in: an older answer to the same words if one is still kept, else the program\'s [[standing account]], else only a line saying the answer is being prepared. Never another question\'s answer.',
                '- **The answer** opens with one line on the answering agent (`🧰 Answer · claude-opus-5-5:xhigh … on Max · 9 tool calls · 2 asks · 11 min · 2.1M in / 9K out`) and one on what the gatherer did. Then every message the answering agent wrote, each labelled when there are several (a single message comes as it is): the answer is together in the last, and the earlier ones can hold findings it leaves out.',
                '- **Asked again,** a stored tool answer is shown at once and is never rebuilt on its own, because it also rests on code, histories and agents\' answers that no record change tracks. Past an hour it says how old it is. `--refresh` asks again.',
              ]},
            ],
            run: [
              '# a Manager runs it in the background (Claude Code: run_in_background, timeout 3600000)',
              'oc.sh view "[ap:PROG]" -v --hint-file - --wait 3000 <<\'EOF\'',
              'Why did unit 3 change its approach, and what does the code do now?',
              'EOF',
              '# exit 2 prints a --wait-on RUN line: run that again in the background, never the question',
            ],
            fields: [
              ['The prompt goes in', 'Your question, on stdin (`--hint-file -`), in a file (`--hint-file PATH`) or by flag (`--hint "…"`), for exactly one named program. With `--tools SIZE`, the program\'s handle goes before it.'],
              ['The size', 'With no `--tools`, or `--tools` alone, it is `large`. The size is how much the answering agent may be handed whole: `small` 60K tokens · `medium` 150K · **`large` 250K, the default** · or a count of your own from 30K to 300K (`--tools 180K`). A program over it is selected by the gatherer first. Bigger reads more at once, but makes every lookup dearer: the agent re-reads its whole first message at each step.'],
              ['The long answer lives', 'Where every boom answer lives: the output, and the boom\'s disk cache until seven days after its last use. There is no Anchor Point, unless a fork boom copies the answer into its 🍴 Result.'],
              ['What comes back', 'The answer, whole: every message the answering agent wrote, oldest first, each under a short label when there are several (`assistant message 0`, `assistant message 1`, …, `assistant message final`).'],
              ['What it costs', 'Measured on real questions: the answering agent about 0.01 to 0.02 points of a Max login\'s week; the gatherer about 0.2 to 0.5 points of the Grok pool, where 100% is a hard stop. Ten questions a day: about 0.1 to 0.2 of a Claude point and 2 to 5 Grok points. Each ask also wakes the agent asked, which rewrites its prompt cache once (often 200K to 400K tokens), on its own subscription.'],
              ['The doorbell', 'With `--wait`, the call returns with the answer in its output. Past the wait it exits 2 and prints a `--wait-on RUN` line, which keeps the size and every choice: run that, never the question again.'],
            ],
            fine: [
              '- Each agent and model has its own flag, which wins over its environment twin: `--answer-agent` (`OC_VIEW_ANSWER_AGENT`; default `quick-opus55-xhigh`) · `--research-agent`, the gatherer (`OC_VIEW_RESEARCH_AGENT`; `quick-grok47sub-xhigh`) · `--helper-agent`, the gatherer\'s helpers (`OC_VIEW_HELPER_AGENT`; CAST\'s default, `quick-ds41go-flash`) · `--combiner-model`, the follow-up matcher (`OC_VIEW_COMBINER_MODEL`; `claude-opus-5-5:xhigh`) · `--check-model`, the answer checker in the agents\' asks (`OC_VIEW_CHECK_MODEL`; `claude-haiku-5-5:xhigh`). An unknown agent warns and takes the default; a model that is not Claude is refused.',
              '- Refused, in one line: a question with no program named, or several (a question goes to one program), `--tools` with no question (the standing account needs no tools), a handle after `--tools` (an invalid size), and `--summary-model` beside a question (that names the standing account\'s writer, which a question never calls). `--answer-agent`, `--helper-agent`, `--combiner-model` and `--check-model` belong to a question and are refused without one. `--no-summary` wins: nothing runs.',
              '- The size is a cost knob, not part of the question: a stored answer is shown whatever size is asked, and names the size it was built at; `--refresh --tools 300K` asks again, bigger. An older answer to the same words, written without tools, is stored apart and only ever stands in.',
              '- Follow-ups: your last ten distinct questions about the program, each with its newest answer, are matched against this one by one call on Opus 5.5 at xhigh that reads their whole answers, in the foreground, before anything starts. An earlier question is attached only when this one would be misunderstood or answered worse without it: an explicit reference (*that*, *following up*) always counts; a shared topic does not, nor a fact both mention, since the agents read the same records. Past 80K tokens over the ten, the gatherer chooses instead. `--standalone` skips it and keeps the question out of your thread.',
              '- Two sockets appear in the session Dock of the Manager who asked: `🔬 Boom research · ‹program›` (the gatherer\'s) and `🧰 Boom answer · ‹program›` (the answering agent\'s). Each holds its agent\'s brief, and beneath it the 💬 Q&A of every question that agent asked. Neither holds the answer.',
              '- It changes nothing in the program, and writes only one thing there: a [[chained ask]] leaves the Conductor\'s own 💬 Q&A under the asked worker\'s socket. Its other asks are ordinary asks, recorded outside the program. While one of the program\'s agents answers, the program looks busy (a seal attempted then refuses).',
              '- Start refusals: with every Claude seat taken it waits up to 10 minutes for one; with the Max week at 97% or more it fails, as the sealed writer does, and is retried after an hour. A gatherer refused at its start falls back once to GLM (to Claude Haiku under the no-Chinese rule). The answering agent never switches provider on its own.',
              '- On a company-facing program (rule:no_chinese), and with `--no-chinese`: no Chinese model anywhere, helpers `quick-haiku55-high` only, no web lookups. Elsewhere the agents may look up public references on the web, never with the program\'s content in the query.',
              '- JSON callers: `oc.sh view --json -v "[ap:PROG]" --hint-file -`, polled with the same call; the question alone makes it tool mode.',
              '- The answering agent\'s first message never passes 1½ × the size (375K tokens by default). Over it, the gatherer is asked once to trim its list, then the oldest packet records are dropped. Never dropped: the frame, the references block, the sessions index, a DECISION, and what the gatherer brought from outside the records.',
              '- What each of the two agents is handed, in order, inline or in a file: *The boom, stage by stage*.',
              '- Specification: [ap:GMOCN3]. Code: `scripts/oc_view_answer.py` (the answering agent), `oc_view_research.py` (the gatherer), `oc_view_story.py` (the packet, the frame, the table of contents), `oc_view_sources.py` (the references block and the index), `oc_view_run.py` (the build).',
            ],
          },
          {
            id: 'named-boom', cat: 'boom', name: '💥 Named-program boom', cmd: 'oc.sh view "[ap:PROG]"',
            in: 'Nothing: only the program\'s handle.',
            lives: 'The call\'s output. Its [[human account|human accounts]] also open in Workflowy\'s [[Markdown modal]].',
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
            ],
            fine: [
              '- Above the Conductors\' words the output opens with the program\'s [[registry]] and its state record ([[ConductorState]]; for a quick program, its [[policy]] and [[quick_state|`quick_state`]]).',
              '- The output is bounded: three Conductors, five finished workers, and reads capped at 24 calls, 64 KiB and 4.5 s. The modal push is not bounded.',
              '- `--conductors N`, `--finished K`, `--lines N`; `--modal navigator|human|all`; `--no-modal`.',
              '- With `-v` it is a different screen, the verbose boom of that one program: no registry, nothing pushed to the modal, and these flags are refused.',
              '- Code: `scripts/oc_view.py`, `scripts/oc_view_reports.py`.',
            ],
          },
          {
            id: 'find', cat: 'boom', name: '🔎 Find a program', cmd: 'oc.sh view --find',
            in: 'Your description of the program you are looking for.',
            lives: 'The call\'s output.',
            back: 'The few programs that match, each with why it matches and what to run next.',
            brief: [
              {title: 'What it is', lines: [
                'For a program of any age whose name you have lost. A finder agent reads a local index of every program and names none, one or a few (five at most). It never returns a quick worker or a fork: those are not programs.',
              ]},
            ],
            run: ['oc.sh view --find "the program that reworked the phone\'s paging"'],
            fields: [
              ['The prompt goes in', 'Your words (`--find -` reads stdin). The script writes the index to a local file and puts a fixed prompt, naming that file, into a new `🔎 Boom find · ‹question›` socket in the session Dock. Then it starts the finder on it.'],
              ['The long answer lives', 'In the command\'s output. The socket holds the finder\'s prompt, not the answer.'],
              ['What comes back', 'Each match, rendered from the index, with the finder\'s reason.'],
              ['The doorbell', 'The call waits itself (`--wait`, 540 s by default). Past it: exit 2 and a `--wait-on find-…` line to run again. Exit 1: the search failed.'],
            ],
            fine: [
              '- The same question within the hour is answered from the stored result; results are swept after a week. `--refresh` asks again.',
              '- `--find-agent AGENT`, `--since 30d`.',
              '- Code: `scripts/oc_view_find.py`.',
            ],
          },
          {
            id: 'fork-boom', cat: 'boom', name: '🍴 Fork boom', tag: 'a fork runs the boom for you and keeps the answer',
            in: 'Nothing: the fork takes your question from the conversation.',
            lives: 'The fork\'s `🍴 Result`: the boom\'s answer, copied in word for word. This copy outlives the cache.',
            back: 'The fork\'s final message: the Result\'s handle, then what stood out.',
            brief: [
              {title: 'What it is', lines: [
                'A job wrapped around a question. A fork worker puts your question to the boom (tool mode, about 15 minutes), waits for it, and appends the boom\'s output to its own 🍴 Result, byte for byte.',
              ]},
              {title: 'Why the copy', lines: [
                'A boom answer lives only in the output and in a cache that is swept after seven days. The Anchor Point is the copy that stays. So the answer exists twice, on purpose.',
              ]},
              {title: 'What comes back is a job\'s', lines: [
                'Because a fork carries it, what wakes the Manager is the fork\'s final message, not necessarily the whole account. As for any job: read the Anchor Point.',
              ]},
            ],
            run: [
              '# the Manager, on "fork boom", in the background:',
              'oc.sh seat quick --fork-self --row MGR_TOOL.boom --title "Boom · ‹what›"',
            ],
            fields: [
              ['The prompt goes in', 'No socket. The fork passes your question to the boom on stdin and waits for the answer in its own foreground.'],
              ['The long answer lives', '`🍴 Result · Boom · ‹what›` in the session Dock, and the boom\'s cache.'],
              ['What comes back', 'The fork\'s final message, up to 20,000 characters: the Result\'s handle first.'],
              ['The doorbell', 'The fork call\'s own ring, as for any fork worker.'],
            ],
            fine: [
              '- The word-for-word copy is the fork\'s instruction (the Manager\'s own system prompt, and THE BOOM [ap:2BZ6DY]); no script enforces it.',
              '- With no question to draw on, the Manager simply runs a plain boom itself.',
            ],
          },
          {
            id: 'boom-pane', cat: 'boom', name: '📱 The App\'s 💥 Boom pane',
            in: 'Nothing: you open View ⋯ → 💥 Boom, on the desktop or the phone.',
            lives: 'On screen.',
            back: 'The compact list as cards; tap a program for its [[standing account]].',
            brief: [
              {title: 'What it is', lines: [
                'The compact boom and each program\'s standing account, in the App. There is no question box yet.',
              ]},
            ],
            fields: [
              ['How it runs', 'Nothing to run yourself. The App\'s server runs `oc.sh view --json` for the list and `oc.sh view --json -v "[ap:PROG]"` for a program.'],
              ['The long answer lives', 'On screen. The pane itself writes nothing.'],
              ['What comes back', 'A program\'s Card, its standing account from the boom\'s cache, its Conductors\' latest words and its busy sessions.'],
              ['The doorbell', 'Nothing: the pane shows a snapshot, and ↻ reads again.'],
            ],
            fine: [
              '- The server keeps a program\'s payload for 10 minutes; a program\'s ↻ skips that.',
              '- Opening a program can start a background build of its standing account, exactly as a verbose boom would.',
              '- Code: `transcription-pane/boom_bridge.py`, `static/boom.js`.',
            ],
          },
        ],
      },
      {
        id: 'messages',
        title: 'Messages',
        sub: 'you tell an agent something',
        items: [
          {
            id: 'steer', cat: 'steer', name: '📨 Steer', cmd: 'oc.sh steer',
            in: 'Your message, on stdin or in a file, labelled with who really sent it.',
            lives: 'There is no answer. The message lands in the agent\'s conversation.',
            back: 'A [[delivery confirmation]], nothing more. If the agent needs to reply, it sends a steer of its own.',
            brief: [
              {title: 'What it is', lines: [
                'The one-way call: you tell a live agent something. A correction, a ruling, a piece of news. The message opens with a [[label]] naming its true sender; `Dan rules: …` appears only when a Manager (or its fork) relays your ruling.',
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
              ['The prompt goes in', 'The message: `--file F`, or `--file -` for stdin. No socket. One of two flags says what it is: `--rules` for a ruling, `--asks` for anything else (a question, a piece of news).'],
              ['The long answer lives', 'Nowhere: a steer collects no answer. `--record` keeps a copy of the message as a `📨 Steer · …` Anchor Point: in the program\'s [[📁 Working notes]], or under a worker\'s socket.'],
              ['What comes back', 'The delivery confirmation: one status line. ✅ `delivered`: the message is in the agent\'s conversation. ✅ `pending`, or ⏳ `queued`: it is held for the agent\'s next step. ✅ `acknowledged`: a Claude agent echoed it and is reading it now. Every one of them means the steer worked; none is an answer.'],
              ['The doorbell', 'Nothing. A reply, if there is one, arrives later as a steer into the sender\'s own conversation.'],
            ],
            fine: [
              '- A steer wakes an idle Conductor or Manager. An idle worker, fork or forklift is refused unless `--force`: nobody is waiting on it. A busy agent reads the steer at its next step.',
              '- `--queue` holds the message until the agent\'s current turn has ended, then sends it.',
              '- A steer arms no doorbell: to know when the agent stops, start a wait on it.',
              '- Exit 0 delivered, pending or queued · 1 refused, not sent or not confirmed (also: delivered, but `--record` failed) · 2 and 5 only with `--queue`: nothing was sent.',
              '- Code: `scripts/oc_steer.py`.',
            ],
          },
          {
            id: 'steer-manager', cat: 'steer', name: '🙋 An agent asks the Manager', cmd: 'oc.sh steer --manager',
            in: 'A Conductor\'s or a worker\'s question, in a file or on stdin.',
            lives: 'In the Manager\'s conversation, where it arrives as `Conductor -NNN of [ap:P] writes: …`. It is also recorded: in the program, or under the asking worker\'s socket.',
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
              ['Who sends it', 'A Conductor, a worker, a helper or a fork: each may only ask. Another Manager may send one too. Plain `--manager` reaches the Manager that is on duty for you now.'],
              ['The prompt goes in', 'The question: `--file F` or stdin, with `--asks`.'],
              ['The long answer lives', 'The question is always recorded: a Conductor\'s in its program\'s [[📁 Working notes]], a worker\'s under its own socket. The Manager\'s answer lands in the sender\'s conversation.'],
              ['What comes back', 'A delivery confirmation. Later, the Manager\'s one steer in return: to the program (`oc.sh steer "[ap:PROG]"`), or to the worker that asked (`--sid ‹id›`).'],
              ['The doorbell', 'The sender is woken by the answering steer. A quick program\'s Conductor with nothing else to do sets `oc.sh timer 30m` and ends its turn; with no answer by then, it halts with its question and its recommendation.'],
            ],
            fine: [
              '- A question to a Manager from anyone but a Manager is capped at 1,500 characters; detail goes by handle.',
              '- `--manager NNN` names one Manager Session by its number.',
              '- An answer to a worker that has already ended its turn is refused unless `--force`: an idle worker is not woken by default.',
              '- Code: `scripts/oc_steer.py`.',
            ],
          },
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
          '- **These are the only two boom modes that call a frontier model.** The follow-up combiner, the answer checker and `--find` are small calls of their own, beside the main path. The compact boom, the No-summary boom and the named-program boom call no model at all.',
        ],
        cards: [
          {cat: 'boom', title: 'No question: the standing account', lines: [
            'Two readers. **The writer** (the [[sealed writer]], Claude Opus 5.5 at high): one call, no tools, always. **Its gatherer** (Grok 4.7 at high): only when the program is over 300K tokens; it selects what the writer reads.',
          ]},
          {cat: 'boom', title: 'A question: tool mode', lines: [
            'Two readers, always both. **The [[gatherer]]** (Grok 4.7 at xhigh) goes first, on one of two jobs: `outside` when the program is at or under the threshold, `select` when it is over. **The [[answering agent]]** (Claude Opus 5.5 at xhigh) then answers, with tools.',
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
          {note: '† **Tool mode\'s [[thread]]:** a question carries only the earlier questions it follows up on. From the program\'s last ten, one small selector call picks them, and they travel whole, with their answers, to the gatherer and the answering agent. If those ten with their answers pass 80K tokens, no selector call is made and the gatherer chooses from all ten itself. `--standalone` skips the thread.'},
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
              ['**What it produces**', 'The account: its one reply.', 'A list of what to pass on. Python fetches each item.', 'A list, and a dossier of its own labelled summaries and the program\'s agents\' answers. Python fetches each item.', 'The answer: every message it writes.'],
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
            '- **The thread†.** The earlier questions the selector attached travel whole, each with its stored answer, to both agents. The gatherer also sees one line for each of the ten that was not attached (past 80K tokens: all ten, a long answer shown as its head and tail around its file\'s path) and may attach one itself with an `earlier N` line.',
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
              ['**Tool mode\'s gatherer**, under the threshold (job `outside`)', 'Its brief → `# The frame`: the frame, the references block, the sessions index → the table of contents → `# The packet`, when the packet is at most 264,000 characters → `# The earlier questions` → `# Dan\'s question`.', 'The same files, plus the index as data, the offered earlier answers, its list and its dossier.'],
              ['**Tool mode\'s gatherer**, over the threshold (job `select`)', 'The same, never with the packet inline. Its brief adds the order of evidence, FINALs first.', 'The same.'],
              ['**Tool mode\'s answering agent**', 'Its brief, which carries the standing account writer\'s own rules, and three tool-guidance pages → `# The material`: the frame, the references block, the sessions index → the whole packet (under the threshold) or the gatherer\'s selection from it (over it) → `## Gathered for this question`: what the gatherer brought from outside → what is running now → the newest Conductor messages → source coverage → the time → the earlier questions of the thread → your question, last.', 'Over the threshold only: the packet file\'s path, to search with `rg -n`.'],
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
              ['The answering agent\'s material', '`# The material` · `## Gathered for this question` · `## Newest current Conductor / primary-worker material` · `## Source coverage` · `## Earlier questions in this thread`', 'Where the packet ends, and where the gatherer\'s outside material, the live messages, the coverage note and the thread begin.'],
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
              ['A fork call, in the background', 'the fork stops', 'its final message, the Result\'s handle first'],
              ['A forklift call, in the background', 'the forklift ends. With `--doorbell program`, not until its quick program\'s Conductor stops', 'the forklift\'s report; with `--doorbell program`, the Conductor\'s closing message after it'],
              ['A `manager-quick` subagent', 'it finishes: the notice is built in', 'its final reply'],
              ['`oc.sh ask`, `oc.sh view … --wait`, `oc.sh view --find`', 'the call ends', 'the whole answer'],
              ['A steer', 'never: it has no doorbell', 'nothing; a reply is a steer back'],
            ],
          }},
          {text: [
            '**A ring means it stopped, not that it succeeded.** A job is judged from its Anchor Point, never from the bell.',
            '**Where you see it.** The text lands in the Manager\'s conversation as the result of a background task. The Manager App shows that a doorbell woke the Manager (a 🔔 on that round), not the text itself: the Manager reads the result and tells you.',
            '**A session of its own never rings by itself.** A quick worker, a program worker and a Conductor send no notice when they stop. Only a wait someone started brings the news.',
          ]},
          {group: 'Fine print'},
          {text: [
            '- `oc.sh seat wait ‹id›` prints the last 1,500 characters of the final message; 20,000 when it is a Manager that waits; `--tail N` sets it. Fork and forklift calls print up to 20,000.',
            '- `oc.sh seat wait --socket "[ap:JOB]"` waits on whatever runs on that socket. For a Claude `manager-quick` child, which has no id, it reads the socket every 90 s until a `## Result` or `## PARTIAL` holds still, then prints the last 1,500 characters of that section.',
            '- Every wait: exit 0 stopped · 1 refused or failed · 2 still running (start the same wait again) · 4 needs attention · 5 unknown, never treated as done · 9 a newer Manager Session has taken this bell over.',
            '- A wait that runs out prints one 🛎️ line with the exact command that re-arms it.',
            '- `oc.sh doorbells` lists the waits that are running, and every fork, forklift and quick worker still at work, each with its re-arm line.',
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
            ['The forklift window', 'While a forklift prepares, usually for a few minutes, a change of mind goes to the forklift itself, as a steer. Once it has launched, steer the program\'s Conductor instead; `oc.sh doorbells` lists a forklift that is still at work. A steer brings nothing back by itself: the forklift\'s report still comes at the end, with its doorbell.'],
            ['A forklift that stopped to ask you', 'Its report ends with the question, and the call rings with exit 4, because nothing was launched. Your answer goes back as a plain message into the forklift\'s own conversation (`oc.sh claude follow-up cc-… --prompt "…" --no-wait`: not the Follow-up of the Jobs section, which sends a fixed text); then its doorbell is re-armed with `oc.sh seat wait --forklift ‹id› --max 3000`.'],
            ['A doorbell that rings before the program is done', 'The forklift\'s `--doorbell program` rings when the quick program\'s Conductor first stops. A Conductor that hands over to a successor, because its context is full or after promoting the job to a full program, stops while the program goes on.'],
            ['Asking an agent that finished long ago', 'A finished agent can still be asked, until its conversation is [[trimmed]] to History. After that it can be read, not asked. A Claude `manager-quick` subagent can never be asked: it has no id.'],
            ['A very long answer to `ask`', 'Over 40,000 bytes, the output shows the first 4,000 characters and the path of a file that holds all of it. The 💬 Q&A still has the whole answer.'],
            ['Managers can\'t be asked', 'They are steered (`oc.sh steer --manager --asks`), and they answer by steering back.'],
            ['A named-program boom on a long program with no Navigator', 'With no Navigator account to show, the Markdown modal gets every human account the program has: a hundred or more on a long one. `--no-modal` skips the push; `--modal navigator` shows only Navigator accounts.'],
            ['Forking a Manager that is nearly full', 'Past 65% of the Manager\'s context the fork call refuses, because the fork would start nearly full too. The fallback is a quick worker with the context written into its socket.'],
          ]},
        ],
      },
    ],
  }, {
    id: 'glossary',
    title: 'Glossary',
    intro: 'Every internal word the entries use. A dotted underline anywhere in Help is one of these: point at it, or tap it.',
    glossary: [
      {title: 'Where answers live', terms: [
        {term: 'Anchor Point', also: ['AP', 'Anchor Points', 'handle'], text: 'A Workflowy node with a handle you can cite, `[ap:XXXXXX]`. Results are written into Anchor Points, so a result is found again by its handle. Often written AP.'},
        {term: 'Session Dock', text: 'A Manager Session\'s own place in Workflowy, `Manager-Session-NNN`. Everything that Manager conversation makes lands there: sockets, fork Results, forklift reports, Q&As.'},
        {term: 'Socket', text: 'The Anchor Point made for one run of one worker. Its note is the worker\'s prompt, and the worker writes its `## Result` into the same note.'},
        {term: '`## Result`', also: ['Result', '## PARTIAL', 'PARTIAL'], text: 'The heading under which a worker writes its finished answer into its socket. `## PARTIAL` is the same for interrupted work: what landed, and what remains.'},
        {term: '🍴 Result', text: 'The Anchor Point a fork call creates in the session Dock, for the fork to write its result into.'},
        {term: '🚜 Forklift report', also: ['Forklift report'], text: 'The Anchor Point a forklift call creates in the session Dock. The forklift fills it with what it started (the program\'s root, job and ids), or why it started nothing. It reports the starting of a program; it is not the program\'s result.'},
        {term: '💬 Q&A', also: ['Q&A'], text: 'The Anchor Point `oc.sh ask` creates for one question and its answer, word for word.'},
        {term: 'Human account', also: ['human accounts', '🗣️ For the human'], text: 'A short plain-words page a worker or a Conductor writes for you beside its technical result, titled `🗣️ For the human` and tagged `prog-human`.'},
        {term: 'Navigator account', also: ['Navigator', 'Navigator accounts'], text: 'In a full program, the human account written by its Navigator: the role that reads the technical record and says what it amounts to.'},
      ]},
      {title: 'Agents and conversations', terms: [
        {term: 'Manager', text: 'The agent you talk to. One Manager conversation is one Manager Session, with its own session Dock.'},
        {term: 'Session', also: ['cc-', 'ses_'], text: 'One agent conversation. Its id starts `cc-` when it runs on Claude Code (your Max logins) and `ses_` when it runs on OpenCode (every other model).'},
        {term: 'Top-level session', text: 'A session a script starts, with its own id, context and history. It can outlive whoever started it, and it sends no notice when it stops. A subagent is the opposite: it runs inside its parent\'s conversation.'},
        {term: 'Seat', text: 'Any top-level worker session a script starts for a job: a quick worker, a program worker, a helper.'},
        {term: 'Lead seat', text: 'A program worker that may run helpers of its own.'},
        {term: 'Helper', also: ['helpers'], text: 'A quick worker started by another worker for one piece of legwork. Its lead collects its result. A helper never starts helpers.'},
        {term: 'Agent name', text: 'The name of a registered agent, which fixes a model and a thinking level: `quick-opus55-xhigh` is a quick worker on Claude Opus 5.5 at xhigh.'},
        {term: 'Turn', also: ['round'], text: 'Everything an agent does between one incoming message and going quiet: its replies and its tool calls. The boom and the App call a turn a round.'},
        {term: 'Reply', also: ['final message', 'assistant message'], text: 'One piece of text an agent writes during a turn. There can be several, split around tool calls. The final message is the last one.'},
        {term: 'Busy', also: ['idle'], text: 'Busy: the agent is in a turn. Idle: it has stopped and waits for input. In between: its turn has ended, but background tasks of its own still run (a Conductor waiting on its worker). `ask` treats that as free; a wait on it rings only once those tasks end too.'},
        {term: 'Answer checker', text: 'In `oc.sh ask --check-answer`: a small sealed model (Claude Haiku 5.5 at xhigh by default) that looks every five minutes, when a question may have landed in a running turn or other work has come in since, and says whether the agent has finished its answer. If it has, exactly those messages are the answer.'},
        {term: 'Trimmed', also: ['History'], text: 'An old conversation is trimmed: archived to History, and its live copy removed. It can still be read, but not asked or sent a follow-up.'},
      ]},
      {title: 'Jobs and programs', terms: [
        {term: 'Job', text: 'Work you hand to an agent: you ask it to do something, not to tell you about something. A job is either a worker (a quick worker or a fork worker) or a program (a quick program or a full program).'},
        {term: 'Quick worker', text: 'A fresh agent started on a socket the Manager writes. One agent, one result. Not a program.'},
        {term: 'Fork', also: ['fork worker'], text: 'A copy of the Manager\'s conversation, started as a worker. It knows everything the Manager knew, and does the one job asked just before the call. Not a program.'},
        {term: 'Forklift', text: 'A fork whose one job is to start a program: it prepares it, launches it and reports.'},
        {term: 'Subagent', also: ['manager-quick'], text: 'A worker run as a child of the Manager\'s own conversation, through the Manager\'s own subagent tool (`Agent`, on Claude Code). `manager-quick` is the one the Manager uses, and only when you ask for a subagent.'},
        {term: 'Program', text: 'Work owned by a Conductor, with a root of its own in Workflowy that holds its records. It outlives any one conversation and is listed among the programs.'},
        {term: 'Quick program', text: 'The simplest program: one bounded job, a Conductor, and one worker at a time.'},
        {term: 'Full program', text: 'A program run by the whole procedure: units grouped in waves, specifications, independent audits, a Navigator.'},
        {term: 'Conductor', text: 'The agent that owns a program: it starts the workers, reads their results and decides what happens next. Its successive conversations are numbered -001, -002 and so on.'},
        {term: 'Program root', also: ['root'], text: 'The program\'s home in Workflowy. Its note holds the registry and the program\'s settings; its results sit beneath it.'},
        {term: 'Registry', text: 'The list of a program\'s Conductor sessions, kept in the root\'s note: one row per session, with its number, id and state.'},
        {term: 'ConductorState', text: 'A full program\'s state record, kept by its Conductor: what is in flight, the last decision, the next step.'},
        {term: '`quick_state`', also: ['quick_state'], text: 'A quick program\'s state record, in its root\'s note: running, done or halted; its workers; the newest Result; and, when halted, the one question for you.'},
        {term: 'Policy', also: ['StageConfiguration'], text: 'A program\'s settings, in its root\'s note. A quick program\'s holds its job, route, Project Maps, worker agent and how many further workers it may start. Its formal name is StageConfiguration.'},
        {term: '📇 Card', also: ['Card'], text: 'A program\'s summary for you, shown in the App: its Purpose, its Result, and what is Owed.'},
        {term: 'SkyView', text: 'A program\'s page on what you want from it: what you are trying to get, how you will use the result, and at what scale.'},
        {term: 'Brief', also: ['Briefs', 'current Briefs'], text: 'A program\'s written assignment for its Conductor. Each Conductor\'s row in the registry lists the Briefs it works from; the current Briefs are the current Conductor\'s.'},
        {term: 'Continuation', also: ['leg', 'continuation leg'], text: 'A leg is one stretch of work on a job by one worker. When a quick program\'s worker stops with more to do, its Conductor starts a continuation leg: the next worker, on a new socket.'},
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
        {term: 'Gatherer', text: 'An agent (Grok 4.7 by default) that works before the answer is written, and never answers itself. For the standing account it runs only when a program is too big to read whole (over 300K tokens), and selects the evidence. For a question, in tool mode, it always runs, first: it brings what lies outside the program\'s records (code, session histories, answers from the program\'s agents), and selects from the records too when they are over the size. Either way it is handed the whole packet as a file, with the frame, the references block and the packet\'s table of contents inline in its first message, and it hands back a list (its manifest) that Python renders.'},
        {term: 'Answering agent', text: 'In tool mode, the agent that answers: a fresh Claude Opus 5.5 at xhigh for every question. It starts holding the frame, the references block, an index of the program\'s sessions, the program\'s records (whole, or the gatherer\'s selection from them) and the gatherer\'s hand-off; it may look further and ask the program\'s agents, and only reads. Every message it writes is the answer.'},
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
        {term: 'Delta', text: 'An update of a big program\'s standing account (over 300K tokens only): the previous account, whole, plus what the gatherer picks from the records changed since it. After three deltas, or a day, the next update is a full account again. A question is never a delta.'},
        {term: 'Ceiling', text: 'The most the last reader\'s prompt may be: 700K tokens for the standing account\'s writer, 1½ × the size (375K by default) for tool mode\'s answering agent. Over it the gatherer trims its list once, then the oldest evidence is dropped; the frame never is.'},
        {term: 'DECISION', also: ['DECISIONs'], text: 'A program\'s recorded decision or ruling: an Anchor Point tagged `prog-decision`. Every DECISION is in the packet whole, never left out for size.'},
        {term: 'FINAL', also: ['FINALs', 'PREFIX'], text: 'A consolidator\'s record of a closed chain, unit or wave: what matters most from it, carried forward. A scope still open has a current PREFIX instead. A gatherer that selects reads these first.'},
        {term: 'Other-sources index', also: ['sessions index'], text: 'In tool mode, a list built by script, never by an agent, of the program\'s sessions: each with its role, its model and whether it is live idle, live busy or trimmed. Both tool-mode agents start with it, right after the references block, which carries what the program\'s settings and DECISIONs name. The standing account gets none.'},
        {term: 'Chained ask', text: 'A question to an agent in the middle of its work, put through its Conductor: the Conductor decides whether to pause the agent, asks it, resumes it, and replies with its answer and its own words.'},
        {term: 'Tool mode', text: 'How the boom answers every question: the gatherer, then an answering agent that may look further and ask the program\'s own agents. About 15 minutes a question; `--tools SIZE` chooses how much it is handed whole.'},
        {term: 'Thread', text: 'The earlier questions about a program, with their answers. A follow-up question gets the related ones attached.'},
        {term: 'Boom cache', text: 'Where the boom keeps its accounts, on disk. Each is swept seven days after its last use; a program\'s newest standing account is always kept.'},
        {term: 'Markdown modal', also: ['BOOM tab'], text: 'The panel docked in Workflowy that renders Markdown. The named-program boom pushes a program\'s human accounts into its BOOM tab.'},
      ]},
      {title: 'Messages and waking', terms: [
        {term: 'Steer', text: 'A one-way message into an agent\'s conversation (`oc.sh steer`). It gets a delivery confirmation, never an answer.'},
        {term: 'Label', text: 'The opening words of a steer or a question, saying who really sent it. `Dan rules: …` appears only when a Manager (or its fork) relays your ruling.'},
        {term: 'Delivery confirmation', text: 'The status line a steer prints once the message has reached the agent\'s conversation (✅), or is held for its next step (✅ pending, ⏳ queued). It carries no answer.'},
        {term: 'Doorbell', text: 'Whatever wakes the Manager when work it started stops: a background wait, a fork call, a subagent\'s completion notice. Its text is what that call printed.'},
        {term: 'Wait', text: '`oc.sh seat wait ‹id›`: a background command that ends when a session stops, and prints the end of that session\'s final message.'},
        {term: 'ROUTE', text: 'The line at the top of a fork\'s or a forklift\'s report, just after its handle: what it did about programs already running on the same ground. PROCEED, PROCEED+NOTE, STEERED (it passed the request to the program that owns the subject), WAITING, or ASK DAN.'},
        {term: 'Receipt', text: 'A word the scripts use for several things, none of them an answer: a forklift\'s report Anchor Point; the id of a sent message, which `--wait-on` takes to re-attach; the record of a test run. This Help says *report* and *delivery confirmation* instead.'},
      ]},
    ],
  }],
};
