"""Line F's guards, each proven to bite (contract rev 1 [ap:HHYXMF] §3, §8, §10): it passes on the tree, fails on a
planted violation, and passes again once the plant is gone.

- **One copy of every rule.** No function outside ``catalog/rules.py`` may carry a rule's body (renamed or not), and
  no module may define a rule or an old rule name except as the re-export the move left behind.
- **A read costs what it returns.** ``test_claude_cost_reads.check`` refuses a read whose work grows with the records
  kept, and accepts one whose work follows the rows it returns.
- **A walk costs what it selects** (§8's sparse window and large selection). ``test_claude_cost_reads.check_walk``
  refuses a first page that scans the store, a later page that rebuilds the selection, a walk over ``c·W`` and a walk
  that loses rows, and accepts one that gathers and sorts once and then slices.
"""
import ast
import shutil
from pathlib import Path

import test_claude_cost_reads as cost
from claude_headless.catalog import rules

SCRIPTS = Path(__file__).resolve().parent
RULES = SCRIPTS / 'claude_headless' / 'catalog' / 'rules.py'
RULE_NAMES = ('recency', 'is_kept', 'is_live', 'program_of', 'is_busy', 'collection_refusal', 'card_of',
              'start_settled', 'socket_core', 'model_key', 'quota_group', 'summary_of')
OLD_NAMES = ('list_live', 'list_kept_regardless_of_age', 'list_recency', 'list_program', 'seat_busy', 'session_row')


class _Canonical(ast.NodeTransformer):
    """Local names and arguments renamed by first appearance, so a renamed copy of a rule still matches."""

    def __init__(self):
        self.names = {}

    def _name(self, name):
        return self.names.setdefault(name, f'v{len(self.names)}')

    def visit_Name(self, node):
        return ast.copy_location(ast.Name(id=self._name(node.id), ctx=node.ctx), node)

    def visit_arg(self, node):
        return ast.copy_location(ast.arg(arg=self._name(node.arg)), node)


def _body(node):
    """A function's arguments and body without its docstring, names canonical, as a comparable AST dump."""
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], 'value', None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    function = ast.FunctionDef(name='f', args=node.args, body=body, decorator_list=[], returns=None, type_params=[])
    return ast.dump(_Canonical().visit(ast.Module(body=[function], type_ignores=[])), annotate_fields=False)


def rule_bodies():
    tree = ast.parse(RULES.read_text(encoding='utf-8'))
    return {node.name: _body(node) for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in RULE_NAMES and len(node.body) > 2}


def rule_copies(paths):
    """Every second copy of a rule in ``paths`` (files or folders): (path, line, what)."""
    bodies = {body: name for name, body in rule_bodies().items()}
    files = [found for path in paths for found in (sorted(Path(path).rglob('*.py')) if Path(path).is_dir()
                                                   else [Path(path)])]
    copies = []
    for path in files:
        if path.resolve() == RULES.resolve():
            continue
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if _body(node) in bodies:
                copies.append((str(path), node.lineno, f'{node.name} copies rules.{bodies[_body(node)]}'))
            elif node.name in OLD_NAMES:
                copies.append((str(path), node.lineno, f'{node.name} is defined again (the rule moved to rules.py)'))
    return copies


def tree_paths():
    return [SCRIPTS / 'claude_headless', *sorted(SCRIPTS.glob('oc_*.py')),
            *sorted((SCRIPTS.parent / 'transcription-pane').glob('*.py'))]


def test_one_copy_of_every_rule_bites(tmp_path):
    assert set(rule_bodies()) >= {'recency', 'is_kept', 'is_live', 'program_of', 'is_busy', 'collection_refusal',
                                  'card_of'}
    assert rule_copies(tree_paths()) == []                         # passes on the tree
    source = RULES.read_text(encoding='utf-8')
    start = source.index('def is_busy(record):')
    copy = source[start:source.index('\n\n\n', start)].replace('def is_busy(record):', 'def looks_busy(row):')
    planted = tmp_path / 'planted.py'
    planted.write_text(copy.replace('record', 'row'), encoding='utf-8')
    found = rule_copies(tree_paths() + [planted])                  # fails on a planted, renamed copy
    assert len(found) == 1 and 'looks_busy copies rules.is_busy' in found[0][2]
    planted.unlink()
    assert rule_copies(tree_paths() + [tmp_path]) == []            # passes again once it is gone


def test_a_read_that_scans_fails_its_bound():
    case = cost.Case('planted', ask=None, rows=None, a=400, b=50_000)
    flat = {5000: (100, {'sql_steps': 900, 'py_events': 30_000, 'wall_ms': 1.0}),
            500000: (100, {'sql_steps': 950, 'py_events': 31_000, 'wall_ms': 1.1})}
    assert cost.check(case, flat) == []                            # passes: work follows the rows returned
    scanning = {5000: (100, {'sql_steps': 900, 'py_events': 30_000, 'wall_ms': 1.0}),
                500000: (100, {'sql_steps': 90_000, 'py_events': 3_000_000, 'wall_ms': 100.0})}
    problems = cost.check(case, scanning)                          # fails: the same answer costs what is kept
    assert any('sql_steps' in problem for problem in problems) and any('wall' in problem for problem in problems)
    assert cost.check(case, flat) == []                            # passes again


def test_a_walk_that_scans_fails_its_bounds():
    case = cost.Walk('planted', first=None, follow=None, selected=None)

    def page(steps, events, ms):
        return {'sql_steps': steps, 'py_events': events, 'wall_ms': ms}
    W = 50_010  # a large selection: one plan on the first page, then 500 slices
    good = [(100, page(900_000, 800_000, 40.0))] + [(100, page(2_000, 9_000, 2.0))] * 499 + [(10, page(500, 1_000, 1.0))]
    assert cost.check_walk(case, W, good, True) == []              # passes: gather and sort once, then slice
    rebuilds = good[:1] + [(100, page(900_000, 800_000, 40.0))] * 499 + good[-1:]
    problems = cost.check_walk(case, W, rebuilds, True)            # fails: every later page rebuilds the selection
    assert any(p.startswith('page 2:') for p in problems) and any(p.startswith('whole walk') for p in problems)
    scanning = [(10, page(5_000_000, 3_500_000, 2_700.0))]         # fails: a sparse window's first page scans
    problems = cost.check_walk(case, 10, scanning, True)
    assert any('first page: sql_steps' in p for p in problems) and any('first page: wall' in p for p in problems)
    assert any('returned 50000 rows of 50010' in p for p in cost.check_walk(case, W, good[:-1], True))  # loses rows
    assert cost.check_walk(case, W, good, True) == []              # passes again


def test_rules_import_without_the_host():
    import subprocess
    import sys
    probe = ('import sys; sys.path.insert(0, %r); import claude_headless.catalog.rules as r; '
             'assert "claude_headless.host" not in sys.modules, sorted(m for m in sys.modules if "claude" in m); '
             'print(r.is_busy({"state": "launching"}))' % str(SCRIPTS))
    done = subprocess.run([sys.executable, '-c', probe], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == 'True', done.stderr
    assert rules.is_busy({'state': 'launching'})
