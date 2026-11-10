#!/usr/bin/env python3
"""Line B extractor: one Conductor session -> every page it loaded and every act that followed.

Read-only. Uses the tooling's own conversation reader (oc_claude_view.conversation), the same one `oc.sh peek`
uses, so message indexes match `peek --index` numbering.

usage: extract_session.py SID [--out FILE] [--full-acts]
       extract_session.py --ignitions SID [SID ...]   (one line per session: first user text + first reads)
"""
import argparse, json, re, sys, datetime

SCRIPTS = '/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts'
sys.path.insert(0, SCRIPTS)
from oc_claude_view import conversation  # noqa: E402
from oc_client import tool_output_text  # noqa: E402
from oc_common import msg_tokens, msg_created, msg_type, msg_text  # noqa: E402

AP = re.compile(r'\[ap:[A-Z0-9]{6}\]|\b[0-9a-f]{8}\b')
READ_VERBS = {
    'node': {'read', 'search', 'scry', 'ancestors', 'resolve', 'describe', 'export'},
    'anchor': {'dock.peek', 'dock.render', 'dock.list', 'dock.get_description', 'point.read', 'point.resolve', 'search', 'describe'},
    'glimpse': {'run', 'estate', 'describe', None},
    'beacon': {'snippet', 'resolve', 'check', 'describe'},
    'lightning_rod': {'gather', 'render_tags', 'render_search', 'render_symbols', 'render_nodes', 'describe'},
    'slice_group': {'list', 'get', 'render', 'sift', 'merge.render', 'purge.preview', 'describe'},
    'system': {'ping', 'broker.status', 'config.get', 'job.status', 'archives.list', 'describe', 'cache.refresh'},
    'tag': {'purge.preview', 'describe'},
}
READ_SHELL = re.compile(r'^\s*(cd [^&;]+(&&|;)\s*)*(cat|head|tail|ls|grep|rg|find|wc|git (log|status|diff|show|rev-parse|branch|worktree list)|sed -n|python3? -c|jq|stat|date|echo)\b')
SEAT_SHELL = re.compile(r'oc_seat\.sh\s+(quick|dispatch|fork|resume|wait|info|socket|forklift)|oc\.sh\s+(ask|steer|telemetry|peek|view|search|seat)|oc_self_resume|oc_launch')


def family_of(name):
    n = (name or '').replace('mcp__workflowy__', 'workflowy_')
    if n.startswith('workflowy_'):
        return n[len('workflowy_'):]
    return n


def classify(name, inp):
    """('read'|'act'|'wait'|'meta', family, verb, handle)"""
    fam = family_of(name)
    verb = None
    handle = None
    if isinstance(inp, dict):
        verb = inp.get('verb')
        params = inp.get('params') if isinstance(inp.get('params'), dict) else {}
        for k in ('node_handle', 'dock_handle', 'root_handle', 'handle', 'parent_handle', 'source_handle', 'group_handle', 'ap_id', 'file_path'):
            if params.get(k):
                handle = params.get(k)
                break
        if handle is None and isinstance(params.get('render_spec'), (str, dict)):
            handle = params.get('render_spec')
    if fam in READ_VERBS:
        return ('read' if verb in READ_VERBS[fam] else 'act'), fam, verb, handle
    if fam in ('context_status', 'mcp__context__context_status'):
        return 'meta', 'context', None, None
    if fam in ('read', 'Read', 'grep', 'Grep', 'glob', 'Glob', 'webfetch', 'WebFetch', 'websearch', 'WebSearch'):
        h = inp.get('file_path') or inp.get('filePath') or inp.get('path') or inp.get('pattern') if isinstance(inp, dict) else None
        return 'read', 'file', fam.lower(), h
    if fam in ('shell', 'bash', 'Bash'):
        cmd = (inp.get('command') if isinstance(inp, dict) else str(inp)) or ''
        m = SEAT_SHELL.search(cmd)
        if m:
            sub = m.group(1) or m.group(2) or 'self_resume'
            if sub in ('wait',):
                return 'wait', 'seat', sub, None
            if sub in ('info', 'socket', 'telemetry', 'peek', 'view', 'search', 'seat'):
                return 'read', 'seat', sub, None
            return 'act', 'seat', sub, None
        if READ_SHELL.search(cmd):
            return 'read', 'shell', 'read', None
        return 'act', 'shell', 'cmd', None
    if fam in ('edit', 'Edit', 'write', 'Write', 'patch', 'apply_patch', 'multiedit', 'MultiEdit'):
        return 'act', 'file', fam.lower(), (inp.get('file_path') or inp.get('filePath')) if isinstance(inp, dict) else None
    if fam in ('TaskStop', 'taskstop', 'todowrite', 'TodoWrite'):
        return 'meta', fam, None, None
    return 'act', fam, verb, handle


def tool_pieces(m):
    out = []
    for p in (m.get('content') or []):
        if p.get('type') == 'tool':
            st = p.get('state') or {}
            out.append((p, st))
    return out


def text_of(m, kind):
    return '\n'.join((p.get('text') or '') for p in (m.get('content') or []) if p.get('type') == kind)


def est(ms):
    if not isinstance(ms, (int, float)):
        return None
    return (datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc) - datetime.timedelta(hours=5)).strftime('%Y-%m-%d %H:%M:%S EST')


def extract(sid, full_acts=False, crop_out=600, crop_in=None, full_reads=False):
    read = conversation(sid)
    msgs = read['messages']
    rows = []
    first_act = None
    last_ctx = None
    for idx, m in enumerate(msgs):
        t = msg_type(m)
        clock = m.get('time') or {}
        row = {'idx': idx, 'type': t, 'created': msg_created(m), 'created_est': est(msg_created(m)),
               'completed': clock.get('completed')}
        if t == 'assistant':
            tk = msg_tokens(m) if 'tokens' in m else None
            if tk:
                ctx = (tk.get('input') or 0) + (tk.get('cache') or {}).get('read', 0) + (tk.get('cache') or {}).get('write', 0)
                row['ctx_in'] = ctx
                row['out_tokens'] = tk.get('output')
                last_ctx = ctx
            th = text_of(m, 'reasoning')
            tx = text_of(m, 'text')
            if th:
                row['thinking'] = th if full_acts else th[:2500]
            if tx:
                row['text'] = tx if full_acts else tx[:2500]
            tools = []
            for p, st in tool_pieces(m):
                inp = st.get('input')
                kind, fam, verb, handle = classify(p.get('name'), inp)
                outs = tool_output_text(st) or ''
                if not outs and st.get('error'):
                    e = st.get('error')
                    outs = 'ERROR: ' + str(e.get('message') if isinstance(e, dict) else e)
                inp_s = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False, default=str)
                ent = {'name': p.get('name'), 'kind': kind, 'family': fam, 'verb': verb,
                       'handle': handle if isinstance(handle, str) else json.dumps(handle, ensure_ascii=False) if handle else None,
                       'status': st.get('status'), 'in_chars': len(inp_s or ''), 'out_chars': len(outs),
                       'out_head': outs if (full_reads and kind == 'read') else outs[:crop_out]}
                tstart = (st.get('time') or {}).get('start') if isinstance(st.get('time'), dict) else None
                tend = (st.get('time') or {}).get('end') if isinstance(st.get('time'), dict) else None
                if tstart and tend:
                    ent['tool_ms'] = tend - tstart
                if kind == 'act' or kind == 'wait':
                    ent['input'] = inp_s if (full_acts or crop_in is None) else inp_s[:crop_in]
                    ent['cites'] = sorted(set(AP.findall(inp_s or '')))
                    if first_act is None and kind == 'act':
                        first_act = idx
                else:
                    ent['input'] = inp_s[:400]
                tools.append(ent)
            if tools:
                row['tools'] = tools
        else:
            txt = msg_text(m) or ''
            row['text'] = txt if (full_acts or idx == 0) else txt[:2500]
        rows.append(row)
    return {'sid': sid, 'copy': read.get('label'), 'n_messages': len(msgs), 'first_act_idx': first_act, 'messages': rows}


def ignition(sid):
    try:
        d = extract(sid, crop_out=160, crop_in=300)
    except Exception as e:  # noqa: BLE001
        return {'sid': sid, 'error': str(e)}
    msgs = d['messages']
    first_user = next((r.get('text', '') for r in msgs if r['type'] in ('user',)), '')
    reads = []
    for r in msgs:
        if d['first_act_idx'] is not None and r['idx'] >= d['first_act_idx']:
            break
        for t in r.get('tools', []):
            if t['kind'] == 'read':
                reads.append([t.get('handle') or t.get('verb'), t['family'] + '.' + str(t.get('verb')), t['out_chars'], (t.get('out_head') or '').split('\n')[0][:150], r['idx'], round((r['created'] - msgs[0]['created']) / 1000, 1), r.get('ctx_in')])
    ctx_at_first_act = None
    for r in msgs:
        if r['idx'] == d['first_act_idx']:
            ctx_at_first_act = r.get('ctx_in')
    t0 = msgs[0]['created'] if msgs else None
    tfa = next((r['created'] for r in msgs if r['idx'] == d['first_act_idx']), None)
    return {'sid': sid, 'n': d['n_messages'], 'first_act_idx': d['first_act_idx'],
            'startup_s': round((tfa - t0) / 1000, 1) if (tfa and t0) else None,
            'ctx_at_first_act': ctx_at_first_act, 'ignition': first_user[:700], 'reads_before_first_act': reads}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('sids', nargs='*')
    ap.add_argument('--out')
    ap.add_argument('--full-acts', action='store_true')
    ap.add_argument('--ignitions', action='store_true')
    ap.add_argument('--full-reads', action='store_true')
    a = ap.parse_args()
    if a.ignitions:
        for s in a.sids:
            print(json.dumps(ignition(s), ensure_ascii=False), flush=True)
        sys.exit(0)
    for s in a.sids:
        d = extract(s, full_acts=a.full_acts, full_reads=a.full_reads)
        txt = json.dumps(d, ensure_ascii=False, indent=1)
        if a.out:
            open(a.out, 'w').write(txt)
        else:
            print(txt)
