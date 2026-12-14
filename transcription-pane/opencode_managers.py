"""First-class OpenCode Manager intents, not another client, viewer or process owner.

The private SQLite journal claims an intent before its ONE upstream POST. A crash
between claim and reply is uncertain, never permission to repeat it. Reads reconcile
the recorded native id. Browser clocks never determine native message ordering.
The journal promotes its Manager ordinal, intent kind and target session into indexed
typed columns, additive-migrated in one transaction and backfilled from the existing
rows' JSON without rewriting a stored byte.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlencode

import conversation_rows
import manager_session_ids
import oc_client
import oc_doorbells
import opencode_conversation
import session_ids
from oc_common import context_profile
from oc_running import MANAGER_AGENTS, is_manager_session
from claude_reader import HistoryBlocks, ReaderError, check_history_mode
from opencode_conversation import row_ref
from engine.meta import vocab

WORKSPACE = "/mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions"
SID = re.compile(r"ses_[A-Za-z0-9]{8,64}")
OP = re.compile(r"[A-Za-z0-9_-]{8,80}")
TARGET_KEYS = {"backend", "sessionId", "witness"}
BASE = {"schemaVersion", "backend", "operationId"}
# The closed intent vocabulary promoted onto operations.intent_kind; a live control is not one.
INTENT_KINDS = ("launch", "send", "fork", "adopt", "switch")
OPERATIONS_SCHEMA_VERSION = 1
# Additive typed columns (name, SQLite declaration) in the order they are added.
OPERATIONS_COLUMNS = (
    ("manager_ordinal", "INTEGER NULL CHECK(manager_ordinal IS NULL OR manager_ordinal >= 1)"),
    ("manager_sub_ordinal", "TEXT NULL CHECK(manager_sub_ordinal IS NULL OR "
                            "(length(manager_sub_ordinal) = 1 AND manager_sub_ordinal GLOB '[a-z]'))"),
    ("intent_kind", "TEXT NULL CHECK(intent_kind IS NULL OR intent_kind IN ("
                    + ", ".join(f"'{kind}'" for kind in INTENT_KINDS) + "))"),
    ("target_session_id", "TEXT NULL"),
)
# ECMAScript String.trim, not Python's broader/different Unicode whitespace set.
JS_TRIM = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"


def reply(**values):
    return {"schemaVersion": 1, "backend": "opencode", **values}


def require(condition, message, code=400, status="schema"):
    if not condition:
        raise ReaderError(code, status, message)


def directory(session):
    return (session.get("location") or {}).get("directory") or session.get("directory")


def target_of(session):
    facts = [session["id"], (session.get("time") or {}).get("created"), directory(session)]
    require(isinstance(facts[1], (int, float)) and not isinstance(facts[1], bool)
            and isinstance(facts[2], str) and bool(facts[2]), "Manager creation/directory witness unavailable", 409, "identity")
    return {"backend": "opencode", "sessionId": session["id"],
            "witness": hashlib.sha256(json.dumps(facts, ensure_ascii=True).encode()).hexdigest()}


def model_value(value):
    require(isinstance(value, dict) and set(value) in ({"providerID", "id"}, {"providerID", "id", "variant"})
            and all(isinstance(v, str) and bool(v) for v in value.values()), "model needs providerID, id and optional variant")
    return dict(value)


def model_matches(actual, requested):
    """Native absent/null variant both mean the requested model default; never ignore a named variant."""
    return (isinstance(actual, dict) and all(actual.get(k) == requested.get(k) for k in ("providerID", "id"))
            and (actual.get("variant") or None) == (requested.get("variant") or None))


def prose(message):
    """Only genuine user text / assistant text parts enter Refine; never glance extraction."""
    if message.get("type") == "user":
        value = message.get("text", (message.get("payload") or {}).get("text", ""))
        return value if isinstance(value, str) else ""
    if message.get("type") == "assistant":
        return "\n".join(p["text"] for p in message.get("content", [])
                         if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str))
    return ""


def message_row_refs(message):
    """Every conversation-viewer row id one OpenCode message maps to (opencode_conversation.message_rows' slots)."""
    mid = message.get("id") if isinstance(message, dict) else None
    if not isinstance(mid, str) or not mid:
        return set()
    content = message.get("content") if isinstance(message.get("content"), list) else []
    return {row_ref(mid, slot) for slot in ("m", "state", "r", *("p" + str(i) for i in range(max(1, len(content)))))}


# @beacon[
#   id=opc-pane@OpenCodeManagers,
#   slice_labels=opc-pane,opc-app-surface,opc-manager,
#   kind=ast,
#   comment=Own durable OpenCode Manager intents with registry-stamped Manager births actual root-agent authority server-clock ids and one create send or control POST followed by exact read-only reconciliation across pane restarts. The journal's additive migration promotes manager_ordinal manager_sub_ordinal intent_kind and target_session_id as indexed typed columns, backfilling existing JSON rows in one transaction without touching their bytes. Browser responses carry no process lifecycle or credentials.,
# ]
class OpenCodeManagers:
    def __init__(self, path=None, client=oc_client, clock=time.time, workspace=WORKSPACE):
        self.path = Path(path) if path else Path.home() / ".local/state/opencode-companion/transcription-pane/opencode-managers.sqlite3"
        self.client, self.clock, self.workspace = client, clock, workspace
        self.lock = threading.RLock()

    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self.path, timeout=60)
        os.chmod(self.path, 0o600)
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS clock (id INTEGER PRIMARY KEY, stamp INTEGER, counter INTEGER)")
        try:
            self._migrate(db)
        except BaseException:
            db.close()
            raise
        return db

    @classmethod
    def _migrate(cls, db):
        """One idempotent BEGIN IMMEDIATE pass adding the promoted operations columns.

        PRAGMA user_version marks a migrated journal, so later opens are one header read.
        Inside the transaction PRAGMA table_info decides each still-missing additive column,
        then every legacy row is projected from its JSON value and updated in place; a
        mid-transaction failure rolls back every DDL and write, and the stored JSON is never
        rewritten.
        """
        if db.execute("PRAGMA user_version").fetchone()[0] >= OPERATIONS_SCHEMA_VERSION:
            return
        if db.in_transaction:
            db.commit()  # our own BEGIN IMMEDIATE cannot start inside an implicit one
        isolation = db.isolation_level
        db.isolation_level = None
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                present = {row[1] for row in db.execute("PRAGMA table_info(operations)")}
                for name, declaration in OPERATIONS_COLUMNS:
                    if name not in present:
                        db.execute(f"ALTER TABLE operations ADD COLUMN {name} {declaration}")
                db.execute("CREATE INDEX IF NOT EXISTS operations_manager_idx "
                           "ON operations(manager_ordinal, manager_sub_ordinal) "
                           "WHERE manager_ordinal IS NOT NULL")
                db.execute("CREATE INDEX IF NOT EXISTS operations_target_idx "
                           "ON operations(target_session_id) WHERE target_session_id IS NOT NULL")
                rows = db.execute("SELECT id, value, manager_ordinal, manager_sub_ordinal, intent_kind, "
                                  "target_session_id FROM operations").fetchall()
                for operation_id, raw, *current in rows:
                    promoted = cls._promoted(raw)
                    if promoted is None or tuple(current) == promoted:
                        continue
                    db.execute("UPDATE operations SET manager_ordinal=?, manager_sub_ordinal=?, intent_kind=?, "
                               "target_session_id=? WHERE id=?", (*promoted, operation_id))
                db.execute(f"PRAGMA user_version = {OPERATIONS_SCHEMA_VERSION}")
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        finally:
            db.isolation_level = isolation

    @staticmethod
    def _projection(record):
        """The four promoted columns for one journal record, from its live and legacy shapes."""
        intent = record.get("intent") if isinstance(record.get("intent"), dict) else {}
        target = record.get("target") if isinstance(record.get("target"), dict) else {}
        intended = intent.get("target") if isinstance(intent.get("target"), dict) else {}
        manager = next((value for value in (
            record.get("managerSession"), record.get("manager_session"),
            intent.get("managerSession"), intent.get("manager_session")) if value not in (None, "")), None)
        manager_ordinal = manager_sub_ordinal = None
        if manager is not None:
            try:
                parsed = manager_session_ids.parse_manager_session(manager, allow_bare=True)
            except (TypeError, ValueError):
                parsed = None
            if parsed is not None:
                manager_ordinal, manager_sub_ordinal = parsed.ordinal, parsed.sub_ordinal or None
        kind = next((value for value in (record.get("kind"), record.get("intent_kind"), intent.get("kind"))
                     if value is not None), None)
        intent_kind = kind if isinstance(kind, str) and kind in INTENT_KINDS else None
        target_session_id = None
        for candidate in (record.get("target_session_id"), record.get("sessionId"), target.get("sessionId"),
                          intent.get("sessionId"), intended.get("sessionId")):
            if not isinstance(candidate, str) or not candidate:
                continue
            try:
                target_session_id = session_ids.parse_session_id(candidate, allow_subagent=False).canonical_id
            except ValueError:
                continue
            break
        return manager_ordinal, manager_sub_ordinal, intent_kind, target_session_id

    @classmethod
    def _promoted(cls, raw):
        """The projection for one stored value, or None when that legacy value is not a record."""
        try:
            record = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return cls._projection(record) if isinstance(record, dict) else None

    @staticmethod
    def _read(db, operation_id):
        row = db.execute("SELECT value FROM operations WHERE id=?", (operation_id,)).fetchone()
        return json.loads(row[0]) if row else None

    @classmethod
    def _write(cls, db, record):
        raw = json.dumps(record, ensure_ascii=True, separators=(",", ":"))
        db.execute("INSERT OR REPLACE INTO operations "
                   "(id, value, manager_ordinal, manager_sub_ordinal, intent_kind, target_session_id) "
                   "VALUES (?,?,?,?,?,?)", (record["operationId"], raw, *cls._projection(record)))

    def _native_id(self, db, kind):
        row = db.execute("SELECT stamp,counter FROM clock WHERE id=1").fetchone()
        stamp = max(int(self.clock() * 1000), row[0] if row else 0)
        counter = row[1] + 1 if row and row[0] == stamp else 1
        if counter >= 4096:
            stamp, counter = stamp + 1, 1
        db.execute("INSERT OR REPLACE INTO clock VALUES (1,?,?)", (stamp, counter))
        value = stamp * 4096 + counter
        if kind == "launch":
            value = ~value
        suffix = "".join("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"[v % 62] for v in secrets.token_bytes(14))
        return ("ses_" if kind == "launch" else "msg_") + f"{value & ((1 << 48) - 1):012x}" + suffix

    def _get(self, path):
        try:
            return self.client.oc_get(path)
        except oc_client.OpenCodeError as error:
            raise ReaderError(404 if error.status == 404 else 502, "missing" if error.status == 404 else "read-failure",
                              "OpenCode read unavailable") from error

    def _pages(self, path, params):
        cursor, seen = None, set()
        while True:
            query = {"cursor": cursor, "limit": 200} if cursor else {**params, "limit": 200}
            status, data = self.client.oc_raw("GET", path + "?" + urlencode(query))
            require(status < 400 and isinstance(data, dict) and isinstance(data.get("data"), list),
                    "OpenCode history unavailable; context not substituted", 502, "read-failure")
            yield from data["data"]
            cursor = (data.get("cursor") or {}).get("next")
            if not cursor:
                break
            require(cursor not in seen, "OpenCode repeated a history cursor", 502, "read-failure")
            seen.add(cursor)

    def _manager(self, sid, target=None):
        require(isinstance(sid, str) and SID.fullmatch(sid), "full OpenCode session id required")
        session = self._get(f"/api/session/{sid}")
        require(isinstance(session, dict) and session.get("id") == sid and is_manager_session(session),
                "This session is not an owned root OpenCode Manager; it stays view-only", 409, "not-manager")
        observed = target_of(session)
        if target is not None:
            require(isinstance(target, dict) and set(target) == TARGET_KEYS and target == observed,
                    "OpenCode Manager identity changed; draft retained", 409, "identity")
        return session, observed

    def _catalog(self, workspace):
        data = self._get("/api/model?" + urlencode({"location[directory]": workspace}))
        require(isinstance(data, list), "OpenCode model catalog unavailable", 502, "read-failure")
        # Native V2 returns [{id, settings}]; the pane's shared catalog contract is
        # an id-keyed map, also accepted from older servers. Normalize once for
        # desktop/phone choices AND launch/control validation, without mutating native data.
        models = []
        for model in data:
            variants = model.get("variants")
            if isinstance(variants, list):
                variants = {v["id"]: v.get("settings", {}) for v in variants
                            if isinstance(v, dict) and isinstance(v.get("id"), str)}
                model = {**model, "variants": variants}
            models.append(model)
        return models

    def _model(self, value, workspace):
        value = model_value(value)
        hit = next((m for m in self._catalog(workspace) if m.get("providerID") == value["providerID"]
                    and m.get("id", m.get("modelID")) == value["id"]), None)
        require(hit is not None and hit.get("enabled") is not False, "Choose an available catalog model")
        variants = hit.get("variants") or {}
        require("variant" not in value or value["variant"] in variants, "Choose a thinking level from this model's catalog")
        return value

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.defaults,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=New Manager OpenCode choices from the real workspace catalog and installed primary Manager personas; only MCP names/status are disclosed as information, never readiness gates or credentials.,
    # ]
    def defaults(self):
        catalog = self._catalog(self.workspace)
        agents = self._get("/api/agent?" + urlencode({"location[directory]": self.workspace}))
        require(isinstance(agents, list), "OpenCode Manager personas unavailable", 502, "read-failure")
        agents = [a for a in agents if a.get("name") in MANAGER_AGENTS and a.get("mode") == "primary" and not a.get("hidden")]
        models = [{k: m[k] for k in ("providerID", "id", "name", "variants", "limit", "enabled") if k in m}
                  for m in catalog if m.get("enabled") is not False]
        try:
            mcp = self._get("/api/mcp?" + urlencode({"location[directory]": self.workspace}))
            # Connection names/status only. No settings, URLs or credentials are published.
            rows = mcp if isinstance(mcp, list) else [{"name": k, **v} for k, v in mcp.items() if isinstance(v, dict)]
            mcp = [{k: r[k] for k in ("name", "id", "status") if k in r} for r in rows]
        except Exception:
            mcp = None
        return reply(models=models, agents=[a["name"] for a in agents], agent="manager", mcp=mcp, sent=False)

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.models,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The existing Manager's own location-specific model/variant catalog after root-agent authority validation; no browser path or provider credentials.,
    # ]
    def models(self, sid):
        session, target = self._manager(sid)
        return reply(target=target, models=[{k: m[k] for k in ("providerID", "id", "name", "variants", "limit", "enabled") if k in m}
                                           for m in self._catalog(directory(session)) if m.get("enabled") is not False])

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.state,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET-only full-sid Manager authority with a stable creation/directory witness and independent native model/activity/context readback, including empty or old sessions outside list windows; unknown usage never revokes Send.,
    # ]
    def state(self, sid):
        session, target = self._manager(sid)
        try:
            active = self._get("/api/session/active")
            busy = sid in active if isinstance(active, dict) else None
        except Exception:
            busy = None
        return reply(target=target, sessionId=sid, title=session.get("title") or sid, agent=session["agent"],
                     model=session.get("model"), directory=directory(session), createdAt=(session.get("time") or {}).get("created"),
                     busy=busy, observedAt=self.clock(), capabilities={"send": True, "control": True, "context": True},
                     context=self.occupancy(session))

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.occupancy,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Newest measured assistant-call occupancy from active native context: input plus cache read/write plus output/reasoning, its actual model/profile/catalog window and as-of time; never session cumulative tokens, an idle turn sum or a guessed window.,
    # ]
    def occupancy(self, session):
        result = {"status": "unknown", "backend": "opencode", "basis": "input + cache read + cache write + output + reasoning",
                  "usedTokens": None, "window": None, "measuredAt": None}
        try:
            data = self._get(f'/api/session/{session["id"]}/context')
            messages = data if isinstance(data, list) else data.get("messages", [])
            for message in reversed(messages):
                tokens = message.get("tokens") or {}
                cache = tokens.get("cache") or {}
                values = [tokens.get("input", 0), cache.get("read", 0), cache.get("write", 0),
                          tokens.get("output", 0), tokens.get("reasoning", 0)]
                if message.get("type") != "assistant" or not all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values) or not sum(values):
                    continue
                model = message.get("model") or {}
                profile = context_profile(model.get("id", ""))
                try:
                    hit = next((m for m in self._catalog(directory(session)) if m.get("providerID") == model.get("providerID")
                                and m.get("id", m.get("modelID")) == model.get("id")), {})
                except Exception:
                    hit = {}  # A catalog outage cannot erase the measured call or its profile window.
                limits = hit.get("limit") or {}
                windows = [v for v in (limits.get("input"), limits.get("context")) if type(v) in (int, float) and v > 0]
                window = profile.get("window") or (min(windows) if windows else None)
                result.update(status="measured" if window else "unknown-window", usedTokens=sum(values), window=window,
                              measuredAt=(message.get("time") or {}).get("completed") or (message.get("time") or {}).get("created"),
                              model=model, messageId=message.get("id"), handoff=profile.get("handoff", .60))
                break
        except Exception:
            pass  # Unknown context is never Send authority or a Send blocker.
        return result

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.prepare,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Persists and reads back exact full intent before any upstream operation; a browser id binds server-clock native ids and immutable target/body/model (plus optional typed managerSession on launch, validated via oc_doorbells.manager_number). Repeated preparation never changes the first intent.,
    # ]
    def prepare(self, args):
        require(isinstance(args, dict) and args.get("schemaVersion") == 1 and type(args.get("schemaVersion")) is int
                and args.get("backend") == "opencode" and isinstance(args.get("operationId"), str)
                and OP.fullmatch(args["operationId"]), "OpenCode intent requires schemaVersion, backend, operationId")
        kind = args.get("kind")
        fields = {"send": {"target", "original", "submitted", "delivery"},
                  "launch": {"name", "agent", "model"}, "control": {"target", "operation", "model"}}
        require(isinstance(kind, str) and kind in fields, "invalid OpenCode intent fields")
        required = BASE | {"kind"} | fields[kind]
        allowed = required | ({"managerSession"} if kind == "launch" else set())
        require(required <= set(args) <= allowed, "invalid OpenCode intent fields")
        # Existing intents resolve before catalog reads, which may have changed since launch.
        with self.lock, self._db() as db:
            prior = self._read(db, args["operationId"])
            if prior:
                require(prior["intent"] == args, "Operation id already binds a different intent; nothing repeated", 409, "conflict")
                return reply(**prior)
        if kind == "launch":
            require(isinstance(args["name"], str) and bool(args["name"].strip()), "Manager name required")
            if "managerSession" in args and args["managerSession"] is not None:
                require(isinstance(args["managerSession"], str) and len(args["managerSession"]) <= 32,
                        "managerSession must be a Manager-Session number (e.g. 364 or 364-a)")
                if args["managerSession"].strip():
                    require(oc_doorbells.manager_number({"manager_session": args["managerSession"].strip()}) is not None,
                            "managerSession must be a Manager-Session number (e.g. 364 or 364-a)")
            require(args["agent"] in self.defaults()["agents"], "Choose an installed primary Manager persona")
            self._model(args["model"], self.workspace)
        else:
            target = args["target"]
            require(isinstance(target, dict) and set(target) == TARGET_KEYS, "Manager target required")
            session, _ = self._manager(target.get("sessionId"), target)
            if kind == "send":
                require(isinstance(args["original"], str) and isinstance(args["submitted"], str)
                        and bool(args["submitted"]) and args["original"].strip(JS_TRIM) == args["submitted"]
                        and args["delivery"] in ("steer", "queue"), "Send needs the full original, exact boundary-trimmed submitted text and delivery")
            else:
                require(args["operation"] in ("set_model", "interrupt"), "unknown Manager control")
                if args["operation"] == "set_model":
                    self._model(args["model"], directory(session))
                else:
                    require(args["model"] is None, "interrupt has no model")
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = self._read(db, args["operationId"])
            if prior:
                require(prior["intent"] == args, "Operation id conflict", 409, "conflict")
                return reply(**prior)
            record = {"operationId": args["operationId"], "intent": args, "kind": kind, "state": "prepared",
                      "nativeId": self._native_id(db, kind) if kind in ("send", "launch") else None,
                      "acceptedAt": self.clock(), "acknowledged": False}
            self._write(db, record)
        with self._db() as db:
            require(self._read(db, args["operationId"]) == record, "Intent journal readback failed", 507, "storage")
        return reply(**record)

    def _record(self, operation_id):
        require(isinstance(operation_id, str) and OP.fullmatch(operation_id), "operationId required")
        with self._db() as db:
            record = self._read(db, operation_id)
        require(record is not None, "No pane receipt for this intent; never resend it automatically", 404, "missing")
        return record

    def _save(self, record):
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._read(db, record["operationId"])
            if current and current.get("acknowledged") and record.get("state") != "conflict":
                order = {"pending": 1, "delivered": 2, "completed": 3, "failed": 3, "created": 3, "applied": 3}
                if order.get(current["state"], 0) > order.get(record["state"], 0):
                    record.update({k: v for k, v in current.items() if k not in ("intent", "operationId")})
            self._write(db, record)

    @staticmethod
    def _prompt_matches(item, record, inbox=False):
        intent = record["intent"]
        text = (item.get("payload") or {}).get("text") if inbox else item.get("text", (item.get("payload") or {}).get("text"))
        return (item.get("id") == record["nativeId"] and
                (item.get("sessionID") == intent["target"]["sessionId"] if inbox else item.get("sessionID", intent["target"]["sessionId"]) == intent["target"]["sessionId"])
                and item.get("type") == "user" and text == intent["submitted"]
                and (not inbox or item.get("delivery", "steer") == intent["delivery"]))

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.execute,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Claim a prepared intent before one native POST and stamp Manager launch metadata through vocab with registered class owner and optional typed Manager Session; preserve root authority exact receipt reconciliation and first-admitted payload comparison across repeated calls and pane restarts.,
    # ]
    def execute(self, operation_id, kind):
        record = self._record(operation_id)
        require(record["kind"] == kind, "wrong operation route")
        if record["state"] != "prepared":
            return self.receipt(operation_id)
        intent = record["intent"]
        if kind != "launch":
            self._manager(intent["target"]["sessionId"], intent["target"])
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            record = self._read(db, operation_id)
            if record["state"] != "prepared":
                claimed = False
            else:
                record.update(state="accepted", postingAt=self.clock())
                self._write(db, record)
                claimed = True
        if not claimed:
            return self.receipt(operation_id)
        try:
            if kind == "send":
                status, data = self.client.oc_prompt(intent["target"]["sessionId"], intent["submitted"],
                    delivery=intent["delivery"], id=record["nativeId"])
                if status < 400 and isinstance(data, dict) and not self._prompt_matches(data, record, inbox=True):
                    record.update(state="conflict", detail="Native id was admitted with different target/type/text/delivery; not acknowledged")
                    self._save(record)
                    return reply(**record)
            elif kind == "launch":
                stamped = oc_doorbells.manager_number({"manager_session": str(intent.get("managerSession") or "").strip()})
                status, data = self.client.oc_create_session(title=intent["name"], agent=intent["agent"], model=intent["model"],
                    directory=self.workspace, id=record["nativeId"],
                    metadata=vocab.opencode(vocab.Start("manager", manager_session=stamped)))
            elif intent["operation"] == "interrupt":
                status, data = self.client.oc_interrupt(intent["target"]["sessionId"])
                if status < 400 and isinstance(data, dict) and type(data.get("interrupted")) is bool:
                    record.update(state="accepted", interrupted=data["interrupted"], repliedAt=self.clock(),
                                  detail="Native interrupt accepted; cleanup/tools may still be settling" if data["interrupted"] else "Native reports nothing interrupted")
            else:
                status, data = self.client.oc_switch_model(intent["target"]["sessionId"], intent["model"])
            if status >= 400:
                record.update(state="uncertain", nativeStatus=status,
                              detail=f"OpenCode answered HTTP {status}; querying native evidence, nothing automatically repeated")
            self._save(record)
        except Exception:
            record.update(state="uncertain", detail="Native reply lost or unreadable; querying this intent only, never reposting")
            self._save(record)
        return self.receipt(operation_id)

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.receipt,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Read-only exact native-id reconciliation: inbox pending versus history delivered; first-body conflicts never ACK; launch verifies requested persona/model/workspace, setters read back and a lost interrupt never repeats against a later turn.,
    # ]
    def receipt(self, operation_id):
        record = self._record(operation_id)
        intent, kind = record["intent"], record["kind"]
        if record["state"] in ("prepared", "conflict", "failed", "created", "applied", "completed"):
            return reply(**record)
        try:
            if kind == "send":
                sid = intent["target"]["sessionId"]
                state, item = self.client.prompt_evidence(sid, record["nativeId"])
                if item is not None:
                    if self._prompt_matches(item, record, inbox=state == "pending"):
                        record.update(state=state, acknowledged=True, observedAt=self.clock(), detail="Exact native " + state + " evidence; not proof the task is complete")
                        if state == "delivered":
                            self._turn_receipt(record)
                    else:
                        record.update(state="conflict", acknowledged=False, detail="Native id has different body/target/type; not acknowledged")
                elif not record["acknowledged"]:
                    record.update(state="uncertain", detail=(f'OpenCode HTTP {record["nativeStatus"]}; ' if "nativeStatus" in record else "") +
                                  "Native receipt missing; never permission to resend")
            elif kind == "launch":
                session, target = self._manager(record["nativeId"])
                if (session.get("agent") == intent["agent"] and model_matches(session.get("model"), intent["model"])
                        and directory(session) == self.workspace and session.get("title") == intent["name"]):
                    record.update(state="created", acknowledged=True, target=target, sent=False)
                else:
                    record.update(state="conflict", acknowledged=False, detail="Existing native session differs from the requested launch")
            else:
                session, _ = self._manager(intent["target"]["sessionId"], intent["target"])
                record["readback"] = session.get("model")
                if intent["operation"] == "set_model":
                    record.update(state="applied" if model_matches(record["readback"], intent["model"]) else "uncertain",
                                  acknowledged=model_matches(record["readback"], intent["model"]),
                                  detail="Session settings affect future calls, not a call already running")
                elif "interrupted" not in record:
                    record.update(state="uncertain", detail="Interrupt reply lost; session read back, acceptance unknown. Never repeating this interrupt")
        except Exception:
            if not record.get("acknowledged"):
                record.update(state="uncertain", detail="Receipt read unavailable; intent retained and never repeated")
        self._save(record)
        return reply(**record)

    def _turn_receipt(self, record):
        """An idle marker closes every user/steer since the prior idle, not a new user boundary."""
        nearest_idle = None
        try:
            for message in self._pages(f'/api/session/{record["intent"]["target"]["sessionId"]}/message', {"order": "desc"}):
                if message.get("id") == record["nativeId"]:
                    if nearest_idle is not None:
                        outcome = nearest_idle.get("outcome")
                        if outcome in ("succeeded", "failed", "interrupted"):
                            record.update(state="failed" if outcome == "failed" else "completed", completed=True,
                                          outcome=outcome, completionId=nearest_idle["id"],
                                          detail="Exact delivered prompt's native turn ended: " + outcome + "; not task acceptance or tool rollback")
                    break
                if message.get("type") == "idle":
                    nearest_idle = message
        except Exception:
            pass  # Delivered remains delivered; a failed completion read never invents settlement.

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.context,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Guarded Refine prose for either device: page genuine main user/assistant text to exhaustion in whole mode or explicitly budget the tail; shared HistoryBlocks supplies exact UTF16 boundaries. Never tools, reasoning, synthetic or resident viewer rows.,
    # ]
    def context(self, sid, witness, historyMode="whole", budgetBytes=51200):
        _, target = self._manager(sid, {"backend": "opencode", "sessionId": sid, "witness": witness})
        text, boundaries, users = self.history(sid, historyMode, budgetBytes)
        return reply(target=target, text=text, historyBoundaries=boundaries, historyMode=historyMode, users=users,
                     bytes=len(text.encode("utf-8")), contextHash=hashlib.sha256(text.encode("utf-8")).hexdigest())

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.session_context,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Refine prose of any OpenCode session through the one history loop, without a Manager witness: the desktop's OpenCode-mode target, whose session needs no Manager record. It carries the session id and no target, and its whole-text hash is never part of the reply.,
    # ]
    def session_context(self, sid, historyMode="whole", budgetBytes=51200):
        text, boundaries, users = self.history(sid, historyMode, budgetBytes)
        return reply(sessionId=sid, text=text, historyBoundaries=boundaries, historyMode=historyMode, users=users, bytes=len(text.encode("utf-8")))

    # @beacon[
    #   id=opc-pane@OpenCodeManagers.history,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The one OpenCode history loop admits through conversation_rows.context_prose once per native message: message_rows' kind, prose(message) and its UTF-8 bytes, isMeta False (only user text and assistant text parts), assistant partial from the shared text_partial helper and user partial False. Non-blank extraction stays first; whole/budgeted HistoryBlocks and Read Aloud's before cut keep message ids and UTF-16 ends for any session.,
    # ]
    def history(self, sid, historyMode="whole", budgetBytes=51200, before=None):
        """Admit message-level prose through the event builder's facts and shared rule, with the existing walk."""
        require(isinstance(sid, str) and SID.fullmatch(sid), "full OpenCode session id required")
        check_history_mode(historyMode)
        require(type(budgetBytes) is int and (historyMode == "whole" or 5120 <= budgetBytes <= 409600), "invalid explicit history budget")
        blocks = HistoryBlocks(historyMode, budgetBytes)
        found = before is None
        for message in self._pages(f"/api/session/{sid}/message", {"order": "desc"}):
            if not found:  # Read Aloud: everything up to, not including, the clicked row's message
                found = before in message_row_refs(message)
                continue
            text = prose(message)
            admitted_prose = conversation_rows.context_prose({
                "kind": message["type"], "text": text, "textBytes": len(text.encode("utf-8")),
                "isMeta": False, "partial": opencode_conversation.text_partial(message)
                if message["type"] == "assistant" else False})
            if admitted_prose is None:
                continue
            label, text = admitted_prose
            admitted = blocks.add(message["id"], label, text)
            if message["type"] == "user" and admitted != "dropped":
                blocks.users += 1
            if historyMode == "budgeted" and admitted != "fits":
                break
        require(found, "that message is not in this OpenCode conversation", 409, "missing")
        text, boundaries = blocks.finish()
        return text, boundaries, blocks.users
