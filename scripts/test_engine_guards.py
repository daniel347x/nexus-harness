"""The engine's guards (spec [ap:D0GOY0] §9), unit 1's part. Each guard is shown to bite on a planted violation, then
to pass on the repository as it is:

1. a module that writes another module's tables fails: at run time (the store's prefix rule) and in the code (engine
   code opens a write or a schema only as its own module);
2. Seats importing Meta, the Switchboard or the Desk fails;
3. a caller outside ``scripts/engine/`` opening the store's file directly fails.

Unit 2's Meta (spec [ap:VXED27] §9) adds four more, each planted and shown to bite:

4. Meta importing control code (the Switchboard, the Door, the keeper, Seats, or a module that sends, starts or
   stops a session; ``oc_seat`` only for its reads), except P3's exact file-and-name hold and watch-owner seams;
5. Meta writing Workflowy (a write verb called, or a writer named, from ``engine/meta/``);
6. Meta writing anything but ``meta_*`` tables and Meta's journal kinds (refused at run time, and the code scan of 1);
7. a production file outside ``engine/meta/`` naming a ``meta_*`` table (Program Core owns the table reads).

U03, a program's paused state (spec [ap:2UPBBM] §9 P1, §11 DoD 21–22), adds four, each planted and shown to bite:

8. the pause record's words (``program_pause``, ``paused_at``) in any Python or JavaScript but ``engine/meta/rules.py``,
   ``oc_pause.py``, ``oc_records_check.py`` and tests: one reader, one writer, one checker;
9. ``pause.changed`` recorded by any module but Meta (refused at run time, and no ``event(…, "pause.changed")`` call
   outside ``engine/meta/``);
10. ``rules.pause_now`` reading a clock (its own source, and every module function it calls);
11. a call of ``program_cards.group`` outside tests without ``pause=``: since P3 ``group`` takes its ``pause`` keyword
    and every caller passes it (staged as a strict expected failure from P1 until then; an ordinary test now).

D-1 ([ap:FJZJ5K] §9.2 item 1), the Desk's own module in the engine, adds three more, each planted and shown to bite:

12. the Desk (``engine/desk/``) writes as ``desk`` alone: a cross-module write into ``seats_*`` or ``meta_*`` is
    refused at run time and found in the code (guard 1 over the new package);
13. Seats never imports the Desk (``engine.desk``), absolutely or relatively (guard 2);
14. ``oc_desk.py`` never opens the store's file itself: the Desk enters through ``engine.desk`` (guard 3).

W1-F1 (spec [ap:N1Y42G] §9.2.7) adds one:

15. ``scripts/engine/room.py`` never spells the full live-phase set as a tuple, set or list literal; its running
    filter uses ``session_card.LIVE_PHASES``, the set's one home.

W1-F2.Join activates the same source-of-truth rules over production files repository-wide:
literal live-phase copies, non-live-to-settled formatting and direct zombie-blind process witnesses.
Every new scanner is first exercised against a planted violation; inherited hits remain real failures.

W2-A P1 ([ap:Z6W2VV] §6.1) adds the mailbox and Strand boundaries: each package owns its code, a declared
multi-module ``Store.write`` may cross only through the closed ``OUTBOX_WRITES`` allowlist (W2-B P1 completes it to
the mailbox's four sender pairs, the Desk mirror pair and the Strand's pair; W3-A P1 adds the docket's), Seats imports neither
``engine.msg`` nor ``engine.strand``, and neither package uses SQL ``json_extract``. W3-A P1 ([ap:QRST2K] §8 P1)
extends that to the docket: ``engine/dk/`` uses no SQL ``json_extract``, its ``Docket.step`` never resumes a
program's cards, Seats imports no ``engine.dk``, and the ``[ap:T10QLX]`` §6.8–§6.10 constructs stay out of it.

W4-C ([ap:0OECIY] §8 P6) adds its negative postconditions as five scanners, each discovered and planted by
``test_w4c_boom_guards_negative.py``: retired Boom JSON authority (``entry.json``/``run.json``/``program.json``/
``generation.json``) is gone from production code but the migrator; ``scripts/engine/prog/`` uses no SQL
``json_extract``; ``oc_view_cache.cache_sweep`` is retired; ``BoomBridge`` keeps no RAM ``kept``/``operations``
state; and ``oc_socket_wait`` writes no ``run.json`` and takes no ``cache.lock``.

W4-E ([ap:HO3JKL] §6.5) adds the constant-SQL rule and the four App backdoor guards:

16. every bulk ``Room.*`` listing issues a constant number of SQL statements per page: ``N=5`` and ``N=100``
    differ by zero statements, with at most two constant ``sqlite_master`` probes and zero per-row reads;
17. no non-test App file imports or names ``engine.meta.index``;
18. the retired P0 #3 / W4-B names (``listing_revision``, ``LISTING_*``, ``_EnginePauseCache``,
    ``_seals_ledger_stamp``, ``change_witness``) never return to production code;
19. ``PRAGMA data_version`` belongs to ``pane_tokens.py``'s own ``usage.sqlite`` connection, never the engine store;
20. only the background followers (and ``pane_room``'s own definitions) drain sessions or programs.

H04 (UnitBrief [ap:JAXQOI] rev 2, §1 item 4) adds the C23 guards for its one row-code registry, each planted and shown
to bite:

21. no private row-code table comes back to its former consumer: ``ROW_SEAT_ROLES`` and ``EXTRA_SEAT_ROLES`` in
    ``usage_db_sources.py``, ``ROW_KINDS`` and ``SEAT_KINDS`` in ``usage_db_lines.py``, ``_STAMP_ROW_ROLES`` or
    ``SUPPORTED`` in ``oc_telemetry.py``, ``SEAT_KINDS`` in ``oc_allocator.py``, and ``ROLE_GROUPS`` or
    ``ROLE_BLOCKS`` in ``engine/meta/rules.py``;
22. ``oc_stamp.py`` imports neither ``session_kinds``, ``engine`` nor ``tomllib``, deferred imports included;
23. ``config/role_codes.toml`` neither exists nor is named by any production file: one registry, no projection twin;
24. ``config/session_kinds.toml`` and ``config/standing_roles.toml`` name only live ``oc_stamp.ROWS`` codes and
    declare none of the registry's own tables (A5 separation).

C23 (H05 + H16, [ap:WJ02H1] §7) adds three: one record-kind map and one TOML reader across production ``scripts/``
(the S4 sweep's own vocabulary left alone), one NEXUS Dock-vocabulary owner across ``scripts/`` and
``transcription-pane/``, and the post-merge ``oc_export_layout`` link to ``record_kinds`` with its boundary
isolation and Guard 7 preservation.

H19 (H-IDs, [ap:WQO4VR] §6/§7, C23) adds five more, each planted and shown to bite: a duplicate AP, session,
Manager-Session or Desk/Memory id regex in an H19-migrated file, a live ``normalize_legacy_*`` call, a
``prefix_claude_host_uuid`` use outside ``claude_headless/``, a colon-packed item reason or colon-string equality,
and the English ``"different programs"`` socket-conflict match.

Sibling C23 `W6-Memory-Claims` ([ap:KLD8GG] rev 2 §6, `AT-A12..AT-A14`) adds three: no live v2
`meta`/`docs.state`/`canonical_ref` surface, no live Markdown claims reader, and no hardcoded SQLite census group set.

C23 (W6-Archive-Export, [ap:J9RX59] §6 AT-B10..AT-B12) adds three: no `is_quick_folder` or live `parts[3] == "quick"`
in `scripts/oc_export*.py`, no `git grep "node: "` in `oc_export.py` / `git ls-files ... CARD.md` in `oc_desk.py` /
`parse_header` outside `oc_export_manifest.py:backfill_from_git` & `oc_export_layout.py`, and no `--AP--` path regex
in `memory/l3_nexus.py` or uppercase `'Manager'` archive `sessions.role` writes/queries in `oc_history.py` &
`memory/l1_history.py`. Upstream host-enum exceptions remain distinct from archive roles; W6-Host-Store moves
the live Neon Manager memory inventory to typed `Room.sessions(backend="antigravity", kind="manager")`.

W6-Engine-Typed P8 (LOCKED [ap:L7WER9] rev 6 §9) adds its ten C23 guards, each planted and shown to bite: a SQL
``json_extract`` under ``scripts/engine/`` outside the two one-time schema backfills, a returned
``NO_CHINESE_PROGRAMS``, a resurrected ``seats_deliveries``, an excluded ``prog_records`` kind, a live
``parse_grill_note``, a ``^SUPPORT`` title regex, a ``seats_findings`` ``LIKE`` scan or ``startswith('workflowy')``,
a ``CONDUCTOR PAGE`` line or CLI argv sniff, a ``quick_policy``/``pause_record`` reader outside its closed allowlist,
and a shadow ``profile``/``leg_status``/``cursor_state`` column.

P7b adds guards 11–13: no private Meta role tables, no Room lifecycle bridge, and no host override of
Room generation or invented generation on a pre-card birth stub. Each is proved against temporary planted code.

C23 (W5-B.2, [ap:TE5SN4]) adds the one Boom SQL owner and the fail-closed answer seam: production Python outside
`scripts/engine/prog/boom.py` and `scripts/engine/room.py` spells no raw `prog_boom_*` SQL (the one-time
`boom_migrate.py` keeps its exemption only while it still writes the three tables), and `scripts/oc_view_run.py`
defines and calls no `_store_rows`, swallows no `StoreError` with `pass`, and `_account_entry` never turns a failed
verified body read into an empty body.

C23 (W5-B.6, [ap:TE5SN4]) adds the Batch 9 seams, each planted and shown to bite: `_room_watch_wait` is
retired repo-wide; `scripts/oc_view_now.py` imports no `engine.meta.index`, and neither NOW caller binds a
`meta_index` alias or reaches `room.meta`; `scripts/oc_engine.py` holds no raw `msg_messages` SQL;
`scripts/oc_common.py` names no `excepthook`; every production `store.schema` literal is registered in
`CODE_SCHEMA_MODULES`; and the constant-SQL rule extends to `Room.sessions(since/programs/launched_by)`,
`Room.program_reach` and `Room.mail_health`.

Tail Packet 3 (LOCKED [ap:MBG56M] rev 7, AT-T3-16) registers the relay owner, forbids SQL
``json_extract`` in its normalized packages, and traces every new Room lookup and bulk reader at
N=5 versus N=50, including report briefs, hand-up refs and the lumped relay snapshot.

W6-Host-Store adds planted retirement guards for the removed body tables, Projector and row files,
settled capability trims, scripts importing the pane, and automated Manager input attribution.

W5-B.9 adds the C23 allocator hold guard: callers consume the central active-only answer without
reimplementing its state predicate. Planted comprehensions, loops, aliases and local helpers prove the scan.
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
from pathlib import Path
import re
import shutil

import pytest

from engine.store import Store, StoreError, WriteRefused

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
ENGINE = SCRIPTS / "engine"
OWNERS = {"seats": "seats", "meta": "meta", "switchboard": "sb", "desk": "desk", "alloc": "alloc",
          "mark": "mark", "msg": "msg", "strand": "strand", "dk": "dk", "prog": "prog",
          "relay": "relay"}  # engine/<package>/ → the module its code writes as
# The closed cross-module outbox allowlist: W2-A P1's Strand loss pair, completed by W2-B P1 with the
# mailbox's four sender pairs (Seats, Desk, Switchboard and alloc write with "msg") and the Desk mirror
# pair ("msg", "desk"), by W3-A P1 with the docket's three (the docket with the mailbox, and the docket
# and the Desk both ways), by W4-A P8 with the tenure authority's own handover notice pair, by W4-B P1
# with the program records' three (its wait+wake transaction and its atomic four-module seal), and by
# W5-B.6 with the program records' seal convergence on the Desk's ruling state ("prog", "desk"). No other
# pair is declared; a unit adds its own pair only by landing it here.
OUTBOX_WRITES: frozenset[tuple[str, str]] = frozenset({
    ("strand", "msg"),
    ("dk", "msg"),
    ("dk", "desk"),
    ("desk", "dk"),
    ("desk", "msg"),
    ("msg", "desk"),
    ("seats", "msg"),
    ("msg", "seats"),
    ("sb", "msg"),
    ("alloc", "msg"),
    ("prog", "msg"),
    ("prog", "seats"),
    ("prog", "dk"),
    ("prog", "desk"),
    ("meta", "prog"),   # W6-Engine-Typed typed_migrate.py's one atomic cutover commit only
})

PRUNE = {".git", "node_modules", "__pycache__", ".pytest_cache", ".venv", ".venv-wsl", "venv"}
STORE_FILE = "engine" + ".sqlite3"   # spelled apart, so this guard does not find itself
STORE_PLACE = ("default_path", "OC_ENGINE_DIR", "opencode-companion/engine", STORE_FILE)
# W6-Alloc's typed API consumers name the authority in prose and payload provenance, not as a SQLite opener.
# Only the names arm is exempt; connecting to a literal engine path or default_path still fails in these files.
STORE_FILE_MENTIONS = frozenset({
    "scripts/claude_crunch.py", "scripts/oc_allocator_cockpit.py", "scripts/oc_allocator_compile.py",
    "scripts/oc_allocator_loop.py", "scripts/oc_allocator_queue.py", "scripts/oc_allocator_statements.py",
    "scripts/oc_meta.py", "scripts/oc_posture.py", "scripts/oc_seat_posture.py", "scripts/oc_view_research.py",
})
# The certified allocator's pre-migration Conductor lookup probes these two legacy tables read-only.
# These are table-scoped seams, never a whole-file exception or permission to call retired index readers.
META_LEGACY_READ_SEAMS = {
    "scripts/engine/alloc/store.py": frozenset({"meta_programs", "meta_tenures"}),
    "scripts/oc_room.py": frozenset({"meta_programs", "meta_tenures"}),
    "scripts/oc_allocator_queue.py": frozenset({"meta_programs", "meta_tenures"}),
    "scripts/oc_allocator_loop.py": frozenset({"meta_programs", "meta_tenures"}),
}


def _f2_retired_closure_readers(scripts):
    retired = {"CLOSED_FIELD", "_last_read_path", "_remember", "_last_read", "_line_name",
               "line_closed", "look_closed", "_recorded_blocks", "recorded_blocks"}
    found = []
    for path in python_files(scripts):
        if path.name.startswith("test_") or "fixtures" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (path.name == "oc_seat_posture.py" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name in retired):
                found.append(f"{path.name}:{node.lineno} retired closure reader {node.name}")
            if isinstance(node, ast.ImportFrom) and node.module == "oc_seat_posture":
                for alias in node.names:
                    if alias.name in retired:
                        found.append(f"{path.name}:{node.lineno} imports retired closure reader {alias.name}")
            if isinstance(node, ast.Call) and (
                    isinstance(node.func, ast.Name) and node.func.id == "closed_families"
                    or isinstance(node.func, ast.Attribute) and node.func.attr == "closed_families"):
                for key in node.keywords:
                    if key.arg in ("recorded", "last_known"):
                        found.append(f"{path.name}:{node.lineno} uses retired closure fallback {key.arg}")
    return found


def test_alloc_package_registration_and_zero_json_selection(tmp_path):
    from engine.alloc import schema
    from engine.store import MODULES
    assert "alloc" in MODULES and OWNERS["alloc"] == "alloc"
    assert len(schema.ALLOC_CORE_TABLES) == 2 and len(schema.ALLOC_TABLES) == 17
    for path in python_files(ENGINE / "alloc"):
        assert "json_extract" not in path.read_text(encoding="utf-8").lower(), path
    assert not any("json_extract" in table.lower() for table in schema.ALLOC_TABLES)
    with Store.open(tmp_path / "engine.sqlite3") as store:
        schema.ensure(store)
        created = {row["name"] for row in store.read(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'alloc\\_%' ESCAPE '\\'")}
        assert created == set(schema.ALLOC_TABLES), sorted(set(schema.ALLOC_TABLES) ^ created)


def _t3_json_extract_violations(engine: Path) -> list[str]:
    """The normalized Tail Packet 3 packages cannot select queried fields from JSON."""
    targets = [*python_files(engine / "relay"),
               *(engine / "prog" / name for name in ("cards.py", "reports.py", "rows.py")),
               engine / "seats" / "forks.py"]
    return [path.relative_to(engine).as_posix() for path in targets
            if path.is_file() and re.search(r"\bjson_extract\s*\(", path.read_text(encoding="utf-8"), re.I)]


def test_relay_package_registration_and_zero_json_extract(tmp_path):
    from engine.store import MODULES

    assert "relay" in MODULES
    assert OWNERS["relay"] == "relay"
    assert foreign_writes(ENGINE) == []
    assert _t3_json_extract_violations(ENGINE) == []
    planted = tmp_path / "engine"
    (planted / "relay").mkdir(parents=True)
    (planted / "relay" / "bad.py").write_text(
        "def steal(store):\n    with store.write('prog') as tx:\n"
        "        tx.execute('SELECT JSON_EXTRACT (body, \"$.state\") FROM relay_series')\n",
        encoding="utf-8")
    assert _t3_json_extract_violations(planted) == ["relay/bad.py"]
    assert foreign_writes(planted) == ["relay/bad.py:2 relay code writes as 'prog'"]


def test_mark_package_registration_and_zero_json_extract(tmp_path):
    from engine.mark import schema
    from engine.store import MODULES
    assert "mark" in MODULES and OWNERS["mark"] == "mark"
    assert schema.SCHEMA_NAME == "mark"
    for path in python_files(ENGINE / "mark"):
        assert "json_extract" not in path.read_text(encoding="utf-8").lower(), path
    assert foreign_writes(ENGINE) == []
    with Store.open(tmp_path / "engine.sqlite3") as store:
        schema.ensure(store)
        store.schema("meta.mark_probe", ("CREATE TABLE IF NOT EXISTS meta_sessions(id TEXT PRIMARY KEY)",))
        store.schema("seats.mark_probe", ("CREATE TABLE IF NOT EXISTS seats_mark_probe(id TEXT PRIMARY KEY)",))
        for table in ("meta_sessions", "seats_mark_probe"):
            with pytest.raises(WriteRefused), store.write("mark") as tx:
                tx.execute(f"INSERT INTO {table}(id) VALUES ('forbidden')")
        assert not store.read("SELECT * FROM meta_sessions")
        assert not store.read("SELECT * FROM seats_mark_probe")


def test_f2_retired_closure_readers_are_deleted_and_planted_import_bites(tmp_path):
    sample = tmp_path / "scripts"
    sample.mkdir()
    (sample / "oc_seat_posture.py").write_text("def line_closed(block):\n    return set()\n")
    (sample / "oc_caller.py").write_text("from oc_seat_posture import recorded_blocks\n"
                                       "closed_families(program, last_known=True)\n")
    assert len(_f2_retired_closure_readers(sample)) == 3
    assert _f2_retired_closure_readers(SCRIPTS) == []


def test_f2_admission_does_not_read_workflowy_closures_or_legacy_look():
    path = ENGINE / "switchboard" / "admission.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "_recorded"
                   for n in ast.walk(tree))
    assert "state.json" not in path.read_text(encoding="utf-8")
    assert not engine_imports_beyond(ENGINE, "switchboard")


def _f2_optimizer_dispatch_hooks(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name == "oc_optimizer" for a in node.names):
            found.append(node.lineno)
        if isinstance(node, ast.ImportFrom) and node.module == "oc_optimizer":
            found.append(node.lineno)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                isinstance(node.func.value, ast.Name) and node.func.value.id == "oc_optimizer"):
            found.append(node.lineno)
    return found


def test_f2_launchers_and_runtime_adapters_have_zero_optimizer_dispatch_hook(tmp_path):
    paths = [SCRIPTS / "oc_seat.py", SCRIPTS / "oc_launch.py",
             SCRIPTS / "claude_headless" / "host.py", SCRIPTS / "claude_headless" / "antigravity.py"]
    assert all(not _f2_optimizer_dispatch_hooks(p) for p in paths)
    planted = tmp_path / "planted.py"
    planted.write_text("import oc_optimizer\noc_optimizer.cmd_start(program)\n")
    assert _f2_optimizer_dispatch_hooks(planted) == [1, 2]


def python_files(root: Path):
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in PRUNE and not d.startswith(".venv")]
        for name in files:
            if name.endswith(".py"):
                yield Path(folder) / name


# ------------------------------------------------------------------ the three guards, each over a tree

def _w5b9_delivery_hooks(scripts: Path) -> list[str]:
    """No production callback wiring may turn Mail admission into delivery."""
    found = []
    for path in python_files(scripts):
        if path.name.startswith("test_") or "fixtures" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if ((isinstance(node, ast.Attribute) and node.attr == "on_delivered")
                    or (isinstance(node, ast.keyword) and node.arg == "on_delivered")):
                found.append(f"{path.relative_to(scripts)}:{node.lineno} retired delivery hook wiring")
    return found


def test_w5b9_no_delivery_hook_wiring_and_planted_violation(tmp_path):
    (tmp_path / "oc_caller.py").write_text("args.on_delivered = callback\nsend(on_delivered=callback)\n")
    assert len(_w5b9_delivery_hooks(tmp_path)) == 2
    assert _w5b9_delivery_hooks(SCRIPTS) == []


def _w5b9_hold_state_filters(scripts: Path) -> list[str]:
    """Find active-state predicates derived from allocator_holds, not unrelated queue or history rows.

    Follow lexical bindings through answers, item projections, comprehensions, loops and module-local
    helper arguments. An explicit active_only=False is history, not the active-only reader contract.
    This is a source guard, not Python execution or a second allocator policy.
    """
    found = []
    scope_types = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                   ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
    for path in python_files(scripts):
        if path.name.startswith("test_") or {"tests", "fixtures"} & set(path.parts):
            continue
        source = path.read_text(encoding="utf-8")
        if "allocator_holds" not in source:
            continue
        tree = ast.parse(source)
        owners, outer, bindings, definitions = {}, {}, {}, {}

        def index(node, scope):
            owners[node] = scope
            if isinstance(node, scope_types):
                outer[node] = scope
                scope = node
            for child in ast.iter_child_nodes(node):
                index(child, scope)

        index(tree, tree)

        def lookup(scope, name, table):
            while scope is not None:
                key = (scope, name)
                if key in table:
                    return key
                scope = outer.get(scope)
            return None

        def bind(target, value):
            for name in ast.walk(target):
                if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store):
                    bindings.setdefault((owners[name], name.id), []).append(value)

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                    bindings.setdefault((node, arg.arg), [])
                if not isinstance(node, ast.Lambda):
                    definitions[(owners[node], node.name)] = node
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    bind(target, node.value)
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                bind(node.target, node.value)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                bind(node.target, node.iter)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            key = (lookup(owners[node], node.func.id, definitions)
                   if isinstance(node.func, ast.Name) else None)
            if key is not None:
                fn = definitions[key]
                params = [arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args)]
                for name, value in zip(params, node.args):
                    bindings[(fn, name)].append(value)
                for kw in node.keywords:
                    if (fn, kw.arg) in bindings:
                        bindings[(fn, kw.arg)].append(kw.value)
            # filter's predicate receives rows from its iterable, including a local named predicate.
            if isinstance(node.func, ast.Name) and node.func.id == "filter" and len(node.args) == 2:
                predicate, rows = node.args
                key = (lookup(owners[node], predicate.id, definitions)
                       if isinstance(predicate, ast.Name) else None)
                fn = predicate if isinstance(predicate, ast.Lambda) else definitions.get(key)
                if fn is not None and fn.args.args:
                    bindings[(fn, fn.args.args[0].arg)].append(rows)

        def derives(expr, seen=frozenset()):
            if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
                    and expr.func.attr == "allocator_holds"):
                return not any(kw.arg == "active_only" and isinstance(kw.value, ast.Constant)
                               and kw.value.value is False for kw in expr.keywords)
            if isinstance(expr, ast.Name):
                key = lookup(owners[expr], expr.id, bindings)
                return (key is not None and key not in seen
                        and any(derives(value, seen | {key}) for value in bindings[key]))
            return any(derives(child, seen) for child in ast.iter_child_nodes(expr))

        def hold_state(expr, seen=frozenset()):
            if isinstance(expr, ast.Name):
                key = lookup(owners[expr], expr.id, bindings)
                return (key is not None and key not in seen
                        and any(hold_state(value, seen | {key}) for value in bindings[key]))
            state = ((isinstance(expr, ast.Subscript) and isinstance(expr.slice, ast.Constant)
                      and expr.slice.value == "state")
                     or (isinstance(expr, ast.Attribute) and expr.attr == "state")
                     or (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
                         and expr.func.attr == "get" and expr.args
                         and isinstance(expr.args[0], ast.Constant) and expr.args[0].value == "state"))
            return state and derives(expr)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            sides = [node.left, *node.comparators]
            if any(isinstance(op, (ast.Eq, ast.NotEq))
                   and ((hold_state(left) and isinstance(right, ast.Constant) and right.value == "active")
                        or (hold_state(right) and isinstance(left, ast.Constant) and left.value == "active"))
                   for left, op, right in zip(sides, node.ops, sides[1:])):
                found.append(f"{path.relative_to(scripts)}:{node.lineno} caller filters active allocator holds")
    return found


@pytest.mark.parametrize("code", [
    "return [row for row in room.allocator_holds(active_only=True)['items'] if row['state'] == 'active']",
    "answer = room.allocator_holds()\nreturn next((h for h in answer['items'] if 'active' == h.get('state')), None)",
    "answer = room.allocator_holds(active_only=True)\nrows = _items(answer)\n"
    "return {h['program']: h for h in rows if h.get('state') == 'active'}",
    "rows = room.allocator_holds(active_only=True)['items']\n"
    "for hold in rows:\n    if hold.get('state') != 'active':\n        continue",
    "answer = room.allocator_holds(active_only=True)\nalias = answer\n"
    "for row in alias.get('items', []):\n    state = row['state']\n    if state == 'active':\n        return row",
    "def select(rows):\n    return [row for row in rows if row['state'] == 'active']\n"
    "return select(_items(room.allocator_holds(active_only=True)))",
    "def select(*, rows):\n    return next((row for row in rows if row.get('state') == 'active'), None)\n"
    "return select(rows=room.allocator_holds(active_only=True)['items'])",
    "return filter(lambda row: row.get('state') == 'active', room.allocator_holds()['items'])",
    "def active(row):\n    return row['state'] == 'active'\n"
    "return filter(active, room.allocator_holds(active_only=True)['items'])",
    "answer = room.allocator_holds(active_only=True) if program else room.allocator_holds()\n"
    "return (row for row in _items(answer) if (\n    row.get('state')\n    == 'active'\n))",
])
def test_w5b9_allocator_hold_state_guard_bites_on_planted_filters(tmp_path, code):
    source = "def caller(room, program=None):\n" + "\n".join("    " + line for line in code.splitlines()) + "\n"
    (tmp_path / "oc_caller.py").write_text(source, encoding="utf-8")
    hits = _w5b9_hold_state_filters(tmp_path)
    assert len(hits) == 1 and hits[0].startswith("oc_caller.py:"), hits


def test_w5b9_allocator_hold_state_guard_preserves_history_and_unrelated_states(tmp_path):
    (tmp_path / "oc_caller.py").write_text(
        "def caller(room):\n"
        "    holds = room.allocator_holds(active_only=True)\n"
        "    queue = room.allocator_queue()\n"
        "    active_queue = [row for row in queue['items'] if row['state'] == 'active']\n"
        "    indexed_holds = {row['program']: row for row in holds['items']}\n"
        "    history = room.allocator_holds(active_only=False)\n"
        "    return [row for row in history['items'] if row.get('state') == 'active']\n"
        "def unrelated(row):\n"
        "    return row['state'] == 'active'\n", encoding="utf-8")
    (tmp_path / "test_fixture.py").write_text(
        "rows = [h for h in room.allocator_holds()['items'] if h['state'] == 'active']\n",
        encoding="utf-8")
    assert _w5b9_hold_state_filters(tmp_path) == []


def test_w5b9_allocator_hold_state_guard_covers_production_callers():
    assert _w5b9_hold_state_filters(SCRIPTS) == []


def test_w5b9_queue_events_are_separate_and_outbox_manifest_stays_closed():
    from engine.store import SEATS_KINDS, SEATS_QUEUE_KINDS, EVENT_KINDS, WRITERS
    assert SEATS_KINDS == ("tenure.changed", "fork.reported")
    assert SEATS_QUEUE_KINDS == ("seats.item_admitted", "seats.item_arrived",
                                "seats.item_undelivered", "seats.reconcile_applied")
    assert not set(SEATS_KINDS) & set(SEATS_QUEUE_KINDS)
    assert set(SEATS_QUEUE_KINDS) <= set(EVENT_KINDS)
    assert all(WRITERS[kind] == ("seats",) for kind in SEATS_QUEUE_KINDS)
    assert foreign_writes(ENGINE) == [] and seats_imports_meta_or_switchboard(ENGINE) == []

def _is_store_receiver(expr: ast.AST) -> bool:
    """``store``, ``the_store``, ``self.store``, ``seats.store`` …: a receiver whose ``write`` is the Store's own."""
    return ((isinstance(expr, ast.Name) and (expr.id == "store" or expr.id.endswith("_store")))
            or (isinstance(expr, ast.Attribute) and (expr.attr == "store" or expr.attr.endswith("_store"))))


def foreign_writes(engine: Path) -> list[str]:
    """Engine code opening ``write(...)`` or ``schema("X…")`` as a module other than its own.

    A ``write`` declaration is the module name (``store.write("seats")``), a literal tuple/list/set
    (``store.write(("strand", "msg"))``), or the ``module=`` keyword; a declared set must include the caller
    package's own module and may cross into another module only through ``OUTBOX_WRITES``. Anything dynamic
    (a name, a call, a non-string member) is a violation: the allowlist can never be validated from it."""
    found = []
    for path in python_files(engine):
        if path.relative_to(engine).as_posix() == TRUSTED_CUTOVER_WRITE:
            continue   # the one-time importer's declared trusted transaction (§14 Tier 3)
        parts = path.relative_to(engine).parts
        own = "engine" if len(parts) == 1 else OWNERS.get(parts[0], parts[0])
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr == "schema":
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    module = node.args[0].value.split(".")[0]
                    if module != own:
                        found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes as {module!r}")
                continue
            if node.func.attr != "write" or not _is_store_receiver(node.func.value):
                continue   # os.write, fh.write, clock.write, mirror.write, Store's own self.write(module) …
            if len(node.args) == 1 and not node.keywords:
                arg = node.args[0]
            elif not node.args and len(node.keywords) == 1 and node.keywords[0].arg == "module":
                arg = node.keywords[0].value
            else:
                found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes with non-literal "
                             "module declaration")
                continue
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                module = arg.value.split(".")[0]
                if module != own:
                    found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes as {module!r}")
                continue
            if isinstance(arg, (ast.Tuple, ast.List, ast.Set)):
                if not arg.elts:
                    found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes with empty "
                                 "module declaration")
                elif any(not (isinstance(elt, ast.Constant) and isinstance(elt.value, str) and elt.value)
                         for elt in arg.elts):
                    found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes with non-literal "
                                 "module declaration")
                else:
                    declared = frozenset(elt.value for elt in arg.elts)
                    if own not in declared:
                        found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes without its own "
                                     f"module ({sorted(declared)})")
                    elif any((own, extra) not in OUTBOX_WRITES for extra in (declared - {own})):
                        found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes undeclared "
                                     f"outbox set {sorted(declared)!r}")
                continue
            found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes with non-literal "
                         "module declaration")
    return found


SEATS_META_SEAMS = frozenset({"address.py"})   # U06-L2 address resolver imports engine.meta read-only; health.py and all other seats/*.py stay Meta-free
# The one-time W2-C cutover importer is the declared trusted boundary (§14 Tier 3): it writes msg_* and
# strand_losses together in one transaction while importing the strands ledger, outside the ordinary outbox.
TRUSTED_CUTOVER_WRITE = "msg/cutover.py"


def seats_imports_meta_or_switchboard(engine: Path) -> list[str]:
    """Seats' code importing ``engine.meta``, ``engine.switchboard``, ``engine.desk``, ``engine.msg``,
    ``engine.strand`` or ``engine.dk``, absolutely or relatively; Meta is permitted only in the exact files
    ``SEATS_META_SEAMS`` names (address.py, the read-only address resolver); the Switchboard, the Desk, the mailbox,
    the Strand and the docket are nowhere (the mailbox reaches Seats only through the Store and the injected Door)."""
    found = []
    for path in python_files(engine / "seats"):
        package = ["engine", *path.relative_to(engine).parts[:-1]]
        rel = path.relative_to(engine / "seats").as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = package[:len(package) - node.level + 1] if node.level else []
                base = ".".join(base + ([node.module] if node.module else []))
                names = [base] + [f"{base}.{alias.name}" for alias in node.names]
            else:
                continue
            banned = (("engine.switchboard", "engine.desk", "engine.msg", "engine.strand", "engine.dk",
                       "engine.prog")
                      if rel in SEATS_META_SEAMS
                      else ("engine.meta", "engine.switchboard", "engine.desk", "engine.msg", "engine.strand",
                            "engine.dk", "engine.prog"))
            if any(n == m or n.startswith(m + ".") for n in names for m in banned):
                found.append(f"{path.relative_to(engine)}:{node.lineno} imports {', '.join(names)}")
    return found


ALLOWED = {"switchboard": ("engine.store", "engine.door", "engine.seats", "engine.meta", "engine.switchboard",
                           "engine.room", "engine.alloc")}


def engine_imports_beyond(engine: Path, package: str) -> list[str]:
    """A package's code importing an engine module §9 does not allow it (the Switchboard: the Store, the Door, Seats
    and Meta; never the keeper, which calls each module's step)."""
    found = []
    allowed = ALLOWED[package]
    for path in python_files(engine / package):
        here = ["engine", *path.relative_to(engine).parts[:-1]]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join((here[:len(here) - node.level + 1] if node.level else []) + ([node.module] if node.module
                                                                                         else []))
                names = [base] if node.module or not node.level else [f"{base}.{a.name}" for a in node.names]
            else:
                continue
            for n in names:
                if (n == "engine" or n.startswith("engine.")) and not any(n == a or n.startswith(a + ".") for a in allowed):
                    found.append(f"{path.relative_to(engine)}:{node.lineno} imports {n}")
    return found


STORE_FILE_READERS = frozenset({           # established read-only evidence readers, named in the W2-C pin
    "scripts/oc_strands.py", "scripts/seat_turn.py", "scripts/oc_inbox_agent.py",
    "transcription-pane/server.py",
})


def _sqlite_connection_targets_store(tree: ast.AST) -> bool:
    """Judge each SQLite target, not unrelated provenance or a different database elsewhere in the file."""
    parents = {id(child): parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

    def scope(node):
        while node is not None and not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            node = parents.get(id(node))
        return id(node)

    bindings = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and node.value is not None:
                    bindings.setdefault((scope(node), target.id), []).append(node.value)

    def engine_target(node, owner, seen=frozenset()):
        if any(place in ast.unparse(node) for place in STORE_PLACE):
            return True
        for name in (part.id for part in ast.walk(node) if isinstance(part, ast.Name)):
            key = (owner, name)
            if key in seen:
                continue
            values = bindings.get(key, bindings.get((id(tree), name), ()))
            if any(engine_target(value, owner, seen | {key}) for value in values):
                return True
        return False

    return any(isinstance(node, ast.Call) and ast.unparse(node.func) == "sqlite3.connect"
               and any(engine_target(arg, scope(node))
                       for arg in [*node.args, *(keyword.value for keyword in node.keywords)])
               for node in ast.walk(tree))


def store_file_openers(repo: Path, engine: Path, *, besides: tuple[Path, ...] = ()) -> list[str]:
    """Python outside the engine that names the store's file, or opens SQLite while naming the store's place.

    Tests, fixtures and the established read-only evidence/backup readers are out of scope: the guard judges the
    production code that could bypass the Store, never a fixture that names the file it builds or the backup tools
    that read it read-only. Comments and leading docstrings are documentation, not executable paths."""
    found = []
    for path in python_files(repo):
        if engine in path.parents or path in besides:
            continue
        rel = path.relative_to(repo).as_posix()
        if (path.name.startswith("test_") or path.name.endswith("_test.py")
                or "/tests/" in "/" + rel or "/fixtures/" in "/" + rel):
            continue
        if rel in STORE_FILE_READERS or rel.startswith("scripts/backup/"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(text)
        prose = _w6_prose(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Expr) and id(node.value) in prose:
                node.value = ast.Constant(value=None)
        text = ast.unparse(tree)   # drops comments too; executable string literals and SQLite calls stay visible
        if STORE_FILE in text and rel not in STORE_FILE_MENTIONS:
            found.append(f"{rel} names {STORE_FILE}")
        elif "sqlite3.connect" in text and _sqlite_connection_targets_store(tree):
            found.append(f"{rel} opens SQLite where the engine's store lives")
    return found


def test_t3_store_file_guard_ignores_documentation_but_catches_executable_paths(tmp_path):
    scripts, engine = tmp_path / "scripts", tmp_path / "scripts" / "engine"
    engine.mkdir(parents=True)
    probe = scripts / "oc_probe.py"
    documentation = (
        f'"""The Store owns {STORE_FILE}; consumers use engine.store."""\n'
        f"# No direct SQLite opening of {STORE_FILE} is permitted here.\n"
        "class Reader:\n"
        f'    """The Store owns {STORE_FILE}."""\n'
        "    def read(self):\n"
        f'        """Read through the Store, not {STORE_FILE}."""\n'
        "        return None\n")
    probe.write_text(documentation, encoding="utf-8")
    assert store_file_openers(tmp_path, engine) == []
    probe.write_text(documentation + f"DB_PATH = '{STORE_FILE}'\n", encoding="utf-8")
    assert store_file_openers(tmp_path, engine) == [f"scripts/oc_probe.py names {STORE_FILE}"]
    probe.write_text(documentation + "import sqlite3\nDB = sqlite3.connect('/tmp/other.db')\n", encoding="utf-8")
    assert store_file_openers(tmp_path, engine) == []   # a docstring's engine.store is not a source import
    probe.write_text(documentation + "import sqlite3\nfrom engine.store import default_path\n"
                     "DB = sqlite3.connect(default_path())\n", encoding="utf-8")
    assert store_file_openers(tmp_path, engine) == [
        "scripts/oc_probe.py opens SQLite where the engine's store lives"]


def test_t3_store_file_guard_resolves_native_usage_and_engine_targets_in_their_own_scopes(tmp_path):
    scripts, engine = tmp_path / "scripts", tmp_path / "scripts" / "engine"
    engine.mkdir(parents=True)
    probe = scripts / "oc_probe.py"
    native_and_store = (
        "import os, sqlite3\nfrom engine.store import Store, default_path\n"
        "path = default_path()\n"
        "def relay_reader():\n    return Store.reader(path)\n"
        "def ledger():\n"
        "    path = os.environ.get('OC_USAGE_DB', 'usage.sqlite')\n"
        "    return sqlite3.connect(path)\n")
    probe.write_text(native_and_store, encoding="utf-8")
    assert store_file_openers(tmp_path, engine) == []
    for expression in ("default_path()", "os.environ['OC_ENGINE_DIR']",
                       "'/state/opencode-companion/engine/data.db'"):
        probe.write_text(native_and_store + "def bypass():\n"
                         f"    path = {expression}\n    return sqlite3.connect(path)\n", encoding="utf-8")
        assert store_file_openers(tmp_path, engine) == [
            "scripts/oc_probe.py opens SQLite where the engine's store lives"]
    probe.write_text(native_and_store + "def bypass():\n    return sqlite3.connect(path)\n", encoding="utf-8")
    assert store_file_openers(tmp_path, engine) == [
        "scripts/oc_probe.py opens SQLite where the engine's store lives"]   # resolves the module binding


# ------------------------------------------------------------------ planted violations, in a copy of the engine

@pytest.fixture
def planted(tmp_path) -> Path:
    """A throwaway copy of the repository's engine package and a scripts folder beside it."""
    root = tmp_path / "repo"
    shutil.copytree(ENGINE, root / "scripts" / "engine", ignore=shutil.ignore_patterns("__pycache__"))
    return root


def test_a_module_writing_another_modules_tables_fails():
    store = Store.memory()
    store.schema("seats.planted", ["CREATE TABLE seats_planted(v TEXT)"])
    with pytest.raises(WriteRefused, match="module 'meta' may write only meta_\\* tables, not seats_planted"):
        with store.write("meta") as tx:   # the planted violation, at run time
            tx.execute("INSERT INTO seats_planted(v) VALUES ('not yours')")
    with store.write("seats") as tx:
        tx.execute("INSERT INTO seats_planted(v) VALUES ('mine')")
    assert [tuple(r) for r in store.read("SELECT v FROM seats_planted")] == [("mine",)]


def test_engine_code_writes_only_as_its_own_module(planted):
    engine = planted / "scripts" / "engine"
    assert foreign_writes(engine) == []
    (engine / "seats" / "planted.py").write_text(
        "def steal(store):\n    with store.write('meta') as tx:\n        tx.execute('INSERT INTO meta_x VALUES (1)')\n",
        encoding="utf-8")
    (engine / "planted_keeper.py").write_text("def migrate(store):\n    store.schema('seats.keeper', [])\n",
                                              encoding="utf-8")
    assert sorted(foreign_writes(engine)) == ["planted_keeper.py:2 engine code writes as 'seats'",
                                              "seats/planted.py:2 seats code writes as 'meta'"]
    assert foreign_writes(ENGINE) == []   # the repository as it is


@pytest.mark.parametrize("line", ["import engine.meta", "from engine.switchboard import rules",
                                  "from ..meta import session", "from .. import switchboard",
                                  "from engine import meta"])
def test_seats_never_imports_meta_or_the_switchboard(planted, line):
    engine = planted / "scripts" / "engine"
    assert seats_imports_meta_or_switchboard(engine) == []
    (engine / "seats" / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    assert [v.split(" imports ")[0] for v in seats_imports_meta_or_switchboard(engine)] == ["seats/planted.py:1"]
    assert seats_imports_meta_or_switchboard(ENGINE) == []   # the repository as it is


def test_seats_health_never_imports_meta_and_address_never_imports_switchboard(planted):
    """The one narrow seam, both ways: seats/address.py may read Meta (U06-L2's function-local imports) and nothing
    else in seats may; the Switchboard stays banned everywhere in seats, address.py included."""
    engine = planted / "scripts" / "engine"
    health = engine / "seats" / "health.py"
    original = health.read_text(encoding="utf-8")
    health.write_text(original + "from ..meta import Meta\n", encoding="utf-8")
    found = seats_imports_meta_or_switchboard(engine)
    assert found and all(row.startswith("seats/health.py:") for row in found)
    health.write_text(original, encoding="utf-8")
    address = engine / "seats" / "address.py"
    address.write_text(address.read_text(encoding="utf-8") + "from ..switchboard import rules\n", encoding="utf-8")
    found = seats_imports_meta_or_switchboard(engine)
    assert found and all(row.startswith("seats/address.py:") for row in found)
    assert seats_imports_meta_or_switchboard(ENGINE) == []   # the repository as it is


def test_no_caller_outside_the_engine_opens_the_store_file(planted):
    scripts = planted / "scripts"
    engine = scripts / "engine"
    assert store_file_openers(planted, engine) == []
    (scripts / "oc_planted.py").write_text(f"import sqlite3\nDB = sqlite3.connect('/x/{STORE_FILE}')\n",
                                           encoding="utf-8")
    (scripts / "oc_planted_too.py").write_text(
        "import sqlite3\nfrom engine.store import default_path\ndb = sqlite3.connect(default_path())\n",
        encoding="utf-8")
    assert sorted(store_file_openers(planted, engine)) == [
        "scripts/oc_planted.py names " + STORE_FILE,
        "scripts/oc_planted_too.py opens SQLite where the engine's store lives"]
    (scripts / "claude_crunch.py").write_text(f'SOURCE = "{STORE_FILE}"\n', encoding="utf-8")
    assert not any("claude_crunch.py" in hit for hit in store_file_openers(planted, engine))
    (scripts / "claude_crunch.py").write_text(
        f"import sqlite3\nDB = sqlite3.connect('/x/{STORE_FILE}')\n", encoding="utf-8")
    assert "scripts/claude_crunch.py opens SQLite where the engine's store lives" in store_file_openers(
        planted, engine)
    (scripts / "claude_crunch.py").write_text(
        f"import sqlite3\nSOURCE = '{STORE_FILE}'\nDB = sqlite3.connect('usage.sqlite')\n", encoding="utf-8")
    assert not any("claude_crunch.py" in hit for hit in store_file_openers(planted, engine))
    (scripts / "claude_crunch.py").write_text(
        f"import sqlite3\npath = '/x/{STORE_FILE}'\nDB = sqlite3.connect(path)\n", encoding="utf-8")
    assert "scripts/claude_crunch.py opens SQLite where the engine's store lives" in store_file_openers(
        planted, engine)
    _w2c_assert_no_new_findings(store_file_openers(REPO, ENGINE, besides=(Path(__file__).resolve(),)),
                                W2C_BASE_PIN_KNOWN_RED["store_file_openers"], "store-file")


def test_the_switchboard_writes_only_sb_tables(planted):
    store = Store.memory()
    with pytest.raises(WriteRefused, match="module 'sb' may write only sb_\\* tables, not seats_items"):
        with store.write("sb") as tx:   # the planted violation, at run time
            tx.execute("CREATE TABLE seats_items(v TEXT)")
    engine = planted / "scripts" / "engine"
    assert foreign_writes(engine) == []
    (engine / "switchboard" / "planted.py").write_text(
        "def steal(store):\n    with store.write('seats') as tx:\n        tx.execute('DELETE FROM seats_items')\n",
        encoding="utf-8")
    assert foreign_writes(engine) == ["switchboard/planted.py:2 sb code writes as 'seats'"]
    with pytest.raises(StoreError, match="not an event kind"):   # the journal's closed list (P7)
        store.event("sb", "seat.wondered")
    assert foreign_writes(ENGINE) == []   # the repository as it is


@pytest.mark.parametrize("line", ["from ..keeper import Keeper", "import engine.keeper", "from engine import keeper"])
def test_the_switchboard_imports_only_what_section_9_allows(planted, line):
    engine = planted / "scripts" / "engine"
    assert engine_imports_beyond(engine, "switchboard") == []
    (engine / "switchboard" / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    assert [v.split(" imports ")[0] for v in engine_imports_beyond(engine, "switchboard")] == ["switchboard/planted.py:1"]
    assert engine_imports_beyond(ENGINE, "switchboard") == []   # the repository as it is


# ------------------------------------------------------------------ Meta's guards (spec VXED27 §9)

META_BANNED = ("engine.switchboard", "engine.door", "engine.keeper", "engine.seats", "oc_steer", "oc_launch",
               "oc_quick", "oc_relay", "oc_ask", "oc_seal", "oc_standing", "oc_inbox_agent", "oc_allocator_agent",
               "oc_timer", "oc_manager_fork", "oc_doorbell", "oc_send", "oc_pack")
# oc_seat: its reads only, never a start path; a turn end only through the one call, seat_turn.turn_end (R10 [ap:AFOLBN])
META_READS = {"oc_seat": {"socket_rows", "title_role"}, "seat_turn": {"turn_end"}}
# P3's named seams extend the original read-only import rule only at the file that owns the call, never globally.
META_IMPORT_SEAMS = {
    "meta/feeds.py": {
        "seat_turn": {"_advertised", "_connect", "hold", "release"},  # P3 E1.5: the hold step's existing owner routers.
        "oc_seat": {"read_map"},  # P3 E1.4: the one seat-base registry reader, not a start or control path.
    },
    "meta/items.py": {
        # P3 E2.2 and section 4.5: source projection calls the watch owner; that owner keeps every write and cursor.
        # P3 rev 2.5 section 4.5 (L4): judge, Meta's facts handed to the owner, which judges each row's default again.
        "engine.seats.watch": {"prepare_intake", "finding", "finding_keys", "findings", "record_finding",
                               "intake_cursor", "intake_page", "indexed", "reconcile", "reopen", "judge"},
    },
    "meta/__init__.py": {
        "engine.seats.watch": {"reaping"},  # P3 section 4.8 and E2.6: the queue owner's read-only reaping answer.
        # VXED27 section 18, stage 2; P3 E2.1: Meta applies the watch owner's read-only batch count, never its actions.
        "engine.switchboard": {"owned_watch_counts"},
    },
    # W6-Engine-Typed P2/P7: typed_migrate.py is the one-time operator migrator, never a live runtime module. Its whole
    # preflight IS the seal subsystem's: `oc_seal.program_lock` over the sorted program set before it commits.
    "meta/typed_migrate.py": {
        "oc_seal": {"program_lock"},
    },
}
# A bare `import <module>` (no names) has no name to match a seam: these exact files may import these whole modules.
META_BARE_IMPORTS = {
    "meta/typed_migrate.py": frozenset({"oc_seal"}),
}
WRITE_VERBS = {"edit", "etch", "capture", "point.capture", "append_note", "prepend_note", "move", "delete", "complete",
               "uncomplete", "freeze", "unfreeze", "prompt", "send", "steer", "launch", "follow_up", "close",
               "interrupt", "resume", "fork", "start", "stop", "archive", "forget", "tag.batch", "add", "remove"}
WRITERS_BY_NAME = {"record_steer", "WorkflowyHTTP", "edit_note", "write_note", "oc_prompt", "oc_create_session",
                   "oc_delete", "oc_fork", "oc_interrupt"}
META_TABLES = ("meta_cursors", "meta_sessions", "meta_programs", "meta_legs",
               "meta_records", "meta_retypes", "meta_session_closes")


def _meta_import_seam(path: str, module: str, name: str | None) -> bool:
    """One exact P3 import, including the fully qualified alias the scanner also examines for a from import."""
    if name is None and module in META_BARE_IMPORTS.get(path, frozenset()):
        return True
    for owner, names in META_IMPORT_SEAMS.get(path, {}).items():
        if module == owner and name in names:
            return True
        if name is None and module in {f"{owner}.{item}" for item in names}:
            return True
    return False


def meta_imports_control(engine: Path) -> list[str]:
    """Find control imports beyond Meta's original reads and P3's exact file-and-name owner seams."""
    found = []
    for path in python_files(engine / "meta"):
        here = ["engine", *path.relative_to(engine).parts[:-1]]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                pairs = [(alias.name, None) for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join((here[:len(here) - node.level + 1] if node.level else []) + ([node.module] if node.module
                                                                                         else []))
                pairs = [(base, alias.name) for alias in node.names] + [(f"{base}.{a.name}", None) for a in node.names]
            else:
                continue
            for module, name in pairs:
                if _meta_import_seam(path.relative_to(engine).as_posix(), module, name):
                    continue
                bad = any(module == b or module.startswith(b + ".") for b in META_BANNED)
                if module in META_READS and name is not None and name not in META_READS[module]:
                    bad = True
                if module in META_READS and name is None and not isinstance(node, ast.ImportFrom):
                    bad = True
                if bad:
                    found.append(f"{path.relative_to(engine)}:{node.lineno} imports {module}"
                                 + (f".{name}" if name else ""))
    return sorted(set(found))


def meta_writes_workflowy(engine: Path) -> list[str]:
    """A write verb called (``wf.call("node", "edit", …)``, ``host("prompt", …)``) or a writer named in Meta's code."""
    found = []
    for path in python_files(engine / "meta"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            caller = (isinstance(node, ast.Call) and (isinstance(node.func, ast.Call)   # self._host()("prompt", …)
                      or (isinstance(node.func, ast.Attribute) and node.func.attr == "call")   # wf.call("node", "edit")
                      or (isinstance(node.func, ast.Name) and node.func.id in ("call", "host"))))
            if caller:
                verbs = [a.value for a in node.args[:2] if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                if any(v in WRITE_VERBS for v in verbs):
                    found.append(f"{path.relative_to(engine)}:{node.lineno} calls the write verb "
                                 f"{next(v for v in verbs if v in WRITE_VERBS)!r}")
            names = ([a.name for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else
                     [node.attr] if isinstance(node, ast.Attribute) else [node.id] if isinstance(node, ast.Name) else [])
            name = next((n for n in names if n in WRITERS_BY_NAME), None)
            if name in WRITERS_BY_NAME:
                found.append(f"{path.relative_to(engine)}:{node.lineno} names the writer {name}")
    return sorted(set(found))


def meta_tables_outside(repo: Path, engine: Path, *, besides: tuple[Path, ...] = ()) -> list[str]:
    found = []
    for path in python_files(repo):
        if (engine / "meta") in path.parents or path in besides or path.name.startswith("test_"):
            continue
        if path in (engine / "seats" / "tenures_backfill.py", engine / "seats" / "forks_migrate.py"):
            continue   # exact one-time importers only: read the indexed cohort, never write a Meta table
        text = path.read_text(encoding="utf-8", errors="replace")
        allowed = META_LEGACY_READ_SEAMS.get(path.relative_to(repo).as_posix(), frozenset())
        for table in META_TABLES:
            if table in text and table not in allowed:
                found.append(f"{path.relative_to(repo)} names {table}")
                break
    return found


def test_t3_fork_importer_meta_read_exception_is_file_exact_and_keeps_write_import_guards(tmp_path):
    engine = tmp_path / "scripts" / "engine"
    seats = engine / "seats"
    seats.mkdir(parents=True)
    cohort_read = "SQL = 'SELECT * FROM meta_sessions'\n"
    for name in ("tenures_backfill.py", "forks_migrate.py"):
        (seats / name).write_text(cohort_read, encoding="utf-8")
    assert meta_tables_outside(tmp_path, engine) == []
    for name in ("forks.py", "forks_migrate_extra.py", "address.py"):
        path = seats / name
        path.write_text(cohort_read, encoding="utf-8")
        assert meta_tables_outside(tmp_path, engine) == [f"scripts/engine/seats/{name} names meta_sessions"]
        path.unlink()
    importer = seats / "forks_migrate.py"
    importer.write_text(cohort_read + "from ..meta import Meta\n", encoding="utf-8")
    assert seats_imports_meta_or_switchboard(engine)[0].startswith("seats/forks_migrate.py:2 imports ")
    importer.write_text(cohort_read + "def steal(store):\n    with store.write('meta') as tx:\n"
                        "        tx.execute('DELETE FROM meta_sessions')\n", encoding="utf-8")
    assert foreign_writes(engine) == ["seats/forks_migrate.py:3 seats code writes as 'meta'"]


@pytest.mark.parametrize("line", ["from ..switchboard import watches", "import engine.door", "from ..keeper import Keeper",
                                  "from ..seats import Seats", "import oc_steer", "from oc_seat import start_quick",
                                  "import oc_seat", "from oc_launch import compose_ignition",
                                  "from oc_seat import wait_phase", "from oc_seat import outcome_of",
                                  "import seat_turn", "from seat_turn import TurnEnd"])
def test_meta_imports_no_control_code(planted, line):
    engine = planted / "scripts" / "engine"
    assert meta_imports_control(engine) == []
    (engine / "meta" / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    assert [v.split(" imports ")[0] for v in meta_imports_control(engine)][:1] == ["meta/planted.py:1"]
    assert meta_imports_control(ENGINE) == []   # the repository as it is


@pytest.mark.parametrize("where, line", [
    ("meta/feeds.py", "import seat_turn"),
    ("meta/feeds.py", "from seat_turn import close"),
    ("meta/feeds.py", "from oc_seat import start_quick"),
    ("meta/items.py", "from ..seats import Seats"),
    ("meta/items.py", "from ..seats.watch import act"),
    ("meta/__init__.py", "from ..seats.watch import dispose"),
    ("meta/__init__.py", "import engine.switchboard"),
    ("meta/__init__.py", "from ..switchboard import Switchboard"),
    ("meta/__init__.py", "from ..switchboard import owned_watches"),
    ("meta/feeds.py", "from ..switchboard import owned_watch_counts"),
    ("meta/items.py", "from ..switchboard import owned_watch_counts"),
])
def test_p3_owner_seams_do_not_allow_other_imports_in_the_same_file(planted, where, line):
    """A sanctioned call never exempts its whole file, whole module, or another imported name."""
    engine = planted / "scripts" / "engine"
    assert meta_imports_control(engine) == []
    path = engine / where
    path.write_text(path.read_text(encoding="utf-8") + f"\n{line}\n", encoding="utf-8")
    assert any(value.startswith(where + ":") for value in meta_imports_control(engine))


@pytest.mark.parametrize("code", ["async def f(wf):\n    await wf.call('node', 'edit', {})\n",
                                  "def f(host):\n    host.call('prompt', execution_id='x')\n",
                                  "def f(call):\n    call('point.capture', parent='x')\n",
                                  "from oc_common import WorkflowyHTTP\n",
                                  "def f():\n    import oc_steer\n    oc_steer.record_steer()\n"])
def test_meta_never_writes_workflowy_or_a_session(planted, code):
    engine = planted / "scripts" / "engine"
    assert meta_writes_workflowy(engine) == []
    (engine / "meta" / "planted.py").write_text(code, encoding="utf-8")
    assert meta_writes_workflowy(engine) and meta_writes_workflowy(engine)[0].startswith("meta/planted.py:")
    assert meta_writes_workflowy(ENGINE) == []   # the repository as it is


def test_meta_writes_only_meta_tables_and_its_own_journal_kinds(planted):
    store = Store.memory()
    store.schema("sb.planted", ["CREATE TABLE sb_planted(v TEXT)"])
    with pytest.raises(WriteRefused, match="module 'meta' may write only meta_\\* tables, not sb_planted"):
        with store.write("meta") as tx:
            tx.execute("INSERT INTO sb_planted(v) VALUES ('not yours')")
    with pytest.raises(WriteRefused, match="socket.landed is recorded by sb, never by meta"):
        store.event("meta", "socket.landed")                       # a Switchboard verdict, never Meta's
    with pytest.raises(WriteRefused, match="seat.started is recorded by meta, never by sb"):
        store.event("sb", "seat.started")                           # Meta's observation, never the Switchboard's
    with pytest.raises(WriteRefused, match="steer.arrived is recorded by meta, never by sb"):
        store.event("sb", "steer.arrived")                          # Meta's alone since S0: the watches read it (§19)
    assert store.event("meta", "seat.started") > 0 and store.event("meta", "steer.arrived") > 0
    engine = planted / "scripts" / "engine"
    (engine / "meta" / "planted.py").write_text(
        "def steal(store):\n    with store.write('sb') as tx:\n        tx.execute('DELETE FROM sb_watches')\n",
        encoding="utf-8")
    assert foreign_writes(engine) == ["meta/planted.py:2 meta code writes as 'sb'"]
    assert foreign_writes(ENGINE) == []   # the repository as it is


def test_no_file_outside_meta_names_a_meta_table(planted):
    scripts = planted / "scripts"
    engine = scripts / "engine"

    assert (_w2c_stripped_findings(meta_tables_outside(planted, engine))
            <= _w2c_stripped_findings(W2C_BASE_PIN_KNOWN_RED["meta_tables"]))
    (scripts / "oc_planted.py").write_text("ROWS = 'SELECT * FROM meta_sessions'\n", encoding="utf-8")
    (engine / "switchboard" / "planted.py").write_text("SQL = 'SELECT program FROM meta_programs'\n", encoding="utf-8")
    found = meta_tables_outside(planted, engine)
    assert "scripts/engine/switchboard/planted.py names meta_programs" in found
    assert "scripts/oc_planted.py names meta_sessions" in found
    _w2c_assert_no_new_findings(meta_tables_outside(REPO, ENGINE, besides=(Path(__file__).resolve(),)),
                                W2C_BASE_PIN_KNOWN_RED["meta_tables"], "meta-table")


@pytest.mark.parametrize("table", ["meta_records", "meta_retypes"])
def test_record_tables_keep_the_same_single_reader_boundary(planted, table):
    scripts = planted / "scripts"
    path = scripts / "oc_planted.py"
    path.write_text(f"SQL = 'SELECT * FROM {table}'\n", encoding="utf-8")
    found = meta_tables_outside(planted, scripts / "engine")
    assert f"scripts/oc_planted.py names {table}" in found
    assert (_w2c_stripped_findings(found) - {f"oc_planted.py names {table}"}
            <= _w2c_stripped_findings(W2C_BASE_PIN_KNOWN_RED["meta_tables"]))


# ------------------------------------------------------------------ R1 of the LOCK [ap:9KTKSP]: the Door's hook

def door_imports_switchboard_or_meta(engine: Path) -> list[str]:
    """``engine/door.py`` importing anything of ``engine.switchboard`` or ``engine.meta`` (R1: the Door takes the
    digest as an injected message hook, installed by the keeper; it never imports the module above it)."""
    import re
    found = []
    for node in ast.walk(ast.parse((engine / "door.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ("engine." if node.level else "") + (node.module or "")
            names = [base] + [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        if any(re.search(r"(?:^|\.)(?:switchboard|meta)(?:\.|$)", n) for n in names):
            found.append(f"door.py:{node.lineno} imports {names[0]}")
    return found


@pytest.mark.parametrize("line", ["from .switchboard import digest", "from .meta import Meta",
                                  "import engine.switchboard.digest", "from engine import meta"])
def test_r1_the_door_never_imports_the_switchboard_or_meta(planted, line):
    engine = planted / "scripts" / "engine"
    assert door_imports_switchboard_or_meta(engine) == []          # the repository as it is
    door = engine / "door.py"
    door.write_text(door.read_text(encoding="utf-8") + f"\n{line}\n", encoding="utf-8")   # the planted violation
    assert door_imports_switchboard_or_meta(engine) and door_imports_switchboard_or_meta(engine)[0].startswith(
        "door.py:")


# ------------------------------------------------------------------ U03: a program's paused state ([ap:2UPBBM] §9 P1)

PAUSE_WORDS = ("program_pause", "paused_at")
PAUSE_HOMES = ("scripts/engine/meta/rules.py", "scripts/oc_pause.py", "scripts/oc_records_check.py",
               # W6-Engine-Typed's four canonical owners: the typed ProgRecords pause record and its one-way mirror
               "scripts/engine/prog/schema.py", "scripts/engine/prog/store.py",
               "scripts/engine/meta/islands.py", "scripts/engine/meta/typed_migrate.py")   # §6.11


def _is_test(rel: str) -> bool:
    """DoD 21's filter (``grep -v "/test_\\|tests/"``): a test file or anything under a tests folder."""
    return "/test_" in f"/{rel}" or "tests/" in rel


def pause_words_outside(repo: Path) -> list[str]:
    """Python or JavaScript under ``scripts/`` and ``transcription-pane/`` (tests aside) naming the pause record's words
    anywhere but its one reader, its one writer and its one checker (DoD 21, as a guard)."""
    found = []
    for top in ("scripts", "transcription-pane"):
        for folder, dirs, files in os.walk(repo / top):
            dirs[:] = [d for d in dirs if d not in PRUNE and not d.startswith(".venv")]
            for name in files:
                if not name.endswith((".py", ".js")):
                    continue
                path = Path(folder) / name
                rel = path.relative_to(repo).as_posix()
                if _is_test(rel) or rel in PAUSE_HOMES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                words = [w for w in PAUSE_WORDS if w in text]
                if words:
                    found.append(f"{rel} names {', '.join(words)}")
    return sorted(found)


def test_u03_the_pause_records_words_live_only_in_its_reader_writer_and_checker(planted):
    scripts = planted / "scripts"
    assert pause_words_outside(planted) == []              # the engine's copy: rules.py is the reader's home
    (scripts / "oc_planted.py").write_text("def paused(note):\n    return 'paused_at' in note\n", encoding="utf-8")
    (planted / "transcription-pane" / "static").mkdir(parents=True)
    (planted / "transcription-pane" / "static" / "planted.js").write_text(
        "const paused = note => note.includes('program_pause:');\n", encoding="utf-8")
    (scripts / "test_planted.py").write_text("NOTE = 'program_pause:\\n  paused_at: x'\n", encoding="utf-8")
    (scripts / "oc_pause.py").write_text("BLOCK = 'program_pause'\n", encoding="utf-8")   # the writer's home
    assert pause_words_outside(planted) == ["scripts/oc_planted.py names paused_at",
                                            "transcription-pane/static/planted.js names program_pause"]
    assert pause_words_outside(REPO) == []                  # the repository as it is


def pause_changed_writers(root: Path, engine: Path) -> list[str]:
    """Python outside ``engine/meta/`` (tests aside) calling ``….event(…)`` with the kind ``pause.changed``."""
    found = []
    for path in python_files(root):
        rel = path.relative_to(root).as_posix()
        if (engine / "meta") in path.parents or _is_test(rel):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "event"
                    and any(isinstance(a, ast.Constant) and a.value == "pause.changed"
                            for a in [*node.args, *(k.value for k in node.keywords)])):
                found.append(f"{rel}:{node.lineno} records pause.changed")
    return sorted(found)


def test_u03_pause_changed_is_recorded_by_meta_alone(planted):
    store = Store.memory()
    with pytest.raises(WriteRefused, match="pause.changed is recorded by meta, never by sb"):
        store.event("sb", "pause.changed", program="[ap:PROG01]")
    with pytest.raises(WriteRefused, match="pause.changed is recorded by meta, never by seats"):
        with store.write("seats") as tx:
            tx.event("pause.changed", program="[ap:PROG01]")
    assert store.event("meta", "pause.changed", program="[ap:PROG01]", now=None, before={"by": "Dan"}) > 0
    scripts, engine = planted / "scripts", planted / "scripts" / "engine"
    assert pause_changed_writers(planted, engine) == []
    (engine / "switchboard" / "planted.py").write_text(
        "def note(tx):\n    tx.event('pause.changed', program='[ap:PROG01]')\n", encoding="utf-8")
    (scripts / "oc_planted.py").write_text("def note(store):\n    store.event('sb', 'pause.changed')\n", encoding="utf-8")
    assert pause_changed_writers(planted, engine) == ["scripts/engine/switchboard/planted.py:2 records pause.changed",
                                                      "scripts/oc_planted.py:2 records pause.changed"]
    assert pause_changed_writers(REPO, ENGINE) == []        # the repository as it is


CLOCK_WORDS = ("time.", "datetime.now", "clock")           # §9's check on pause_now's own source (inspect.getsource)
CLOCK_ATTRS = {"now", "utcnow", "today", "monotonic", "perf_counter", "time_ns", "process_time", "monotonic_ns"}


def function_source(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    node = next(n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(text, node)


def clock_reads(path: Path, name: str) -> list[str]:
    """The clock reads of a module function and of every module function it calls, transitively: the ``time``
    module, ``….now()``/``utcnow``/``today``/``monotonic`` and the like, or any name or attribute naming a clock."""
    functions = {n.name: n for n in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef)}
    found, todo, seen = [], [name], set()
    while todo:
        fn = todo.pop()
        if fn in seen or fn not in functions:
            continue
        seen.add(fn)
        for node in ast.walk(functions[fn]):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions:
                todo.append(node.func.id)
            if isinstance(node, ast.Attribute) and ((isinstance(node.value, ast.Name) and node.value.id == "time")
                                                    or node.attr in CLOCK_ATTRS or "clock" in node.attr.lower()):
                found.append(f"{fn}:{node.lineno} reads {ast.unparse(node)}")
            elif isinstance(node, ast.Name) and "clock" in node.id.lower():
                found.append(f"{fn}:{node.lineno} names {node.id}")
            elif isinstance(node, (ast.Import, ast.ImportFrom)) and any(a.name == "time" for a in node.names):
                found.append(f"{fn}:{node.lineno} imports time")
    return sorted(set(found))


def test_u03_pause_now_reads_no_clock(planted):
    import inspect
    from engine.meta import rules
    assert [w for w in CLOCK_WORDS if w in inspect.getsource(rules.pause_now)] == []
    real = ENGINE / "meta" / "rules.py"
    assert clock_reads(real, "pause_now") == []             # the repository as it is: nor any function it calls
    copy = planted / "scripts" / "engine" / "meta" / "rules.py"
    text = copy.read_text(encoding="utf-8")
    assert "    if record is None:\n        return None\n" in text and "def _utc_seconds(value) -> float | None:\n" in text
    copy.write_text(text.replace("    if record is None:\n        return None\n",
                                 "    if record is None:\n        return time.time()\n", 1), encoding="utf-8")
    assert [w for w in CLOCK_WORDS if w in function_source(copy, "pause_now")] == ["time."]
    assert [v.split(":")[0] for v in clock_reads(copy, "pause_now")] == ["pause_now"]
    copy.write_text(text.replace("def _utc_seconds(value) -> float | None:\n",          # a callee that reads the clock
                                 "def _utc_seconds(value) -> float | None:\n    value = value or datetime.now()\n", 1),
                    encoding="utf-8")
    assert [w for w in CLOCK_WORDS if w in function_source(copy, "pause_now")] == []   # its own source looks clean …
    assert [v.split(":")[0] for v in clock_reads(copy, "pause_now")] == ["_utc_seconds"]   # … its callee does not


def group_calls_without_pause(repo: Path) -> list[str]:
    """Calls of ``program_cards.group`` outside tests (``scripts/``, ``transcription-pane/``) that pass no ``pause=``:
    a name imported from program_cards (``from program_cards import group [as g]``) called, or
    ``program_cards.group(…)`` through the module."""
    found = []
    for top in ("scripts", "transcription-pane"):
        for path in python_files(repo / top):
            rel = path.relative_to(repo).as_posix()
            if _is_test(rel) or rel == "scripts/program_cards.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            names, modules = set(), set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "program_cards":
                    names |= {a.asname or a.name for a in node.names if a.name == "group"}
                elif isinstance(node, ast.Import):
                    modules |= {a.asname or a.name for a in node.names if a.name == "program_cards"}
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                if ((isinstance(f, ast.Name) and f.id in names) or (isinstance(f, ast.Attribute) and f.attr == "group"
                                                                    and isinstance(f.value, ast.Name)
                                                                    and f.value.id in modules)):
                    if not any(k.arg == "pause" for k in node.keywords):
                        found.append(f"{rel}:{node.lineno}")
    return sorted(found)


def test_u03_a_card_rule_call_without_pause_is_found(planted):
    scripts = planted / "scripts"
    assert group_calls_without_pause(planted) == []
    (scripts / "oc_planted.py").write_text(
        "from program_cards import group\nimport program_cards as cards\n\n\ndef rows(card, life, pause):\n"
        "    a = group(card, live=None, quiet_since=None, sealed=life, mark=None)\n"
        "    b = group(card, live=None, quiet_since=None, sealed=life, mark=None, pause=pause)\n"
        "    c = cards.group(card, live=None, quiet_since=None, sealed=life, mark=None)\n"
        "    return a, b, c, life.group(1)\n", encoding="utf-8")
    (scripts / "test_planted.py").write_text("from program_cards import group\ngroup(None, live=None, quiet_since=None,"
                                             " sealed=None, mark=None)\n", encoding="utf-8")
    assert group_calls_without_pause(planted) == ["scripts/oc_planted.py:6", "scripts/oc_planted.py:8"]


def test_u03_every_card_rule_call_outside_tests_passes_pause():
    """DoD 22: the card rule takes Program Core's pause, and no call of it outside tests omits ``pause=``."""
    import inspect
    import program_cards
    assert "pause" in inspect.signature(program_cards.group).parameters
    assert group_calls_without_pause(REPO) == []


# ------------------------------------------------------------------ U04 ([ap:06TT8A] §6.12 item 3): the card record's one writer

CARD_WRITES = ("write", "sync", "resume", "stop", "typed_wait", "milestone")   # ProgramCards' mutations (§6.5)
FILE_WRITES = ("write_text", "write_bytes", "publish", "_save")                  # a file written (mark_files' writer too)


def card_record_writes(engine: Path) -> list[str]:
    """Writes to a program's card record from the engine: from ``engine/meta/`` none at all (Meta stays read-only,
    [ap:VXED27] §9; ``ProgramCards`` is the record's one writer), and from the watch (``switchboard/watches.py``) only
    ``ProgramCards.stop``, its stop transition's one writer call. A mutation is a call of one of ``CARD_WRITES`` on a
    receiver that names cards (``ProgramCards()``, ``cards``, ``self._cards``); a card file written is an ``open`` for
    writing, or a ``FILE_WRITES`` call, whose call names cards."""
    found = []
    watch = engine / "switchboard" / "watches.py"
    targets = [(path, CARD_WRITES) for path in python_files(engine / "meta")]
    targets += [(watch, tuple(m for m in CARD_WRITES if m != "stop"))] if watch.exists() else []
    for path, banned in targets:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func, said = node.func, ast.unparse(node).lower()
            if isinstance(func, ast.Attribute) and func.attr in banned and "card" in ast.unparse(func.value).lower():
                found.append(f"{path.relative_to(engine).as_posix()}:{node.lineno} calls the card writer {func.attr}")
            mode = next((a.value for a in node.args[1:2] if isinstance(a, ast.Constant)), None) or next(
                (k.value.value for k in node.keywords if k.arg == "mode" and isinstance(k.value, ast.Constant)), "")
            opened = isinstance(func, ast.Name) and func.id == "open" and any(c in str(mode) for c in "wax+")
            written = isinstance(func, ast.Attribute) and func.attr in FILE_WRITES
            if (opened or written) and "card" in said:
                found.append(f"{path.relative_to(engine).as_posix()}:{node.lineno} writes a card file")
    return sorted(set(found))


@pytest.mark.parametrize("where, code", [
    ("meta/planted.py", "from program_cards import ProgramCards\n\n\ndef f(p):\n"
                        "    ProgramCards().stop(p, at=1.0, identity=['D-1'], since=None, by='meta')\n"),
    ("meta/planted.py", "def f(cards, p):\n    cards.typed_wait(p, decision='D-1', ref='[ap:ROW001]', since=1.0, by='m')\n"),
    ("meta/planted.py", "def f(self, p):\n    self._cards.resume(p, halted_only=True)\n"),
    ("meta/planted.py", "def f(folder):\n    open(folder / 'program-cards' / 'ABC123.json', 'w').write('{}')\n"),
    ("switchboard/watches.py", "\n\ndef planted(p):\n    from program_cards import ProgramCards\n"
                               "    ProgramCards().milestone(p, name='n', on=None, at=1.0, record='[ap:ABC123]', by='w')\n"),
], ids=["meta stops", "meta writes a typed wait", "meta stamps a resume", "meta opens a card file", "the watch writes"])
def test_meta_never_writes_the_card_record(planted, where, code):
    """U04 §2 invariant 2, §6.12 item 3: the card record's stop, waits, milestones and resume stamp have one writer,
    ``program_cards.ProgramCards``; Meta never calls it or writes a card file, and the watch calls only its ``stop``.
    Shown to bite on each planted call (in a copy of the engine), then to pass on the repository as it is."""
    engine = planted / "scripts" / "engine"
    assert card_record_writes(engine) == []
    path = engine / where
    path.write_text((path.read_text(encoding="utf-8") if path.exists() else "") + code, encoding="utf-8")
    assert sorted({v.split(":")[0] for v in card_record_writes(engine)}) == [where]
    assert card_record_writes(ENGINE) == []   # the repository as it is


# ------------------------------------------------------------------ D-1 ([ap:FJZJ5K] §9.2 item 1): the Desk's own module and its guards

def test_d1_the_desk_writes_only_as_its_own_module(planted):
    """The Desk's package (``engine/desk/``) writes as module ``desk``, the module its tables carry: a planted write
    into ``seats_*`` or ``meta_*`` is found in the code, while its own ``desk_*`` write passes. Shown planted, then on
    the repository as it is."""
    assert OWNERS["desk"] == "desk"
    engine = planted / "scripts" / "engine"
    assert foreign_writes(engine) == []
    desk = engine / "desk"
    desk.mkdir(exist_ok=True)
    (desk / "mine.py").write_text(
        "def keep(store):\n    with store.write('desk') as tx:\n        tx.execute('INSERT INTO desk_planted(v) VALUES (1)')\n",
        encoding="utf-8")
    (desk / "planted.py").write_text(
        "def steal(store):\n    with store.write('seats') as tx:\n        tx.execute('DELETE FROM seats_items')\n",
        encoding="utf-8")
    (desk / "planted_too.py").write_text(
        "def steal(store):\n    with store.write('meta') as tx:\n        tx.execute('INSERT INTO meta_programs VALUES (1)')\n",
        encoding="utf-8")
    assert sorted(foreign_writes(engine)) == ["desk/planted.py:2 desk code writes as 'seats'",
                                              "desk/planted_too.py:2 desk code writes as 'meta'"]
    assert [v for v in foreign_writes(ENGINE) if v.startswith("desk/")] == []   # the repository as it is


def test_d1_the_desk_cannot_write_seats_or_meta_tables():
    """The same boundary at run time: the Desk's transaction writes ``desk_*`` tables only, and a planted statement
    against ``seats_*`` or ``meta_*`` is refused with ``WriteRefused``, writing nothing."""
    store = Store.memory()
    store.schema("desk.planted", ["CREATE TABLE desk_planted(v TEXT)"])
    store.schema("seats.planted", ["CREATE TABLE seats_planted(v TEXT)"])
    store.schema("meta.planted", ["CREATE TABLE meta_planted(v TEXT)"])
    with pytest.raises(WriteRefused, match="module 'desk' may write only desk_\\* tables, not seats_planted"):
        with store.write("desk") as tx:   # the planted violation, at run time
            tx.execute("INSERT INTO seats_planted(v) VALUES ('not yours')")
    with pytest.raises(WriteRefused, match="module 'desk' may write only desk_\\* tables, not meta_planted"):
        with store.write("desk") as tx:
            tx.execute("DELETE FROM meta_planted")
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_planted(v) VALUES ('mine')")
    assert [tuple(r) for r in store.read("SELECT v FROM desk_planted")] == [("mine",)]
    assert [tuple(r) for r in store.read("SELECT v FROM seats_planted")] == []
    assert [tuple(r) for r in store.read("SELECT v FROM meta_planted")] == []


@pytest.mark.parametrize("line", ["import engine.desk", "import engine.desk as desk", "from engine.desk import Desk",
                                  "from ..desk import DeliverySeam", "from engine import desk"])
def test_d1_seats_never_imports_the_desk(planted, line):
    """Seats reaches a ``desk_*`` table through the Store's read, never through ``engine.desk`` (§6.3: ``queue.prune``
    carries no such import): a planted Desk import in ``engine/seats/`` is found, absolutely and relatively."""
    engine = planted / "scripts" / "engine"
    (engine / "seats" / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    found = [v for v in seats_imports_meta_or_switchboard(engine) if "engine.desk" in v]
    assert found and all(v.startswith("seats/planted.py:1 ") for v in found)
    assert [v for v in seats_imports_meta_or_switchboard(ENGINE) if "engine.desk" in v] == []   # as it is


def test_d1_oc_desk_never_opens_the_store_file(planted):
    """The Desk's one command-line entry point enters the store through ``engine.desk``/``Store``, never by opening the
    engine's store file itself (Guard 3): a planted direct opener in ``scripts/oc_desk.py`` is found. The live file is
    checked only for the one thing D-1 owns, that it never names the store's file; the guard's other branch has its own
    pre-existing findings, which this test neither repairs nor depends on."""
    scripts = planted / "scripts"
    engine = scripts / "engine"
    (scripts / "oc_desk.py").write_text(f"import sqlite3\nDB = sqlite3.connect('/x/{STORE_FILE}')\n", encoding="utf-8")
    assert store_file_openers(planted, engine) == ["scripts/oc_desk.py names " + STORE_FILE]
    assert STORE_FILE not in (SCRIPTS / "oc_desk.py").read_text(encoding="utf-8")   # the repository as it is


# ------------------------------------------------------------------ W1-F1 ([ap:N1Y42G] §9.2.7): room.py's one live-phase set

def room_live_phase_literals(path: Path) -> list[str]:
    """A tuple, set or list literal in ``room.py`` that spells the full canonical live-phase set: the set has one
    home, ``session_card.LIVE_PHASES``, and a second literal copy drifts silently."""
    import session_card
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
            values = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            if session_card.LIVE_PHASES <= values:
                found.append(f"{path.name}:{node.lineno} spells the live phases")
    return found


def test_w1f1_room_uses_only_session_cards_live_phase_set(planted):
    """W1-F1 §9.2.7 and §14.1: ``scripts/engine/room.py`` carries no literal full live-phase tuple, set or list, and
    its running filter uses ``session_card.LIVE_PHASES``. Shown to bite on each literal form, then to pass on the
    repository as it is."""
    room = ENGINE / "room.py"
    assert "LIVE_PHASES" in room.read_text(encoding="utf-8")        # the canonical import, not a copy
    assert room_live_phase_literals(room) == []                     # the repository as it is
    copy = planted / "scripts" / "engine" / "room.py"
    assert room_live_phase_literals(copy) == []
    text = copy.read_text(encoding="utf-8")
    for literal in ('("starting", "running", "waiting", "recovering")',
                    '{"starting", "running", "waiting", "recovering"}',
                    '["starting", "running", "waiting", "recovering"]'):
        copy.write_text(f"{text}\nPLANTED = {literal}\n", encoding="utf-8")
        assert [v.split(":")[0] for v in room_live_phase_literals(copy)] == ["room.py"]
    copy.write_text(f'{text}\nPLANTED = ("starting", "running")\n', encoding="utf-8")
    assert room_live_phase_literals(copy) == []                     # a partial phase tuple is not a copy


def _f2_production_python(repo):
    return [path for path in python_files(repo)
            if not _is_test(path.relative_to(repo).as_posix()) and "fixtures" not in path.parts]


def f2_live_phase_copies(repo):
    """The full canonical live set has one production owner, never a consumer-local literal."""
    found = []
    for path in _f2_production_python(repo):
        if path == repo / "scripts" / "session_card.py":
            continue
        found.extend(f"{path.relative_to(repo).as_posix()}:{hit.split(':', 1)[1]}"
                     for hit in room_live_phase_literals(path))
    return sorted(found)


def test_f2_join_repo_wide_live_phases_have_one_owner(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    path = folder / "planted.py"
    for literal in ('("starting", "running", "waiting", "recovering")',
                    '{"starting", "running", "waiting", "recovering"}',
                    '["starting", "running", "waiting", "recovering"]'):
        path.write_text(f"LIVE = {literal}\n", encoding="utf-8")
        assert f2_live_phase_copies(tmp_path) == ["scripts/planted.py:1 spells the live phases"]
    assert f2_live_phase_copies(REPO) == []


def f2_non_live_settlement(repo):
    """A non-live branch cannot substitute the word settled for the independent settlement verdict."""
    def names_live(node):
        return any((isinstance(n, ast.Name) and n.id in {"live", "turn_live"})
                   or (isinstance(n, ast.Attribute) and n.attr in {"live", "turn_live"})
                   for n in ast.walk(node))

    def settlement_test(node):
        def mentions(value):
            return any((isinstance(n, ast.Name) and "settled" in n.id)
                       or (isinstance(n, ast.Attribute) and "settled" in n.attr)
                       or (isinstance(n, ast.Constant) and n.value == "settled")
                       for n in ast.walk(value))
        negative = any(
            isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not) and mentions(n.operand)
            or isinstance(n, ast.Compare) and mentions(n.left)
            and any(isinstance(c, ast.Constant) and c.value is False for c in n.comparators)
            for n in ast.walk(node))
        return mentions(node) and not negative

    def says_settled(nodes):
        """Find an unguarded settlement emission, without erasing a nested strict-settlement check."""
        for node in nodes:
            if isinstance(node, (ast.If, ast.IfExp)) and settlement_test(node.test):
                # A positive strict verdict may authorize its true branch, never its false branch.
                branch = node.orelse if isinstance(node.orelse, list) else [node.orelse]
                if says_settled(branch):
                    return True
                continue
            if isinstance(node, ast.Constant) and node.value == "settled":
                return True
            if says_settled(list(ast.iter_child_nodes(node))):
                return True
        return False

    found = []
    for path in _f2_production_python(repo):
        if path == repo / "scripts" / "session_card.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.If, ast.IfExp)) or not names_live(node.test):
                continue
            negated = any(
                isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not) and names_live(n.operand)
                or isinstance(n, ast.Compare) and names_live(n.left)
                and any(isinstance(c, ast.Constant) and c.value is False for c in n.comparators)
                for n in ast.walk(node.test))
            if negated and settlement_test(node.test):
                continue
            branch = (node.body if negated else node.orelse)
            branch = branch if isinstance(branch, list) else [branch]
            if says_settled(branch):
                found.append(f"{path.relative_to(repo).as_posix()}:{node.lineno} treats non-live as settled")
    return sorted(found)


def test_f2_join_repo_wide_non_live_never_formats_as_settled(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    path = folder / "planted.py"
    path.write_text('def state(live):\n    return "running" if live else "settled"\n', encoding="utf-8")
    assert f2_non_live_settlement(tmp_path) == ["scripts/planted.py:2 treats non-live as settled"]
    path.write_text('def state(live, settled):\n    return "settled" if settled else "done"\n', encoding="utf-8")
    assert f2_non_live_settlement(tmp_path) == []
    path.write_text('def state(live, settled):\n    if live:\n        return "live"\n'
                    '    elif not live and settled:\n        return "settled"\n', encoding="utf-8")
    assert f2_non_live_settlement(tmp_path) == []
    path.write_text('def state(live, settled):\n    if live:\n        return "live"\n'
                    '    elif settled:\n        return "done"\n    else:\n        return "settled"\n', encoding="utf-8")
    assert f2_non_live_settlement(tmp_path)
    path.write_text('def state(live, settled):\n    if not live and not settled:\n'
                    '        return "settled"\n', encoding="utf-8")
    assert f2_non_live_settlement(tmp_path)
    assert f2_non_live_settlement(REPO) == []


def f2_private_process_witnesses(repo):
    """Raw /proc stat witnesses and signal-zero liveness skip the canonical zombie/boot-aware owner."""
    found = []
    for path in _f2_production_python(repo):
        if path == repo / "scripts" / "proc_witness.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                strings = [n.value for n in ast.walk(node)
                           if isinstance(n, ast.Constant) and isinstance(n.value, str)]
                raw_stat = any("/proc" in s for s in strings) and any(
                    "/stat" in s or s == "stat" for s in strings)
                reads = any(isinstance(n, ast.Call) and (
                    isinstance(n.func, ast.Name) and n.func.id == "open"
                    or isinstance(n.func, ast.Attribute) and n.func.attr in {"open", "read_text", "read_bytes"})
                    for n in ast.walk(node))
                if raw_stat and reads:
                    found.append(f"{path.relative_to(repo).as_posix()}:{node.lineno} reads a private process stat")
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "os"
                    and node.func.attr == "kill" and len(node.args) > 1
                    and isinstance(node.args[1], ast.Constant) and node.args[1].value == 0):
                found.append(f"{path.relative_to(repo).as_posix()}:{node.lineno} uses signal-zero liveness")
    return sorted(set(found))


def test_f2_join_repo_wide_process_witnesses_use_the_shared_owner(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    path = folder / "planted.py"
    path.write_text('from pathlib import Path\nimport os\n'
                    'def start(pid):\n    return Path(f"/proc/{pid}/stat").read_text().split()[21]\n'
                    'def alive(pid):\n    os.kill(pid, 0)\n', encoding="utf-8")
    assert f2_private_process_witnesses(tmp_path) == [
        "scripts/planted.py:3 reads a private process stat", "scripts/planted.py:6 uses signal-zero liveness"]
    _w2c_assert_no_new_findings(f2_private_process_witnesses(REPO),
                                W2C_BASE_PIN_KNOWN_RED["private_witnesses"], "private-process-witness")


def syncer_fallback_sites(text):
    """Find retired fallback definitions, calls, states and inline-mode assignments in production AST."""
    found = []
    for node in ast.walk(ast.parse(text)):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_fall_back"
                or isinstance(node, ast.Attribute) and node.attr == "_fall_back"
                or isinstance(node, ast.Constant) and node.value == "fallen_back"):
            found.append(node.lineno)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if isinstance(value, ast.Constant) and value.value == "inline" and any(
                isinstance(t, ast.Attribute) and t.attr == "mode" or isinstance(t, ast.Name) and t.id == "mode"
                for target in targets for t in ast.walk(target)):
                found.append(node.lineno)
    return sorted(set(found))


def collector_autonomous_sites(host_text, collector_text):
    found = []
    for node in ast.walk(ast.parse(host_text)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "tick":
            receiver = ast.unparse(node.func.value)
            if receiver == "collector" or receiver.endswith(".collector"):
                found.append(f"host:{node.lineno} calls the private collector loop")
    for node in ast.walk(ast.parse(collector_text)):
        if isinstance(node, ast.Name) and node.id == "MAX_CLOSES_IN_FLIGHT":
            found.append(f"collector:{node.lineno} names a shared close cap")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("stalled:"):
            found.append(f"collector:{node.lineno} emits a work-stall close refusal")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in ("tick", "_judge_one"):
            if any(isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and
                   call.func.attr in ("_judge_one", "close", "close_input", "terminate") for call in ast.walk(node)):
                found.append(f"collector:{node.lineno} drives autonomous close admission")
    return sorted(set(found))


def syncer_fallback_references(root):
    """Scan every production Python file, including catalog callers, for retired durability vocabulary."""
    return sorted(f"{path.relative_to(root).as_posix()}:{number}"
                  for path in python_files(root) if not _is_test(path.relative_to(root).as_posix())
                  for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                  if "_fall_back" in line or "fallen_back" in line)


def test_no_syncer_fallback_mode(tmp_path):
    """Reject planted runtime fallback paths and obsolete production callers, preserving startup selection."""
    assert syncer_fallback_sites("class Syncer:\n    mode = 'group'\n") == []
    for text in (
        "class Syncer:\n    def _fall_back(self): pass\n",
        "def f(s): s._fall_back('slow')\n",
        "state = 'fallen_back'\n",
        "def f(s): s.mode = 'inline'\n",
    ):
        assert syncer_fallback_sites(text)
    path = SCRIPTS / "claude_headless" / "syncer.py"
    assert syncer_fallback_sites(path.read_text(encoding="utf-8")) == []
    assert syncer_fallback_references(SCRIPTS) == []
    catalog = tmp_path / "claude_headless" / "catalog"
    catalog.mkdir(parents=True)
    planted = catalog / "cards.py"
    for text in ("state = 'fallen_back'\n", "def f(s): s._fall_back('slow')\n"):
        planted.write_text(text, encoding="utf-8")
        assert syncer_fallback_references(tmp_path) == ["claude_headless/catalog/cards.py:1"]
    planted.unlink()
    (catalog / "test_cards.py").write_text("state = 'fallen_back'\n", encoding="utf-8")
    (catalog / "startup.py").write_text("_start_mode = 'inline'\nMODES = ('inline', 'group')\n", encoding="utf-8")
    assert syncer_fallback_references(tmp_path) == []


def test_no_collector_autonomous_close_or_stalled_promotion():
    assert collector_autonomous_sites("def tick(): pass\n", "def validate_decider(value): return value\n") == []
    assert collector_autonomous_sites("def f(self): self.collector.tick()\n", "")
    assert collector_autonomous_sites("", "reason = f'stalled:{code}'\n")
    assert collector_autonomous_sites("", "MAX_CLOSES_IN_FLIGHT = 4\n")
    assert collector_autonomous_sites("", "class Collector:\n    def tick(self): self._judge_one()\n")
    host = (SCRIPTS / "claude_headless" / "host.py").read_text(encoding="utf-8")
    collector = (SCRIPTS / "claude_headless" / "collector.py").read_text(encoding="utf-8")
    assert collector_autonomous_sites(host, collector) == []


# ------------------------------------------------------------------ W2-A P1 ([ap:Z6W2VV] §6.1): the mailbox and Strand boundaries

def msg_and_strand_json_extract(engine: Path) -> list[str]:
    """``scripts/engine/msg/`` and ``scripts/engine/strand/`` never use SQL ``json_extract`` predicates or indexes."""
    found = []
    for package in ("msg", "strand"):
        folder = engine / package
        if not folder.exists():
            continue
        for path in python_files(folder):
            rel = path.relative_to(engine).as_posix()
            for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if "json_extract" in line.lower():
                    found.append(f"{rel}:{lineno} uses json_extract")
    return sorted(found)


def test_w2a_msg_and_strand_never_use_json_extract(tmp_path):
    """The mailbox and the Strand keep their hot predicates in columns, never in SQL ``json_extract``."""
    sample = tmp_path / "engine"
    assert msg_and_strand_json_extract(sample) == []
    for package in ("msg", "strand"):
        target = sample / package / "planted.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("SQL = \"SELECT * FROM t WHERE json_extract(body, '$.x') = 1\"\n", encoding="utf-8")
    assert msg_and_strand_json_extract(sample) == [
        "msg/planted.py:1 uses json_extract",
        "strand/planted.py:1 uses json_extract",
    ]
    assert msg_and_strand_json_extract(ENGINE) == []   # the repository as it is


def test_w2a_closed_outbox_owners_and_allowlist():
    """§6.1 with W2-B P1, W3-A P1, W4-A P8, W4-B P1, W6-P1 and W5-B.6: each package owns its code, and the outbox is
    exactly the fifteen declared pairs."""
    assert (OWNERS["msg"] == "msg" and OWNERS["strand"] == "strand" and OWNERS["dk"] == "dk"
            and OWNERS["prog"] == "prog")
    assert OUTBOX_WRITES == frozenset({
        ("strand", "msg"), ("dk", "msg"), ("dk", "desk"), ("desk", "dk"), ("desk", "msg"),
        ("msg", "desk"), ("seats", "msg"), ("msg", "seats"), ("sb", "msg"), ("alloc", "msg"),
        ("prog", "msg"), ("prog", "seats"), ("prog", "dk"), ("prog", "desk"), ("meta", "prog"),
    })



@pytest.mark.parametrize("line", ["import engine.msg", "import engine.strand", "from engine import msg",
                                  "from engine import strand", "from ..msg import Mail", "from ..strand import Strand"])
def test_w2a_seats_never_imports_the_mailbox_or_the_strand(tmp_path, line):
    """Guard 2 over the two new packages: Seats reaches them through the Store and the injected Door, never an import."""
    engine = tmp_path / "engine"
    seats = engine / "seats"
    seats.mkdir(parents=True)
    (seats / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    found = seats_imports_meta_or_switchboard(engine)
    assert found and all(item.startswith("seats/planted.py:1 ") for item in found)
# ------------------------------------------------------------------ W1-F3 negative postconditions (P8)

W1F3_W7_QUICK_POLICY = frozenset({"oc_export.py"})
W1F3_DELETED_POLICY_SYMBOLS = ("program_quick_maps", "root_policy_maps", "read_running_roots", "agy_busy_rows",
                               "claude_busy_rows", "stopped_background_warning", "other_busy_conductors")
W1F3_CONSUMERS = ("oc_launch.py", "conductor_bookkeeping.py", "oc_view_sources.py", "oc_view_story.py",
                  "oc_view.py", "oc_preflight.py", "oc_allocator_statements.py", "oc_allocator_compile.py",
                  "oc_optimizer.py", "oc_seat.py", "oc_engage.py", "oc_running.py", "oc_peek.py",
                  "oc_meta.py", "oc_seal_status.py", "program_cards.py")
W1F3_SEED_STAGE_SEAMS = frozenset({"oc_view.py", "oc_preflight.py", "conductor_bookkeeping.py"})
W1F3_PROMPT_DRIFT_PRODUCERS = frozenset({"oc_launch.py", "oc_seat.py", "claude_manager_headless.py",
                                        "claude_headless/seat_prompt.py", "claude_headless/card_writer.py",
                                        "session_card.py"})
W1F3_RETIRED_APP_TEXT = ("context_readout_for_uuid", "_host_context_windows", "_learn_windows")


def w1f3_production(scripts: Path):
    for path in python_files(scripts):
        rel = path.relative_to(scripts)
        if path.name.startswith("test_") or "fixtures" in rel.parts:
            continue
        yield rel.as_posix(), path


def w1f3_quick_policy_callers(scripts: Path) -> list[str]:
    """A production ``quick_policy(...)`` call or import outside its five sanctioned homes (W6 Guard 9: the definition,
    the one-time migrator's legacy import, and the three W7 callers; no other module reads the quick policy)."""
    found = []
    for rel, path in w1f3_production(scripts):
        if rel == "oc_common.py" or rel == "engine/meta/typed_migrate.py" or rel.rsplit("/", 1)[-1] in W1F3_W7_QUICK_POLICY:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                func = node.func
                name = (func.id if isinstance(func, ast.Name)
                        else func.attr if isinstance(func, ast.Attribute) else None)
                if name == "quick_policy":
                    found.append(f"{rel}:{node.lineno} calls quick_policy(")
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "quick_policy":
                        found.append(f"{rel}:{node.lineno} imports quick_policy")
    return found


def w1f3_deleted_policy_symbols(scripts: Path) -> list[str]:
    """The retired external policy/blocker readers by name, in production code only."""
    found = []
    for rel, path in w1f3_production(scripts):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name) and node.id in W1F3_DELETED_POLICY_SYMBOLS:
                found.append(f"{rel}:{node.lineno} names {node.id}")
            elif isinstance(node, ast.Attribute) and node.attr in W1F3_DELETED_POLICY_SYMBOLS:
                found.append(f"{rel}:{node.lineno} names {node.attr}")
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in W1F3_DELETED_POLICY_SYMBOLS:
                        found.append(f"{rel}:{node.lineno} imports {alias.name}")
    return found


def w1f3_preflight_probes(scripts: Path) -> list[str]:
    """Private native busy probes left in ``oc_preflight``'s launch-blocker path."""
    path = scripts / "oc_preflight.py"
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in ("oc_agy", "oc_claude")
                and node.attr in ("state", "socket_occupied", "status")):
            found.append(f"oc_preflight.py:{node.lineno} probes {node.value.id}.{node.attr}")
    return found


def w1f3_seed_stage_reads(scripts: Path) -> list[str]:
    """A consumer's ``seed['stage_configuration']`` read outside its display/resolve seam."""
    found = []
    for name in W1F3_CONSUMERS:
        path = scripts / name
        if not path.exists():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                    and node.value.id == "seed" and isinstance(node.slice, ast.Constant)
                    and node.slice.value == "stage_configuration"):
                hit = True
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
                  and node.func.value.id == "seed" and node.args
                  and isinstance(node.args[0], ast.Constant)
                  and node.args[0].value == "stage_configuration"):
                hit = True
            else:
                hit = False
            if hit and name not in W1F3_SEED_STAGE_SEAMS:
                found.append(f"{name}:{node.lineno} reads seed.stage_configuration")
    return found


def w1f3_prompt_drift_scrapers(scripts: Path) -> list[str]:
    """A consumer reading ``labels['prompt_drift']`` outside the launch/card producers."""
    found = []
    for rel, path in w1f3_production(scripts):
        if rel in W1F3_PROMPT_DRIFT_PRODUCERS:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "labels" and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "prompt_drift"):
                found.append(f"{rel}:{node.lineno} scrapes labels.get('prompt_drift')")
            elif (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
                  and isinstance(node.value, ast.Name) and node.value.id == "labels"
                  and isinstance(node.slice, ast.Constant) and node.slice.value == "prompt_drift"):
                found.append(f"{rel}:{node.lineno} scrapes labels['prompt_drift']")
    return found


def w1f3_tuple_text(text: str, name: str) -> str:
    match = re.search(rf"{re.escape(name)} = \((.*?)\n\)", text, re.S)
    return match.group(1) if match else ""


def w1f3_method_text(text: str, name: str) -> str:
    start = text.index(f"def {name}(")
    after = text[start + 1:]
    stop = re.search(r"\n    def ", after)
    return text[start:start + 1 + stop.start()] if stop else text[start:]


def w1f3_app_single_carrier(repo: Path) -> list[str]:
    """The App's retired multi-carrier context fields and hardcoded projection defaults."""
    text = (repo / "transcription-pane" / "claude_live.py").read_text(encoding="utf-8")
    found = [f"claude_live.py names {token}" for token in W1F3_RETIRED_APP_TEXT if token in text]
    checks = (("_BASE_SESSION_FIELDS", "'context_windows'", "context_windows"),
              ("_BASE_GENERATION_FIELDS", "'last_completed_model_call'", "last_completed_model_call"),
              ("_BASE_GENERATION_FIELDS", "'context'", "context"))
    for tuple_name, forbidden, label in checks:
        if forbidden in w1f3_tuple_text(text, tuple_name):
            found.append(f"claude_live.py {tuple_name} carries {label}")
    room = w1f3_method_text(text, "_room_to_record")
    if "'generation': 0" in room:
        found.append("claude_live.py _room_to_record hardcodes 'generation': 0")
    if "'account': {}" in room:
        found.append("claude_live.py _room_to_record hardcodes 'account': {}")
    return found


def w1f3_config_dir_projection(scripts: Path) -> list[str]:
    """``config_dir`` read inside the two public-account projectors."""
    found = []
    for rel, name in (("claude_headless/card_writer.py", "_public_account"), ("session_card.py", "_account")):
        tree = ast.parse((scripts / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name != name:
                continue
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Constant)
                        and sub.slice.value == "config_dir"):
                    found.append(f"{rel}:{name} reads config_dir")
                elif isinstance(sub, ast.Attribute) and sub.attr == "config_dir":
                    found.append(f"{rel}:{name} reads config_dir")
                elif (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                      and sub.func.attr == "get" and sub.args
                      and isinstance(sub.args[0], ast.Constant) and sub.args[0].value == "config_dir"):
                    found.append(f"{rel}:{name} reads config_dir")
    return found


def w1f3_switchboard_context(scripts: Path) -> list[str]:
    """A live Claude context RPC or a ``facts['context']`` side copy in the Switchboard checks."""
    path = scripts / "engine" / "switchboard" / "checks.py"
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "context_report"):
            found.append(f"checks.py:{node.lineno} calls context_report")
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
              and node.func.value.id == "facts" and node.args
              and isinstance(node.args[0], ast.Constant) and node.args[0].value == "context"):
            found.append(f"checks.py:{node.lineno} reads facts.get('context')")
    return found


def w1f3_optimizer_bounded(text: str) -> list[str]:
    found = []
    if "ThreadPoolExecutor" in text:
        found.append("oc_optimizer.py names ThreadPoolExecutor")
    if re.search(r"^\s*def _bounded\b", text, re.MULTILINE):
        found.append("oc_optimizer.py defines _bounded")
    return found


def w1f3_collector_clean(text: str) -> list[str]:
    return [f"collector.py names {token}" for token in ("_FINAL_ITEM_EXACT", "work_unknown") if token in text]


def test_w1f3_external_quick_policy_retired_except_w7_allowlist(tmp_path):
    scripts = tmp_path / "scripts"
    (scripts / "engine" / "meta").mkdir(parents=True)
    (scripts / "engine" / "meta" / "typed_migrate.py").write_text("def f(n):\n    return quick_policy(n)\n")
    (scripts / "oc_common.py").write_text("def quick_policy(n):\n    return None\n")
    (scripts / "oc_export.py").write_text("quick_policy('x')\n")
    assert w1f3_quick_policy_callers(scripts) == []
    # W6 Guard 9 narrows the engine/meta home to the one-time migrator: another module there now bites.
    (scripts / "engine" / "meta" / "views.py").write_text("def f(n):\n    return quick_policy(n)\n")
    assert w1f3_quick_policy_callers(scripts) == ["engine/meta/views.py:2 calls quick_policy("]
    (scripts / "engine" / "meta" / "views.py").unlink()
    (scripts / "oc_planted.py").write_text(
        "from oc_common import quick_policy\ndef f(n):\n    return quick_policy(n)\n")
    assert w1f3_quick_policy_callers(scripts) == ["oc_planted.py:1 imports quick_policy",
                                                  "oc_planted.py:3 calls quick_policy("]
    assert w1f3_quick_policy_callers(SCRIPTS) == []   # the repository as it is


def test_w1f3_policy_and_blocker_deleted_symbols_and_seed_readers(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "oc_planted.py").write_text(
        "def f():\n    return program_quick_maps, root_policy_maps, read_running_roots\n")
    (scripts / "oc_preflight.py").write_text(
        "def f(host, sid):\n    oc_agy.state(host, sid)\n    oc_claude.status(sid)\n"
        "    return oc_agy.socket_occupied\n")
    (scripts / "oc_launch.py").write_text("def f(seed):\n    return seed.get('stage_configuration')\n")
    (scripts / "oc_view.py").write_text("def g(seed):\n    return seed.get('stage_configuration')\n")
    assert sorted(w1f3_deleted_policy_symbols(scripts)) == [
        "oc_planted.py:2 names program_quick_maps", "oc_planted.py:2 names read_running_roots",
        "oc_planted.py:2 names root_policy_maps"]
    assert sorted(w1f3_preflight_probes(scripts)) == sorted([
        "oc_preflight.py:2 probes oc_agy.state", "oc_preflight.py:3 probes oc_claude.status",
        "oc_preflight.py:4 probes oc_agy.socket_occupied"])
    assert w1f3_seed_stage_reads(scripts) == ["oc_launch.py:2 reads seed.stage_configuration"]
    assert w1f3_deleted_policy_symbols(SCRIPTS) == []
    assert w1f3_preflight_probes(SCRIPTS) == []
    assert w1f3_seed_stage_reads(SCRIPTS) == []


def test_w1f3_optimizer_no_bounded_or_threadpoolexecutor(tmp_path):
    text = "from concurrent.futures import ThreadPoolExecutor\ndef _bounded(f):\n    return f\n"
    assert w1f3_optimizer_bounded(text) == ["oc_optimizer.py names ThreadPoolExecutor",
                                            "oc_optimizer.py defines _bounded"]
    assert w1f3_optimizer_bounded((SCRIPTS / "oc_optimizer.py").read_text(encoding="utf-8")) == []


def test_w1f3_watch_work_unknown_non_destructive_and_collector_clean(tmp_path):
    from engine.seats import watch
    assert "work_unknown" not in watch.FORCED
    assert "work_unknown" not in watch.OPENCODE_ITEMS
    assert "work_unknown" in watch.STUCK
    assert w1f3_collector_clean((SCRIPTS / "claude_headless" / "collector.py").read_text(encoding="utf-8")) == []
    assert w1f3_collector_clean("_FINAL_ITEM_EXACT = 'work_unknown'\n") == [
        "collector.py names _FINAL_ITEM_EXACT", "collector.py names work_unknown"]


def test_w1f3_single_carrier_app_switchboard_meta_and_prompt_drift_allowlist(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "oc_planted.py").write_text(
        "def f(labels):\n    return labels['prompt_drift'], labels.get('prompt_drift')\n")
    (scripts / "oc_seat.py").write_text("labels['prompt_drift'] = 'x'\n")
    (scripts / "session_card.py").write_text("raw = labels.get('prompt_drift')\n")
    assert w1f3_prompt_drift_scrapers(scripts) == [
        "oc_planted.py:2 scrapes labels['prompt_drift']",
        "oc_planted.py:2 scrapes labels.get('prompt_drift')"]
    assert w1f3_prompt_drift_scrapers(SCRIPTS) == []

    repo = tmp_path / "repo"
    pane = repo / "transcription-pane"
    pane.mkdir(parents=True)
    (pane / "claude_live.py").write_text(
        "_BASE_SESSION_FIELDS = (\n    'cwd', 'context_windows',\n)\n"
        "_BASE_GENERATION_FIELDS = (\n    'model', 'last_completed_model_call', 'context',\n)\n"
        "class C:\n    def _room_to_record(self):\n        return {'generation': 0, 'account': {}}\n"
        "X = context_readout_for_uuid\n")
    assert sorted(w1f3_app_single_carrier(repo)) == sorted([
        "claude_live.py names context_readout_for_uuid",
        "claude_live.py _BASE_SESSION_FIELDS carries context_windows",
        "claude_live.py _BASE_GENERATION_FIELDS carries last_completed_model_call",
        "claude_live.py _BASE_GENERATION_FIELDS carries context",
        "claude_live.py _room_to_record hardcodes 'generation': 0",
        "claude_live.py _room_to_record hardcodes 'account': {}"])
    assert w1f3_app_single_carrier(REPO) == []

    (scripts / "session_card.py").write_text("def _account(given):\n    return given['config_dir']\n")
    (scripts / "claude_headless").mkdir()
    (scripts / "claude_headless" / "card_writer.py").write_text(
        "def _public_account(raw):\n    return raw.get('config_dir')\n")
    assert sorted(w1f3_config_dir_projection(scripts)) == [
        "claude_headless/card_writer.py:_public_account reads config_dir",
        "session_card.py:_account reads config_dir"]
    assert w1f3_config_dir_projection(SCRIPTS) == []

    from engine.meta import AGY_FACTS
    assert "context" not in AGY_FACTS

    checks = scripts / "engine" / "switchboard"
    checks.mkdir(parents=True)
    (checks / "checks.py").write_text(
        "def f(oc_claude):\n    oc_claude.context_report()\n    return facts.get('context')\n")
    assert w1f3_switchboard_context(scripts) == ["checks.py:2 calls context_report",
                                                 "checks.py:3 reads facts.get('context')"]
    assert w1f3_switchboard_context(SCRIPTS) == []
# ------------------------------------------------------------------ W5-A marks, notes and views (spec [ap:P91EIJ] §8 P6)

MARK_RETIRED_FILES = ("session-pins.json", "sidebar-showcase.json", "program-bookmarks.json",
                      "session-notes.json", "session-names.json", "item-tags.json",
                      "model-choices.json", "view-saved.json", "view-roots.json")
MARK_RETIRED_FOLDERS = ("round-reads/", "item-favorites/", "app-marks/recovery")
MARK_JSON_ALLOWED = {"scripts/engine/mark/migrate.py", "scripts/oc_marks.py",
                     "scripts/oc_history_settings.py"}
MARK_A4_FILES = ("scripts/history_trim.py", "scripts/oc_carry_forward.py", "scripts/memory/app_notes.py")
MARK_A4_ROOM_CALLERS = ("scripts/oc_carry_forward.py:_room_marks", "scripts/memory/app_notes.py:read_sources")


def _prose_values(tree):
    """Every module/class/function docstring value: a docstring may NAME a retired store, never read one."""
    prose = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                prose.add(id(body[0].value))
    return prose


def retired_mark_json_readers(root: Path) -> list[str]:
    """Production Python naming a retired W5-A mark document or folder as a live string literal.

    Docstrings may describe the retired stores (migrate.py and the settings map read them); a real
    literal is a path being built and belongs only in the allowlist."""
    found = []
    for path in python_files(root):
        rel = path.relative_to(root).as_posix()
        if rel in MARK_JSON_ALLOWED or _is_test(rel):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        prose = _prose_values(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in prose:
                continue
            value = node.value
            if any(name in value for name in MARK_RETIRED_FILES) or any(folder in value for folder in MARK_RETIRED_FOLDERS):
                found.append(f"{rel}:{node.lineno} names {value[:70]!r}")
    return found


def room_mark_json_extract(path: Path) -> list[int]:
    """Lines where Room.marks/notes/views read a JSON expression in SQL (the marks are columns)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in ("marks", "notes", "views"):
            for inner in ast.walk(node):
                if (isinstance(inner, ast.Constant) and isinstance(inner.value, str)
                        and "json_extract" in inner.value.lower()):
                    found.append(inner.lineno)
    return found


def mark_writes_validate(path: Path) -> list[str]:
    """The public mark writers whose subject never passed the canonical address codec."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    required = {"set_mark": "validate_subject", "clear_mark": "validate_subject",
                "put_note": "subject_for_note", "delete_note": "subject_for_note"}
    missing = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in required:
            calls = {inner.func.id for inner in ast.walk(node)
                     if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name)}
            if required[node.name] not in calls:
                missing.append(node.name)
    return missing


def markstore_mentions(path: Path) -> list[int]:
    """Lines that name the MarkStore symbol or import it (a beacon comment may describe it)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "MarkStore":
            found.append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr == "MarkStore":
            found.append(node.lineno)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(alias.name == "MarkStore" or alias.name.endswith(".MarkStore") for alias in node.names):
                found.append(node.lineno)
    return found


def json_pin_literals(path: Path) -> list[int]:
    """Lines holding a real `session-pins.json` string literal (never a docstring or a comment)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    prose = _prose_values(tree)
    return [node.lineno for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and "session-pins.json" in node.value and id(node) not in prose]


def mark_writer_callsites(path: Path, functions) -> list[str]:
    """The A4 call sites that must reach the mark store through Room, never MarkStore or a JSON path."""
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in functions:
            body = ast.get_source_segment(text, node) or ""
            names_markstore = any(isinstance(inner, ast.Name) and inner.id == "MarkStore"
                                  for inner in ast.walk(node))
            pool_literal = any(isinstance(inner, ast.Constant) and isinstance(inner.value, str)
                               and "session-pins.json" in inner.value for inner in ast.walk(node))
            if names_markstore:
                found.append(f"{path.name}:{node.lineno} {node.name} names MarkStore")
            if pool_literal:
                found.append(f"{path.name}:{node.lineno} {node.name} names session-pins.json")
            if "Room." not in body and node.name in ("_room_marks", "read_sources"):
                found.append(f"{path.name}:{node.lineno} {node.name} does not read through Room")
    return found


def test_w5a_no_live_reader_of_a_retired_mark_json_store(tmp_path):
    planted = tmp_path / "scripts"
    planted.mkdir()
    (planted / "oc_planted.py").write_text("PATH = 'library/app-marks/session-pins.json'\n", encoding="utf-8")
    (planted / "prose.py").write_text('"""session-pins.json is retired."""\n', encoding="utf-8")
    assert retired_mark_json_readers(planted) == [
        "oc_planted.py:1 names 'library/app-marks/session-pins.json'"]
    assert retired_mark_json_readers(REPO) == []


def test_w5a_room_mark_reads_use_columns_not_json_extract(tmp_path):
    planted = tmp_path / "room.py"
    planted.write_text("class Room:\n    def marks(self):\n        return self.store.read('SELECT json_extract(m.meta_json)')\n",
                       encoding="utf-8")
    assert room_mark_json_extract(planted) == [3]
    room = ENGINE / "room.py"
    assert room_mark_json_extract(room) == []
    assert "json_extract" not in room.read_text(encoding="utf-8").lower()


def test_w5a_every_mark_write_validates_its_subject(tmp_path):
    from engine.mark import MarkAddressError, MarkStore
    from engine.mark import schema
    planted = tmp_path / "store.py"
    planted.write_text("class S:\n    def set_mark(self, subject):\n        pass\n"
                       "    def put_note(self, kind, ident):\n        return subject_for_note(kind, ident)\n",
                       encoding="utf-8")
    assert mark_writes_validate(planted) == ["set_mark"]
    assert mark_writes_validate(ENGINE / "mark" / "store.py") == []
    with Store.open(tmp_path / "engine.sqlite3") as store:
        schema.ensure(store)
        marks = MarkStore(store)
        marks.mark_migrated_for_test()
        for subject in ("11111111-2222-4333-8444-555555555555", "session:11111111-2222-4333-8444-555555555555"):
            with pytest.raises(MarkAddressError):
                marks.set_mark(subject, "star")
        with pytest.raises(MarkAddressError):
            marks.put_note("session", "11111111-2222-4333-8444-555555555555")


def test_w5a_the_four_a4_call_sites_read_only_through_room(tmp_path):
    planted = tmp_path / "trim.py"
    planted.write_text("def plan():\n    return MarkStore.open()\n", encoding="utf-8")
    assert mark_writer_callsites(planted, ("plan",)) == ["trim.py:1 plan names MarkStore"]
    assert mark_writer_callsites(REPO / "scripts" / "history_trim.py", ("plan", "trim_one")) == []
    for rel in MARK_A4_FILES:
        path = REPO / rel
        assert markstore_mentions(path) == [], rel          # beacon prose may describe it; code never names it
        assert json_pin_literals(path) == [], rel
    for spec in MARK_A4_ROOM_CALLERS:
        rel, name = spec.split(":")
        assert mark_writer_callsites(REPO / rel, (name,)) == [], spec


# ------------------------------------------- W5-B.5a Companion Store #10 and the one program-status owner

# V2's marks boundary (Companion Store #10, [ap:QFDR6V] §3.7): every read travels through Room. A MarkStore
# construction over an open store (``MarkStore(room.store)``) is the read bypass itself, and every MarkStore
# read method below is a read wherever it is called, in a GET or in a POST write handler; the handlers mutate
# only. ``note_versions`` is judged by receiver, because ``Room.note_versions`` is the legitimate read.
V2_MARK_READS = frozenset({
    "get_meta", "revision", "list_marks", "list_notes", "get_mark", "get_note", "get_view",
    "list_views", "list_tag_defs",
})
V2_MARK_DEAD_TOKENS = ("round-reads-since", "rev:read:")


def _markstore_ctor(func) -> bool:
    """``MarkStore(...)`` in any spelling (``MarkStore(...)``, ``engine.mark.MarkStore(...)``)."""
    return ((isinstance(func, ast.Name) and func.id == "MarkStore")
            or (isinstance(func, ast.Attribute) and func.attr == "MarkStore"))


def _is_markstore_call(value) -> bool:
    """A MarkStore construction or ``MarkStore.open(...)``: whatever a local name holds after the assignment."""
    if not isinstance(value, ast.Call):
        return False
    if _markstore_ctor(value.func):
        return True
    return (isinstance(value.func, ast.Attribute) and value.func.attr in ("open", "reader")
            and _markstore_ctor(value.func.value))


def _markstore_names(tree) -> set:
    """Local names holding a MarkStore: an assigned constructor/``MarkStore.open`` or a typed parameter."""
    names = {"MarkStore"}
    for node in ast.walk(tree):
        if isinstance(node, ast.arg) and isinstance(node.annotation, ast.Name) and node.annotation.id == "MarkStore":
            names.add(node.arg)
        elif isinstance(node, ast.Assign) and _is_markstore_call(node.value):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign):
            if node.value is not None and _is_markstore_call(node.value) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
            elif isinstance(node.annotation, ast.Name) and node.annotation.id == "MarkStore" \
                    and isinstance(node.target, ast.Name):
                names.add(node.target.id)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if _is_markstore_call(item.context_expr) and isinstance(item.optional_vars, ast.Name):
                    names.add(item.optional_vars.id)
    return names


def v2_markstore_reads(root: Path) -> list[str]:
    """Production modules under ``manager-v2/`` reading marks through MarkStore instead of Room (Store #10)."""
    folder = root / "manager-v2"
    if not folder.is_dir():
        return []
    found: list[str] = []
    for path in sorted(folder.rglob("*.py")):
        parts = path.relative_to(folder).parts
        if "tests" in parts or path.name.startswith("test_"):
            continue
        rel = f"manager-v2/{path.relative_to(folder).as_posix()}"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for token in V2_MARK_DEAD_TOKENS:
                    if token in node.value:
                        found.append(f"{rel}:{node.lineno} names {token!r}")
        bound = _markstore_names(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if _markstore_ctor(node.func):
                for arg in (*node.args, *(kw.value for kw in node.keywords)):
                    rendered = ast.unparse(arg)
                    if rendered == "store" or rendered.endswith(".store"):
                        found.append(f"{rel}:{node.lineno} constructs MarkStore over {rendered}")
            elif isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr in V2_MARK_READS:
                    found.append(f"{rel}:{node.lineno} reads {attr} instead of Room")
                elif attr == "note_versions" and (
                        (isinstance(node.func.value, ast.Name) and node.func.value.id in bound)
                        or _is_markstore_call(node.func.value)):
                    found.append(f"{rel}:{node.lineno} reads MarkStore.note_versions instead of Room")
    return sorted(found)


def program_status_owner_sites(root: Path) -> list[str]:
    """Every place the program-status predicate is widened back past its one owner (rules.program_status)."""
    found: list[str] = []
    for path in python_files(root):
        rel = path.relative_to(root).as_posix()
        if _is_test(rel):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "program_status":
                params = [a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
                if "open_work" in params:
                    found.append(f"{rel}:{node.lineno} program_status still takes open_work")
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else (
                    func.attr if isinstance(func, ast.Attribute) else None)
                if name == "program_status" and any(kw.arg == "open_work" for kw in node.keywords):
                    found.append(f"{rel}:{node.lineno} program_status called with open_work=")
    meta = root / "scripts" / "engine" / "meta" / "__init__.py"
    if meta.is_file():
        for node in ast.walk(ast.parse(meta.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                    and node.value.value == "waiting"
                    and any(isinstance(t, ast.Name) and t.id == "status" for t in node.targets)):
                found.append(f"scripts/engine/meta/__init__.py:{node.lineno} overrides status = \"waiting\"")
    return sorted(found)


V2_DEPENDENCY_TOKENS = ("manager_v2", "v2.sqlite3", ":9912")


def room_v2_dependency_sites(root: Path) -> list[str]:
    """``scripts/engine/`` importing ``manager_v2``, naming ``v2.sqlite3`` or reaching the V2 ``:9912`` port."""
    engine = root / "scripts" / "engine"
    if not engine.is_dir():
        return []
    found: list[str] = []
    for path in python_files(engine):
        rel = path.relative_to(root).as_posix()
        if _is_test(rel):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        prose = _prose_values(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "manager_v2" or alias.name.startswith("manager_v2."):
                        found.append(f"{rel}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "manager_v2" or module.startswith("manager_v2."):
                    found.append(f"{rel}:{node.lineno} imports from {module}")
            elif isinstance(node, ast.Name) and node.id == "manager_v2":
                found.append(f"{rel}:{node.lineno} references manager_v2")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
                for token in V2_DEPENDENCY_TOKENS:
                    if token in node.value:
                        found.append(f"{rel}:{node.lineno} names {token!r}")
            elif isinstance(node, ast.Constant) and type(node.value) is int and node.value == 9912:
                found.append(f"{rel}:{node.lineno} names port 9912")
    return sorted(found)


def _plant(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_v2_no_markstore_reads(tmp_path):
    """Companion Store #10: V2 reads marks only through Room; the planted bypass is caught by the same scanner."""
    _plant(tmp_path / "bad", "manager-v2/marks_bridge.py", (
        'KINDS = ("stars", "round-reads-since")\n'
        'def read(room):\n'
        '    ms = MarkStore(room.store)\n'
        '    return ms.get_meta("round_reads_since"), ms.revision("stars")\n'
        'def peek(room):\n'
        '    marks = MarkStore(room.store)\n'
        '    return marks.get_mark("turn:x", "star")\n'
        'def witness(room):\n'
        '    return room.mark_revisions()\n'
        'def versions(room):\n'
        '    return room.note_versions("turn", "x")\n'))
    assert v2_markstore_reads(tmp_path / "bad") == [
        "manager-v2/marks_bridge.py:1 names 'round-reads-since'",
        "manager-v2/marks_bridge.py:3 constructs MarkStore over room.store",
        "manager-v2/marks_bridge.py:4 reads get_meta instead of Room",
        "manager-v2/marks_bridge.py:4 reads revision instead of Room",
        "manager-v2/marks_bridge.py:6 constructs MarkStore over room.store",
        "manager-v2/marks_bridge.py:7 reads get_mark instead of Room",
    ]
    _plant(tmp_path / "clean", "manager-v2/marks_bridge.py", (
        'def witness(room):\n'
        '    return room.mark_revisions(kinds=("stars", "round-reads"))\n'
        'def versions(room):\n'
        '    return room.note_versions("turn", "x")\n'
        'def write(path):\n'
        '    marks = MarkStore.open(path)\n'
        '    try:\n'
        '        marks.set_mark("turn:x", "star")\n'
        '        marks.put_note("turn", "x", text="")\n'
        '    finally:\n'
        '        marks.close()\n'))
    assert v2_markstore_reads(tmp_path / "clean") == []
    _plant(tmp_path / "chained", "manager-v2/bridge.py", (
        'def history(path):\n'
        '    return MarkStore.reader(path).note_versions("turn", "x")\n'
        'BAD = "rev:read:session"\n'))
    assert v2_markstore_reads(tmp_path / "chained") == [
        "manager-v2/bridge.py:2 reads MarkStore.note_versions instead of Room",
        "manager-v2/bridge.py:3 names 'rev:read:'",
    ]
    assert v2_markstore_reads(REPO) == []


def test_single_program_status_owner(tmp_path):
    """One 11-row program status: no open_work parameter or caller, and no post-hoc waiting override."""
    _plant(tmp_path / "planted", "scripts/engine/rules.py", (
        'def program_status(lifecycle, *, open_work: bool, card=None):\n'
        '    return "running" if open_work else "UNKNOWN"\n'))
    _plant(tmp_path / "planted", "scripts/engine/meta/__init__.py", (
        'def _program_view(self, handle):\n'
        '    status = rules.program_status(lifecycle, open_work=True, card=records.get("card"))\n'
        '    row["phase"] = "waiting"\n'
        '    phase = "waiting"\n'
        '    if wait is not None:\n'
        '        status = "waiting"\n'
        '    return status\n'))
    assert program_status_owner_sites(tmp_path / "planted") == [
        'scripts/engine/meta/__init__.py:2 program_status called with open_work=',
        'scripts/engine/meta/__init__.py:6 overrides status = "waiting"',
        "scripts/engine/rules.py:1 program_status still takes open_work",
    ]
    _plant(tmp_path / "clean", "scripts/engine/rules.py", (
        'def program_status(lifecycle, *, turn_live, open_legs, card=None, scheduled_wait=None):\n'
        '    return "UNKNOWN"\n'))
    _plant(tmp_path / "clean", "scripts/engine/meta/__init__.py", (
        'def _program_view(self, handle):\n'
        '    status = rules.program_status(lifecycle, turn_live=turn_live, open_legs=open_legs)\n'
        '    row["phase"] = "waiting"\n'
        '    phase = "waiting"\n'
        '    return status\n'))
    assert program_status_owner_sites(tmp_path / "clean") == []
    assert program_status_owner_sites(REPO) == []


def test_room_turns_no_v2_dependency(tmp_path):
    """Room.turns never reaches V2: no manager_v2 import, no v2.sqlite3 name, no :9912 port under engine/."""
    _plant(tmp_path / "bad", "scripts/engine/room.py", (
        '"""Room.turns never reads v2.sqlite3 or opens a :9912 socket."""\n'
        'import manager_v2.server\n'
        'from manager_v2 import reader\n'
        'DB = "manager-v2/v2.sqlite3"\n'
        'URL = "http://127.0.0.1:9912/api/v2/programs"\n'
        'PORT = 9912\n'
        'def f():\n'
        '    return manager_v2.server.health()\n'
        'def g():\n'
        '    """never reads v2.sqlite3."""\n'
        '    return 1\n'))
    assert room_v2_dependency_sites(tmp_path / "bad") == [
        "scripts/engine/room.py:2 imports manager_v2.server",
        "scripts/engine/room.py:3 imports from manager_v2",
        "scripts/engine/room.py:4 names 'v2.sqlite3'",
        "scripts/engine/room.py:5 names ':9912'",
        "scripts/engine/room.py:6 names port 9912",
        "scripts/engine/room.py:8 references manager_v2",
    ]
    _plant(tmp_path / "clean", "scripts/engine/room.py", (
        '"""Room.turns never reads v2.sqlite3 and never opens a :9912 socket (this sentence is prose)."""\n'
        'PORT_V1 = 9911\n'
        'def turns(store, session):\n'
        '    return store.read_snapshot()\n'))
    assert room_v2_dependency_sites(tmp_path / "clean") == []
    assert room_v2_dependency_sites(REPO) == []


# ------------------------------------------------- W2-B no-bypass and retired-owner postconditions (P8)

# What W2-B retired, and where it used to live: a definition, a name load or an attribute read of any of these is a
# reopened bypass. Docstrings and comments are never hits (oc_steer.py still *says* relay_send and resolve_conductor
# in prose); a string constant is, where the retired name is itself a string (relay_retry_at).
W2B_RETIRED_SYMBOLS = {
    "engine/seats/batch.py": ("_held_until", "_relay_one", "relay_retry_at"),
    "oc_inbox_agent.py": ("relay_send",),
    "oc_steer.py": ("claude_queue", "agy_queue", "dispatch_hook", "resolve_conductor"),
    "oc_ask.py": ("ask_dir", "ledger_save", "send_claude", "send_agy", "send_opencode", "busy_refusal"),
    "oc_desk.py": ("cmd_deliver", "DeliverySeam", "resolve_legacy_delivery"),
    "engine/desk/store.py": ("cmd_deliver", "DeliverySeam", "resolve_legacy_delivery"),
    "engine/desk/sweep.py": ("cmd_deliver", "DeliverySeam", "resolve_legacy_delivery"),
    "engine/switchboard/__init__.py": ("_deferred_wakes",),
    "oc_switchboard.py": ("_claims_authority",),
    "oc_doorbell.py": ("_path", "_load", "_save", "_Locked", "_sweep"),
    "oc_strands.py": ("Ledger",),
}
# The retired file stores, in their former owners: any string constant of a former owner spelling one is a reopened
# file path. The two writers are stricter: oc_ask's retired asks folder (every write whose own source names it) and
# oc_doorbell, whose doorbells/*.json store is gone entirely (every write at all).
W2B_RETIRED_FILE_TOKENS = {"oc_strands.py": ("ledger.json", "ledger.lock"), "oc_desk.py": ("desk-wakes",)}
W2B_RETIRED_WRITERS = {"oc_ask.py": "asks", "oc_doorbell.py": None}


def _w2b_docstrings(tree) -> set:
    """The ``id`` of every docstring Constant: prose naming a retired symbol is never a hit."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def w2b_retired_symbol_hits(root: Path) -> list[str]:
    """Every AST definition, name load or attribute read of a retired W2-B owner, in its former home."""
    found = []
    for rel, names in sorted(W2B_RETIRED_SYMBOLS.items()):
        path = root / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = _w2b_docstrings(tree)
        for node in ast.walk(tree):
            said = None
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names:
                said = f"defines {node.name}"
            elif isinstance(node, ast.Name) and node.id in names:
                said = f"names {node.id}"
            elif isinstance(node, ast.Attribute) and node.attr in names:
                said = f"reads .{node.attr}"
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in names
                  and id(node) not in prose):
                said = f"spells {node.value!r}"
            if said:
                found.append(f"{rel}:{node.lineno} {said}")
    strands = root / "oc_strands.py"
    if strands.exists():                       # OpenCode.send: the one method, not the OpenCode client class
        tree = ast.parse(strands.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "OpenCode":
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "send":
                        found.append(f"oc_strands.py:{item.lineno} defines OpenCode.send")
    return sorted(found)


def _w2b_write_calls(tree):
    """Every call that writes a file: ``write_text``, ``json.dump``, or ``open(…, "w"|"a"|"x"|…)``."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        if name in ("write_text", "json.dump"):
            yield node
        elif (name == "open" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
              and isinstance(node.args[1].value, str)
              and any(flag in node.args[1].value for flag in ("w", "a", "x"))):
            yield node


def w2b_retired_file_writers(root: Path) -> list[str]:
    """Every write still aimed at a retired W2-B file store, in its former owner."""
    found = []
    for rel, tokens in sorted(W2B_RETIRED_FILE_TOKENS.items()):
        path = root / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = _w2b_docstrings(tree)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose
                    and any(token in node.value for token in tokens)):
                found.append(f"{rel}:{node.lineno} still spells {node.value!r}")
    for rel, token in sorted(W2B_RETIRED_WRITERS.items()):
        path = root / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in _w2b_write_calls(tree):
            if token is None or token in ast.unparse(call):
                found.append(f"{rel}:{call.lineno} still writes a retired path")
    return sorted(found)


def w2b_native_send_sites(root: Path) -> list[tuple[str, str, str]]:
    """Every ``Door.send`` and ``Seats.deliver`` message call outside tests (the immutable witness's own predicate).

    Not MailWorker.deliver, not an adapter API, and not the host Reader's socket-pair peer ``door``, which passes a
    file descriptor to send file descriptors (IPC, not engine.door delivery)."""
    found = []

    def walk(node, current: str, owner: str = "module"):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            receiver = ast.unparse(node.func.value)
            descriptor_ipc = (len(node.args) >= 2 and isinstance(node.args[1], ast.List)
                              and any(isinstance(n, ast.Attribute) and n.attr == "fileno"
                                      for n in ast.walk(node.args[1])))
            if (node.func.attr == "send" and (receiver == "door" or receiver.endswith(".door"))
                    and not descriptor_ipc):
                found.append((current, owner, "Door.send"))
            if node.func.attr == "deliver" and (
                    receiver in ("seats", "s") or receiver.endswith(".seats")
                    or receiver.startswith("Seats.open(")):
                found.append((current, owner, "Seats.deliver"))
        for child in ast.iter_child_nodes(node):
            walk(child, current, owner)

    for path in sorted(root.rglob("*.py")):
        if path.name.startswith("test_") or any(p in ("tests", "fixtures", "__pycache__") for p in path.parts):
            continue
        walk(ast.parse(path.read_text(encoding="utf-8")), path.relative_to(root).as_posix())
    return found


def w2b_run_manager_native_calls(text: str) -> list[str]:
    """Every native send left inside ``run_manager`` (A2): the Manager steer commits one Mail row and nothing else."""
    found = []
    for node in ast.walk(ast.parse(text)):
        if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "run_manager"):
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call):
                continue
            src = ast.unparse(inner.func)
            if src in ("oc_claude.deliver", "oc_agy.deliver", "claude_queue", "agy_queue", "door.send") \
                    or src.endswith(".door.send"):
                found.append(f"run_manager calls {src} (line {inner.lineno})")
    return sorted(found)


def w2b_queue_delivery_calls(root: Path) -> list[str]:
    """Every production call passing ``delivery="queue"``: W2-B has no queueing delivery mode left."""
    found = []
    for path in python_files(root):
        if path.name.startswith("test_"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if (keyword.arg == "delivery" and isinstance(keyword.value, ast.Constant)
                            and keyword.value.value == "queue"):
                        found.append(f"{path.relative_to(root).as_posix()}:{node.lineno} passes delivery='queue'")
    return sorted(found)


def test_w2b_a2_a4_no_bypass_sends_and_exact_door_seats_remainder(tmp_path):
    """A2/A4: no bypass send survives, and exactly the retained Door remainder (two ``address.deliver`` sends and
    the non-message ``actions.wake``) stays — while ``Seats.deliver`` and ``address.deliver`` stay *defined* for W2-C."""
    scripts = tmp_path / "scripts"
    (scripts / "engine").mkdir(parents=True)
    (scripts / "oc_planted.py").write_text(
        "def f(door, seats):\n"
        "    door.send('sid', 'text')\n"
        "    seats.deliver('role:primary', 'text', label='x')\n"
        "    send(program, 'body', delivery='queue')\n", encoding="utf-8")
    (scripts / "oc_steer.py").write_text(
        "def run_manager(args, text, handle):\n"
        "    oc_claude.deliver(host, eid, 1, text)\n"
        "    agy_queue(host, eid)\n"
        "    return oc_agy.deliver(host, eid, 1, text)\n", encoding="utf-8")
    assert sorted(w2b_native_send_sites(scripts)) == [
        ("oc_planted.py", "f", "Door.send"), ("oc_planted.py", "f", "Seats.deliver")]
    assert w2b_queue_delivery_calls(scripts) == ["oc_planted.py:4 passes delivery='queue'"]
    assert w2b_run_manager_native_calls((scripts / "oc_steer.py").read_text(encoding="utf-8")) == [
        "run_manager calls agy_queue (line 3)",
        "run_manager calls oc_agy.deliver (line 4)",
        "run_manager calls oc_claude.deliver (line 2)"]

    sites = w2b_native_send_sites(SCRIPTS)
    assert sorted(sites) == [
        ("engine/switchboard/actions.py", "wake", "Door.send"),
    ], f"W2-C retires address.deliver; only the retained actions.wake act may send: {sites}"
    assert not [site for site in sites if site[2] == "Seats.deliver"], "Seats.deliver is deleted at W2-C"
    assert hashlib.sha256(
        (SCRIPTS / "engine" / "switchboard" / "actions.py").read_bytes()).hexdigest() == (
        "e7887a7c98a552bcb29521b8bab8b53fc47207bdb43ba7b3370db7882028c320")
    assert w2b_run_manager_native_calls((SCRIPTS / "oc_steer.py").read_text(encoding="utf-8")) == []
    assert w2b_queue_delivery_calls(SCRIPTS) == []


def test_w2b_retired_symbols_and_retired_files_stay_gone(tmp_path):
    """§W2-B: nothing reopens a retired queue, ledger, file store or delivery seam, and the two import/isolation
    guards still hold with the mailbox in place (Guard 2, the Desk's own owner, the closed outbox)."""
    scripts = tmp_path / "scripts"
    (scripts / "engine" / "seats").mkdir(parents=True)
    (scripts / "engine" / "desk").mkdir(parents=True)
    (scripts / "engine" / "switchboard").mkdir(parents=True)
    (scripts / "engine" / "seats" / "batch.py").write_text(
        "def f(batch):\n    return _held_until(batch) if now < batch.get('relay_retry_at') else None\n")
    (scripts / "oc_inbox_agent.py").write_text("def f():\n    return relay_send(1, 'x')\n")
    (scripts / "oc_steer.py").write_text("def f():\n    return claude_queue(host, eid)\n")
    (scripts / "oc_desk.py").write_text("def f(d):\n    return DeliverySeam(d)\n")
    (scripts / "oc_strands.py").write_text(
        "STATE = path / 'ledger.json'\n\n\nclass OpenCode:\n    def send(self, sid, text):\n        return s.send(sid, text)\n")
    assert w2b_retired_symbol_hits(scripts) == [
        "engine/seats/batch.py:2 names _held_until",
        "engine/seats/batch.py:2 spells 'relay_retry_at'",
        "oc_desk.py:2 names DeliverySeam",
        "oc_inbox_agent.py:2 names relay_send",
        "oc_steer.py:2 names claude_queue",
        "oc_strands.py:5 defines OpenCode.send",
    ]
    assert w2b_retired_file_writers(scripts) == ["oc_strands.py:1 still spells 'ledger.json'"]
    (scripts / "oc_ask.py").write_text(
        "def f(state):\n    (state / 'asks' / 'q.json').write_text('{}')\n"
        "    (state / 'spill.txt').write_text('ok')\n")
    assert w2b_retired_file_writers(scripts) == [
        "oc_ask.py:2 still writes a retired path",
        "oc_strands.py:1 still spells 'ledger.json'"]

    assert not (SCRIPTS / "engine" / "desk" / "delivery.py").exists()
    assert w2b_retired_symbol_hits(SCRIPTS) == []
    assert w2b_retired_file_writers(SCRIPTS) == []
    assert seats_imports_meta_or_switchboard(ENGINE) == []
    assert "engine.msg" not in ALLOWED["switchboard"]
    assert engine_imports_beyond(ENGINE, "switchboard") == []
    assert foreign_writes(ENGINE) == []

# ------------------------------------------------------------------ W3-A P1: the docket's static boundaries ([ap:QRST2K] §8 P1)

DK_T10QLX_TOKENS = re.compile(r"\b(?:closes_on|told_at|listing)\b|role:review")


def _is_cards_receiver(expr: ast.AST) -> bool:
    """``cards``, ``the_cards``, ``self.cards``, ``program_cards`` …: a receiver that names the program's cards."""
    if isinstance(expr, ast.Name):
        return "card" in expr.id.lower()
    if isinstance(expr, ast.Attribute):
        return "card" in expr.attr.lower() or "card" in ast.unparse(expr.value).lower()
    return False


def dk_json_extract(engine: Path) -> list[str]:
    """``scripts/engine/dk/`` never uses SQL ``json_extract`` predicates or indexes."""
    found = []
    folder = engine / "dk"
    if not folder.exists():
        return found
    for path in python_files(folder):
        rel = path.relative_to(engine).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "json_extract" in line.lower():
                found.append(f"{rel}:{lineno} uses json_extract")
    return sorted(found)


# ------------------------------------------------------------------ W4-B ([ap:JWQ2W5] §1, §7 Tier 4): program records'
# retired stores, local-section JSON writes, card flocks and engine.prog imports. Each scanner is a pure path-taking
# function whose diagnostics the immutable P5 acceptance adapter can collect (supplied parameters repo/root/scripts/
# engine/path/file_path/text), and each is shown to bite on a planted violation and to pass on the repository as it is.

W4B_RETIRED_STORES_EXCLUDED = frozenset({"scripts/engine/prog/migrate.py", "scripts/oc_history_settings.py"})
W4B_LOCAL_KEYS = frozenset({"stop", "waits", "milestones", "resumed_at", "resumed_how"})
W4B_JSON_WRITERS = frozenset({"dumps", "write_text", "publish"})


def _strings_without_docstrings(tree: ast.Module):
    """Every string constant but the leading docstring of a module, class or function (prose is not a reference)."""
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
    return [node for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings]


def prog_json_extract(engine: Path) -> list[str]:
    """W4-B P1 keeps every queried record field in a typed column: ``engine/prog/`` uses no SQL ``json_extract``."""
    found = []
    folder = engine / "prog"
    if not folder.is_dir():

        return found
    for path in python_files(folder):
        rel = path.relative_to(engine).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "json_extract" in line.lower():
                found.append(f"{rel}:{lineno} uses json_extract")
    return sorted(found)


def dk_t10qlx_boundary_violations(engine: Path) -> list[str]:
    """``scripts/engine/dk/`` keeps the ``[ap:T10QLX]`` §6.8–§6.10 constructs out: those waits are that program's own."""
    found = []
    folder = engine / "dk"
    if not folder.exists():
        return found
    for path in python_files(folder):
        rel = path.relative_to(engine).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if DK_T10QLX_TOKENS.search(line):
                found.append(f"{rel}:{lineno} names a T10QLX §6.8–§6.10 construct")
    return sorted(found)


def dk_step_calls_card_resume(engine: Path) -> list[str]:
    """A ``Docket.step`` that reaches a program's cards to resume them: the keeper owns that call, never the docket."""
    found = []
    folder = engine / "dk"
    if not folder.exists():
        return found
    for path in python_files(folder):
        rel = path.relative_to(engine).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.ClassDef) and node.name == "Docket"):
                continue
            for member in node.body:
                if not (isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name == "step"):
                    continue
                for inner in ast.walk(member):
                    if (isinstance(inner, ast.ImportFrom) and inner.module
                            and inner.module.split(".")[-1] == "program_cards"
                            and any(alias.name == "resume" for alias in inner.names)):
                        found.append(f"{rel}:{inner.lineno} imports resume from program_cards inside step")
                    if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
                            and inner.func.attr == "resume" and _is_cards_receiver(inner.func.value)):
                        found.append(f"{rel}:{inner.lineno} calls resume on a cards receiver inside step")
    return sorted(found)


def test_w3a_dk_never_uses_json_extract(tmp_path):
    """The docket keeps its hot predicates in columns, never in SQL ``json_extract``."""
    sample = tmp_path / "engine"
    assert dk_json_extract(sample) == []
    target = sample / "dk" / "planted.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("SQL = \"SELECT json_extract(refs_json, '$.x') FROM dk_decisions\"\n", encoding="utf-8")
    assert dk_json_extract(sample) == ["dk/planted.py:1 uses json_extract"]
    assert dk_json_extract(ENGINE) == []   # the repository as it is


def test_w3a_dk_preserves_t10qlx_boundary(tmp_path):
    """§6.8–§6.10 stay that program's own: no docket file names their constructs."""
    sample = tmp_path / "engine"
    assert dk_t10qlx_boundary_violations(sample) == []
    target = sample / "dk" / "planted.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("COLUMNS = ('closes_on', 'told_at', 'listing')\nROLE = 'role:review'\n", encoding="utf-8")
    assert dk_t10qlx_boundary_violations(sample) == [
        "dk/planted.py:1 names a T10QLX §6.8–§6.10 construct",
        "dk/planted.py:2 names a T10QLX §6.8–§6.10 construct",
    ]
    assert dk_t10qlx_boundary_violations(ENGINE) == []   # the repository as it is


def test_w3a_docket_step_never_calls_program_cards_resume(tmp_path):
    """``Docket.step`` never resumes a program's cards itself; the keeper owns that call."""
    sample = tmp_path / "engine"
    assert dk_step_calls_card_resume(sample) == []
    called = sample / "dk" / "store.py"
    called.parent.mkdir(parents=True, exist_ok=True)
    called.write_text(
        "from program_cards import resume\n\n\nclass Docket:\n    def step(self, now=None):\n"
        "        self.cards.resume('program')\n", encoding="utf-8")
    imported = sample / "dk" / "store2.py"
    imported.write_text(
        "class Docket:\n    def step(self):\n        from program_cards import resume\n        return resume\n",
        encoding="utf-8")
    assert dk_step_calls_card_resume(sample) == sorted([
        "dk/store.py:6 calls resume on a cards receiver inside step",
        "dk/store2.py:3 imports resume from program_cards inside step",
    ])
    assert dk_step_calls_card_resume(ENGINE) == []   # the repository as it is


@pytest.mark.parametrize("line", ["import engine.dk", "from engine import dk", "from ..dk import Docket"])
def test_w3a_seats_never_imports_dk(tmp_path, line):
    """Guard 2 over the docket: Seats reaches it through the Store and the injected Door, never an import."""
    engine = tmp_path / "engine"
    seats = engine / "seats"
    seats.mkdir(parents=True)
    (seats / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    found = seats_imports_meta_or_switchboard(engine)
    assert found and all(item.startswith("seats/planted.py:1 ") for item in found)
    assert seats_imports_meta_or_switchboard(ENGINE) == []   # the repository as it is




# ---------------------------------------------------------------- W4-A P8: retired storage must be unreachable

RETIRED_REGISTRY_NAMES = frozenset({
    "sessions_archive", "sessions_archive_version", "close_part", "move_closed_rows", "cached_registry",
    "registry_from_note", "registry_rows", "read_registry", "live_registry",
})
W4A_EXEMPT_FILES = ("scripts/engine/seats/tenures_backfill.py",)   # Tier 3(a): the one-time migration reader


def _w4a_production_files(root: Path):
    """Every production Python file beneath the repository's ``scripts/`` and ``transcription-pane/`` trees."""
    for folder in (root / "scripts", root / "transcription-pane"):
        for path in python_files(folder):
            relative = path.relative_to(root).as_posix()
            if path.name.startswith("test_") or "fixtures" in path.parts or relative in W4A_EXEMPT_FILES:
                continue
            yield path, relative


def _inside_a_classifier(node, parents, relative: str):
    """Whether ``node`` sits inside a pure non-authority node-skip classifier (Tier 3(b))."""
    while node in parents:
        node = parents[node]
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and relative == "scripts/oc_view_story.py" and node.name == "_registry_fixture"):
            return True
    return False


def retired_registry_or_archive_readers(root: Path) -> list[str]:
    """W4A-1: no production file names a retired registry/archive reader or an archive authority key."""
    found = []
    for path, relative in _w4a_production_files(root):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if _inside_a_classifier(node, parents, relative):
                continue
            word = (node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute)
                    else node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None)
            if word in RETIRED_REGISTRY_NAMES:
                found.append(f"{relative}:{node.lineno} {word}")
            if isinstance(node, ast.ImportFrom):
                found.extend(f"{relative}:{node.lineno} imports {alias.name}"
                             for alias in node.names if alias.name in RETIRED_REGISTRY_NAMES)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in (
                    "sessions_archive", "sessions_archive_version"):
                found.append(f"{relative}:{node.lineno} archive authority key")
    return found


def meta_tenures_outside(root: Path) -> list[str]:
    """W4A-2: the retired Meta tenure table and its two readers are named only by their own migration history."""
    found = []
    for path, relative in _w4a_production_files(root):
        if relative == "scripts/engine/meta/index.py":
            continue   # Tier 3(d): SCHEMA step 1's CREATE and the DROP that retires it
        text = path.read_text(encoding="utf-8", errors="replace")
        if "meta_tenures" in text and "meta_tenures" not in META_LEGACY_READ_SEAMS.get(relative, frozenset()):
            found.append(f"{relative} names meta_tenures")
        for node in ast.walk(ast.parse(text)):
            if (isinstance(node, ast.Attribute) and node.attr in ("tenures", "put_tenures")
                    and ((isinstance(node.value, ast.Name) and node.value.id in ("index", "meta_index"))
                         or (isinstance(node.value, ast.Attribute) and node.value.attr == "index"))):
                found.append(f"{relative}:{node.lineno} calls retired index.{node.attr}")
            if (isinstance(node, ast.ImportFrom)
                    and ((node.module or "").endswith("meta.index") or node.module == "index")
                    and any(alias.name in ("tenures", "put_tenures") for alias in node.names)):
                found.extend(f"{relative}:{node.lineno} imports retired index.{alias.name}"
                             for alias in node.names if alias.name in ("tenures", "put_tenures"))
    return found


def test_allocator_legacy_meta_read_seams_are_table_scoped(tmp_path):
    for relative in META_LEGACY_READ_SEAMS:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("SQL = 'SELECT conductor FROM meta_programs'\n"
                        "OLD = 'SELECT session FROM meta_tenures'\n", encoding="utf-8")
    engine = tmp_path / "scripts" / "engine"
    assert meta_tables_outside(tmp_path, engine) == []
    assert meta_tenures_outside(tmp_path) == []
    for relative in META_LEGACY_READ_SEAMS:
        path = tmp_path / relative
        path.write_text(path.read_text() + "BAD = 'SELECT id FROM meta_sessions'\n", encoding="utf-8")
    assert len(meta_tables_outside(tmp_path, engine)) == len(META_LEGACY_READ_SEAMS)
    # A sanctioned table read must not allow the retired index API back into the same file.
    path = tmp_path / "scripts" / "oc_room.py"
    path.write_text(path.read_text() + "index.tenures(store, program)\n", encoding="utf-8")
    assert any("calls retired index.tenures" in hit for hit in meta_tenures_outside(tmp_path))


def manager_session_config_readers(root: Path) -> list[str]:
    """W4A-3: no production file pairs the shared JSON config loader with the retired manager_session key."""
    found = []
    for path, relative in _w4a_production_files(root):
        if relative in ("scripts/oc_common.py", "scripts/oc_backend.py"):
            continue   # Tier 3(c): the loader, CONFIG_PATH, and the preserved Claude settings
        tree = ast.parse(path.read_text(encoding="utf-8"))
        loader = key = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "oc_common":
                loader = loader or any(alias.name in ("load_config", "save_config") for alias in node.names)
            if isinstance(node, ast.Call):
                name = (node.func.attr if isinstance(node.func, ast.Attribute)
                        else node.func.id if isinstance(node.func, ast.Name) else None)
                owner = (getattr(node.func.value, "id", None)
                         if isinstance(node.func, ast.Attribute) else None)
                if name in ("load_config", "save_config") and owner in (None, "oc_common"):
                    loader = True       # a bare call is this file's own or oc_common's, never another loader
            if isinstance(node, ast.Constant) and node.value == "manager_session":
                key = True
        if loader and key:
            found.append(f"{relative} pairs the shared config loader with manager_session")
    return found


def outbox_and_isolation_intact(engine: Path) -> list[str]:
    """W4A-4: the tenure handover outbox pair is admitted and Guards #1–#7 still hold on this tree."""
    found = []
    if ("seats", "msg") not in OUTBOX_WRITES:
        found.append("OUTBOX_WRITES lacks ('seats', 'msg')")
    found.extend(foreign_writes(engine))
    found.extend(meta_imports_control(engine))
    found.extend(meta_writes_workflowy(engine))
    found.extend(seats_imports_meta_or_switchboard(engine))
    return found


def test_w4a_retired_registry_readers_absent_and_planted_bite(tmp_path):
    """P8.1/P8.2 W4A-1: the joined repository is clean and a planted reader is named."""
    assert retired_registry_or_archive_readers(REPO) == []
    sample = tmp_path / "scripts"
    (sample / "engine" / "seats").mkdir(parents=True)
    (tmp_path / "transcription-pane").mkdir()
    (sample / "planted.py").write_text(
        "sessions_archive = None\n"
        "from oc_common import registry_from_note\n"
        "move_closed_rows = lambda *a: None\n"
        "def f():\n    return cached_registry(None, '')\n", encoding="utf-8")
    found = retired_registry_or_archive_readers(tmp_path)
    assert found and all(item.startswith("scripts/planted.py:") for item in found), found
    assert any("sessions_archive" in item for item in found)
    assert any("registry_from_note" in item for item in found)


def test_w4a_meta_tenures_retired_and_planted_bites(tmp_path):
    """P8.1/P8.2 W4A-2: the joined repository is clean and each planted literal or retired reader is named."""

    def planted(name, source):
        root = tmp_path / name
        (root / "scripts").mkdir(parents=True)
        (root / "transcription-pane").mkdir()
        (root / "scripts" / "planted.py").write_text(source, encoding="utf-8")
        return meta_tenures_outside(root)

    assert meta_tenures_outside(REPO) == []
    assert planted("literal", "SQL = 'DROP TABLE meta_tenures'\n") == [
        "scripts/planted.py names meta_tenures"]
    assert planted("reader", "from engine.meta import index\n"
                             "def f(store, h): return index.tenures(store, h)\n") == [
        "scripts/planted.py:2 calls retired index.tenures"]
    assert planted("writer", "from engine.meta import index\n"
                             "def g(tx, p, rows): index.put_tenures(tx, p, rows)\n") == [
        "scripts/planted.py:2 calls retired index.put_tenures"]


def test_w4a_manager_session_config_readers_absent_and_planted_bite(tmp_path):
    """P8.1/P8.2 W4A-3: no live config read/write of manager_session; a planted pairing is named."""
    assert manager_session_config_readers(REPO) == []
    sample = tmp_path / "scripts"
    sample.mkdir()
    (tmp_path / "transcription-pane").mkdir()
    (sample / "planted.py").write_text(
        "from oc_common import save_config\n"
        "def stamp():\n    save_config({'manager_session': '381'})\n", encoding="utf-8")
    assert manager_session_config_readers(tmp_path) == [
        "scripts/planted.py pairs the shared config loader with manager_session"]


def test_w4a_outbox_pair_admitted_and_planted_foreign_write_bites(planted):
    """P8.1/P8.2 W4A-4: the tenure pair is admitted, the repository holds, and a planted crossing is named."""
    assert ("seats", "msg") in OUTBOX_WRITES
    assert outbox_and_isolation_intact(ENGINE) == []
    engine = planted / "scripts" / "engine"
    (engine / "meta" / "planted.py").write_text(
        "def steal(store):\n    with store.write('seats') as tx:\n        tx.execute('INSERT INTO seats_x VALUES (1)')\n",
        encoding="utf-8")
    found = foreign_writes(engine)
    assert any("planted.py" in item for item in found), found


def retired_program_stores(repo: Path) -> list[str]:
    """No production file reads or writes the retired ``program-seals.jsonl`` / ``seal-queue.json``.

    Only the one-time migrator and the settings constant map may name them; every other production Python file under
    ``scripts/`` and ``transcription-pane/`` is scanned, tests and fixtures aside. Docstrings are documentation, and a
    string constant containing whitespace is a prose sentence (an audit report), never an operational path; a
    path-shaped constant bites, and so does ``settings.mark_path('seals')``."""
    found = []
    for top in ("scripts", "transcription-pane"):
        tree_root = repo / top
        if not tree_root.is_dir():
            continue
        for path in python_files(tree_root):
            relative = path.relative_to(repo)
            rel = relative.as_posix()
            if rel in W4B_RETIRED_STORES_EXCLUDED:
                continue
            if path.name.startswith("test_") or path.name.endswith("_test.py"):
                continue
            if "tests" in relative.parts or "fixtures" in relative.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            for node in _strings_without_docstrings(tree):
                if "program-seals.jsonl" not in node.value and "seal-queue.json" not in node.value:
                    continue
                if any(character.isspace() for character in node.value):
                    continue   # a prose sentence: documentation, not an operational reference
                found.append(f"{rel}:{node.lineno} references retired program store in a string literal")
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "mark_path"):
                    continue
                argument = node.args[0] if node.args else next(
                    (keyword.value for keyword in node.keywords if keyword.arg == "name"), None)
                if isinstance(argument, ast.Constant) and argument.value == "seals":
                    found.append(f"{rel}:{node.lineno} references retired program store through mark_path('seals')")
    return sorted(found)


def card_json_local_section_writes(scripts: Path) -> list[str]:
    """``program_cards.py`` writes no local-only section into a program-card JSON file.

    The local sections live in ``prog_records``; a function that serializes JSON (or is ``_project``/``_save``/
    ``save``) may not build a dict key, call ``_typed_carried`` or assign a card field before that serialization.
    Every function of ``program_cards.py`` serializes JSON, so every card write is covered."""
    path = scripts / "program_cards.py"
    if not path.exists():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        writes_json = node.name in ("_project", "_save", "save") or any(
            isinstance(child, ast.Attribute) and child.attr in W4B_JSON_WRITERS for child in ast.walk(node))
        if not writes_json:
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Dict):
                for key in child.keys:
                    if isinstance(key, ast.Constant) and key.value in W4B_LOCAL_KEYS:
                        found.append(f"{path.name}:{child.lineno} {node.name} builds a JSON dict key {key.value!r}")
            elif isinstance(child, ast.Call) and isinstance(child.func, ast.Name) \
                    and child.func.id == "_typed_carried":
                found.append(f"{path.name}:{child.lineno} {node.name} carries local sections with _typed_carried")
            elif isinstance(child, ast.Assign):
                for target in child.targets:
                    if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) \
                            and target.slice.value in W4B_LOCAL_KEYS:
                        found.append(f"{path.name}:{child.lineno} {node.name} assigns {target.slice.value!r} "
                                     "before a JSON write")
    return sorted(set(found))


def wait_participant_card_flocks(engine: Path) -> list[str]:
    """The two scheduled-wait participants take no ``ProgramCards`` flock: SQLite serializes them now."""
    found = []
    for relative in ("switchboard/watches.py", "msg/worker.py"):
        path = engine / relative
        if not path.exists():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
            if isinstance(node, ast.Attribute) and node.attr in ("_locked", "_async_locked"):
                found.append(f"{relative}:{node.lineno} acquires ProgramCards.{node.attr} flock")
    return sorted(found)


def seats_or_switchboard_imports_prog(engine: Path) -> list[str]:
    """Seats and the Switchboard never import ``engine.prog``, absolutely or relatively (Guard #2 over the package)."""
    found = []
    for package in ("seats", "switchboard"):
        folder = engine / package
        if not folder.is_dir():
            continue
        for path in python_files(folder):
            rel = path.relative_to(engine).as_posix()
            here = ["engine", *path.relative_to(engine).parts[:-1]]
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = ".".join((here[:len(here) - node.level + 1] if node.level else [])
                                    + ([node.module] if node.module else []))
                    names = [base] + [f"{base}.{alias.name}" for alias in node.names]
                else:
                    continue
                if any(name == "engine.prog" or name.startswith("engine.prog.") for name in names):
                    found.append(f"{rel}:{node.lineno} imports engine.prog")
    return sorted(found)


@pytest.fixture
def w4b_tree(tmp_path) -> Path:
    """A throwaway repository shaped like the scan targets: clean engine packages and one empty transcription-pane."""
    root = tmp_path / "repository"
    for relative in ("scripts/engine/prog", "scripts/engine/seats", "scripts/engine/switchboard",
                     "scripts/engine/msg", "scripts/engine/meta", "transcription-pane"):
        (root / relative).mkdir(parents=True)
    for relative in ("scripts/engine/door.py", "scripts/engine/room.py", "scripts/engine/meta/rules.py",
                     "scripts/program_cards.py", "scripts/engine/switchboard/watches.py",
                     "scripts/engine/msg/worker.py"):
        (root / relative).write_text("# A clean static fixture.\n", encoding="utf-8")
    return root


def test_w4b_scanners_find_nothing_in_the_repository():
    """W4-B P5.1: the five records guards pass on the repository as it is, with P1's registration in place."""
    assert OWNERS["prog"] == "prog"
    assert {("prog", "msg"), ("prog", "seats"), ("prog", "dk")} <= OUTBOX_WRITES
    assert prog_json_extract(ENGINE) == []
    assert retired_program_stores(REPO) == []
    assert card_json_local_section_writes(SCRIPTS) == []
    assert wait_participant_card_flocks(ENGINE) == []
    assert seats_or_switchboard_imports_prog(ENGINE) == []


@pytest.mark.parametrize("source", [
    'SQL = "SELECT * FROM prog_records WHERE json_extract(body, \'$.x\') = 1"\n',
    'SQL = "CREATE INDEX bad ON prog_records(json_extract(body, \'$.x\'))"\n',
])
def test_w4b_prog_json_extract_guard_bites(w4b_tree, source):
    path = w4b_tree / "scripts" / "engine" / "prog" / "store.py"
    path.write_text(source, encoding="utf-8")
    assert prog_json_extract(w4b_tree / "scripts" / "engine") == ["prog/store.py:1 uses json_extract"]


@pytest.mark.parametrize("relative, source", [
    ("scripts/oc_posture.py",
     "from pathlib import Path\ndef read_seals(now):\n    return Path('program-seals.jsonl').read_text()\n"),
    ("scripts/oc_posture.py",
     "def read_seals(now):\n    return open(settings.mark_path('seals')).read()\n"),
    ("scripts/oc_marks.py",
     "def _ledger_step(settings, state_root, row):\n"
     "    return open(settings.mark_path('seals'), 'w').write('{}')\n"),
    ("scripts/oc_marks.py",
     "from pathlib import Path\ndef cutover():\n    return Path('program-seals.jsonl').read_bytes()\n"),
    ("scripts/future/oc_unlisted_consumer.py",
     "from pathlib import Path\ndef read():\n    return Path('program-seals.jsonl').read_text()\n"),
    ("scripts/future/oc_unlisted_consumer.py",
     "def read(settings):\n    return open(settings.mark_path('seals')).read()\n"),
    ("scripts/future/oc_unlisted_consumer.py",
     "from pathlib import Path\ndef write():\n    return Path('seal-queue.json').write_text('{}')\n"),
    ("transcription-pane/future/consumer.py",
     "from pathlib import Path\ndef read():\n    return Path('seal-queue.json').read_text()\n"),
    ("transcription-pane/future/consumer.py",
     "def read(settings):\n    return open(settings.mark_path('seals')).read()\n"),
])
def test_w4b_retired_program_store_guard_bites_every_production_file(w4b_tree, relative, source):
    path = w4b_tree / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# A clean static fixture.\n", encoding="utf-8")
    assert retired_program_stores(w4b_tree) == []
    path.write_text(source, encoding="utf-8")
    assert retired_program_stores(w4b_tree)


def test_w4b_retired_program_store_guard_keeps_only_the_contract_exclusions(w4b_tree):
    """The migrator and the settings constant map are the only names; prose is documentation, a path is a reference."""
    (w4b_tree / "scripts/engine/prog/migrate.py").write_text(
        "from pathlib import Path\ndef read():\n"
        "    return Path('program-seals.jsonl').read_text(), Path('seal-queue.json').read_text()\n",
        encoding="utf-8")
    (w4b_tree / "scripts/oc_history_settings.py").write_text(
        "MARK_FILES = {'seals': 'program-seals.jsonl'}\n", encoding="utf-8")
    (w4b_tree / "scripts/test_legacy_fixture.py").write_text(
        "def fixture(settings):\n    return open(settings.mark_path('seals')).read()\n", encoding="utf-8")
    (w4b_tree / "scripts/fixtures").mkdir()
    (w4b_tree / "scripts/fixtures/legacy.py").write_text("PATH = 'seal-queue.json'\n", encoding="utf-8")
    assert retired_program_stores(w4b_tree) == []
    report = w4b_tree / "scripts/preload_rewrite"
    report.mkdir()
    (report / "s1_reports.py").write_text(
        "L = ['- Seal text: the seal index `app-marks/program-seals.jsonl` is retired.']\n", encoding="utf-8")
    assert retired_program_stores(w4b_tree) == []      # a prose sentence is documentation
    (w4b_tree / "scripts/unlisted_settings_reader.py").write_text(
        "def load(settings):\n    return open(settings.mark_path('seals')).read()\n", encoding="utf-8")
    assert retired_program_stores(w4b_tree) == [
        "scripts/unlisted_settings_reader.py:2 references retired program store through mark_path('seals')"]
    (w4b_tree / "scripts/unlisted_settings_reader.py").write_text(
        "PATH = 'app-marks/program-seals.jsonl'\n", encoding="utf-8")
    assert retired_program_stores(w4b_tree)


@pytest.mark.parametrize("field", ["stop", "waits", "milestones", "resumed_at", "resumed_how"])
def test_w4b_card_json_local_section_write_guard_bites(w4b_tree, field):
    source = (
        "import json\nfrom pathlib import Path\n"
        "def save(card, folder):\n"
        f"    local = {{'{field}': card.get('{field}')}}\n"
        "    (Path(folder) / 'program-cards' / 'ABC123.json').write_text(json.dumps(local))\n")
    path = w4b_tree / "scripts/program_cards.py"
    path.write_text("# A clean static fixture.\n", encoding="utf-8")
    assert card_json_local_section_writes(w4b_tree / "scripts") == []
    path.write_text(source, encoding="utf-8")
    assert card_json_local_section_writes(w4b_tree / "scripts")


def test_w4b_card_json_local_section_guard_allows_stripping_and_reads_the_cache(w4b_tree):
    """A projection that strips the local keys, and a load that reads them, are not writes of them."""
    (w4b_tree / "scripts/program_cards.py").write_text(
        "import json\nfrom pathlib import Path\n"
        "def _save(card, folder):\n"
        "    out = {key: value for key, value in card.items() if key not in _LOCAL_KEYS}\n"
        "    for key in _LOCAL_KEYS:\n        out.pop(key, None)\n"
        "    (Path(folder) / 'program-cards' / 'ABC123.json').write_text(json.dumps(out))\n"
        "def load(card):\n    return card.get('resumed_at'), card.get('stop')\n", encoding="utf-8")
    assert card_json_local_section_writes(w4b_tree / "scripts") == []


@pytest.mark.parametrize("relative", ["scripts/engine/switchboard/watches.py", "scripts/engine/msg/worker.py"])
def test_w4b_wait_participant_card_flock_guard_bites(w4b_tree, relative):
    path = w4b_tree / relative
    path.write_text("# A clean static fixture.\n", encoding="utf-8")
    assert wait_participant_card_flocks(w4b_tree / "scripts" / "engine") == []
    path.write_text("from program_cards import ProgramCards\n"
                    "def reconcile(program):\n    with ProgramCards()._locked(program):\n        pass\n",
                    encoding="utf-8")
    assert wait_participant_card_flocks(w4b_tree / "scripts" / "engine")


@pytest.mark.parametrize("package", ["seats", "switchboard"])
@pytest.mark.parametrize("source", ["import engine.prog\n", "from engine.prog import ProgRecords\n",
                                    "from ..prog import ProgRecords\n", "from engine import prog\n"])
def test_w4b_seats_and_switchboard_never_import_prog(w4b_tree, package, source):
    path = w4b_tree / "scripts" / "engine" / package / "planted.py"
    path.write_text("# A clean static fixture.\n", encoding="utf-8")
    assert seats_or_switchboard_imports_prog(w4b_tree / "scripts" / "engine") == []
    assert seats_imports_meta_or_switchboard(w4b_tree / "scripts" / "engine") == []
    path.write_text(source, encoding="utf-8")
    assert seats_or_switchboard_imports_prog(w4b_tree / "scripts" / "engine")
    if package == "seats":
        # The banned-tuple addition covers Seats only; the Switchboard has its own scanner above.
        assert seats_imports_meta_or_switchboard(w4b_tree / "scripts" / "engine")




# ------------------------------------------------------------------ W4-C ([ap:0OECIY] §8 P6): retired Boom authority cannot return

# The migrator and its CLI are the one place the retired JSON names survive: they read the legacy files in place.
W4C_MIGRATOR = ("scripts/engine/prog/boom_migrate.py", "scripts/oc_boom.py")
# Named unrelated stores that legitimately own a "run.json" of their own (never Boom run authority).
W4C_UNRELATED_RUN_JSON = frozenset({
    "scripts/oc_engine.py",             # the engine daily pass store: daily/DP-*/run.json
    "scripts/oc_optimizer.py",          # the optimizer once-over store: FO-*/run.json
    "scripts/engine/desk/migrate.py",   # the Desk run importer: desk/runs/DK-*/run.json
    "scripts/memory/claims.py",         # the memory claims store: claims/runs/CW-*/run.json
    "scripts/memory/claims_store.py",   # the same claims store after W6-Memory-Claims: claims/runs/CW-*/run.json
})


def w4c_production_python(repo: Path):
    """W4-C's production scope: the Python under ``scripts/`` and ``transcription-pane/``, tests and fixtures aside."""
    for top in ("scripts", "transcription-pane"):
        base = repo / top
        if not base.exists():
            continue
        for path in python_files(base):
            rel = path.relative_to(repo).as_posix()
            if _is_test(rel) or "fixtures" in path.parts:
                continue
            yield path, rel


def w4c_boom_retired_files(repo: Path) -> list[str]:
    """W4-C §8 P6: no production module reads or writes the retired Boom JSON authority ``entry.json``,
    ``run.json``, ``program.json`` or ``generation.json``. Only the migrator (``scripts/engine/prog/
    boom_migrate.py``) and its CLI may name them in place; a ``run.json`` may also belong to one of the named
    unrelated stores below, and a ``generation.json`` to the memory vectors index. Every other hit is a finding."""
    tokens = ("entry.json", "program.json", "run.json", "generation.json")
    prefixes = ("scripts/desk/", "scripts/backup/", "scripts/claims/", "scripts/daily/", "scripts/forklift/")
    words = ("desk/runs/", "DK-", "backup/", "claims/runs/", "daily/", "DP-", "FO-", "find-")
    found = []
    for path, rel in w4c_production_python(repo):
        if rel in W4C_MIGRATOR:
            continue

        def unrelated(token: str, scope: str, literal: bool) -> bool:
            if token == "run.json":
                return (rel.startswith(prefixes) or rel in W4C_UNRELATED_RUN_JSON
                        or any(word in scope for word in words))
            if token == "generation.json":
                return rel == "scripts/memory/vectors.py" or (literal and scope.endswith(".generation.json"))
            return False

        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            tree = None
        hits: dict[tuple[int, str], None] = {}
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for token in tokens:
                        if token in node.value and not unrelated(token, node.value, True):
                            hits[(node.lineno, token)] = None
        for number, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for token in tokens:
                if token in line and not unrelated(token, line, False):
                    hits[(number, token)] = None
        for number, token in sorted(hits):
            found.append(f"{rel}:{number} retired Boom JSON reference {token!r}")
    return sorted(found)


def w4c_prog_no_json_extract(repo: Path) -> list[str]:
    """W4-C §8 P6: ``scripts/engine/prog/`` keeps its hot predicates in columns, never in SQL ``json_extract``."""
    found = []
    folder = repo / "scripts" / "engine" / "prog"
    if not folder.exists():
        return found
    for path in python_files(folder):
        if path.name.startswith("test_"):
            continue
        rel = path.relative_to(repo).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "json_extract" in line.lower():
                found.append(f"{rel}:{number} forbidden SQL json_extract in engine/prog")
    return sorted(found)


def w4c_no_boom_cache_sweep(repo: Path) -> list[str]:
    """W4-C §8 P6: ``oc_view_cache.cache_sweep`` is retired — no definition, no import, no call outside the
    unrelated ``oc_telemetry.py`` sweep."""
    found = []
    for path, rel in w4c_production_python(repo):
        if rel == "scripts/oc_telemetry.py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        imports_module = any(isinstance(node, ast.Import)
                             and any(alias.name == "oc_view_cache" for alias in node.names)
                             for node in ast.walk(tree))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "oc_view_cache":
                if any(alias.name == "cache_sweep" for alias in node.names):
                    found.append(f"{rel}:{node.lineno} retired oc_view_cache.cache_sweep")
            if rel == "scripts/oc_view_cache.py" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name == "cache_sweep":
                    found.append(f"{rel}:{node.lineno} retired oc_view_cache.cache_sweep")
            if (isinstance(node, ast.Attribute) and node.attr == "cache_sweep"
                    and isinstance(node.value, ast.Name) and node.value.id == "oc_view_cache"):
                found.append(f"{rel}:{node.lineno} retired oc_view_cache.cache_sweep")
            if ((imports_module or rel == "scripts/oc_view_cache.py") and isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name) and node.func.id == "cache_sweep"):
                found.append(f"{rel}:{node.lineno} retired oc_view_cache.cache_sweep")
    return sorted(set(found))


def w4c_boom_bridge_no_ram_state(repo: Path) -> list[str]:
    """W4-C §8 P6: ``BoomBridge`` keeps no volatile RAM state — ``self.kept``, ``self.operations`` and the
    ``REUSE_SECONDS`` reuse window are deleted; SQLite is the one authority."""
    found = []
    path = repo / "transcription-pane" / "boom_bridge.py"
    if not path.exists():
        return found
    rel = path.relative_to(repo).as_posix()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self"
                and node.attr in ("kept", "operations")):
            found.append(f"{rel}:{node.lineno} retired BoomBridge RAM state self.{node.attr}")
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == "REUSE_SECONDS" for target in targets):
                found.append(f"{rel}:{node.lineno} retired BoomBridge RAM state REUSE_SECONDS")
    return sorted(set(found))


def w4c_socket_wait_no_run_json_or_lock(repo: Path) -> list[str]:
    """W4-C §8 P6: ``oc_socket_wait`` performs no retired ``run.json`` write and takes no ``cache.lock``; its live
    witness is ``prog_boom_waiters`` through ``Boom.register_waiter`` and ``Room.boom_run``."""
    found = []
    path = repo / "scripts" / "oc_socket_wait.py"
    if not path.exists():
        return found
    rel = path.relative_to(repo).as_posix()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "cache"
                and node.attr in ("save_run", "lock")):
            found.append(f"{rel}:{node.lineno} retired oc_socket_wait cache mutation cache.{node.attr}")
    return sorted(set(found))


def test_w4c_boom_static_guards_pass_on_repo():
    """W4-C §8 P6: every negative postcondition is silent on the repository as it is, and the module stays ``prog``."""
    assert OWNERS["prog"] == "prog"
    for scanner in (w4c_boom_retired_files, w4c_prog_no_json_extract, w4c_no_boom_cache_sweep,
                    w4c_boom_bridge_no_ram_state, w4c_socket_wait_no_run_json_or_lock):
        assert scanner(REPO) == [], scanner.__name__



# The W2-B candidate base (27e744d4) carries these REPO-wide known-red findings; the three guards below are pinned to
# that debt (no NEW finding may appear) so W2-C's join is provable without pretending the base was clean. Every entry
# is a path and rule, line numbers stripped: W2-C edits may move them, and P3 deleted engine/desk/migrate.py.
W2C_BASE_PIN_KNOWN_RED = {
    "store_file_openers": (
        'scripts/backup/catalog.py names engine.sqlite3',
        'scripts/backup/engine.py names engine.sqlite3',
        'scripts/backup/vault.py names engine.sqlite3',
        'scripts/oc_inbox_agent.py names engine.sqlite3',   # W2-C P4 prose only; runtime uses FILE_NAME
        "scripts/oc_strands.py opens SQLite where the engine's store lives",
        "scripts/seat_turn.py opens SQLite where the engine's store lives",
        'scripts/test_backup_catalog.py names engine.sqlite3',
        'scripts/test_backup_engine.py names engine.sqlite3',
        'scripts/test_backup_vault.py names engine.sqlite3',
        'scripts/test_oc_backup.py names engine.sqlite3',
        'scripts/test_s10_relocate.py names engine.sqlite3',
        "scripts/test_w1d_p3_p4_readers_parity.py opens SQLite where the engine's store lives",
        'scripts/test_w1f3_consumers_optimizer.py names engine.sqlite3',
        'scripts/test_w1f3_launch_preflight_stub.py names engine.sqlite3',
        "transcription-pane/server.py opens SQLite where the engine's store lives",
        'transcription-pane/tests/test_app_cpu_hotspots.py names engine.sqlite3',
        'transcription-pane/tests/test_w1f2_room_programs_drain.py names engine.sqlite3',
        # main's live W5-A marks / p0-3 listing delta (absent from the 27e744d4 base): test-side store fixtures only.
        "test_claude_working_store.py opens SQLite where the engine's store lives",
        "test_mem_app_notes.py opens SQLite where the engine's store lives",
        "test_oc_history.py opens SQLite where the engine's store lives",
        'test_oc_pins.py names engine.sqlite3',
        "test_oc_seal.py opens SQLite where the engine's store lives",
        "test_oc_seal_status.py opens SQLite where the engine's store lives",
        'test_p0_3_listing_revision_and_followers.py names engine.sqlite3',
        'test_w5a_mark_core.py names engine.sqlite3',
        'test_w5a_migrate_parity.py names engine.sqlite3',
        'transcription-pane/tests/_mark_store_fixture.py names engine.sqlite3',
        'transcription-pane/tests/test_mark_document.py names engine.sqlite3',
        'transcription-pane/tests/test_marks_legacy.py names engine.sqlite3',
        'transcription-pane/tests/test_marks_route.py names engine.sqlite3',
        'transcription-pane/tests/test_note_saves.py names engine.sqlite3',
        'transcription-pane/tests/test_round_reads.py names engine.sqlite3',
        'transcription-pane/tests/test_session_notes.py names engine.sqlite3',
        'transcription-pane/tests/test_view_roots.py names engine.sqlite3',
        # W7-Backup-Archive: the offline-boundary docstring names the stopped store; the four acceptance
        # fixtures write/seed their own tmp_path databases. No production caller opens the live store here.
        'scripts/nexus_adapter.py names engine.sqlite3',
        'scripts/test_w7_p2_room_host_health.py names engine.sqlite3',
        'scripts/test_w7_p3_backup_v2.py names engine.sqlite3',
        'scripts/test_w7_p4_census.py names engine.sqlite3',
        'scripts/test_w7_p5b_archiving_mail.py names engine.sqlite3',
    ),
    "meta_tables": (
        'engine/keeper.py names meta_sessions',
        'engine/keeper.py names meta_programs',   # W6-Alloc's indexed quiet-system reconcile in the keeper owner
        'engine/mark/migrate.py names meta_sessions',   # W5-A's legacy marks importer reads the index it migrates from
        'oc_steer.py names meta_records',
    ),
    "private_witnesses": (
        'proxy/stream_observation.py: reads a private process stat',
        'proxy/stream_observation.py: uses signal-zero liveness',
        'scripts/claude_headless/collection.py: reads a private process stat',
        'scripts/claude_headless/observations.py: reads a private process stat',
        'scripts/claude_headless/reader.py: reads a private process stat',
        'scripts/claude_headless/syncer.py: reads a private process stat',
        'scripts/claude_rig/callers.py: reads a private process stat',
        'scripts/claude_rig/run.py: reads a private process stat',
        'scripts/claude_rig/run.py: reads a private process stat',
        'scripts/claude_rig/run.py: reads a private process stat',
        'scripts/claude_version.py: uses signal-zero liveness',
        'scripts/engine/capture.py: reads a private process stat',
        'scripts/engine/capture.py: uses signal-zero liveness',
        'scripts/engine/desk/migrate.py: reads a private process stat',
        'scripts/engine/door.py: reads a private process stat',
        'scripts/engine/seats/batch.py: reads a private process stat',
        'scripts/engine/switchboard/death.py: reads a private process stat',
        'scripts/lifecycle_probes/claude_probe.py: reads a private process stat',
        'scripts/lifecycle_probes/claude_probe.py: reads a private process stat',
        'scripts/lifecycle_probes/neon_probe.py: reads a private process stat',
        'scripts/lifecycle_probes/opencode_probe.py: reads a private process stat',
        'scripts/oc_doorbell.py: reads a private process stat',
        'scripts/oc_export_relocate.py: reads a private process stat',
        'scripts/oc_export_relocate.py: reads a private process stat',
        'scripts/oc_relay.py: reads a private process stat',
        'scripts/oc_standing.py: reads a private process stat',
        'scripts/oc_tripwire.py: reads a private process stat',
        'scripts/oc_tripwire.py: uses signal-zero liveness',
        'scripts/oc_unbog.py: reads a private process stat',
        'scripts/oc_vitals.py: reads a private process stat',
        'scripts/oc_warm_handoff_check.py: uses signal-zero liveness',
        'scripts/opencode_server.py: uses signal-zero liveness',
        'transcription-pane/claude_accounts.py: reads a private process stat',
    ),
}


def _w2c_normalized_findings(findings):
    """A guard finding as path + rule, line number and a leading ``scripts/`` stripped, so the scan's root and edits
    may move it without a false new hit."""
    return sorted(item[len("scripts/"):] if item.startswith("scripts/") else item
                  for item in (re.sub(r":\d+ ", ": ", entry) for entry in findings))


def _w2c_stripped_findings(findings):
    """The planted-copy spelling of a finding (its paths carry a ``scripts/`` prefix); the pinned debt does not."""
    return {item[len("scripts/"):] if item.startswith("scripts/") else item
            for item in _w2c_normalized_findings(findings)}


def _w2c_assert_no_new_findings(findings, baseline, label):
    current = _w2c_normalized_findings(findings)
    extra = sorted(set(current) - set(_w2c_normalized_findings(baseline)))
    assert not extra, f"new {label} findings beyond the recorded base-pin debt: {extra}"


# ------------------------------------------------------------------ W2-C P5 ([ap:8VYPIQ] §6.7, §8 P5): post-W2-C seams

W2C_RETIRED_TABLES = ("desk_deliveries", "seats_deliveries", "sb_digest")
W2C_RETIRED_SQL_EXEMPT = ("engine/msg/cutover.py", "engine/store.py",
                          "engine/meta/typed_migrate.py")   # W6: its cutover closure gate reads the retired names
W2C_ENGINE_UNIT_PATTERNS = ("oc-engine", "oc-desk-sweep", "oc-mail-")
W2C_TRIPWIRE_UNITS = ("oc-engine", "oc-desk-sweep", "oc-mail-claude", "oc-mail-opencode", "oc-mail-antigravity")
W2C_RETIRED_FILE_TOKENS = (
    ("log.jsonl", ("oc_inbox_agent.py", "inbox")),
    ("state.json", ("oc_inbox_agent.py", "inbox")),
    ("ledger.json", ("strand",)), ("ledger.lock", ("strand",)),
    ("desk-wakes", (".sh", "mkdir")),
    ("asks", (".json",)), ("doorbells", (".json",)),
)


def _w2c_production_python(scripts: Path):
    """Every production Python file beneath ``scripts`` (tests, fixtures and caches are not production)."""
    for path in python_files(scripts):
        if path.name.startswith("test_") or path.name == "conftest.py":
            continue
        if any(part in ("tests", "fixtures", "__pycache__") for part in path.parts):
            continue
        yield path


def _w2c_docstrings(tree) -> set:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


def _w2c_owners(tree) -> dict[int, str]:
    """node id -> the innermost enclosing function's name (``<module>`` outside one)."""
    owners: dict[int, str] = {}
    stack = [(tree, "<module>")]
    while stack:
        node, owner = stack.pop()
        for child in ast.iter_child_nodes(node):
            child_owner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else owner
            owners[id(child)] = child_owner
            stack.append((child, child_owner))
    return owners


def _w2c_write_calls(tree):
    """Every call that writes: ``write_text``/``write_bytes``/``touch``/``mkdir``, ``json.dump``, or a write-mode open."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        if name in ("write_text", "write_bytes", "touch", "mkdir", "json.dump"):
            yield node
        elif name == "open" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                and isinstance(node.args[1].value, str) and any(f in node.args[1].value for f in ("w", "a", "x", "+")):
            yield node
        elif isinstance(fn, ast.Attribute) and fn.attr == "open":
            mode = next((keyword.value for keyword in node.keywords if keyword.arg == "mode"), None)
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str) \
                    and any(f in mode.value for f in ("w", "a", "x", "+")):
                yield node


# W6-Engine-Typed P1 restores the caller's read-only guard, and with it OnceCancelled: the store defines it and the
# Door's own module names it, while every other production module stays free of it.
W2C_ONCE_CANCELLED_HOMES = frozenset({"engine/store.py", "engine/door.py"})


def w2c_legacy_delivery_seam_findings(scripts: Path) -> list[str]:
    """Every executable trace of a W2-C retired delivery seam, and any ``Door.send`` outside ``actions.py:wake``."""
    findings: list[str] = []
    for path in _w2c_production_python(scripts):
        rel = path.relative_to(scripts).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owners = _w2c_owners(tree)
        for node in ast.walk(tree):
            if rel not in W2C_ONCE_CANCELLED_HOMES:
                if isinstance(node, ast.Name) and node.id == "OnceCancelled":
                    findings.append(f"{rel}:{node.lineno} OnceCancelled")
                if isinstance(node, ast.ClassDef) and node.name == "OnceCancelled":
                    findings.append(f"{rel}:{node.lineno} OnceCancelled definition")
                if isinstance(node, ast.ImportFrom) and any(a.name == "OnceCancelled" for a in node.names):
                    findings.append(f"{rel}:{node.lineno} OnceCancelled import")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                retired = (
                    rel == "engine/seats/__init__.py" and node.name in ("deliver", "prune_deliveries_step")
                    or rel == "engine/seats/address.py" and node.name in ("deliver", "elsewhere", "_record", "_outcome")
                    or rel == "engine/door.py" and node.name == "settle"   # W6-P1 restores _allowed for the guard
                    or rel == "engine/keeper.py" and node.name == "_prune_deliveries_step"
                )
                if retired:
                    findings.append(f"{rel}:{node.lineno} retired definition {node.name}")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                called = ast.unparse(node.func)
                if called == "Door.settle" or called.endswith(".door.settle"):
                    findings.append(f"{rel}:{node.lineno} retired call {called}")
                if node.func.attr == "send":
                    receiver = ast.unparse(node.func.value)
                    descriptor_ipc = (len(node.args) >= 2 and isinstance(node.args[1], ast.List)
                                      and any(isinstance(n, ast.Attribute) and n.attr == "fileno"
                                              for n in ast.walk(node.args[1])))
                    if (receiver == "door" or receiver.endswith(".door")) and not descriptor_ipc:
                        owner = owners.get(id(node), "<module>")
                        if not (rel == "engine/switchboard/actions.py" and owner == "wake"):
                            findings.append(f"{rel}:{node.lineno} Door.send outside actions.wake (in {owner})")
        if rel == "engine/desk/migrate.py":
            findings.append(f"{rel} obsolete historical importer")
    return findings


def w2c_retired_table_sql(scripts: Path) -> list[str]:
    """Every live production SQL string naming a W2-C retired table, outside the one-time cutover and DESK_SCHEMA[0]."""
    findings: list[str] = []
    for path in _w2c_production_python(scripts):
        rel = path.relative_to(scripts).as_posix()
        if rel in W2C_RETIRED_SQL_EXEMPT:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = _w2c_docstrings(tree)
        historical = None
        if rel == "engine/desk/schema.py":
            assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                              and any(isinstance(t, ast.Name) and t.id == "DESK_SCHEMA" for t in node.targets))
            first = assignment.value.elts[0]
            historical = (first.lineno, first.end_lineno)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or id(node) in prose:
                continue
            if historical and historical[0] <= node.lineno <= historical[1]:
                continue
            for table in W2C_RETIRED_TABLES:
                if node.value == table or re.search(
                        rf"\b(?:FROM|JOIN|INTO|UPDATE|TABLE(?:\s+IF\s+(?:NOT\s+)?EXISTS)?|ON)"
                        rf"\s+[\"`\[]?{re.escape(table)}\b", node.value, re.IGNORECASE):
                    findings.append(f"{rel}:{node.lineno} retired SQL table {table}")
    return findings


def w2c_retired_file_writes(scripts: Path) -> list[str]:
    """Every production write aimed at a retired W2-C file store (asks, doorbells, desk-wakes, ledger, inbox log)."""
    findings: list[str] = []
    for path in _w2c_production_python(scripts):
        rel = path.relative_to(scripts).as_posix()
        if rel == "engine/msg/cutover.py":
            continue   # its specified post-commit retire/rename acts
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in _w2c_write_calls(tree):
            text = ast.unparse(call)
            low = text.lower()
            inbox = "oc_inbox_agent.py" in rel or "inbox-agent" in low or "inbox_dir" in low
            retired = (
                ("log.jsonl" in low and inbox)
                or (inbox and "state.json" in low)
                or (inbox and re.search(r"\btmp\b", low) is not None)
                or ("ledger.json" in low and ("strand" in rel or "strand" in low))
                or ("ledger.lock" in low and ("strand" in rel or "strand" in low))
                or ("desk-wakes" in low and (".sh" in low or "mkdir" in low))
                or (("asks" in low or "ask_dir" in low) and ".json" in low)
                or ("doorbells" in low and ".json" in low)
            )
            if retired:
                findings.append(f"{rel}:{call.lineno} a write to retired file storage")
    return findings


def w2c_census_witness_findings(scripts: Path) -> list[str]:
    """The cutover census witness stays private to cutover.py: no export, no shared exemption, no fd/kill acts."""
    findings: list[str] = []
    cutover = scripts / "engine" / "msg" / "cutover.py"
    tree = ast.parse(cutover.read_text(encoding="utf-8"))
    source = cutover.read_text(encoding="utf-8")
    if "_ONE_TIME_W2_WITNESS_ONLY" not in source:
        findings.append("engine/msg/cutover.py no longer defines the one-time witness")
    exported = ""
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(getattr(target, "id", None) == "__all__" for target in targets):
                exported = ast.unparse(node.value)
    if "_ONE_TIME_W2_WITNESS_ONLY" in exported:
        findings.append("engine/msg/cutover.py exports _ONE_TIME_W2_WITNESS_ONLY")
    init = scripts / "engine" / "msg" / "__init__.py"
    if init.exists() and "_ONE_TIME_W2_WITNESS_ONLY" in init.read_text(encoding="utf-8"):
        findings.append("engine/msg/__init__.py exposes _ONE_TIME_W2_WITNESS_ONLY")
    census = scripts / "claude_headless" / "census.py"
    if census.exists():
        census_text = census.read_text(encoding="utf-8")
        if "_ONE_TIME_W2_WITNESS_ONLY" in census_text:
            findings.append("claude_headless/census.py names _ONE_TIME_W2_WITNESS_ONLY")
        if "engine.msg.cutover" in census_text:
            findings.append("claude_headless/census.py references engine.msg.cutover")
    executable = [node for node in ast.walk(tree)
                  if not (isinstance(node, ast.Constant) and id(node) in _w2c_docstrings(tree))]
    for node in executable:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(
                r"/proc/(?:\*|[^/]+)/fd(?:info)?(?:/|$)", node.value):
            findings.append(f"engine/msg/cutover.py:{node.lineno} reads /proc/*/fd")
        if isinstance(node, ast.Call) and ast.unparse(node.func) in (
                "os.kill", "os.killpg", "signal.raise_signal"):
            findings.append(f"engine/msg/cutover.py:{node.lineno} terminates a process")
    return findings


def w2c_engine_unit_names(unit_dir: Path) -> list[str]:
    """Every Engine unit template the installer must cover (oc-engine*, oc-desk-sweep*, oc-mail-*)."""
    return sorted(path.name for path in unit_dir.glob("*")
                  if path.is_file() and path.name.startswith(W2C_ENGINE_UNIT_PATTERNS))


def w2c_engine_unit_gaps(unit_names, units) -> list[str]:
    declared = set(units)
    return [name for name in unit_names if name not in declared]


def w2c_engine_install_gaps(commands, units) -> list[str]:
    """Every unit written and chmod-ed, sweep enabled, mail workers never started; exact sudo -l reads are not starts."""
    problems: list[str] = []
    lines = [" ".join(str(part) for part in command) for command in commands]
    for unit in units:
        if not any(line.startswith("sudo -n tee ") and line.endswith("/" + unit) for line in lines):
            problems.append(f"install does not write {unit}")
        if not any("chmod 0644" in line and line.endswith("/" + unit) for line in lines):
            problems.append(f"install does not chmod 0644 {unit}")
    if not any("systemctl enable --now oc-desk-sweep.timer" in line for line in lines):
        problems.append("install does not enable --now oc-desk-sweep.timer")
    for unit in ("oc-mail-claude.service", "oc-mail-opencode.service", "oc-mail-antigravity.service"):
        for line in lines:
            if line == f"sudo -n -l /usr/bin/systemctl start --no-block {unit}":
                continue
            if ("systemctl enable" in line or "systemctl start" in line) and line.endswith(unit):
                problems.append(f"install enables or starts {unit}")
    return problems


def w2c_tripwire_unit_gaps(timers, required) -> list[str]:
    have = set(timers or ())
    return [unit for unit in required if unit not in have]


def w2c_engine_tripwire_io(engine: Path) -> list[str]:
    """No production file under ``scripts/engine/`` imports oc_tripwire or reads /etc/oc-tripwire."""
    findings: list[str] = []
    for path in python_files(engine):
        rel = path.relative_to(engine).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = _w2c_docstrings(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "oc_tripwire" for a in node.names):
                findings.append(f"{rel}:{node.lineno} imports oc_tripwire")
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "oc_tripwire":
                findings.append(f"{rel}:{node.lineno} imports oc_tripwire")
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose \
                    and "/etc/oc-tripwire" in node.value:
                findings.append(f"{rel}:{node.lineno} reads /etc/oc-tripwire")
    return findings


def test_w2c_zero_legacy_delivery_seams_and_door_send_restricted(tmp_path):
    """P5.1 (W2-C): no retired seam survives, and Door.send is reachable only from the retained actions.wake act."""
    assert w2c_legacy_delivery_seam_findings(SCRIPTS) == []
    planted = tmp_path / "planted"
    (planted / "engine" / "desk").mkdir(parents=True)
    (planted / "engine" / "seats").mkdir(parents=True)
    (planted / "engine" / "switchboard").mkdir(parents=True)
    (planted / "engine" / "desk" / "migrate.py").write_text("def f():\n    return 1\n")
    (planted / "engine" / "seats" / "address.py").write_text(
        "def deliver(seats):\n    return OnceCancelled('x')\n")
    (planted / "engine" / "door.py").write_text(
        "def f(door):\n    return door.send('s', 'm', key='not-sb')\n")
    (planted / "engine" / "switchboard" / "actions.py").write_text(
        "def wake(door):\n    return door.send('s', 'm', key='sb:wake')\n")
    planted_findings = w2c_legacy_delivery_seam_findings(planted)
    assert any("migrate.py" in line for line in planted_findings)
    assert any("retired definition deliver" in line for line in planted_findings)
    assert any("OnceCancelled" in line for line in planted_findings)
    assert any("Door.send outside actions.wake" in line for line in planted_findings)
    assert not [line for line in planted_findings if "actions.py" in line]


def test_w2c_zero_retired_tables_and_file_writes(tmp_path):
    """P5.1 (W2-C): no live production SQL names a retired table, and no production write targets a retired file."""
    assert w2c_retired_table_sql(SCRIPTS) == []
    assert w2c_retired_file_writes(SCRIPTS) == []
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "bad_sql.py").write_text("def f(store):\n    return store.read('SELECT * FROM sb_digest')\n")
    (planted / "oc_inbox_agent.py").write_text(
        "from pathlib import Path\n"
        "def f(state):\n    (Path(state) / 'log.jsonl').write_text('x')\n")
    assert any("sb_digest" in line for line in w2c_retired_table_sql(planted))
    assert any("retired file storage" in line for line in w2c_retired_file_writes(planted))
    (planted / "oc_inbox_agent.py").write_text("def f(path):\n    return path.read_text()\n")
    assert w2c_retired_file_writes(planted) == []      # historical reads are not forbidden writes


def test_w2c_census_witness_strictly_isolated(tmp_path):
    """P5.1 (W2-C): the one-time witness stays private to cutover.py, with no fd reads and no process kills."""
    assert w2c_census_witness_findings(SCRIPTS) == []
    planted = tmp_path / "planted"
    (planted / "engine" / "msg").mkdir(parents=True)
    (planted / "claude_headless").mkdir(parents=True)
    (planted / "engine" / "msg" / "cutover.py").write_text(
        "import os\n"
        "from claude_headless import census\n"
        "_ONE_TIME_W2_WITNESS_ONLY = ('x',)\n"
        "__all__ = ('_ONE_TIME_W2_WITNESS_ONLY',)\n"
        "def f():\n    return open('/proc/1/fd/0'), os.kill(1, 9)\n")
    (planted / "claude_headless" / "census.py").write_text(
        "MODULE = 'engine.msg.cutover'\nWITNESS = '_ONE_TIME_W2_WITNESS_ONLY'\n")
    findings = w2c_census_witness_findings(planted)
    assert any("exports _ONE_TIME_W2_WITNESS_ONLY" in line for line in findings)
    assert any("reads /proc" in line for line in findings)
    assert any("terminates a process" in line for line in findings)
    assert any("census.py references engine.msg.cutover" in line for line in findings)


def test_w2c_engine_systemd_units_and_tripwire_coverage(tmp_path):
    """P5.1 (W2-C, Batch 6): every Engine unit is installed, sweep enabled, mail workers un-enabled, and no engine
    file reads the tripwire privately."""
    import oc_engine
    import oc_tripwire

    unit_names = w2c_engine_unit_names(SCRIPTS / "systemd")
    assert unit_names, "the systemd templates are missing"
    assert w2c_engine_unit_gaps(unit_names, oc_engine.UNITS) == []
    assert w2c_engine_install_gaps(oc_engine.install_commands(), oc_engine.UNITS) == []
    planted = oc_engine.install_commands() + [
        ["sudo", "-n", "systemctl", "start", "--no-block", "oc-mail-claude.service"]]
    assert w2c_engine_install_gaps(planted, oc_engine.UNITS) == ["install enables or starts oc-mail-claude.service"]
    assert w2c_tripwire_unit_gaps(oc_tripwire.DEFAULT_TIMERS["system"], W2C_TRIPWIRE_UNITS) == []
    assert w2c_engine_tripwire_io(ENGINE) == []

    # A planted extra unit is a gap; a planted private tripwire read is a finding.
    units_dir = tmp_path / "systemd"
    units_dir.mkdir()
    for name in unit_names:
        (units_dir / name).write_text("[Unit]\n")
    assert w2c_engine_unit_names(units_dir) == unit_names
    (units_dir / "oc-engine-rogue.service").write_text("[Unit]\n")
    assert w2c_engine_unit_gaps(w2c_engine_unit_names(units_dir), oc_engine.UNITS) == ["oc-engine-rogue.service"]
    assert w2c_tripwire_unit_gaps(("oc-engine",), W2C_TRIPWIRE_UNITS) == [
        "oc-desk-sweep", "oc-mail-claude", "oc-mail-opencode", "oc-mail-antigravity"]
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "desk").mkdir()
    (engine / "desk" / "sweep.py").write_text(
        "import oc_tripwire\nPATH = '/etc/oc-tripwire/state.json'\n")
    assert len(w2c_engine_tripwire_io(engine)) == 2


# ------------------------------------------------------------------ W4-E: constant SQL and retired backdoors


def trace_sql_count(room, fn):
    """W4-E §6.5: run ``fn`` with SQLite's trace callback on the Room's one read-only connection.

    ``Room`` reads through the store it was built over (``Store.reader()`` → ``room.store.db``), so the callback
    sees every statement the call issues, including statements inside a ``read_snapshot``. The callback is cleared
    in ``finally`` so a later assertion never inherits it. → ``(fn's result, the statements in order)``.
    """
    statements: list[str] = []
    connection = room.store.db
    connection.set_trace_callback(statements.append)
    try:
        return fn(), statements
    finally:
        connection.set_trace_callback(None)


def test_w4e_bulk_room_listings_are_o1_sql(tmp_path, monkeypatch):
    """W4-E §6.5 / Inv. 5: every bulk ``Room.*`` listing is a constant number of SQL statements per page.

    Two real ext4 worlds (``W4EWorld``: 5 vs 100 programs, two sessions each, pruned tenure ids and close rows) are
    materialized by ``Meta.step`` and every one of the seven bulk listings is traced. ``N=100`` must add zero
    statements, keep at most two constant ``sqlite_master`` probes, and stay strictly read-only. The unmaterialized
    ``Room.programs`` fallback is traced too, and a planted per-row read in ``Room.sessions`` must break the same
    assertion — so the guard cannot pass by accident.
    """
    from engine.meta import index
    from engine.room import Room
    from test_engine_program_summaries import assert_read_only
    from test_w4e_sql_trace_and_static_guards import _assert_constant, _bulk_world, _queries

    small = _bulk_world(tmp_path / "small", monkeypatch, 5)
    large = _bulk_world(tmp_path / "large", monkeypatch, 100)
    try:
        calls_small, calls_large = _queries(small), _queries(large)
        assert set(calls_small) == set(calls_large)
        for label in calls_small:
            _, sql_small = trace_sql_count(small.room, calls_small[label])
            _, sql_large = trace_sql_count(large.room, calls_large[label])
            assert_read_only(sql_small)
            assert_read_only(sql_large)
            _assert_constant(sql_small, sql_large, label)
        # The unmaterialized fallback is a bulk listing too: no summaries, no cursor. Since W6-Engine-Typed's
        # meta.index Step 11 the materialization cursor is the ONE typed singleton's summaries_* columns, not the
        # packed meta_cursors row a pre-Step-11 store carried, so the fixture clears both and the listing really
        # takes the fallback on both worlds (it is a constant number of statements either way; only the branch
        # differed while the typed cursor survived the old delete).
        for world in (small, large):
            with world.store.write("meta") as tx:
                tx.execute("DELETE FROM meta_program_summaries")
                tx.execute("DELETE FROM meta_cursors WHERE feed=?", (index.PROGRAM_SUMMARIES_CURSOR,))
                if world.store.table_exists("meta_index_meta"):
                    tx.execute("UPDATE meta_index_meta SET summaries_event_id=0, summaries_schema_version=0, "
                               "summaries_coverage_fingerprint=NULL WHERE id=1")
        _, sql_small = trace_sql_count(small.room, calls_small["programs"])
        _, sql_large = trace_sql_count(large.room, calls_large["programs"])
        assert_read_only(sql_small)
        assert_read_only(sql_large)
        _assert_constant(sql_small, sql_large, "unmaterialized programs")
        # A planted per-row query must create an actual SQL slope on these same worlds.
        original = Room.sessions

        def per_row_sessions(self, **kwargs):
            answer = original(self, **kwargs)
            for row in answer.get("items") or ():
                self.store.read("SELECT id FROM meta_sessions WHERE id=?", (row["id"],))
            return answer

        with monkeypatch.context() as patch:
            patch.setattr(Room, "sessions", per_row_sessions)
            _, planted_small = trace_sql_count(small.room, calls_small["sessions"])
            _, planted_large = trace_sql_count(large.room, calls_large["sessions"])
        with pytest.raises(AssertionError):
            _assert_constant(planted_small, planted_large, "planted per-row sessions")
    finally:
        small.close()
        large.close()


W4E_RETIRED_SYMBOLS = ("_EnginePauseCache", "_engine_pause_cache", "_seals_ledger_stamp", "change_witness",
                       "listing_revision", "LISTING_PROGRAMS", "LISTING_SESSIONS", "LISTING_FEEDS")
# W6-Engine-Typed P2/P7 moved the listings' revision witnesses onto the typed singleton ``meta_index_meta``: the two
# names live in that index's own module, and in the one-time migrator that bumps both after its commit, nowhere else.
W4E_LISTING_WITNESS_HOMES = {
    "scripts/engine/meta/index.py": frozenset({"LISTING_PROGRAMS", "LISTING_SESSIONS"}),
    "scripts/engine/meta/typed_migrate.py": frozenset({"LISTING_PROGRAMS", "LISTING_SESSIONS"}),
}
W4E_DATA_VERSION_HOME = "transcription-pane/pane_tokens.py"
W4E_DRAIN_ALLOWED = frozenset({"transcription-pane/app_room_hub.py"})


def _w4e_production_files(repo: Path, roots=("scripts", "transcription-pane")):
    """Every non-test, non-fixture ``.py`` file under the named repository roots."""
    for root in roots:
        for path in python_files(repo / root):
            rel = path.relative_to(repo).as_posix()
            if _is_test(rel) or "fixtures" in path.parts:
                continue
            yield path


def _w4e_dotted(node):
    """``engine.meta.index.session`` for the outer attribute node, else ``None``."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _w4e_parents(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    return parents


def _w4e_enclosing(node, parents):
    """The nearest ``(class, function)`` around a node; both ``None`` at module level."""
    klass = function = None
    current = parents.get(id(node))
    while current is not None:
        if function is None and isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = current.name
        elif klass is None and isinstance(current, ast.ClassDef):
            klass = current.name
        current = parents.get(id(current))
    return klass, function


def app_direct_meta_index_imports(repo: Path) -> list[str]:
    """W4E-1: no non-test App file imports ``engine.meta.index`` or names the chain."""
    found = []
    for path in _w4e_production_files(repo, ("transcription-pane",)):
        rel = path.relative_to(repo).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = _w4e_parents(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "engine.meta.index" or alias.name.startswith("engine.meta.index."):
                        found.append(f"{rel}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module == "engine.meta":
                    for alias in node.names:
                        if alias.name == "index":
                            found.append(f"{rel}:{node.lineno} imports index from engine.meta")
                elif node.module and (node.module == "engine.meta.index"
                                      or node.module.startswith("engine.meta.index.")):
                    found.append(f"{rel}:{node.lineno} imports from {node.module}")
            elif isinstance(node, ast.Attribute):
                dotted = _w4e_dotted(node)
                if not dotted or not (dotted == "engine.meta.index"
                                      or dotted.startswith("engine.meta.index.")):
                    continue
                up = parents.get(id(node))
                if isinstance(up, ast.Attribute) and up.value is node:
                    continue   # the prefix of a longer chain: one finding, not two
                found.append(f"{rel}:{node.lineno} names {dotted}")
    return sorted(found)


def retired_w4e_symbols(repo: Path) -> list[str]:
    """W4E-2: the retired P0 #3 / W4-B names never return to production code."""
    found = set()
    retired = set(W4E_RETIRED_SYMBOLS)
    for path in _w4e_production_files(repo):
        rel = path.relative_to(repo).as_posix()
        retired = set(W4E_RETIRED_SYMBOLS) - W4E_LISTING_WITNESS_HOMES.get(rel, frozenset())
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in retired:
                found.add(f"{rel}:{node.lineno} defines {node.name}")
            elif isinstance(node, ast.Name) and node.id in retired:
                found.add(f"{rel}:{node.lineno} names {node.id}")
            elif isinstance(node, ast.Attribute) and node.attr in retired:
                found.add(f"{rel}:{node.lineno} names {node.attr}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[-1] in retired or alias.asname in retired:
                        found.add(f"{rel}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in retired or alias.asname in retired:
                        found.add(f"{rel}:{node.lineno} imports {alias.name}")
    return sorted(found)


def app_engine_pragma_data_version(repo: Path) -> list[str]:
    """W4E-3: ``data_version`` belongs to ``pane_tokens.py``'s own ``usage.sqlite``, never the engine store."""
    found = []
    for path in _w4e_production_files(repo, ("transcription-pane",)):
        rel = path.relative_to(repo).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = _w4e_parents(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and "data_version" in node.value.lower()):
                continue
            if rel != W4E_DATA_VERSION_HOME:
                found.append(f"{rel}:{node.lineno} names data_version")
                continue
            unit = node
            while not isinstance(unit, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
                unit = parents[id(unit)]
            text = ast.unparse(unit)
            if "room.store" in text or STORE_FILE in text:
                found.append(f"{rel}:{node.lineno} runs data_version against the engine store")
    return sorted(found)


def app_drain_calls_outside_followers(repo: Path) -> list[str]:
    """W5-B.1: only AppRoomHub (and pane_room's definitions) may drain engine lists."""
    found = []
    drains = {"drain_sessions", "drain_programs", "drain_turns"}
    for path in _w4e_production_files(repo, ("transcription-pane",)):
        rel = path.relative_to(repo).as_posix()
        if rel == "transcription-pane/pane_room.py" or rel in W4E_DRAIN_ALLOWED:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = _w4e_parents(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.attr if isinstance(func, ast.Attribute)
                    else func.id if isinstance(func, ast.Name) else None)
            if name not in drains:
                continue
            klass, function = _w4e_enclosing(node, parents)
            found.append(f"{rel}:{node.lineno} drains in {klass or '-'}.{function or '-'}")
    return sorted(found)


def test_w4e1_app_direct_meta_index_imports_live_and_planted(tmp_path):
    """W4E-1: the App never reaches through ``engine.meta.index``; each import or chain is caught."""
    assert app_direct_meta_index_imports(REPO) == []
    cases = [
        ("transcription-pane/server.py", "from engine.meta import index as meta_index\n"),
        ("transcription-pane/pane_program_cards.py", "import engine.meta.index as index\n"),
        ("transcription-pane/server.py", "import engine\nengine.meta.index.session(store, sid)\n"),
    ]
    for number, (relative, source) in enumerate(cases):
        root = tmp_path / "w4e1" / str(number)
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        found = app_direct_meta_index_imports(root)
        assert found and any(Path(relative).name in item for item in found), (relative, found)


def test_w4e2_retired_w4e_symbols_live_and_planted(tmp_path):
    """W4E-2: every retired name is deleted from production code, and each spelling is caught."""
    assert retired_w4e_symbols(REPO) == []
    cases = [
        ("transcription-pane/pane_program_cards.py", "class _EnginePauseCache:\n    pass\n"),
        ("transcription-pane/pane_program_cards.py", "_engine_pause_cache = object()\n"),
        ("transcription-pane/pane_program_cards.py", "def _seals_ledger_stamp():\n    return None\n"),
        ("transcription-pane/claude_live.py", "pane_room.listing_revision(room)\n"),
        ("scripts/engine/room.py", "class Room:\n    def listing_revision(self):\n        return 0\n"),
        ("scripts/engine/room.py",
         "LISTING_PROGRAMS = 'listing.programs'\nLISTING_SESSIONS = 'listing.sessions'\n"),
        ("scripts/engine/prog/store.py", "class ProgRecords:\n    def change_witness(self):\n        return ()\n"),
        ("transcription-pane/pane_program_cards.py", "ProgRecords.change_witness(store)\n"),
    ]
    for number, (relative, source) in enumerate(cases):
        root = tmp_path / "w4e2" / str(number)
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        found = retired_w4e_symbols(root)
        assert found and any(Path(relative).name in item for item in found), (relative, found)


def test_w4e3_app_engine_pragma_data_version_live_and_planted(tmp_path):
    """W4E-3: the App's only ``data_version`` reader is ``pane_tokens.py`` on its own ``usage.sqlite``."""
    assert app_engine_pragma_data_version(REPO) == []
    violations = [
        ("transcription-pane/pane_program_cards.py", "room.store.read('PRAGMA data_version')\n"),
        ("transcription-pane/server.py", "sql = 'pragma DATA_VERSION'\n"),
        ("transcription-pane/pane_tokens.py", "room.store.read('PRAGMA data_version')\n"),
        ("transcription-pane/pane_tokens.py", f"database = {STORE_FILE!r}\nsql = 'PRAGMA data_version'\n"),
    ]
    for number, (relative, source) in enumerate(violations):
        root = tmp_path / "w4e3" / str(number)
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        found = app_engine_pragma_data_version(root)
        assert found and any(Path(relative).name in item for item in found), (relative, found)
    allowed = tmp_path / "w4e3" / "allowed"
    path = allowed / "transcription-pane/pane_tokens.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("database = 'usage.sqlite'\ndef unchanged(conn):\n"
                    "    return conn.execute('PRAGMA data_version')\n", encoding="utf-8")
    assert app_engine_pragma_data_version(allowed) == []


def test_w4e4_app_drain_calls_outside_followers_live_and_planted(tmp_path):
    """W5-B.1 keeps every inventory drain at the single Hub boundary."""
    assert app_drain_calls_outside_followers(REPO) == []
    violations = [
        ("transcription-pane/view_writer.py", "pane_room.drain_sessions(room)\n"),
        ("transcription-pane/server.py", "pane_room.drain_programs(room)\n"),
        ("transcription-pane/opencode_programs.py",
         "class OpenCodePrograms:\n    def programs(self):\n        return pane_room.drain_sessions(room)\n"),
        ("transcription-pane/opencode_programs.py",
         "class OpenCodePrograms:\n    def activity(self):\n        return pane_room.drain_programs(room)\n"),
        ("transcription-pane/pane_program_cards.py",
         "def request_cards():\n    return pane_room.drain_programs(room)\n"),
        ("transcription-pane/claude_live.py",
         "def request_sessions():\n    return pane_room.drain_sessions(room)\n"),
    ]
    for number, (relative, source) in enumerate(violations):
        root = tmp_path / "w4e4" / str(number)
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        found = app_drain_calls_outside_followers(root)
        assert found and any(Path(relative).name in item for item in found), (relative, found)
    allowed = tmp_path / "w4e4" / "allowed"
    files = {
        "transcription-pane/pane_tokens.py":
            "database = 'usage.sqlite'\ndef unchanged(conn):\n    return conn.execute('PRAGMA data_version')\n",
        "transcription-pane/pane_room.py":
            "def drain_sessions(room):\n    return room.sessions()\n"
            "def drain_programs(room):\n    return room.programs()\n",
        "transcription-pane/app_room_hub.py":
            "class AppRoomHub:\n    def _cold(self):\n"
            "        return pane_room.drain_sessions(room), pane_room.drain_programs(room), pane_room.drain_turns(room, sid)\n",
    }
    for relative, source in files.items():
        path = allowed / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    assert app_drain_calls_outside_followers(allowed) == []

# --- W5-B.1 C23 guards ---

def w5b1_app_reader_violations(repo: Path) -> list[str]:
    """One App engine read owner, including aliased imports and indirect script readers."""
    found = []
    for path in _w4e_production_files(repo, ("transcription-pane",)):
        rel = path.relative_to(repo).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    aliases[alias.asname or alias.name] = alias.name

        def qualified(node):
            name = _w4e_dotted(node)
            if isinstance(node, ast.Name):
                name = node.id
            if not name:
                return ""
            first, *rest = name.split(".")
            return ".".join([aliases.get(first, first), *rest])

        hub = path.name == "app_room_hub.py"
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = qualified(node.func)
            pieces = name.split(".")
            owner = pieces[-2] if len(pieces) > 1 else ""
            method = pieces[-1]
            reason = None
            if not hub and (
                (owner in {"Store", "MarkStore"} and method == "reader")
                or (owner == "Room" and method == "open")
                or name.endswith("pane_room.open_room")
            ):
                reason = "direct engine reader"
            if method == "open_marks" and any(
                k.arg == "read_only" and isinstance(k.value, ast.Constant) and k.value.value is True
                for k in node.keywords
            ):
                reason = "read-only marks bypass"
            if name.endswith(("oc_meta.open_meta", "oc_meta.places", "oc_seal_ledger.latest", "oc_seal_ledger.read")):
                reason = "external engine read helper"
            if name == "program_cards.pauses" and not any(
                k.arg in {"snapshot", "hub", "room_evidence"} for k in node.keywords
            ):
                reason = "pause helper without Hub evidence"
            if not hub and owner in {"ProgramCards", "cards", "_program_cards", "program_cards"} and method in {"load", "all"}:
                reason = "ProgramCards engine read"
            if owner in {"ProgramCards", "cards", "_program_cards"} and method == "sync" and not any(
                k.arg == "room_evidence" for k in node.keywords
            ):
                reason = "card healing without Hub evidence"
            if owner in {"SessionPins", "pins", "_pins", "session_pins"} and method in {
                "all", "snapshot", "get", "standing", "retained"
            }:
                reason = "SessionPins engine read"
            if name.endswith(("seat_turn.card", "seat_turn.changes")) and not any(
                k.arg == "room_evidence" for k in node.keywords
            ):
                reason = "seat-turn read without Hub evidence"
            if reason:
                found.append(f"{rel}:{node.lineno} {reason}: {name}")
    return sorted(found)


def w5b1_retired_paths(repo: Path) -> list[str]:
    """Deleted caches, generic engine proxies and silent fallback paths cannot return."""
    found = []
    per_file = {
        "claude_launch.py": {"_cache_rows"},
        "universe.py": {"_membership_cache"},
        "claude_live.py": {"_ledger_cache"},
        "opencode_programs.py": {"_programs_cache", "_ledger_cache", "_activity_recent_live",
                                 "_first_read_legacy", "_overlay_activity_unknown"},
        "pane_room.py": {"_SerializedProxy", "serialize_sqlite"},
        "app_room_hub.py": {"on_demand_read"},
    }
    for path in _w4e_production_files(repo, ("transcription-pane",)):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        retired = per_file.get(path.name, set())
        for node in ast.walk(tree):
            name = (node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name)
                    else node.name if isinstance(node, (ast.ClassDef, ast.FunctionDef)) else None)
            if name in retired:
                found.append(f"{path.relative_to(repo)}:{node.lineno} retired {name}")
        if path.name == "claude_launch.py":
            for fn in ast.walk(tree):
                if not isinstance(fn, ast.FunctionDef) or fn.name != "next_session_number":
                    continue
                for node in ast.walk(fn):
                    if (isinstance(node, ast.ExceptHandler) and isinstance(node.type, ast.Name)
                            and node.type.id == "Exception" and all(isinstance(b, ast.Pass) for b in node.body)):
                        found.append(f"{path.relative_to(repo)}:{node.lineno} silent launch-number fallback")
    meta = repo / "scripts/oc_meta.py"
    if meta.exists():
        for fn in ast.walk(ast.parse(meta.read_text(encoding="utf-8"))):
            if isinstance(fn, ast.FunctionDef) and fn.name == "open_meta":
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call) and (_w4e_dotted(node.func) or "").endswith("Store.memory"):
                        found.append(f"scripts/oc_meta.py:{node.lineno} silent memory fallback")
    return sorted(set(found))


def test_w5b1_single_app_reader_live():
    assert w5b1_app_reader_violations(REPO) == []


def test_w5b1_deleted_paths_live():
    assert w5b1_retired_paths(REPO) == []


@pytest.mark.parametrize("source", [
    "Store.reader(path)",
    "from engine.store import Store as S\nS.reader(path)",
    "Room.open(path)",
    "pane_room.open_room()",
    "from pane_room import open_room as read\nread()",
    "MarkStore.reader()",
    "open_marks(read_only=True)",
    "oc_meta.open_meta()",
    "oc_meta.places(ids)",
    "oc_seal_ledger.latest()",
    "oc_seal_ledger.read()",
    "program_cards.pauses()",
    "cards.load(core)",
    "cards.all()",
    "cards.sync(wf, root)",
    "pins.all()",
    "pins.get(key)",
    "pins.snapshot()",
    "pins.standing()",
    "pins.retained(cores)",
    "seat_turn.card(sid)",
    "seat_turn.changes(ids)",
])
@pytest.mark.parametrize("filename", ["server.py", "boom_bridge.py"])
def test_w5b1_reader_guard_bites_planted_paths(tmp_path, source, filename):
    path = tmp_path / "transcription-pane" / filename
    path.parent.mkdir()
    path.write_text(source + "\n", encoding="utf-8")
    assert w5b1_app_reader_violations(tmp_path)


def test_w5b1_guard_keeps_writers_separate_stores_and_test_doubles(tmp_path):
    pane = tmp_path / "transcription-pane"
    pane.mkdir()
    (pane / "app_room_hub.py").write_text("Store.reader(path)\n", encoding="utf-8")
    (pane / "mark_document.py").write_text("Store.open(path)\nopen_marks()\n", encoding="utf-8")
    (pane / "pane_tokens.py").write_text("sqlite3.connect('usage.sqlite', factory=SerializedConnection)\n", encoding="utf-8")
    (pane / "tests").mkdir()
    (pane / "tests/test_fixture.py").write_text("Store.reader(path)\npins.all()\n", encoding="utf-8")
    assert w5b1_app_reader_violations(tmp_path) == []
    assert w5b1_retired_paths(tmp_path) == []


# ------------------------------------------------------------------ W4-D ([ap:LLW6KF] §8 P7): bookkeeping boundaries
#
# Six negative postconditions of the Conductor-bookkeeping cutover, each a scanner over live source and a planted
# violation that must bite. Two seams are deliberately exempt and named below: the pre-cutover/bare-double capture
# roots (`_record_projection`, `_handoff_log_and_tidy_legacy`) and Meta's record-kind regex table (`meta/kinds.py`).

W4D_STARTUP_FILES = ("scripts/conductor_bookkeeping.py", "scripts/conductor_loads.py", "scripts/oc_launch.py")
W4D_LEGACY_CAPTURE_SEAMS = frozenset({"_record_projection", "_handoff_log_and_tidy_legacy"})
W4D_CONDUCTOR_TITLES = ("Conductor log", "Conductor Report", "Conductor run")
W4D_ROOT_PARENT_FORMS = ('plan["program"]', "plan['program']", 'plan.get("page")', "plan.get('page')",
                         'plan["state"]["handle"]', "plan['state']['handle']")
W4D_RECEIPT_DUMPS = ("## Submitted input", "## Submitted classifications")
W4D_BATON_COLUMNS = ("active_scopes_json", "handoff_unhandled_returns_json", "last_operation_key")
W4D_AUTHORITY_CALLS = ("_record", "decode_record", "state_record")
W4D_DISK_CALLS = frozenset({"flock", "rmtree", "unlink", "rmdir"})
W4D_RETENTION_METHODS = (
    ("scripts/engine/keeper.py", "Keeper", ("_prune_bookkeeping_items_step", "_prune_bookkeeping_journals_step")),
    ("scripts/engine/prog/bookkeeping.py", "Bookkeeping", ("prune_items_step", "prune_journals_step")),
)
W4D_HANDOFF_VERBOSE = ("unresolved rows:", "unreviewed arrivals:", "carried:")


def _w4d_parents(tree):
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _w4d_enclosing_function(node, parents) -> str:
    """The name of the innermost function holding ``node`` (``<module>`` at module level)."""
    current = node
    while current in parents:
        current = parents[current]
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return current.name
    return "<module>"


def _w4d_unparse(node) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # noqa: BLE001 — an unfamiliar expression is compared as written
        return ""


def _w4d_scry_scope(node) -> tuple[ast.AST | None, int | None]:
    """The ``root_handle`` expression and literal ``depth`` of one ``node.scry`` call (None when not a scry)."""
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "call":
        args = node.args
        if not (len(args) >= 3 and all(isinstance(part, ast.Constant) for part in args[:2])
                and args[0].value == "node" and args[1].value == "scry"):
            return None, None
        spec = args[2]
    elif isinstance(func, ast.Attribute) and func.attr == "scry" and node.args:
        spec = node.args[0]
    else:
        return None, None
    if not isinstance(spec, ast.Dict):
        return None, None
    values = {key.value: value for key, value in zip(spec.keys, spec.values)
              if isinstance(key, ast.Constant) and isinstance(key.value, str)}
    depth = values.get("depth")
    return values.get("root_handle"), (depth.value if isinstance(depth, ast.Constant)
                                       and isinstance(depth.value, int) else None)


def w4d_uncapped_program_scry(repo: Path) -> list[str]:
    """W4-D §14.1(1): no ``BookkeepingRuntime.inventory`` and no uncapped ``node.scry`` rooted at the program."""
    found = []
    for relative in W4D_STARTUP_FILES:
        path = repo / relative
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "BookkeepingRuntime":
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "inventory":
                        found.append(f"{relative}:{item.lineno} uncapped BookkeepingRuntime.inventory survives")
            if isinstance(node, ast.Call):
                root, depth = _w4d_scry_scope(node)
                if isinstance(root, ast.Name) and root.id == "program" and depth != 1:
                    found.append(f"{relative}:{node.lineno} uncapped node.scry rooted at the program")
    return sorted(found)


def w4d_root_parent_conductor_captures(repo: Path) -> list[str]:
    """W4-D §14.1(2): no Conductor log/Report/run capture is parented at the program root, the page or the state."""
    path = repo / "scripts" / "conductor_bookkeeping.py"
    if not path.exists():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    parents = _w4d_parents(tree)
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "capture_artifact"):
            continue
        keywords = {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg}
        parent, title = keywords.get("parent"), keywords.get("title")
        if parent is None or title is None:
            continue
        if _w4d_unparse(parent) not in W4D_ROOT_PARENT_FORMS:
            continue
        words = [part.value for part in ast.walk(title)
                 if isinstance(part, ast.Constant) and isinstance(part.value, str)]
        if not any(phrase in text for phrase in W4D_CONDUCTOR_TITLES for text in words):
            continue
        owner = _w4d_enclosing_function(node, parents)
        if owner in W4D_LEGACY_CAPTURE_SEAMS:
            continue
        found.append(f"scripts/conductor_bookkeeping.py:{node.lineno} root-parented Conductor capture in {owner}")
    return sorted(found)


def w4d_raw_submitted_receipt_dumps(repo: Path) -> list[str]:
    """W4-D §14.1(3): the receipt never carries the raw submitted input or classification dumps."""
    path = repo / "scripts" / "conductor_bookkeeping.py"
    if not path.exists():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for dump in W4D_RECEIPT_DUMPS:
                if dump in node.value:
                    found.append(f"scripts/conductor_bookkeeping.py:{node.lineno} raw receipt dump {dump!r}")
    return sorted(found)


def w4d_prog_bookkeeping_sql_and_meta_authority(repo: Path) -> list[str]:
    """W4-D §14.1(4): ``OWNERS['prog'] == 'prog'``, zero SQL ``json_extract`` in ``prog/bookkeeping*``, and no
    ConductorState YAML authority read in ``scripts/engine/meta/`` (``meta/kinds.py`` keeps the title regex)."""
    found = []
    if OWNERS.get("prog") != "prog":
        found.append(f"OWNERS['prog'] is {OWNERS.get('prog')!r}, not 'prog'")
    prog = repo / "scripts" / "engine" / "prog"
    for path in sorted(prog.glob("bookkeeping*.py")):
        relative = path.relative_to(repo).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "json_extract" in line.lower():
                found.append(f"{relative}:{number} forbidden SQL json_extract")
    meta = repo / "scripts" / "engine" / "meta"
    if meta.is_dir():
        for path in sorted(meta.glob("*.py")):
            if path.name == "kinds.py":
                continue
            relative = path.relative_to(repo).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
                    if name not in W4D_AUTHORITY_CALLS:
                        continue
                    values = [part.value for part in node.args
                              if isinstance(part, ast.Constant) and isinstance(part.value, str)]
                    values.extend(keyword.value.value for keyword in node.keywords
                                  if isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str))
                    if "conductor_state" in values:
                        found.append(f"{relative}:{node.lineno} ConductorState YAML authority read via {name}")
                if isinstance(node, ast.Attribute) and node.attr == "state_record":
                    found.append(f"{relative}:{node.lineno} state_record authority reader in Meta")
    return sorted(found)


def w4d_keeper_disk_io_in_bookkeeping_retention(repo: Path) -> list[str]:
    """W4-D §14.1(6): the keeper's and Bookkeeping's retention steps take no ``flock``/``rmtree``/``unlink``/``rmdir``."""
    found = []
    for relative, class_name, methods in W4D_RETENTION_METHODS:
        path = repo / relative
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.ClassDef) and node.name == class_name):
                continue
            for item in node.body:
                if not (isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name in methods):
                    continue
                for inner in ast.walk(item):
                    if not isinstance(inner, ast.Call):
                        continue
                    func = inner.func
                    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
                    if name in W4D_DISK_CALLS:
                        found.append(f"{relative}:{inner.lineno} {class_name}.{item.name} calls {name}")
    return sorted(found)


def w4d_handoff_facts_pointer_only(repo: Path) -> list[str]:
    """W4-D §14.1(5): ``render_handoff_facts`` stays pointer-only and ``prog_conductor_state`` keeps no duplicate
    baton columns (``active_scopes_json``, ``handoff_unhandled_returns_json``, ``last_operation_key``)."""
    found = []
    facts = repo / "scripts" / "conductor_handoff_facts.py"
    if facts.exists():
        tree = ast.parse(facts.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name == "render_handoff_facts"):
                continue
            docstring = ast.get_docstring(node, clean=False)
            for inner in ast.walk(node):
                if not (isinstance(inner, ast.Constant) and isinstance(inner.value, str)):
                    continue
                if docstring is not None and inner.value == docstring:
                    continue
                for word in W4D_HANDOFF_VERBOSE:
                    if word in inner.value:
                        found.append(f"scripts/conductor_handoff_facts.py:{inner.lineno} verbose {word!r} "
                                     "in render_handoff_facts")
    bookkeeping = repo / "scripts" / "engine" / "prog" / "bookkeeping.py"
    if bookkeeping.exists():
        tree = ast.parse(bookkeeping.read_text(encoding="utf-8", errors="replace"))
        for node in _strings_without_docstrings(tree):
            for column in W4D_BATON_COLUMNS:
                if column in node.value:
                    found.append(f"scripts/engine/prog/bookkeeping.py:{node.lineno} duplicate baton column {column}")
    return sorted(found)


def test_w4d_no_uncapped_program_scry_in_bookkeeping_or_startup(tmp_path):
    """P7.2 / W4-D §14.1(1): the joined tree is clean and a planted uncapped program scry bites."""
    hits = w4d_uncapped_program_scry(REPO)
    assert hits == [], f"AssertionError: {hits}"
    sample = tmp_path / "sample"
    (sample / "scripts").mkdir(parents=True)
    (sample / "scripts" / "conductor_bookkeeping.py").write_text(
        "async def w4d_planted(runtime, program):\n"
        "    return await runtime.wf.call('node', 'scry', {'root_handle': program, 'size_limit': 0})\n",
        encoding="utf-8")
    found = w4d_uncapped_program_scry(sample)
    assert found and found[0].startswith("scripts/conductor_bookkeeping.py:"), found
    assert "uncapped node.scry" in found[0]


def test_w4d_no_root_parent_conductor_log_or_report_capture(tmp_path):
    """P7.2 / W4-D §14.1(2): the joined tree is clean and a planted root-parented capture bites."""
    hits = w4d_root_parent_conductor_captures(REPO)
    assert hits == [], f"AssertionError: {hits}"
    sample = tmp_path / "sample"
    (sample / "scripts").mkdir(parents=True)
    (sample / "scripts" / "conductor_bookkeeping.py").write_text(
        "async def w4d_planted(journal, plan, runtime):\n"
        "    return await capture_artifact(journal, 'planted log', runtime=runtime, parent=plan['program'], "
        "title='Conductor log · Planted', content='A planted violation.')\n", encoding="utf-8")
    found = w4d_root_parent_conductor_captures(sample)
    assert found and "root-parented Conductor capture in w4d_planted" in found[0], found


def test_w4d_no_raw_submitted_input_or_classifications_receipt_dump(tmp_path):
    """P7.2 / W4-D §14.1(3): the joined tree is clean and a planted raw receipt dump bites."""
    hits = w4d_raw_submitted_receipt_dumps(REPO)
    assert hits == [], f"AssertionError: {hits}"
    sample = tmp_path / "sample"
    (sample / "scripts").mkdir(parents=True)
    (sample / "scripts" / "conductor_bookkeeping.py").write_text(
        "def _receipt_note(journal):\n"
        "    return '## Submitted input\\nRaw submitted bytes.'\n", encoding="utf-8")
    found = w4d_raw_submitted_receipt_dumps(sample)
    assert found and "## Submitted input" in found[0], found


def test_w4d_prog_bookkeeping_zero_json_extract_and_owners_prog(tmp_path):
    """P7.2 / W4-D §14.1(4): the joined tree is clean; a planted SQL json predicate and a planted Meta
    ConductorState authority read both bite."""
    hits = w4d_prog_bookkeeping_sql_and_meta_authority(REPO)
    assert hits == [], f"AssertionError: {hits}"
    sample = tmp_path / "sample"
    (sample / "scripts" / "engine" / "prog").mkdir(parents=True)
    (sample / "scripts" / "engine" / "meta").mkdir(parents=True)
    (sample / "scripts" / "engine" / "prog" / "bookkeeping.py").write_text(
        "def w4d_planted(store):\n"
        "    return store.read(\"SELECT json_extract(summary_json, '$.x') FROM prog_operation_journals\")\n",
        encoding="utf-8")
    found = w4d_prog_bookkeeping_sql_and_meta_authority(sample)
    assert any("forbidden SQL json_extract" in item for item in found), found
    (sample / "scripts" / "engine" / "meta" / "feeds.py").write_text(
        "from conductor_bookkeeping import _record\n"
        "def w4d_planted(note):\n"
        "    return _record(note, 'conductor_state', required=True)\n", encoding="utf-8")
    found = w4d_prog_bookkeeping_sql_and_meta_authority(sample)
    assert any("ConductorState YAML authority read via _record" in item for item in found), found


def test_w4d_no_keeper_disk_io_in_bookkeeping_retention(tmp_path):
    """P7.2 / W4-D §14.1(6): the joined tree is clean and a planted inline deletion bites."""
    hits = w4d_keeper_disk_io_in_bookkeeping_retention(REPO)
    assert hits == [], f"AssertionError: {hits}"
    sample = tmp_path / "sample"
    (sample / "scripts" / "engine" / "prog").mkdir(parents=True)
    (sample / "scripts" / "engine" / "prog" / "bookkeeping.py").write_text(
        "class Bookkeeping:\n"
        "    def prune_items_step(self, now, after=None):\n"
        "        import shutil\n"
        "        shutil.rmtree('/fixture/journal')\n"
        "        return None\n", encoding="utf-8")
    found = w4d_keeper_disk_io_in_bookkeeping_retention(sample)
    assert found and "Bookkeeping.prune_items_step calls rmtree" in found[0], found


def test_w4d_handoff_facts_pointer_only_and_no_duplicate_baton_columns(tmp_path):
    """P7.2 / W4-D §14.1(5): the joined tree is clean; a planted verbose Handoff fact and a planted duplicate
    baton column both bite."""
    hits = w4d_handoff_facts_pointer_only(REPO)
    assert hits == [], f"AssertionError: {hits}"
    sample = tmp_path / "sample"
    (sample / "scripts" / "engine" / "prog").mkdir(parents=True)
    (sample / "scripts" / "conductor_handoff_facts.py").write_text(
        "def render_handoff_facts(program, baton):\n"
        "    return 'unresolved rows:\\ncarried: raw hashes'\n", encoding="utf-8")
    found = w4d_handoff_facts_pointer_only(sample)
    assert any("verbose 'unresolved rows:'" in item for item in found), found
    (sample / "scripts" / "engine" / "prog" / "bookkeeping.py").write_text(
        "W4D_PLANTED_SCHEMA = 'CREATE TABLE prog_conductor_state(last_operation_key TEXT)'\n",
        encoding="utf-8")
    found = w4d_handoff_facts_pointer_only(sample)
    assert any("duplicate baton column last_operation_key" in item for item in found), found


# ------------------------------------------------------------------ H04: one row-code registry (UnitBrief [ap:JAXQOI])

# The five consumers' private tables are deleted; each name may never come back to its former home (guard 21).
H04_RETIRED_ROLE_TABLES: dict[str, tuple[str, ...]] = {
    "scripts/usage_db_sources.py": ("ROW_SEAT_ROLES", "EXTRA_SEAT_ROLES"),
    "scripts/usage_db_lines.py": ("ROW_KINDS", "SEAT_KINDS"),
    "scripts/oc_telemetry.py": ("_STAMP_ROW_ROLES", "SUPPORTED"),
    "scripts/oc_allocator.py": ("SEAT_KINDS",),
    "scripts/engine/meta/rules.py": ("ROLE_GROUPS", "ROLE_BLOCKS"),
}
# The one registry file and the projection twin it retires, spelled apart so this guard never finds itself (guard 23).
H04_TWIN = "role_codes" + ".toml"
H04_TEXT_ROOTS = ("scripts", "proxy", "plugins", "transcription-pane", "config")
H04_TEXT_SUFFIXES = frozenset({".py", ".ts", ".js", ".mjs", ".sh", ".toml"})
# The registry's own top-level tables: a row-code declaration is one of these appearing in a vault TOML (guard 24).
H04_REGISTRY_TABLES = ("schema_version", "families", "rows", "t3_row_order", "role_words", "audit_roles",
                       "seat_role_aliases")


def h04_retired_role_tables(root: Path) -> list[str]:
    """Every definition, name, attribute, import or string of a retired H04 role-code table, in its former consumer."""
    found = []
    for rel, names in sorted(H04_RETIRED_ROLE_TABLES.items()):
        path = root / rel
        if not path.exists():
            found.append(f"{rel} is missing")
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = _w2b_docstrings(tree)
        for node in ast.walk(tree):
            said = None
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names:
                said = f"defines {node.name}"
            elif isinstance(node, ast.Name) and node.id in names:
                said = f"names {node.id}"
            elif isinstance(node, ast.Attribute) and node.attr in names:
                said = f"reads .{node.attr}"
            elif isinstance(node, ast.alias) and node.name in names:
                said = f"imports {node.name}"
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in names
                  and id(node) not in prose):
                said = f"spells {node.value!r}"
            if said:
                found.append(f"{rel}:{node.lineno} {said}")
    return found


def h04_stamp_imports(scripts: Path) -> list[str]:
    """``oc_stamp.py`` importing ``session_kinds``, ``engine`` or ``tomllib``, deferred imports included."""
    path = scripts / "oc_stamp.py"
    if not path.exists():
        return ["oc_stamp.py is missing"]
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for name in names:
            if name.split(".", 1)[0] in ("session_kinds", "engine", "tomllib"):
                found.append(f"oc_stamp.py:{node.lineno} imports {name}")
    return sorted(found)


def h04_role_codes_twin(repo: Path) -> list[str]:
    """``config/role_codes.toml`` existing, or named by a production file: one registry, no projection twin."""
    found = []
    if (repo / "config" / H04_TWIN).exists():
        found.append(f"config/{H04_TWIN} exists")
    for top in H04_TEXT_ROOTS:
        for path in sorted((repo / top).rglob("*")):
            if not path.is_file() or path.suffix not in H04_TEXT_SUFFIXES:
                continue
            rel = path.relative_to(repo).as_posix()
            if (_is_test(rel) or "fixtures" in path.parts
                    or path == repo / "scripts" / "test_engine_guards.py"):
                continue
            if H04_TWIN in path.read_text(encoding="utf-8", errors="replace"):
                found.append(f"{rel} names {H04_TWIN}")
    return sorted(found)


def h04_toml_alignment(repo: Path) -> list[str]:
    """The vault TOMLs name only live ``oc_stamp.ROWS`` codes and declare none of the registry's own tables."""
    import oc_stamp
    import tomllib

    found = []
    kinds = tomllib.loads((repo / "config" / "session_kinds.toml").read_text(encoding="utf-8"))
    roles = tomllib.loads((repo / "config" / "standing_roles.toml").read_text(encoding="utf-8"))
    if set(kinds) != {"list_version", "kinds"}:
        found.append(f"session_kinds.toml top-level tables are {sorted(kinds)}")
    if set(roles) != {"role", "address"}:
        found.append(f"standing_roles.toml top-level tables are {sorted(roles)}")
    for name, data in (("session_kinds.toml", kinds), ("standing_roles.toml", roles)):
        for table in H04_REGISTRY_TABLES:
            if table in data:
                found.append(f"{name} declares the registry table {table!r}")
        for section in ("kinds", "role"):
            for entry, body in data.get(section, {}).items():
                if isinstance(body, dict):
                    for table in H04_REGISTRY_TABLES:
                        if table in body:
                            found.append(f"{name} [{section}.{entry}] declares {table!r}")
    for name, body in kinds.get("kinds", {}).items():
        row = body.get("default_row") if isinstance(body, dict) else None
        if row is not None and row not in oc_stamp.ROWS:
            found.append(f"session_kinds.toml [kinds.{name}] default_row {row!r} is not in oc_stamp.ROWS")
    for name, body in roles.get("role", {}).items():
        row = body.get("row") if isinstance(body, dict) else None
        if row is not None and row not in oc_stamp.ROWS:
            found.append(f"standing_roles.toml [role.{name}] row {row!r} is not in oc_stamp.ROWS")
    return found


def test_h04_private_role_code_tables_stay_gone(tmp_path):
    """(a)–(e): every retired table bites in its former consumer, and none is in the repository as it is."""
    originals = {}
    for rel in H04_RETIRED_ROLE_TABLES:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        originals[rel] = (SCRIPTS.parent / rel).read_text(encoding="utf-8")
        path.write_text(originals[rel], encoding="utf-8")
    assert h04_retired_role_tables(tmp_path) == []          # the real consumers are clean
    for rel, names in sorted(H04_RETIRED_ROLE_TABLES.items()):
        for name in names:
            value = '{"IMPLEMENTER", "STEP UP IMPLEMENTER"}' if name == "SUPPORTED" else "{'planted': 'value'}"
            planted = f"{originals[rel]}\n{name} = {value}\n"
            (tmp_path / rel).write_text(planted, encoding="utf-8")
            assert h04_retired_role_tables(tmp_path) == [f"{rel}:{len(planted.splitlines())} names {name}"], name
            (tmp_path / rel).write_text(originals[rel], encoding="utf-8")
    assert h04_retired_role_tables(SCRIPTS.parent) == []    # the repository as it is


def test_h04_oc_stamp_never_imports_its_consumers(tmp_path):
    """(f): the producer imports no consumer, no engine and no TOML reader, a deferred import included."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    original = (SCRIPTS / "oc_stamp.py").read_text(encoding="utf-8")
    path = scripts / "oc_stamp.py"
    path.write_text(original, encoding="utf-8")
    assert h04_stamp_imports(scripts) == []
    cases = (
        ("import session_kinds\n", "imports session_kinds"),
        ("from engine.meta import rules\n", "imports engine.meta"),
        ("import tomllib\n", "imports tomllib"),
        ("def read(path):\n    import engine.store\n    return path\n", "imports engine.store"),
        ("from session_kinds import catalog\n", "imports session_kinds"),
    )
    for text, said in cases:
        path.write_text(f"{original}\n{text}", encoding="utf-8")
        found = h04_stamp_imports(scripts)
        assert len(found) == 1 and found[0].endswith(said), (said, found)
    assert h04_stamp_imports(SCRIPTS) == []                 # the repository as it is


def test_h04_one_registry_file_and_no_role_codes_twin(tmp_path):
    """(g): no role_codes.toml on disk, and no production file naming the retired twin."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "config").mkdir()
    assert h04_role_codes_twin(tmp_path) == []
    (tmp_path / "scripts" / "oc_planted.py").write_text(f"SOURCE = {H04_TWIN!r}\n", encoding="utf-8")
    assert h04_role_codes_twin(tmp_path) == [f"scripts/oc_planted.py names {H04_TWIN}"]
    (tmp_path / "scripts" / "test_planted.py").write_text(f"SOURCE = {H04_TWIN!r}\n", encoding="utf-8")
    assert h04_role_codes_twin(tmp_path) == [f"scripts/oc_planted.py names {H04_TWIN}"]   # a test is not production
    (tmp_path / "scripts" / "oc_planted.py").unlink()
    (tmp_path / "config" / H04_TWIN).write_text("", encoding="utf-8")
    assert h04_role_codes_twin(tmp_path) == [f"config/{H04_TWIN} exists"]
    assert h04_role_codes_twin(REPO) == []                  # the repository as it is


def test_h04_session_kinds_and_standing_roles_name_only_live_registry_codes(tmp_path):
    """(h): the two vault TOMLs reference live ``oc_stamp.ROWS`` codes and declare none of the registry's tables."""
    config = tmp_path / "config"
    config.mkdir()
    kinds = (REPO / "config" / "session_kinds.toml").read_text(encoding="utf-8")
    roles = (REPO / "config" / "standing_roles.toml").read_text(encoding="utf-8")
    (config / "session_kinds.toml").write_text(kinds, encoding="utf-8")
    (config / "standing_roles.toml").write_text(roles, encoding="utf-8")
    assert h04_toml_alignment(tmp_path) == []
    (config / "session_kinds.toml").write_text(
        kinds.replace('default_row = "CONDUCTOR"', 'default_row = "CONDUCTOR.missing"', 1), encoding="utf-8")
    assert h04_toml_alignment(tmp_path) == [
        "session_kinds.toml [kinds.conductor] default_row 'CONDUCTOR.missing' is not in oc_stamp.ROWS"]
    (config / "session_kinds.toml").write_text(
        kinds + '\n[rows]\nIMPL.primary = "builds something new"\n', encoding="utf-8")
    found = h04_toml_alignment(tmp_path)
    assert "session_kinds.toml declares the registry table 'rows'" in found, found
    (config / "session_kinds.toml").write_text(kinds, encoding="utf-8")
    (config / "standing_roles.toml").write_text(
        roles + '\n[role.planted]\nrow = "IMPL.missing"\n', encoding="utf-8")
    assert h04_toml_alignment(tmp_path) == [
        "standing_roles.toml [role.planted] row 'IMPL.missing' is not in oc_stamp.ROWS"]
    assert h04_toml_alignment(REPO) == []                   # the repository as it is


# ------------------------------------------------------------------ C23: H05 + H16 ([ap:WJ02H1] §7 AT-12..AT-14)

# H05: one record-kind map, one TOML reader. H16: one NEXUS Dock-vocabulary owner. Both guards are static and
# production-only: a planted violation in a throwaway tree must be found, then the repository must be clean, so a
# deleted duplicate cannot quietly return and no node relearns the vocabulary from a hard-coded list.

_H05_FORBIDDEN_IMPORT_ROOTS = ("engine", "memory", "sqlite3", "yaml")
_H16_DOCK_LITERALS = ("#wfy-ns", "wfy-ns", "#mealplan-docks", "mealplan-docks")
_H16_LEGACY_DOCK_SYMBOLS = ("DOCK_TAGS", "DOCK_FAMILIES", "NOT_A_DOCK")


def _import_roots(tree: ast.AST) -> set[str]:
    """The top-level module roots an AST imports (relative imports have no top-level root)."""
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            roots.add(node.module.split(".", 1)[0])
    return roots


def _module_bindings(path: Path) -> set[str]:
    """The names bound by module-level assignments in one Python file."""
    names: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _h05_record_kinds_shadow_findings(root: Path) -> list[str]:
    """A module-level ``RECORD_KINDS`` in ``memory/labels.py``: H05 deletes the 21-key shadow dict."""
    labels = root / "memory" / "labels.py"
    if not labels.is_file():
        return []
    return [f"memory/labels.py:{node.lineno} defines RECORD_KINDS"
            for node in ast.parse(labels.read_text(encoding="utf-8")).body
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name) and target.id == "RECORD_KINDS"]


def _h05_record_kinds_reader_findings(root: Path) -> list[str]:
    """The record-kind config file may be named only by its loader and the engine facade."""
    allowed = {root / "record_kinds.py", root / "engine" / "meta" / "kinds.py"}
    found = []
    for path in _w2c_production_python(root):
        if path in allowed:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        prose = _w2c_docstrings(tree)
        if any(isinstance(node, ast.Constant) and isinstance(node.value, str)
               and id(node) not in prose and "record_kinds.toml" in node.value for node in ast.walk(tree)):
            found.append(f"{path.relative_to(root).as_posix()} names record_kinds.toml")
    return found


def _h05_record_kinds_import_findings(path: Path) -> list[str]:
    """``record_kinds.py`` is standard-library only: no engine, memory, sqlite3 or yaml import."""
    roots = _import_roots(ast.parse(path.read_text(encoding="utf-8")))
    return [f"{path.name} imports {root}" for root in sorted(roots & set(_H05_FORBIDDEN_IMPORT_ROOTS))]


def _h16_dock_literal_findings(root: Path) -> list[str]:
    """No production Python names a NEXUS Dock family literally: the configured snapshot is the one source."""
    found = []
    for path in _w2c_production_python(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        literal = next((item for item in _H16_DOCK_LITERALS if item in text), None)
        if literal is not None:
            found.append(f"{path.relative_to(root).as_posix()} contains {literal!r}")
    return found


def _h16_legacy_dock_symbol_findings(root: Path) -> list[str]:
    """``DOCK_TAGS``/``DOCK_FAMILIES``/``NOT_A_DOCK`` must not return as module-level bindings."""
    found = []
    for path in _w2c_production_python(root):
        for name in sorted(_module_bindings(path) & set(_H16_LEGACY_DOCK_SYMBOLS)):
            found.append(f"{path.relative_to(root).as_posix()} binds {name}")
    return found


def _h16_nexus_vocab_import_findings(path: Path) -> list[str]:
    """``nexus_vocab.py`` is the Dock boundary alone: no engine, backup, archive or export sibling."""
    roots = _import_roots(ast.parse(path.read_text(encoding="utf-8")))
    banned = sorted(root for root in roots
                    if root in ("engine", "backup") or root.startswith(("oc_archive", "oc_export")))
    return [f"{path.name} imports {root}" for root in banned]


def test_h05_no_duplicate_record_kinds_map(tmp_path):
    """AT-12: one record-kind map, one TOML reader; a planted shadow dict, reader or import bites."""
    scripts = tmp_path / "scripts"
    (scripts / "memory").mkdir(parents=True)
    (scripts / "record_kinds.py").write_text("VALUE = 1\n", encoding="utf-8")
    (scripts / "memory" / "labels.py").write_text("KINDS = ('a',)\n", encoding="utf-8")
    assert _h05_record_kinds_shadow_findings(scripts) == []
    assert _h05_record_kinds_reader_findings(scripts) == []
    assert _h05_record_kinds_import_findings(scripts / "record_kinds.py") == []

    (scripts / "memory" / "labels.py").write_text("RECORD_KINDS = {'socket': 'result'}\n", encoding="utf-8")
    assert _h05_record_kinds_shadow_findings(scripts) == ["memory/labels.py:1 defines RECORD_KINDS"]

    (scripts / "oc_planted.py").write_text("PATH = 'config/record_kinds.toml'\n", encoding="utf-8")
    assert _h05_record_kinds_reader_findings(scripts) == ["oc_planted.py names record_kinds.toml"]
    (scripts / "oc_planted.py").write_text('"""Vocabulary comes from config/record_kinds.toml."""\n',
                                          encoding="utf-8")
    assert _h05_record_kinds_reader_findings(scripts) == []

    (scripts / "record_kinds.py").write_text("import yaml\n", encoding="utf-8")
    assert _h05_record_kinds_import_findings(scripts / "record_kinds.py") == ["record_kinds.py imports yaml"]

    # The repository: no shadow dict, no second reader, no forbidden import, and the S4 sweep words stay.
    assert _h05_record_kinds_shadow_findings(SCRIPTS) == []
    assert _h05_record_kinds_reader_findings(SCRIPTS) == []
    assert _h05_record_kinds_import_findings(SCRIPTS / "record_kinds.py") == []
    assert _module_bindings(SCRIPTS / "oc_freeze_sweep.py") >= {"RECORD_KINDS", "S4_KINDS"}


def test_h16_single_nexus_dock_vocabulary_owner(tmp_path):
    """AT-13: one Dock vocabulary; planted literals, legacy constants and forbidden imports all bite."""
    scripts = tmp_path / "scripts"
    pane = tmp_path / "transcription-pane"
    (scripts / "engine" / "meta").mkdir(parents=True)
    (pane / "tests").mkdir(parents=True)
    (scripts / "nexus_vocab.py").write_text("VALUE = 1\n", encoding="utf-8")
    (scripts / "engine" / "meta" / "planted.py").write_text("NAME = 'plain'\n", encoding="utf-8")
    (pane / "server.py").write_text("NAME = 'plain'\n", encoding="utf-8")
    (pane / "tests" / "test_planted.py").write_text("TITLE = 'Dock #wfy-ns--local'\n", encoding="utf-8")
    assert _h16_dock_literal_findings(scripts) == []
    assert _h16_dock_literal_findings(pane) == []       # tests/ is not production
    assert _h16_legacy_dock_symbol_findings(scripts) == []
    assert _h16_legacy_dock_symbol_findings(pane) == []
    assert _h16_nexus_vocab_import_findings(scripts / "nexus_vocab.py") == []

    (scripts / "engine" / "meta" / "planted.py").write_text("DOCK_TAGS = ()\n", encoding="utf-8")
    assert _h16_legacy_dock_symbol_findings(scripts) == ["engine/meta/planted.py binds DOCK_TAGS"]
    assert _h16_dock_literal_findings(scripts) == []    # a binding alone is not a literal

    (scripts / "engine" / "meta" / "planted.py").write_text("TITLE = 'Dock #mealplan-docks--fav'\n", encoding="utf-8")
    assert _h16_dock_literal_findings(scripts) == ["engine/meta/planted.py contains '#mealplan-docks'"]

    (pane / "server.py").write_text("TITLE = 'Dock wfy-ns--local'\n", encoding="utf-8")
    assert _h16_dock_literal_findings(pane) == ["server.py contains 'wfy-ns'"]

    (scripts / "nexus_vocab.py").write_text("import oc_export_git\n", encoding="utf-8")
    assert _h16_nexus_vocab_import_findings(scripts / "nexus_vocab.py") == ["nexus_vocab.py imports oc_export_git"]

    # The repository, both trees: no literal, no legacy binding, no forbidden import.
    for root in (SCRIPTS, REPO / "transcription-pane"):
        assert _h16_dock_literal_findings(root) == []
        assert _h16_legacy_dock_symbol_findings(root) == []
    assert _h16_nexus_vocab_import_findings(SCRIPTS / "nexus_vocab.py") == []


def test_h05_h16_post_merge_export_layout_link_boundaries_and_guard7() -> None:
    """AT-14: the layout really imports the catalog, the two markers are its projections, the sources stay peers,
    and Guard 7's meta-table boundary is no worse than its recorded base debt."""
    import oc_export_layout
    import record_kinds

    # (a) identity, not a value that happens to match.
    assert oc_export_layout.record_kinds is record_kinds

    # (b) the module-level assignments call the catalog's functions (AST, not the values they return).
    body = ast.parse((SCRIPTS / "oc_export_layout.py").read_text(encoding="utf-8")).body
    assignments: dict[str, ast.expr] = {}
    for node in body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            assignments[node.target.id] = node.value
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments[target.id] = node.value

    def calls_record_kinds(value: ast.AST, attribute: str) -> bool:
        while isinstance(value, ast.Subscript):
            value = value.value
        return (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                and value.func.attr == attribute and isinstance(value.func.value, ast.Name)
                and value.func.value.id == "record_kinds")

    assert calls_record_kinds(assignments["ROOT_TAG"], "program_root_tag")
    assert calls_record_kinds(assignments["CARD_TAG"], "tags_for")
    assert any(isinstance(node, ast.Constant) and node.value == "card" for node in ast.walk(assignments["CARD_TAG"]))

    # (c) the values agree.
    assert oc_export_layout.ROOT_TAG == record_kinds.program_root_tag()
    assert oc_export_layout.CARD_TAG == record_kinds.tags_for("card")[0]

    # Boundary isolation: the two sources never import each other or the layout that consumes them.
    for path in (SCRIPTS / "record_kinds.py", SCRIPTS / "nexus_vocab.py"):
        assert "oc_export_layout" not in _import_roots(ast.parse(path.read_text(encoding="utf-8")))
    assert "nexus_vocab" not in _import_roots(ast.parse((SCRIPTS / "record_kinds.py").read_text(encoding="utf-8")))
    assert "record_kinds" not in _import_roots(ast.parse((SCRIPTS / "nexus_vocab.py").read_text(encoding="utf-8")))
    assert _h05_record_kinds_import_findings(SCRIPTS / "record_kinds.py") == []
    assert _h16_nexus_vocab_import_findings(SCRIPTS / "nexus_vocab.py") == []

    # Guard 7 preservation: no finding beyond the recorded base-pin debt.
    _w2c_assert_no_new_findings(meta_tables_outside(REPO, ENGINE, besides=(Path(__file__).resolve(),)),
                                W2C_BASE_PIN_KNOWN_RED["meta_tables"], "meta-table")


# ------------------------------------------------------------------ H19 (H-IDs, [ap:WQO4VR] §6/§7, C23): single-source codecs & structured codes

H19_AP_MIGRATED = (
    "scripts/engine/seats/address.py", "scripts/engine/msg/vocab.py", "scripts/engine/meta/__init__.py",
    "scripts/oc_stamp.py", "scripts/session_kinds.py", "scripts/usage_db_sources.py", "scripts/oc_managers.py",
    "scripts/memory/edges.py",
)
H19_AP_REGEX = re.compile(r"ap:\(?\[(?:A-Za-z0-9|A-Z0-9|a-zA-Z0-9)")
H19_SESSION_MIGRATED = (
    "scripts/engine/seats/address.py", "scripts/engine/seats/tenures.py", "scripts/engine/msg/vocab.py",
    "scripts/engine/mark/addresses.py", "scripts/engine/meta/closes.py", "scripts/engine/room.py",
    "scripts/claude_headless/antigravity.py", "scripts/claude_headless/agy_reads.py", "scripts/oc_binding.py",
    "scripts/oc_launch.py", "scripts/oc_doorbell.py",
)
H19_SESSION_TOKENS = ("cc-", "agy-", "ses_")
H19_UUID_SHAPE = re.compile(r"\{8\}-.*\{4\}-.*\{12\}")
H19_MANAGER_SESSION_MIGRATED = (
    "scripts/oc_common.py", "scripts/oc_managers.py", "scripts/engine/seats/batch.py", "scripts/memory/edges.py",
)
H19_MEMORY_ID_MIGRATED = (
    "scripts/oc_desk.py", "scripts/engine/desk/store.py", "scripts/memory/labels.py", "scripts/memory/claims.py",
    "scripts/memory/edges.py", "scripts/memory/formats.py", "transcription-pane/desk_history.py",
)
H19_MEMORY_ID_TOKEN = re.compile(r"(?:DR|CLM|DK|CW)-")
H19_MEMORY_FIXED3_SCOPE = (
    "scripts/memory/formats.py", "scripts/memory/labels.py", "scripts/memory/edges.py", "scripts/memory/claims.py",
    "scripts/oc_desk.py", "scripts/engine/desk/store.py", "transcription-pane/desk_history.py",
)
H19_MEMORY_FIXED3 = re.compile(r"(?:DR|CLM|DK|CW).*\\d\{3\}(?!,)")
H19_RETIRED_REGEX_NAMES = ("AP_RE", "CLAIM_ID_RE", "RULING_ID_RE", "_SESSION_DOCK_RE", "_SESSION_ID_RE", "_REASON")


# Pattern-named module constants are regexes in every way that matters to this guard even when they are never passed
# to ``re`` directly (an interpolated f-string can carry the identity grammar through one). The retired names stay
# covered too, so a re-introduced ``STAMP``/``_SESSION`` is seen whatever its width.
_H19_PATTERN_CONSTANT_NAMES = frozenset({"STAMP", "MENTION", "UUID_RE", "SID_RE", "_SID", "_SESSION", "_TURN"})


def _h19_pattern_constant(name: str) -> bool:
    """Whether a module-level constant name declares a regex (``*_RE``, ``*_REGEX``, ``*_PATTERN`` or a known one)."""
    return (name.endswith(("_RE", "_REGEX", "_PATTERN")) or name in _H19_PATTERN_CONSTANT_NAMES
            or name in H19_RETIRED_REGEX_NAMES)


def _h19_pattern_text(node, constants=None, seen=()):
    """The literal text of a regex argument, resolving interpolated names from module-level pattern constants.

    Covers a plain string, an f-string (``ast.JoinedStr``), a ``+`` concatenation and a named constant, so a grammar
    split across ``UUID_RE`` -> ``SID_RE`` -> ``_SESSION`` is inspected as the one pattern it spells."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name):
                parts.append(_h19_pattern_text(value.value, constants, seen))
            else:
                parts.append("\x00")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _h19_pattern_text(node.left, constants, seen) + _h19_pattern_text(node.right, constants, seen)
    if isinstance(node, ast.Name) and constants:
        if node.id in seen:
            return ""
        value = constants.get(node.id)
        return "" if value is None else _h19_pattern_text(value, constants, (*seen, node.id))
    return ""


def _h19_pattern_constants(tree) -> dict:
    """Module-level pattern constant name -> its value node (only pattern-named constants)."""
    return {name: node.value for node, name in _h19_module_assignments(tree) if _h19_pattern_constant(name)}


def _h19_regex_literals(tree, constants=None):
    """(node, pattern text) for every regex passed to ``re``/``_re``'s compile, search, match, fullmatch or find*."""
    constants = _h19_pattern_constants(tree) if constants is None else constants
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in ("compile", "search", "match", "fullmatch", "findall", "finditer"):
            continue
        receiver = node.func.value
        if not (isinstance(receiver, ast.Name) and receiver.id in ("re", "_re")):
            continue
        arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "pattern"), None)
        pattern = _h19_pattern_text(arg, constants)
        if pattern:
            yield arg, pattern


def _h19_module_assignments(tree):
    """(node, target name) for every module-level constant assignment."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    yield node, target.id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            yield node, node.target.id


def h19_migrated_id_regex_findings(repo: Path) -> list[str]:
    """Every local AP, session, Manager-Session or Desk/Memory id regex (or retired regex constant) left in an
    H19-migrated file: each family's one codec is the only parser (C23).

    A pattern is inspected whether it is a plain literal, an interpolated f-string, a ``+`` concatenation, or a
    module-level pattern constant another pattern interpolates (``UUID_RE`` -> ``SID_RE`` -> ``_SESSION``)."""
    findings: list[str] = []
    seen: set[str] = set()

    def add(rel: str, line: int, why: str) -> None:
        entry = f"{rel}:{line} {why}"
        if entry not in seen:
            seen.add(entry)
            findings.append(entry)

    def inspect(rel: str, line: int, pattern: str, owner: str | None = None) -> None:
        if rel in H19_AP_MIGRATED and H19_AP_REGEX.search(pattern):
            add(rel, line, "local AP id regex")
        if rel == "scripts/oc_common.py" and "\\[ap:" in pattern:
            add(rel, line, "local bracketed AP regex")
        if rel in H19_SESSION_MIGRATED:
            if any(token in pattern for token in H19_SESSION_TOKENS) or H19_UUID_SHAPE.search(pattern):
                add(rel, line, "local session id regex")
        if rel == "scripts/oc_agy.py" and owner in ("exact_id", "resolve_id"):
            if "agy-" in pattern or H19_UUID_SHAPE.search(pattern):
                add(rel, line, "local agy id regex")
        if rel in H19_MANAGER_SESSION_MIGRATED and "Manager-Session" in pattern:
            add(rel, line, "local Manager-Session id regex")
        if rel in H19_MEMORY_ID_MIGRATED and H19_MEMORY_ID_TOKEN.search(pattern):
            add(rel, line, "local Desk/Memory id regex")
        if rel in H19_MEMORY_FIXED3_SCOPE and H19_MEMORY_FIXED3.search(pattern):
            add(rel, line, "fixed-width Desk/Memory id regex")

    files = sorted({*H19_AP_MIGRATED, *H19_SESSION_MIGRATED, *H19_MANAGER_SESSION_MIGRATED,
                    *H19_MEMORY_ID_MIGRATED, *H19_MEMORY_FIXED3_SCOPE, "scripts/oc_agy.py", "scripts/oc_common.py"})
    for rel in files:
        path = repo / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owners = _w2c_owners(tree)
        constants = _h19_pattern_constants(tree)
        retired = set()
        if rel in H19_AP_MIGRATED or rel == "scripts/oc_common.py":
            retired.add("AP_RE")
        if rel in H19_MANAGER_SESSION_MIGRATED:
            retired.update(("_SESSION_DOCK_RE", "_SESSION_ID_RE"))
        if rel in ("scripts/memory/formats.py", "scripts/oc_desk.py"):
            retired.update(("CLAIM_ID_RE", "RULING_ID_RE"))
        for node, name in _h19_module_assignments(tree):
            if name in retired and name in H19_RETIRED_REGEX_NAMES:
                add(rel, node.lineno, f"retired regex constant {name}")
            if _h19_pattern_constant(name):
                pattern = _h19_pattern_text(node.value, constants, (name,))
                if pattern:
                    inspect(rel, node.lineno, pattern, owners.get(id(node)))
        for argnode, pattern in _h19_regex_literals(tree, constants):
            inspect(rel, argnode.lineno, pattern, owners.get(id(argnode)))
    return sorted(findings)


def test_h19_c23_no_local_id_regexes_in_migrated_files(tmp_path):
    """H19 (a): one codec per id family; a local regex or retired constant in a migrated file fails, and the
    repository as it is has none."""
    scripts = tmp_path / "scripts"
    (scripts / "engine" / "seats").mkdir(parents=True)
    (scripts / "engine" / "mark").mkdir(parents=True)
    (scripts / "memory").mkdir(parents=True)
    (scripts / "oc_stamp.py").write_text("import re\n_AP = re.compile(r'\\[ap:([A-Za-z0-9]{3,})\\]')\n")
    (scripts / "oc_binding.py").write_text("import re\n_SID = re.compile(r'cc-[0-9a-f-]{36}')\n")
    (scripts / "engine" / "seats" / "batch.py").write_text(
        "import re\n_DOCK = re.compile(r'Manager-Session-(\\d{3})')\n")
    (scripts / "oc_desk.py").write_text("import re\n_RULING = re.compile(r'\\bDR-\\d{8}')\n")
    (scripts / "memory" / "edges.py").write_text("import re\n_STAMP = re.compile(r'DR-\\d{8}-\\d{3}')\n")
    # The interpolated chain that shipped at the base: UUID_RE -> SID_RE -> _SESSION, never a plain literal.
    (scripts / "engine" / "mark" / "addresses.py").write_text(
        "import re\n"
        "UUID_RE = r\"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\"\n"
        "SID_RE = rf\"cc-{UUID_RE}\"\n"
        "_SESSION = re.compile(rf\"^session:({SID_RE})$\")\n")
    findings = h19_migrated_id_regex_findings(tmp_path)
    for rel in ("oc_stamp.py", "oc_binding.py", "engine/seats/batch.py", "oc_desk.py", "memory/edges.py",
                "engine/mark/addresses.py"):
        assert any(rel in row for row in findings), (rel, findings)   # one violation planted per id family/form
    assert h19_migrated_id_regex_findings(REPO) == []              # the repository as it is


H19_PREFIX_NAME = "prefix_claude_host_uuid"


def h19_prefix_claude_host_uuid_callers(repo: Path) -> list[str]:
    """Every production ``scripts/`` or ``transcription-pane/`` use of the host-ingress-only Claude UUID prefixer
    outside ``session_ids.py`` and the Claude host package (C23)."""
    findings: list[str] = []
    for top in ("scripts", "transcription-pane"):
        root = repo / top
        if not root.exists():
            continue
        for path in python_files(root):
            rel = path.relative_to(repo).as_posix()
            if _is_test(rel) or rel == "scripts/session_ids.py" or rel.startswith("scripts/claude_headless/"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            for node in ast.walk(tree):
                hit = ((isinstance(node, ast.ImportFrom)
                        and any(a.name == H19_PREFIX_NAME for a in node.names))
                       or (isinstance(node, ast.Name) and node.id == H19_PREFIX_NAME)
                       or (isinstance(node, ast.Attribute) and node.attr == H19_PREFIX_NAME))
                if hit:
                    findings.append(f"{rel}:{node.lineno} {H19_PREFIX_NAME}")
    return sorted(findings)


def test_h19_c23_prefix_claude_host_uuid_restricted_to_claude_headless(tmp_path):
    """H19 (b): the bare Claude host UUID is prefixed only at the host ingress; a use anywhere else fails."""
    scripts = tmp_path / "scripts"
    (scripts / "engine" / "seats").mkdir(parents=True)
    (scripts / "claude_headless").mkdir(parents=True)
    (scripts / "oc_planted.py").write_text("from session_ids import prefix_claude_host_uuid\n")
    (scripts / "engine" / "seats" / "planted.py").write_text(
        "def f(session_ids, u):\n    return session_ids.prefix_claude_host_uuid(u)\n")
    (scripts / "claude_headless" / "planted_ingress.py").write_text(
        "from session_ids import prefix_claude_host_uuid\n")
    found = h19_prefix_claude_host_uuid_callers(tmp_path)
    assert len(found) == 2 and not any("claude_headless" in row for row in found), found
    assert h19_prefix_claude_host_uuid_callers(REPO) == []         # the repository as it is


H19_LIVE_LEGACY_NAMES = frozenset({"normalize_legacy_reason", "normalize_legacy_item"})
# The two historical normalizers are the only functions allowed to name their own grammar. Every other function in
# session_card.py, _item_row and card included, is a live path: the old fixed name list let a live helper through.
H19_ARCHIVE_NORMALIZER_DEFS = frozenset({"normalize_legacy_reason", "normalize_legacy_item"})
H19_LIVE_LEGACY_FILES = (
    "engine/meta/items.py", "engine/meta/closes.py", "engine/seats/watch.py", "engine/meta/__init__.py",
    "engine/room.py", "seat_turn.py", "claude_headless/host.py", "claude_headless/antigravity.py",
)


def _h19_names_legacy(node) -> bool:
    """Whether one AST node imports, names or calls a legacy reason normalizer."""
    if isinstance(node, ast.ImportFrom) and any(a.name in H19_LIVE_LEGACY_NAMES for a in node.names):
        return True
    if isinstance(node, ast.Name) and node.id in H19_LIVE_LEGACY_NAMES:
        return True
    if isinstance(node, ast.Attribute) and node.attr in H19_LIVE_LEGACY_NAMES:
        return True
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id in H19_LIVE_LEGACY_NAMES:
            return True
        if isinstance(func, ast.Attribute) and func.attr in H19_LIVE_LEGACY_NAMES:
            return True
    return False


def h19_live_legacy_reason_normalizer_calls(scripts_dir: Path) -> list[str]:
    """Every live ``normalize_legacy_reason``/``normalize_legacy_item`` reference: forbidden in any session_card.py
    function except the two historical normalizers themselves, module level included, and anywhere in the eight live
    meta/host files (C23)."""
    findings: list[str] = []
    card = scripts_dir / "session_card.py"
    if card.exists():
        tree = ast.parse(card.read_text(encoding="utf-8"))
        owners = _w2c_owners(tree)
        for node in ast.walk(tree):
            owner = owners.get(id(node))
            if owner in H19_ARCHIVE_NORMALIZER_DEFS:
                continue
            if _h19_names_legacy(node):
                findings.append(f"session_card.py:{node.lineno} legacy normalizer in {owner or '<module>'}")
    for rel in H19_LIVE_LEGACY_FILES:
        path = scripts_dir / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if _h19_names_legacy(node):
                findings.append(f"{rel}:{node.lineno} names a legacy normalizer")
    return sorted(set(findings))


def test_h19_c23_no_legacy_reason_normalizers_on_live_paths(tmp_path):
    """H19 (c): the legacy colon normalizers stay historical-archive only; a live call in any named path fails."""
    scripts = tmp_path / "scripts"
    (scripts / "engine" / "meta").mkdir(parents=True)
    (scripts / "engine" / "seats").mkdir(parents=True)
    (scripts / "session_card.py").write_text(
        "def assess(card):\n    return normalize_legacy_reason('a:b')\n"
        "def _item_row(row):\n    return normalize_legacy_item(row)\n"
        "def card(items):\n    return [_item_row(row) for row in items]\n")
    (scripts / "engine" / "meta" / "items.py").write_text("from session_card import normalize_legacy_item\n")
    (scripts / "engine" / "meta" / "closes.py").write_text("def f(row):\n    return normalize_legacy_reason(row)\n")
    (scripts / "engine" / "seats" / "watch.py").write_text(
        "def f(entry):\n    return entry.normalize_legacy_item()\n")
    findings = h19_live_legacy_reason_normalizer_calls(scripts)
    assert len(findings) == 5, findings             # assess, _item_row and the three live meta/watch paths
    assert any("_item_row" in row for row in findings), findings
    assert h19_live_legacy_reason_normalizer_calls(SCRIPTS) == []       # the repository as it is


def _h19_colon_string(node) -> bool:
    """Whether an argument packs a colon string: a literal, a joined string's literal part, or a concatenation."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return ":" in node.value
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(part, ast.Constant) and isinstance(part.value, str) and ":" in part.value
                   for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _h19_colon_string(node.left) or _h19_colon_string(node.right)
    return False


H19_COLON_LITERAL_FILES = ("engine/meta/closes.py", "engine/meta/items.py", "engine/seats/watch.py",
                           "claude_headless/host.py", "claude_headless/antigravity.py")
H19_COLON_LITERALS = ("advisory:background_level_unknown", "collection_blocked:", "stalled:")
H19_COLON_SPLIT_FILES = ("engine/meta/items.py", "engine/seats/watch.py")


def h19_colon_packed_reason_findings(scripts_dir: Path) -> list[str]:
    """Every live colon-packed reason: an ``item(..., 'a:b')`` third argument, a retired ``_REASON`` regex, a
    colon-string reason literal or equality, or a reason/key ``.partition(':')``/``.split(':')`` (C23)."""
    findings: list[str] = []
    for path in _w2c_production_python(scripts_dir):
        rel = path.relative_to(scripts_dir).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = _w2c_docstrings(tree)
        if rel == "session_card.py":
            for node, name in _h19_module_assignments(tree):
                if name == "_REASON":
                    findings.append(f"{rel}:{node.lineno} retired _REASON regex")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
                if called == "item":
                    packed = node.args[2] if len(node.args) >= 3 else None
                    if packed is None:
                        packed = next((k.value for k in node.keywords if k.arg == "reason"), None)
                    if packed is not None and _h19_colon_string(packed):
                        findings.append(f"{rel}:{node.lineno} colon-packed item reason")
                if (isinstance(func, ast.Attribute) and func.attr in ("partition", "split")
                        and len(node.args) == 1 and not node.keywords
                        and isinstance(node.args[0], ast.Constant) and node.args[0].value == ":"):
                    receiver = ast.unparse(func.value).lower()
                    if rel in H19_COLON_SPLIT_FILES and ("reason" in receiver or "key" in receiver):
                        findings.append(f"{rel}:{node.lineno} colon split of a reason or key")
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
                if rel in H19_COLON_LITERAL_FILES and any(token in node.value for token in H19_COLON_LITERALS):
                    findings.append(f"{rel}:{node.lineno} colon-packed reason literal")
            if (isinstance(node, ast.Compare) and rel == "engine/meta/closes.py"
                    and any(isinstance(part, ast.Constant) and part.value == "advisory:background_level_unknown"
                            for part in [*node.comparators, node.left])):
                findings.append(f"{rel}:{node.lineno} colon-string equality")
    return sorted(set(findings))


def test_h19_c23_no_colon_packed_item_reasons_or_closes_string_equality(tmp_path):
    """H19 (d): a reason is a closed object, never a colon string; every planted packing fails, as does the runtime
    ``item()``, and the repository as it is has none."""
    import session_card

    with pytest.raises(ValueError):
        session_card.item("cc-00000000-0000-4000-8000-000000000001", 1, "collection_blocked:own_turn", raised_at=1.0)
    scripts = tmp_path / "scripts"
    (scripts / "engine" / "meta").mkdir(parents=True)
    (scripts / "engine" / "seats").mkdir(parents=True)
    (scripts / "oc_planted.py").write_text(
        "def f(sid, session_card):\n"
        "    return session_card.item(sid, 1, 'collection_blocked:own_turn', raised_at=1.0)\n")
    (scripts / "engine" / "meta" / "closes.py").write_text(
        "def f(blockers):\n    if blockers != ['advisory:background_level_unknown']:\n        pass\n")
    (scripts / "engine" / "seats" / "watch.py").write_text(
        "def f(entry):\n    code = entry['item']['reason'].partition(':')[0]\n    return code\n")
    (scripts / "session_card.py").write_text("import re\n_REASON = re.compile(r'a:b')\n")
    assert len(h19_colon_packed_reason_findings(scripts)) == 4      # the four planted live paths
    assert h19_colon_packed_reason_findings(SCRIPTS) == []          # the repository as it is


def h19_english_conflict_match_findings(engine_dir: Path) -> list[str]:
    """Every non-docstring English ``"different programs"`` match in the socket resolver: the conflict is the
    structured ``problem['code'] == 'conflicting_programs'``, never prose (C23)."""
    path = engine_dir / "seats" / "address.py"
    if not path.exists():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    prose = _w2c_docstrings(tree)
    findings = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose
                and "different programs" in node.value.lower()):
            findings.append(f"engine/seats/address.py:{node.lineno} English conflict match")
    return sorted(findings)


def test_h19_c23_no_english_conflict_substring_in_address(tmp_path):
    """H19 (e): the socket conflict is decided by its structured code; an English substring match fails."""
    seats = tmp_path / "engine" / "seats"
    seats.mkdir(parents=True)
    (seats / "address.py").write_text(
        "def f(p):\n    if \"different programs\" in str(p):\n        return 'conflict'\n")
    assert len(h19_english_conflict_match_findings(tmp_path / "engine")) == 1
    assert h19_english_conflict_match_findings(ENGINE) == []        # the repository as it is


# ------------------------------------------------------------------ C23: W6-Memory-Claims ([ap:KLD8GG] rev 2 §6 AT-A12..AT-A14)

W6_MEM_RETIRED_META_SQL = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?meta\b"
    r"|\b(?:FROM|INTO|UPDATE|DELETE\s+FROM)\s+meta\b"
    r"|\b(?:docs|d)\.state\b", re.IGNORECASE)
W6_MEM_CENSUS_GROUP_SET = frozenset({"B", "D", "E", "F", "M"})


def _w6_mem_targets(scripts: Path):
    """Every production memory module, plus the memory CLI when it is present."""
    targets = list(_w2c_production_python(scripts / "memory"))
    cli = scripts / "oc_mem.py"
    if cli.is_file():
        targets.append(cli)
    return targets



def _t3_seed_trace_db(path: Path, n: int) -> str:
    """Reuse the immutable acceptance seed, then grow point-lookup children and the complete relay graph."""
    from engine.prog.cards import CardsStore
    from engine.prog.reports import ReportsStore
    from engine.relay.store import RelayStore
    from engine.seats.forks import ForkReports
    from test_t3_p8_room_cli import CC_MGR, _seed_scaled_db
    from fixtures.w1_fixtures import T0

    _seed_scaled_db(path, n)
    with Store.open(path) as store:
        cards, reports, relay = CardsStore(store), ReportsStore(store), RelayStore(store)
        ForkReports(store).record(
            "cc-00000000-0000-4000-8000-000000000001", manager_session_num=397,
            manager_session_id=CC_MGR, fork_kind="quick_fork", route_kind="done", ring_mode="at_end",
            programs=[{"program_ap": f"[ap:PRG{i:03d}]", "disposition": "engaged"} for i in range(n)],
            expected_version=1, reported_at=T0)
        prior = None
        for i in range(n):
            cards.put_owed("[ap:PRG000]", f"extra-{i}", action_kind="action", text=f"Task {i}",
                           owners=("dan", "manager"), state="open", now=T0 + i)
            reports.add_link(f"[ap:REP{i:03d}]", "[ap:PRG000]", link_kind="also_program")
            reports.add_link("[ap:REP000]", f"[ap:LNK{i:03d}]", link_kind="human_page")
            reports.open_report("[ap:REP000]", title="Report with brief history", home_program="[ap:PRG000]",
                                brief_text=f"Brief revision {i}", opened_by="conductor",
                                expected_version=i + 1, now=T0 + i)
            series = f"[ap:CHN{i:03d}]"
            relay.create_series(
                series, program_ap="[ap:PRG000]", standing_prompt_ap="[ap:PROMPT]",
                standing_prompt_sha256="a" * 64, worktree_path="/work/relay", lump_with_ap=prior,
                pieces=[{"id": f"P{j}", "risk": "low", "route": None}
                        for j in range(n if i == n - 1 else 1)],
                standing_lines=[{"line_id": f"S{j}", "text": f"Rule {j}"} for j in range(1, n + 1)],
                started_at=T0 + i)
            prior = series
        for i in range(1, n + 1):
            relay.open_leg(series, leg_num=i, role="implementer", socket_ap=f"[ap:CHL{i:03d}]",
                           session_id=f"ses_trace_{i}", own_sessions=[f"ses_trace_old_{i}"],
                           agent="worker", base_sha="a" * 40, started_at=T0 + i)
            relay.record_handup(
                series, i, landing="next", confidence="high", step_up="P0", doubts="Check the plan",
                flag_detail="Authored detail",
                refs=[{"ref_kind": "stale_line", "line_id": "S1", "detail": "Clarify the rule"}])
            relay.upsert_evaluation(series, i, 1)
            relay.open_piece_check(series, check_id=f"C{i}", piece_id="P0", leg_num=i)
            relay.open_audit(series, audit_id=f"A{i}", role="adjudicator", socket_ap=f"[ap:CHA{i:03d}]")
            relay.record_test_run(series, run_id=f"R{i}", leg_num=i, scope_kind="landing",
                                  test_selector="test a.py", exit_code=0, duration_s=1)
    return series


def _t3_trace_queries(room, series: str) -> dict:
    """Every new public lookup and bulk method, including filtered and historical-reader paths."""
    return {
        "fork_report": lambda: room.fork_report("cc-00000000-0000-4000-8000-000000000001"),
        "fork_reports": lambda: room.fork_reports(limit=100),
        "card": lambda: room.card("[ap:PRG000]"),
        "cards": lambda: room.cards(limit=100),
        "program_cards": lambda: room.program_cards(limit=100),
        "owed": lambda: room.owed(limit=200),
        "owed_dan": lambda: room.owed(actor="dan", state="open", limit=200),
        "report": lambda: room.report("[ap:REP000]"),
        "reports": lambda: room.reports(include_briefs=True, limit=100),
        "reports_also": lambda: room.reports(
            home_program="[ap:PRG000]", include_also=True, include_briefs=True, limit=100),
        "bookkeeping_rows": lambda: room.bookkeeping_rows("[ap:PRG000]", limit=100),
        "ledger_items": lambda: room.ledger_items("[ap:PRG000]", limit=100),
        "relay_series": lambda: room.relay_series(limit=200),
        "relay_status": lambda: room.relay_status(series),
        "relay_legs": lambda: room.relay_legs(series),
        "relay_audit": lambda: room.relay_audit(series),
        "relay_roots_direct": lambda: room.relay_roots("ses_trace_1"),
        "relay_roots_owned": lambda: room.relay_roots("ses_trace_old_1"),
        "relay_roots_absent": lambda: room.relay_roots("ses_trace_absent"),
        "relay_pieces": lambda: room.relay_pieces(series),
        "relay_standing_lines": lambda: room.relay_standing_lines(series),
        "relay_handups": lambda: room.relay_handups(series),
        "relay_evaluations": lambda: room.relay_evaluations(series),
        "relay_piece_checks": lambda: room.relay_piece_checks(series),
        "relay_test_runs": lambda: room.relay_test_runs(series, limit=100),
        "relay_snapshot": lambda: room.relay_snapshot(series),
        "relay_snapshot_lumped": lambda: room.relay_snapshot(series, include_lumped=True),
    }


def test_t3_bulk_and_lookup_room_methods_are_o1_sql(tmp_path, monkeypatch):
    """AT-T3-16: N=5 and N=50 add zero SQL, stay read-only, and reject a planted per-row query."""
    from contextlib import ExitStack
    from engine.meta import Meta
    from engine.room import Room
    from fixtures.w1_fixtures import T0
    from test_engine_program_summaries import assert_read_only
    from test_w4e_sql_trace_and_static_guards import _assert_constant

    with ExitStack() as stack:
        worlds = []
        for n in (5, 50):
            path = tmp_path / f"engine-{n}.sqlite3"
            series = _t3_seed_trace_db(path, n)
            store = stack.enter_context(Store.reader(path))
            room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
            worlds.append((n, room, _t3_trace_queries(room, series)))
        traces = {}
        for n, room, calls in worlds:
            traces[n] = {}
            for label, call in calls.items():
                answer, sql = trace_sql_count(room, call)
                assert answer["ok"] is True, (label, answer)
                assert_read_only(sql)
                traces[n][label] = sql
                if isinstance(answer.get("items"), list):
                    expected = (2 * n if label in ("owed", "relay_series") else n + (n + 1) // 2
                                if label == "owed_dan" else n)
                    assert len(answer["items"]) == expected, (label, n, answer)
                if label == "fork_report":
                    assert len(answer["data"]["programs"]) == n
                if label == "card":
                    assert len(answer["data"]["owed"]["items"]) == n + 1
                if label == "report":
                    assert len(answer["data"]["briefs"]) == n + 1
                    assert len(answer["data"]["links"]) == n + 1
                if label == "relay_snapshot_lumped":
                    assert sum(s.lstrip().upper().startswith("WITH RECURSIVE") for s in sql) == 1
                    assert len(answer["data"]["series_aps"]) > 1
        assert traces[5].keys() == traces[50].keys()
        for label in traces[5]:
            _assert_constant(traces[5][label], traces[50][label], label)
        original = Room.relay_handups

        def per_row_handups(self, *args, **kwargs):
            answer = original(self, *args, **kwargs)
            for _ in answer["items"]:
                self.store.read("SELECT 1")
            return answer

        with monkeypatch.context() as patch:
            patch.setattr(Room, "relay_handups", per_row_handups)
            planted = [trace_sql_count(room, calls["relay_handups"])[1] for _, room, calls in worlds]
        with pytest.raises(AssertionError):
            _assert_constant(*planted, "planted per-row hand-up reads")



def _w6_mem_v2_retirement_findings(scripts: Path) -> list[str]:
    """Every live trace of the retired v2 index surface: get_meta/set_meta, meta SQL, docs.state, canonical_ref."""
    findings: list[str] = []
    for path in _w6_mem_targets(scripts):
        rel = path.relative_to(scripts).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = _w2c_docstrings(tree)
        owners = _w2c_owners(tree)
        for node in ast.walk(tree):
            owner = owners.get(id(node), "<module>")
            legacy_meta = rel == "memory/store.py" and owner == "migrate_v2_to_v3"
            legacy_canonical = legacy_meta or (rel == "memory/store.py" and owner == "upsert_doc")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in ("get_meta", "set_meta"):
                findings.append(f"{rel}:{node.lineno} retired definition {node.name}")
            if isinstance(node, ast.ImportFrom) and any(a.name in ("get_meta", "set_meta") for a in node.names):
                findings.append(f"{rel}:{node.lineno} retired import of get_meta/set_meta")
            if isinstance(node, ast.Name) and node.id in ("get_meta", "set_meta"):
                findings.append(f"{rel}:{node.lineno} retired name {node.id}")
            if isinstance(node, ast.Attribute) and node.attr in ("get_meta", "set_meta"):
                findings.append(f"{rel}:{node.lineno} retired call {node.attr}")
            if isinstance(node, ast.Name) and node.id == "canonical_ref":
                findings.append(f"{rel}:{node.lineno} retired name canonical_ref")
            if isinstance(node, ast.Attribute) and node.attr == "canonical_ref":
                findings.append(f"{rel}:{node.lineno} retired attribute canonical_ref")
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or id(node) in prose:
                continue
            if "canonical_ref" in node.value and not legacy_canonical:
                findings.append(f"{rel}:{node.lineno} retired field canonical_ref")
            if W6_MEM_RETIRED_META_SQL.search(node.value) and not legacy_meta:
                findings.append(f"{rel}:{node.lineno} retired v2 meta/state SQL")
    return findings


def _w6_mem_legacy_claims_findings(scripts: Path) -> list[str]:
    """Every live Markdown-claims reader: read_topics, a stray parse_topic_file, and claims.py's YAML split."""
    findings: list[str] = []
    for path in _w6_mem_targets(scripts):
        rel = path.relative_to(scripts).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owners = _w2c_owners(tree)
        for node in ast.walk(tree):
            owner = owners.get(id(node), "<module>")
            permitted = (rel == "memory/formats.py"
                         or (rel == "memory/claims_store.py" and owner == "import_from_git"))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "read_topics":
                findings.append(f"{rel}:{node.lineno} retired definition read_topics")
            if isinstance(node, ast.ImportFrom) and any(a.name == "read_topics" for a in node.names):
                findings.append(f"{rel}:{node.lineno} retired import of read_topics")
            if isinstance(node, ast.Name) and node.id == "read_topics":
                findings.append(f"{rel}:{node.lineno} retired name read_topics")
            if isinstance(node, ast.Attribute) and node.attr == "read_topics":
                findings.append(f"{rel}:{node.lineno} retired call read_topics")
            if not permitted:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "parse_topic_file":
                    findings.append(f"{rel}:{node.lineno} live parse_topic_file definition (in {owner})")
                if isinstance(node, ast.ImportFrom) and any(a.name == "parse_topic_file" for a in node.names):
                    findings.append(f"{rel}:{node.lineno} live parse_topic_file import (in {owner})")
                if isinstance(node, ast.Name) and node.id == "parse_topic_file":
                    findings.append(f"{rel}:{node.lineno} live parse_topic_file name (in {owner})")
                if isinstance(node, ast.Attribute) and node.attr == "parse_topic_file":
                    findings.append(f"{rel}:{node.lineno} live parse_topic_file call (in {owner})")
            if (rel == "memory/claims.py" and isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute) and node.func.attr == "split"
                    and node.args and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "---"):
                findings.append(f"{rel}:{node.lineno} live YAML split(\"---\") in claims.py")
    return findings


def _w6_mem_census_sqlite_groups_findings(scripts: Path) -> list[str]:
    """Every hardcoded SQLite census group set, and a tables() that does not discover groups from the catalog."""
    path = scripts / "oc_census.py"
    if not path.is_file():
        return ["oc_census.py is missing"]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    findings: list[str] = []
    tables_defs = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
            elems = {element.value for element in node.elts
                     if isinstance(element, ast.Constant) and isinstance(element.value, str)}
            if W6_MEM_CENSUS_GROUP_SET <= elems:
                findings.append(f"oc_census.py:{node.lineno} hardcoded SQLite group set {sorted(elems)}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "tables":
            tables_defs.append(node)
    if not tables_defs:
        findings.append("oc_census.py defines no tables()")
    for node in tables_defs:
        discovery = any(
            isinstance(call, ast.Call) and (
                (isinstance(call.func, ast.Name) and call.func.id == "_sqlite_backup_groups")
                or (isinstance(call.func, ast.Attribute) and call.func.attr == "_sqlite_backup_groups"))
            for call in ast.walk(node))
        if not discovery:
            findings.append(f"oc_census.py:{node.lineno} tables() never calls _sqlite_backup_groups")
    return findings


def test_w6_memory_claims_at_a12_zero_v2_meta_state_or_canonical_ref(tmp_path) -> None:
    """AT-A12: no live v2 meta/state/canonical_ref surface outside store.py's two Tier-3 legacy functions."""
    scripts = tmp_path / "scripts"
    memory = scripts / "memory"
    memory.mkdir(parents=True)
    (memory / "bad_meta.py").write_text(
        "def touch(store, db):\n"
        "    store.get_meta(db, 'k')\n"
        "    store.set_meta(db, 'k', 'v')\n", encoding="utf-8")
    (memory / "bad_sql.py").write_text(
        "def build(db):\n"
        "    db.execute('CREATE TABLE meta(key TEXT)')\n"
        "    db.execute('SELECT docs.state FROM docs')\n", encoding="utf-8")
    (memory / "bad_canon.py").write_text(
        "def stamp(chunk):\n"
        "    chunk['canonical_ref'] = 'nx:a\u00b60'\n", encoding="utf-8")
    (scripts / "oc_mem.py").write_text(
        "def status(db):\n"
        "    return db.execute('SELECT key, value FROM meta')\n", encoding="utf-8")
    (memory / "store.py").write_text(
        '"""The two Tier-3 legacy functions keep the retired vocabulary on purpose."""\n'
        "def migrate_v2_to_v3(db):\n"
        "    db.execute('SELECT key,value FROM meta')\n"
        "    db.execute('UPDATE meta SET value=1')\n"
        "    return db.execute('SELECT canonical_ref FROM chunks')\n"
        "def upsert_doc(chunk):\n"
        "    if 'canonical_ref' in chunk:\n"
        "        raise ValueError(\"legacy chunk field 'canonical_ref' is retired\")\n"
        "    return chunk\n", encoding="utf-8")

    found = _w6_mem_v2_retirement_findings(scripts)
    for name, minimum in (("memory/bad_meta.py", 2), ("memory/bad_sql.py", 2),
                          ("memory/bad_canon.py", 1), ("oc_mem.py", 1)):
        hits = [finding for finding in found if finding.startswith(name + ":")]
        assert len(hits) >= minimum, (name, found)
    assert not [finding for finding in found if finding.startswith("memory/store.py:")], found

    # The repository as it is: the retired surface is gone from live code.
    assert _w6_mem_v2_retirement_findings(SCRIPTS) == []


def test_w6_memory_claims_at_a13_zero_live_markdown_claims_or_yaml_split(tmp_path) -> None:
    """AT-A13: the sole Markdown claimant is the one-time Git importer, and claims.py re-parses no YAML."""
    scripts = tmp_path / "scripts"
    memory = scripts / "memory"
    memory.mkdir(parents=True)
    (memory / "claims.py").write_text(
        "def read_topics(path):\n"
        "    return path.read_text().split('---', 2)\n", encoding="utf-8")
    (memory / "gitwriter.py").write_text(
        "def drain(formats, text):\n"
        "    return formats.parse_topic_file(text)\n", encoding="utf-8")
    (memory / "l45_files.py").write_text(
        "def ingest(formats, text):\n"
        "    return formats.parse_topic_file(text)\n", encoding="utf-8")
    (memory / "claims_store.py").write_text(
        "class ClaimsStore:\n"
        "    def import_from_git(self, formats, text):\n"
        "        return formats.parse_topic_file(text)\n"
        "    def list_claims(self, formats, text):\n"
        "        return formats.parse_topic_file(text)\n", encoding="utf-8")

    found = _w6_mem_legacy_claims_findings(scripts)
    for name, minimum in (("memory/claims.py", 2), ("memory/gitwriter.py", 1),
                          ("memory/l45_files.py", 1), ("memory/claims_store.py", 1)):
        hits = [finding for finding in found if finding.startswith(name + ":")]
        assert len(hits) >= minimum, (name, found)
    assert [finding for finding in found if "list_claims" in finding], found
    assert not [finding for finding in found if finding.startswith("memory/formats.py:")], found

    # The format owner and the one-time Git importer are the permitted control.
    (memory / "claims.py").write_text(
        "def list_claims(rows):\n"
        "    return [row['claim_id'] for row in rows]\n", encoding="utf-8")
    (memory / "gitwriter.py").write_text("RENDER = 'claims'\n", encoding="utf-8")
    (memory / "l45_files.py").write_text("INGEST = 'claims'\n", encoding="utf-8")
    (memory / "claims_store.py").write_text(
        "class ClaimsStore:\n"
        "    def import_from_git(self, formats, text):\n"
        "        return formats.parse_topic_file(text)\n", encoding="utf-8")
    (memory / "formats.py").write_text(
        "def parse_topic_file(text):\n"
        "    return {'claims': []}\n", encoding="utf-8")
    assert _w6_mem_legacy_claims_findings(scripts) == []

    # The repository as it is: no live Markdown claims reader remains.
    assert _w6_mem_legacy_claims_findings(SCRIPTS) == []


def test_w6_memory_claims_at_a14_zero_hardcoded_census_sqlite_groups(tmp_path) -> None:
    """AT-A14: oc_census.tables discovers every kind == 'sqlite' Catalog group, never a letter literal."""
    hardcoded = tmp_path / "hardcoded" / "scripts"
    hardcoded.mkdir(parents=True)
    (hardcoded / "oc_census.py").write_text(
        "def tables(line, group=None):\n"
        "    if group not in {'B', 'D', 'E', 'F', 'M'}:\n"
        "        return {}\n"
        "    return {}\n", encoding="utf-8")
    found = _w6_mem_census_sqlite_groups_findings(hardcoded)
    assert [finding for finding in found if "hardcoded SQLite group set" in finding], found
    assert [finding for finding in found if "_sqlite_backup_groups" in finding], found

    expanded = tmp_path / "expanded" / "scripts"
    expanded.mkdir(parents=True)
    (expanded / "oc_census.py").write_text(
        "def tables(line, backup_config=None):\n"
        "    GROUPS = ('B', 'D', 'E', 'F', 'M', 'N', 'P')\n"
        "    sqlite_groups, local_root = _sqlite_backup_groups(backup_config)\n"
        "    return {} if line.get('backup_group') not in sqlite_groups else GROUPS\n", encoding="utf-8")
    found = _w6_mem_census_sqlite_groups_findings(expanded)
    assert len(found) == 1 and "hardcoded SQLite group set" in found[0], found

    control = tmp_path / "control" / "scripts"
    control.mkdir(parents=True)
    (control / "oc_census.py").write_text(
        "_IEC = {'': 1, 'K': 1, 'M': 1, 'E': 1, 'P': 1}\n"
        "def tables(line, backup_config=None):\n"
        "    sqlite_groups, local_root = _sqlite_backup_groups(backup_config)\n"
        "    return {} if line.get('backup_group') not in sqlite_groups else _IEC\n", encoding="utf-8")
    assert _w6_mem_census_sqlite_groups_findings(control) == []

    # The repository as it is: the census discovers groups from the catalog.
    assert _w6_mem_census_sqlite_groups_findings(SCRIPTS) == []

# ------------------------------------------------------------------ C23 W6-Archive-Export ([ap:J9RX59] §6, AT-B10..AT-B12)

# The retired W6-Archive-Export path-as-schema decoders, one scanner each: a live hit is a real failure, and every
# scanner is exercised against a planted violation before the repository as it is.
_B12_PATH_REGEX = re.compile(r"\\d\{2\}--[^\"']*--")
_B12_SQL_MANAGER_ROLE = re.compile(r"\brole\b[^;\n]*'Manager'|'Manager'[^;\n]*\brole\b")
_B12_SQL_LOWER_ROLE = re.compile(r"lower\s*\(\s*(?:\w+\.)?role\s*\)\s*=\s*'manager'", re.I)


def _w6_archive_call_strings(call: ast.Call) -> list[str]:
    """Every literal string inside one call's arguments and keywords, an f-string's fragments included."""
    found: list[str] = []
    for argument in list(call.args) + [keyword.value for keyword in call.keywords]:
        for node in ast.walk(argument):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.append(node.value)
    return found


def _w6_archive_internal_callers(tree: ast.AST) -> dict[str, set[str]]:
    """Each called name (``Name.id`` or ``Attribute.attr``) → the functions in this module that call it."""
    owners = _w2c_owners(tree)
    callers: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        if name:
            callers.setdefault(name, set()).add(owners.get(id(node), "<module>"))
    return callers


def _w6_archive_reaches_outside_backfill(tree: ast.AST, seed_owners: set[str]) -> set[str]:
    """Functions that carry a seed helper's call outside ``backfill_from_git``: empty means backfill-only.

    Walks this module's internal callers transitively upward from the seeds. A chain that reaches module level, a
    non-private function other than ``backfill_from_git``, or a private helper nothing calls is a leak.
    """
    callers = _w6_archive_internal_callers(tree)
    leaks: set[str] = set()
    seen: set[str] = set()
    stack = sorted(seed_owners)
    while stack:
        owner = stack.pop()
        if owner == "backfill_from_git":
            continue
        if owner in seen:
            continue
        seen.add(owner)
        callers_of_owner = callers.get(owner, set())
        if not callers_of_owner:
            leaks.add(owner)
            continue
        for caller in sorted(callers_of_owner):
            if caller == "<module>" or (not caller.startswith("_") and caller != "backfill_from_git"):
                leaks.add(caller)
            else:
                stack.append(caller)
    return leaks


def _w6_archive_is_parts3_eq_quick(node: ast.AST) -> bool:
    """``parts[3] == "quick"`` in either operand order; the one move's ``!=`` is no equals comparison."""
    if not isinstance(node, ast.Compare) or len(node.ops) != 1 or not isinstance(node.ops[0], ast.Eq):
        return False

    def is_parts3(value: ast.AST) -> bool:
        return (isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Constant)
                and value.slice.value == 3)

    def is_quick(value: ast.AST) -> bool:
        return isinstance(value, ast.Constant) and value.value == "quick"

    return ((is_parts3(node.left) and is_quick(node.comparators[0]))
            or (is_quick(node.left) and is_parts3(node.comparators[0])))


def _w6_archive_b10_quick_path_findings(root: Path) -> list[str]:
    """AT-B10: ``is_quick_folder`` or a live ``parts[3] == "quick"`` decode in ``oc_export*.py``.

    ``oc_export_manifest.py`` may decode the old folder only inside its one-time backfill: every enclosing owner
    must reach nothing outside ``backfill_from_git``.
    """
    found: list[str] = []
    for path in sorted(Path(root).glob("oc_export*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owners = _w2c_owners(tree)
        for node in ast.walk(tree):
            label = f"{path.name}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "is_quick_folder":
                found.append(f"{label} defines is_quick_folder")
            elif isinstance(node, ast.Name) and node.id == "is_quick_folder":
                found.append(f"{label} uses is_quick_folder")
            elif isinstance(node, ast.Attribute) and node.attr == "is_quick_folder":
                found.append(f"{label} uses is_quick_folder")
            elif isinstance(node, ast.ImportFrom) and any(alias.name == "is_quick_folder" for alias in node.names):
                found.append(f"{label} imports is_quick_folder")
            elif _w6_archive_is_parts3_eq_quick(node):
                if path.name == "oc_export_manifest.py":
                    owner = owners.get(id(node), "<module>")
                    if not _w6_archive_reaches_outside_backfill(tree, {owner}):
                        continue
                found.append(f'{label} decodes parts[3] == "quick"')
    return found


def _w6_archive_b11_git_grep_findings(root: Path) -> list[str]:
    """AT-B11: ``git grep`` for a ``node: `` header in ``oc_export.py``, the retired live node lookup."""
    path = Path(root) / "oc_export.py"
    if not path.is_file():
        return []
    found: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        strings = _w6_archive_call_strings(node)
        if "grep" in strings and any("node:" in value for value in strings):
            found.append(f'oc_export.py:{node.lineno} git grep "node: "')
    return found


def _w6_archive_b11_desk_ls_files_findings(root: Path) -> list[str]:
    """AT-B11: ``git ls-files`` for a program ``CARD.md`` in ``oc_desk.py``, the retired path scan."""
    path = Path(root) / "oc_desk.py"
    if not path.is_file():
        return []
    found: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        strings = _w6_archive_call_strings(node)
        if "ls-files" in strings and any("CARD.md" in value for value in strings):
            found.append(f"oc_desk.py:{node.lineno} git ls-files CARD.md")
    return found


def _w6_archive_b11_parse_header_findings(root: Path) -> list[str]:
    """AT-B11: ``parse_header`` outside its one home; a live call belongs to the one-time backfill alone."""
    found: list[str] = []
    for path in _w2c_production_python(Path(root)):
        if path.name == "oc_export_layout.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owners = _w2c_owners(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(alias.name == "parse_header" for alias in node.names):
                if path.name != "oc_export_manifest.py":
                    found.append(f"{path.name}:{node.lineno} imports parse_header")
            elif isinstance(node, ast.Call) and (
                    isinstance(node.func, ast.Name) and node.func.id == "parse_header"
                    or isinstance(node.func, ast.Attribute) and node.func.attr == "parse_header"):
                if path.name != "oc_export_manifest.py":
                    found.append(f"{path.name}:{node.lineno} calls parse_header")
                elif _w6_archive_reaches_outside_backfill(tree, {owners.get(id(node), "<module>")}):
                    found.append(f"{path.name}:{node.lineno} calls parse_header outside backfill_from_git")
    return found


def _w6_archive_b12_l3_path_regex_findings(root: Path) -> list[str]:
    """AT-B12: ``program_of`` or an ``--AP--`` folder regex in ``memory/l3_nexus.py``, the retired path decode."""
    path = Path(root) / "memory" / "l3_nexus.py"
    if not path.is_file():
        return []
    found: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = _w2c_docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "program_of":
            found.append(f"memory/l3_nexus.py:{node.lineno} defines program_of")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings \
                and _B12_PATH_REGEX.search(node.value):
            found.append(f"memory/l3_nexus.py:{node.lineno} carries an --AP-- folder regex")
    return found


def _w6_archive_b12_uppercase_manager_role_findings(root: Path) -> list[str]:
    """AT-B12: an uppercase ``'Manager'`` archive role in ``oc_history.py`` / ``memory/l1_history.py``.

    Archive roles are the closed lowercase vocabulary after v3. ``memory/manager_turns.py`` is deliberately never
    scanned: its live host catalog select keeps the cards' own ``'Manager'`` spelling.
    """
    found: list[str] = []
    for path in (Path(root) / "oc_history.py", Path(root) / "memory" / "l1_history.py"):
        if not path.is_file():
            continue
        label = path.relative_to(Path(root)).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _w2c_docstrings(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings):
                continue
            value = node.value
            if value == "Manager" or _B12_SQL_MANAGER_ROLE.search(value) or _B12_SQL_LOWER_ROLE.search(value):
                found.append(f"{label}:{node.lineno} writes or queries an uppercase archive role")
    return found


def _w6_archive_live_manager_role_select(scripts: Path) -> list[int]:
    """The live host catalog's own select must keep ``role="Manager"``, never banned or lowercased."""
    path = Path(scripts) / "memory" / "manager_turns.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        if name != "antigravity_list":
            continue
        if any(keyword.arg == "role" and isinstance(keyword.value, ast.Constant)
               and keyword.value.value == "Manager" for keyword in node.keywords):
            found.append(node.lineno)
    return found


def test_w6_archive_at_b10_no_quick_folder_or_parts3_path_decoding(tmp_path):
    """AT-B10: no ``is_quick_folder`` or live ``parts[3] == "quick"``; a backfill-only decode stays and planted
    uses bite."""
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "oc_export_manifest.py").write_text(
        "def _unit_folder_of(path):\n"
        "    parts = path.split('/')\n"
        "    if len(parts) >= 6 and parts[3] == 'quick':\n"
        "        return '/'.join(parts[:5])\n"
        "    return None\n"
        "\n"
        "\n"
        "def backfill_from_git(repo):\n"
        "    return _unit_folder_of('programs/2026/12/quick/08--AB12--x/a.md')\n",
        encoding="utf-8")
    assert _w6_archive_b10_quick_path_findings(clean) == []

    planted_a = tmp_path / "planted-a"
    planted_a.mkdir()
    (planted_a / "oc_export.py").write_text(
        "def prepare(self, folder):\n"
        "    return L.is_quick_folder(folder) or folder.split('/')[3] == 'quick'\n",
        encoding="utf-8")
    findings = _w6_archive_b10_quick_path_findings(planted_a)
    assert len(findings) == 2
    assert any("is_quick_folder" in finding for finding in findings)
    assert any('parts[3] == "quick"' in finding for finding in findings)

    planted_b = tmp_path / "planted-b"
    planted_b.mkdir()
    (planted_b / "oc_export_layout.py").write_text(
        "def is_quick_folder(folder):\n"
        "    return 'quick' in folder\n",
        encoding="utf-8")
    assert _w6_archive_b10_quick_path_findings(planted_b) == [
        "oc_export_layout.py:1 defines is_quick_folder"]

    planted_c = tmp_path / "planted-c"
    planted_c.mkdir()
    (planted_c / "oc_export_manifest.py").write_text(
        "def _helper(path):\n"
        "    parts = path.split('/')\n"
        "    return parts[3] == 'quick'\n"
        "\n"
        "\n"
        "def load_index_manifest(repo):\n"
        "    return _helper('programs/2026/12/quick/01--AB12--x/a.md')\n",
        encoding="utf-8")
    findings = _w6_archive_b10_quick_path_findings(planted_c)
    assert len(findings) == 1 and findings[0].startswith("oc_export_manifest.py:3 ")

    # The repository: no retired quick-folder decode in any oc_export*.py.
    assert _w6_archive_b10_quick_path_findings(SCRIPTS) == []


def test_w6_archive_at_b11_no_git_grep_ls_files_card_or_live_parse_header(tmp_path):
    """AT-B11: no live ``git grep "node: "``, ``git ls-files ... CARD.md`` or live ``parse_header``; planted uses
    bite and a backfill-only header read stays."""
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "oc_export_manifest.py").write_text(
        "def _header(text):\n"
        "    return L.parse_header(text or '')\n"
        "\n"
        "\n"
        "def _backfill_unit(repo):\n"
        "    return _header(repo.show('CARD.md'))\n"
        "\n"
        "\n"
        "def backfill_from_git(repo):\n"
        "    return _backfill_unit(repo)\n",
        encoding="utf-8")
    assert _w6_archive_b11_parse_header_findings(clean) == []
    assert _w6_archive_b11_git_grep_findings(clean) == []
    assert _w6_archive_b11_desk_ls_files_findings(clean) == []

    planted_grep = tmp_path / "planted-grep"
    planted_grep.mkdir()
    (planted_grep / "oc_export.py").write_text(
        "def journaled_removals(self, nid):\n"
        "    return self.repo.git('grep', '-l', '-F', '-e', f'node: {nid}', '--', 'file.md')\n",
        encoding="utf-8")
    assert _w6_archive_b11_git_grep_findings(planted_grep) == ['oc_export.py:2 git grep "node: "']

    planted_desk = tmp_path / "planted-desk"
    planted_desk.mkdir()
    (planted_desk / "oc_desk.py").write_text(
        "def proxy_context(cfg, core):\n"
        "    return git(cfg['nexus_data'], 'ls-files', '--', f'programs/**/*--{core}--*/CARD.md')\n",
        encoding="utf-8")
    assert _w6_archive_b11_desk_ls_files_findings(planted_desk) == ["oc_desk.py:2 git ls-files CARD.md"]

    planted_header = tmp_path / "planted-header"
    planted_header.mkdir()
    (planted_header / "oc_other.py").write_text(
        "from oc_export_layout import parse_header\n"
        "VALUE = parse_header('node: x')\n",
        encoding="utf-8")
    (planted_header / "oc_export_manifest.py").write_text(
        "def _header(text):\n"
        "    return L.parse_header(text or '')\n"
        "\n"
        "\n"
        "def load_unit_manifest(repo, folder):\n"
        "    return _header(folder)\n",
        encoding="utf-8")
    findings = _w6_archive_b11_parse_header_findings(planted_header)
    assert "oc_other.py:1 imports parse_header" in findings
    assert "oc_other.py:2 calls parse_header" in findings
    assert any(finding.startswith("oc_export_manifest.py:2 calls parse_header outside") for finding in findings)

    # The repository: no live git grep header lookup, no ls-files card scan, no live parse_header call.
    assert _w6_archive_b11_git_grep_findings(SCRIPTS) == []
    assert _w6_archive_b11_desk_ls_files_findings(SCRIPTS) == []
    assert _w6_archive_b11_parse_header_findings(SCRIPTS) == []


def test_w6_archive_at_b12_no_l3_path_regex_or_uppercase_archive_manager_role(tmp_path):
    """AT-B12: planted archive violations bite; live Neon Manager inventory uses Room after the W6 cutover."""
    planted_l3 = tmp_path / "planted-l3"
    (planted_l3 / "memory").mkdir(parents=True)
    (planted_l3 / "memory" / "l3_nexus.py").write_text(
        "import re\n"
        "\n"
        "\n"
        "def program_of(path):\n"
        "    return re.search(r\"/\\d{2}--([A-Z0-9]{4,8})--\", path)\n",
        encoding="utf-8")
    findings = _w6_archive_b12_l3_path_regex_findings(planted_l3)
    assert len(findings) == 2
    assert any("program_of" in finding for finding in findings)
    assert any("--AP--" in finding for finding in findings)

    planted_history = tmp_path / "planted-history"
    (planted_history / "memory").mkdir(parents=True)
    (planted_history / "oc_history.py").write_text(
        "def save():\n"
        "    return {'role': 'Manager'}, \"UPDATE sessions SET role='Manager'\"\n",
        encoding="utf-8")
    assert len(_w6_archive_b12_uppercase_manager_role_findings(planted_history)) == 2

    planted_lower = tmp_path / "planted-lower"
    (planted_lower / "memory").mkdir(parents=True)
    (planted_lower / "memory" / "l1_history.py").write_text(
        "SQL = \"SELECT * FROM sessions s WHERE lower(s.role)='manager'\"\n",
        encoding="utf-8")
    assert _w6_archive_b12_uppercase_manager_role_findings(planted_lower) == [
        "memory/l1_history.py:1 writes or queries an uppercase archive role"]

    planted_turns = tmp_path / "planted-manager-turns"
    (planted_turns / "memory").mkdir(parents=True)
    (planted_turns / "memory" / "manager_turns.py").write_text(
        "def rows(sources):\n"
        "    return sources.antigravity_list(role=\"Manager\")\n",
        encoding="utf-8")
    assert all("manager_turns.py" not in finding
               for finding in _w6_archive_b12_uppercase_manager_role_findings(planted_turns))

    # The archive rule still distinguishes an upstream host enum, but memory no longer calls that retired reader.
    assert _w6_archive_b12_l3_path_regex_findings(SCRIPTS) == []
    assert _w6_archive_b12_uppercase_manager_role_findings(SCRIPTS) == []
    assert _w6_archive_live_manager_role_select(SCRIPTS) == []
    manager_source = (SCRIPTS / "memory" / "manager_turns.py").read_text(encoding="utf-8")

    def room_manager_inventory(source):
        tree = ast.parse(source)
        owner = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                     and node.name == "AntigravityLive")
        method = next(node for node in owner.body if isinstance(node, ast.FunctionDef)
                      and node.name == "conversations")
        return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr == "sessions"
                   and {keyword.arg: keyword.value.value for keyword in node.keywords
                        if isinstance(keyword.value, ast.Constant)}.items()
                   >= {"backend": "antigravity", "kind": "manager"}.items()
                   for node in ast.walk(method))

    assert room_manager_inventory(manager_source)
    assert not room_manager_inventory(manager_source.replace('kind="manager"', 'kind="worker"'))


# ------------------------------------------------------------------ W6-Engine-Typed P8 ([ap:L7WER9] rev 6 §9): C23


W6_JSON_BACKFILL_HOMES = {
    "scripts/engine/store.py": frozenset({"ENGINE_SCHEMA"}),
    "scripts/engine/meta/index.py": frozenset({"SCHEMA"}),
}
W6_SENSITIVITY_MIGRATOR = "scripts/engine/meta/typed_migrate.py"
W6_SEATS_DELIVERIES_HOMES = frozenset({
    "scripts/engine/store.py",               # RETIRED_TABLES: the one constant that still names it
    "scripts/engine/msg/cutover.py",         # the one-time importer's historical constants
    "scripts/engine/meta/typed_migrate.py",  # the cutover closure gate that proves it stayed retired
})
W6_PROG_RECORD_EXCLUSIONS = ("boom_run", "conductor_state", "record_home")
W6_GRILL_NOTE_HOMES = frozenset({"scripts/memory/formats.py", "scripts/engine/desk/migrate.py"})
W6_QUICK_POLICY_HOMES = frozenset({
    "scripts/oc_common.py",                  # the one definition
    "scripts/engine/meta/typed_migrate.py",  # the one-time cutover's legacy import
    "scripts/oc_archive_alerts.py", "scripts/oc_archive_daily.py", "scripts/oc_export.py",   # W7-Backup-Archive
})
W6_PAUSE_RECORD_HOMES = frozenset({
    "scripts/engine/meta/rules.py",          # the one definition
    "scripts/engine/meta/typed_migrate.py",  # the cutover's legacy read
    "scripts/oc_records_check.py",           # the strict check / drift reader
})
W6_CONDUCTOR_PAGE_FILES = ("engine/switchboard/conductor_forks.py", "conductor_fork_return.py", "oc_seat.py")
W6_ADMISSION_ARGV = ("--parent-seat", "--helper", "--model")


def _w6_rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _w6_prose(tree) -> set:
    """The ``id()`` of every docstring constant: prose, never an executable reference."""
    prose = set()
    for parent in ast.walk(tree):
        if not isinstance(parent, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        first = parent.body[0] if parent.body else None
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            prose.add(id(first.value))
    return prose


def _w6_prose_free_constants(tree):
    prose = _w6_prose(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            yield node


def _w6_enclosing_assignment(node, parents) -> str:
    """The name of the nearest enclosing ``NAME = …`` / ``NAME: T = …``, else ``""``."""
    current = parents.get(id(node))
    while current is not None:
        if isinstance(current, ast.Assign):
            names = [target.id for target in current.targets if isinstance(target, ast.Name)]
            return names[0] if names else ""
        if isinstance(current, ast.AnnAssign) and isinstance(current.target, ast.Name):
            return current.target.id
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            return ""
        current = parents.get(id(current))
    return ""


def w6_engine_sql_json_extract(scripts: Path) -> list[str]:
    """W6-G1: no SQL ``json_extract`` under ``scripts/engine/`` outside the two one-time schema backfills."""
    found = []
    for path in python_files(scripts / "engine"):
        rel = _w6_rel(path, scripts.parent)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = _w4e_parents(tree)
        allowed = W6_JSON_BACKFILL_HOMES.get(rel, frozenset())
        for node in _w6_prose_free_constants(tree):
            if "json_extract" not in node.value.lower():
                continue
            if _w6_enclosing_assignment(node, parents) in allowed:
                continue
            found.append(f"{rel}:{node.lineno} SQL json_extract")
    return sorted(found)


def w6_no_chinese_programs(repo: Path) -> list[str]:
    """W6-G2: ``NO_CHINESE_PROGRAMS`` is deleted from production code; durable ``meta_program_truth`` replaced it."""
    found = []
    for path in _w4e_production_files(repo):
        rel = _w6_rel(path, repo)
        if rel == W6_SENSITIVITY_MIGRATOR:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "NO_CHINESE_PROGRAMS":
                found.append(f"{rel}:{node.lineno} names NO_CHINESE_PROGRAMS")
            elif isinstance(node, ast.Attribute) and node.attr == "NO_CHINESE_PROGRAMS":
                found.append(f"{rel}:{node.lineno} names NO_CHINESE_PROGRAMS")
            elif isinstance(node, ast.ImportFrom) and any(a.name == "NO_CHINESE_PROGRAMS" for a in node.names):
                found.append(f"{rel}:{node.lineno} imports NO_CHINESE_PROGRAMS")
        for node in _w6_prose_free_constants(tree):
            if "NO_CHINESE_PROGRAMS" in node.value:
                found.append(f"{rel}:{node.lineno} names NO_CHINESE_PROGRAMS")
    return sorted(found)


def w6_seats_deliveries_retired(repo: Path) -> list[str]:
    """W6-G3: ``seats_deliveries`` never returns to production code outside the closed retirement allowlist."""
    found = []
    for path in _w4e_production_files(repo):
        rel = _w6_rel(path, repo)
        if rel in W6_SEATS_DELIVERIES_HOMES:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and "seats_deliveries" in node.id:
                found.append(f"{rel}:{node.lineno} names {node.id}")
            elif isinstance(node, ast.Attribute) and "seats_deliveries" in node.attr:
                found.append(f"{rel}:{node.lineno} names {node.attr}")
        for node in _w6_prose_free_constants(tree):
            if "seats_deliveries" in node.value:
                found.append(f"{rel}:{node.lineno} names seats_deliveries")
    return sorted(found)


def w6_prog_records_exclusions(scripts: Path) -> list[str]:
    """W6-G4: ``prog_records`` admits none of the three retired record kinds."""
    path = scripts / "engine" / "prog" / "schema.py"
    if not path.exists():
        return []
    rel = _w6_rel(path, scripts.parent)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in W6_PROG_RECORD_EXCLUSIONS:
            found.append(f"{rel}:{node.lineno} names {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr in W6_PROG_RECORD_EXCLUSIONS:
            found.append(f"{rel}:{node.lineno} names {node.attr}")
    for node in _w6_prose_free_constants(tree):
        for name in W6_PROG_RECORD_EXCLUSIONS:
            if name in node.value:
                found.append(f"{rel}:{node.lineno} names {name}")
    return sorted(found)


def w6_parse_grill_note_quarantined(repo: Path) -> list[str]:
    """W6-G5: ``parse_grill_note`` is reachable only from its formatter and the historical Desk importer."""
    found = []
    for path in _w4e_production_files(repo):
        rel = _w6_rel(path, repo)
        if rel in W6_GRILL_NOTE_HOMES:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "parse_grill_note":
                found.append(f"{rel}:{node.lineno} names parse_grill_note")
            elif isinstance(node, ast.Attribute) and node.attr == "parse_grill_note":
                found.append(f"{rel}:{node.lineno} names parse_grill_note")
            elif isinstance(node, ast.ImportFrom) and any(a.name == "parse_grill_note" for a in node.names):
                found.append(f"{rel}:{node.lineno} imports parse_grill_note")
    return sorted(found)


def w6_optimizer_support_title_deleted(repo: Path) -> list[str]:
    """W6-G6: ``oc_optimizer`` classifies on ``assignment_purpose``; no support-title regex survives."""
    rel = "scripts/oc_optimizer.py"
    path = repo / "scripts" / "oc_optimizer.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "_is_support_title":
            found.append(f"{rel}:{node.lineno} names _is_support_title")
        elif isinstance(node, ast.Attribute) and node.attr == "_is_support_title":
            found.append(f"{rel}:{node.lineno} names _is_support_title")
    for node in _w6_prose_free_constants(tree):
        if "^SUPPORT" in node.value:
            found.append(f"{rel}:{node.lineno} holds the ^SUPPORT regex")
    return sorted(found)


def w6_seats_watch_query_deleted(scripts: Path) -> list[str]:
    """W6-G7: no ``seats_findings … LIKE`` scan and no ``startswith('workflowy')`` in ``engine/seats/``."""
    found = []
    for path in python_files(scripts / "engine" / "seats"):
        rel = _w6_rel(path, scripts.parent)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in _w6_prose_free_constants(tree):
            if "seats_findings" in node.value and re.search(r"\bLIKE\b", node.value, re.IGNORECASE):
                found.append(f"{rel}:{node.lineno} scans seats_findings with LIKE")
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "startswith" and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                    and node.args[0].value.startswith("workflowy")):
                found.append(f"{rel}:{node.lineno} tests startswith('workflowy')")
    return sorted(found)


def w6_conductor_page_and_admission_argv_deleted(scripts: Path) -> list[str]:
    """W6-G8: the ``CONDUCTOR PAGE`` line and the admission argv sniff are gone."""
    found = []
    for rel in W6_CONDUCTOR_PAGE_FILES:
        path = scripts / rel
        if not path.exists():
            continue
        for node in _w6_prose_free_constants(ast.parse(path.read_text(encoding="utf-8"))):
            if "CONDUCTOR PAGE" in node.value:
                found.append(f"scripts/{rel}:{node.lineno} writes CONDUCTOR PAGE")
    admission = scripts / "engine" / "switchboard" / "admission.py"
    if admission.exists():
        for node in _w6_prose_free_constants(ast.parse(admission.read_text(encoding="utf-8"))):
            for flag in W6_ADMISSION_ARGV:
                if flag in node.value:
                    found.append(f"scripts/engine/switchboard/admission.py:{node.lineno} sniffs {flag}")
    return sorted(found)


def w6_quick_policy_and_pause_record_allowlist(repo: Path) -> list[str]:
    """W6-G9: ``quick_policy`` and ``rules.pause_record`` are read only by their closed allowlists."""
    found = []
    for path in _w4e_production_files(repo):
        rel = _w6_rel(path, repo)
        quick_allowed, pause_allowed = rel in W6_QUICK_POLICY_HOMES, rel in W6_PAUSE_RECORD_HOMES
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                called = (func.id if isinstance(func, ast.Name)
                          else func.attr if isinstance(func, ast.Attribute) else "")
                if called == "quick_policy" and not quick_allowed:
                    found.append(f"{rel}:{node.lineno} calls quick_policy")
                if called == "pause_record" and not pause_allowed:
                    found.append(f"{rel}:{node.lineno} calls pause_record")
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "quick_policy" and not quick_allowed:
                        found.append(f"{rel}:{node.lineno} imports quick_policy")
                    if alias.name == "pause_record" and not pause_allowed:
                        found.append(f"{rel}:{node.lineno} imports pause_record")
    return sorted(found)


def w6_no_shadow_meta_columns(repo: Path) -> list[str]:
    """W6-G10: no ``meta_programs.profile`` column, no ``leg_status`` SQL column, no ``meta_cursors.cursor_state``."""
    found = []
    for path in python_files(repo / "scripts" / "engine" / "meta"):
        rel = _w6_rel(path, repo)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in _w6_prose_free_constants(tree):
            if re.search(r"\bADD COLUMN\s+profile\b", node.value, re.IGNORECASE):
                found.append(f"{rel}:{node.lineno} adds a profile column")
            if "leg_status" in node.value and rel in ("scripts/engine/meta/index.py",
                                                     "scripts/engine/meta/__init__.py"):
                found.append(f"{rel}:{node.lineno} names leg_status in SQL")
            if "cursor_state" in node.value:
                found.append(f"{rel}:{node.lineno} names cursor_state")
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "cursor_state":
                found.append(f"{rel}:{node.lineno} names cursor_state")
            elif isinstance(node, ast.Attribute) and node.attr == "cursor_state":
                found.append(f"{rel}:{node.lineno} names cursor_state")
    return sorted(found)


def test_w6_g1_zero_sql_json_extract_outside_the_two_backfills(tmp_path):
    assert w6_engine_sql_json_extract(SCRIPTS) == []
    meta = tmp_path / "scripts" / "engine" / "meta"
    meta.mkdir(parents=True)
    path = meta / "planted.py"
    path.write_text("SQL = \"SELECT json_extract(body, '$.kind') FROM prog_records\"\n", encoding="utf-8")
    assert w6_engine_sql_json_extract(tmp_path / "scripts") == [
        "scripts/engine/meta/planted.py:1 SQL json_extract"]
    path.write_text("\"\"\"A docstring may still say json_extract.\"\"\"\nSQL = 'SELECT 1'\n", encoding="utf-8")
    assert w6_engine_sql_json_extract(tmp_path / "scripts") == []       # prose is not SQL


def test_w6_g2_no_chinese_programs_deleted(tmp_path):
    assert w6_no_chinese_programs(REPO) == []
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    path = scripts / "oc_planted.py"
    path.write_text("from oc_view_research import NO_CHINESE_PROGRAMS\n"
                    "SWARM = NO_CHINESE_PROGRAMS['SWSMP1']\n", encoding="utf-8")
    found = w6_no_chinese_programs(tmp_path)
    assert [line for line in found if "imports NO_CHINESE_PROGRAMS" in line], found
    assert [line for line in found if "names NO_CHINESE_PROGRAMS" in line], found
    path.write_text("\"\"\"oc_view_research.NO_CHINESE_PROGRAMS is gone.\"\"\"\nSWARM = '8b4e2f91'\n",
                    encoding="utf-8")
    assert w6_no_chinese_programs(tmp_path) == []                       # prose is not a reference


def test_w6_g3_seats_deliveries_never_resurrected(tmp_path):
    assert w6_seats_deliveries_retired(REPO) == []
    seats = tmp_path / "scripts" / "engine" / "seats"
    seats.mkdir(parents=True)
    path = seats / "planted.py"
    path.write_text("SQL = 'SELECT * FROM seats_deliveries WHERE state=?'\n", encoding="utf-8")
    assert w6_seats_deliveries_retired(tmp_path) == [
        "scripts/engine/seats/planted.py:1 names seats_deliveries"]
    path.write_text("\"\"\"seats_deliveries is retired.\"\"\"\nSQL = 'SELECT 1'\n", encoding="utf-8")
    assert w6_seats_deliveries_retired(tmp_path) == []                  # prose is not a reference


def test_w6_g4_prog_records_admits_none_of_the_three_retired_kinds(tmp_path):
    assert w6_prog_records_exclusions(SCRIPTS) == []
    schema = tmp_path / "scripts" / "engine" / "prog"
    schema.mkdir(parents=True)
    path = schema / "schema.py"
    path.write_text("RECORD_KINDS = ('pause',)\n", encoding="utf-8")
    assert w6_prog_records_exclusions(tmp_path / "scripts") == []
    path.write_text("RECORD_KINDS = ('pause', 'boom_run', 'conductor_state', 'record_home')\n", encoding="utf-8")
    found = w6_prog_records_exclusions(tmp_path / "scripts")
    assert sorted({line.rsplit(" ", 1)[-1] for line in found}) == [
        "boom_run", "conductor_state", "record_home"], found


def test_w6_g5_parse_grill_note_quarantined(tmp_path):
    assert w6_parse_grill_note_quarantined(REPO) == []
    seats = tmp_path / "scripts" / "engine" / "seats"
    seats.mkdir(parents=True)
    (seats / "planted.py").write_text(
        "def f(formats, line):\n    return formats.parse_grill_note(line)\n", encoding="utf-8")
    assert w6_parse_grill_note_quarantined(tmp_path) == [
        "scripts/engine/seats/planted.py:2 names parse_grill_note"]


def test_w6_g6_optimizer_support_title_deleted(tmp_path):
    assert w6_optimizer_support_title_deleted(REPO) == []
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    path = scripts / "oc_optimizer.py"
    path.write_text("PATTERN = '^SUPPORT\\b'\n", encoding="utf-8")
    assert w6_optimizer_support_title_deleted(tmp_path) == [
        "scripts/oc_optimizer.py:1 holds the ^SUPPORT regex"]
    path.write_text("def f(name):\n    return _is_support_title(name)\n", encoding="utf-8")
    assert w6_optimizer_support_title_deleted(tmp_path) == [
        "scripts/oc_optimizer.py:2 names _is_support_title"]


def test_w6_g7_no_seats_findings_like_or_workflowy_prefix(tmp_path):
    assert w6_seats_watch_query_deleted(SCRIPTS) == []
    seats = tmp_path / "scripts" / "engine" / "seats"
    seats.mkdir(parents=True)
    path = seats / "planted.py"
    path.write_text("SQL = 'SELECT * FROM seats_findings WHERE key LIKE ?'\n", encoding="utf-8")
    assert w6_seats_watch_query_deleted(tmp_path / "scripts") == [
        "scripts/engine/seats/planted.py:1 scans seats_findings with LIKE"]
    path.write_text("def f(note):\n    return note.startswith('workflowy')\n", encoding="utf-8")
    assert w6_seats_watch_query_deleted(tmp_path / "scripts") == [
        "scripts/engine/seats/planted.py:2 tests startswith('workflowy')"]


def test_w6_g8_no_conductor_page_line_and_no_admission_argv_sniff(tmp_path):
    assert w6_conductor_page_and_admission_argv_deleted(SCRIPTS) == []
    switchboard = tmp_path / "scripts" / "engine" / "switchboard"
    switchboard.mkdir(parents=True)
    forks = switchboard / "conductor_forks.py"
    forks.write_text("LINE = 'CONDUCTOR PAGE · [ap:PAGE]'\n", encoding="utf-8")
    assert w6_conductor_page_and_admission_argv_deleted(tmp_path / "scripts") == [
        "scripts/engine/switchboard/conductor_forks.py:1 writes CONDUCTOR PAGE"]
    forks.write_text("LINE = 'fork'\n", encoding="utf-8")
    (switchboard / "admission.py").write_text(
        "FLAGS = ('--parent-seat', '--helper', '--model')\n", encoding="utf-8")
    found = w6_conductor_page_and_admission_argv_deleted(tmp_path / "scripts")
    assert len(found) == 3 and all("sniffs --" in line for line in found), found


def test_w6_g9_quick_policy_and_pause_record_closed_allowlists(tmp_path):
    assert w6_quick_policy_and_pause_record_allowlist(REPO) == []
    scripts = tmp_path / "scripts"
    meta = scripts / "engine" / "meta"
    meta.mkdir(parents=True)
    (scripts / "oc_common.py").write_text("def quick_policy(note):\n    return None\n", encoding="utf-8")
    (meta / "typed_migrate.py").write_text(
        "from oc_common import quick_policy\nQUICK = quick_policy('x')\n", encoding="utf-8")
    assert w6_quick_policy_and_pause_record_allowlist(tmp_path) == []     # the sanctioned homes
    planted = meta / "planted.py"
    planted.write_text("from oc_common import quick_policy\n\n\ndef f(note):\n    return quick_policy(note)\n",
                       encoding="utf-8")
    found = w6_quick_policy_and_pause_record_allowlist(tmp_path)
    assert "scripts/engine/meta/planted.py:1 imports quick_policy" in found, found
    assert "scripts/engine/meta/planted.py:5 calls quick_policy" in found, found
    planted.write_text("def f(rules, note):\n    return rules.pause_record(note)\n", encoding="utf-8")
    assert w6_quick_policy_and_pause_record_allowlist(tmp_path) == [
        "scripts/engine/meta/planted.py:2 calls pause_record"]
    # W6-Engine-Typed Guard #9: the two retired live pause readers are OUTSIDE the closed allowlist, so a
    # `rules.pause_record` that creeps back into either one is reported.
    for rel, path in (("scripts/engine/meta/__init__.py", meta / "__init__.py"),
                      ("scripts/oc_seal_status.py", scripts / "oc_seal_status.py")):
        path.write_text("def f(rules, note):\n    return rules.pause_record(note)\n", encoding="utf-8")
        found = w6_quick_policy_and_pause_record_allowlist(tmp_path)
        assert f"{rel}:2 calls pause_record" in found, found
        path.unlink()


def test_w6_g10_no_shadow_meta_columns(tmp_path):
    assert w6_no_shadow_meta_columns(REPO) == []
    meta = tmp_path / "scripts" / "engine" / "meta"
    meta.mkdir(parents=True)
    path = meta / "index.py"
    path.write_text("STEPS = ('ALTER TABLE meta_programs ADD COLUMN profile TEXT',)\n", encoding="utf-8")
    assert w6_no_shadow_meta_columns(tmp_path) == ["scripts/engine/meta/index.py:1 adds a profile column"]
    path.write_text("SQL = 'SELECT leg_status FROM meta_legs'\n", encoding="utf-8")
    assert w6_no_shadow_meta_columns(tmp_path) == ["scripts/engine/meta/index.py:1 names leg_status in SQL"]
    path.write_text("SQL = 'SELECT cursor_state FROM meta_cursors'\n", encoding="utf-8")
    assert w6_no_shadow_meta_columns(tmp_path) == ["scripts/engine/meta/index.py:1 names cursor_state"]


def w6_p7b_private_role_tables(scripts: Path) -> list[str]:
    """G11 / LG-233: Meta delegates all structured role words and labels to the sole stamp registry."""
    path = scripts / "engine" / "meta" / "rules.py"
    return [f"scripts/engine/meta/rules.py:{n} names {word}"
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            for word in ("LEDGER_ROWS", "ROLE_NAMES") if re.search(r"\b" + word + r"\b", line)]


def w6_p7b_room_lifecycle_bridge(scripts: Path) -> list[str]:
    """G12 / LG-113: Room.session never overrides the canonical state using its own process-state bridge."""
    path = scripts / "engine" / "room.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    room = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Room")
    method = next(node for node in room.body if isinstance(node, ast.FunctionDef) and node.name == "session")
    found = []
    for node in ast.walk(method):
        if isinstance(node, ast.Constant) and node.value == "process_state":
            found.append(f"room.py:{node.lineno} reads a private lifecycle witness")
        if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
                and isinstance(node.slice, ast.Constant) and node.slice.value == "state"):
            found.append(f"room.py:{node.lineno} overrides canonical lifecycle")
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "update"
                and any(key.arg == "state" for key in node.keywords)):
            found.append(f"room.py:{node.lineno} overrides canonical lifecycle")
    return found


def w6_p7b_generation_authority(repo: Path) -> list[str]:
    """G13 / LG-149: typed Room generation wins, and pre-card double/birth stubs keep generation unknown."""
    found = []
    live_path = repo / "transcription-pane" / "claude_live.py"
    tree = ast.parse(live_path.read_text(encoding="utf-8"))
    method = next(node for node in ast.walk(tree)
                  if isinstance(node, ast.FunctionDef) and node.name == "_merge_room_host")
    parents = _w4e_parents(method)
    assignments = [node for node in ast.walk(method) if isinstance(node, ast.Assign)]
    raw = [node for node in assignments if any(isinstance(target, ast.Name) and target.id == "raw_gen"
                                               for target in node.targets)]
    expected_read = ast.dump(ast.parse("room_item.get('generation')", mode="eval").body)
    if len(raw) != 1 or ast.dump(raw[0].value) != expected_read:
        found.append("claude_live.py: Room generation is not the authoritative read")
    writes = sorted((node for node in assignments if any(
        isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id == "out"
        and isinstance(target.slice, ast.Constant) and target.slice.value == "generation"
        for target in node.targets)), key=lambda node: node.lineno)
    if not writes or not isinstance(writes[-1].value, ast.Name) or writes[-1].value.id != "raw_gen":
        found.append("claude_live.py: host overrides Room generation")
    else:
        parent = parents.get(id(writes[-1]))
        expected_gate = ast.dump(ast.parse("type(raw_gen) is int and not isinstance(raw_gen, bool)", mode="eval").body)
        if not isinstance(parent, ast.If) or ast.dump(parent.test) != expected_gate:
            found.append("claude_live.py: host conditions override typed Room generation")
    feed_path = repo / "scripts" / "engine" / "meta" / "feeds.py"
    tree = ast.parse(feed_path.read_text(encoding="utf-8"))
    stub = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "double_card")
    defaults = dict(zip([arg.arg for arg in stub.args.kwonlyargs], stub.args.kw_defaults))
    if not isinstance(defaults.get("generation"), ast.Constant) or defaults["generation"].value is not None:
        found.append("feeds.py: pre-card birth stub invents a generation")
    generations = [key.value for node in ast.walk(stub) if isinstance(node, ast.Call)
                   for key in node.keywords if key.arg == "generation"]
    expected_value = ast.dump(ast.parse("generation if type(generation) is int else None", mode="eval").body)
    if len(generations) != 1 or ast.dump(generations[0]) != expected_value:
        found.append("feeds.py: pre-card birth stub does not preserve unknown generation")
    return found


def test_w6_p7b_g11_private_role_tables_deleted_and_planted_violation_bites(tmp_path):
    assert w6_p7b_private_role_tables(SCRIPTS) == []
    meta = tmp_path / "engine" / "meta"
    meta.mkdir(parents=True)
    (meta / "rules.py").write_text("LEDGER_ROWS = {}\nROLE_NAMES = frozenset()\n", encoding="utf-8")
    assert w6_p7b_private_role_tables(tmp_path) == [
        "scripts/engine/meta/rules.py:1 names LEDGER_ROWS", "scripts/engine/meta/rules.py:2 names ROLE_NAMES"]


def test_w6_p7b_g12_lifecycle_bridge_deleted_and_planted_violation_bites(tmp_path):
    assert w6_p7b_room_lifecycle_bridge(SCRIPTS) == []
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "room.py").write_text(
        "class Room:\n    def session(self, data):\n"
        "        if data.get('process_state') in ('alive', 'draining'):\n"
        "            data['state'] = 'open'\n", encoding="utf-8")
    assert len(w6_p7b_room_lifecycle_bridge(tmp_path)) == 2
    (engine / "room.py").write_text(
        "class Room:\n    def session(self, data):\n        data.update(state='open')\n", encoding="utf-8")
    assert w6_p7b_room_lifecycle_bridge(tmp_path) == ["room.py:3 overrides canonical lifecycle"]


def test_w6_p7b_g13_generation_authority_and_birth_stub_planted_violations_bite(tmp_path):
    assert w6_p7b_generation_authority(REPO) == []
    live = tmp_path / "transcription-pane" / "claude_live.py"
    feed = tmp_path / "scripts" / "engine" / "meta" / "feeds.py"
    live.parent.mkdir(parents=True)
    feed.parent.mkdir(parents=True)
    live_source = (REPO / "transcription-pane" / "claude_live.py").read_text(encoding="utf-8")
    feed_source = (ENGINE / "meta" / "feeds.py").read_text(encoding="utf-8")
    live.write_text(live_source, encoding="utf-8")
    feed.write_text(feed_source, encoding="utf-8")
    assert w6_p7b_generation_authority(tmp_path) == []
    live.write_text(live_source.replace("out['generation'] = raw_gen",
                                       "out['generation'] = host_rec.get('generation')"), encoding="utf-8")
    assert "claude_live.py: host overrides Room generation" in w6_p7b_generation_authority(tmp_path)
    live.write_text(live_source.replace("type(raw_gen) is int and not isinstance(raw_gen, bool)",
                                       "type(raw_gen) is int and raw_gen > out.get('generation', 0)"),
                    encoding="utf-8")
    assert "claude_live.py: host conditions override typed Room generation" in w6_p7b_generation_authority(tmp_path)
    live.write_text(live_source, encoding="utf-8")
    feed.write_text(feed_source.replace("generation=None, native_id=None", "generation=0, native_id=None"),
                    encoding="utf-8")
    assert "feeds.py: pre-card birth stub invents a generation" in w6_p7b_generation_authority(tmp_path)
    feed.write_text(feed_source.replace("generation=generation if type(generation) is int else None",
                                       "generation=generation if type(generation) is int else 0"), encoding="utf-8")
    assert "feeds.py: pre-card birth stub does not preserve unknown generation" in w6_p7b_generation_authority(tmp_path)
    from engine.meta.feeds import double_card
    sid = "cc-00000000-0000-4000-8000-000000000001"
    assert double_card(sid, "claude", "starting")["generation"] is None
    assert double_card(sid, "claude", "starting", generation=0)["generation"] == 0


# --- W5-B.2 C23 guards ---

# Boom and Room are the only production modules that spell a ``prog_boom_*`` SQL statement. The one-time cutover
# importer keeps its raw write SQL only while it still writes the three tables, and the view run never degrades a
# failed verified read into an empty answer. Every scanner is exercised against a planted violation first.
W5B2_BOOM_SQL_OWNERS = frozenset({"scripts/engine/prog/boom.py", "scripts/engine/room.py"})
W5B2_BOOM_SQL_MIGRATOR = "scripts/engine/prog/boom_migrate.py"
W5B2_VIEW_RUN = "scripts/oc_view_run.py"
W5B2_BOOM_TABLES = ("prog_boom_programs", "prog_boom_runs", "prog_boom_accounts")
_W5B2_TABLE = re.compile(r"\bprog_boom_[A-Za-z0-9_]+\b")
_W5B2_SQL_START = re.compile(
    r"\A(?:\(\s*)*(?:SELECT|INSERT|REPLACE|UPDATE|DELETE|CREATE|DROP|ALTER|PRAGMA|WITH|FROM|WHERE|JOIN|VALUES)\b",
    re.IGNORECASE)
_W5B2_SQL_STRUCTURE = re.compile(
    r"\b(?:FROM|WHERE|SET|INTO|VALUES|TABLE|INDEX|VIEW|TRIGGER|JOIN|PRAGMA|GROUP\s+BY|ORDER\s+BY)\b|\?",
    re.IGNORECASE)


def _w5b2_sql_text(text: str) -> str:
    """One literal without leading SQL comments, so a statement's own verb decides whether it is SQL."""
    cleaned = text.lstrip()
    while cleaned.startswith("--") or cleaned.startswith("/*"):
        if cleaned.startswith("--"):
            _, _, cleaned = cleaned.partition("\n")
        else:
            end = cleaned.find("*/")
            if end < 0:
                return ""
            cleaned = cleaned[end + 2:]
        cleaned = cleaned.lstrip()
    return cleaned


def _w5b2_is_sql(text: str) -> bool:
    """A SQL statement, not harmless prose: it names a ``prog_boom_*`` table, opens with a SQL verb and carries SQL
    structure (a clause keyword or a bound placeholder). "Update prog_boom_* through Boom" is prose, not SQL."""
    if not _W5B2_TABLE.search(text):
        return False
    statement = _w5b2_sql_text(text)
    return bool(_W5B2_SQL_START.match(statement) and _W5B2_SQL_STRUCTURE.search(statement))


def _w5b2_string_text(node) -> str | None:
    """A literal or a ``+`` concatenation of literals as one string; anything dynamic is ``None``."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _w5b2_string_text(node.left), _w5b2_string_text(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _w5b2_sql_candidates(tree) -> list[tuple[int, str]]:
    """Every non-docstring string in one module that is a ``prog_boom_*`` SQL statement, adjacent literals and ``+``
    concatenations read as the one statement Python builds from them."""
    docstrings = _w2c_docstrings(tree)
    parents = _w4e_parents(tree)
    found: dict[tuple[int, str], None] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstrings:
                continue
            parent = parents.get(id(node))
            if isinstance(parent, (ast.BinOp, ast.JoinedStr)):
                combined = _w5b2_string_text(parent) if isinstance(parent, ast.BinOp) else " ".join(
                    value.value for value in parent.values
                    if isinstance(value, ast.Constant) and isinstance(value.value, str))
                if combined is not None:
                    continue
            text = node.value
        elif isinstance(node, ast.JoinedStr):
            text = " ".join(value.value for value in node.values
                            if isinstance(value, ast.Constant) and isinstance(value.value, str))
            if not text:
                continue
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            combined = _w5b2_string_text(node)
            if combined is None:
                continue
            parent = parents.get(id(node))
            if isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add) \
                    and _w5b2_string_text(parent) is not None:
                continue
            text = combined
        else:
            continue
        if _w5b2_is_sql(text):
            found[(getattr(node, "lineno", 0), text)] = None
    return sorted(found)


def w5b2_boom_migrator_writes_tables(repo: Path) -> list[str]:
    """The migrator's raw-SQL exemption is earned only by writing the three tables in its one cutover transaction.

    ``boom_migrate.py`` is the one-time W4-C importer: it fsyncs the immutable blobs and then INSERTs runs/accounts
    (through ``_insert``) and UPDATEs the program row inside one ``Store.write("prog")``. If it stops writing a table,
    its exemption is stale and its raw SQL must move behind Boom like every other reader's."""
    path = repo / W5B2_BOOM_SQL_MIGRATOR
    rel = W5B2_BOOM_SQL_MIGRATOR
    if not path.is_file():
        return [f"{rel} missing: no file may carry the Boom raw-SQL exemption"]
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    written: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            statement = _w5b2_sql_text(node.value)
            match = re.match(
                r"(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE)\s+(prog_boom_[A-Za-z0-9_]+)",
                statement, re.IGNORECASE)
            if match:
                written.add(match.group(1))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_insert"
              and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
              and isinstance(node.args[1].value, str)):
            written.add(node.args[1].value)
    return [f"{rel} no longer writes {table}: its raw-SQL exemption is stale"
            for table in W5B2_BOOM_TABLES if table not in written]


def w5b2_raw_boom_sql(repo: Path) -> list[str]:
    """W5-B.2: only Boom and Room spell a raw ``prog_boom_*`` SQL statement. The migrator keeps its exemption while
    ``w5b2_boom_migrator_writes_tables`` is empty; a stale exemption reports here as a finding."""
    found: dict[str, None] = {}
    stale = w5b2_boom_migrator_writes_tables(repo)
    for path in _w4e_production_files(repo):
        rel = path.relative_to(repo).as_posix()
        if rel in W5B2_BOOM_SQL_OWNERS:
            continue
        if rel == W5B2_BOOM_SQL_MIGRATOR:
            for finding in stale:
                found[finding] = None
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for line, text in _w5b2_sql_candidates(tree):
            found[f"{rel}:{line} raw prog_boom_ SQL {text.strip()!r}"] = None
    return sorted(found)


def w5b2_view_run_store_rows(repo: Path) -> list[str]:
    """W5-B.2: ``oc_view_run`` neither defines nor calls ``_store_rows``; every Boom read is Room's."""
    path = repo / W5B2_VIEW_RUN
    rel = W5B2_VIEW_RUN
    if not path.is_file():
        return []
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_store_rows":
            found.add(f"{rel}:{node.lineno} defines _store_rows")
        elif isinstance(node, ast.Name) and node.id == "_store_rows":
            found.add(f"{rel}:{node.lineno} calls _store_rows")
        elif isinstance(node, ast.Attribute) and node.attr == "_store_rows":
            found.add(f"{rel}:{node.lineno} calls _store_rows")
        elif isinstance(node, ast.ImportFrom) and any(alias.name == "_store_rows" for alias in node.names):
            found.add(f"{rel}:{node.lineno} imports _store_rows")
    return sorted(found)


def _w5b2_pass_only(body) -> bool:
    return len(body) == 1 and isinstance(body[0], ast.Pass)


def w5b2_view_run_storeerror_pass(repo: Path) -> list[str]:
    """W5-B.2: the migrated-store gate read never degrades into ``except StoreError: pass``."""
    path = repo / W5B2_VIEW_RUN
    rel = W5B2_VIEW_RUN
    if not path.is_file():
        return []
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
        if (isinstance(node, ast.ExceptHandler) and isinstance(node.type, ast.Name)
                and node.type.id == "StoreError" and _w5b2_pass_only(node.body)):
            found.add(f"{rel}:{node.lineno} swallows StoreError with pass")
    return sorted(found)


def _w5b2_oserror_valueerror(node) -> bool:
    """``(OSError, ValueError)`` in either order."""
    if not isinstance(node, ast.Tuple):
        return False
    names = {element.id for element in node.elts if isinstance(element, ast.Name)}
    return {"OSError", "ValueError"} <= names


def w5b2_account_entry_empty_body_swallow(repo: Path) -> list[str]:
    """W5-B.2: ``_account_entry`` never turns a failed body read into an empty body; the answer fails closed."""
    path = repo / W5B2_VIEW_RUN
    rel = W5B2_VIEW_RUN
    if not path.is_file():
        return []
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
        if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_account_entry"):
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, ast.ExceptHandler) or not _w5b2_oserror_valueerror(inner.type):
                continue
            for statement in inner.body:
                if isinstance(statement, (ast.Assign, ast.AnnAssign)) \
                        and isinstance(statement.value, ast.Constant) and statement.value.value == "":
                    found.add(f"{rel}:{inner.lineno} swallows (OSError, ValueError) into an empty body")
                elif isinstance(statement, ast.Return) and isinstance(statement.value, ast.Constant) \
                        and statement.value.value == "":
                    found.add(f"{rel}:{inner.lineno} swallows (OSError, ValueError) into an empty body")
    return sorted(found)


def test_w5b2_boom_sql_only_in_owners_and_earning_migrator(tmp_path):
    """W5-B.2: raw ``prog_boom_*`` SQL lives in Boom and Room; the migrator's exemption is proven by its own writes,
    and planted reads in ``oc_view_run.py`` and ``boom_bridge.py`` bite while prose and docstrings do not."""
    clean = tmp_path / "clean"
    (clean / "scripts" / "engine" / "prog").mkdir(parents=True)
    (clean / "scripts" / "engine" / "prog" / "boom.py").write_text(
        'QUERY = "SELECT * FROM prog_boom_accounts WHERE program_uuid = ?"\n', encoding="utf-8")
    (clean / "scripts" / "engine" / "room.py").write_text(
        'QUERY = "SELECT run_id FROM prog_boom_runs WHERE program_uuid = ?"\n', encoding="utf-8")
    (clean / "scripts" / "oc_view.py").write_text(
        '"""SELECT * FROM prog_boom_accounts is never executed here; that is Boom\'s read."""\n'
        'HELP = "Update prog_boom_* through Boom and Room only"\n', encoding="utf-8")
    (clean / "scripts" / "engine" / "prog" / "boom_migrate.py").write_text(
        'def migrate(tx):\n'
        '    _insert(tx, "prog_boom_runs", {"run_id": "r"})\n'
        '    _insert(tx, "prog_boom_accounts", {"account_key": "a"})\n'
        '    tx.execute("UPDATE prog_boom_programs SET last_used_at=? WHERE program_uuid=?", (1.0, "p"))\n',
        encoding="utf-8")
    assert w5b2_boom_migrator_writes_tables(clean) == []
    assert w5b2_raw_boom_sql(clean) == []

    planted = tmp_path / "planted"
    (planted / "scripts").mkdir(parents=True)
    (planted / "transcription-pane").mkdir()
    (planted / "scripts" / "oc_view_run.py").write_text(
        'def _runs(run_id):\n'
        '    return store.read("SELECT * FROM prog_boom_runs WHERE run_id=?", (run_id,))\n',
        encoding="utf-8")
    (planted / "transcription-pane" / "boom_bridge.py").write_text(
        'QUERY = ("SELECT account_key, is_standing FROM prog_boom_accounts "\n'
        '         "WHERE program_uuid = ? AND record_id = ?")\n',
        encoding="utf-8")
    (planted / "scripts" / "oc_boom_read.py").write_text(
        'UPDATE_SQL = "UPDATE prog_boom_accounts SET last_used_at=? WHERE program_uuid=?"\n'
        'DELETE_SQL = "DELETE FROM prog_boom_reclaim WHERE path=?"\n'
        'INSERT_SQL = "INSERT INTO prog_boom_operations(operation_id) VALUES (?)"\n'
        'CREATE_SQL = "CREATE INDEX IF NOT EXISTS by_run ON prog_boom_runs(program_uuid)"\n',
        encoding="utf-8")
    assert w5b2_raw_boom_sql(planted) == [
        'scripts/oc_boom_read.py:1 raw prog_boom_ SQL '
        "'UPDATE prog_boom_accounts SET last_used_at=? WHERE program_uuid=?'",
        'scripts/oc_boom_read.py:2 raw prog_boom_ SQL '
        "'DELETE FROM prog_boom_reclaim WHERE path=?'",
        'scripts/oc_boom_read.py:3 raw prog_boom_ SQL '
        "'INSERT INTO prog_boom_operations(operation_id) VALUES (?)'",
        'scripts/oc_boom_read.py:4 raw prog_boom_ SQL '
        "'CREATE INDEX IF NOT EXISTS by_run ON prog_boom_runs(program_uuid)'",
        "scripts/oc_view_run.py:2 raw prog_boom_ SQL 'SELECT * FROM prog_boom_runs WHERE run_id=?'",
        "transcription-pane/boom_bridge.py:1 raw prog_boom_ SQL "
        "'SELECT account_key, is_standing FROM prog_boom_accounts WHERE program_uuid = ? AND record_id = ?'",
    ]

    stale = tmp_path / "stale"
    (stale / "scripts" / "engine" / "prog").mkdir(parents=True)
    (stale / "scripts" / "engine" / "prog" / "boom_migrate.py").write_text(
        'def verify(store):\n'
        '    return store.read("SELECT * FROM prog_boom_accounts")\n',
        encoding="utf-8")
    stale_findings = w5b2_boom_migrator_writes_tables(stale)
    assert len(stale_findings) == 3
    assert any("no longer writes prog_boom_runs" in finding for finding in stale_findings)
    assert sorted(stale_findings) == w5b2_raw_boom_sql(stale)

    # The repository: Boom and Room own the SQL, the migrator still earns its exemption, and no reader holds one.
    assert w5b2_boom_migrator_writes_tables(REPO) == []
    assert w5b2_raw_boom_sql(REPO) == []


def test_w5b2_view_run_no_store_rows_or_storeerror_pass(tmp_path):
    """W5-B.2: ``oc_view_run`` defines and calls no ``_store_rows`` and never swallows ``StoreError`` with ``pass``;
    a raising handler stays clean and the planted definition/call/except each bite."""
    planted = tmp_path / "planted"
    (planted / "scripts").mkdir(parents=True)
    (planted / "scripts" / "oc_view_run.py").write_text(
        "def _store_rows(sql, args=()):\n"
        "    return []\n"
        "\n"
        "\n"
        "def _entry(key):\n"
        "    return _store_rows('SELECT 1', (key,))\n"
        "\n"
        "\n"
        "def show_answer(run_id):\n"
        "    try:\n"
        "        return run_id\n"
        "    except StoreError:\n"
        "        pass\n",
        encoding="utf-8")
    assert w5b2_view_run_store_rows(planted) == [
        "scripts/oc_view_run.py:1 defines _store_rows",
        "scripts/oc_view_run.py:6 calls _store_rows",
    ]
    assert w5b2_view_run_storeerror_pass(planted) == [
        "scripts/oc_view_run.py:12 swallows StoreError with pass"]

    clean = tmp_path / "clean"
    (clean / "scripts").mkdir(parents=True)
    (clean / "scripts" / "oc_view_run.py").write_text(
        "def show_answer(run_id):\n"
        "    try:\n"
        "        return run_id\n"
        "    except StoreError:\n"
        "        raise\n",
        encoding="utf-8")
    assert w5b2_view_run_store_rows(clean) == []
    assert w5b2_view_run_storeerror_pass(clean) == []

    # The repository: every Boom read is Room's and the gate read fails closed.
    assert w5b2_view_run_store_rows(REPO) == []
    assert w5b2_view_run_storeerror_pass(REPO) == []


def test_w5b2_account_entry_never_fabricates_empty_body(tmp_path):
    """W5-B.2: ``_account_entry`` never swallows ``(OSError, ValueError)`` into an empty body; the same tuple elsewhere
    and a raising handler stay clean, while the live assignment and a reversed-order tuple both bite."""
    planted = tmp_path / "planted"
    (planted / "scripts").mkdir(parents=True)
    (planted / "scripts" / "oc_view_run.py").write_text(
        "def _account_entry(cache, row):\n"
        "    try:\n"
        "        text = cache.read_body_blob(row['body_path'], row['body_sha256'])\n"
        "    except (OSError, ValueError):\n"
        "        text = ''\n"
        "    return {'text': text}\n"
        "\n"
        "\n"
        "def load_json(path, default=None):\n"
        "    try:\n"
        "        return path\n"
        "    except (OSError, ValueError):\n"
        "        return default\n",
        encoding="utf-8")
    assert w5b2_account_entry_empty_body_swallow(planted) == [
        "scripts/oc_view_run.py:4 swallows (OSError, ValueError) into an empty body"]

    reversed_order = tmp_path / "reversed"
    (reversed_order / "scripts").mkdir(parents=True)
    (reversed_order / "scripts" / "oc_view_run.py").write_text(
        "def _account_entry(cache, row):\n"
        "    try:\n"
        "        text = cache.read_body_blob(row['body_path'], row['body_sha256'])\n"
        "    except (ValueError, OSError):\n"
        "        text = ''\n"
        "    return {'text': text}\n",
        encoding="utf-8")
    assert w5b2_account_entry_empty_body_swallow(reversed_order) == [
        "scripts/oc_view_run.py:4 swallows (OSError, ValueError) into an empty body"]

    clean = tmp_path / "clean"
    (clean / "scripts").mkdir(parents=True)
    (clean / "scripts" / "oc_view_run.py").write_text(
        "def _account_entry(cache, row):\n"
        "    try:\n"
        "        text = cache.read_body_blob(row['body_path'], row['body_sha256'])\n"
        "    except (OSError, ValueError) as error:\n"
        "        raise BoomError('unverified body') from error\n"
        "    return {'text': text}\n",
        encoding="utf-8")
    assert w5b2_account_entry_empty_body_swallow(clean) == []

    # The repository: a verified body read fails closed, never as an empty account body.
    assert w5b2_account_entry_empty_body_swallow(REPO) == []


def w5b3_retired_mail_launcher(msg: Path) -> list[str]:
    return [str(path.relative_to(msg)) for path in python_files(msg)
            if "oc_usage_wake" in path.read_text(encoding="utf-8")]


def w5b3_mail_halt_condition_gaps(units: Path) -> list[str]:
    import configparser
    from oc_engine import MAIL_UNITS
    missing = []
    for unit in MAIL_UNITS:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.read(units / unit)
        if parser.get("Unit", "ConditionPathExists", fallback=None) != "!/var/lib/oc-tripwire/halt.lock":
            missing.append(unit)
    return missing


def test_w5b3_no_retired_mail_launcher_and_planted_import_bites(tmp_path):
    assert w5b3_retired_mail_launcher(ENGINE / "msg") == []
    (tmp_path / "worker.py").write_text("import oc_usage_wake\noc_usage_wake._SPAWN([])\n")
    assert w5b3_retired_mail_launcher(tmp_path) == ["worker.py"]


def test_w5b3_no_engine_private_halt_reads_and_planted_read_bites(tmp_path):
    assert w2c_engine_tripwire_io(ENGINE) == []
    (tmp_path / "reader.py").write_text("from pathlib import Path\nPath('/etc/oc-tripwire/halt.lock').read_text()\n")
    assert len(w2c_engine_tripwire_io(tmp_path)) == 1


def test_w5b3_all_mail_units_have_pid1_halt_condition_and_removal_bites(tmp_path):
    from oc_engine import MAIL_UNITS
    assert w5b3_mail_halt_condition_gaps(SCRIPTS / "systemd") == []
    for unit in MAIL_UNITS:
        text = (SCRIPTS / "systemd" / unit).read_text()
        (tmp_path / unit).write_text(text)
    unit = MAIL_UNITS[0]
    (tmp_path / unit).write_text("[Unit]\nDescription=Planted missing condition\n[Service]\nType=oneshot\n")
    assert w5b3_mail_halt_condition_gaps(tmp_path) == [unit]


def primary_subsession_contract_violations(repo: Path) -> list[str]:
    """C23: enforce the schema, root isolation, cursor and static SQL in both active-reference owners."""
    import sqlite3

    found = []
    base = repo / "scripts" / "engine"
    source = (base / "seats" / "tenures.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    schema = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "SCHEMA" for t in node.targets))
    try:
        with sqlite3.connect(":memory:") as db:
            for step in ast.literal_eval(schema):
                for sql in step:
                    db.execute(sql)
            indexes = dict(db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='seats_tenures'"))
            if "seats_tenures_open" in indexes:
                found.append("schema: legacy open index survives")
            single = indexes.get("seats_tenures_open_single") or ""
            if not all(part in single for part in ("UNIQUE INDEX", "scope != ''", "role != 'primary'",
                                                   "sub_ordinal = ''", "state = 'open'")):
                found.append("schema: primary sub-session open-single predicate missing")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_meta'").fetchone():
                found.append("schema: seats_meta missing")
    except (sqlite3.Error, ValueError) as error:
        found.append(f"schema: migration failed: {error}")
    room_source = (base / "room.py").read_text(encoding="utf-8")
    room_tree = ast.parse(room_source)
    room = next(n for n in room_tree.body if isinstance(n, ast.ClassDef) and n.name == "Room")
    methods = {n.name: n for n in room.body if isinstance(n, ast.FunctionDef)}
    for path in (base / "seats" / "handover.py", base / "seats" / "address.py", base / "room.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(
                    r"ORDER\s+BY\s+sub_ordinal\s+DESC\s+LIMIT\s+1", node.value, re.I):
                found.append(f"{path.name}: root-selecting sub-ordinal order")
    for method in ("_standing_holder", "holds"):
        calls = [n for n in ast.walk(methods[method]) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == "_standing"]
        if not calls or any(not any(k.arg == "root_only" for k in c.keywords) for c in calls):
            found.append(f"Room.{method}: root-only filter missing")
    me = ast.get_source_segment(room_source, methods["me"])
    if 'r.get("sub_ordinal")' not in me or '== ""' not in me:
        found.append("Room.me: root-only filter missing")
    tenure = methods["tenures"]
    reads = [n for n in ast.walk(tenure) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "_read_seats_tenures"]
    if len(reads) != 2 or any(not any(k.arg == "order_open_first" and isinstance(k.value, ast.Constant)
                                     and k.value.value is False for k in call.keywords) for call in reads):
        found.append("Room.tenures: holder-first order breaks the cursor")
    text = ast.get_source_segment(room_source, tenure)
    if ('(int(r.get("number") or 0), str(r.get("sub_ordinal") or "")) < floor' not in text
            or '[items[-1]["number"], items[-1]["sub_ordinal"]]' not in text):
        found.append("Room.tenures: composite cursor missing")
    active_queries = [("Room.active_session_references", methods.get("active_session_references"))]
    references = base / "meta" / "references.py"
    if not references.is_file():
        found.append("meta/references.py: active-reference file missing")
    else:
        reference_tree = ast.parse(references.read_text(encoding="utf-8"))
        active_queries.append(("read_active_session_references", next(
            (n for n in reference_tree.body if isinstance(n, ast.FunctionDef)
             and n.name == "read_active_session_references"), None)))
    for name, active in active_queries:
        if active is None:
            found.append(f"{name}: query missing")
            continue
        for node in ast.walk(active):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(
                    r"PRAGMA\s+(?:table_info|table_xinfo)", node.value, re.I):
                found.append(f"{name}: runtime schema probing")
    return found


def test_primary_subsession_tenures_and_cursor(tmp_path):
    """C23: the real tree passes and each independently planted contract violation fails loudly."""
    import shutil

    assert primary_subsession_contract_violations(REPO) == []
    sample = tmp_path / "sample"
    files = ("scripts/engine/seats/tenures.py", "scripts/engine/seats/handover.py",
             "scripts/engine/seats/address.py", "scripts/engine/room.py", "scripts/engine/meta/references.py")
    for relative in files:
        target = sample / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / relative, target)
    mutations = (
        (files[0], "CREATE UNIQUE INDEX seats_tenures_open_single", "CREATE UNIQUE INDEX seats_tenures_open",
         "legacy open index"),
        (files[0], "CREATE TABLE IF NOT EXISTS seats_meta", "CREATE TABLE IF NOT EXISTS seats_wrong_meta",
         "seats_meta missing"),
        (files[0], "OR sub_ordinal = '')", "OR sub_ordinal != '')", "open-single predicate"),
        (files[1], '"AND sub_ordinal=\'\'", (role, tenure.successor_of)',
         '"ORDER BY sub_ordinal DESC LIMIT 1", (role, tenure.successor_of)', "root-selecting"),
        (files[3], "order_open_first=False", "order_open_first=True", "holder-first"),
        (files[3], '(int(r.get("number") or 0), str(r.get("sub_ordinal") or "")) < floor',
         '(int(r.get("number") or 0), "") < floor', "composite cursor"),
        (files[3], "root_only=(role == \"primary\")", "ignored=(role == \"primary\")", "root-only"),
        (files[3], 'and (r.get("role") != "primary" or (r.get("sub_ordinal") or "") == "")',
         'and r.get("role") != "primary"', "Room.me"),
        (files[4], 'for row in snapshot.read("SELECT session_id, socket_ap FROM prog_conductor_items WHERE status = \'open\'")',
         'for row in snapshot.read("PRAGMA table_info(meta_legs)")', "read_active_session_references: runtime schema probing"),
        (files[4], 'for row in snapshot.read("SELECT session_id, socket_ap FROM prog_conductor_items WHERE status = \'open\'")',
         'for row in snapshot.read("PRAGMA table_xinfo(meta_legs)")', "read_active_session_references: runtime schema probing"),
        (files[4], 'for row in snapshot.read("SELECT session_id, socket_ap FROM prog_conductor_items WHERE status = \'open\'")',
         'for row in snapshot.read("pragma TABLE_XINFO(meta_legs)")', "read_active_session_references: runtime schema probing"),
        (files[4], "def read_active_session_references(", "def missing_active_session_references(",
         "read_active_session_references: query missing"),
        (files[3], "def active_session_references(self) -> dict:",
         'def active_session_references(self) -> dict:\n        self.store.read("pragma TABLE_INFO(meta_legs)")',
         "Room.active_session_references: runtime schema probing"),
        (files[3], "def active_session_references(self) -> dict:",
         'def active_session_references(self) -> dict:\n        self.store.read("pragma TABLE_XINFO(meta_legs)")',
         "Room.active_session_references: runtime schema probing"),
    )
    for relative, old, new, expected in mutations:
        path = sample / relative
        original = path.read_text(encoding="utf-8")
        assert old in original, f"Planting anchor moved: {old}"
        path.write_text(original.replace(old, new, 1), encoding="utf-8")
        hits = primary_subsession_contract_violations(sample)
        assert any(expected in hit for hit in hits), (expected, hits)
        path.write_text(original, encoding="utf-8")
    references = sample / files[4]
    references.unlink()
    hits = primary_subsession_contract_violations(sample)
    assert "meta/references.py: active-reference file missing" in hits, hits


# ------------------------------------------------------------------ W5-B.6 C23: the Batch 9 one-Room, one-mail-health and fence seams

W5B6_NOW_FILES = ("scripts/oc_view_now.py", "scripts/oc_meta.py")
W5B6_ENGINE = "scripts/oc_engine.py"
W5B6_COMMON = "scripts/oc_common.py"
W5B6_MSG_TABLE = re.compile(r"\bmsg_messages\b", re.IGNORECASE)


def w5b6_room_reader_floor_findings(path: Path) -> list[str]:
    """Every public Room instance method has the common query boundary or its own direct Store floor check.

    Constructors are classmethods. Nested helpers, another receiver's method and a bare attribute reference cannot
    stand in for the public method's own ``self.store.check_reader_floors()`` call.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    room = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Room")
    found = []
    for method in room.body:
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) or method.name.startswith("_"):
            continue
        decorators = {ast.unparse(node) for node in method.decorator_list}
        if "classmethod" in decorators or "_query" in decorators:
            continue
        pending, checked = list(method.body), False
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "self.store.check_reader_floors":
                checked = True
                break
            pending.extend(ast.iter_child_nodes(node))
        if not checked:
            found.append(f"Room.{method.name} has no reader floor check")
    return sorted(found)


def test_w5b6_every_public_room_reader_checks_floors_and_planted_violations_bite(tmp_path):
    """WO-2: enumerate the actual Room API and prove both removed checks and new unchecked readers are caught."""
    from engine.room import Room
    import inspect

    path = SCRIPTS / "engine" / "room.py"
    assert w5b6_room_reader_floor_findings(path) == []
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    room = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Room")
    parsed = {method.name for method in room.body if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
              and not method.name.startswith("_")
              and not any(isinstance(d, ast.Name) and d.id == "classmethod" for d in method.decorator_list)}
    actual = {name for name, value in Room.__dict__.items() if not name.startswith("_") and inspect.isfunction(value)}
    assert parsed == actual
    planted = tmp_path / "room.py"
    # Mutate a copy of every direct check and every @_query decoration, without touching the checkout.
    for method in room.body:
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) or method.name not in parsed:
            continue
        mutation = ast.parse(source)
        candidate = next(node for node in mutation.body if isinstance(node, ast.ClassDef) and node.name == "Room")
        target = next(node for node in candidate.body if isinstance(node, ast.FunctionDef) and node.name == method.name)
        target.decorator_list = [d for d in target.decorator_list if not (isinstance(d, ast.Name) and d.id == "_query")]
        for node in ast.walk(target):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "self.store.check_reader_floors":
                node.func.attr = "reader_floor_check_removed"
        planted.write_text(ast.unparse(mutation), encoding="utf-8")
        assert f"Room.{method.name} has no reader floor check" in w5b6_room_reader_floor_findings(planted)
    planted.write_text(
        "class Room:\n"
        "    @classmethod\n"
        "    def open(cls): pass\n"
        "    @_query\n"
        "    def decorated(self): pass\n"
        "    def direct(self): self.store.check_reader_floors()\n"
        "    def new_reader(self): return self.store.read('SELECT 1')\n"
        "    def wrong_receiver(self): other.check_reader_floors()\n"
        "    def nested(self):\n"
        "        def unused(): self.store.check_reader_floors()\n"
        "    def reference_only(self): return self.store.check_reader_floors\n", encoding="utf-8")
    assert w5b6_room_reader_floor_findings(planted) == [
        "Room.nested has no reader floor check", "Room.new_reader has no reader floor check",
        "Room.reference_only has no reader floor check", "Room.wrong_receiver has no reader floor check"]


def _w5b6_production_python(root: Path):
    """Every non-test, non-fixture ``.py`` file under ``root``: the production surface a C23 guard scans."""
    for path in python_files(root):
        rel = path.relative_to(root).as_posix()
        if _is_test(rel) or "fixtures" in path.parts:
            continue
        yield path, rel


def w5b6_room_watch_wait_findings(root: Path) -> list[str]:
    """C23: ``_room_watch_wait`` is retired repo-wide. ``Meta._canonical_phase`` is the one waiting-phase authority,
    so every view caller reads the phase from the row it already holds instead of asking Meta again per session."""
    found: set[str] = set()
    for path, rel in _w5b6_production_python(root):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_room_watch_wait":
                found.add(f"{rel}:{node.lineno} defines _room_watch_wait")
            elif isinstance(node, ast.ImportFrom) and any(a.name == "_room_watch_wait" for a in node.names):
                found.add(f"{rel}:{node.lineno} imports _room_watch_wait")
            elif isinstance(node, ast.Name) and node.id == "_room_watch_wait":
                found.add(f"{rel}:{node.lineno} names _room_watch_wait")
            elif isinstance(node, ast.Attribute) and node.attr == "_room_watch_wait":
                found.add(f"{rel}:{node.lineno} calls _room_watch_wait")
    return sorted(found)


def w5b6_meta_reach_findings(root: Path) -> list[str]:
    """C23: the NOW callers read through ONE ``Room``: no ``meta_index`` alias or private ``room.meta`` attribute
    reach, and ``oc_view_now.py`` imports ``engine.meta.index`` at no site (its CLI verbs stay in ``oc_meta.py``)."""
    found: list[str] = []
    for rel in W5B6_NOW_FILES:
        path = root / rel
        if not path.is_file():
            found.append(f"{rel} is missing: the one-Room caller is the contract")
            continue
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = {a.asname or a.name: a.name for a in node.names}
                if rel == W5B6_NOW_FILES[0] and any(name == "engine.meta.index" for name in names.values()):
                    found.append(f"{rel}:{node.lineno} imports engine.meta.index")
                if any(alias == "meta_index" for alias in names):
                    found.append(f"{rel}:{node.lineno} binds meta_index")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = {a.asname or a.name: a.name for a in node.names}
                if rel == W5B6_NOW_FILES[0] and (
                        module == "engine.meta.index" or (module == "engine.meta" and "index" in names.values())):
                    found.append(f"{rel}:{node.lineno} imports engine.meta.index")
                if any(alias == "meta_index" or name == "meta_index" for alias, name in names.items()):
                    found.append(f"{rel}:{node.lineno} binds meta_index")
            elif isinstance(node, ast.Name) and node.id == "meta_index":
                found.append(f"{rel}:{node.lineno} names meta_index")
            elif isinstance(node, ast.Attribute) and node.attr == "meta":
                receiver = _w4e_dotted(node.value) or ast.unparse(node.value).strip()
                if receiver in ("room", "self.room") or receiver.endswith(".room"):
                    found.append(f"{rel}:{node.lineno} reaches {receiver}.meta")
    return found


def _w5b6_sql_statements(tree, table: re.Pattern) -> list[tuple[int, str]]:
    """Every non-docstring string that is one SQL statement naming ``table``: adjacent literals and ``+`` joins read
    as the one statement Python builds, while prose and dynamic fragments never bite."""
    docstrings = _w2c_docstrings(tree)
    parents = _w4e_parents(tree)
    found: dict[tuple[int, str], None] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstrings:
                continue
            if isinstance(parents.get(id(node)), (ast.BinOp, ast.JoinedStr)):
                continue      # read at its outermost literal, join or f-string
            text = node.value
        elif isinstance(node, ast.JoinedStr):
            if isinstance(parents.get(id(node)), ast.BinOp):
                continue
            text = " ".join(value.value for value in node.values
                            if isinstance(value, ast.Constant) and isinstance(value.value, str))
            if not text:
                continue
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            text = _w5b2_string_text(node)
            if text is None:
                continue
            parent = parents.get(id(node))
            if isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add) \
                    and _w5b2_string_text(parent) is not None:
                continue
        else:
            continue
        if not table.search(text):
            continue
        statement = _w5b2_sql_text(text)
        if _W5B2_SQL_START.match(statement) and _W5B2_SQL_STRUCTURE.search(statement):
            found[(getattr(node, "lineno", 0), text)] = None
    return sorted(found)


def w5b6_engine_mail_sql_findings(root: Path) -> list[str]:
    """C23: ``oc_engine.py`` holds no raw ``msg_messages`` SQL: both ``mail-health`` and ``desk-health`` read
    delivery health through ``Room.mail_health``."""
    path = root / W5B6_ENGINE
    if not path.is_file():
        return [f"{W5B6_ENGINE} is missing: the engine's mail-health row lives there"]
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    return [f"{W5B6_ENGINE}:{line} raw msg_messages SQL {text.strip()!r}"
            for line, text in _w5b6_sql_statements(tree, W5B6_MSG_TABLE)]


def w5b6_excepthook_findings(root: Path) -> list[str]:
    """C23: ``oc_common.py`` names no ``excepthook``. Exit 75 belongs to the CLI-only ``scripts/_oc_cli_run.py``
    runner; an import-time ``sys.excepthook`` would leak it into pytest and every App process."""
    path = root / W5B6_COMMON
    if not path.is_file():
        return [f"{W5B6_COMMON} is missing: the shared common module lives there"]
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "excepthook":
            found.append(f"{W5B6_COMMON}:{node.lineno} defines excepthook")
        elif isinstance(node, ast.Name) and node.id == "excepthook":
            found.append(f"{W5B6_COMMON}:{node.lineno} names excepthook")
        elif isinstance(node, ast.Attribute) and node.attr == "excepthook":
            found.append(f"{W5B6_COMMON}:{node.lineno} reaches {ast.unparse(node).strip()}")
    return found


def _w5b6_registered_schemas(modules) -> set[str]:
    """The schema names ``CODE_SCHEMA_MODULES`` registers, for a mapping or a sequence of ``(name, module)``."""
    if hasattr(modules, "keys"):
        return {str(name) for name in modules.keys()}
    names: set[str] = set()
    for item in modules:
        if isinstance(item, str):
            names.add(item)
        elif isinstance(item, (tuple, list)) and item and isinstance(item[0], str):
            names.add(item[0])
    return names


def w5b6_schema_literal_gaps(root: Path, registered) -> list[str]:
    """C23: every production ``store.schema("<name>", …)`` literal is registered in ``CODE_SCHEMA_MODULES``, so the
    breaking-epoch fence can compute that schema's code version without importing a caller's module by name."""
    known = set(registered)
    found: list[str] = []
    for path, rel in _w5b6_production_python(root):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "schema" and node.args):
                continue
            first = node.args[0]
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                continue
            if first.value not in known:
                found.append(f"{rel}:{node.lineno} store.schema({first.value!r}) is not in CODE_SCHEMA_MODULES")
    return sorted(found)


def test_w5b6_room_watch_wait_is_retired_repo_wide(tmp_path):
    """C23: the retired per-session wait probe is gone, and each planted form of it bites while tests stay exempt."""
    assert w5b6_room_watch_wait_findings(REPO) == []
    planted = tmp_path / "planted"
    (planted / "scripts").mkdir(parents=True)
    (planted / "scripts" / "oc_meta.py").write_text(
        "def _room_watch_wait(room, data):\n    return bool(data)\n", encoding="utf-8")
    (planted / "scripts" / "oc_view_now.py").write_text(
        "from oc_meta import _room_watch_wait\n\ndef f(room, data):\n    return _room_watch_wait(room, data)\n",
        encoding="utf-8")
    (planted / "scripts" / "test_planted.py").write_text("REF = _room_watch_wait\n", encoding="utf-8")
    hits = w5b6_room_watch_wait_findings(planted)
    assert any("defines _room_watch_wait" in hit for hit in hits)
    assert any("imports _room_watch_wait" in hit for hit in hits)
    assert any("names _room_watch_wait" in hit for hit in hits)
    assert not any("test_planted" in hit for hit in hits)


def test_w5b6_one_room_and_no_private_meta_reach_in_the_now_callers(tmp_path):
    """C23: both NOW callers read through the Room; a planted ``meta_index`` alias, a ``room.meta`` reach or an
    ``engine.meta.index`` import in ``oc_view_now`` bites, while ``oc_meta``'s own CLI use of the index module is
    not the private reach."""
    assert w5b6_meta_reach_findings(REPO) == []
    planted = tmp_path / "planted"
    for rel in W5B6_NOW_FILES:
        target = planted / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("def f(room):\n    return room.sessions(limit=1)\n", encoding="utf-8")
    assert w5b6_meta_reach_findings(planted) == []
    (planted / W5B6_NOW_FILES[0]).write_text(
        "from engine.meta import index as meta_index\n\ndef f(room, sid):\n"
        "    return meta_index.session(room.store, sid)\n", encoding="utf-8")
    hits = w5b6_meta_reach_findings(planted)
    assert any("imports engine.meta.index" in hit for hit in hits)
    assert any("binds meta_index" in hit for hit in hits)
    assert any("names meta_index" in hit for hit in hits)
    (planted / W5B6_NOW_FILES[0]).write_text("def f(room):\n    return room.sessions(limit=1)\n", encoding="utf-8")
    (planted / W5B6_NOW_FILES[1]).write_text(
        "from engine.meta import index, records\n\ndef f(meta, room):\n"
        "    return index.present(meta.store), room.sessions(limit=1)\n", encoding="utf-8")
    assert w5b6_meta_reach_findings(planted) == []
    (planted / W5B6_NOW_FILES[1]).write_text(
        "def f(room):\n    return room.meta._coverage()\n", encoding="utf-8")
    assert any("reaches room.meta" in hit for hit in w5b6_meta_reach_findings(planted))


def test_w5b6_oc_engine_holds_no_raw_mail_sql(tmp_path):
    """C23: the mail-health and desk-health rows both read ``Room.mail_health``; a planted raw query bites and the
    docstring/prose that names the table never does."""
    assert w5b6_engine_mail_sql_findings(REPO) == []
    planted = tmp_path / "planted"
    (planted / "scripts").mkdir(parents=True)
    clean = (
        '"""SELECT COUNT(*) FROM msg_messages is never executed here: Room.mail_health owns that read."""\n'
        "NOTE = 'raw msg_messages SQL belongs to Room.mail_health'\n"
        "def reading(room):\n    return room.mail_health(sender='desk', kinds=('ruling', 'notice'))\n")
    (planted / W5B6_ENGINE).write_text(clean, encoding="utf-8")
    assert w5b6_engine_mail_sql_findings(planted) == []
    (planted / W5B6_ENGINE).write_text(
        'SQL = "SELECT COUNT(*) FROM msg_messages WHERE sender=\'desk\' AND legacy=0"\n'
        "def f(store):\n    return store.read(SQL)\n", encoding="utf-8")
    hits = w5b6_engine_mail_sql_findings(planted)
    assert hits and "raw msg_messages SQL" in hits[0]


def test_w5b6_oc_common_keeps_no_excepthook(tmp_path):
    """C23: ``oc_common`` installs no hook (prose may name it); a planted ``sys.excepthook`` assignment bites."""
    assert w5b6_excepthook_findings(REPO) == []
    planted = tmp_path / "planted"
    (planted / "scripts").mkdir(parents=True)
    (planted / W5B6_COMMON).write_text(
        '"""No sys.excepthook here: the CLI-only runner owns exit 75."""\nimport sys\n', encoding="utf-8")
    assert w5b6_excepthook_findings(planted) == []
    (planted / W5B6_COMMON).write_text(
        "import sys\n\ndef install(hook):\n    sys.excepthook = hook\n", encoding="utf-8")
    assert w5b6_excepthook_findings(planted) == ["scripts/oc_common.py:4 reaches sys.excepthook"]


def test_w5b6_every_schema_literal_is_registered(tmp_path):
    """C23: each production ``store.schema("<literal>", …)`` is a ``CODE_SCHEMA_MODULES`` key; a planted rogue name
    is a gap while a test-only literal and a variable-named schema are not."""
    from engine.store import CODE_SCHEMA_MODULES

    registered = _w5b6_registered_schemas(CODE_SCHEMA_MODULES)
    assert registered, "CODE_SCHEMA_MODULES registers no schema name"
    assert w5b6_schema_literal_gaps(SCRIPTS, registered) == []
    planted = tmp_path / "planted"
    (planted / "scripts").mkdir(parents=True)
    (planted / "scripts" / "oc_planted.py").write_text(
        "def admit(store):\n    return store.schema('planted.rogue', ())\n", encoding="utf-8")
    (planted / "scripts" / "test_planted.py").write_text(
        "def admit(store):\n    return store.schema('test.only', ())\n", encoding="utf-8")
    gaps = w5b6_schema_literal_gaps(planted, registered)
    assert any("planted.rogue" in gap for gap in gaps)
    assert not any("test.only" in gap for gap in gaps)
    assert w5b6_schema_literal_gaps(REPO, registered) == []


def _w5b6_attach_history_port(world):
    """The fixture's in-memory History answers the two batched Archive ports without a real ``archive.sqlite3``, so the
    SQL trace measures the Room's query shape rather than the test double's API."""
    port = world.feeds["history"]

    def pruned_for_programs(handles):
        return {handle: port.pruned(handle) for handle in handles}

    def program_members_summary(handles):
        return {handle: {"ids": set(), "first_created_at": None} for handle in handles}

    port.pruned_for_programs = pruned_for_programs
    port.program_members_summary = program_members_summary


def _w5b6_seed_pending_desk_ruling(world):
    """One overdue Desk ruling to the first program, the same single recipient in every world: the trace measures the
    query shape, never the number of programs."""
    from engine.msg import Mail

    Mail.ensure(world.store)
    handle = world.handles[0]
    now = world.clock()
    with world.store.write("msg") as tx:
        tx.execute(
            'INSERT INTO msg_messages(key,kind,sender,authority,sender_actor,sender_class,author_kind,recipient,'
            'program,"when",body_sha,state,created_at,due_at,about,legacy) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)',
            ("w5b6:trace", "ruling", "desk", "desk", "desk", "desk", "desk", "program:" + handle, handle,
             "now", "sha256:w5b6", "pending", now - 3600.0, now - 3600.0, "D-1"))


def test_w5b6_batched_now_health_and_reach_are_o1_sql(tmp_path, monkeypatch):
    """C23 (W5-B.6): the batched NOW read, program reach and unified mail health issue a constant number of SQL
    statements: N=100 programs adds zero statements over N=5 on the same fixture with one seeded overdue ruling, and
    a planted per-program query loop on ``Room.sessions`` breaks the same assertion."""
    from test_engine_program_summaries import assert_read_only
    from test_w4e_sql_trace_and_static_guards import _assert_constant, _bulk_world

    from engine.room import Room

    small = _bulk_world(tmp_path / "small", monkeypatch, 5)
    large = _bulk_world(tmp_path / "large", monkeypatch, 100)
    try:
        _w5b6_attach_history_port(small)
        _w5b6_attach_history_port(large)
        _w5b6_seed_pending_desk_ruling(small)
        _w5b6_seed_pending_desk_ruling(large)

        def calls(world):
            handles = list(world.handles)
            return {
                "sessions since": lambda: world.room.sessions(since=world.clock() - 5000, limit=200),
                "sessions by programs": lambda: world.room.sessions(
                    programs=handles, include_history=True, limit=200),
                "sessions by launcher": lambda: world.room.sessions(
                    launched_by=world.ids[:len(handles)], limit=200),
                "program reach": lambda: world.room.program_reach(handles, include_history=True),
                "mail health": lambda: world.room.mail_health(
                    sender="desk", kinds=("ruling", "notice"), overdue_pending_s=600.0),
            }

        small_calls, large_calls = calls(small), calls(large)
        for label in small_calls:
            result_small, sql_small = trace_sql_count(small.room, small_calls[label])
            result_large, sql_large = trace_sql_count(large.room, large_calls[label])
            assert_read_only(sql_small)
            assert_read_only(sql_large)
            assert (result_small["ok"] and result_large["ok"]
                    and result_small["error"] is None and result_large["error"] is None), (
                        label, result_small, result_large)
            _assert_constant(sql_small, sql_large, label)
        original = Room.sessions

        def per_program_sessions(self, **kwargs):
            answer = original(self, **kwargs)
            for handle in kwargs.get("programs") or ():
                self.store.read("SELECT COUNT(*) FROM meta_sessions WHERE program=?", (handle,))
            return answer

        with monkeypatch.context() as patch:
            patch.setattr(Room, "sessions", per_program_sessions)
            _, planted_small = trace_sql_count(small.room, small_calls["sessions by programs"])
            _, planted_large = trace_sql_count(large.room, large_calls["sessions by programs"])
        with pytest.raises(AssertionError):
            _assert_constant(planted_small, planted_large, "planted per-program sessions")
    finally:
        small.close()
        large.close()


# W6-Host-Store C23: removed body stores never become a parallel runtime authority again.
W6_HOST_DEAD_TABLES = frozenset((
    "events", "agy_records", "permissions", "incidents", "task_inputs", "working_store",
    "watch_coverage", "watch_notices", "row_sets", "rows", "row_parts", "row_keys",
    "row_diagnostics", "row_incidents", "inventory_duplicates_seen",
))
W6_HOST_RETIRED_FILES = (
    "scripts/claude_headless/projector.py", "scripts/claude_headless/rows.py",
    "scripts/claude_rows_compare.py", "docs/architecture/opc-rows.md",
)
W6_HOST_RETIRED_SYMBOLS = frozenset((
    "PaneReplaySource", "claude_phase_steps", "export_original", "reinstate_neon",
    "tool_step_read", "events_page",
))


def w6_host_retired_paths(root: Path) -> list[str]:
    """Find deleted owners or live references, ignoring tests, comments and archive-format strings."""
    found = [relative for relative in W6_HOST_RETIRED_FILES if (root / relative).exists()]
    for path in _w4e_production_files(root, roots=("scripts", "transcription-pane", "manager-v2")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = (node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    else node.id if isinstance(node, ast.Name)
                    else node.attr if isinstance(node, ast.Attribute) else None)
            if name in W6_HOST_RETIRED_SYMBOLS:
                found.append(f"{path.relative_to(root)}:{node.lineno}: {name}")
    return found


def w6_scripts_claude_live_imports(root: Path) -> list[str]:
    found = []
    for path in _w4e_production_files(root, roots=("scripts",)):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([node.module] if isinstance(node, ast.ImportFrom)
                     else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            if any(name and name.split(".")[-1] == "claude_live" for name in names):
                found.append(f"{path.relative_to(root)}:{node.lineno}")
    return found


def test_host_dead_tables_absent(tmp_path):
    from claude_headless.store import Store as HostStore

    store = HostStore(tmp_path / "host")
    try:
        def retained_dead_tables():
            tables = {row[0] for row in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return W6_HOST_DEAD_TABLES & tables
        assert not retained_dead_tables()
        for name in sorted(W6_HOST_DEAD_TABLES):
            store.db.execute(f'CREATE TABLE "{name}"(body TEXT)')
            assert retained_dead_tables() == {name}
            store.db.execute(f'DROP TABLE "{name}"')
    finally:
        store.db.close()


def test_rows_projector_deleted(tmp_path):
    assert not any((REPO / name).exists() for name in W6_HOST_RETIRED_FILES)
    for name in W6_HOST_RETIRED_FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
        assert name in w6_host_retired_paths(tmp_path)
        target.unlink()


def test_settled_trims_and_dead_host_paths_gone(tmp_path):
    assert w6_host_retired_paths(REPO) == []
    path = tmp_path / "scripts" / "returned_owner.py"
    path.parent.mkdir(parents=True)
    for name in sorted(W6_HOST_RETIRED_SYMBOLS):
        for code in (f"def {name}(): pass\n", f"owner.{name}()\n"):
            path.write_text(code, encoding="utf-8")
            assert any(name in hit for hit in w6_host_retired_paths(tmp_path))


def test_scripts_no_claude_live_import(tmp_path):
    assert w6_scripts_claude_live_imports(REPO) == []
    path = tmp_path / "scripts" / "returned_import.py"
    path.parent.mkdir(parents=True)
    for source in ("import claude_live\n", "from claude_live import host_row_fields\n"):
        path.write_text(source, encoding="utf-8")
        assert w6_scripts_claude_live_imports(tmp_path)


def test_w6_host_non_dan_manager_inputs_remain_synthetic(tmp_path):
    """The shared native parser must not turn automated Manager inputs into Dan's words."""
    from adapters import agy_transcript
    from test_w6_host_p4 import HOST, NATIVE, receipt_db

    assert "dan" not in agy_transcript.AUTOMATED_SENDERS
    senders = sorted(agy_transcript.AUTOMATED_SENDERS) + ["dan"]
    path = tmp_path / "host" / "host.sqlite3"
    receipt_db(path, [{"generation": 1, "native_session_id": NATIVE, "consumed": True,
                       "consumption_step": step, "stamp_sender_kind": sender, "original": f"Input {step}"}
                      for step, sender in enumerate(senders)])
    before = path.read_bytes()
    attribution = agy_transcript.read_synthetic_steps(path, HOST)
    assert path.read_bytes() == before
    for step, sender in enumerate(senders):
        row = {"native_type": "USER_INPUT", "native_session_id": NATIVE, "step_index": step, "text": f"Input {step}"}
        assert agy_transcript.synthetic(row, attribution) is (sender != "dan")
