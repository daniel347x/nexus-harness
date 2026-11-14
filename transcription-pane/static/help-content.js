'use strict';

// The Help modal's content (help.js renders it; the ❓ Help button on the desktop header and the /m top row opens it).
// Data only: a tab is {id, title, intro, entries}; an entry is {name, summary, fields: [[label, text] …], more?, open?}.
// `more` is a list of paragraphs, a line starting "- " a bullet. Text takes `code`, **bold** and *italic*, nothing else.
// A second tab is one more object in `tabs`. Keep every line true of today's code: when a way of asking an agent, or of
// getting its answer back, changes, change it here with the other documentation (the Manager App manual [ap:3FAH7A]).
window.opcHelpContent = {
  checked: '2026-11-13 · against scripts/oc_ask.py, oc_seat.py, oc_socket_wait.py, oc_quick.py, oc_steer.py, oc_view*.py, claude_headless/quick_agent.py',
  tabs: [{
    id: 'asking',
    title: 'Asking and answers',
    intro: 'Every way a question or a job is sent to an agent, and how the answer comes back. Each entry has the same fields: '
      + 'what you run, how the prompt goes in, which message the answer is taken from, where it lands, and what wakes you.',
    entries: [
      {
        name: '👀 At a glance',
        open: true,
        summary: 'Only `oc.sh ask` collects every reply of a turn; everything else hands back the final message, or a Result an agent '
          + 'wrote into an Anchor Point. The first-reply rule is `ask` into a busy agent. Only `ask`, `view --find` and a boom whose account '
          + 'is ready (`--wait` waits for it) put the whole answer into the call\'s own output.',
        fields: [],
        more: [
          '- **First reply, not the last:** `oc.sh ask` to an agent that is busy (mid-turn). The question is steered into its running job, so the first reply after it is the answer and everything after is the job. (Also an `ask --wait-on` that must read a trimmed conversation from History.)',
          '- **Every assistant message of the turn:** only `oc.sh ask` to an idle agent. `oc_ask.py` itself reads the transcript after the question and joins every reply text of that turn: earlier ones under *Written along the way*, the last under *Final reply*. It prints that and writes it into the 💬 Q&A. (The boom reads every message of each round too, but as evidence for its writer; its answer is the writer\'s one reply.)',
          '- **The final message only:** `seat wait`, a fork\'s or forklift\'s doorbell, a subagent\'s completion notice, `seat resume`.',
          '- **Who writes the Anchor Point:** you write the socket for a quick worker, a subagent, a dispatch or a follow-up. The script creates it for `ask` (💬 Q&A), a fork (🍴 Result) or forklift (🚜 Forklift), a quick program (its root and ⚡ QUICK job), `--research` (🔬 Boom research), `--find` (🔎 Boom find, the finder\'s prompt only) and a pending text boom (⏳ Boom wait, which never holds the answer).',
          '- **Whole answer or a pointer:** whole in the output: `ask` (over 40 KB: its first 4,000 characters and a file path), `view --find`, a boom with `--wait` (or one whose account is already cached). The final message\'s end: `seat wait` (last 1,500 characters; a Manager\'s own wait 20,000), fork and forklift bells (up to 20,000, the result\'s AP-ID first). A pointer: a boom\'s ⏳ Boom wait marker (then rerun the view).',
        ],
      },
      {
        name: '⚡ Quick worker · `oc.sh seat quick`',
        summary: 'You write the job into a socket Anchor Point; one command starts a fresh top-level worker that reads the socket\'s note '
          + 'as its prompt and writes `## Result` back into it. A `seat wait` you start rings when it stops, with the end of its final message.',
        fields: [
          ['You run', '`oc.sh seat quick --agent quick-… --socket "[ap:JOB]" --no-wait` (the same as `oc_seat.sh quick`), then `oc.sh seat wait ‹id› --max 540`, in the background. Anyone with a shell: the Manager, a Conductor, a worker (for its helper, with `--parent-seat ‹its own id›`).'],
          ['The prompt goes in', 'A socket, written by the caller before the call (`point.capture`, the prompt as its note). The script writes nothing in Workflowy: it sends one fixed first message naming the socket and any Project Maps.'],
          ['The answer is taken from', 'The `## Result` the worker writes into the socket. `seat wait` separately prints the worker\'s final assistant message, only that one.'],
          ['The answer lands', 'In the existing socket, for good. No new Anchor Point.'],
          ['The doorbell carries', 'Only a `seat wait` you started: a top-level session sends no notice. It prints the last 1,500 characters of the final message (20,000 when a Manager waits; `--tail N`), not the Result: read the socket.'],
        ],
        more: [
          'Without `--no-wait` the start itself waits up to 540 s. It refuses while another session on the same socket is busy (`--force` overrides); a helper cannot start a helper. A Claude agent (`quick-opus55-…`, `quick-haiku55-…`) runs on the Claude host (`cc-…`), any other on OpenCode (`ses_…`). Exit 0 done · 2 still running (wait again) · 4 needs attention · 5 unknown. Code: `oc_seat.py` `cmd_quick`, `start_quick`, `cmd_wait`.',
        ],
      },
      {
        name: '🤖 manager-quick subagent · the Manager\'s Agent tool',
        summary: 'The Manager writes a socket, then starts a child of its own conversation with the `Agent` tool in the background. The child '
          + 'reads the socket and writes `## Result` there; the completion notice wakes the Manager with the child\'s final reply.',
        fields: [
          ['You run', 'The Manager only. Claude Code: `Agent` with `subagent_type: "manager-quick"` (or `manager-quick-medium` / `-high` / `-xhigh` / `-max`), `run_in_background: true`. OpenCode: `subagent` with `agent: manager-quick`.'],
          ['The prompt goes in', 'A socket, written by the Manager; the Agent call\'s prompt names it. No script is involved.'],
          ['The answer is taken from', 'The `## Result` the child writes into the socket. Its final reply is a short completion.'],
          ['The answer lands', 'In the socket, for good; the final reply in the Manager\'s conversation.'],
          ['The doorbell carries', 'The completion notice (Claude Code\'s task notification; OpenCode\'s subagent return), with the child\'s final reply. A Claude child has no session id, so `oc.sh ask` cannot reach it; `oc.sh seat wait --socket "[ap:JOB]"` reads the socket every 90 s and prints the Result section\'s last 1,500 characters.'],
        ],
        more: [
          'Claude Code: the child runs inside the Manager\'s own process on Max (model inherited), with its own context; its definition is generated at every Manager launch from `quick-worker/AGENTS.md` (`claude_headless/quick_agent.py`), and its helpers are top-level `seat quick --helper` sessions. OpenCode: the agent file `agents/agent/manager-quick.md`, generated from the same doctrine by the restart script (default GPT-6.1 Sol Fast at xhigh); it starts helpers with `--parent-seat ‹its own id›`. Neither can start subagents.',
        ],
      },
      {
        name: '🍴 Quick fork worker · `--fork-self`',
        summary: 'One background call copies the Manager\'s whole conversation into a new top-level worker whose job is what was asked just '
          + 'before the call. The call creates a `🍴 Result · ‹title›` Anchor Point in the session Dock; the fork writes its result there, '
          + 'and its final message rings the Manager, the result\'s AP-ID first.',
        fields: [
          ['You run', 'A Manager, in its own turn: `oc.sh seat quick --fork-self --title "‹what›"` in the background (Claude Bash `run_in_background: true`; OpenCode `shell` with `background: true`). Optional `--variant`, `--model anthropic/…` (Claude only), `--doorbell none`. Refused for anyone but a Manager, past 65% of the Manager\'s context, or at 12 live forks.'],
          ['The prompt goes in', 'No socket and no job text: the conversation up to the call is the job, named by `--title`. The script finds its own call in the Manager\'s transcript and sends a fixed first message (`You are a FORK …`).'],
          ['The answer is taken from', 'What the fork writes into its 🍴 Result, below the call\'s one stub line. The bell prints only its final message.'],
          ['The answer lands', '`🍴 Result · ‹title›` in the Manager\'s session Dock, made by the call (its handle is on the start line); if that fails, the fork makes its own. It stays until curation.'],
          ['The doorbell carries', 'The call itself: it waits (`--max`, default 3,000 s) and rings when the fork stops, printing its final message up to 20,000 characters, the result\'s AP-ID on the first line. Exit 2: re-arm with the printed `oc.sh seat wait ‹id› --max 3000 --tail 20000`.'],
        ],
        more: [
          'A fork never forks, and launches nothing (only a forklift does). Code: `oc_seat.py` `start_manager_fork`, `fork_receipt`, `manager_fork_prompt`, `fork_doorbell`.',
        ],
      },
      {
        name: '🚜 Forklift · `--fork-self --forklift`',
        summary: 'The same one call with `--forklift`: the fork is the Manager for one launch. It checks quota, health and overlapping programs, '
          + 'then launches the quick or full program, or relays the request once to the Conductor that already owns the subject (its ROUTE: '
          + 'STEERED, WAITING or ASK DAN). It reports in a `🚜 Forklift · ‹title›` receipt.',
        fields: [
          ['You run', 'A Manager: `oc.sh seat quick --fork-self --forklift --title "‹what›" [--doorbell launch|program|none]`, in the background.'],
          ['The prompt goes in', 'No socket: the conversation up to the call (Dan\'s request and his go). The forklift writes the program\'s own records itself: `oc.sh quick` for a quick program, or a full program\'s seed, preflight, launch and Board row.'],
          ['The answer is taken from', 'Its receipt, filled in below the stub: the ROUTE line, the Purpose, root, ids and launch line, or the steer receipt or question for Dan. The bell prints its final message: the same report, the receipt\'s AP-ID first.'],
          ['The answer lands', '`🚜 Forklift · ‹title›` in the session Dock, made by the call (handle on the start line). The program it launches is an ordinary program.'],
          ['The doorbell carries', '`launch` (default): rings when the forklift ends, with its final message (up to 20,000 characters) and a `🚀 launched: ‹Conductor› · ‹root›` line; no single launched Conductor (STEERED, WAITING, ASK DAN, refused) rings exit 4. `program`: a quick program\'s bell then moves to its Conductor and rings when that stops (a full program rings at launch). `none`: nothing. Re-arm: `oc.sh seat wait --forklift ‹id› --max 3000`.'],
        ],
      },
      {
        name: '⚡ Quick program · `oc.sh quick`',
        summary: 'One command builds a program root, a `⚡ QUICK · ‹title›` job Anchor Point (its note is your job file, verbatim), the 📇 Card '
          + 'and a Conductor that owns the job. Workers write `## Result` into the job (later legs into new sockets); the Conductor records '
          + 'the newest in `quick_state` and the Card.',
        fields: [
          ['You run', '`oc.sh quick --parent "‹session Dock›" --title … --job FILE --route fresh|scouted|fork --authority … --purpose …`, in the background (a forklift runs it in its foreground). The fork route is for OpenCode Managers only (`--fork-from ses_…`).'],
          ['The prompt goes in', 'A file (`--job FILE`): the script creates the job AP from it and prints the root, the job, and the worker\'s and Conductor\'s ids. Fresh and fork routes start the worker at once; scouted, the Conductor prepares the prompt first.'],
          ['The answer is taken from', 'The worker\'s `## Result` in its socket. The Conductor points `quick_state.result` at the newest and writes the Card\'s Result.'],
          ['The answer lands', 'Under the new program root, for good: the job and leg sockets, `quick_state`, the 📇 Card.'],
          ['The doorbell carries', 'Yours to arm: `oc.sh seat wait ‹Conductor id› --max 3000` in the background. It rings when the Conductor stops, with its final message (20,000 characters for a Manager\'s wait) and `📌 result [ap:…] · quick_state ‹state› · program [ap:ROOT]`.'],
        ],
        more: [
          'A worker asks its Conductor with `oc.sh ask "[ap:PROG]"`; the Conductor asks the Manager with `oc.sh steer --manager --asks`. Code: `oc_quick.py`; the bell\'s result line `oc_seat.py` `quick_result`.',
        ],
      },
      {
        name: '🧭 Program worker · `oc.sh seat dispatch`',
        summary: 'A Conductor writes a socket, then starts a fresh worker on its program\'s cast agent. The worker reads the Primary Worker '
          + 'Clause, then the socket, and writes its Result there; the Conductor collects it with `seat wait`.',
        fields: [
          ['You run', 'A Conductor: `oc.sh seat dispatch --agent ‹cast agent› --socket "[ap:S]" --program "[ap:PROG]" [--lead] --no-wait`, then `oc.sh seat wait ‹id›`.'],
          ['The prompt goes in', 'The socket, written by the Conductor before the call. The first message is fixed: read the Primary Worker Clause, then the socket, and follow it exactly.'],
          ['The answer is taken from', 'The Result the worker writes into the socket. `seat wait` prints the final message\'s last 1,500 characters.'],
          ['The answer lands', 'In the socket, under the program.'],
          ['The doorbell carries', 'The Conductor\'s own `seat wait`: a top-level session sends no notice.'],
        ],
      },
      {
        name: '↩ Follow-up to a finished seat · `oc.sh seat resume`',
        summary: 'Sends an idle seat a follow-up in its own conversation, pointing it at a new socket (or the same one, for an interrupted piece): '
          + 'its earlier work stays in context. Refused for a busy seat, and for one at or past its context target.',
        fields: [
          ['You run', 'Whoever owns the seat, usually its Conductor: `oc.sh seat resume ‹id› --socket "[ap:NEXT]" [--no-wait]`.'],
          ['The prompt goes in', 'The socket you name, written by you. The message is fixed: `FOLLOW-UP from your conductor …`, then read that socket and follow it.'],
          ['The answer is taken from', 'The Result the seat writes into that socket. The wait prints only the follow-up\'s final message (last 1,500 characters).'],
          ['The answer lands', 'In the socket you named.'],
          ['The doorbell carries', 'Without `--no-wait` the call itself waits (540 s); otherwise your own `seat wait`.'],
        ],
      },
      {
        name: '💬 Ask · `oc.sh ask`',
        summary: 'Sends one question, once, labelled with who asks, and waits for the answer itself. An idle agent: every reply text of the '
          + 'turn the question starts, joined, the last marked final. A busy agent: its first reply. The answer is printed whole and also '
          + 'written into a `💬 Q&A` Anchor Point the script creates.',
        fields: [
          ['You run', 'Anyone with a shell: `oc.sh ask ‹cc-… | ses_… | "[ap:SOCKET]" | "[ap:PROG]"› [--max 540] <<\'EOF\'` … `EOF`. A busy target or a slow answer: in the background with `--max 3000`.'],
          ['Who can be asked', 'Any live session that is not a Manager conversation: a quick worker, helper, fork or forklift, finished ones included (an idle one is asked at once; a Claude seat whose process ended is resumed, same id), a program worker, a Conductor (`"[ap:PROG]"` means its current Conductor), any `cc-…` or `ses_…` id. A socket handle means its newest session. Refused, nothing sent: a Manager (Managers reach each other, and Conductors and workers reach a Manager, with `oc.sh steer --manager --asks`); a conversation already trimmed to History; a Claude seat whose ownership is unknown; a Claude `manager-quick` child (it has no id).'],
          ['Who can ask', 'Anyone; the label comes from the asker\'s own session, never a flag. A Manager, or a terminal: `Dan\'s question (relayed by Manager-Session-NNN).` Anyone else: `Question from ‹Conductor -NNN of [ap:P] · worker on [ap:S] · session …› (not Dan).` A worker asks its Conductor with `oc.sh ask "[ap:PROG]"`.'],
          ['The prompt goes in', 'The question on stdin (a quoted heredoc) or `--file F`. The script adds fixed words: answer in chat, the whole answer in your first reply text, change nothing. No socket; the caller writes no Anchor Point.'],
          ['The answer is taken from', 'Idle target (or a Claude session whose turn has closed while it waits on background tasks): the script reads the transcript after the question and takes **every** reply text of that turn, oldest first, the earlier ones under *Written along the way* and the last under *Final reply*. Busy target (mid-turn): the **first** reply after the question reached it; what follows is its job.'],
          ['The answer lands', '**Both** places. Printed whole in the tool call\'s output (over 40 KB: its first 4,000 characters, and the whole answer in a file under `oc-scratch/opencode-companion/ask/`, path printed). And in a new `💬 Q&A · ‹first words›` Anchor Point the script creates the moment the question is sent (marked ⏳ waiting, filled in with the answer): under the asker\'s socket, else a fork\'s own 🍴 Result, else the target\'s socket, else (a program asked) its 📁 Working notes (else its root), else the asking Manager\'s session Dock. The last line names it: `💬 Q&A recorded under … → [ap:…]`. `--no-record` writes none.'],
          ['The doorbell carries', 'The call\'s own end: run in the background, it wakes you with the whole answer in its output. At once it prints `📨 sent … re-attach: oc.sh ask ‹id› --wait-on ‹receipt›`. Exit 0 answered · 2 not yet (run the `--wait-on` line, never resend) · 4 refused or needs attention · 5 unknown.'],
        ],
        more: [
          'A Manager asking someone inside a program also gets a one-line `💬 Q&A pointer` in its session Dock. A `--wait-on` after trimming reads the question and its first reply from History. Code: `scripts/oc_ask.py` (`ask`, `claude_answer`, `wait_opencode`, `qa_home`).',
        ],
      },
      {
        name: '💥 Compact boom · `oc.sh view`',
        summary: 'One line per program active in the last 48 hours, and per running Manager job: running first, then the ones that need you '
          + '(with the first Owed item from the 📇 Card), then the ten newest finished. Idle Manager jobs are only a count (`--all` lists '
          + 'them). No model call, no question, nothing written.',
        fields: [
          ['You run', 'Anyone: `oc.sh view` (`--since 6h`, `--all`, `--records`, `--running`, `--recent N`). In the foreground: it takes seconds.'],
          ['The prompt goes in', 'None.'],
          ['The answer is taken from', 'No agent answers: the list comes from the servers\' session states, the registries and the 📇 Cards.'],
          ['The answer lands', 'Only in the command\'s output.'],
          ['The doorbell carries', 'Nothing to wait for.'],
        ],
      },
      {
        name: '💥 Verbose boom · `oc.sh view -v`, with or without a question',
        summary: 'For each running or needs-you program (or the one named): its Card, the Conductors\' newest words, and an account written by '
          + 'one sealed Claude call (default Opus 5.5 at high). No question: the program\'s standing account. A question gets its own account, '
          + 'always built fresh. The account lives in the boom\'s disk cache; the command prints it.',
        fields: [
          ['You run', '`oc.sh view -v`, or `oc.sh view "[ap:PROG]" -v`. A question: `--hint "…"`, `--hint-file PATH`, or `--hint-file -` with a heredoc on stdin; `--wait 3000` to get the answer in this call. A Manager runs it in the background (its own foreground wait stops at 30 s).'],
          ['The prompt goes in', 'Your question, by flag or on stdin; no socket. The boom assembles the writer\'s prompt itself: the whole program up to about 300K tokens, else a gatherer (Grok 4.7) selects about 450K; never over 700K. A follow-up ("following up on that …") gets its earlier questions and their answers attached (one small selector call reads your last 10); `--standalone` skips that.'],
          ['The answer is taken from', 'The sealed writer\'s one reply is the account. (Its evidence includes every assistant message of each Conductor round, but the answer is that single reply.)'],
          ['The answer lands', 'The disk cache, `~/.local/state/opencode-companion/view-summaries/v2/`, kept while it is used and swept seven days after its last use (the standing account stays), and the command\'s output. No Anchor Point holds the account.'],
          ['The doorbell carries', 'With `--wait`: the call returns with the finished account in its output; past the wait, exit 2 and a `--wait-on RUN` line (run it again; never resend). Without `--wait` (text mode only: never with `--wait` or `--json`), while a build is pending, it creates a `⏳ Boom wait · ‹program›` marker in the caller\'s Manager-Session Dock (it never holds the account) and prints `🛎️ … oc.sh seat wait --socket "[ap:MARKER]" --max 3000`; when that rings, rerun the same view (no `--refresh`) to read the account.'],
        ],
        more: [
          'The cached account shows at once, with the last hour\'s Conductor messages appended in whole rounds, while a new one is built behind it. `--refresh` forces a rebuild; a failed build waits an hour before the next automatic try. Code: `oc_view_summary.py` `summarize_rows`, `oc_view_run.py` `observe`, `attach_marker`.',
        ],
      },
      {
        name: '💥 Named-program boom · `oc.sh view "[ap:PROG]"`',
        summary: 'One program\'s registry, ConductorState (a quick program: its policy and `quick_state`), its last three Conductors with their '
          + 'closing words, and its workers. By default it also pushes the Navigator\'s human accounts (every human account, if it has none yet) '
          + 'into the Markdown modal\'s BOOM tab.',
        fields: [
          ['You run', '`oc.sh view "[ap:PROG]"` (`--conductors N`, `--finished K`, `--workers …`, `--modal navigator|human|all|tags`, `--no-modal`). Add `-v` for the written account (the entry above).'],
          ['The prompt goes in', 'None.'],
          ['The answer is taken from', 'Straight from the records: an older Conductor\'s last assistant text of the turn running when its successor was created; the current Conductor\'s ten newest first-line messages; each worker\'s human account, else its last assistant text.'],
          ['The answer lands', 'The command\'s output, and the Workflowy Markdown modal\'s BOOM tab (rewritten at each push). No new node is written.'],
          ['The doorbell carries', 'Nothing to wait for.'],
        ],
      },
      {
        name: '🔬 Research boom · `--research`',
        summary: 'The verbose boom, but the build it starts always uses the gatherer (a visible quick seat) even on a small program, and the '
          + 'answer is also published, byte-exact, to a new `🔬 Boom research · ‹program›` Anchor Point in the caller\'s Manager-Session Dock. Same account and '
          + 'cache key as without it.',
        fields: [
          ['You run', '`oc.sh view "[ap:PROG]" --research` (it implies `-v`; with `--hint…`, `--wait`, `--research-agent AGENT`, `--no-chinese`). A Manager: in the background.'],
          ['The prompt goes in', 'Your question, as for the verbose boom. The script creates the answer AP and, under it, the gatherer\'s socket with its brief (select the evidence, never answer).'],
          ['The answer is taken from', 'The sealed writer\'s one reply; the gatherer only selects.'],
          ['The answer lands', 'Appended once, byte-exact, to the answer AP (`## Boom account · ‹run›`, who wrote it and when, then the account), followed by a `## Boom update ready` marker that `seat wait --socket` reads; also in the disk cache and the output. One answer AP per build: an answer already cached starts no gatherer and makes no new AP.'],
          ['The doorbell carries', '`--wait` as for the verbose boom. Without it, the `🛎️` line names the answer AP: `oc.sh seat wait --socket "[ap:ANSWER]" --max 3000` rings once the answer is published there.'],
        ],
      },
      {
        name: '🔎 Find a program · `oc.sh view --find`',
        summary: 'Describe a program of any age; a finder seat (DeepSeek on OpenCode Go) reads a local index of every program and names zero, one '
          + 'or a few, each with why it matches and what to run next. The same question within the hour is answered from the stored result.',
        fields: [
          ['You run', '`oc.sh view --find "…"` (`--find -` reads stdin; `--find-agent AGENT`, `--since 30d`, `--refresh`). A Manager: in the background.'],
          ['The prompt goes in', 'Your words. The script writes the index and the fixed finder prompt into a new `🔎 Boom find · ‹question›` socket in your session Dock and starts the finder on it.'],
          ['The answer is taken from', 'The finder writes `match [ap:CORE] · why` lines to an answer file; the script renders each match from the index.'],
          ['The answer lands', 'The command\'s output; the result is kept locally (reused for an hour, swept after a week). The socket holds the prompt, not the answer.'],
          ['The doorbell carries', 'The call waits itself (`--wait`, default 540 s); past it, exit 2 and a `--wait-on find-…` line to run again.'],
        ],
      },
      {
        name: '🍴 Fork boom',
        summary: 'A quick fork worker titled `Boom · ‹what›` whose job is the boom: it runs the verbose boom with your question (or one taken from '
          + 'the conversation) and `--wait`, then appends the final output once, byte-exact, to its own 🍴 Result. So the account exists twice: '
          + 'in the boom\'s disk cache and in that Anchor Point.',
        fields: [
          ['You run', 'The Manager, on "fork boom": `oc.sh seat quick --fork-self --title "Boom · ‹what›"` in the background.'],
          ['The prompt goes in', 'No socket: Dan\'s question, else the conversation. The fork passes it on stdin (`--hint-file -`) with `--wait 540 --no-modal`, in its own foreground; on exit 2 it runs the printed `--wait-on` line.'],
          ['The answer is taken from', 'The boom\'s sealed writer (its one reply). The fork copies the view\'s output file; it does not paraphrase it.'],
          ['The answer lands', 'Appended to `🍴 Result · Boom · ‹what›` with `node.append_note` and `text_file`, byte-exact; and in the disk cache.'],
          ['The doorbell carries', 'The fork call\'s ring: the fork\'s final message (up to 20,000 characters: the Result\'s AP-ID first, then what stood out), not necessarily the whole account.'],
        ],
        more: [
          'Yes, the copy is deliberate: the Anchor Point is what outlives the cache\'s seven-day sweep. The byte-exact append is the fork\'s instruction (the Manager\'s own system prompt, `claude_headless/manager.py`, and THE BOOM [ap:2BZ6DY]); no script enforces it. With no question to draw on, the Manager just runs a plain boom itself, in the background. The fork itself is an ordinary `--fork-self`.',
        ],
      },
      {
        name: '📱 The App\'s 💥 Boom pane',
        summary: 'View ⋯ → 💥 Boom, on the desktop or `/m`: the NOW list as cards; tap a program for its standing account, Card, Conductors\' latest '
          + 'words, busy sessions and records. The server runs `oc.sh view --json` underneath. No question box yet.',
        fields: [
          ['You run', 'Dan, in the App. The server (`boom_bridge.py`) runs `oc.sh view --json [--since …] [--all]` for the list and `oc.sh view --json -v "[ap:PROG]"` for a program.'],
          ['The prompt goes in', 'None: no question, no research, no socket.'],
          ['The answer is taken from', 'The program\'s standing account from the boom\'s cache (the sealed writer\'s reply), as JSON.'],
          ['The answer lands', 'On screen. The server holds a program\'s payload in memory for 10 minutes (a program\'s ↻ skips that, and is not `--refresh`). JSON writes no Anchor Point.'],
          ['The doorbell carries', 'Nothing: the pane shows a snapshot; ↻ reads again.'],
        ],
      },
      {
        name: '📨 Steer · `oc.sh steer` (one way)',
        summary: 'Sends a message into a live session, labelled with its true sender (`Dan rules: …` only when a Manager relays Dan\'s ruling; '
          + 'otherwise `‹sender› writes: …` or `‹sender› rules: …`), and confirms delivery. Nothing comes back but the delivery receipt: a reply arrives later, as a steer from the other side.',
        fields: [
          ['You run', 'To a program\'s Conductor: `oc.sh steer "[ap:PROG]" --file steer.md --rules|--asks [--record] [--queue]`; to a worker, seat, fork or forklift: add `--sid ‹its id›`. To a Manager: `oc.sh steer --manager [NNN] --file … --asks`, from a Conductor, a worker or another Manager, under Dan\'s rules (a sub-session may steer the primary; one primary never steers another).'],
          ['The prompt goes in', '`--file F`, or `--file -` for stdin. No socket.'],
          ['The answer is taken from', 'Nothing: a steer collects no answer. Its label tells the receiver how to reply (`reply with oc.sh steer …`).'],
          ['The answer lands', 'The message lands in the target\'s conversation. `--record` adds a `📨 Steer · …` Anchor Point (tagged `#prog-steer--expand`): in the program\'s 📁 Working notes, under a worker\'s socket for a worker steer, in the target session\'s Dock for a Manager. A non-Manager\'s steer to a Manager is always recorded (a worker\'s under its own socket, a Conductor\'s in its program\'s 📁 Working notes) and capped at 1,500 characters (detail goes by handle).'],
          ['The doorbell carries', 'Nothing for you. The steer wakes an idle Conductor or Manager; an idle worker, seat, fork or forklift is refused unless `--force` (nobody awaits it). A busy target reads it at its next step (Claude: its next tool step). A reply comes as a new steer into your conversation; a quick Conductor waiting for the Manager\'s answer arms `oc.sh timer 30m` and ends its turn (its instructions). Exit 0 delivered or queued · 1 refused or not confirmed.'],
        ],
        more: [
          'Delivery is confirmed, not assumed: on OpenCode by the message id (in the history: delivered; in the inbox: pending); on Claude, queued then delivered, or acknowledged by Claude\'s own echo. `ask` is the call that waits for an answer; a steer never does. Code: `scripts/oc_steer.py`.',
        ],
      },
      {
        name: '🛎️ Doorbells: what wakes you, and what it carries',
        summary: 'A top-level session never notifies whoever started it: only a wait you started wakes you. It carries the final message\'s end, '
          + 'the whole answer, or a pointer. A native subagent is the exception: its completion notice is built in.',
        fields: [],
        more: [
          '- **`oc.sh seat wait ‹id›`:** rings when the session stops; the last 1,500 characters of its final message (a Manager\'s own wait: 20,000; `--tail N`). A stopped quick Conductor adds `📌 result [ap:…]`.',
          '- **`oc.sh seat wait --socket "[ap:JOB]"`:** the job on a socket: its newest session, by id; an OpenCode manager-quick child, by id; a Claude manager-quick child by reading the socket every 90 s until a `## Result` or PARTIAL holds still, then that section\'s last 1,500 characters (even for a Manager; exit 4 when no Result came and no Manager is left that could hold the child). A boom marker or research answer AP: when the account is ready or published; then rerun the view.',
          '- **A fork call** (`--fork-self`, in the background): the call is the doorbell; the fork\'s final message up to 20,000 characters, the result\'s AP-ID first. `--doorbell none`: nothing.',
          '- **A forklift call:** `--doorbell launch` (default) at its end, with its final message and the `🚀 launched` line; `program`: then on its quick program\'s Conductor; `none`. Re-arm: `oc.sh seat wait --forklift ‹id›`.',
          '- **`oc.sh ask`, `view … --wait`, `view --find`:** the call\'s own end, with the whole answer in its output (`ask` over 40 KB: the first 4,000 characters and a file path).',
          '- **A native subagent** (`Agent`, `subagent`): its completion notice, with the child\'s final reply.',
          '- **A steer:** no doorbell; the reply is a steer back.',
          '- **Exit codes, every wait:** 0 done · 1 no such session or socket · 2 still running (start the same wait again) · 4 needs attention · 5 UNKNOWN (never done) · 9 handed over to a newer Manager.',
        ],
      },
      {
        name: '🧰 Tool boom · planned, not built',
        summary: 'Designed in [ap:K6TV1T]: `--tools` would answer a boom question with a fresh quick seat that has tools, instead of the sealed '
          + 'writer. Nothing in the code uses it yet.',
        fields: [],
        more: [
          'As designed, it keeps only the seat\'s final reply as the account (texts written along the way are treated as working notes). Dan has asked for every assistant message of that turn to be captured instead ([ap:WDO8WZ] §1).',
        ],
      },
    ],
  }],
};
