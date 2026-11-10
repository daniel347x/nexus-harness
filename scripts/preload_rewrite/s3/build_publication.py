"""The look for Dan: one short section per outline node (s3/work/publication.md, captured as 📋 Mapping per outline node).
    python3 -I s3/scripts/build_publication.py"""
import collections, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
S3 = os.path.join(ROOT, 's3'); sys.path.insert(0, os.path.join(S3, 'scripts'))
from nodes import NODES, ORDER  # noqa: E402
M = [json.loads(l) for l in open(os.path.join(S3, 'mapping.jsonl'), encoding='utf-8')]
S = {k: collections.defaultdict(int, v) for k, v in json.load(open(os.path.join(S3, 'node_summary.json'), encoding='utf-8')).items()}
NEW = {'A13': 2600, 'A12': 600, 'A1': 250, 'A5': 200, 'A7': 100}

def ranges(rows):
    by = collections.defaultdict(list)
    for m in rows:
        by['base' if m['file'].startswith('base') else m['file'][:2]].append(tuple(m['lines']))
    out = []
    for f in sorted(by):
        rs = sorted(by[f]); merged = []
        for a, b in rs:
            if merged and a <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        out.append(f + ':' + ','.join(f'{a}-{b}' if a != b else f'{a}' for a, b in merged))
    return '; '.join(out)

CORR = [
 ('A3L 📒 R8 in full (new child of UNIVERSAL RULES)', 'the outline moves R8\'s Ledger detail "to its act" but names no home; a deferred part must be its own node (definition of done 3), read before the first Ledger item.'),
 ('C-TETHER 🔗 Tether receipts (new child of INIT)', 'tether receipts fire at returns (A8 step 6b) and at handoffs; the receipt rules (01-188) belong to neither module alone, and a rare act should not pull the whole Handoff module mid-session.'),
 ('A4 is two pages, not one', 'ConductorState schema [ap:U0PDIS] and CONTEXT REGIME [ap:EZ6JGQ] keep their own AP-IDs (both widely cited); one element, two nodes.'),
 ('A14 is two root notes', 'the BLOCKS Dock root note and the Toolkit Dock root note both change with INIT\'s read list (ruling item 5); the two peeks are live tool output.'),
 ('SEATS keeps its AP-ID for pre-passes, forks and lead seats; only the manifest-base part is new', 'every real StageConfiguration lists [ap:H7FOFB] as a required conductor clause and cites its §4c; the outline left "where SEATS §4 splits" open: §2–§4 (the manifest procedure), §5\'s base rules and §6 go to the new 🪑 Seat bases; §0, §1, §4b, §4c, §5\'s shared seat operations and §7 stay.'),
 ('Subshelves and SNAPSHOT MAP keep their own identities', 'the outline groups the SEATS, helper and RECON subshelves and SNAPSHOT MAP with the two seat pages as one read; each is an existing page or Dock root with its own handle, so each is its own node, read together.'),
 ('Dan\'s Brief Templates are read live, not rewritten', 'UNIVERSAL BRIEF TEMPLATE [ap:CDRDBM] and PRE-PASS AND FORKS [ap:EVN89Y] are Dan\'s own pages outside the Toolkit (S2b drafted them as analysis only); the rider lines are quoted verbatim in A5; any trim is Dan\'s call at HALT 2.'),
 ('C-MAINT 🛠️ Changing the Toolkit (new)', 'the outline\'s last C group ("adding a worker clause; the roster\'s rules for adding a role") collects four maintenance rows from three pages into one act-time node.'),
 ('C-RECIPES 📎 additions to live recipe pages (new, for S5)', 'the three unique glossary entries move to recipe pages the shadow does not otherwise rewrite; this node holds them until S5 applies them.'),
]

out = ['*S3 lead, leg 1 · the mapping in brief, for a ten-minute look (not a stop). Every one of the 818 rows of Astra\'s enhanced S1 table is mapped to exactly one outline node (822 entries after splitting three rows that needed two homes); the full ledger is `s3/mapping.jsonl` with its view `s3/mapping.md`, every judged exception in `s3/exceptions.md`. Opus tokens: today is S1\'s share of each row; expected subtracts S2b\'s measured trim of its page and half of each restatement inside the core, plus the new index lines.*', '']
tot = collections.Counter()
for n in ORDER:
    lv = NODES[n]['level']; tot[(lv, 't')] += S[n]['tokens']; tot[(lv, 'e')] += S[n]['expected'] + NEW.get(n, 0)
out += ['## Totals', '',
        f"- **Core (A, every start): {round(tot[(0,'t')]/1000,1)}K today → {round(tot[(0,'e')]/1000,1)}K expected** (Outline v1 estimated ~84K → ~60K). Today's figure includes the glossary rows that become one-line term entries.",
        f"- **First-worker batch (B15 + B16): {round(tot[(1,'t')]/1000,1)}K → {round(tot[(1,'e')]/1000,1)}K**, read with the first worker socket.",
        f"- **At its act (C, and R8 in full): {round(tot[(2,'t')]/1000,1)}K → {round(tot[(2,'e')]/1000,1)}K**; a session reads only its own acts' pages.",
        "- Base prompt and ignition: Claude Code 14.2K or OpenCode 11.0K (alternatives, Opus-equivalent): measured, unchanged.",
        '- Fates: ' + ', '.join(f'{k} {v}' for k, v in collections.Counter(m['fate_class'] for m in M).most_common()) + f"; {sum(m['exception'] for m in M)} judged exceptions, each with its reason.", '',
        '## Outline corrections (for the DECISION)', ''] + [f'{i}. **{a}**: {b}' for i, (a, b) in enumerate(CORR, 1)] + ['', '## Per outline node', '']
for n in ORDER:
    rows = [m for m in M if m['node'].replace('.R', '') == n]
    if not rows and n != 'A5d':
        continue
    s = S[n]; exc = [m for m in rows if m['exception']]
    line = (f"**{n} · {NODES[n]['title']}** ({NODES[n]['live']}) · {s['rows']} rows · {round(s['tokens'])} → {round(s['expected'] + NEW.get(n, 0))} Opus"
            + (f" (+{round(s['why_tokens'])} rationale)" if s['why_tokens'] else '') + f" · tier 1: {s['rules_t1_dest']} rules · from {ranges(rows) if rows else 'new text'}")
    out.append(line)
    if n == 'A5d':
        out.append('- New text only: the DeepSeek clerk block from [ap:U7BAYP] §4, read instead of A5 by a DeepSeek-stamped Conductor.')
    for m in exc:
        out.append(f"- ⚑ {m['id']} ({m['mech_node']} → {m['node']}): {m['reason']}")
    out.append('')
open(os.path.join(S3, 'work/publication.md'), 'w', encoding='utf-8').write('\n'.join(out))
print(len('\n'.join(out)), 'chars')
