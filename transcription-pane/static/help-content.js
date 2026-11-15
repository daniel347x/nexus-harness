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
    + '`scripts/claude_headless/quick_agent.py`, the Manager\'s instructions and the Program Conductor Toolkit. The boom\'s tool mode is written from its design, ahead of its build.',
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
        'the **whole answer**. The copies some of them save (`ask`\'s [[💬 Q&A]], a fork boom\'s 🍴 Result, `--research`\'s answer AP) are word for word',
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
      '**A boom:** the writer makes no tool calls, so its one reply is everything there is. In tool mode (`--tools`) the answering agent may make tool calls to find the answer: a small job *inside* the question, wholly contained by the boom. You still only ask, and the answer still comes back in the output: every reply of that turn.',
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
              '- A worker asks its Conductor with `oc.sh ask "[ap:PROG]"`. The Conductor asks the Manager with `oc.sh steer --manager --asks`.',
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
          {cat: 'boom', title: 'A boom: a look at programs, from outside', lines: [
            '`oc.sh view` reads a program\'s records, or every program\'s, and shows or writes up what it finds. It changes nothing in the program. A written account is kept in the boom\'s cache and shown again while it is still current.',
          ]},
        ],
        items: [
          {group: 'Ask an agent', cat: 'ask'},
          {
            id: 'ask', cat: 'ask', name: '💬 Ask', cmd: 'oc.sh ask',
            in: 'Your question, on stdin or in a file. Nobody writes a socket.',
            lives: 'The call\'s output. A word-for-word copy goes into a [[💬 Q&A]] Anchor Point.',
            back: 'The whole answer: every reply of the agent\'s turn, the last marked final.',
            brief: [
              {title: 'What it is for', lines: [
                'A question to an agent that already holds the context: usually one that has finished its job (a quick worker, a fork, a forklift), or a program\'s Conductor. It changes nothing in the agent\'s job.',
              ]},
              {title: 'Why every reply is taken', lines: [
                'Here the answer *is* the chat. An agent often writes part of an answer, makes a tool call, and goes on. So `ask` joins every reply of that [[turn]]: the earlier ones under *Written along the way*, the last under *Final reply*.',
              ]},
              {title: 'Keep it short', lines: [
                'Its fixed wording asks the agent to answer "in a few sentences", with the whole answer in its first reply. A long investigation is a job, not a question.',
              ]},
            ],
            run: [
              'oc.sh ask ‹cc-… | ses_… | "[ap:SOCKET]" | "[ap:PROG]"› --max 540 <<\'EOF\'',
              'Your question.',
              'EOF',
            ],
            fields: [
              ['Who can be asked', 'Any agent that is not a Manager and still has its conversation: a quick worker, helper, fork or forklift, finished ones included; a program worker; a Conductor (`"[ap:PROG]"` means the program\'s current Conductor). A socket\'s handle means the newest session on that socket.'],
              ['Who can ask', 'Anyone. The question is labelled with who really asks, from the asker\'s own session, never from a flag: a Manager\'s reads `Dan\'s question (relayed by Manager-Session-NNN).`; anyone else\'s reads `Question from ‹who› (not Dan).`'],
              ['The prompt goes in', 'The question, on stdin (a quoted heredoc) or with `--file F`. The script adds its fixed words: answer here, in chat, in a few sentences; put your whole answer in your first reply; then carry on exactly as before.'],
              ['The long answer lives', 'In the call\'s output, whole. The script also creates a `💬 Q&A · ‹first words›` Anchor Point the moment the question is sent, and fills it in with the answer, word for word. Its last output line names it.'],
              ['What comes back', 'The answer itself. The script reads the agent\'s conversation after the question and takes every reply of that turn, oldest first.'],
              ['The doorbell', 'The call\'s own end. Run in the background, it wakes the caller with the whole answer in its output.'],
            ],
            fine: [
              '- Refused, with nothing sent: a Manager (Managers are steered: see Messages); a conversation already [[trimmed]] to History; a Claude `manager-quick` child, which has no id to ask; a Claude session the host has lost sight of.',
              '- A finished Claude agent whose process has ended is resumed, under the same id, to answer.',
              '- An answer over 40,000 bytes prints its first 4,000 characters and the path of a file holding all of it. The 💬 Q&A still holds the whole answer.',
              '- Where the Q&A goes: under the asker\'s own socket; else a fork\'s own 🍴 Result; else the target\'s socket; else, for a program, its [[📁 Working notes]]; else the asking Manager\'s session Dock. `--no-record` writes none.',
              '- At once it prints `📨 sent …` with a `--wait-on` line. Exit 0 answered · 2 not yet (run the `--wait-on` line; never resend) · 4 refused or needs attention · 5 unknown.',
              '- Asking an agent that is in the middle of its work is an edge case: see Edge cases.',
              '- Code: `scripts/oc_ask.py` (`ask`, `claude_answer`, `wait_opencode`, `qa_home`).',
            ],
          },
          {group: 'The boom', sub: 'look at one program, or at all of them', cat: 'boom'},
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
            id: 'verbose-boom', cat: 'boom', name: '💥 Verbose boom', tag: 'with or without a question', cmd: 'oc.sh view -v',
            in: 'Nothing, or your question (`--hint`).',
            lives: 'The call\'s output, and the [[boom cache|boom\'s disk cache]] until seven days after its last use. No Anchor Point.',
            back: 'Each program\'s Card and its Conductors\' newest words, then its written account, or the answer to your question, whole.',
            brief: [
              {title: 'What it is', lines: [
                'A written account of a program, from outside it. One Claude call reads the program\'s records and writes what it is for, the story so far and its status. With no question that is the program\'s [[standing account]].',
              ]},
              {title: 'With a question', lines: [
                '`--hint "…"` gets an account of its own: the answer to what you asked, written from the program\'s records, never from the standing account. A question that follows up on earlier ones ("that", "the second one") gets those questions and their answers attached.',
              ]},
              {title: 'Why its one reply is the whole answer', lines: [
                'The writer is sealed: it has no tools, so there is nothing to split an answer around. Its single reply is the account. For a question that needs looking things up, see Tool mode, next.',
              ]},
            ],
            run: [
              'oc.sh view -v                          # every running or needs-you program',
              'oc.sh view "[ap:PROG]" -v              # one program',
              '# a question, on stdin, waiting for the answer in this call (a Manager runs it in the background):',
              'oc.sh view "[ap:PROG]" -v --hint-file - --wait 3000 <<\'EOF\'',
              'Your question.',
              'EOF',
            ],
            fields: [
              ['The prompt goes in', 'Your question, by flag (`--hint "…"`, `--hint-file PATH`) or on stdin (`--hint-file -`). There is no socket. The boom builds the writer\'s prompt itself: the whole program up to about 300K tokens; over that, a [[gatherer]] (Grok) first selects about 450K; never more than 700K.'],
              ['The long answer lives', 'In the command\'s output, and in the boom\'s cache on disk, kept while it is used and swept seven days after its last use. No Anchor Point holds it, unless a fork boom copies it into one.'],
              ['What comes back', 'For each program: its Card, its Conductors\' newest words and its busy sessions, then the account. The account is the sealed writer\'s one reply, whole.'],
              ['The doorbell', 'With `--wait`, the call returns with the finished account in its output. Past the wait it exits 2 and prints a `--wait-on RUN` line: run that, never the question again.'],
            ],
            fine: [
              '- The writer is Claude Opus 5.5 at high by default.',
              '- A cached account shows at once, with the last hour\'s Conductor messages appended, while a new one is built behind it. `--refresh` forces a rebuild.',
              '- The same question asked again shows the stored answer, with no model call, while nothing in the program has changed.',
              '- A follow-up is recognised by one small call that reads your last 10 questions about the program; `--standalone` skips it.',
              '- On a program too big to read whole, the gatherer\'s own socket, `🔬 Boom research · ‹program›`, appears in the Manager\'s session Dock. It holds the gatherer\'s brief, not the answer.',
              '- A Manager\'s own foreground wait stops at 30 s: it runs a question boom in the background.',
              '- Without `--wait`, while an account is still being built, the call makes a `⏳ Boom wait · ‹program›` marker in the Manager\'s session Dock and prints the wait that rings when it is ready. The marker never holds the account: rerun the same view to read it.',
              '- Code: `scripts/oc_view_summary.py` (`summarize_rows`), `scripts/oc_view_run.py` (`observe`).',
            ],
          },
          {
            id: 'tool-mode', cat: 'boom', name: '🧰 Tool mode', tag: 'a boom question answered by an agent that can look things up', cmd: 'oc.sh view "[ap:PROG]" -v --tools',
            in: 'Your question about one named program.',
            lives: 'The call\'s output and the boom\'s disk cache, like any boom answer. No Anchor Point.',
            back: 'The whole answer: every reply of the answering turn, joined, each under a short label.',
            brief: [
              {title: 'What it is', lines: [
                'The verbose boom\'s question, answered by an agent that may look things up, instead of by a writer that only reads what it is handed. You ask for it with `--tools`; without it the boom is exactly as above.',
              ]},
              {title: 'A small job inside the question', lines: [
                'To answer, the agent may make tool calls: a little job of its own. But all of that stays inside the boom. You still only ask a question, and the answer still comes back in the output.',
              ]},
              {title: 'Who answers, and what it can reach', lines: [
                'A fresh agent with no program attached: Claude Opus 5.5 by default. Its first message already holds everything the ordinary writer would read. From there it can look further:',
                '- read and search Workflowy;',
                '- read code through [[Project Map|Project Maps]], [[Slice Catalog|Slice Catalogs]] and `beacon.snippet`;',
                '- read files;',
                '- read the history of any session in the program (`oc.sh peek`);',
                '- ask the program\'s own agents (`oc.sh ask`): more than once, and any of them. It prefers the Conductor unless another agent clearly holds the answer.',
              ]},
              {title: 'Nothing is kept between questions', lines: [
                'Every question gets a new agent, which vanishes afterwards. A follow-up works through the [[thread]] of earlier questions and answers, as in the verbose boom.',
              ]},
            ],
            run: [
              'oc.sh view "[ap:PROG]" -v --tools [small|medium|large|N] --hint-file - --wait 3000 <<\'EOF\'',
              'Why did unit 3 change its approach, and what does the code do now?',
              'EOF',
            ],
            fields: [
              ['The prompt goes in', 'Your question, as for the verbose boom, for exactly one named program. The program\'s handle goes before `--tools`.'],
              ['The size', 'The size word sets how much the agent is handed directly: `small` 60K tokens · `medium` 150K (the default) · `large` 250K; `N` is a number of tokens of your own. A program over that size goes to the gatherer (Grok) first, which selects for your question. The gatherer and the answering agent stay separate, so what the gatherer read and set aside never fills the answering agent\'s context.'],
              ['The long answer lives', 'Where every boom answer lives: the output, and the boom\'s disk cache until seven days after its last use. There is no Anchor Point, unless a fork boom copies the answer into its 🍴 Result.'],
              ['What comes back', 'Every reply of the answering turn, joined, with short labels: `assistant message 0`, `assistant message 1`, …, `assistant message final`.'],
              ['What it costs', 'A few minutes more than the ordinary boom on a small program; on a large one, about 5 to 7 minutes after the gathering.'],
            ],
            fine: [
              '- `--answer-agent AGENT` chooses another answering agent.',
              '- `--wait`, `--wait-on` and `--refresh` work as for the verbose boom. A Manager runs it in the background.',
              '- It writes nothing inside the program. Its questions to the program\'s agents are ordinary asks, recorded outside the program.',
              '- Design: [ap:K6TV1T].',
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
                'A job wrapped around a question. A fork worker runs the verbose boom with your question, waits for it, and appends the boom\'s output to its own 🍴 Result, byte for byte.',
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
            id: 'research-boom', cat: 'boom', name: '🔬 Research boom', cmd: 'oc.sh view "[ap:PROG]" --research',
            in: 'Your question about one program, with `--research`.',
            lives: 'The call\'s output and the boom\'s cache, plus a `🔬 Boom research` Anchor Point: the same answer, word for word.',
            back: 'The whole answer.',
            brief: [
              {title: 'What it is', lines: [
                'The verbose boom with two differences. The [[gatherer]] always runs, even on a small program, so the evidence is chosen for your question. And the answer is also published to an Anchor Point in the Manager\'s session Dock, so it does not depend on the cache.',
              ]},
            ],
            run: ['oc.sh view "[ap:PROG]" --research --hint-file - --wait 3000 <<\'EOF\'', 'Your question.', 'EOF'],
            fields: [
              ['The prompt goes in', 'Your question, as for the verbose boom (`--research` implies `-v`). The script creates the answer Anchor Point and, beneath it, the gatherer\'s socket with its brief: select the evidence, never answer.'],
              ['The long answer lives', 'In the output and the cache, and appended once, word for word, to `🔬 Boom research · ‹program›`.'],
              ['What comes back', 'The sealed writer\'s one reply; the gatherer only selects.'],
              ['The doorbell', '`--wait`, as for the verbose boom. Without it, the printed wait rings once the answer is published in the Anchor Point.'],
            ],
            fine: [
              '- One answer Anchor Point per build. A question already answered in the cache starts no gatherer and makes no new Anchor Point; neither does one that joins a build of the same question already running.',
              '- A `🔬 Boom research · ‹program›` Anchor Point in the session Dock is one of two things: this answer (a research boom only), or a gatherer\'s socket, which holds its brief and never an answer. The socket sits beneath the answer, or alone after any boom of a program too big to read whole.',
              '- `--research-agent AGENT` chooses the gatherer; `--no-chinese` keeps it to models allowed on company-facing programs.',
              '- Code: `scripts/oc_view_research.py`, `scripts/oc_view_run.py`.',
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
            ['Asking an agent that is in the middle of its work', 'The question slips into its running turn. So the answer is its *first* reply after the question lands, and what follows is its job. This is rare: `ask` is for an agent that holds the context and is not working, and the normal way to reach a working agent is a steer.'],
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
        {term: 'Busy', also: ['idle'], text: 'Busy: the agent is in a turn, or has background tasks of its own still running. Idle: it has stopped and waits for input.'},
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
        {term: 'Boom', text: 'A look at programs from outside: `oc.sh view`. It reads their records and changes nothing in them. Compact: one line per program. Verbose: a written account. Named-program: one program in its Conductors\' own words.'},
        {term: 'Standing account', also: ['account'], text: 'What a verbose boom writes about a program when no question is asked: what it is for, the story so far, its status. With a question, the account is the answer.'},
        {term: 'Sealed writer', text: 'The one Claude call that writes a boom account. It has no tools: it reads what it is handed and replies once.'},
        {term: 'Gatherer', text: 'An agent (Grok by default) that selects the evidence when a program is too big to read whole. It only selects; it never answers.'},
        {term: 'Tool mode', text: 'A boom question answered by an agent that may look things up (`--tools`), instead of by the sealed writer.'},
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
