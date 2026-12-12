#!/usr/bin/env python3
"""oc_pocock.py: Matt Pocock's own files for the HTML REPORT writer, copied with a fixed list of wording changes.

Four of his files are reference reading for the writer of an HTML REPORT (worker clause [ap:JMH50D]) on a code
subject or a built change: his HTML report format, his pull-request shape and his design vocabulary; the fourth is
his architecture review itself, in the language of Manager sessions and programs. This script copies them from the
plain clone of mattpocock/skills beside the other repositories into ``agents/pocock/`` with the changes in FILES,
and keeps them current:

    oc.sh pocock              rebuild agents/pocock/ at the pinned commit (after an edit to FILES)
    oc.sh pocock --check      exit 0 when the committed files equal a fresh build at the pin; 1 names what differs
    oc.sh pocock --fetch      fetch his newest version WITHOUT adopting it and say what adopting it would change
    oc.sh pocock --adopt      fetch, check, then adopt in one command: clone forward, rebuild, commit and push

Exit codes: 0 done (or, for --fetch, current or adoptable) · 1 a miss or a difference, nothing adopted or written ·
4 no clone, or the fetch failed. ``--offline`` skips reading our texts from Workflowy.

Hard guardrails, on the copied files only: every passage matches exactly once, every rename fires exactly as often
as stated, a cut section keeps its fingerprint, and no forbidden wording (ADR, GLOSSARY.md, the OS temp
directory, ...) survives. A miss stops the rebuild: nothing is adopted and the last good files stay.

BORROWED is different. It lists the sentences our own two texts (the clause [ap:JMH50D] and its guidance
[ap:GHP6FU], which live in Workflowy) take from him word for word, and it exists only to tell us when he rewords one
we still carry. It never fails or holds anything: a sentence he reworded is a notice for the Manager on duty, a
sentence our texts no longer carry is a notice that its line can go, and editing our own texts is never blocked.
The check reads our two texts from Workflowy when it can, and treats every listed sentence as carried when it cannot.

The weekly upgrade watch (oc_upgrade_watch.py, Sundays) runs :func:`weekly`. The files under agents/pocock/ are
generated and never hand-edited; the first line of each names its source and his commit, and his MIT licence is
copied beside them.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from published_source import stable_entry  # noqa: E402 — after the path line above

REPO = Path(__file__).resolve().parents[1]
UPSTREAM = Path('/mnt/e/__daniel347x/__Dan_Root/__repos/mattpocock-skills')
UPSTREAM_URL = 'https://github.com/mattpocock/skills'
OUT = REPO / 'agents' / 'pocock'
CANONICAL = object()   # adopt's "aim at the canonical development checkout" default (None still means "commit nothing")
MANIFEST = 'manifest.json'
LICENSE = 'LICENSE'
OUR_TEXTS = ('[ap:JMH50D]', '[ap:GHP6FU]')
"""The clause HTML REPORT and its guidance, in Workflowy: where the borrowed sentences are carried."""
COMMAND = 'bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh pocock'
ICA = 'skills/engineering/improve-codebase-architecture'

_FRONTMATTER = re.compile(r'\A---\r?\n.*?\r?\n---\r?\n', re.DOTALL)

# One entry per copied file:
#   source            the path inside his repository
#   strip_frontmatter drop his YAML header (name / description / disable-model-invocation): we load no skills
#   passages          (name, anchor, replacement): the anchor must match EXACTLY ONCE (apply_overrides)
#   renames           (old, new, count): must fire EXACTLY count times
#   cut               (name, heading, replacement, sha256): everything from the heading to the end of the file is
#                     replaced; the fingerprint of the dropped text makes a change inside it a failure too
FILES = {
    'HTML-REPORT.md': {
        'source': f'{ICA}/HTML-REPORT.md',
        'strip_frontmatter': False,
        'passages': (
            ('pages-folder',
             'The architectural review is rendered as a single self-contained HTML file in the OS temp directory.',
             'The report is rendered as a single self-contained HTML file in the pages folder your prompt names.'),
            ('title',
             '<title>Architecture review for {{repo name}}</title>',
             "<title>{{what the page is about, in the reader's words}}</title>"),
            ('mermaid-deterministic-ids',
             'mermaid.initialize({ startOnLoad: true, theme: "neutral", securityLevel: "loose" });',
             'mermaid.initialize({ startOnLoad: true, deterministicIds: true, theme: "neutral", '
             'securityLevel: "loose" });'),
            ('opening',
             'No introduction paragraph. Straight into the candidates.',
             "No introduction paragraph of its own: the report's opening (HTML REPORT, section 3) comes first, "
             'then straight into the candidates.'),
            ('recorded-decision-callout',
             '- **ADR callout** (if applicable): one line in an amber-tinted box.',
             '- **Recorded-decision callout** (if applicable): one line in an amber-tinted box, naming the '
             'Anchor Dock page or Field Notes line the candidate goes against.'),
        ),
        'renames': (
            ('the `/codebase-design` skill',
             'the `codebase-design` reference (CODEBASE-DESIGN.md, beside this file)', 2),
            ('the `/codebase-design` glossary', 'the `codebase-design` glossary', 1),
        ),
    },
    'ARCHITECTURE-REVIEW.md': {
        'source': f'{ICA}/SKILL.md',
        'strip_frontmatter': True,
        'passages': (
            ('this-review',
             "This command is _informed_ by the project's domain model",
             "This review is _informed_ by the project's domain model"),
            ('vocabulary-by-file',
             '- Call the Skill tool with "codebase-design" for the architecture vocabulary',
             '- Read the codebase-design reference (CODEBASE-DESIGN.md, beside this file) for the architecture '
             'vocabulary'),
            ('glossary-and-decisions',
             '- The domain language in `GLOSSARY.md` gives names to good seams; ADRs in `docs/adr/` record '
             'decisions this command should not re-litigate.',
             "- The domain language in the project's glossary Dock gives names to good seams; the project's "
             'Anchor Docks (its documentation and Field Notes, reached through its Project Map) record decisions '
             'this review should not re-litigate.'),
            ('direction-from-the-prompt',
             '- If the user named a direction (a module, a subsystem, a pain point), take it, and skip the '
             'inference below.',
             '- If your prompt names a direction (a module, a subsystem, a pain point), take it, and skip the '
             'inference below.'),
            ('read-first',
             "Read the project's domain glossary (`GLOSSARY.md`) and any ADRs in the area you're touching first.",
             "Read the project's glossary Dock, and the documentation and Field Notes for the area you're "
             'touching, first: the Project Map says where they are.'),
            ('helper',
             'Then spawn a sub-agent with a fresh context window to walk the codebase.',
             'Then start a helper with a fresh context window to walk the codebase.'),
            ('where-the-page-goes',
             'Write a self-contained HTML file to the OS temp directory so nothing lands in the repo. Resolve '
             'the temp dir from `$TMPDIR`, falling back to `/tmp` (or `%TEMP%` on Windows), and write to '
             '`<tmpdir>/architecture-review-<timestamp>.html` so each run gets a fresh file. Open it for the '
             'user (`xdg-open <path>` on Linux, `open <path>` on macOS, `start <path>` on Windows) and tell '
             'them the absolute path.',
             'Write a self-contained HTML file to the pages folder your prompt names, so nothing lands in the '
             'repo, as `architecture-review-<what>-<date>.html`, so each run gets a fresh file. Check that its '
             'address answers, then give the reader the address. Never open a browser window.'),
            ('vocabulary-rule',
             '**Use GLOSSARY.md vocabulary for the domain, and the `/codebase-design` vocabulary for the '
             'architecture.** If `GLOSSARY.md` defines "Order,"',
             "**Use the glossary Dock's vocabulary for the domain, and the `codebase-design` vocabulary for the "
             'architecture.** If the glossary defines "Order,"'),
            ('recorded-decisions',
             '**ADR conflicts**: if a candidate contradicts an existing ADR, only surface it when the friction '
             'is real enough to warrant revisiting the ADR. Mark it clearly in the card (e.g. a warning callout: '
             '_"contradicts ADR-0007, but worth reopening because…"_). Don\'t list every theoretical refactor '
             'an ADR forbids.',
             "**Recorded decisions**: if a candidate goes against a decision recorded in the project's Anchor "
             'Docks, only surface it when the friction is real enough to warrant revisiting that decision. Mark '
             'it clearly in the card (e.g. a warning callout: _"goes against ‹the page\'s name›, but worth '
             'reopening because…"_). Don\'t list every theoretical refactor a recorded decision forbids.'),
            ('question-in-the-result',
             'Do NOT propose interfaces yet. After the file is written, ask the user: "Which of these would you '
             'like to explore?"',
             'Do NOT propose interfaces yet. After the file is written, end your Result with the page\'s address '
             'and one question for Dan: "Which of these would you like to explore?"'),
        ),
        'renames': (),
        'cut': ('after-the-report',
                '### 3. Grilling loop',
                '### 3. After the report\n\nStop here. Dan picks a candidate; working through it (its constraints, '
                'what sits behind the seam, which tests survive) is a quick program of its own, started on his '
                'word.\n',
                '1afef5201c38fed0c7c7b9f3152e98e47aba02c1b3c40a63c7d75dad91611c6a'),
    },
    'PR.md': {
        'source': 'skills/engineering/pr/SKILL.md',
        'strip_frontmatter': True,
        'passages': (
            ('glossary',
             "Skip all preambles and keep prose brief. Use the user's domain language from `GLOSSARY.md`.",
             "Skip all preambles and keep prose brief. Use the reader's own words, and the project's glossary "
             'Dock for its terms.'),
        ),
        'renames': (),
    },
    'CODEBASE-DESIGN.md': {
        'source': 'skills/engineering/codebase-design/SKILL.md',
        'strip_frontmatter': True,
        'passages': (),
        'renames': (),
        'cut': ('going-deeper',
                '## Going deeper',
                "## Going deeper\n\nPocock's two further pages, on deepening a cluster of shallow modules and on "
                'designing an interface twice, are in his repository under `skills/engineering/codebase-design/`.\n',
                '3f9c00cfb523ed93f45a9e39f8d2663518c8287e81d4f67385bd034fc3cde039'),
    },
}

FORBIDDEN = (
    ('ADR', re.compile(r'\bADRs?\b')),
    ('GLOSSARY.md / GLOSSARY-MAP.md', re.compile(r'GLOSSARY(?:-MAP)?\.md')),
    ('docs/adr', re.compile(r'docs/adr')),
    ('the OS temp directory', re.compile(r'OS temp|\$TMPDIR|%TEMP%')),
    ('opening a browser', re.compile(r'xdg-open')),
    ('the Skill tool', re.compile(r'Skill tool')),
    ('a slash command', re.compile(r'`/(?:codebase-design|grilling|domain-modeling|setup-matt-pocock-skills)`')),
    ('sub-agents', re.compile(r'sub-?agent', re.IGNORECASE)),
)
"""Upstream-only wording that must not survive in a copied file an agent of ours reads as instruction."""

BORROWED = (
    (f'{ICA}/HTML-REPORT.md', 'The diagrams carry the weight.'),
    (f'{ICA}/HTML-REPORT.md', "Mix the two: don't lean on Mermaid for everything, it'll start to look generic."),
    (f'{ICA}/HTML-REPORT.md', 'If the diagram needs a paragraph to be understood, redraw the diagram.'),
    (f'{ICA}/HTML-REPORT.md', "Don't make every diagram look the same. Variety is part of the point."),
    (f'{ICA}/HTML-REPORT.md', 'Lean editorial, not corporate-dashboard.'),
    (f'{ICA}/HTML-REPORT.md', 'If a sentence could be a bullet, make it a bullet. If a bullet could be cut, cut it.'),
    (f'{ICA}/HTML-REPORT.md', 'No hedging, no throat-clearing'),
    (f'{ICA}/SKILL.md', 'Be visual.'),
    ('skills/engineering/pr/SKILL.md', 'Pick the smallest view that makes the key point clear.'),
    ('skills/engineering/pr/SKILL.md', 'Place each visual next to the short text it supports.'),
    ('skills/engineering/pr/SKILL.md', 'You may use one of these, you may use several, it is unlikely you will use '
                                       "all of them. Use your judgement and don't overwhelm the user."),
    ('skills/engineering/pr/SKILL.md', 'Show a before and after.'),
    ('skills/engineering/to-spec/SKILL.md', 'As an <actor>, I want a <feature>, so that <benefit>'),
    ('skills/engineering/to-spec/SKILL.md', "from the user's perspective"),
    ('skills/engineering/prototype/LOGIC.md', 'Every label is in **domain language**, not code'),
    ('skills/engineering/prototype/LOGIC.md',
     'the happy path, a tricky edge case, an attempt at something that should be illegal'),
    ('skills/engineering/prototype/LOGIC.md',
     'Keep it beautiful but restrained: clean typography, generous spacing, one accent colour.'),
    ('skills/productivity/teach/SKILL.md', 'Think Tufte.'),
    ('skills/productivity/teach/RESOURCES-FORMAT.md', 'A bare link is useless in three months.'),
    ('skills/engineering/wayfinder/SKILL.md', 'refer to it by that name, never by a bare id, number, or slug'),
    ('skills/engineering/wayfinder/SKILL.md', 'names read at a glance'),
    ('skills/engineering/wayfinder/SKILL.md', 'The map is an **index**, not a store.'),
    ('skills/in-progress/writing-shape/SKILL.md',
     'the reader either walked in knowing it or met it in an earlier block'),
    ('skills/engineering/research/SKILL.md', 'put it somewhere sensible and say where'),
    ('skills/engineering/research/SKILL.md', 'Follow every claim back to the source that owns it.'),
    ('skills/in-progress/chief-of-staff/SKILL.md', 'lead with the outcome and anything they must decide'),
    ('skills/engineering/domain-modeling/GLOSSARY-FORMAT.md', 'Define what it IS, not what it does.'),
    ('skills/productivity/handoff/SKILL.md', 'Redact any sensitive information'),
    ('.agents/writing-docs.md', 'the count stays honest to the evidence'),
    ('.agents/writing-docs.md', 'Branches go in a table or a list, never in a paragraph.'),
    ('skills/engineering/setup-matt-pocock-skills/SKILL.md',
     'Lead each section with the recommended answer so the user can accept it in a word.'),
    ('skills/productivity/grilling/SKILL.md', 'Word each question so "yes" accepts your recommended answer.'),
    ('skills/in-progress/loop-me/SKILL.md', 'The user reads a brief, not a draft.'),
)
"""(his file, the sentence) for every sentence our two texts carry word for word. Ours to edit: add, reword or drop a
line whenever our texts change. A line only tells; it never fails anything."""


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode('utf-8') if isinstance(data, str) else data).hexdigest()


def git(upstream: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(['git', '-C', str(upstream), *args], capture_output=True, timeout=timeout)


def resolve(upstream: Path, ref: str) -> str | None:
    """The full commit id of a ref in the clone, or None."""
    done = git(upstream, 'rev-parse', '--verify', '--quiet', f'{ref}^{{commit}}')
    if done.returncode != 0:
        return None
    return done.stdout.decode().strip() or None


def reader(upstream: Path, commit: str):
    """read(path) -> his file's text at that commit, or None when it does not exist there."""
    def read(path: str) -> str | None:
        done = git(upstream, 'show', f'{commit}:{path}')
        return done.stdout.decode('utf-8') if done.returncode == 0 else None
    return read


def _apply_passages(text: str, passages: tuple, *, what: str,
                    path: Path) -> tuple[str, list[str], list[str], list[str]]:
    """(text, applied names, skipped names, drift warnings) for one copied file's passages.

    Every anchor must match exactly once: an anchor that is missing or repeated (his file drifted) skips only that
    passage with a warning, and every other passage still applies. This script carries its own tiny matcher so the
    Pocock files never import a prompt composer."""
    applied: list[str] = []
    skipped: list[str] = []
    drift: list[str] = []
    for name, anchor, replacement in passages:
        found = text.count(anchor)
        if found != 1:
            skipped.append(name)
            drift.append(f'DOCTRINE DRIFT: the {what} passage {name!r} was skipped: its anchor must match exactly '
                         f'once in {path} (found {found}).')
            continue
        text = text.replace(anchor, replacement, 1)
        applied.append(name)
    return text, applied, skipped, drift


def adapt_file(name: str, spec: dict, raw: str) -> tuple[str, list[str], dict]:
    """(adapted text, problems, facts) for one copied file. Every miss is a problem: a hard guardrail."""
    problems: list[str] = []
    text = raw
    if spec.get('strip_frontmatter'):
        match = _FRONTMATTER.match(text)
        if match is None:
            problems.append(f'{name}: {spec["source"]} has no YAML header to drop')
        else:
            text = text[match.end():].lstrip('\n')
    passages = tuple(spec.get('passages', ()))
    text, applied, skipped, _drift = _apply_passages(text, passages, what=name, path=Path(spec['source']))
    for label in skipped:
        anchor = next(a for n, a, _ in passages if n == label)
        problems.append(f'{name}: passage {label!r} must match exactly once in {spec["source"]}, '
                        f'found {text.count(anchor)}')
    fired = len(applied)
    for old, new, count in spec.get('renames', ()):
        found = text.count(old)
        if found != count:
            problems.append(f'{name}: rename {old!r} must fire exactly {count} time(s), found {found}')
            continue
        text = text.replace(old, new)
        fired += found
    if spec.get('cut'):
        label, heading, replacement, expected = spec['cut']
        found = text.count(heading)
        if found != 1:
            problems.append(f'{name}: cut {label!r}: its heading {heading!r} must match exactly once, found {found}')
        else:
            at = text.index(heading)
            dropped = sha256(text[at:])
            if dropped != expected:
                problems.append(f'{name}: cut {label!r}: the text it drops changed upstream (sha256 {dropped}, '
                                f'expected {expected}): read it, then update the fingerprint')
            text = text[:at] + replacement
            fired += 1
    for label, pattern in FORBIDDEN:
        for match in pattern.finditer(text):
            line = text.count('\n', 0, match.start()) + 1
            problems.append(f'{name}: forbidden wording survives ({label}) at line {line}: {match.group(0)!r}')
    raw_lines, new_lines = raw.splitlines(), text.splitlines()
    kept = sum(block.size for block in
               difflib.SequenceMatcher(a=raw_lines, b=new_lines, autojunk=False).get_matching_blocks())
    return text, problems, {'changes': fired, 'upstream_lines': len(raw_lines), 'kept_verbatim': kept}


def banner(source: str, commit: str) -> str:
    return (f"<!-- GENERATED by scripts/oc_pocock.py, never hand-edited: Matt Pocock's {source} "
            f'(mattpocock/skills@{commit[:7]}, MIT licence: LICENSE beside this file) with our fixed wording '
            'changes. -->\n\n')


# @beacon[
#   id=oc-pocock@build,
#   slice_labels=opc-basic,opc-agents-prompts,
#   kind=ast,
#   comment=The copied files at one commit of Pocock's repository: FILES applied through a self-contained exact-once passage matcher (never a prompt composer import) plus exact-count renames, fingerprinted cuts and the forbidden-wording scan; every miss is a problem and the build is then unusable. His LICENSE is copied unchanged. Writes nothing.,
# ]
def build(read, commit: str, files: dict = FILES) -> dict:
    """{'outputs': {name: text}, 'manifest': dict, 'problems': [...], 'facts': {name: {...}}} at one commit of his.

    ``read(path)`` returns his file's text at that commit (``reader``). Writes nothing."""
    outputs, problems, facts, entries = {}, [], {}, {}
    for name, spec in files.items():
        raw = read(spec['source'])
        if raw is None:
            problems.append(f'{name}: {spec["source"]} no longer exists in his repository')
            continue
        text, missed, facts[name] = adapt_file(name, spec, raw)
        problems += missed
        outputs[name] = banner(spec['source'], commit) + text
        entries[name] = {'source': spec['source'], 'source_sha256': sha256(raw),
                         'changes': facts[name]['changes'], 'sha256': sha256(outputs[name])}
    licence = read(LICENSE)
    if licence is None:
        problems.append('LICENSE: his repository no longer has a LICENSE file: read it before copying anything')
    else:
        outputs[LICENSE] = licence
        entries[LICENSE] = {'source': LICENSE, 'source_sha256': sha256(licence), 'changes': 0,
                            'sha256': sha256(licence)}
    manifest = {'generated_by': 'scripts/oc_pocock.py (oc.sh pocock); never hand-edited',
                'upstream': UPSTREAM_URL, 'commit': commit, 'files': entries}
    return {'outputs': outputs, 'manifest': manifest, 'problems': problems, 'facts': facts}


def borrowed_notices(read, texts: str | None, borrowed=BORROWED) -> list[dict]:
    """Notices, never problems. ``texts`` is our two texts as read (None: unreadable, so every sentence counts as
    carried). kind 'reworded': he no longer has a sentence we carry; 'gone': its file is gone from his repository;
    'dropped': our texts no longer carry it, so its line in BORROWED can go."""
    notices, cache = [], {}
    for source, sentence in borrowed:
        if texts is not None and sentence not in texts:
            notices.append({'kind': 'dropped', 'source': source, 'sentence': sentence})
            continue
        if source not in cache:
            cache[source] = read(source)
        his = cache[source]
        if his is None:
            notices.append({'kind': 'gone', 'source': source, 'sentence': sentence})
        elif sentence not in his:
            closest = difflib.get_close_matches(sentence, [line.strip() for line in his.splitlines()], n=1, cutoff=0.5)
            notices.append({'kind': 'reworded', 'source': source, 'sentence': sentence,
                            'closest': closest[0] if closest else None})
    return notices


def notice_line(notice: dict) -> str:
    kind, source, ours = notice['kind'], notice['source'], notice['sentence']
    if kind == 'dropped':
        return f'our texts no longer carry «{ours}» ({source}): its line in BORROWED can go'
    if kind == 'gone':
        return (f'{source} is gone from his repository; our sentence «{ours}» stays ours: drop its line from '
                'BORROWED')
    closest = f'his closest line now: «{notice["closest"]}»' if notice.get('closest') else 'no close line remains'
    return (f'he reworded a sentence our HTML REPORT texts carry ({source}): ours «{ours}»; {closest}. Follow him '
            '(our text and its BORROWED line) or keep ours (drop the line): the choice is Dan\'s, and nothing waits '
            'on it')


def read_our_texts(seconds: float = 60) -> tuple[str | None, str | None]:
    """(our two texts joined, None) from Workflowy, or (None, why) when they cannot be read."""
    try:
        import oc_common

        async def work():
            async with oc_common.WorkflowyHTTP() as wf:
                return [await wf.read_note_text(handle) for handle in OUR_TEXTS]
        notes = oc_common.run_bounded(work, seconds)
    except Exception as error:  # noqa: BLE001: unreadable texts only widen the notices, never fail them
        return None, f'{type(error).__name__}: {error}'[:300]
    if not all('HTML REPORT' in (note or '') for note in notes):
        return None, 'a read did not return the HTML REPORT page'
    return '\n'.join(notes), None


def committed(out: Path) -> dict | None:
    path = out / MANIFEST
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None


def changed_sources(manifest: dict | None, result: dict) -> list[str]:
    """The copied files whose source (or LICENSE) differs from the committed manifest's."""
    old = (manifest or {}).get('files', {})
    new = result['manifest']['files']
    return sorted(name for name in set(old) | set(new)
                  if old.get(name, {}).get('source_sha256') != new.get(name, {}).get('source_sha256'))


def write(out: Path, result: dict) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in result['outputs'].items():
        (out / name).write_text(text, encoding='utf-8', newline='\n')
        written.append(out / name)
    (out / MANIFEST).write_text(json.dumps(result['manifest'], indent=2) + '\n', encoding='utf-8', newline='\n')
    return written + [out / MANIFEST]


def differences(out: Path, result: dict) -> list[str]:
    """How the committed folder differs from a fresh build (empty: current)."""
    found = []
    expected = dict(result['outputs'], **{MANIFEST: json.dumps(result['manifest'], indent=2) + '\n'})
    present = {p.name for p in out.iterdir() if p.is_file()} if out.is_dir() else set()
    for name, text in expected.items():
        path = out / name
        if not path.is_file():
            found.append(f'{name}: missing from {out}')
        elif path.read_bytes() != text.encode('utf-8'):
            found.append(f'{name}: differs from a fresh build (hand-edited, or FILES changed without a rebuild)')
    found += [f'{name}: not made by this script; remove it' for name in sorted(present - set(expected))]
    return found


def fetch(upstream: Path) -> tuple[str | None, str | None]:
    """(his newest commit, None) after a fetch that adopts nothing, or (None, why)."""
    if not (upstream / '.git').is_dir():
        return None, f'no clone at {upstream}'
    try:
        done = git(upstream, 'fetch', '--quiet', 'origin', timeout=300)
    except subprocess.TimeoutExpired:
        return None, 'git fetch timed out'
    if done.returncode != 0:
        return None, f'git fetch failed: {done.stderr.decode(errors="replace").strip()[:300]}'
    newest = resolve(upstream, 'refs/remotes/origin/HEAD') or resolve(upstream, 'refs/remotes/origin/main')
    return (newest, None) if newest else (None, 'no origin/HEAD after the fetch')


# @beacon[
#   id=oc-pocock@weekly,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The Sunday look (oc_upgrade_watch's third item): fetch his newest version WITHOUT adopting it, build it in memory and compare its sources with the committed manifest; current, adoptable (oc.sh pocock --adopt) or a miss (nothing adopted, the last good files stay). Borrowed sentences he reworded are notices only. Never raises; writes nothing but the fetch.,
# ]
def weekly(upstream: Path = UPSTREAM, out: Path = OUT, files: dict = FILES, borrowed=BORROWED,
           texts: str | None = None, read_texts: bool = True, do_fetch: bool = True) -> dict:
    """{'status': current | adoptable | miss | unreadable, 'pinned', 'newest', 'changed', 'problems', 'notices',
    'texts'}. Nothing is adopted: the clone's checkout and agents/pocock/ stay as they are."""
    look = {'status': 'unreadable', 'pinned': None, 'newest': None, 'changed': [], 'problems': [], 'notices': [],
            'texts': 'given' if texts is not None else 'not read'}
    try:
        manifest = committed(out)
        look['pinned'] = (manifest or {}).get('commit')
        newest, why = fetch(upstream) if do_fetch else (resolve(upstream, 'HEAD'), None)
        if newest is None:
            look['problems'] = [why or 'his newest commit could not be read']
            return look
        look['newest'] = newest
        if texts is None and read_texts:
            texts, unread = read_our_texts()
            look['texts'] = 'read from Workflowy' if unread is None else f'unreadable ({unread}): every sentence counted as carried'
        read = reader(upstream, newest)
        result = build(read, newest, files)
        look['changed'] = changed_sources(manifest, result)
        look['problems'] = result['problems']
        look['notices'] = [n for n in borrowed_notices(read, texts, borrowed) if n['kind'] != 'dropped']
        look['status'] = ('miss' if result['problems'] else 'adoptable' if look['changed'] else 'current')
    except Exception as error:  # noqa: BLE001: the weekly watch reports, never crashes
        look['problems'] = [f'{type(error).__name__}: {error}'[:300]]
        look['status'] = 'unreadable'
    return look


def needs_telling(look: dict | None) -> bool:
    """Whether the Manager on duty hears of this look: something we use changed, broke, or could not be read."""
    return bool(look) and (look.get('status') != 'current' or bool(look.get('notices')))


def message_lines(look: dict | None) -> list[str]:
    """The upgrade watch's lines for one look (none when it is current and nothing was reworded)."""
    if not needs_telling(look):
        return []
    pinned, newest = (look.get('pinned') or '?')[:7], (look.get('newest') or '?')[:7]
    status, lines = look.get('status'), []
    if status == 'adoptable':
        lines.append(f"Pocock's skills: he changed {', '.join(look['changed'])} since {pinned} (now {newest}), and "
                     f"every one of our changes still fits. See the difference with `{COMMAND} --fetch`, then adopt "
                     f'with `{COMMAND} --adopt` (rebuilds agents/pocock/, commits and pushes).')
    elif status == 'miss':
        lines.append(f"Pocock's skills: his {newest} no longer fits our list ({'; '.join(look['problems'][:3])}). "
                     f'Not adopted: agents keep reading the files made from {pinned}. The repair is a small edit to '
                     f'FILES in scripts/oc_pocock.py, then `{COMMAND} --adopt`.')
    elif status == 'unreadable':
        lines.append(f"Could not look at Pocock's skills ({'; '.join(look.get('problems') or ['unknown'])[:300]}); "
                     'nothing was adopted.')
    for notice in look.get('notices') or []:
        lines.append("Pocock's skills: " + notice_line(notice) + '.')
    return lines


# @beacon[
#   id=oc-pocock@adopt,
#   slice_labels=opc-runtime-code,
#   kind=ast,
#   comment=Executes from the bound published snapshot while targeting the canonical development checkout via stable_entry for agents/pocock writes, commits and origin main pushes; never modifies a runtime snapshot.,
# ]
def adopt(upstream: Path = UPSTREAM, out: Path | None = None, files: dict = FILES,
          commit_repo: Path | None | object = CANONICAL, push: bool = True) -> tuple[int, list[str]]:
    """(exit code, report lines). Fetch; on a miss adopt nothing (exit 1); with nothing we copy changed, adopt nothing
    (exit 0); otherwise move the clone forward, rebuild agents/pocock/ and commit it (and FILES, when edited for the
    repair) as one commit, then push. The defaults aim at the canonical development checkout (stable_entry), never at
    the runtime snapshot this runs from; commit_repo=None still means "build the files, commit nothing"."""
    out = stable_entry('agents/pocock', origin=__file__) if out is None else Path(out)
    commit_repo = (stable_entry('', origin=__file__) if commit_repo is CANONICAL
                   else None if commit_repo is None else Path(commit_repo))
    newest, why = fetch(upstream)
    if newest is None:
        return 4, [f'not adopted: {why}']
    manifest = committed(out)
    result = build(reader(upstream, newest), newest, files)
    if result['problems']:
        return 1, [f'not adopted: his {newest[:7]} no longer fits our list; the last good files stay:'] + \
            [f'  - {p}' for p in result['problems']]
    changed = changed_sources(manifest, result)
    if manifest and not changed and not differences(out, build(reader(upstream, manifest['commit']),
                                                               manifest['commit'], files)):
        return 0, [f'nothing to adopt: none of the files we copy changed between {manifest["commit"][:7]} and '
                   f'{newest[:7]}; the clone and agents/pocock/ stay as they are']
    if git(upstream, 'status', '--porcelain').stdout.strip():
        return 1, [f'not adopted: the clone {upstream} has local changes; it is read-only by convention']
    moved = git(upstream, 'merge', '--ff-only', '--quiet', newest)
    if moved.returncode != 0:
        return 1, [f'not adopted: the clone could not move forward to {newest[:7]}: '
                   f'{moved.stderr.decode(errors="replace").strip()[:300]}']
    written = write(out, result)
    lines = [f'adopted his {newest[:7]}: rebuilt {len(written)} file(s) in {out}'
             + (f' ({", ".join(changed)} changed)' if changed else '')]
    if commit_repo is None:
        return 0, lines
    paths = [str(out.relative_to(commit_repo)), 'scripts/oc_pocock.py']
    for args in (['add', '--', *paths],
                 ['commit', '--quiet', '-m', f"Adopt Matt Pocock's skills at {newest[:7]} for the HTML REPORT "
                                             f"writer ({', '.join(changed) or 'the list'})", '--', *paths]):
        done = git(commit_repo, *args)
        if done.returncode != 0:
            return 1, lines + [f'git {args[0]} failed: {done.stderr.decode(errors="replace").strip()[:300]}']
    lines.append(f'committed: {git(commit_repo, "log", "-1", "--format=%h %s").stdout.decode().strip()}')
    branch = git(commit_repo, 'rev-parse', '--abbrev-ref', 'HEAD').stdout.decode().strip()
    if not push or branch != 'main':
        return 0, lines + [f'not pushed (on {branch}): push it yourself']
    done = git(commit_repo, 'push', '--quiet', 'origin', 'main', timeout=300)
    if done.returncode != 0:
        return 1, lines + [f'push failed: {done.stderr.decode(errors="replace").strip()[:300]}; pull --rebase, then '
                           'push']
    return 0, lines + ['pushed to origin/main']


def report(result: dict, notices: list[dict], texts_note: str) -> list[str]:
    lines = []
    for name, facts in result['facts'].items():
        lines.append(f"{name:<24} {facts['changes']} change(s) · {facts['kept_verbatim']} of {facts['upstream_lines']} "
                     'of his lines kept word for word')
    carried = sum(1 for _ in BORROWED) - sum(1 for n in notices if n['kind'] == 'dropped')
    lines.append(f'borrowed: {carried} of {len(BORROWED)} sentences carried by our texts ({texts_note}); '
                 f"{sum(1 for n in notices if n['kind'] != 'dropped')} reworded or gone upstream")
    lines += ['notice: ' + notice_line(n) for n in notices]
    return lines


# @beacon[
#   id=oc-pocock@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh pocock: rebuild agents/pocock/ at the pinned commit · --check (the committed files equal a fresh build; borrowed sentences only ever notices) · --fetch (his newest version checked, nothing adopted) · --adopt (one command: clone forward, rebuild, commit, push; a miss adopts nothing).,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='compare the committed files with a fresh build at the pin')
    mode.add_argument('--fetch', action='store_true', help='fetch his newest version and check it; adopt nothing')
    mode.add_argument('--adopt', action='store_true', help='fetch, check and adopt: rebuild, commit and push')
    parser.add_argument('--offline', action='store_true', help='do not read our texts from Workflowy')
    parser.add_argument('--upstream', type=Path, default=UPSTREAM, help=f'his clone (default {UPSTREAM})')
    args = parser.parse_args(argv)
    if not (args.upstream / '.git').is_dir():
        print(f'no clone of {UPSTREAM_URL} at {args.upstream}', file=sys.stderr)
        return 4
    if args.adopt:
        code, lines = adopt(args.upstream)
        print('\n'.join(lines))
        return code
    if args.fetch:
        look = weekly(args.upstream, read_texts=not args.offline)
        print(f"his newest {(look['newest'] or '?')[:7]} · our files from {(look['pinned'] or '?')[:7]} · "
              f"status {look['status']} · our texts {look['texts']}")
        print('\n'.join(message_lines(look)) or "nothing to tell: none of the files we copy changed, and no sentence "
                                                 'we carry was reworded')
        return {'current': 0, 'adoptable': 0, 'miss': 1}.get(look['status'], 4)
    manifest = committed(OUT)
    commit = (manifest or {}).get('commit') or resolve(args.upstream, 'HEAD')
    if commit is None or resolve(args.upstream, commit) is None:
        print(f'his commit {commit} is not in the clone {args.upstream}', file=sys.stderr)
        return 4
    read = reader(args.upstream, commit)
    result = build(read, commit)
    texts, unread = (None, 'not read: --offline') if args.offline else read_our_texts()
    notices = borrowed_notices(read, texts, BORROWED)
    print(f'his commit {commit[:7]} ({UPSTREAM_URL}) · clone at {(resolve(args.upstream, "HEAD") or "?")[:7]}')
    print('\n'.join(report(result, notices, 'read from Workflowy' if unread is None else unread)))
    if result['problems']:
        print(f"\nFAILED: {len(result['problems'])} problem(s); nothing written:")
        print('\n'.join(f'  - {p}' for p in result['problems']))
        return 1
    if args.check:
        found = differences(OUT, result)
        if found:
            print(f'\nNOT CURRENT: {len(found)} difference(s); rebuild with `{COMMAND}`:')
            print('\n'.join(f'  - {d}' for d in found))
            return 1
        print(f'\nOK: {OUT} is a fresh build of his {commit[:7]}.')
        return 0
    for path in write(OUT, result):
        print(f'wrote {path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
