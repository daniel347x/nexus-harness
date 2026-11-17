"""Build s3/handles.jsonl (outline code -> shadow node -> live page) from the skeleton's scry export, and the 🔗 Handle map note.
    python3 -I s3/scripts/make_handles.py [ap_ids.json]"""
import contextlib, io, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
S3 = os.path.join(ROOT, 's3'); sys.path.insert(0, os.path.join(S3, 'scripts'))
with contextlib.redirect_stdout(io.StringIO()):
    import build_skeleton as BS  # noqa: E402  (re-generates the same etch payload; used for title())
from nodes import NODES  # noqa: E402
APS = json.load(open(sys.argv[1], encoding='utf-8')) if len(sys.argv) > 1 else {}
d = json.load(open(os.path.join(S3, 'work/skeleton_scry.json'), encoding='utf-8'))
t2c = {BS.title(c): c for c in NODES if c not in ('BASE', 'C-UBT', 'C-PPF')}
rows, groups = {}, {}

def walk(n, parent_code=None):
    code = t2c.get(n['name'])
    if code:
        rows[code] = dict(code=code, title=n['name'], shadow_uuid=n['id'], shadow=n['id'][:8], ap_id=APS.get(code),
                          live=NODES[code]['live'], parent=NODES[code]['parent'], level=NODES[code]['level'],
                          trigger=NODES[code]['trigger'], rationale_uuid=None)
    elif n['name'] == 'Rationale' and parent_code:
        rows[parent_code]['rationale_uuid'] = n['id']
    else:
        groups[n['name']] = n['id']
    for c in n.get('children') or []:
        walk(c, code or parent_code if n['name'] != 'Rationale' else parent_code)

for top in d['nodes']:
    walk(top)
groups['🧭 Shadow Toolkit · candidate (S3)'] = d['export_root_id']
missing = [c for c in t2c.values() if c not in rows]
with open(os.path.join(S3, 'handles.jsonl'), 'w', encoding='utf-8') as fh:
    for c in NODES:
        if c in rows:
            fh.write(json.dumps(rows[c], ensure_ascii=False) + '\n')
    for live, why in (('[ap:CDRDBM]', 'C-UBT'), ('[ap:EVN89Y]', 'C-PPF')):
        fh.write(json.dumps(dict(code=why, title=NODES[why]['title'], shadow_uuid=None, shadow=None, ap_id=None, live=live,
                                 parent=None, level=2, trigger=NODES[why]['trigger'], rationale_uuid=None, note='read live; not rewritten'), ensure_ascii=False) + '\n')
md = ['Outline code → shadow node (cite this handle inside the shadow) → the live page it rewrites at S5 (`new` = the page moves into the live Toolkit with its AP-ID). '
      'Generated: `s3/handles.jsonl`. Pages the shadow does not rewrite are cited by live handle.', '',
      '| code | shadow | AP-ID | live | page |', '|---|---|---|---|---|']
for c in NODES:
    if c in rows:
        r = rows[c]
        md.append(f"| {c} | {r['shadow']} | {r['ap_id'] or ''} | {r['live']} | {r['title'][:90]} |")
md += ['', 'Groups: ' + ' · '.join(f'{k} `{v[:8]}`' for k, v in groups.items())]
open(os.path.join(S3, 'work/handle_map.md'), 'w', encoding='utf-8').write('\n'.join(md) + '\n')
print('mapped', len(rows), 'missing', missing, 'groups', len(groups))
print(json.dumps({c: rows[c]['shadow'] for c in rows if rows[c]['live'] == 'new'}))
