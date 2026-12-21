"""Keeper flood guard (`FloodGuard`, [ap:0PMKJE] rev 2, Dan M-30413).

Sole owner of `operations.flood_holds` (operations schema v3, floors 1/1):
- Level 1: per-recipient pile-up hold at >= PER_RECIPIENT_LIMIT (50) eligible un-released
  non-exempt non-away-held waiting rows, emitting ONE `flood-hold:<target>:<E>` notice to
  `role:primary`.
- Level 2: global delivery stop at >= GLOBAL_RECIPIENTS_LIMIT (5) distinct flooded recipients,
  emitting ONE urgent `emergency:engine:flood-stop:<E>` notice to `role:primary` (0 Level 1
  notices, 0 program-blocked notices).
- `operations.flood_holds` is the sole owner of "held" (no pre-latch live-count fence in
  `delivery_hold`). Holds stay durable until attested `role:primary` calls `FloodGuard.release`.
- `is_flood_exempt` is the sole exemption authority; co-located `waiting_exempt_rows` uses
  existing `messages` B-tree indexes and post-filters every candidate through `is_flood_exempt`.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
import sqlite3
import time
from typing import Any

from ..state import StateRefused, messages as state_messages, sessions as state_sessions
from ..store import Store
from .away import ManagerAway
from . import vocab

GLOBAL_TARGET: str = "global:*"
PER_RECIPIENT_LIMIT: int = 50
GLOBAL_RECIPIENTS_LIMIT: int = 5
FLOOD_HOLD_PREFIX: str = "flood-hold:"
FLOOD_STOP_PREFIX: str = "emergency:engine:flood-stop:"
CATCH_UP_PREFIX: str = "catch-up:"
DAN_APP_SENDER: str = "app:oc-manager-app"


def _prefix_bounds(prefix: str) -> tuple[str, str]:
    """Return half-open ASCII B-tree range bounds [lo, hi) for exact prefix matching."""
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


class _SnapCursor:
    """Minimal read-only cursor over rows fetched from a ReadSnapshot."""

    def __init__(self, rows: list[sqlite3.Row]):
        self._rows = rows
        self._idx = 0

    def fetchone(self) -> sqlite3.Row | None:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self) -> list[sqlite3.Row]:
        rest = self._rows[self._idx :]
        self._idx = len(self._rows)
        return rest

    def __iter__(self):
        while self._idx < len(self._rows):
            yield self._rows[self._idx]
            self._idx += 1


class _SnapTx:
    """Read-only Tx adapter over Store.read_snapshot()."""

    def __init__(self, snap: Any):
        self._snap = snap
        self.store = snap.store

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _SnapCursor:
        return _SnapCursor(list(self._snap.read(sql, args)))


# @beacon[
#   id=msg.flood@FloodGuard,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Sole owner of Keeper flood holds (operations.flood_holds, v3): two-level first-class count (PER_RECIPIENT_LIMIT=50, GLOBAL_RECIPIENTS_LIMIT=5, zero evaluate_wake), reconcile, O(1) delivery_hold, is_flood_exempt, co-located waiting_exempt_rows, active_hold_summary, and sole clear/watermark writer release.,
# ]
class FloodGuard:
    """Sole owner of `operations.flood_holds` latches, reads, exemptions, and releases."""

    @staticmethod
    def _primary_holder(tx: Any) -> dict[str, Any] | None:
        row = tx.execute(
            "SELECT id, seat_input FROM sessions WHERE seat = 'role:primary' AND holds_seat = 1 LIMIT 1"
        ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def is_flood_exempt(tx: Any, row: Mapping[str, Any], *, global_only: bool = False) -> bool:
        """Sole flood exemption predicate (resolving carry roots via `state.messages.root_of`).

        Internal `kind='away'` controls/descriptors are never deliverable exempt messages.
        """
        if row["kind"] == "away":
            return False
        root = state_messages.root_of(tx, row)
        root_key = str(root["key"] or "")

        # 1. Global-level exemptions (bypass Level 2 AND Level 1; never counted toward pile-ups).
        if root_key.startswith(FLOOD_STOP_PREFIX):
            return True
        primary = FloodGuard._primary_holder(tx)
        primary_id = str(primary["id"]) if primary is not None else None
        if root["sender"] == DAN_APP_SENDER and root["author_kind"] == "dan_app":
            if row["to"] == "role:primary" or (primary_id is not None and row["to"] == primary_id):
                return True
        if primary is not None and primary["seat_input"] is not None and int(row["id"]) == int(primary["seat_input"]):
            return True
        if global_only:
            return False

        # 2. Additional Level-1-only exemptions (bypass Level 1, still held by Level 2).
        if root_key.startswith((FLOOD_HOLD_PREFIX, CATCH_UP_PREFIX)):
            return True
        to_addr = row["to"]
        if isinstance(to_addr, str) and to_addr:
            if to_addr.startswith(("role:", "program:")):
                holder = tx.execute(
                    "SELECT seat_input FROM sessions WHERE seat = ? AND holds_seat = 1 LIMIT 1",
                    (to_addr,),
                ).fetchone()
            else:
                holder = tx.execute(
                    "SELECT seat_input FROM sessions WHERE id = ? AND holds_seat = 1 LIMIT 1",
                    (to_addr,),
                ).fetchone()
            if holder is not None and holder["seat_input"] is not None and int(row["id"]) == int(holder["seat_input"]):
                return True
        return False

    # @beacon[
    #   id=msg.flood@FloodGuard.waiting_exempt_rows,
    #   slice_labels=opc-mail,
    #   kind=ast,
    #   comment=Co-located B-tree-indexed exempt waiting-row selector beside is_flood_exempt (direct and carried flood-stop:*, flood-hold:*, catch-up:*, dan_app, held seat_input), post-filtered through is_flood_exempt for Step 3 and bypass FIFO.,
    # ]
    @staticmethod
    def waiting_exempt_rows(
        tx: Any,
        *,
        to: str | None = None,
        before_id: int | None = None,
        global_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Select waiting exempt rows using existing `messages` B-tree indexes, post-filtered by `is_flood_exempt`."""
        candidates: dict[int, dict[str, Any]] = {}

        def _collect(rows: Sequence[Any]) -> None:
            for raw in rows:
                mid = int(raw["id"])
                if mid not in candidates:
                    candidates[mid] = dict(raw)

        # Arm 1: prefix-keyed roots & waiting carries (idx_messages_key -> idx_messages_carry_of).
        prefixes = (FLOOD_STOP_PREFIX,) if global_only else (FLOOD_STOP_PREFIX, FLOOD_HOLD_PREFIX, CATCH_UP_PREFIX)
        for prefix in prefixes:
            lo, hi = _prefix_bounds(prefix)
            _collect(
                tx.execute(
                    "SELECT * FROM messages WHERE key >= ? AND key < ? AND state = 'waiting' AND kind != 'away'",
                    (lo, hi),
                ).fetchall()
            )
            _collect(
                tx.execute(
                    "SELECT c.* FROM messages r JOIN messages c ON c.carry_of = r.id "
                    "WHERE r.key >= ? AND r.key < ? AND c.state = 'waiting' AND c.kind != 'away'",
                    (lo, hi),
                ).fetchall()
            )

        # Arm 2: direct & carried dan_app rows addressed to role:primary or current primary holder.
        primary = FloodGuard._primary_holder(tx)
        primary_id = str(primary["id"]) if primary is not None else None
        primary_addrs = ("role:primary",) if primary_id is None else ("role:primary", primary_id)
        if to is None or to in primary_addrs:
            _collect(
                tx.execute(
                    "SELECT * FROM messages WHERE sender = ? AND state = 'waiting' AND kind != 'away'",
                    (DAN_APP_SENDER,),
                ).fetchall()
            )
            _collect(
                tx.execute(
                    "SELECT c.* FROM messages r JOIN messages c ON c.carry_of = r.id "
                    "WHERE r.sender = ? AND c.state = 'waiting' AND c.kind != 'away'",
                    (DAN_APP_SENDER,),
                ).fetchall()
            )

        # Arm 3: held seat_input rows via PK lookup on messages(id).
        seat_input_ids: list[int] = []
        if global_only:
            if primary is not None and primary["seat_input"] is not None:
                seat_input_ids.append(int(primary["seat_input"]))
        else:
            if to is None:
                srows = tx.execute(
                    "SELECT seat_input FROM sessions WHERE holds_seat = 1 AND seat_input IS NOT NULL"
                ).fetchall()
            elif to.startswith(("role:", "program:")):
                srows = tx.execute(
                    "SELECT seat_input FROM sessions WHERE seat = ? AND holds_seat = 1 AND seat_input IS NOT NULL",
                    (to,),
                ).fetchall()
            else:
                srows = tx.execute(
                    "SELECT seat_input FROM sessions WHERE id = ? AND holds_seat = 1 AND seat_input IS NOT NULL",
                    (to,),
                ).fetchall()
            for sr in srows:
                seat_input_ids.append(int(sr["seat_input"]))
        for si_id in set(seat_input_ids):
            _collect(
                tx.execute(
                    "SELECT * FROM messages WHERE id = ? AND state = 'waiting' AND kind != 'away'",
                    (si_id,),
                ).fetchall()
            )

        result: list[dict[str, Any]] = []
        for mid in sorted(candidates):
            row = candidates[mid]
            if to is not None and row["to"] != to:
                continue
            if before_id is not None and mid >= before_id:
                continue
            if FloodGuard.is_flood_exempt(tx, row, global_only=global_only):
                result.append(row)
        return result

    @staticmethod
    def hold_scope(tx: Any, target: str) -> str | None:
        """O(1) indexed lookup returning `'global'`, `'recipient'`, or `None` for `target`."""
        rows = tx.execute(
            "SELECT target FROM flood_holds WHERE state = 'held' AND target IN (?, ?)",
            (GLOBAL_TARGET, target),
        ).fetchall()
        if not rows:
            return None
        held = {str(r["target"]) for r in rows}
        if GLOBAL_TARGET in held:
            return "global"
        if target in held:
            return "recipient"
        return None

    # @beacon[
    #   id=msg.flood@FloodGuard.delivery_hold,
    #   slice_labels=opc-mail,
    #   kind=ast,
    #   comment=Pure O(1) indexed hold reader on operations.flood_holds (global:* and row['to']) plus is_flood_exempt for check_claim_predicates and due_waiting_messages; zero messages scan and zero pre-latch live-count fence.,
    # ]
    @staticmethod
    def delivery_hold(tx: Any, row: Mapping[str, Any]) -> str:
        """Pure O(1) indexed lookup on `operations.flood_holds` plus `is_flood_exempt`."""
        scope = FloodGuard.hold_scope(tx, str(row["to"]))
        if scope is None:
            return "none"
        if scope == "global":
            return "none" if FloodGuard.is_flood_exempt(tx, row, global_only=True) else "flood_global_stop"
        return "none" if FloodGuard.is_flood_exempt(tx, row, global_only=False) else "flood_recipient_held"

    @staticmethod
    def active_hold_summary(tx: Any, target: str) -> dict[str, Any] | None:
        """Read-only lookup of active `global:*` or `target` hold + live `remaining_waiting` count when held."""
        if target == GLOBAL_TARGET:
            rows = tx.execute(
                "SELECT * FROM flood_holds WHERE state = 'held' AND target = ?",
                (GLOBAL_TARGET,),
            ).fetchall()
        else:
            rows = tx.execute(
                "SELECT * FROM flood_holds WHERE state = 'held' AND target IN (?, ?)",
                (GLOBAL_TARGET, target),
            ).fetchall()
        if not rows:
            return None
        by_target = {str(r["target"]): dict(r) for r in rows}
        if GLOBAL_TARGET in by_target:
            scope = "global"
            hold_row = by_target[GLOBAL_TARGET]
        else:
            scope = "recipient"
            hold_row = by_target[target]

        if target == GLOBAL_TARGET:
            remaining = int(
                tx.execute(
                    "SELECT COUNT(*) AS c FROM messages INDEXED BY idx_messages_state "
                    "WHERE state = 'waiting' AND kind != 'away'"
                ).fetchone()["c"]
            )
        else:
            remaining = int(
                tx.execute(
                    'SELECT COUNT(*) AS c FROM messages INDEXED BY idx_messages_to_state_id '
                    'WHERE "to" = ? AND state = \'waiting\' AND kind != \'away\'',
                    (target,),
                ).fetchone()["c"]
            )

        return {
            "scope": scope,
            "target": str(hold_row["target"]),
            "state": str(hold_row["state"]),
            "episode": int(hold_row["episode"]),
            "held_at": hold_row["held_at"],
            "trigger_count": hold_row["trigger_count"],
            "notice_message_id": hold_row["notice_message_id"],
            "released_through": int(hold_row["released_through"]),
            "remaining_waiting": remaining,
            "release_command": (
                "oc.sh room flood release --global"
                if scope == "global"
                else f"oc.sh room flood release {hold_row['target']}"
            ),
        }

    @staticmethod
    def _effective_released_through(tx: Any, target: str) -> int:
        rows = tx.execute(
            "SELECT released_through FROM flood_holds WHERE target IN (?, ?)",
            (GLOBAL_TARGET, target),
        ).fetchall()
        return max((int(r["released_through"]) for r in rows), default=0)

    @staticmethod
    def _count_eligible_for_target(
        tx: Any,
        target: str,
        *,
        stop_at: int | None = None,
        primary_holder_id: str | None = None,
    ) -> int:
        """Count eligible waiting rows for `target` (§2.1: 4 predicates, zero evaluate_wake)."""
        released_through = FloodGuard._effective_released_through(tx, target)
        check_away = target == "role:primary" or (primary_holder_id is not None and target == primary_holder_id)
        cur = tx.execute(
            'SELECT * FROM messages INDEXED BY idx_messages_to_state_id '
            'WHERE "to" = ? AND state = \'waiting\' AND id > ? AND kind != \'away\' '
            "ORDER BY id ASC",
            (target, released_through),
        )
        count = 0
        for raw in cur:
            if FloodGuard.is_flood_exempt(tx, raw, global_only=False):
                continue
            if check_away and ManagerAway.delivery_hold(tx, raw) != "none":
                continue
            count += 1
            if stop_at is not None and count >= stop_at:
                break
        return count

    @staticmethod
    def _summarize_target_pile(
        tx: Any,
        target: str,
        *,
        primary_holder_id: str | None = None,
    ) -> dict[str, Any]:
        """Compute exact eligible count, id range, and top 10 (sender, kind) counts for one latch notice."""
        released_through = FloodGuard._effective_released_through(tx, target)
        check_away = target == "role:primary" or (primary_holder_id is not None and target == primary_holder_id)
        cur = tx.execute(
            'SELECT * FROM messages INDEXED BY idx_messages_to_state_id '
            'WHERE "to" = ? AND state = \'waiting\' AND id > ? AND kind != \'away\' '
            "ORDER BY id ASC",
            (target, released_through),
        )
        count = 0
        min_id: int | None = None
        max_id: int | None = None
        by_sk: Counter[tuple[str, str]] = Counter()
        for raw in cur:
            if FloodGuard.is_flood_exempt(tx, raw, global_only=False):
                continue
            if check_away and ManagerAway.delivery_hold(tx, raw) != "none":
                continue
            mid = int(raw["id"])
            count += 1
            if min_id is None:
                min_id = mid
            max_id = mid
            by_sk[(str(raw["sender"] or "<none>"), str(raw["kind"]))] += 1
        top_senders = [
            {"sender": s, "kind": k, "count": c}
            for (s, k), c in sorted(by_sk.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[:10]
        ]
        return {
            "count": count,
            "min_id": min_id,
            "max_id": max_id,
            "top_senders": top_senders,
        }

    @staticmethod
    def _format_level1_body(target: str, episode: int, summary: Mapping[str, Any]) -> str:
        cnt = int(summary["count"])
        min_id = summary["min_id"]
        max_id = summary["max_id"]
        id_range = f"M-{min_id}..M-{max_id}" if min_id is not None and max_id is not None else "none"
        sender_lines = [
            f"  - {item['sender']} ({item['kind']}): {item['count']}"
            for item in (summary.get("top_senders") or ())
        ]
        senders_block = "\n".join(sender_lines) if sender_lines else "  - (none)"
        through_flag = f" --through M-{max_id}" if max_id is not None else ""
        return (
            f"Keeper flood hold active on {target} (episode {episode}).\n"
            f"Eligible waiting pile: {cnt} messages ({id_range}); all non-exempt deliveries to {target} are held.\n"
            f"Top senders/kinds:\n{senders_block}\n"
            f"Inspect: oc.sh room flood status\n"
            f"Drop junk: oc.sh room flood drop {target} [--sender S] [--kind K]{through_flag}\n"
            f"Release after cleanup: oc.sh room flood release {target}\n"
            f"Or release legitimate burst: oc.sh room flood release {target} --deliver-waiting{through_flag}"
        )

    @staticmethod
    def _format_level2_body(
        episode: int,
        flooded_count: int,
        max_id: int,
        top_recipients: Sequence[Mapping[str, Any]],
    ) -> str:
        rec_lines: list[str] = []
        for rec in top_recipients:
            senders = ", ".join(
                f"{s['sender']}({s['kind']}):{s['count']}" for s in (rec.get("top_senders") or ())[:3]
            )
            rec_lines.append(f"  - {rec['target']}: {rec['count']} waiting ({senders or 'none'})")
        recs_block = "\n".join(rec_lines) if rec_lines else "  - (none)"
        return (
            f"URGENT: Keeper global flood delivery stop active (episode {episode}).\n"
            f"Flooded recipients: {flooded_count} (watermark MAX(messages.id) = M-{max_id}).\n"
            f"All non-exempt deliveries across every recipient are halted until explicit release.\n"
            f"Top flooded recipients:\n{recs_block}\n"
            f"Inspect: oc.sh room flood status\n"
            f"Drop junk: oc.sh room flood drop --global --through M-{max_id} [--sender S] [--kind K]\n"
            f"Release after cleanup: oc.sh room flood release --global\n"
            f"Or release legitimate burst: oc.sh room flood release --global --deliver-waiting --through M-{max_id}"
        )

    @staticmethod
    def _upsert_held_row(
        tx: Any,
        *,
        target: str,
        episode: int,
        held_at: float,
        trigger_count: int,
        notice_message_id: int,
        released_through: int,
    ) -> None:
        tx.execute(
            """INSERT INTO flood_holds (
                target, state, episode, held_at, trigger_count, notice_message_id,
                released_through, released_at, released_by
            ) VALUES (?, 'held', ?, ?, ?, ?, ?, NULL, NULL)
            ON CONFLICT(target) DO UPDATE SET
                state = 'held',
                episode = excluded.episode,
                held_at = excluded.held_at,
                trigger_count = excluded.trigger_count,
                notice_message_id = excluded.notice_message_id,
                released_through = excluded.released_through,
                released_at = NULL,
                released_by = NULL""",
            (target, episode, held_at, trigger_count, notice_message_id, released_through),
        )

    @staticmethod
    def _clear_hold_row(
        tx: Any,
        *,
        target: str,
        released_by: str,
        released_at: float,
        through: int | None = None,
    ) -> dict[str, Any]:
        """Sole writer of `state = 'clear'` and `released_through` on `operations.flood_holds`."""
        cur_row = tx.execute("SELECT released_through FROM flood_holds WHERE target = ?", (target,)).fetchone()
        new_through = int(cur_row["released_through"])
        if through is not None and through > new_through:
            new_through = int(through)
        tx.execute(
            "UPDATE flood_holds "
            "SET state = 'clear', released_through = ?, released_at = ?, released_by = ? "
            "WHERE target = ? AND state = 'held'",
            (new_through, float(released_at), released_by, target),
        )
        return dict(tx.execute("SELECT * FROM flood_holds WHERE target = ?", (target,)).fetchone())

    # @beacon[
    #   id=msg.flood@FloodGuard.reconcile,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=O(1) early return when global:* held; indexed SQL precheck + BEGIN IMMEDIATE revalidate/commit for Level 2 (global:* + one emergency:engine:flood-stop:<E>) ahead of Level 1 (flood-hold:<target>:<E>).,
    # ]
    @staticmethod
    def reconcile(
        store: Store,
        *,
        now: float,
        per_recipient_limit: int = PER_RECIPIENT_LIMIT,
        global_recipients_limit: int = GLOBAL_RECIPIENTS_LIMIT,
    ) -> dict[str, Any]:
        """Evaluate first-class waiting pile counts and latch Level 2 or Level 1 holds atomically."""
        ts = float(now)
        with store.read_snapshot() as snap:
            view = _SnapTx(snap)
            held_rows = snap.read("SELECT target FROM flood_holds WHERE state = 'held' ORDER BY target ASC")
            held_targets = {str(r["target"]) for r in held_rows}
            if GLOBAL_TARGET in held_targets:
                return {
                    "global_held": True,
                    "held_targets": held_targets,
                    "latched_global": False,
                    "latched_targets": [],
                    "notices": [],
                }
            precheck = snap.read(
                'SELECT "to", COUNT(*) AS raw_cnt FROM messages INDEXED BY idx_messages_state '
                "WHERE state = 'waiting' AND kind != 'away' "
                'GROUP BY "to" HAVING COUNT(*) >= ? '
                'ORDER BY raw_cnt DESC, "to" ASC',
                (per_recipient_limit,),
            )
            if not precheck:
                return {
                    "global_held": False,
                    "held_targets": held_targets,
                    "latched_global": False,
                    "latched_targets": [],
                    "notices": [],
                }
            primary = FloodGuard._primary_holder(view)
            primary_id = str(primary["id"]) if primary is not None else None
            flooded_candidates: list[str] = []
            for prow in precheck:
                tgt = str(prow["to"])
                cnt = FloodGuard._count_eligible_for_target(
                    view,
                    tgt,
                    stop_at=per_recipient_limit,
                    primary_holder_id=primary_id,
                )
                if cnt >= per_recipient_limit:
                    flooded_candidates.append(tgt)
                    if len(flooded_candidates) >= global_recipients_limit:
                        break

        need_global = len(flooded_candidates) >= global_recipients_limit
        unheld_flooded = [t for t in flooded_candidates if t not in held_targets]
        if not need_global and not unheld_flooded:
            return {
                "global_held": False,
                "held_targets": held_targets,
                "latched_global": False,
                "latched_targets": [],
                "notices": [],
            }

        # Revalidate and latch atomically in one ('operations', 'state') write transaction.
        with store.write(("operations", "state")) as tx:
            held_rows = tx.execute("SELECT target FROM flood_holds WHERE state = 'held' ORDER BY target ASC").fetchall()
            held_targets = {str(r["target"]) for r in held_rows}
            if GLOBAL_TARGET in held_targets:
                return {
                    "global_held": True,
                    "held_targets": held_targets,
                    "latched_global": False,
                    "latched_targets": [],
                    "notices": [],
                }
            tx_precheck = tx.execute(
                'SELECT "to", COUNT(*) AS raw_cnt FROM messages INDEXED BY idx_messages_state '
                "WHERE state = 'waiting' AND kind != 'away' "
                'GROUP BY "to" HAVING COUNT(*) >= ? '
                'ORDER BY raw_cnt DESC, "to" ASC',
                (per_recipient_limit,),
            ).fetchall()
            primary = FloodGuard._primary_holder(tx)
            primary_id = str(primary["id"]) if primary is not None else None
            confirmed_flooded: list[str] = []
            top_cap = max(global_recipients_limit, 10)
            for prow in tx_precheck:
                tgt = str(prow["to"])
                cnt = FloodGuard._count_eligible_for_target(
                    tx,
                    tgt,
                    stop_at=per_recipient_limit,
                    primary_holder_id=primary_id,
                )
                if cnt >= per_recipient_limit:
                    confirmed_flooded.append(tgt)
                    if len(confirmed_flooded) >= top_cap:
                        break

            # Level 2 checked BEFORE emitting any Level 1 hold or notice.
            if len(confirmed_flooded) >= global_recipients_limit:
                prev = tx.execute(
                    "SELECT episode, released_through FROM flood_holds WHERE target = ?",
                    (GLOBAL_TARGET,),
                ).fetchone()
                episode = int(prev["episode"]) + 1 if prev is not None else 1
                released_through = int(prev["released_through"]) if prev is not None else 0
                max_id = int(tx.execute("SELECT COALESCE(MAX(id), 0) AS m FROM messages").fetchone()["m"])
                top_recipients: list[dict[str, Any]] = []
                for tgt in confirmed_flooded[:10]:
                    pile = FloodGuard._summarize_target_pile(tx, tgt, primary_holder_id=primary_id)
                    top_recipients.append({"target": tgt, **pile})
                body = FloodGuard._format_level2_body(episode, len(confirmed_flooded), max_id, top_recipients)
                notice_key = state_messages.emergency_key("engine", f"flood-stop:{episode}")
                notice_row, _created = state_messages.notice(
                    tx,
                    key=notice_key,
                    sender="engine",
                    to="role:primary",
                    body=body,
                    now=ts,
                    _mint=state_messages._FLOOD_STOP_MINT,
                )
                FloodGuard._upsert_held_row(
                    tx,
                    target=GLOBAL_TARGET,
                    episode=episode,
                    held_at=ts,
                    trigger_count=len(confirmed_flooded),
                    notice_message_id=int(notice_row["id"]),
                    released_through=released_through,
                )
                held_targets.add(GLOBAL_TARGET)
                return {
                    "global_held": True,
                    "held_targets": held_targets,
                    "latched_global": True,
                    "latched_targets": [],
                    "notices": [{"id": int(notice_row["id"]), "key": notice_key, "to": "role:primary"}],
                }

            # Level 1: latch each newly flooded target with one notice to role:primary.
            latched_targets: list[str] = []
            notices: list[dict[str, Any]] = []
            for tgt in confirmed_flooded:
                if tgt in held_targets:
                    continue
                pile = FloodGuard._summarize_target_pile(tx, tgt, primary_holder_id=primary_id)
                if int(pile["count"]) < per_recipient_limit:
                    continue
                prev = tx.execute(
                    "SELECT episode, released_through FROM flood_holds WHERE target = ?",
                    (tgt,),
                ).fetchone()
                episode = int(prev["episode"]) + 1 if prev is not None else 1
                released_through = int(prev["released_through"]) if prev is not None else 0
                notice_key = f"{FLOOD_HOLD_PREFIX}{tgt}:{episode}"
                body = FloodGuard._format_level1_body(tgt, episode, pile)
                notice_row, _created = state_messages.notice(
                    tx,
                    key=notice_key,
                    sender="engine",
                    to="role:primary",
                    body=body,
                    now=ts,
                    _mint=state_messages._FLOOD_HOLD_MINT,
                )
                FloodGuard._upsert_held_row(
                    tx,
                    target=tgt,
                    episode=episode,
                    held_at=ts,
                    trigger_count=int(pile["count"]),
                    notice_message_id=int(notice_row["id"]),
                    released_through=released_through,
                )
                held_targets.add(tgt)
                latched_targets.append(tgt)
                notices.append({"id": int(notice_row["id"]), "key": notice_key, "to": "role:primary"})

            return {
                "global_held": False,
                "held_targets": held_targets,
                "latched_global": False,
                "latched_targets": latched_targets,
                "notices": notices,
            }

    @staticmethod
    def release(
        store: Store,
        *,
        target: str,
        deliver_waiting: bool = False,
        through: int | None = None,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        now: float | None = None,
        per_recipient_limit: int = PER_RECIPIENT_LIMIT,
        global_recipients_limit: int = GLOBAL_RECIPIENTS_LIMIT,
    ) -> dict[str, Any]:
        """Explicit attested `role:primary` release of a Level 1 or Level 2 flood hold."""
        if not isinstance(target, str) or not target.strip():
            raise StateRefused("invalid_argument", "release target must be a non-empty string")
        canonical_target = GLOBAL_TARGET if target == GLOBAL_TARGET else vocab.parse_recipient(target)
        if deliver_waiting:
            if through is None or isinstance(through, bool) or not isinstance(through, int) or through < 1:
                raise StateRefused("invalid_argument", "--deliver-waiting requires --through M-<id> (>= 1)")
        elif through is not None:
            raise StateRefused("invalid_argument", "--through is only valid with --deliver-waiting")

        ts = time.time() if now is None else float(now)
        with store.write(("operations", "state")) as tx:
            caller_row = state_sessions.check_caller(tx, caller, env)
            if not state_sessions.holds(tx, caller_row["id"], "role:primary"):
                raise StateRefused(
                    "no_authority",
                    f"only role:primary may release flood holds, got {caller_row['id']}",
                )
            existing = tx.execute(
                "SELECT * FROM flood_holds WHERE target = ?",
                (canonical_target,),
            ).fetchone()
            if existing is None or existing["state"] != "held":
                raise StateRefused("not_held", f"flood hold {canonical_target} is not held")

            if deliver_waiting:
                max_id = int(tx.execute("SELECT COALESCE(MAX(id), 0) AS m FROM messages").fetchone()["m"])
                if through is None or through < 1 or through > max_id:
                    raise StateRefused(
                        "invalid_argument",
                        f"through M-{through} out of range (1..M-{max_id})",
                    )

            primary = FloodGuard._primary_holder(tx)
            primary_id = str(primary["id"]) if primary is not None else None

            if canonical_target == GLOBAL_TARGET:
                cleared_recipients: list[str] = []
                still_held_recipients: list[str] = []
                if deliver_waiting:
                    g_cleared = FloodGuard._clear_hold_row(
                        tx,
                        target=GLOBAL_TARGET,
                        released_by=caller_row["id"],
                        released_at=ts,
                        through=through,
                    )
                    other_held = [
                        str(r["target"])
                        for r in tx.execute(
                            "SELECT target FROM flood_holds WHERE state = 'held' ORDER BY target ASC"
                        ).fetchall()
                        if str(r["target"]) != GLOBAL_TARGET
                    ]
                    for tgt in other_held:
                        FloodGuard._clear_hold_row(
                            tx,
                            target=tgt,
                            released_by=caller_row["id"],
                            released_at=ts,
                            through=through,
                        )
                        cleared_recipients.append(tgt)
                else:
                    tx_precheck = tx.execute(
                        'SELECT "to", COUNT(*) AS raw_cnt FROM messages INDEXED BY idx_messages_state '
                        "WHERE state = 'waiting' AND kind != 'away' "
                        'GROUP BY "to" HAVING COUNT(*) >= ? '
                        'ORDER BY raw_cnt DESC, "to" ASC',
                        (per_recipient_limit,),
                    ).fetchall()
                    flooded_now: list[str] = []
                    for prow in tx_precheck:
                        tgt = str(prow["to"])
                        if (
                            FloodGuard._count_eligible_for_target(
                                tx,
                                tgt,
                                stop_at=per_recipient_limit,
                                primary_holder_id=primary_id,
                            )
                            >= per_recipient_limit
                        ):
                            flooded_now.append(tgt)
                            if len(flooded_now) >= global_recipients_limit:
                                break
                    if len(flooded_now) >= global_recipients_limit:
                        raise StateRefused(
                            "flood_still_active",
                            f"{len(flooded_now)} recipients still have >= {per_recipient_limit} eligible waiting rows; "
                            "drop junk or pass --deliver-waiting --through M-<id>",
                            details={"flooded_recipients": flooded_now, "threshold": global_recipients_limit},
                        )
                    g_cleared = FloodGuard._clear_hold_row(
                        tx,
                        target=GLOBAL_TARGET,
                        released_by=caller_row["id"],
                        released_at=ts,
                        through=None,
                    )
                    other_held = [
                        str(r["target"])
                        for r in tx.execute(
                            "SELECT target FROM flood_holds WHERE state = 'held' ORDER BY target ASC"
                        ).fetchall()
                        if str(r["target"]) != GLOBAL_TARGET
                    ]
                    for tgt in other_held:
                        cnt = FloodGuard._count_eligible_for_target(
                            tx,
                            tgt,
                            stop_at=per_recipient_limit,
                            primary_holder_id=primary_id,
                        )
                        if cnt < per_recipient_limit:
                            FloodGuard._clear_hold_row(
                                tx,
                                target=tgt,
                                released_by=caller_row["id"],
                                released_at=ts,
                                through=None,
                            )
                            cleared_recipients.append(tgt)
                        else:
                            still_held_recipients.append(tgt)
                return {
                    **g_cleared,
                    "cleared_recipients": cleared_recipients,
                    "still_held_recipients": still_held_recipients,
                }

            # Level 1 per-recipient release.
            if not deliver_waiting:
                cnt = FloodGuard._count_eligible_for_target(
                    tx,
                    canonical_target,
                    stop_at=None,
                    primary_holder_id=primary_id,
                )
                if cnt >= per_recipient_limit:
                    raise StateRefused(
                        "pile_still_waiting",
                        f"{canonical_target} still has {cnt} eligible waiting rows (>= {per_recipient_limit}); "
                        "drop junk or pass --deliver-waiting --through M-<id>",
                        details={
                            "target": canonical_target,
                            "eligible_waiting": cnt,
                            "threshold": per_recipient_limit,
                        },
                    )
            return FloodGuard._clear_hold_row(
                tx,
                target=canonical_target,
                released_by=caller_row["id"],
                released_at=ts,
                through=through if deliver_waiting else None,
            )
