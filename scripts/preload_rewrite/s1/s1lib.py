"""Shared constants and helpers for the S1 segment table (read by seg_tokens.py, validate.py, render_md.py).
The vocabularies here are the rubric's; change them only together with rubric.md."""
import json, os

ROOT = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/conductor-preload-VSDYWR'
SNAP = ROOT + '/snapshot'
S1 = ROOT + '/s1'

TOPICS = ['role', 'human', 'startup', 'entry', 'resume', 'policy', 'briefs-steers', 'dispatch', 'roster', 'launch',
          'light-workers', 'clauses', 'code-context', 'records', 'history', 'decisions', 'verification', 'state',
          'tooling', 'program-shape']
KINDS = ['rule', 'procedure', 'schema', 'table', 'rationale', 'example', 'pointer', 'framing']
NORMATIVE_KINDS = {'rule', 'procedure', 'schema', 'table'}
READERS = ['conductor', 'workers', 'manager', 'prompt-authors', 'human']
MODEL_TARGETS = ['gpt', 'claude', 'deepseek', 'grok', 'glm', 'kimi', 'harness:opencode', 'harness:claude-code']
AUTHORITY = ['grants', 'limits', 'both', 'neither']
DUP_STATUS = ['deliberate', 'accidental']
DUP_ROLE = ['home', 'copy', 'peer']
FROZEN_TYPES = ['cli', 'title', 'line', 'key', 'literal', 'output']
SUPPORT_DUTIES = ['navigator', 'human_accounts', 'test_analyst', 'prompt_author', 'consolidator', 'planners',
                  'parallelization']
WHO_FIXED = ['C', 'W', 'M', 'PA', 'H', 'any']
MODALS = ['must', 'may', 'never', 'should']
TRIGGERS = [
    'on-quick-program', 'on-seed', 'on-bootstrap', 'on-resume', 'on-halt-ruling', 'on-seal-request',
    'on-human-conversation', 'on-human-message', 'before-worker-launch', 'before-full-dispatch',
    'before-quick-prompt', 'before-gpt-prompt', 'before-author-prompt', 'before-role-first-dispatch',
    'before-seat', 'before-code-worker', 'on-map-handed', 'after-code-unit', 'on-worker-return',
    'on-verdict-return', 'on-navigator-return', 'before-decision', 'on-halt-question', 'before-audit-dispatch',
    'on-consolidation', 'on-policy-amend', 'before-ledger-write', 'on-tests-program', 'before-long-wait',
    'on-dispatch-death', 'on-worker-question', 'on-redirect-worker', 'on-tether-advance', 'at-context-threshold',
    'at-final-stop', 'on-recipe-read', 'on-example-writing', 'on-todo-batch', 'on-fan-out', 'on-recon-source',
    'on-follow-up-seat']
KEYS = ['id', 'file', 'lines', 'title', 'chars', 'tokens', 'load_today', 'topic', 'topics_secondary', 'kind',
        'rationale_inside', 'needed_when', 'needed_when_basis', 'needed_when_cite', 'needed_when_also', 'read_claim',
        'discovery', 'readers', 'model', 'model_note', 'authority', 'authority_note', 'duplicate', 'frozen',
        'worker_obligation', 'support_duty', 'rules', 'notes']

# Named sections, from MANIFEST.md, of the pages INIT or the shelf reads only in part.
STARTUP_SECTIONS = {  # always_partial pages: lines loaded by rule at every start (title/intro lines included)
    '21_ap-J01J2M_map-refresh.md': [(1, 12), (27, 35), (67, 77)],
    '22_ap-H7FOFB_seats-package-manager.md': [(1, 21)],
}
NAMED_SECTIONS = {  # conditional-partial pages: sections read by heading at their own trigger
    '25_ap-VL689Q_consolidation.md': [(9, 22), (108, 141)],
    '27_ap-TRNPMZ_remediation-chain.md': [(5, 59)],
}
BASE_IDS = {'base/claude-conductor-assembled.md': 'B1', 'base/opencode-agent-conductor.md': 'B2',
            'base/opencode-agents-AGENTS.md': 'B3', 'base/oc_launch-compose_ignition.py': 'B4'}


def calibration():
    return json.load(open(S1 + '/page_calibration.json'))


def file_lines(name):
    return open(f'{SNAP}/{name}', encoding='utf-8').read().split('\n')


def span_chars(lines, start, end):
    """Characters of lines start..end (1-based, inclusive), each with its newline where the file has one."""
    n = len(lines)
    return sum(len(lines[i - 1]) + (1 if i < n else 0) for i in range(start, end + 1))


def read_jsonl(path):
    out = []
    for i, line in enumerate(open(path, encoding='utf-8'), 1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise SystemExit(f'{path}:{i}: bad JSON: {e}')
    return out


def expand_model(m):
    if m == 'all' or m is None:
        return {'self': {'targets': 'all', 'exclusive': False}, 'dispatch': {'targets': 'all', 'exclusive': False}}
    return m


def in_ranges(start, end, ranges):
    return any(a <= start and end <= b for a, b in ranges)


def overlaps(start, end, ranges):
    return any(not (end < a or start > b) for a, b in ranges)
