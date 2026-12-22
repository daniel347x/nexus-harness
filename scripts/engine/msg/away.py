"""Explicit Manager Mail hold: message-backed controls and descriptors, never a delivery writer."""
from __future__ import annotations

import json
import time
from typing import Any, Mapping
from uuid import UUID

from .. import identity
from ..state import StateRefused, messages, sessions


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _operation(value: str) -> str:
    try:
        UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise StateRefused("invalid_argument", "operation must be UUID text") from None
    return value


# @beacon[
#   id=msg.away@ManagerAway,
#   slice_labels=opc-away,opc-mail,
#   kind=ast,
#   comment=The one owner of Hold Manager Mail: kind='away' control revisions (away:<n>, current = not superseded), the immutable release descriptor (away-batch:<op>), public acts set_hold (any mode but holding)/begin_catch_up/retry_catch_up/insert_dan_report/insert_report forwarding explicit caller-set door for attested app: callers (None for non-App callers and engine complete) into state.messages.insert_message under unchanged F4 X14 validation, pending_record, and the hold predicates (delivery_hold and is_held_now); it never writes an envelope's delivery fields.,
# ]
class ManagerAway:
    """Own explicit hold acts and their message records; MailWorker alone records delivery outcomes."""

    def __init__(self, store, *, clock=time.time):
        self.store = store
        self.clock = clock

    @staticmethod
    def current(tx) -> dict[str, Any] | None:
        row = tx.execute(
            "SELECT m.* FROM messages m WHERE m.key GLOB 'away:*' "
            "AND NOT EXISTS (SELECT 1 FROM messages n WHERE n.supersedes=m.id) ORDER BY m.id DESC LIMIT 1"
        ).fetchone()
        return {**dict(row), **json.loads(row["body"])} if row is not None else None

    @staticmethod
    def _admit(tx, caller, env, attested_actor, door=None) -> tuple[str, str | None]:
        if attested_actor:
            try:
                kind, unit = identity.attested_unit(environ=env)
                actor = identity.load_non_session_actors().get(f"{unit}.service")
            except identity.IdentityRefused as error:
                raise StateRefused(error.code, error.message) from None
            if actor is None or "away_control" not in actor["acts"]:
                raise StateRefused("act_not_listed", f"{kind}:{unit} does not list act away_control")
            return f"{kind}:{unit}", (door if kind == "app" else None)
        row = sessions.check_caller(tx, caller, env)
        if not sessions.holds(tx, row["id"], "role:primary"):
            raise StateRefused("no_authority", "away control requires the role:primary holder")
        return row["id"], None

    @staticmethod
    def _control(tx, current, operation, mode, away_since, sender, now, *, door=None, retry=None):
        revision = 1 if current is None else current["revision"] + 1
        payload = {"v": 1, "revision": revision, "operation": operation, "mode": mode, "away_since": away_since}
        if retry is not None:
            payload["retry"] = retry
        row, created = messages.insert_message(
            tx, key=f"away:{revision}", kind="away", sender=sender, to="role:primary",
            body=_json(payload),
            supersedes=None if current is None else current["id"], wake="now", delivery="steer", door=door, now=now,
            _mint=messages._AWAY_MINT,
        )
        if not created:
            raise StateRefused("away_moved", "the away control revision moved")
        return {**row, **json.loads(row["body"])}

    # @beacon[
    #   id=msg.away@ManagerAway.pending_record,
    #   slice_labels=opc-away,opc-engine,
    #   kind=ast,
    #   comment=The one reader of what a release still has to write: a descriptor whose catch-up:<op> message does not exist, in any mode, newest Release or Retry first; the revision that names its writers, and the state of Dan's message.,
    # ]
    @staticmethod
    def pending_record(tx, operation: str | None = None) -> dict[str, Any] | None:
        if operation is not None:
            descriptors = tx.execute(
                "SELECT m.* FROM messages m WHERE m.key = ? "
                "AND NOT EXISTS (SELECT 1 FROM messages r WHERE r.key = ?)",
                (f"away-batch:{operation}", f"catch-up:{operation}"),
            ).fetchall()
        else:
            descriptors = tx.execute(
                "SELECT m.* FROM messages m WHERE m.key GLOB 'away-batch:*' "
                "AND NOT EXISTS (SELECT 1 FROM messages r WHERE r.key = 'catch-up:' || substr(m.key, 12)) "
                "ORDER BY m.id DESC"
            ).fetchall()
        if not descriptors:
            return None
        min_desc_id = min(int(d["id"]) for d in descriptors)
        controls = [
            (int(c["id"]), float(c["created_at"]), json.loads(c["body"]))
            for c in tx.execute(
                "SELECT id, created_at, body FROM messages WHERE key GLOB 'away:*' AND id > ? ORDER BY id ASC",
                (min_desc_id,),
            ).fetchall()
        ]
        candidates: list[dict[str, Any]] = []
        for drow in descriptors:
            desc_id = int(drow["id"])
            desc = json.loads(drow["body"])
            op = desc["operation"]
            first_away_since = None
            first_created_at = None
            latest_revision = None
            for cid, created_at, cbody in controls:
                if cid <= desc_id:
                    continue
                retry_op = cbody.get("retry")
                is_release_or_old_retry = (
                    retry_op is None and cbody.get("mode") == "catching_up" and cbody.get("operation") == op
                )
                is_named_retry = retry_op == op
                if is_release_or_old_retry and first_created_at is None:
                    first_away_since = cbody.get("away_since")
                    first_created_at = created_at
                if is_release_or_old_retry or is_named_retry:
                    latest_revision = int(cbody["revision"])
            dan_row = tx.execute(
                "SELECT id, state FROM messages WHERE key = ?", (f"catch-up:{op}:dan",),
            ).fetchone()
            candidates.append({
                "operation": op,
                "revision": latest_revision,
                "through": desc["through"],
                "member_count": len(desc["members"]),
                "away_since": first_away_since,
                "control_created_at": first_created_at,
                "dan_report": (
                    {"id": int(dan_row["id"]), "state": str(dan_row["state"])}
                    if dan_row is not None else None
                ),
            })
        return max(candidates, key=lambda item: (-1 if item["revision"] is None else item["revision"]))

    @staticmethod
    def _primary(tx):
        row = tx.execute(
            "SELECT id, seat_input FROM sessions WHERE seat='role:primary' AND holds_seat=1"
        ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _waiting(tx):
        holder = ManagerAway._primary(tx)
        addresses = ("role:primary", holder["id"]) if holder is not None else ("role:primary",)
        placeholders = ",".join("?" for _ in addresses)
        return [dict(row) for row in tx.execute(
            f'SELECT * FROM messages WHERE "to" IN ({placeholders}) AND state=\'waiting\' '
            "AND kind!='away' ORDER BY id", addresses,
        ).fetchall()]

    @staticmethod
    def _descriptor(tx, operation):
        row = tx.execute("SELECT * FROM messages WHERE key=?", (f"away-batch:{operation}",)).fetchone()
        return {"id": row["id"], **json.loads(row["body"])} if row is not None else None

    @staticmethod
    def _member_ids(tx):
        return {
            mid
            for row in tx.execute("SELECT body FROM messages WHERE key GLOB 'away-batch:*'").fetchall()
            for mid in json.loads(row["body"])["members"]
        }

    @staticmethod
    def _belongs(tx, row, members):
        """Follow only the deterministic carry key to a member of the selected descriptor set."""
        candidate = dict(row)
        while True:
            if candidate["id"] in members:
                return True
            if candidate["kind"] != "carry" or not candidate["key"].startswith("carry:"):
                return False
            predecessor = tx.execute(
                "SELECT * FROM messages WHERE id=?", (int(candidate["key"][6:]),),
            ).fetchone()
            if predecessor is None:
                return False
            candidate = dict(predecessor)

    # @beacon[
    #   id=msg.away@ManagerAway.delivery_hold,
    #   slice_labels=opc-away,opc-mail,
    #   kind=ast,
    #   comment=One hold predicate for claim, FIFO, recovery and Room: none for rows not current-primary-addressed, the holder's seat_input and emergency:/catch-up: roots; batch_alias_pending for descriptor members and carry:<id> aliases; away_held while holding or catching up.,
    # ]
    @staticmethod
    def delivery_hold(tx, row) -> str:
        """Read explicit address, seat-input, bypass-root, descriptor and current-control facts, in that order."""
        holder = ManagerAway._primary(tx)
        if row["to"] != "role:primary" and (holder is None or row["to"] != holder["id"]):
            return "none"
        if holder is not None and row["id"] == holder["seat_input"]:
            return "none"
        root = messages.root_of(tx, row)
        if root["key"].startswith(("emergency:", "catch-up:")):
            return "none"
        if ManagerAway._belongs(tx, row, ManagerAway._member_ids(tx)):
            return "batch_alias_pending"
        current = ManagerAway.current(tx)
        if current is not None and current["mode"] in ("holding", "catching_up"):
            return "away_held"
        return "none"

    # @beacon[
    #   id=msg.away@ManagerAway.is_held_now,
    #   slice_labels=opc-away,opc-mail,
    #   kind=ast,
    #   comment=One shared predicate for ManagerAway.begin_catch_up member selection and Room.manager_away counts (held_count, arrived_since_release): True iff a waiting non-away row has delivery_hold == 'away_held', its root is not superseded, and its wake is due at now.,
    # ]
    @staticmethod
    def is_held_now(tx, row, *, now: float) -> bool:
        """Return True iff the active hold is keeping this waiting row back right now."""
        return (
            row["state"] == "waiting"
            and row["kind"] != "away"
            and ManagerAway.delivery_hold(tx, row) == "away_held"
            and not messages.is_superseded(tx, messages.root_of(tx, row)["id"])
            and messages.evaluate_wake(tx, row, now=now)[0]
        )

    def set_hold(self, operation, *, caller=None, env=None, attested_actor=False, door=None):
        operation = _operation(operation)
        with self.store.write("state") as tx:
            sender, effective_door = self._admit(tx, caller, env, attested_actor, door=door)
            current = self.current(tx)
            if current is not None and (current["mode"] == "holding" or current["operation"] == operation):
                return current
            now = float(self.clock())
            return self._control(tx, current, operation, "holding", now, sender, now, door=effective_door)

    # @beacon[
    #   id=msg.away@ManagerAway.begin_catch_up,
    #   slice_labels=opc-away,
    #   kind=ast,
    #   comment=Release act in one transaction: fences through = before - 1 (when before is passed, leaving Dan's return Send out of the batch) or MAX(messages.id), selects waiting rows with id <= through via the shared ManagerAway.is_held_now(tx, row, now=now) rule, and writes the descriptor and catching_up (or not_holding when empty), forwarding explicit caller-set door for attested app: callers into both inserts.,
    # ]
    def begin_catch_up(self, operation, *, before=None, caller=None, env=None, attested_actor=False, door=None):
        operation = _operation(operation)
        if before is not None and (isinstance(before, bool) or not isinstance(before, int) or before < 1):
            raise StateRefused("invalid_argument", "before must be a positive integer")
        with self.store.write("state") as tx:
            through = (before - 1) if before is not None else tx.execute("SELECT MAX(id) FROM messages").fetchone()[0]
            sender, effective_door = self._admit(tx, caller, env, attested_actor, door=door)
            current = self.current(tx)
            if current is None or current["mode"] == "not_holding":
                raise StateRefused("not_holding", "there is no active hold")
            if current["operation"] != operation:
                raise StateRefused("operation_mismatch", "release names a different hold operation")
            if current["mode"] == "catching_up":
                return current
            now = float(self.clock())
            members = [
                row["id"] for row in self._waiting(tx)
                if row["id"] <= through and self.is_held_now(tx, row, now=now)
            ]
            if not members:
                return self._control(tx, current, operation, "not_holding", None, sender, now, door=effective_door)
            messages.insert_message(
                tx, key=f"away-batch:{operation}", kind="away", sender=sender, to="role:primary",
                body=_json({"v": 1, "operation": operation, "through": through, "members": members}),
                wake="now", delivery="steer", door=effective_door, now=now, _mint=messages._AWAY_MINT,
            )
            return self._control(
                tx, current, operation, "catching_up", current["away_since"], sender, now, door=effective_door,
            )

    # @beacon[
    #   id=msg.away@ManagerAway.retry_catch_up,
    #   slice_labels=opc-away,
    #   kind=ast,
    #   comment=Explicit attested catch-up retry act in one state tx: verifies a release descriptor for operation and absent catch-up:<op> record message in any mode plus expected_revision CAS, then appends away:<rev+1> repeating current mode/operation/away_since with retry=<operation> (forwarding explicit caller-set door for attested app: callers) leaving away-batch untouched.,
    # ]
    def retry_catch_up(
        self,
        operation: str,
        expected_revision: int,
        *,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        door: str | None = None,
    ) -> dict[str, Any]:
        """Append one attested retry revision for a pending release; repeat the current control and name retry."""
        operation = _operation(operation)
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
            raise StateRefused("invalid_argument", "expected_revision must be a positive integer")
        with self.store.write("state") as tx:
            sender, effective_door = self._admit(tx, caller, env, attested_actor, door=door)
            current = self.current(tx)
            if current is None or self._descriptor(tx, operation) is None:
                raise StateRefused("not_catching_up", "there is no active catch-up")
            if tx.execute("SELECT id FROM messages WHERE key = ?", (f"catch-up:{operation}",)).fetchone() is not None:
                raise StateRefused("report_already_exists", "catch-up report already exists; Mail owns its delivery")
            if current["revision"] != expected_revision:
                raise StateRefused(
                    "away_moved", f"away control is at revision {current['revision']}, not {expected_revision}",
                )
            now = float(self.clock())
            return self._control(
                tx, current, current["operation"], current["mode"], current["away_since"],
                sender, now, door=effective_door, retry=operation,
            )

    def insert_dan_report(self, operation, body, *, caller=None, env=None, attested_actor=False, door=None):
        operation = _operation(operation)
        with self.store.write("state") as tx:
            sender, effective_door = self._admit(tx, caller, env, attested_actor, door=door)
            if self._descriptor(tx, operation) is None:
                raise StateRefused("not_catching_up", "the operation has no release descriptor")
            return messages.insert_message(
                tx, key=f"catch-up:{operation}:dan", kind="notice", sender=sender, to="role:primary",
                body=body, ref=None, wake="now", delivery="steer", door=effective_door, now=float(self.clock()),
                _mint=messages._CATCH_UP_MINT,
            )

    def insert_report(self, operation, ref, body, *, caller=None, env=None, attested_actor=False, door=None):
        operation = _operation(operation)
        with self.store.write("state") as tx:
            sender, effective_door = self._admit(tx, caller, env, attested_actor, door=door)
            if self._descriptor(tx, operation) is None:
                raise StateRefused("not_catching_up", "the operation has no release descriptor")
            return messages.insert_message(
                tx, key=f"catch-up:{operation}", kind="notice", sender=sender, to="role:primary",
                body=body, ref=ref, wake="now", delivery="steer", door=effective_door, now=float(self.clock()),
                _mint=messages._CATCH_UP_MINT,
            )

    @staticmethod
    def complete(tx, operation, *, now):
        op = operation[:-4] if isinstance(operation, str) and operation.endswith(":dan") else operation
        current = ManagerAway.current(tx)
        if current is not None and current["mode"] == "catching_up" and current["operation"] == op:
            return ManagerAway._control(tx, current, op, "not_holding", None, "engine", now)
        return None

    @staticmethod
    def batch_outcome_rows(tx, operation, passed_to):
        descriptor = ManagerAway._descriptor(tx, operation)
        if descriptor is None:
            return [], []
        member_ids = set(descriptor["members"])
        members = []
        for mid in descriptor["members"]:
            row = tx.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
            if (row is not None and row["state"] == "waiting" and row["to"] in ("role:primary", passed_to)
                    and not messages.is_superseded(tx, messages.root_of(tx, row)["id"])):
                members.append(dict(row))
        aliases = [
            dict(row) for row in tx.execute(
                'SELECT * FROM messages WHERE kind=\'carry\' AND state=\'waiting\' AND "to" IN (?,?) ORDER BY id',
                ("role:primary", passed_to),
            ).fetchall()
            if row["id"] not in member_ids and ManagerAway._belongs(tx, row, member_ids)
        ]
        return members, aliases
