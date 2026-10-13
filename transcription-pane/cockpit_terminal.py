"""Cockpit terminal relay: Claude Code's own screen in the launching terminal, and keys back.

Shows the private tmux pane as Claude Code draws it (dim placeholder text, and its cursor as a
highlighted block) and sends exactly the keys the human types. It never answers anything on its
own. Display and human key relay only: the automated input path (Arm & Send) stays in
claude_controller.py, so this file is outside the cockpit's build receipt and can change without
a re-qualification.
"""
import re
import subprocess
import textwrap
import time
import unicodedata
from pathlib import Path

STARTUP_DIALOG = re.compile(r"Enter to (confirm|continue|select)|Esc to (cancel|exit)|Press Enter|\(y/n\)", re.I)
# Enter is the word "enter", never an empty line: in a permission dialog Enter picks the
# highlighted answer (usually Yes), so a stray empty line only refreshes the screen.
RELAY_KEYS = {"enter": "Enter", "down": "Down", "up": "Up", "left": "Left",
              "right": "Right", "esc": "Escape", "escape": "Escape", "tab": "Tab", "space": "Space"}
# Real arrow keys typed at the relay prompt arrive as escape sequences; send them as those keys.
ARROWS = {"\x1b[A": "Up", "\x1b[B": "Down", "\x1b[C": "Right", "\x1b[D": "Left",
          "\x1bOA": "Up", "\x1bOB": "Down", "\x1bOC": "Right", "\x1bOD": "Left"}
ARROW_RUN = re.compile(r"(?:\x1b(?:\[|O)[ABCD])+")
RELAY_HELP = ("keys for Claude Code: enter · down · up · left · right (or your arrow keys) · a number or single "
              "letter · esc · a /command (typed as-is) · the word type, a space, then any text · an empty line "
              "just refreshes the screen")
LEAVE_TMUX = "leave this window: Ctrl+B, then D"
READING_HINT = ("(The highlighted block is Claude Code's cursor, where typing goes; dim text after ❯ is only "
                "a placeholder.)\n(Watching in a second window? Leave it with Ctrl+B, then D.)")
FRAME = "=" * 78
# A sentence ends at . ? ! : or ) followed by spaces and a capital, backtick, quote or bracket
# (never after a list number, "1. Yes"), or at a closing backtick followed by a capital or
# backtick. Spaces only (never \s): code spans are protected with no-break spaces, which \s
# would match.
SENTENCE = re.compile(r"(?<=[.?!:)])(?<![0-9]\.)[ ]+(?=[A-Z`(\"'])|(?<=`)[ ]+(?=[A-Z`])")
CODE = re.compile(r"`[^`]*`")
SGR = re.compile(r"\x1b\[[0-9;:]*m")


def readable(text, width=88):
    """A long one-line instruction as one sentence per line, wrapped. A `code span` (keys or text
    to type) is never split or wrapped, so it can be read and copied whole."""
    text = CODE.sub(lambda m: m.group().replace(" ", "\u00a0"), " ".join(text.split()))
    lines = []
    for sentence in SENTENCE.split(text):
        lines.append(textwrap.fill(sentence, width=width, subsequent_indent="  ",
                                   break_long_words=False, break_on_hyphens=False))
    return "\n".join(lines).replace("\u00a0", " ")


def run_tmux(argv):
    return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, shell=False, timeout=10)


def _width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def mark_cursor(line, column):
    """Draw the terminal cursor as a reverse-video cell at a display column, skipping colour codes."""
    out, col, i = [], 0, 0
    while i < len(line):
        code = SGR.match(line, i)
        if code:
            out.append(code.group())
            i = code.end()
            continue
        if col >= column:
            return "".join(out) + "\x1b[7m" + line[i] + "\x1b[27m" + line[i + 1:]
        out.append(line[i])
        col += _width(line[i])
        i += 1
    return "".join(out) + " " * max(0, column - col) + "\x1b[7m \x1b[27m"


def native_screen(meta, run=None, *, styled=False):
    """Claude Code's visible screen, trimmed: (lines, index of the first kept pane row)."""
    argv = ["tmux", "-S", meta["socket"], "capture-pane", "-p"] + (["-e"] if styled else []) + ["-t", meta["pane"]]
    lines = [line.rstrip() for line in (run or run_tmux)(argv).stdout.decode("utf-8", "replace").splitlines()]
    blank = lambda line: not SGR.sub("", line).strip()
    while lines and blank(lines[-1]):
        lines.pop()
    first = 0
    while first < len(lines) and blank(lines[first]):
        first += 1
    return lines[first:], first


def screen_text(meta, run=None):
    return "\n".join(native_screen(meta, run)[0])


def show_native_screen(meta, *, run=None, out=None, title="Claude Code's screen now"):
    out = out or print
    run = run or run_tmux
    try:
        lines, first = native_screen(meta, run, styled=True)
    except (OSError, subprocess.SubprocessError):
        out("(Claude Code's screen is unavailable)")
        return None
    try:
        x, y, visible = run(["tmux", "-S", meta["socket"], "display-message", "-p", "-t", meta["pane"],
                             "#{cursor_x} #{cursor_y} #{cursor_flag}"]).stdout.decode().split()
        if visible == "1" and 0 <= int(y) - first < len(lines):
            lines[int(y) - first] = mark_cursor(lines[int(y) - first], int(x))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass  # the screen without a cursor is still the screen
    out("\n" + FRAME + "\n==== START: " + title + "\n" + FRAME)
    out("\n".join(lines) + "\x1b[0m")
    out(FRAME + "\n==== END: " + title + "\n" + FRAME + "\n")
    return "\n".join(lines)


def relay_key(meta, answer, run=None):
    """Send one human-chosen key (or literal text) to Claude Code. False if it is not a key."""
    tmux = ["tmux", "-S", meta["socket"], "send-keys", "-t", meta["pane"]]
    if ARROW_RUN.fullmatch(answer.strip(" ")):
        (run or run_tmux)(tmux + [ARROWS[a] for a in re.findall(r"\x1b(?:\[|O)[ABCD]", answer)])
        return True
    word = answer.strip()
    if word.startswith("/") and len(word) > 1:
        keys = ["-l", word]  # a slash command is typed as-is; Enter stays a separate, deliberate key
    elif word.lower().startswith("type ") and len(word) > 5:
        keys = ["-l", word[5:]]
    elif word.isdigit() or (len(word) == 1 and word.isalpha()):
        keys = ["-l", word]  # a number or a single letter (a menu hotkey such as the picker's s)
    elif word.lower() in RELAY_KEYS:
        keys = [RELAY_KEYS[word.lower()]]
    else:
        return False
    (run or run_tmux)(tmux + keys)
    return True


# @beacon[
#   id=opc-pane@relay_startup_dialogs,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Startup question relay: until Claude Code reaches its prompt, show any blocking startup question (folder trust, first-run offers) in the launching terminal and send exactly the keys the human types; never answers on its own.,
# ]
def relay_startup_dialogs(meta, directory, *, run=None, ask=None, out=None, clock=time.monotonic, sleep=None,
                          limit=180):
    """Until Claude Code reaches its prompt (statusLine telemetry), show any startup question it
    asks (folder trust, first-run offers) in THIS terminal and send exactly the keys the human
    types. Never answers on its own; interactive launches only; no prompt exists yet.
    Returns how many times a question was shown."""
    out, ask, sleep = out or print, ask or input, sleep or time.sleep
    telemetry = Path(directory) / "telemetry.jsonl"
    deadline, shown = clock() + limit, 0
    while clock() < deadline:
        try:
            if telemetry.exists() and b'"statusLine"' in telemetry.read_bytes():
                return shown
            screen = screen_text(meta, run)
        except (OSError, subprocess.SubprocessError):
            return shown  # the native process went away; the launch's own checks report it
        if not STARTUP_DIALOG.search(screen):
            sleep(0.5)
            continue
        show_native_screen(meta, run=run, out=out, title="Claude Code is asking (its own screen)")
        if not shown:
            out("Answer here with " + RELAY_HELP + "; skip = leave it and answer in the terminal yourself")
        shown += 1
        answer = ask("Your key: ").strip()
        if answer.lower() == "skip":
            return shown
        if not answer:
            continue
        if not relay_key(meta, answer, run):
            out("Not a key I send: " + RELAY_HELP + ", or skip.")
            continue
        sleep(1.0)
    return shown


def attended_ask(meta, instruction, assertion, *, run=None, ask=None, out=None, sleep=None):
    """One attended qualification step in ONE terminal: Claude Code's current screen, the instruction,
    then the exact assertion (True), 'decline' (False), or keys relayed to Claude Code and re-shown."""
    out, ask, sleep = out or print, ask or input, sleep or time.sleep
    while True:
        show_native_screen(meta, run=run, out=out)
        out(READING_HINT + "\n")
        out(readable(instruction) + "\n")
        out("Your answer, one per line:\n  • " + assertion + "   once the step above is true\n  • decline   to stop\n  • "
            + readable(RELAY_HELP, width=84).replace("\n", "\n    "))
        answer = ask("> ").strip()
        if answer == assertion:
            return True
        if answer.lower() == "decline":
            return False
        if answer and not relay_key(meta, answer, run):
            out("Not the assertion and not a key; nothing was sent.")
        elif answer:
            sleep(1.0)
