"""Immutable W2-C P5 deletion guards and joined smoke, 8VYPIQ rev 2.

The scans inspect executable AST, not comments or historical prose. The smoke
uses real Store, Desk, Mail, Keeper, Room, MailWorker, Door and Strand objects.
Only the Door's native adapters and external source observations are inert.
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
import hashlib
import inspect
import json
from pathlib import Path
import re

import pytest

from engine.msg import Mail, MailWorker
from engine.room import Room
from engine.store import FILE_NAME
from engine.strand import Strand
from test_w2c_census_witness import (
    cutover_api, cutover_world, data, flip_kwargs, flip_pair, seed_callers,
)
from test_w2c_legacy_seams_inbox import desk_cli_bytes, real_door, real_keeper
from test_w2c_store_retirement import PROGRAM, RETIRED, SESSIONS, T0, rows, tables


SCRIPTS = Path(__file__).resolve().parent
OUTBOX = frozenset({
    ("strand", "msg"), ("desk", "msg"), ("msg", "desk"), ("seats", "msg"),
    ("msg", "seats"), ("sb", "msg"), ("alloc", "msg"),
})


def production_files(root):
    for path in sorted(Path(root).rglob("*.py")):
        if path.name.startswith("test_") or path.name == "conftest.py":
            continue
        if any(part in ("tests", "fixtures", "__pycache__") or part.startswith(".venv") for part in path.parts):
            continue
        yield path


def executable_nodes(tree):
    """Discard only docstring nodes; executable string constants remain visible."""
    docstrings = set()
    for parent in ast.walk(tree):
        if isinstance(parent, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if parent.body and isinstance(parent.body[0], ast.Expr):
                first = parent.body[0].value
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    docstrings.add(first)
    return [node for node in ast.walk(tree) if node not in docstrings]


def deleted_seams(root):
    findings = []
    for path in production_files(root):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in executable_nodes(tree):
            if isinstance(node, ast.Name) and node.id == "OnceCancelled":
                findings.append(f"{rel}:{node.lineno} OnceCancelled")
            if isinstance(node, ast.ClassDef) and node.name == "OnceCancelled":
                findings.append(f"{rel}:{node.lineno} OnceCancelled definition")
            if isinstance(node, ast.ImportFrom) and any(alias.name == "OnceCancelled" for alias in node.names):
                findings.append(f"{rel}:{node.lineno} OnceCancelled import")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                removed = (
                    rel == "engine/seats/__init__.py" and node.name in ("deliver", "prune_deliveries_step")
                    or rel == "engine/seats/address.py" and node.name in ("deliver", "elsewhere", "_record", "_outcome")
                    or rel == "engine/door.py" and node.name in ("settle", "_allowed")
                    or rel == "engine/keeper.py" and node.name == "_prune_deliveries_step"
                )
                if removed:
                    findings.append(f"{rel}:{node.lineno} retired definition {node.name}")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                name = ast.unparse(node.func)
                if name == "Door.settle" or name.endswith(".door.settle"):
                    findings.append(f"{rel}:{node.lineno} retired call {name}")
        if rel == "engine/desk/migrate.py":
            findings.append(f"{rel} obsolete historical importer")
    return findings


def retired_sql(root):
    findings = []
    for path in production_files(root):
        rel = path.relative_to(root).as_posix()
        if rel == "engine/msg/cutover.py":
            continue  # The explicitly permitted one-time importer.
        tree = ast.parse(path.read_text(encoding="utf-8"))
        historical = None
        if rel == "engine/desk/schema.py":
            assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                              and any(isinstance(t, ast.Name) and t.id == "DESK_SCHEMA" for t in node.targets))
            first = assignment.value.elts[0]
            historical = first.lineno, first.end_lineno
        for node in executable_nodes(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if historical and historical[0] <= node.lineno <= historical[1]:
                continue
            if rel == "engine/store.py":
                continue  # The closed retirement and FK-rebuild owner is separately exercised in P1.
            text = node.value
            for table in RETIRED:
                # A bare table name in a hydration tuple is executable SQL
                # data too, even though the FROM clause is a later f-string.
                if text == table or re.search(
                    rf"\b(?:FROM|JOIN|INTO|UPDATE|TABLE(?:\s+IF\s+(?:NOT\s+)?EXISTS)?|ON)"
                    rf"\s+[\"`\[]?{re.escape(table)}\b", text, re.IGNORECASE,
                ):
                    findings.append(f"{rel}:{node.lineno} retired SQL table {table}")
    return findings


def retired_file_writes(root):
    """Small path-flow scan: aliases, path builders, write methods and open modes."""
    findings = []
    for path in production_files(root):
        rel = path.relative_to(root).as_posix()
        if rel == "engine/msg/cutover.py":
            continue  # Its explicitly specified post-commit retire/rename acts.
        tree = ast.parse(path.read_text(encoding="utf-8"))
        global_aliases, returns = {}, {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        global_aliases.setdefault(target.id, []).append(node.value)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                returns[node.name] = [n.value for n in ast.walk(node) if isinstance(n, ast.Return) and n.value]

        def scope_nodes(scope):
            pending = [scope]
            while pending:
                node = pending.pop()
                if node is not scope and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                yield node
                pending.extend(ast.iter_child_nodes(node))

        def text(expression, aliases):
            # Finite graph traversal, not recursive string expansion. Reused
            # names and cyclic path aliases cannot make the scan exponential.
            pending, visited, tokens = [expression], set(), set()
            while pending:
                node = pending.pop()
                if id(node) in visited:
                    continue
                visited.add(id(node))
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    tokens.add(node.value)
                elif isinstance(node, ast.Name):
                    tokens.add(node.id)
                    pending.extend(aliases.get(node.id, ()))
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    tokens.add(node.func.id)
                    pending.extend(returns.get(node.func.id, ()))
                pending.extend(ast.iter_child_nodes(node))
            return " ".join(sorted(tokens))

        def retired(value):
            value = value.lower()
            inbox = "oc_inbox_agent.py" in rel or "inbox-agent" in value or "inbox_dir" in value
            return (
                "log.jsonl" in value and inbox
                or inbox and "state.json" in value
                or inbox and re.search(r"\btmp\b", value) is not None
                or "ledger.json" in value and ("strand" in rel or "strand" in value)
                or "ledger.lock" in value and ("strand" in rel or "strand" in value)
                or "desk-wakes" in value and (".sh" in value or "mkdir" in value)
                or ("asks" in value or "ask_dir" in value) and ".json" in value
                or "doorbells" in value and ".json" in value
            )

        scopes = [tree, *(node for node in ast.walk(tree)
                          if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))]
        for scope in scopes:
            nodes = list(scope_nodes(scope))
            aliases = {name: list(values) for name, values in global_aliases.items()}
            for node in nodes:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            aliases.setdefault(target.id, []).append(node.value)
            for node in nodes:
                if not isinstance(node, ast.Call):
                    continue
                function = node.func
                target, writable = None, False
                if isinstance(function, ast.Attribute) and function.attr in (
                    "write_text", "write_bytes", "touch", "mkdir",
                ):
                    target, writable = function.value, True
                elif (isinstance(function, ast.Name) and function.id == "open") or (
                    isinstance(function, ast.Attribute) and function.attr == "open"
                ):
                    module_open = isinstance(function, ast.Attribute) and (
                        isinstance(function.value, ast.Name) and function.value.id in ("io", "os", "builtins", "aiofiles")
                    )
                    method = isinstance(function, ast.Attribute) and not module_open
                    target = function.value if method else node.args[0] if node.args else None
                    position = 0 if method else 1
                    mode = node.args[position] if len(node.args) > position else next(
                        (keyword.value for keyword in node.keywords if keyword.arg == "mode"), ast.Constant("r")
                    )
                    writable = isinstance(mode, ast.Constant) and isinstance(mode.value, str) and any(
                        flag in mode.value for flag in ("a", "w", "x", "+")
                    )
                    if module_open and isinstance(function.value, ast.Name) and function.value.id == "os":
                        writable = bool({"O_WRONLY", "O_RDWR", "O_CREAT", "O_APPEND", "O_TRUNC"} & {
                            item.attr for item in ast.walk(mode) if isinstance(item, ast.Attribute)
                        })
                elif isinstance(function, ast.Name) and any(
                    word in function.id.lower() for word in ("write", "save")
                ) and node.args:
                    target, writable = node.args[0], True
                if target is not None and writable and retired(text(target, aliases)):
                    findings.append(f"{rel}:{node.lineno} a write to retired file storage")
    return findings


def test_post_w2c_no_bypass_and_deleted_seams_guards(tmp_path):
    import oc_inbox_agent
    import test_engine_guards as guards
    from test_w2b_batch_separation import native_sites

    # Apply the real Guard 3 checker to all five new files. Existing foundation
    # violations in other owners are not new test-authoring violations.
    guard_scope = tmp_path / "guard3"
    guard_scope.mkdir()
    new_files = sorted(SCRIPTS.glob("test_w2c_*.py"))
    assert len(new_files) == 5
    for path in new_files:
        (guard_scope / path.name).write_bytes(path.read_bytes())
    assert guards.store_file_openers(guard_scope, guard_scope / "engine") == []
    findings = deleted_seams(SCRIPTS)
    assert findings == [], f"W2-C must delete the executable legacy delivery seams: {findings}"
    assert [(path, owner, kind) for path, owner, kind, line in native_sites(SCRIPTS)] == [
        ("engine/switchboard/actions.py", "wake", "Door.send"),
    ]
    api = cutover_api()
    source = Path(api.__file__).read_text(encoding="utf-8")
    assert "_ONE_TIME_W2_WITNESS_ONLY" in source
    assert "_ONE_TIME_W2_WITNESS_ONLY" not in getattr(api, "__all__", ())
    native = (SCRIPTS / "claude_headless" / "census.py").read_text(encoding="utf-8")
    assert "_ONE_TIME_W2_WITNESS_ONLY" not in native and "engine.msg.cutover" not in native
    assert guards.OUTBOX_WRITES == OUTBOX
    sample = tmp_path / "outbox-scan"
    owners = {"sb": "switchboard"}
    for own, extra in sorted(OUTBOX):
        folder = sample / owners.get(own, own)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"to_{extra}.py").write_text(
            f"def outbox(store):\n    with store.write(('{own}', '{extra}')) as tx:\n        pass\n",
            encoding="utf-8",
        )
    assert guards.foreign_writes(sample) == []
    for violation in (
        "def bad(store, modules):\n    with store.write(modules): pass\n",
        "def bad(store):\n    with store.write(('seats','meta')): pass\n",
        "def bad(store):\n    with store.write(('seats','msg','desk')): pass\n",
    ):
        (sample / "seats" / "bad.py").write_text(violation, encoding="utf-8")
        assert guards.foreign_writes(sample)
    assert guards.foreign_writes(guards.ENGINE) == []
    assert guards.seats_imports_meta_or_switchboard(guards.ENGINE) == []
    assert "engine.msg" not in guards.ALLOWED["switchboard"]
    assert guards.engine_imports_beyond(guards.ENGINE, "switchboard") == []
    guard_tests = [node for node in ast.parse(Path(guards.__file__).read_text(encoding="utf-8")).body
                   if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")]
    assert any("prompt_drift" in ast.unparse(node) for node in guard_tests), "Preserve the W1-F3 keep-both guard"
    assert any("policy" in ast.unparse(node).lower() and any(
        word in ast.unparse(node).lower() for word in ("reader", "banned", "outside", "private")
    ) for node in guard_tests), "Preserve the W1-F3 policy-reader guard"
    assert "session.context" in oc_inbox_agent.RECORD_ONLY
    assert callable(getattr(Room, "policy", None)) and callable(getattr(Room, "active_conductor_blocker", None))


def test_post_w2c_zero_retired_tables_and_file_writes(tmp_path):
    queries = retired_sql(SCRIPTS)
    writers = retired_file_writes(SCRIPTS)
    assert queries == [] and writers == [], f"Retired SQL references: {queries}; retired file writers: {writers}"
    # The independent scans must have teeth, including split path variables.
    planted = tmp_path / "production"
    planted.mkdir()
    (planted / "oc_inbox_agent.py").write_text(
        'from pathlib import Path\n'
        'def bad(state_dir):\n'
        '    target = Path(state_dir) / "log.jsonl"\n'
        '    with target.open("a") as handle: handle.write("A forbidden append")\n',
        encoding="utf-8",
    )
    (planted / "bad_sql.py").write_text(
        'def bad(store):\n    return store.read("SELECT * FROM sb_digest")\n', encoding="utf-8",
    )
    assert retired_file_writes(planted) and retired_sql(planted)
    (planted / "oc_inbox_agent.py").write_text(
        'def history(path):\n    return path.read_text()\n', encoding="utf-8",
    )
    assert retired_file_writes(planted) == [], "Historical reads are not forbidden writes"
    cutover = (SCRIPTS / "engine" / "msg" / "cutover.py").read_text(encoding="utf-8")
    cutover_tree = ast.parse(cutover)
    assert not any(isinstance(node, ast.Constant) and isinstance(node.value, str)
                   and re.search(r"/proc/(?:\*|[^/]+)/fd(?:info)?(?:/|$)", node.value)
                   for node in executable_nodes(cutover_tree))
    # F-11/F-12 and F37 are aborts on unchanged old authority, never a forced
    # process termination or mutation of a published runtime snapshot.
    prohibited = {"os.kill", "os.killpg", "signal.raise_signal"}
    assert not any(isinstance(node, ast.Call) and ast.unparse(node.func) in prohibited
                   for node in executable_nodes(cutover_tree))
    for node in executable_nodes(cutover_tree):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        if name.endswith((".rmtree", ".unlink", ".rename", ".replace", ".chmod")):
            path_arguments = " ".join(ast.unparse(argument) for argument in node.args)
            assert "/var/lib/opencode-companion/runtime" not in path_arguments


def seed_parity_card(store):
    """A real, non-empty historical card with no delivery obligation to remap."""
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_runs(run_id,state,started_at_ms,finished_at_ms)"
                   " VALUES ('DK-W2C-PARITY','finished',?,?)", (int(T0 * 1000), int(T0 * 1000)))
        tx.execute(
            "INSERT INTO desk_rulings(ruling_id,run_id,item_ref,program_ap,outcome,state,"
            "written_at_ms,written_day,delivery_state,updated_seq,updated_at_ms)"
            " VALUES ('DR-W2C-PARITY','DK-W2C-PARITY','parity-card',?,'to-dan','active',?,'2027-01-15','none',1,?)",
            (PROGRAM, int(T0 * 1000), int(T0 * 1000)),
        )
        tx.execute("INSERT INTO desk_ruling_bodies(ruling_id,title,question,ruling_text,recommend)"
                   " VALUES ('DR-W2C-PARITY','The existing card','Keep this card readable.',"
                   "'This is the exact pre-flip ruling.','Keep the existing behavior.')")
        chain = hashlib.sha256(b"An existing Desk sequence witness").hexdigest()
        tx.execute("INSERT INTO desk_seq_log VALUES (1,?)", (chain,))
        tx.execute("UPDATE desk_counters SET value=1,text_value=? WHERE key='ruling_seq'", (chain,))
        tx.execute("UPDATE desk_counters SET text_value=? WHERE key='ruling_chain_hash'", (chain,))


def test_post_flip_desk_history_cards_and_smoke_parity(tmp_path, monkeypatch, capsys):
    import engine.desk as desk_api
    import oc_inbox_agent as inbox
    from engine.desk import Desk
    from engine.seats import batch

    with cutover_world(tmp_path, monkeypatch) as world:
        api = cutover_api()
        seed_callers(world, dormant_neon=False)
        door, adapters = real_door(world.store)
        world.seats.door = door
        keeper = real_keeper(world.store, world.seats)
        assert keeper.mail.desk_mirror is desk_api.mirror_mail
        assert keeper.mail.return_mirror is batch.on_mail_returned
        keeper.mail.meta = world.meta  # Real Meta over the indexed three-runtime fixture.
        keeper.mail.spawn = lambda *args, **kwargs: None
        mail = keeper.mail
        desk = Desk(world.store, mail=mail)
        seed_parity_card(world.store)
        baseline = desk_cli_bytes(desk, capsys)
        assert json.loads(baseline[0])["count"] == 1 and len(json.loads(baseline[1])) == 1
        result = data(api.import_and_flip(world.store, dry_run=False, **flip_kwargs(api, world)))
        assert result["phase"] == "live" and flip_pair(world.store) == (1, "live")
        assert not (RETIRED & tables(world.store))
        assert desk_cli_bytes(desk, capsys) == baseline, "Existing Desk history and cards retain their exact JSON bytes"
        mail.require_live()
        common = dict(sender=f"session:{SESSIONS['claude']}", authority="manager", sender_actor="manager",
                      sender_class="standing_role", author_kind="agent_steer", program=PROGRAM)
        steer = mail.send(key="w2c-smoke-steer", kind="steer", recipient=f"program:{PROGRAM}",
                          body="The live steer reaches the current Conductor.", **common)
        ask = mail.send(key="w2c-smoke-ask", kind="ask", recipient=f"session:{SESSIONS['opencode']}",
                        body="The live ask reaches OpenCode.", **common)
        desk.create_run(
            "DK-W2C-SMOKE", "Desk-101", "B0101",
            [{"ref": "B0101.1", "inbox_n": 101, "program": PROGRAM,
              "reply_address": f"session:{SESSIONS['antigravity']}", "accepted": True}],
            state="running", desk_session=SESSIONS["claude"], now_ms=int(T0 * 1000),
        )
        ruling, delivery, created = desk.commit_ruling(
            "DK-W2C-SMOKE", "B0101.1",
            {"outcome": "settled", "title": "A live ruling", "question": "Keep the existing functionality?",
             "ruling": "Keep it working through the one mailbox.", "recommend": "Proceed.", "notes": [], "rests_on": []},
            delivery={"target_address": f"session:{SESSIONS['antigravity']}", "route_kind": "direct_steer",
                      "voice_label": "Desk-101", "message_text": "The live Desk ruling reaches Neon."},
            now_ms=int(T0 * 1000),
        )
        assert created
        strand = Strand(world.store, mail=mail, clock=lambda: T0)
        loss = strand.record_losses_and_notify(
            [{"job": "w2c-live-loss", "cause": "lost_shell", "lost_at": T0 - 1,
              "noted_at": T0, "status": "found"}],
            session=SESSIONS["claude"], notice_body="A live Strand loss reaches its owner.",
            notice_key="w2c-smoke-strand", now=T0,
        )
        expected = {steer["id"], ask["id"], loss["notice"]["id"]}
        ruling_messages = rows(world.store, "SELECT * FROM msg_messages WHERE about=?", (ruling["id"],))
        assert len(ruling_messages) == 1
        expected.add(ruling_messages[0]["id"])
        keeper._mail_step(T0)
        assert not any(adapter.calls for adapter in adapters.values()), "Keeper Mail.step performs no native input"
        workers = {runtime: MailWorker(world.store, runtime, mail=mail, door=door, clock=lambda: T0)
                   for runtime in SESSIONS}
        for worker in workers.values():
            worker.run_once(now=T0)
        for message_id in expected:
            message = rows(world.store, "SELECT * FROM msg_messages WHERE id=?", (message_id,))[0]
            assert message["state"] == "delivered", message
            receipt = door.look(message["delivered_to"], message["native_message_id"])
            assert receipt is not None and receipt.state == "delivered"
            attempts = rows(world.store, "SELECT * FROM msg_attempts WHERE message=?", (message_id,))
            assert len(attempts) == 1 and attempts[0]["write_started_at"] is not None
            assert attempts[0]["state"] == "admitted"
        answer = mail.answer(
            ask["id"], body="The ask is answered explicitly in Mail.", sender=f"session:{SESSIONS['opencode']}",
            sender_session=SESSIONS["opencode"], authority="worker", sender_actor="worker",
            sender_class="worker", author_kind="agent_steer", key="w2c-smoke-answer",
        )
        workers["claude"].run_once(now=T0)
        assert rows(world.store, "SELECT answered_by FROM msg_messages WHERE id=?", (ask["id"],))[0]["answered_by"] == answer["id"]
        room = Room.over(world.store, meta=world.meta, seats=world.seats, clock=lambda: T0)
        assert room.mail_get(answer["id"], body=True)["data"]["state"] == "delivered"
        assert room.mail_pending()["items"] == []
        inherited = room.mail_inherited(open_only=True)
        assert inherited["error"] is None and inherited["coverage"]["store"] == "ok"
        assert desk.ruling_by_id(ruling["id"])["sent"]["state"] == "delivered"
        assert {runtime for runtime, adapter in adapters.items() if adapter.calls} == set(SESSIONS)
        monkeypatch.setattr(inbox, "STATE_DIR", world.dirs["inbox_dir"])
        inbox.log_event("in", state_dir=world.dirs["inbox_dir"], now=T0,
                        text="The post-flip inbox fact stays in SQLite.")
        assert not (world.dirs["inbox_dir"] / "log.jsonl").exists()
        assert not list(world.dirs["ask_dir"].glob("*.json"))
        assert not list((world.state / "doorbells").glob("*.json"))
        assert not list(world.dirs["desk_wakes_dir"].glob("*.sh"))
        assert not (world.dirs["strands_dir"] / "ledger.json").exists()
