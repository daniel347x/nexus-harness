"""S1 finishing seat: generate the reports from the merged table (segments.jsonl) and the merge log.

usage: python3 s1_reports.py
writes coverage.md, duplicates.md, frozen_grammars.md, breakdowns.md, support_duties.md and
work/final/reconciliation_tables.md; prints the summary numbers the Inventory summary quotes.
"""
import os, sys, json, collections, re
sys.path.insert(0, os.path.dirname(__file__))
from s1lib import read_jsonl, file_lines, S1

recs = read_jsonl(S1 + '/segments.jsonl')
S = {r['id']: r for r in recs}
LOG = json.load(open(S1 + '/work/final/merge_log.json'))
GROUPS_JSON = json.load(open(S1 + '/page_groups.json'))
ALWAYS = {'always', 'always-partial-extra', 'always-mixed', 'peek'}
COND = {'conditional', 'conditional-named-section'}
TK = [r for r in recs if not r['file'].startswith('base/')]
BASE = {'claude': [r for r in recs if r['id'][:2] in ('B1', 'B4')],
        'opencode': [r for r in recs if r['id'][:2] in ('B2', 'B3', 'B4')]}

def coord(r):
    return f"`{r['file']}:{r['lines'][0]}-{r['lines'][1]}`"

def tok(rs, k='opus'):
    return sum(r['tokens'][k] for r in rs)

def tiers(rs):
    c = collections.Counter(ru['tier'] for r in rs for ru in r['rules'] or [])
    return c[1], c[2], c[3]

def fmt(n):
    return f'{n:,}'

out = {}
SUM = []

# ------------------------------------------------------------------------------------------------ coverage.md
src = {}
for name in ['segments.sample.jsonl', 'segments.groupA.jsonl', 'segments.groupA2.jsonl', 'segments.groupA3.jsonl',
             'segments.groupB.jsonl', 'work/final/segments.base.jsonl']:
    for r in read_jsonl(S1 + '/' + name):
        src[r['id']] = {'segments.sample.jsonl': 'calibration', 'segments.groupA.jsonl': 'A',
                        'segments.groupA2.jsonl': 'A2', 'segments.groupA3.jsonl': 'A3',
                        'segments.groupB.jsonl': 'B', 'work/final/segments.base.jsonl': 'finishing'}[name]
files = GROUPS_JSON['A'] + GROUPS_JSON['B']
L = ['# S1 · coverage of the merged segment table', '',
     'Every line of every in-scope snapshot file sits in exactly one segment. Proof: `python3 scripts/validate_final.py segments.jsonl --complete ‹all 49 files›` '
     '(validate.py with the merged trigger vocabulary) reports **818 segments, 0 errors, 0 warnings**: no gap, no overlap, every file tiled 1..N. '
     'Line N of a file is line N of the snapshot page (`snapshot/`, captured 2026-11-09, digests in `MANIFEST.md`). '
     'Out of scope and not segmented, as the shape says: `42_ap-XUWU84_quick-program.md` (quick Conductors) and the base source records '
     '(`base/*.py` other than the ignition, `claude-conductor-composition.json`), which are what the assembled prompt is built from, not loaded text.', '',
     '| file | load today | lines | segments | gaps | classified by | rules T1 / T2 / T3 | Opus | GPT |', '|---|---|---:|---:|---|---|---|---:|---:|']
tot = collections.Counter()
for f in sorted(files, key=lambda x: (x.startswith('base/'), x)):
    segs = sorted([r for r in recs if r['file'] == f], key=lambda r: r['lines'][0])
    n = len(file_lines(f))
    pos, gaps = 1, []
    for r in segs:
        if r['lines'][0] != pos:
            gaps.append(f"{pos}-{r['lines'][0] - 1}")
        pos = r['lines'][1] + 1
    if pos != n + 1:
        gaps.append(f'{pos}-{n}')
    who = ' + '.join(sorted({src[r['id']] for r in segs}))
    t1, t2, t3 = tiers(segs)
    loads = sorted({r['load_today'] for r in segs})
    L.append(f"| `{f}` | {', '.join(loads)} | {n} | {len(segs)} | {', '.join(gaps) or 'none'} | {who} | {t1} / {t2} / {t3} | {fmt(tok(segs))} | {fmt(tok(segs, 'gpt'))} |")
    tot['files'] += 1; tot['segs'] += len(segs); tot['t1'] += t1; tot['t2'] += t2; tot['t3'] += t3
    tot['opus'] += tok(segs); tot['gpt'] += tok(segs, 'gpt'); tot['gaps'] += len(gaps)
L += ['', f"**Totals:** {tot['files']} files, {tot['segs']} segments, {tot['gaps']} gaps; rule lines T1 {fmt(tot['t1'])} · T2 {fmt(tot['t2'])} · T3 {fmt(tot['t3'])}; "
      f"{fmt(tot['opus'])} Opus / {fmt(tot['gpt'])} GPT tokens (base files included; the two base bases are alternatives, never added in one load).", '',
      '**Who classified what:** calibration (sample: DECISION, MAP REFRESH, NOTHING FOR DAN\'S OWN GOOD whole; parts of INIT, KEY, DISPATCH SCHEMA) · A (the rest of INIT, KEY, DISPATCH SCHEMA; PROCEED HERE, ORGANIZATIONAL TOOLKIT, UNIVERSAL RULES, BLOCKS root, ConductorState, CONTEXT REGIME, the two peeks) · A2 (CONSOLIDATION, PROGRAM) · A3 (HUMAN-READABLE REPORTING, BLOCK INDEX, REMEDIATION CHAIN, PROGRAM SEAL) · B (group B\'s 25 Toolkit pages and base B2, B4) · finishing seat (base B1 and B3). The merge (`scripts/merge_final.py`) changed no coordinates.']
out['coverage.md'] = L

# ------------------------------------------------------------------------------------------------ duplicates.md
G = collections.defaultdict(list)
for r in recs:
    for d in r['duplicate']:
        G[d['group'][4:]].append((r, d))
gkeys = LOG['group_keys']
hb = LOG['home_basis']

def share(r, keys):
    rs = r['rules'] or []
    if not rs:
        return 1.0
    n = sum(1 for ru in rs if ru.get('key') in keys)
    return (n / len(rs)) if n else 1.0 / len(rs)

def max_tier(g, ms):
    ks = set(gkeys.get(g, []))
    ts = [ru['tier'] for r, _ in ms for ru in r['rules'] or [] if ru.get('key') in ks]
    return min(ts) if ts else None

def per_start(ms, backend):
    loaded = [(r, d) for r, d in ms if r['load_today'] in ALWAYS or
              (backend == 'claude' and r['id'][:2] in ('B1', 'B4')) or (backend == 'opencode' and r['id'][:2] in ('B2', 'B3', 'B4'))]
    return loaded

rows = []
for g, ms in G.items():
    if len(ms) < 2:
        continue
    ks = set(gkeys.get(g, []))
    est = {}
    for be in ('claude', 'opencode'):
        loaded = per_start(ms, be)
        tk_loaded = [(r, d) for r, d in loaded if not r['file'].startswith('base/')]
        homes = [(r, d) for r, d in tk_loaded if d['role'] == 'home']
        if homes:
            copies = [(r, d) for r, d in tk_loaded if d['role'] != 'home']
        else:  # one statement is needed: keep the largest
            copies = sorted(tk_loaded, key=lambda x: -x[0]['tokens']['opus'])[1:]
        k = 'opus' if be == 'claude' else 'gpt'
        est[be] = (len(loaded), round(sum(r['tokens'][k] * share(r, ks) for r, _ in copies)),
                   sum(r['tokens'][k] for r, _ in copies),
                   round(sum(r['tokens'][k] * share(r, ks) for r, d in copies if d['status'] == 'accidental')))
    rows.append((g, ms, ks, est))
rows.sort(key=lambda x: (-x[3]['claude'][0], -x[3]['claude'][1], x[0]))
tot_est = {be: sum(x[3][be][1] for x in rows) for be in ('claude', 'opencode')}
tot_ub = {be: sum(x[3][be][2] for x in rows) for be in ('claude', 'opencode')}
tot_acc = {be: sum(x[3][be][3] for x in rows) for be in ('claude', 'opencode')}
n_acc = sum(1 for g, ms, ks, e in rows for r, d in ms if d['status'] == 'accidental' and d['role'] != 'home')
n_del = sum(1 for g, ms, ks, e in rows for r, d in ms if d['status'] == 'deliberate')
multi_page = [x for x in rows if len({r['file'] for r, _ in x[1]}) > 1]
L = ['# S1 · cross-page duplicate groups', '',
     'A duplicate is the same rule, definition or fact stated in two or more segments of the load, whatever the wording (rubric §9). '
     'This file lists every group in the merged table with two or more members, by snapshot coordinates. Groups come from three sources, merged by '
     '`scripts/merge_final.py`: the classifying seats\' groups (`dup:‹slug›`), the seats\' hand-over lists (A2, A3), and **the merged view**: every rule key '
     'stated in two or more segments is a group, joined to the seat group that states the same rule (synonym slugs and keys unified; '
     '`rubric_reconciliation.md` §3).', '',
     '**Status, one reading** (`rubric_reconciliation.md` §4): `deliberate · why` only when the text says the repetition is on purpose (or its design declares the copy: the BLOCK INDEX quotes, '
     'a catalogue row whose page is read only at its own trigger), when the copies serve different readers (a worker clause and the Conductor\'s page; '
     'a Manager rule and a Conductor rule; the base prompt every agent loads), or when the copy is a point-of-use restatement of a **conditional** home that cites it. '
     'Every other copy is `accidental`. Inside one reader\'s startup load an accidental copy is pure cost (shape §4.4); S3 decides fates, not this file.', '',
     '**Columns.** *every-start members* = members loaded at every full-program start today (always-loaded Toolkit pages plus that backend\'s base prompt). '
     '*restated tokens* = an estimate of the Toolkit copies a start carries beyond one statement (base-prompt members count as members but not as copies: the base is not rewritten): each always-loaded copy\'s segment tokens times the share of its rule lines that carry the group\'s keys '
     '(Opus for the Claude Code load, GPT for the OpenCode load); *segment bound* = the copies\' whole segment tokens (an upper bound). '
     '*home basis*: marked by the classifying seat · named (a seat hand-over or the defining page) · merge (the member whose page the others cite) · none (peers: no copy is designated).', '',
     f'**Totals:** {len(rows)} groups with two or more members ({len(multi_page)} span two or more pages); {n_acc} accidental copies, {n_del} deliberate members. '
     f'Restated Toolkit text in every start load, estimated: about **{fmt(tot_est["claude"])} Opus tokens** (of which accidental copies {fmt(tot_acc["claude"])}; segment bound {fmt(tot_ub["claude"])}) and '
     f'**{fmt(tot_est["opencode"])} GPT tokens** (accidental {fmt(tot_acc["opencode"])}; bound {fmt(tot_ub["opencode"])}). The estimate assumes text is spread evenly over a segment\'s rule lines; read it as an order of magnitude.', '',
     '## The groups that matter most (by every-start members, then restated tokens)', '',
     '| group | members | every-start (Claude) | restated Opus (est.) | top tier | home | basis |', '|---|---:|---:|---:|---:|---|---|']
for g, ms, ks, e in rows[:40]:
    home = [r['id'] for r, d in ms if d['role'] == 'home']
    L.append(f"| `dup:{g}` | {len(ms)} | {e['claude'][0]} | {fmt(e['claude'][1])} | {max_tier(g, ms) or '—'} | {', '.join(home) or '—'} | {hb.get(g, 'none (peers)') if home else 'none (peers)'} |")
L += ['', '## Every group', '']
for g, ms, ks, e in rows:
    home = [r['id'] for r, d in ms if d['role'] == 'home']
    L += [f"### `dup:{g}`", '',
          f"Keys: {', '.join('`' + k + '`' for k in sorted(ks)) or '(seat slug only)'} · top tier {max_tier(g, ms) or '—'} · home {', '.join(home) or 'none (peers)'}"
          + (f" ({hb.get(g)})" if home and hb.get(g) else '') +
          f" · every start: Claude {e['claude'][0]} members, ~{fmt(e['claude'][1])} Opus restated; OpenCode {e['opencode'][0]} members, ~{fmt(e['opencode'][1])} GPT restated", '',
          '| member | coordinates | role | status | load today | Opus | title |', '|---|---|---|---|---|---:|---|']
    for r, d in sorted(ms, key=lambda x: (x[1]['role'] != 'home', x[0]['file'], x[0]['lines'][0])):
        st = d['status'] + (f" · {d['why']}" if d['why'] else '')
        L.append(f"| {r['id']} | {coord(r)} | {d['role']} | {st.replace('|', '¦')} | {r['load_today']} | {fmt(r['tokens']['opus'])} | {r['title'][:90].replace('|', '¦')} |")
    L.append('')
singles = sorted(g for g, ms in G.items() if len(ms) == 1)
L += ['## Groups named by a seat with no second member found', '',
      'A seat named these groups for a rule whose other statements it expected elsewhere; the merged view found no second segment stating it (no shared key, no hand-over). '
      'They stay in the table as single-member groups so nothing is silently dropped: ' + ', '.join(f'`dup:{g}` ({G[g][0][0]["id"]})' for g in singles) + '.']
out['duplicates.md'] = L
SUM.append(f"dup groups >=2: {len(rows)} (multi-page {len(multi_page)}); accidental copies {n_acc}; deliberate members {n_del}; singletons {len(singles)}; "
           f"restated per start est. Claude {tot_est['claude']} Opus (accidental {tot_acc['claude']}, bound {tot_ub['claude']}), OpenCode {tot_est['opencode']} GPT (accidental {tot_acc['opencode']}, bound {tot_ub['opencode']})")
SUM.append('top dup groups: ' + '; '.join(f"{g} n={len(ms)} every-start={e['claude'][0]} est={e['claude'][1]}" for g, ms, ks, e in rows[:14]))

# ------------------------------------------------------------------------------------------------ frozen_grammars.md
FZ = collections.defaultdict(lambda: {'consumers': set(), 'segs': []})
for r in recs:
    for fz in r['frozen'] or []:
        key = (fz['type'], re.sub(r'\s+', ' ', fz['form'].strip()))
        FZ[key]['consumers'].add(fz['consumer'])
        FZ[key]['segs'].append(f"{r['id']} (line {fz['line']})")
by_type = collections.Counter(t for t, _ in FZ)
L = ['# S1 · frozen grammars and their consumers', '',
     'Text whose exact form something depends on (rubric §10): anything an `oc_*` script parses, composes or prints that the Conductor must reproduce or recognize '
     '(consumers cited from `helper_frozen/consumers.md`, the group-B sweep `helper_frozen/groupB_cli.md`, or the seats\' own greps), plus the forms shape §4.6 declares frozen '
     '(DECISION and RESULT title lines, socket title grammars, Ledger Curation lines, session-title roles, steer heads, registry keys). A rewrite keeps each form exactly, '
     'whatever happens to the prose around it.', '',
     f"**{len(FZ)} distinct forms** ({sum(len(v['segs']) for v in FZ.values())} entries in {len({s.split(' ')[0] for v in FZ.values() for s in v['segs']})} segments): "
     + ', '.join(f'{t} {n}' for t, n in by_type.most_common()) + '.', '',
     '## What the seats found beyond the inventory (read before trusting a form as free text)', '',
     '- **Script-read lines the rubric had listed as agent-only:** the Navigator socket\'s `For the human → [ap:…]` line and its last line `Steer: no | review_audit | ask_human` '
     '(`oc_archive_cut.py:293`, `:473-477`: an archive cut closes a `#prog-navigator` socket only with both; HUMAN-READABLE REPORTING does not say the Steer line must be last).',
     '- **Seal text composed by scripts:** the seal note\'s `## Manager / human guidance · ## Sealing account · ## Lifecycle history` (`oc_seal.py:676-700`; `oc_dev_artifacts.py:429-437` inserts before the last), '
     '`oc.sh seal` flags, `seals_dock`, the seal index `app-marks/program-seals.jsonl`.',
     '- **The consolidation gate record:** the archive cut finds an accepted FINAL by `artifact: Consolidation` · `kind: FINAL` · `status: accepted` and follows `covers.scope`, `accepted.decision`, `covers.rows`, `sources`, `evidence` '
     '(`oc_archive_cut.py:394-407`); the `⚖️ CONSOLIDATION · accepted · FINAL` constant (`:288`) is defined but not matched.',
     '- **Steer heads are parsed in two places** (`oc_steer.py` LABEL_HEAD / `oc_claude_view.py:38-42` STEER_HEAD; `oc_ask.py:66-106`), and the Claude Code base teaches them (B1-255): changing one side without the other breaks steer detection (consumers.md row 96).',
     '- **The beacon block grammar** (`# @beacon[` … `]`, base B1-109 / B3-095) is parsed by Cartographer, outside the `oc_*` inventory.',
     '- **Title fallback gaps (the tag route works):** `🧭 🗣️ For the human …` (Navigator) and `🔬 🗣️ For the human …` (COMPARATOR) miss the scripts\' `🗣️ For the human` prefix fallback; `📁 Unit Uxx` misses `oc_view_story`\'s `\\b(?:Wave|Unit|Chain)\\s+\\d`.',
     '- **Load-bearing but read by no script (renaming them is a behaviour change, shape §4.6):** `cast.fallback` (the rate-limit switch depends on it), `effective_bar`, `audit_bar`, `navigator_pause`, `tests.cadence`, `running_prefix`, `bounds.chain`, `covers`, `stands_for`, '
     '`last_human_ruling`, `context_handoff_threshold`, `contract.unit_contract`, `orientation.source_map_roots`, `fixtures:`, `keep_writable` siblings, the `📁 Working history` / `📁 Authoring history` / `🧾 Running account · ‹scope›` titles the closure walk matches, '
     '`#prog-recon`, `#prog-verdict--expand`, `VETOED`, `🧩 Spine/Support ·` and `Comparison ·` titles.',
     '- **No script parses** DECISION headings, `⚖️ RESULT` titles strictly, `fixtures:`, or handoff keys other than `resume_sentence`; `ConductorState`\'s `vN` is read by no script; the ignition is composed, never parsed back (tests pin its bytes).',
     '- **One discrepancy:** StageConfiguration lists `how` as a parcel key; `oc_preflight` treats it as a setting (12-092).', '',
     '## Every form, with its consumers and where the load states it', '',
     '| type | form | consumers | stated in (segment, line) |', '|---|---|---|---|']
for (t, form), v in sorted(FZ.items(), key=lambda kv: (kv[0][0], kv[0][1])):
    L.append(f"| {t} | `{form[:160].replace('|', '¦').replace('`', '')}` | {'; '.join(sorted(v['consumers']))[:300].replace('|', '¦')} | {', '.join(v['segs'][:8])}{' …' if len(v['segs']) > 8 else ''} |")
out['frozen_grammars.md'] = L
SUM.append(f"frozen: {len(FZ)} distinct forms, {sum(len(v['segs']) for v in FZ.values())} entries; by type {dict(by_type)}")

# ------------------------------------------------------------------------------------------------ breakdowns.md
def table(title, rs, keyf, multi=False, note=None):
    agg = collections.defaultdict(lambda: collections.Counter())
    for r in rs:
        ks = keyf(r)
        for k in (ks if multi else [ks]):
            a = agg[k]
            a['n'] += 1; a['opus'] += r['tokens']['opus']; a['gpt'] += r['tokens']['gpt']
            if r['load_today'] in ALWAYS:
                a['ao'] += r['tokens']['opus']; a['ag'] += r['tokens']['gpt']
            else:
                a['co'] += r['tokens']['opus']
            for ru in r['rules'] or []:
                a['t%d' % ru['tier']] += 1
    T = [f'### {title}', ''] + ([note, ''] if note else []) + [
        '| value | segments | Opus | GPT | every-start Opus | every-start GPT | conditional Opus | rules T1 / T2 / T3 |', '|---|---:|---:|---:|---:|---:|---:|---|']
    for k, a in sorted(agg.items(), key=lambda kv: -kv[1]['opus']):
        T.append(f"| {k} | {a['n']} | {fmt(a['opus'])} | {fmt(a['gpt'])} | {fmt(a['ao'])} | {fmt(a['ag'])} | {fmt(a['co'])} | {a['t1']} / {a['t2']} / {a['t3']} |")
    return T + ['']

def ax(m, k):
    t = m[k]['targets']
    return 'all' if t == 'all' else ','.join(t) + (' (exclusive)' if m[k]['exclusive'] else ' (not exclusive)')

tk_always = [r for r in TK if r['load_today'] in ALWAYS]
tk_cond = [r for r in TK if r['load_today'] in COND]
t1, t2, t3 = tiers(TK)
bt = {be: (len(rs), tok(rs), tok(rs, 'gpt'), tiers(rs)) for be, rs in BASE.items()}
start_claude = tok(tk_always) + bt['claude'][1]
start_oc = tok(tk_always, 'gpt') + bt['opencode'][2]
need_always = [r for r in tk_always if r['needed_when'] == 'always']
need_trig = [r for r in tk_always if r['needed_when'] != 'always']
SUM.append(f"Toolkit: {len(TK)} segs, rules T1 {t1} T2 {t2} T3 {t3}; tokens Opus {tok(TK)} GPT {tok(TK,'gpt')}; every-start Opus {tok(tk_always)} GPT {tok(tk_always,'gpt')} ({len(tk_always)} segs); conditional Opus {tok(tk_cond)} GPT {tok(tk_cond,'gpt')} ({len(tk_cond)} segs)")
SUM.append(f"base claude (B1+B4): {bt['claude']}; base opencode (B2+B3+B4): {bt['opencode']}; every-start incl base: Claude {start_claude} Opus, OpenCode {start_oc} GPT")
SUM.append(f"every-start Toolkit needed_when always: {len(need_always)} segs Opus {tok(need_always)} GPT {tok(need_always,'gpt')}; needed at a trigger: {len(need_trig)} segs Opus {tok(need_trig)} GPT {tok(need_trig,'gpt')}")
trig = collections.Counter()
trig_g = collections.Counter()
for r in need_trig:
    trig[r['needed_when'][8:]] += r['tokens']['opus']; trig_g[r['needed_when'][8:]] += r['tokens']['gpt']
SUM.append('every-start content first needed at a trigger, top acts (Opus): ' + '; '.join(f'{k} {v}' for k, v in trig.most_common(16)))

SITU = {
    'seed (Manager-seeded acceptance)': (['23_', '26_', ('27_', 5, 59)], {'always', 'trigger:on-seed', 'trigger:on-bootstrap'}),
    'self-resume (757 of 765 starts)': ([('25_', 9, 22), ('25_', 108, 141)], {'always', 'trigger:on-resume'}),
    'HALT resume (a pending HALT receives its ruling)': ([('25_', 9, 22), ('25_', 108, 141), '28_'], {'always', 'trigger:on-resume', 'trigger:on-halt-ruling', 'trigger:on-halt-question'}),
    'seal request': (['46_'], {'always', 'trigger:on-seal-request'}),
    'bootstrap with the human (new or adopt)': (['23_', '26_', ('27_', 5, 59)], {'always', 'trigger:on-bootstrap', 'trigger:on-human-conversation'}),
}
def in_extra(r, extra):
    for e in extra:
        if isinstance(e, str) and r['file'].startswith(e):
            return True
        if isinstance(e, tuple) and r['file'].startswith(e[0]) and e[1] <= r['lines'][0] and r['lines'][1] <= e[2]:
            return True
    return False
sit_rows = []
for name, (extra, need) in SITU.items():
    loaded = [r for r in TK if r['load_today'] in ALWAYS or in_extra(r, extra)]
    needed = [r for r in loaded if r['needed_when'] in need]
    later = [r for r in loaded if r['needed_when'] not in need]
    lc = collections.Counter()
    for r in later:
        lc[r['needed_when'][8:]] += r['tokens']['opus']
    sit_rows.append((name, loaded, needed, later, lc))
    SUM.append(f"situation {name}: loaded Opus {tok(loaded)} GPT {tok(loaded,'gpt')}; needed at start Opus {tok(needed)} GPT {tok(needed,'gpt')} ({round(100*tok(needed)/tok(loaded))}%); later Opus {tok(later)}")

L = ['# S1 · breakdowns of the Conductor startup load', '',
     'Generated from `segments.jsonl` (818 segments) by `scripts/s1_reports.py`. **Measurement and classification only: no fates, no cut decisions.** '
     'Tokens are page-calibrated character shares (`page_calibration.json`): GPT tokens of a page = chars ÷ its measured chars-per-token over 467 GPT Conductor start-ups; '
     'Opus = GPT × 1.5 (measured 1.48–1.54). Segment tokens are shares of a page\'s tokens, so sums are estimates of the same basis, not tokenizer counts. '
     '*Every-start* = loaded at every full-program start today (`load_today` always, the rest of the two partial pages, the two peeks); *conditional* = read only at its condition. '
     'The base prompts are reported apart: they are measured, not rewritten (shape §3), and the two backends\' bases are alternatives.', '',
     '## 1 · Totals', '',
     '| part | segments | rule lines T1 / T2 / T3 | Opus | GPT |', '|---|---:|---|---:|---:|',
     f"| Toolkit pages in scope (48 files) | {len(TK)} | {t1} / {t2} / {t3} | {fmt(tok(TK))} | {fmt(tok(TK, 'gpt'))} |",
     f"| · every-start | {len(tk_always)} | {' / '.join(map(str, tiers(tk_always)))} | {fmt(tok(tk_always))} | {fmt(tok(tk_always, 'gpt'))} |",
     f"| · conditional | {len(tk_cond)} | {' / '.join(map(str, tiers(tk_cond)))} | {fmt(tok(tk_cond))} | {fmt(tok(tk_cond, 'gpt'))} |",
     f"| Claude Code base (B1 + ignition B4) | {bt['claude'][0]} | {' / '.join(map(str, bt['claude'][3]))} | {fmt(bt['claude'][1])} | ({fmt(bt['claude'][2])}) |",
     f"| OpenCode base (B2 + B3 + ignition B4) | {bt['opencode'][0]} | {' / '.join(map(str, bt['opencode'][3]))} | ({fmt(bt['opencode'][1])}) | {fmt(bt['opencode'][2])} |",
     f"| **every-start load, Claude Code Opus Conductor** (Toolkit every-start + its base) | | | **{fmt(start_claude)}** | |",
     f"| **every-start load, OpenCode GPT Conductor** | | | | **{fmt(start_oc)}** |", '',
     'For scale (S0 `BASELINE.md`): the measured context at the first ACT is about 377K (Opus) and 361K (GPT Sol) on a self-resume; the base measured there (system prompt, tool schemas, ignition) is 36.5K and 19.6K, and program state (root, StageConfiguration, ConductorState, Briefs, peeks) is the rest. '
     'The Toolkit pages here are the part this program rewrites.', '',
     '## 2 · Always vs conditional: what every start loads, against when the text says it is needed', '',
     'The cross-tab the rewrite turns on: of the text every start loads today, how much does the text itself say is needed at start (`needed_when: always`: identity, posture, admission, the startup procedure, standing reads, and every discovery cue), '
     'and how much serves a later act (`needed_when: trigger:‹act›`, first need).', '',
     '| every-start Toolkit text | segments | Opus | GPT | share |', '|---|---:|---:|---:|---:|',
     f"| needed at start (`always`) | {len(need_always)} | {fmt(tok(need_always))} | {fmt(tok(need_always, 'gpt'))} | {round(100 * tok(need_always) / tok(tk_always))}% |",
     f"| first needed at a later act | {len(need_trig)} | {fmt(tok(need_trig))} | {fmt(tok(need_trig, 'gpt'))} | {round(100 * tok(need_trig) / tok(tk_always))}% |", '',
     '**The later acts, by every-start tokens** (first need; a segment needed at several acts counts at its earliest typical one):', '',
     '| act (trigger id) | Opus | GPT |', '|---|---:|---:|'] + [f'| `{k}` | {fmt(v)} | {fmt(trig_g[k])} |' for k, v in trig.most_common()] + ['',
     '**Beside S0\'s trigger scan** (share of full-program sessions that did the act at least once, Opus / GPT; `s0/BASELINE.md`): composes a full dispatch 18% / 9% · forks a seat 43% / 20% · '
     'dispatches a seat 19% / 12% · opens a consolidation socket 14% / 9% · prompt-author socket 9% / 1% · audit socket 4% / (not detected) · Navigator 18% / 19% · starts a quick worker 95% / 58% · '
     'seats its own successor 90% / 93% · writes a Conductor Report 100% / 100%; seeds were 8 of 765 starts. S1 measures what the text claims; how often an act really fires, and how late, is S2a\'s evidence. '
     'A later act that fires in most sessions (a worker return, the handoff) is still needed in most sessions, only not at the first ACT.', '',
     '## 3 · Per situation', '',
     'Each situation loads the every-start text plus the conditional pages its own start reads (MANIFEST conditions): a seed and a bootstrap read BOOTSTRAP, PROGRAM and REMEDIATION CHAIN §ROUND vs CHAIN (when the program has an audit); '
     'every resume reads CONSOLIDATION §1, §4–§5; a HALT resume also reads DECISION (the HALT table); a seal request reads PROGRAM SEAL. '
     '*Needed at start* = segments whose first need is `always` or this situation\'s own trigger. S0 counts: 757 of 765 full-program starts in the window were self-resumes, 17 Opus HALT resumes, 8 seeds, no human-started resume.', '',
     '| situation | loaded Opus | loaded GPT | needed at start, Opus | share | needed later, Opus | largest later acts (Opus) |', '|---|---:|---:|---:|---:|---:|---|']
for name, loaded, needed, later, lc in sit_rows:
    L.append(f"| {name} | {fmt(tok(loaded))} | {fmt(tok(loaded, 'gpt'))} | {fmt(tok(needed))} | {round(100 * tok(needed) / tok(loaded))}% | {fmt(tok(later))} | "
             + '; '.join(f'{k} {fmt(v)}' for k, v in lc.most_common(5)) + ' |')
L += ['', '## 4 · By dimension (Toolkit pages)', '']
L += table('Home topic', TK, lambda r: r['topic'])
L += table('Kind', TK, lambda r: r['kind'])
L += table('Needed-when (first need)', TK, lambda r: r['needed_when'])
L += table('Load today', TK, lambda r: r['load_today'])
L += table('Reader (a segment counts once per reader)', TK, lambda r: r['readers'], multi=True)
L += table('Model, self axis (the Conductor\'s own conduct)', TK, lambda r: ax(r['model'], 'self'))
L += table('Model, dispatch axis (what it passes to a worker of that model)', TK, lambda r: ax(r['model'], 'dispatch'))
L += table('Authority (the Conductor\'s own latitude)', TK, lambda r: r['authority'])
L += table('Support duty (main function)', TK, lambda r: r['support_duty'] or '—')
L += table('Worker obligation (must pass something to a worker)', TK, lambda r: 'yes' if r['worker_obligation'] else 'no')
L += table('Announces an act (discovery cue present)', TK, lambda r: 'yes' if r['discovery'] else 'no')
disc = collections.Counter(d for r in TK for d in r['discovery'] or [])
L += ['### Acts the load announces (discovery entries, segments per act)', '', ' · '.join(f'`{k[8:]}` {v}' for k, v in disc.most_common()), '']
rule_model = [(r, ru) for r in recs for ru in r['rules'] or [] if ru.get('model')]
L += ['### Model-specific rule lines inside neutral segments (rule-level `model`)', '',
      '| rule | tier | model | what |', '|---|---:|---|---|'] + [
      f"| {ru['id']} | {ru['tier']} | self {ax(ru['model'], 'self')} · dispatch {ax(ru['model'], 'dispatch')} | {ru['what'][:150].replace('|', '¦')} |" for r, ru in rule_model] + ['']
nonall = [r for r in recs if r['model']['self']['targets'] != 'all' or r['model']['dispatch']['targets'] != 'all']
L += ['### Every segment on a model axis', '', '| segment | coordinates | self | dispatch | Opus | note |', '|---|---|---|---|---:|---|'] + [
      f"| {r['id']} | {coord(r)} | {ax(r['model'], 'self')} | {ax(r['model'], 'dispatch')} | {fmt(r['tokens']['opus'])} | {(r['model_note'] or '')[:140].replace('|', '¦')} |" for r in nonall] + ['']
L += ['## 5 · The base prompts (measured, not rewritten)', '']
L += table('Claude Code base: home topic', BASE['claude'], lambda r: r['topic'])
L += table('Claude Code base: model, self axis', BASE['claude'], lambda r: ax(r['model'], 'self'))
L += table('OpenCode base: home topic', BASE['opencode'], lambda r: r['topic'])
L += table('OpenCode base: model, self axis', BASE['opencode'], lambda r: ax(r['model'], 'self'))
L += ['## 6 · Rule lines by tier and home topic (Toolkit)', '', '| topic | T1 | T2 | T3 |', '|---|---:|---:|---:|']
tt = collections.defaultdict(collections.Counter)
for r in TK:
    for ru in r['rules'] or []:
        tt[r['topic']][ru['tier']] += 1
for k, c in sorted(tt.items(), key=lambda kv: -kv[1][1]):
    L.append(f'| {k} | {c[1]} | {c[2]} | {c[3]} |')
out['breakdowns.md'] = L
mod_tk = [r for r in TK if r['model']['self']['targets'] != 'all' or r['model']['dispatch']['targets'] != 'all']
SUM.append(f"model-tagged Toolkit segs {len(mod_tk)} Opus {tok(mod_tk)}: " + '; '.join(f"{r['id']} {ax(r['model'],'self')}|{ax(r['model'],'dispatch')} {r['tokens']['opus']}" for r in mod_tk))
SUM.append(f"rule-level model lines: {len(rule_model)}")
for name, rs in [('topic', TK), ('kind', TK)]:
    c = collections.Counter()
    for r in rs:
        c[r[name]] += r['tokens']['opus']
    SUM.append(f'{name} Opus: ' + '; '.join(f'{k} {v}' for k, v in c.most_common()))
rc = collections.Counter()
for r in TK:
    for x in r['readers']:
        rc[x] += r['tokens']['opus']
SUM.append('readers Opus (multi): ' + '; '.join(f'{k} {v}' for k, v in rc.most_common()))
au = collections.Counter()
for r in TK:
    au[r['authority']] += r['tokens']['opus']
SUM.append('authority Opus: ' + '; '.join(f'{k} {v}' for k, v in au.most_common()) + f"; non-neither segs {sum(1 for r in TK if r['authority'] != 'neither')}")
SUM.append(f"worker_obligation segs {sum(1 for r in TK if r['worker_obligation'])} Opus {tok([r for r in TK if r['worker_obligation']])}; discovery segs {sum(1 for r in TK if r['discovery'])}")

# ------------------------------------------------------------------------------------------------ support_duties.md
RUNTIME = {  # S0 BASELINE.md, input tokens a day (input_uncached + cache_read + cache_write since 11-01 / 8.91 days)
    'prompt_author': ('Prompt author', '299M/day (255 sessions: 90 Claude, 165 OpenCode)'),
    'consolidator': ('Consolidator', '129M/day (80 sessions: 15 Claude, 65 OpenCode)'),
    'test_analyst': ('Test analyst', '66M/day (148 sessions: 3 Claude, 145 OpenCode)'),
    'navigator': ('Navigator', '22M/day (128 sessions: 21 Claude, 107 OpenCode)'),
    'human_pages': ('Human pages (🗣️ For the human)', 'not separable: written in Conductor calls; the `report writing` activity tag is 7.2M/day, a lower bound for human pages and Conductor Reports together'),
    'conductor_reports': ('Conductor Reports and program cards', 'not separable (see human pages); every Conductor session writes one (S0: 142/142 Opus, 623/623 GPT)'),
    'planners': ('Spine and support planners', 'not measured by S0'),
    'parallelization': ('Parallelization (fan-outs, facets, seed rounds)', 'not measured by S0'),
}
def duty_of(r):
    d = r['support_duty']
    if d == 'human_accounts':
        blob = r['title'] + ' ' + ' '.join(ru['what'] for ru in r['rules'] or [])
        return 'conductor_reports' if re.search(r'Conductor Report|program card|oc\.sh card', blob) else 'human_pages'
    return d
EMBED = {  # segments whose main function is another job but which instruct the duty in part (tokens not attributable)
    'navigator': ['01-163', '28-021', '27-070', '07-191', '06-017'],
    'test_analyst': ['45-001', '12-127', '01-183'],
    'prompt_author': ['17-008', '45-026', '34-003', '22-012'],
    'consolidator': ['01-214', '25-075', '27-075', '33-096', '34-007', '01-207'],
    'human_pages': ['01-236', '01-054', 'B1-146', 'B3-132'],
    'conductor_reports': ['25-009', '26-026', '28-029'],
    'planners': ['34-003', '01-177', '33-011'],
    'parallelization': ['22-036', '33-089', '06-017', '17-047'],
}
PER_DAY_OPUS = 13 * 79   # Opus full resumes a day × median later calls (S0)
PER_DAY_GPT = 48 * 35 + 22 * 62  # Sol and Sol-fast
L = ['# S1 · the always-on support duties: instruction cost beside runtime cost', '',
     'For HALT 1 (shape §2: each support duty\'s default is decided on measured costs). **Instruction cost** = the tokens of the segments whose main function is to instruct the duty (`support_duty`, '
     'reconciled across the seats), on both tokenizers: Opus (what a Claude Code Opus Conductor loads) and GPT (an OpenCode GPT Conductor). It is split into the part every start loads today and the part read only at the duty\'s own trigger. '
     '**Runtime cost** is S0\'s (`s0/BASELINE.md`): input tokens a day of the duty\'s own sessions since 11-01.', '',
     '**Indicative daily carried instruction cost** = every-start Opus tokens × 13 Opus full resumes a day × 79 median later calls, plus every-start GPT tokens × (48 Sol × 35 + 22 Sol-fast × 62) '
     f'= Opus × {PER_DAY_OPUS:,} + GPT × {PER_DAY_GPT:,} (S0 medians and means, the 8.91-day window; a loaded token is re-read by every later call, about 72 times fleet-wide per [ap:LS8XJF]). It is an order of magnitude, not a measurement.', '',
     '**Embedded mentions** are segments whose main job is something else but which also instruct the duty; their tokens are not attributable and are listed, not added.', '',
     '| duty | dedicated segments | every-start Opus | every-start GPT | conditional Opus | conditional GPT | indicative carried / day | runtime cost (S0) |', '|---|---:|---:|---:|---:|---:|---:|---|']
duty_rows = []
for duty, (label, rt) in RUNTIME.items():
    rs = [r for r in recs if duty_of(r) == duty]
    al = [r for r in rs if r['load_today'] in ALWAYS]
    co = [r for r in rs if r['load_today'] in COND]
    carried = tok(al) * PER_DAY_OPUS + tok(al, 'gpt') * PER_DAY_GPT
    duty_rows.append((duty, label, rs, al, co, carried, rt))
    L.append(f"| {label} | {len(rs)} | {fmt(tok(al))} | {fmt(tok(al, 'gpt'))} | {fmt(tok(co))} | {fmt(tok(co, 'gpt'))} | ~{carried / 1e6:.1f}M | {rt} |")
    SUM.append(f"duty {duty}: segs {len(rs)} every-start Opus {tok(al)} GPT {tok(al,'gpt')} cond Opus {tok(co)} GPT {tok(co,'gpt')} carried/day {carried/1e6:.1f}M | runtime {rt[:40]}")
allrs = [r for r in recs if r['support_duty']]
L += ['', f"All duties together: {len(allrs)} dedicated segments; every-start {fmt(tok([r for r in allrs if r['load_today'] in ALWAYS]))} Opus / "
      f"{fmt(tok([r for r in allrs if r['load_today'] in ALWAYS], 'gpt'))} GPT; conditional {fmt(tok([r for r in allrs if r['load_today'] in COND]))} Opus.", '',
      '**Reading the comparison.** Instruction cost and runtime cost answer different questions: the first is what every Conductor start carries whether or not the duty fires; '
      'the second is what the duty\'s own workers spend when it does. Deferring a duty\'s instruction to its trigger keeps the duty and moves the first cost; making a duty opt-in by Brief is a behaviour change (HALT 1). '
      'The umbrella instruction that supplies every support piece unasked (INIT 01-177, UNIVERSAL BRIEF TEMPLATE core mission 33-011) is listed under planners as embedded; it is the reason the duties are always on.', '']
for duty, label, rs, al, co, carried, rt in duty_rows:
    L += [f'## {label}', '', f'Runtime (S0): {rt}.', '', '| segment | coordinates | load today | Opus | GPT | title |', '|---|---|---|---:|---:|---|']
    for r in sorted(rs, key=lambda r: (r['file'], r['lines'][0])):
        L.append(f"| {r['id']} | {coord(r)} | {r['load_today']} | {fmt(r['tokens']['opus'])} | {fmt(r['tokens']['gpt'])} | {r['title'][:100].replace('|', '¦')} |")
    emb = [S[i] for i in EMBED.get(duty, []) if i in S]
    if emb:
        L += ['', 'Embedded mentions (not added): ' + '; '.join(f"{r['id']} ({r['load_today']}, {fmt(r['tokens']['opus'])} Opus: {r['title'][:70]})" for r in emb) + '.']
    L.append('')
out['support_duties.md'] = L

# ------------------------------------------------------------------------------------------------ reconciliation tables
lg = LOG['log']
L = ['## Appendix · every change the merge made (from `work/final/merge_log.json`)', '']
L += ['### A · tier raises', '', '| rule | from | to | why |', '|---|---:|---:|---|'] + [f'| {a} | {b} | {c} | {d} |' for a, b, c, d in lg.get('tier_raise', [])] + ['']
L += ['### B · rule-key renames (synonyms unified; one key split)', '', '| rule | old key | new key | why |', '|---|---|---|---|'] + [f'| {a} | `{b}` | `{c}` | {d} |' for a, b, c, d in lg.get('key_rename', [])] + ['']
L += ['### C · read claims carried to every covered segment', '', ', '.join(a for a, *_ in lg.get('read_claim', [])), '']
L += ['### D · duplicate status relabels', '', '| segment | group | from | to | why |', '|---|---|---|---|---|'] + [f'| {a} | `dup:{b}` | {c} | {d} | {e} |' for a, b, c, d, e in lg.get('status_relabel', [])] + ['']
L += ['### E · support-duty relabels', '', '| segment | from | to | why |', '|---|---|---|---|'] + [f'| {a} | {b} | {c} | {d} |' for a, b, c, d in lg.get('support_duty', [])] + ['']
L += ['### F · slug renames (synonym groups unified)', '', '; '.join(f'{a}: `{b}` → `{c}`' for a, b, c in lg.get('slug_rename', [])), '']
L += ['### G · verbatim homes found by matching the BLOCK INDEX quotes', '', '; '.join(f'`dup:{a}` ← {b}' for a, b in lg.get('verbatim_home', [])), '']
L += ['### H · groups built from rule keys stated in two or more segments (the merged view)', '',
      f"{len(lg.get('new_group_from_key', []))} new groups; {len(lg.get('key_to_existing_group', []))} keys joined to an existing group whose members already covered them; "
      f"{len(lg.get('member_added', []))} memberships added to groups; {len(lg.get('role_change', []))} roles set (home / copy, or peer where no home is designated). Lists: `work/final/merge_log.json`.", '']
out['work/final/reconciliation_tables.md'] = L

for name, lines in out.items():
    open(S1 + '/' + name, 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
print('\n'.join(SUM))
