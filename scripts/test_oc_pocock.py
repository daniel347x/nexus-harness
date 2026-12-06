"""Targeted tests for oc_pocock.py: the copied files keep their hard guardrails; the borrowed sentences only tell.

A copied file fails loudly: a passage that no longer matches exactly once, a rename that fires a different number of
times, a change inside a cut section, forbidden wording that survives. A borrowed sentence never fails anything: when
Pocock rewords one we carry it is a notice, and when our own texts stop carrying one it is a notice that its line can
go, so editing our own texts is never blocked and never holds an adoption.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_pocock as p  # noqa: E402

TAIL = '## Going deeper\n\nTwo more pages.\n'
SPEC = {'source': 'skills/x/SKILL.md', 'strip_frontmatter': True,
        'passages': (('tool', 'Call the Skill tool with "x".', 'Read the reference file.'),),
        'renames': (('the `/x` skill', 'the x reference', 2),),
        'cut': ('tail', '## Going deeper', '## Going deeper\n\nIn his repository.\n', p.sha256(TAIL))}
RAW = ('---\nname: x\n---\n\n# X\n\nCall the Skill tool with "x". Use the `/x` skill, and again the `/x` skill.\n\n'
       'Think Tufte.\n\n' + TAIL)
FILES = {'X.md': SPEC}
BORROWED = (('skills/x/SKILL.md', 'Think Tufte.'), ('skills/y/SKILL.md', 'Lean editorial.'),
            ('skills/z/SKILL.md', 'Gone soon.'))


def test_every_change_applies_and_his_header_goes():
    text, problems, facts = p.adapt_file('X.md', SPEC, RAW)
    assert problems == []
    assert text.startswith('# X') and 'Read the reference file.' in text and text.endswith('In his repository.\n')
    assert text.count('the x reference') == 2 and facts['changes'] == 4


def test_a_passage_that_no_longer_matches_exactly_once_fails():
    for raw, found in ((RAW.replace('Call the Skill tool with "x".', 'Call it.'), 0),
                       (RAW.replace('Think Tufte.', 'Call the Skill tool with "x".'), 2)):
        _, problems, _ = p.adapt_file('X.md', SPEC, raw)
        assert f"X.md: passage 'tool' must match exactly once in skills/x/SKILL.md, found {found}" in problems


def test_a_rename_that_fires_a_different_number_of_times_fails():
    _, problems, _ = p.adapt_file('X.md', SPEC, RAW.replace(', and again the `/x` skill', ''))
    assert "X.md: rename 'the `/x` skill' must fire exactly 2 time(s), found 1" in problems


def test_a_change_inside_the_cut_section_fails_through_its_fingerprint():
    _, problems, _ = p.adapt_file('X.md', SPEC, RAW.replace('Two more pages.', 'Three more pages.'))
    assert any("cut 'tail': the text it drops changed upstream" in line for line in problems), problems


def test_forbidden_wording_that_survives_fails():
    _, problems, _ = p.adapt_file('X.md', SPEC, RAW.replace('# X', '# X\n\nSee the ADR in docs/adr/.'))
    labels = {line.split('(')[1].split(')')[0] for line in problems if 'forbidden wording' in line}
    assert {'ADR', 'docs/adr'} <= labels


def test_borrowed_sentences_only_ever_give_notices_and_our_edits_never_fail():
    his = {'skills/x/SKILL.md': RAW, 'skills/y/SKILL.md': 'Lean editorial, not corporate-dashboard.\n'}
    ours = 'Our clause: *Think Tufte.* *Lean editorial.* *Gone soon.*'
    notices = p.borrowed_notices(his.get, ours, BORROWED)
    assert [(n['kind'], n['sentence']) for n in notices] == [('reworded', 'Lean editorial.'), ('gone', 'Gone soon.')]
    assert notices[0]['closest'] == 'Lean editorial, not corporate-dashboard.'
    # Our own edit rewords one sentence and drops the others: every line can go, and nothing fails.
    edited = p.borrowed_notices(his.get, 'Our clause: *Think Tufte, always.*', BORROWED)
    assert [n['kind'] for n in edited] == ['dropped', 'dropped', 'dropped']
    assert 'its line in BORROWED can go' in p.notice_line(edited[0])
    # Our texts unreadable: every listed sentence counts as carried.
    assert [n['kind'] for n in p.borrowed_notices(his.get, None, BORROWED)] == ['reworded', 'gone']


def _git(cwd, *args):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-C', str(cwd), *args],
                   check=True, capture_output=True, timeout=60)


@pytest.fixture
def his(tmp_path):
    """(his repository, our read-only clone of it, our output folder built at his first commit)."""
    origin = tmp_path / 'origin'
    (origin / 'skills/x').mkdir(parents=True)
    (origin / 'skills/x/SKILL.md').write_text(RAW, encoding='utf-8')
    (origin / 'LICENSE').write_text('MIT License\n', encoding='utf-8')
    _git(origin, 'init', '-q', '-b', 'main')
    _git(origin, 'add', '-A')
    _git(origin, 'commit', '-q', '-m', 'one')
    clone, out = tmp_path / 'clone', tmp_path / 'out'
    subprocess.run(['git', 'clone', '-q', str(origin), str(clone)], check=True, capture_output=True, timeout=60)
    first = p.resolve(clone, 'HEAD')
    p.write(out, p.build(p.reader(clone, first), first, FILES))
    return origin, clone, out


def _commit(origin, text, message):
    (origin / 'skills/x/SKILL.md').write_text(text, encoding='utf-8')
    _git(origin, 'commit', '-q', '-am', message)


def test_the_weekly_look_adopts_nothing_and_a_miss_keeps_the_last_good_files(his):
    origin, clone, out = his
    first = p.resolve(clone, 'HEAD')
    look = p.weekly(clone, out, FILES, BORROWED, texts='Think Tufte.', read_texts=False)
    assert look['status'] == 'current' and look['notices'] == [] and not p.needs_telling(look)
    _commit(origin, RAW.replace('# X', '# X, improved'), 'a file we copy changed; every change still fits')
    look = p.weekly(clone, out, FILES, BORROWED, texts='Think Tufte.', read_texts=False)
    assert look['status'] == 'adoptable' and look['changed'] == ['X.md'] and p.needs_telling(look)
    assert p.resolve(clone, 'HEAD') == first
    assert json.loads((out / p.MANIFEST).read_text(encoding='utf-8'))['commit'] == first
    _commit(origin, RAW.replace('Call the Skill tool with "x".', 'Use x.'), 'a passage we replace was reworded')
    kept = (out / 'X.md').read_bytes()
    look = p.weekly(clone, out, FILES, BORROWED, texts='Think Tufte.', read_texts=False)
    assert look['status'] == 'miss' and "passage 'tool'" in look['problems'][0]
    code, lines = p.adopt(clone, out, FILES, commit_repo=None)
    assert code == 1 and lines[0].startswith('not adopted')
    assert (out / 'X.md').read_bytes() == kept and p.resolve(clone, 'HEAD') == first


def test_a_reworded_borrowed_sentence_is_a_notice_and_never_holds_the_adoption(his):
    origin, clone, out = his
    grown = RAW.replace('Think Tufte.\n', 'Think Tufte.\n\nA new paragraph.\n')
    _commit(origin, grown, 'a file we copy grew; every change still fits')
    _commit(origin, grown.replace('Think Tufte.', 'Think like Tufte.'), 'he reworded a sentence we carry')
    look = p.weekly(clone, out, FILES, BORROWED, texts='Think Tufte.', read_texts=False)
    assert look['status'] == 'adoptable' and [n['kind'] for n in look['notices']] == ['reworded']
    code, lines = p.adopt(clone, out, FILES, commit_repo=None)
    assert code == 0 and lines[0].startswith('adopted his')
    newest = p.resolve(origin, 'HEAD')
    assert p.resolve(clone, 'HEAD') == newest
    assert p.differences(out, p.build(p.reader(clone, newest), newest, FILES)) == []
    code, lines = p.adopt(clone, out, FILES, commit_repo=None)
    assert code == 0 and lines[0].startswith('nothing to adopt')


def test_the_committed_files_are_a_fresh_build_at_the_pin():
    """The copied files' drift alarm: a hand edit, or an edit to FILES without a rebuild, fails here at edit time."""
    if not (p.UPSTREAM / '.git').is_dir():
        pytest.skip(f"Pocock's repository is not on this machine: {p.UPSTREAM}")
    manifest = p.committed(p.OUT)
    assert manifest, f'no {p.MANIFEST} in {p.OUT}: run oc.sh pocock'
    if p.resolve(p.UPSTREAM, manifest['commit']) is None:
        pytest.skip(f"the pinned commit {manifest['commit'][:7]} is not in the clone {p.UPSTREAM}")
    result = p.build(p.reader(p.UPSTREAM, manifest['commit']), manifest['commit'])
    assert result['problems'] == [], result['problems']
    assert p.differences(p.OUT, result) == [], 'rebuild with `oc.sh pocock` and commit agents/pocock/'


def test_pocock_adopt_commits_to_canonical_checkout_from_snapshot(his, tmp_path, monkeypatch):
    """Running inside a bound snapshot, adopt() still writes, commits (and would push) only the canonical checkout."""
    origin, clone, _ = his
    canonical = tmp_path / "canonical"
    (canonical / "agents" / "pocock").mkdir(parents=True)
    (canonical / "scripts").mkdir()
    (canonical / "scripts" / "oc_pocock.py").write_text("# canonical copy, replaced by the adoption commit\n",
                                                        encoding="utf-8")
    _git(canonical, "init", "-q", "-b", "main")
    _git(canonical, "config", "user.name", "t")
    _git(canonical, "config", "user.email", "t@example.invalid")
    _git(canonical, "add", "-A")
    _git(canonical, "commit", "-q", "-m", "base")
    base = p.resolve(canonical, "HEAD")

    commit = "a" * 40
    snap = tmp_path / "runtime" / "opencode-companion" / commit
    (snap / "scripts").mkdir(parents=True)
    (snap / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": commit, "tree": "b" * 40, "root": str(snap), "checkout": str(canonical)}), encoding="utf-8")
    before = {path.relative_to(snap): path.read_bytes() for path in snap.rglob("*") if path.is_file()}
    monkeypatch.setattr(p, "__file__", str(snap / "scripts" / "oc_pocock.py"))

    code, lines = p.adopt(clone, out=None, files=FILES, commit_repo=p.CANONICAL, push=False)
    assert code == 0 and lines[0].startswith("adopted his")
    assert (canonical / "agents" / "pocock" / "X.md").is_file()
    assert (canonical / "agents" / "pocock" / p.MANIFEST).is_file()
    assert p.resolve(canonical, "HEAD") != base and any(line.startswith("committed:") for line in lines)
    assert not (snap / "agents").exists()
    assert {path.relative_to(snap): path.read_bytes() for path in snap.rglob("*") if path.is_file()} == before
