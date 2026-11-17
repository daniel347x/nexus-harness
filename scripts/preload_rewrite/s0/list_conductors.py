import json, sys, datetime
EXP = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/program-time-recon/exports/'
def est(ms):
    return (datetime.datetime.utcfromtimestamp(ms/1000) - datetime.timedelta(hours=5)).strftime('%m-%d %H:%M')
out = []
for p in ['GRC9YD','6MU3WV','SWSMP1','0T4L06','ZN65YR']:
    d = json.load(open(EXP + p + '_ext.json'))
    for s in d['sessions']:
        if s.get('role') != 'CONDUCTOR':
            continue
        out.append(dict(prog=p, sid=s['sid'], title=s.get('title','')[:110], backend=s.get('backend'), start=s['start'], end=s['end'], wall_min=round(s['wall_ms']/60000,1), steps=s.get('steps')))
out.sort(key=lambda r: (r['prog'], r['start']))
for r in out:
    print(r['prog'], str(r['backend'] or 'opencode')[:6], est(r['start']), est(r['end']), str(r['wall_min']).rjust(6), str(r['steps']).rjust(4), r['sid'], '|', r['title'])
json.dump(out, open('/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/program-time-recon/B/conductors_index.json','w'), indent=1)
