"""Page-section atlas from the exact page text a Conductor loaded (full read outputs of a session extract).
Writes pages/‹handle›.md (the page text as loaded) and page_atlas.json (sections with line ranges and sizes)."""
import json, re, sys, os
out = {}
for f in sys.argv[1:]:
    d = json.load(open(f))
    for r in d['messages']:
        for t in r.get('tools', []):
            if t['kind'] != 'read' or t['family'] not in ('node', 'anchor'):
                continue
            if t.get('verb') not in ('read', 'point.read'):
                continue
            h = t.get('handle')
            txt = t.get('out_head') or ''
            if not h or len(txt) < 500 or (h in out and out[h]['chars'] >= len(txt)):
                continue
            lines = txt.split('\n')
            title = lines[0][:220]
            secs = []
            cur = None
            for i, ln in enumerate(lines, 1):
                m = re.match(r'^(#{1,4})\s+(.*)', ln)
                if m:
                    if cur: cur['end'] = i - 1; secs.append(cur)
                    cur = {'level': len(m.group(1)), 'heading': m.group(2)[:160], 'start': i}
            if cur: cur['end'] = len(lines); secs.append(cur)
            for s in secs:
                s['chars'] = sum(len(x) + 1 for x in lines[s['start']-1:s['end']])
            safe = re.sub(r'[^A-Za-z0-9]', '_', h)
            open(f'pages/{safe}.md', 'w').write(txt)
            out[h] = {'title': title, 'chars': len(txt), 'lines': len(lines), 'file': f'pages/{safe}.md', 'sections': secs, 'from_session': d['sid']}
json.dump(out, open('page_atlas.json', 'w'), indent=1, ensure_ascii=False)
for h, v in sorted(out.items(), key=lambda kv: -kv[1]['chars']):
    print(f"{h:14} {v['chars']:7} chars {len(v['sections']):3} secs | {v['title'][:110]}")
