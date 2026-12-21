"""Failing-first tests for G6AZTC:
A · Reply segments into L1 (only Dan's words) and V2 turn sender/reply_source from Room.messages.
B · New Manager and sub-session openers into L1 with template/Dan split.
C · Blank line after `[M-<id>]` in `compose_delivered_text` so opening Markdown headings render.
"""
from __future__ import annotations

import hashlib
import http.client
from http.server import ThreadingHTTPServer
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PANE = ROOT / "transcription-pane"
V2 = ROOT / "manager-v2"
for _p in (str(SCRIPTS), str(PANE), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import oc_client  # noqa: E402
import oc_seat  # noqa: E402
from engine import identity  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.msg.worker import compose_delivered_text  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema, store as neon_gate_store  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import (  # noqa: E402
    messages as state_messages,
    process as state_process,
    schema as state_schema,
    sessions as state_sessions,
    start_write_modules,
)
from engine.store import Store  # noqa: E402
from engine.supervision import schema as sup_schema  # noqa: E402
from memory import l1_history  # noqa: E402
import server  # noqa: E402
import importlib.util  # noqa: E402


def _load_v2_reader():
    pkg_name = "manager_v2_g6aztc"
    if pkg_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            pkg_name,
            V2 / "__init__.py",
            submodule_search_locations=[str(V2)],
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = mod
        spec.loader.exec_module(mod)
    return importlib.import_module(f"{pkg_name}.reader")


INIT_CGROUP_NS = "cgroup:[4026531835]"
TEAM = "fixture-team.cloudflareaccess.com"
AUD = "fixture-aud-g6aztc"
EMAIL = "dan@example.test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fixture-kid-g6aztc"


def _dan_door_header() -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {
            "aud": [AUD],
            "iss": "https://" + TEAM,
            "email": EMAIL,
            "iat": now,
            "nbf": now,
            "exp": now + 600,
            "type": "app",
            "sub": "fixture-user",
        },
        KEY,
        algorithm="RS256",
        headers={"kid": KID},
    )
    return {"Cf-Access-Jwt-Assertion": token}


def _verifier():
    from cloudflare_access import AccessVerifier

    keys = {
        "keys": [
            {
                **json.loads(RSAAlgorithm.to_jwk(KEY.public_key())),
                "kid": KID,
                "alg": "RS256",
                "use": "sig",
            }
        ]
    }
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda _url: keys)


def _setup_attested_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    ns_link = tmp_path / "ns_oc-manager-app"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / "cg_oc-manager-app"
    cg.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)

    cfg = tmp_path / "ownership.toml"
    cfg.write_text(
        '[[message_key_families]]\npiece = "F5"\nprefixes = ["deadline:", "base-gone:"]\n\n'
        '[[message_key_families]]\npiece = "F1"\nprefixes = ["login-expiring:", "signin-age:", "login-config-missing:", "login-recover:", "claude-refusal:"]\n\n'
        '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\ninterfaces = ["X14"]\nstore_modules = []\n\n'
        '[[extension_fillers]]\npiece = "F5"\nfactory = "engine.supervision.hooks:build_f5_fillers"\n'
        # [ap:40QKKD] rev 5 §5.5: F5 X6 deleted, X7 seal retirement added.
        'interfaces = ["X1", "X2", "X3", "X5", "X7", "X13", "X19", "X20", "X22"]\nstore_modules = ["supervision"]\n\n'
        '[[extension_fillers]]\npiece = "F1"\nfactory = "engine.login.fillers:build_fillers"\n'
        'interfaces = ["X1", "X3", "X4", "X13", "X15"]\nstore_modules = []\n\n'
        '[[extension_fillers]]\npiece = "F3"\nfactory = "engine.alloc.fillers:build_f3_fillers"\n'
        'interfaces = ["X1", "X7"]\nstore_modules = ["alloc"]\n\n'
        '[[non_session_actors]]\nid = "app:oc-manager-app"\nkind = "app"\nunit = "oc-manager-app.service"\n'
        'acts = ["own_failure", "mail", "close", "seal", "reopen", "pause", "pairing", "new_manager", "resume"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)


def _open_full_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    for mod in (
        state_schema,
        alloc_schema,
        app_schema,
        sup_schema,
        login_schema,
        mark_schema,
        neon_gate_schema,
        purge_schema,
        refusals_schema,
    ):
        mod.ensure(store)
    return store


class _AppServer:
    def __init__(self, **owners: Any) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        for k, v in owners.items():
            setattr(self.httpd, k, v)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self.thread.start()

    def call(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None):
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Content-Type": "application/json"} if payload is not None else {}
        hdrs.update(headers or {})
        conn = http.client.HTTPConnection(*self.httpd.server_address, timeout=10)
        try:
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            ans = (
                json.loads(raw)
                if raw and resp.getheader("Content-Type", "").startswith("application/json")
                else None
            )
            return resp.status, ans
        finally:
            conn.close()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


# --------------------------------------------------------------------------- Item C


def test_c_compose_delivered_text_places_blank_line_after_m_id() -> None:
    """Every delivered message places an empty line after [M-<id>] so line-1 Markdown headings render."""
    dan_row = {
        "id": 11677,
        "kind": "steer",
        "sender": "app:oc-manager-app",
        "body": "# Important Heading\n\nBody paragraph.",
    }
    delivered = compose_delivered_text(dan_row, dan_row)
    assert delivered == "[M-11677]\n\n# Important Heading\n\nBody paragraph."

    ring_row = {
        "id": 11680,
        "kind": "ring",
        "sender": "cc-mgr-1",
        "body": "session cc-worker finished M-11679",
        "rang_on": "covered:done",
    }
    delivered_ring = compose_delivered_text(
        ring_row,
        ring_row,
        rang_on="covered:done",
        fork_report={"receipt_ap": "[ap:REC001]", "human_page_ap": "[ap:HUM001]"},
    )
    assert delivered_ring.startswith("[M-11680]\n\nsession cc-worker finished M-11679\n")
    assert "(rang_on: covered:done)" in delivered_ring
    assert "receipt_ap: [ap:REC001] · human_page_ap: [ap:HUM001]" in delivered_ring

    ask_row = {"id": 11691, "kind": "ask", "sender": "ses_cond", "body": "## Question\n\nShould we proceed?"}
    delivered_ask = compose_delivered_text(ask_row, ask_row)
    assert delivered_ask.startswith("[M-11691]\n\n## Question\n\nShould we proceed?\n")
    assert "M-11691 --file <path>" in delivered_ask

    empty_row = {"id": 11699, "kind": "notice", "sender": "engine", "body": ""}
    assert compose_delivered_text(empty_row, empty_row) == "[M-11699]"


# --------------------------------------------------------------------------- Item B


def test_b_new_manager_and_sub_session_openers_reach_l1_with_template_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Primary and sub-session App launches record dan_app + segments so ONLY Dan's words enter L1."""
    _setup_attested_app(tmp_path, monkeypatch)
    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text("boot-g6\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)

    store = _open_full_store(tmp_path)
    counter = [0]

    class _Host:
        def call(self, method: str, **params: Any) -> dict[str, Any]:
            if method != "launch":
                return {"ok": True}
            counter[0] += 1
            sid = f"cc-mgr-{counter[0]}"
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row={
                        "id": sid,
                        "engine": "claude",
                        "program": None,
                        "program_kind": "freestanding",
                        "socket": None,
                        "parent": params.get("parent"),
                        "role": params["role"],
                        "requested_model": params.get("model"),
                        "generation": 1,
                        "boot_id": "boot-g6",
                        "binding_sha256": hashlib.sha256(sid.encode()).hexdigest(),
                        "seat": params.get("seat"),
                        "run_dir": str(tmp_path / sid),
                        "cwd": params.get("cwd") or str(tmp_path),
                        "effort": params.get("effort") or "high",
                        "close_on_done": 0,
                    },
                    start_args=params.get("start_args"),
                    now=500.0,
                )
            return {"session": sid}

    monkeypatch.setattr(
        server._first_messages,
        "get",
        lambda: {"manager": "Greetings! Please node.read.", "subSession": "Sub template:\n\nReason: "},
    )

    srv = _AppServer(
        store=store,
        room=Room.over(store),
        access_verifier=_verifier(),
        host=_Host(),
        attestation_env={},
    )
    try:
        template = "Greetings! Please node.read.\n\nThis is going to be Manager-Session-442."
        dan_words = "Start with the L1 audit and keep only my words."
        opening = f"{template}\n\n{dan_words}"
        segs = [{"kind": "quote", "text": template}, {"kind": "dan", "text": dan_words}]

        # 1. Primary launch with template + Dan's words -> dan_app + reply_segments_json -> ONLY Dan's words in L1.
        st, r1 = srv.call(
            "POST",
            "/api/launch-manager",
            {
                "operationId": "op-prim-split",
                "engine": "claude",
                "model": "anthropic/claude-opus-5-5",
                "effort": "high",
                "name": "Manager-Session-442",
                "number": 442,
                "opening": opening,
                "original": opening,
                "reply_segments": segs,
                "cwd": str(tmp_path),
            },
            headers=_dan_door_header(),
        )
        assert st == 200, r1
        m1 = Room.over(store).message(r1["message_id"])["data"]
        assert m1["author_kind"] == "dan_app"
        assert m1["original_text"] == opening
        assert json.loads(m1["reply_segments_json"]) == segs
        verdict = l1_history.classify_message(m1)
        assert verdict.promote is True
        assert verdict.dan_texts == (dan_words,)
        assert verdict.quote_texts == (template,)
        doc = l1_history.make_message_doc(m1, session_name="Manager-Session-442", engine="claude")
        assert doc is not None
        l1_body = "\n".join(c["text"] for c in doc["chunks"][2:])
        assert dan_words in l1_body
        assert "Greetings! Please node.read." not in l1_body
        assert len(doc["companions"]) == 1

        # 2. Primary launch template-only (no original / no Dan words) -> stays app_notice (zero template in L1).
        st, r2 = srv.call(
            "POST",
            "/api/launch-manager",
            {
                "operationId": "op-prim-template-only",
                "engine": "claude",
                "model": "anthropic/claude-opus-5-5",
                "effort": "high",
                "name": "Manager-Session-443",
                "opening": template,
                "cwd": str(tmp_path),
            },
            headers=_dan_door_header(),
        )
        assert st == 200, r2
        m2 = Room.over(store).message(r2["message_id"])["data"]
        assert m2["author_kind"] == "app_notice"
        assert m2["original_text"] is None
        assert l1_history.classify_message(m2).promote is False

        # 3. Sub-session launch with template + Dan's reason -> dan_app + segments -> ONLY Dan's reason in L1.
        sub_tpl = "Sub template for 443-a.\n\nReason for this sub-session:"
        sub_dan = "Investigate the backup timer without interrupting primary."
        sub_opening = f"{sub_tpl} {sub_dan}"
        sub_segs = [{"kind": "quote", "text": sub_tpl}, {"kind": "dan", "text": sub_dan}]
        st, r3 = srv.call(
            "POST",
            "/api/launch-manager",
            {
                "operationId": "op-sub-split",
                "engine": "claude",
                "model": "anthropic/claude-opus-5-5",
                "effort": "high",
                "subSessionOf": 443,
                "name": "Manager-Session-443-a",
                "opening": sub_opening,
                "original": sub_opening,
                "reply_segments": sub_segs,
                "cwd": str(tmp_path),
            },
            headers=_dan_door_header(),
        )
        assert st == 200, r3
        m3 = Room.over(store).message(r3["message_id"])["data"]
        assert m3["author_kind"] == "dan_app"
        assert m3["original_text"] == sub_opening
        assert json.loads(m3["reply_segments_json"]) == sub_segs
        v3 = l1_history.classify_message(m3)
        assert v3.promote is True
        assert v3.dan_texts == (sub_dan,)
        assert v3.quote_texts == (sub_tpl,)
    finally:
        srv.close()
        store.close()


# --------------------------------------------------------------------------- Item A (V2 reader sender & reply_source)


def test_a_v2_reader_exposes_real_message_sender_and_reply_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V2 turns_payload and turn_capture expose real Room.messages sender/sender_label and reply_source."""
    reader = _load_v2_reader()
    store = _open_full_store(tmp_path)
    monkeypatch.setattr(reader.marks_bridge, "USE_DEFAULT_ENGINE_DB", tmp_path / "engine.sqlite3")

    mgr_sid = "cc-11111111-2222-4333-8444-555555555555"
    desk_sid = "cc-22222222-2222-4333-8444-555555555555"
    transcript = tmp_path / "mgr.jsonl"
    transcript.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "user",
                        "uuid": "nat-dan-1",
                        "timestamp": "2026-12-17T22:00:00Z",
                        "message": {"role": "user", "content": "[M-1]\n\n# Dan heading\n\nMy actual words."},
                    }
                ),
                json.dumps(
                    {
                        "type": "user",
                        "uuid": "nat-desk-1",
                        "timestamp": "2026-12-17T22:01:00Z",
                        "message": {"role": "user", "content": "[M-2]\n\n[desk:DR-20261217-001] Desk ruling."},
                    }
                ),
                json.dumps(
                    {
                        "type": "attachment",
                        "uuid": "att-job-1",
                        "timestamp": "2026-12-17T22:02:00Z",
                        "attachment": {
                            "type": "queued_command",
                            "prompt": "[M-3]\n\nWatch alert from check-in.",
                            "source_uuid": "nat-job-1",
                            "delivery_id": "del-job-1",
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "attachment",
                        "uuid": "att-task-1",
                        "timestamp": "2026-12-17T22:02:30Z",
                        "attachment": {
                            "type": "queued_command",
                            "prompt": "<task-notification>done</task-notification>",
                            "source_uuid": "nat-task-1",
                            "origin": {"kind": "task-notification"},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "assistant",
                        "uuid": "a-1",
                        "timestamp": "2026-12-17T22:03:00Z",
                        "message": {
                            "id": "msg_asst_1",
                            "model": "claude-opus-5-5",
                            "content": [{"type": "text", "text": "Got it."}],
                        },
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, engine_session_id, role, seat, seat_number, holds_seat, "
                "program_kind, close_on_done, covered_seq, started_at, transcript_path, label) VALUES "
                "(?, 'claude', '11111111-2222-4333-8444-555555555555', 'manager', 'role:primary', 441, 1, "
                "'freestanding', 0, 0, 100.0, ?, 'Manager-Session-441')",
                (mgr_sid, str(transcript)),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, program_kind, close_on_done, covered_seq, "
                "started_at, label) VALUES (?, 'claude', 'desk', 0, 'freestanding', 0, 0, 101.0, 'Desk-12')",
                (desk_sid,),
            )
            tx.execute(
                "INSERT INTO messages (id, key, kind, sender, \"to\", body, wake, delivery, created_at, state, "
                "passed_to, native_id, claims, door, original_text, author_kind) VALUES "
                "(1, 'k-dan', 'steer', 'app:oc-manager-app', ?, '# Dan heading', 'now', 'steer', 102.0, 'passed', ?, 'nat-dan-1', 1, 'cloudflare_access:dan@example.test', '# Dan heading', 'dan_app'),"
                "(2, 'k-desk', 'steer', ?, ?, '[desk:DR-20261217-001]', 'now', 'steer', 103.0, 'passed', ?, 'nat-desk-1', 1, NULL, NULL, 'agent'),"
                "(3, 'k-job', 'ring', 'job:oc-check-in', ?, 'Watch alert', 'now', 'steer', 104.0, 'passed', ?, 'nat-job-1', 1, NULL, NULL, 'job')",
                (mgr_sid, mgr_sid, desk_sid, mgr_sid, mgr_sid, mgr_sid, mgr_sid),
            )

        room = Room.over(store)
        payload = reader.turns_payload(room, mgr_sid)
        turns = payload["turns"]
        assert len(turns) == 5

        dan_turn, desk_turn, job_turn, task_turn, asst_turn = turns

        # Every turn carries reply_source so desktopV2Reply / phoneV2Reply can open Reply.
        for t in turns:
            assert t.get("reply_source") == {
                "session_id": mgr_sid,
                "title": "Manager-Session-441",
                "archived": False,
            }

        assert dan_turn["sender"] == "app:oc-manager-app"
        assert dan_turn["author_kind"] == "dan_app"

        assert desk_turn["sender"] == desk_sid
        assert desk_turn["author_kind"] == "agent"
        assert desk_turn["sender_label"] == "Desk-12"

        assert job_turn["sender"] == "job:oc-check-in"
        assert job_turn["author_kind"] == "job"
        assert job_turn["sender_label"] == "job:oc-check-in"

        assert task_turn["sender"] == "not recorded"
        assert task_turn["sender_label"] == "task notification"

        # turn_capture preserves sender/sender_label for Starred items' replyTo.
        cap = reader.turn_capture(room, desk_turn["subject"])
        assert cap is not None
        assert cap["fields"]["sender"] == desk_sid
        assert cap["fields"]["sender_label"] == "Desk-12"
    finally:
        store.close()


def test_a_archived_history_turns_join_real_history_archive_aliases_against_room_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real HistoryArchive.events() top-level aliases join Room.messages on rowed and unrowed archived sessions."""
    import types

    pane_tests = str(PANE / "tests")
    if pane_tests not in sys.path:
        sys.path.insert(0, pane_tests)
    import history_archive
    import history_fixture as hf

    reader = _load_v2_reader()
    store = _open_full_store(tmp_path)
    monkeypatch.setattr(reader.marks_bridge, "USE_DEFAULT_ENGINE_DB", tmp_path / "engine.sqlite3")

    rowed_uuid = "33333333-2222-4333-8444-555555555555"
    unrowed_uuid = "44444444-2222-4333-8444-555555555555"
    rowed_sid = f"cc-{rowed_uuid}"
    unrowed_sid = f"cc-{unrowed_uuid}"
    desk_sid = "cc-55555555-2222-4333-8444-555555555555"

    archive_path = tmp_path / "archive.sqlite3"
    arch = hf.Archive(archive_path)
    t0 = 1_792_000_000_000
    for sid, raw_uuid, title in (
        (rowed_sid, rowed_uuid, "Manager-Session-440"),
        (unrowed_sid, unrowed_uuid, "Manager-Session-439"),
    ):
        arch.add(
            f"claude:{sid}",
            turns=[
                {**hf.user(0, t0, "[M-10]\n\nMy archived words."), "id": f"nat-dan-{sid}"},
                {**hf.user(1, t0 + 1000, "[M-11]\n\n[desk:DR-20261217-002] Desk ruling."), "id": f"nat-desk-{sid}"},
                {**hf.user(2, t0 + 2000, "Pre-C7 archived prompt"), "id": f"nat-pre-c7-{sid}"},
                {
                    **hf.user(3, t0 + 3000, "<task-notification>done</task-notification>", origin="task-notification"),
                    "id": f"nat-task-{sid}",
                },
                {**hf.assistant(4, t0 + 4000, "Archived answer."), "id": f"msg-asst-{sid}"},
            ],
            title=title,
            role="manager",
            source=hf.host_record(raw_uuid, role="manager"),
        )
    arch.close()

    real_archive = history_archive.HistoryArchive(
        settings=lambda: types.SimpleNamespace(archive_path=str(archive_path))
    )
    # Prove the real HistoryArchive.events() contract: top-level aliases, never a nested record dict.
    raw_page = real_archive.events(f"claude:{rowed_sid}")
    assert raw_page["events"], "real archive must return archived events"
    assert raw_page["events"][0]["aliases"] == [f"nat-dan-{rowed_sid}"]
    assert "record" not in raw_page["events"][0]

    monkeypatch.setattr(reader, "_history", lambda: real_archive)

    try:
        with store.write("state") as tx:
            # [ap:40QKKD] rev 5 §2.1/§2.2: live_state='stopped' replaces retired close_requested_at for historical copy_decision.
            tx.execute(
                "INSERT INTO sessions (id, engine, engine_session_id, role, holds_seat, program_kind, "
                "close_on_done, covered_seq, started_at, live_state, label) VALUES "
                "(?, 'claude', ?, 'manager', 0, 'freestanding', 0, 0, 100.0, 'stopped', 'Manager-Session-440')",
                (rowed_sid, rowed_uuid),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, program_kind, close_on_done, covered_seq, "
                "started_at, label) VALUES (?, 'claude', 'desk', 0, 'freestanding', 0, 0, 101.0, 'Desk-12')",
                (desk_sid,),
            )
            msg_id = 10
            for sid in (rowed_sid, unrowed_sid):
                tx.execute(
                    "INSERT INTO messages (id, key, kind, sender, \"to\", body, wake, delivery, created_at, state, "
                    "passed_to, native_id, claims, door, original_text, author_kind) VALUES "
                    "(?, ?, 'steer', 'app:oc-manager-app', ?, 'My archived words.', 'now', 'steer', 102.0, 'passed', ?, ?, 1, 'cloudflare_access:dan@example.test', 'My archived words.', 'dan_app'),"
                    "(?, ?, 'steer', ?, ?, '[desk:DR-20261217-002]', 'now', 'steer', 103.0, 'passed', ?, ?, 1, NULL, NULL, 'agent')",
                    (
                        msg_id, f"k-dan-{sid}", sid, sid, f"nat-dan-{sid}",
                        msg_id + 1, f"k-desk-{sid}", desk_sid, sid, sid, f"nat-desk-{sid}",
                    ),
                )
                msg_id += 2

        room = Room.over(store)
        for sid, expected_title in ((rowed_sid, "Manager-Session-440"), (unrowed_sid, "Manager-Session-439")):
            payload = reader.turns_payload(room, sid)
            assert payload["source"] == "history"
            assert payload["copy"] == "historical"
            turns = payload["turns"]
            assert len(turns) == 5

            dan_t, desk_t, pre_t, task_t, asst_t = turns

            for t in turns:
                assert t.get("reply_source") == {
                    "session_id": sid,
                    "title": expected_title,
                    "archived": True,
                }

            assert dan_t["native_turn_id"] == f"nat-dan-{sid}"
            assert dan_t["subject"] == f"turn:{sid}@nat-dan-{sid}"
            assert dan_t["item_key"] == f"item:claude:{sid}@nat-dan-{sid}"
            assert dan_t["sender"] == "app:oc-manager-app"
            assert dan_t["author_kind"] == "dan_app"
            assert "sender_label" not in dan_t

            assert desk_t["native_turn_id"] == f"nat-desk-{sid}"
            assert desk_t["subject"] == f"turn:{sid}@nat-desk-{sid}"
            assert desk_t["item_key"] == f"item:claude:{sid}@nat-desk-{sid}"
            assert desk_t["sender"] == desk_sid
            assert desk_t["author_kind"] == "agent"
            assert desk_t["sender_label"] == "Desk-12"

            assert pre_t["native_turn_id"] == f"nat-pre-c7-{sid}"
            assert pre_t["sender"] == "not recorded"
            assert "sender_label" not in pre_t

            assert task_t["native_turn_id"] == f"nat-task-{sid}"
            assert task_t["sender"] == "not recorded"
            assert task_t["sender_label"] == "task notification"

            assert asst_t["native_turn_id"] == f"msg-asst-{sid}"
            assert "sender" not in asst_t
            assert "sender_label" not in asst_t
    finally:
        real_archive._close()
        store.close()
