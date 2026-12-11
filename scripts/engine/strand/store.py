"""The Strand's atomic loss record (W2-A §6.3 item 3): losses and their one notice commit together.

``Strand.record_losses_and_notify`` opens ONE declared ``("strand", "msg")`` outbox transaction and delegates the
notice to ``Mail.send(..., tx=tx)``, so a failure while writing the notice rolls every loss row back with it.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import time

from ..msg import Mail
from ..store import Store
from .schema import STRAND_SCHEMA


# @beacon[
#   id=strand@Strand,
#   slice_labels=opc-mail,opc-engine,
#   kind=ast,
#   comment=Durable Strand loss store backed by strand_losses and atomic ("strand", "msg") outbox delivery through Mail.send.,
# ]
class Strand:
    """The Strand's loss record over the engine store, with its notice sent through the mailbox in one transaction."""

    def __init__(self, store: Store, *, mail: Mail | None = None, clock=time.time):
        self.store = store
        self.mail = mail if mail is not None else Mail(store, clock=clock)
        self.clock = clock

    @classmethod
    def ensure(cls, store: Store) -> int:
        """Apply the Strand's schema (module ``"strand"``) and return its version."""
        return store.schema("strand", STRAND_SCHEMA)

    # @beacon[
    #   id=strand@Strand.record_losses_and_notify,
    #   slice_labels=opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Records lost jobs and their optional notice in ONE declared ("strand", "msg") outbox transaction: the notice commits through Mail.send(tx=tx), every loss row links to it with status pending, and any failure rolls back both tables atomically.,
    # ]
    def record_losses_and_notify(self, losses: Sequence[Mapping[str, object]], *, session: str,
                                 notice_body: str | None, notice_key: str | None,
                                 now: float | None = None) -> dict:
        """Upsert ``losses`` and, when given, their one notice inside a single declared outbox transaction."""
        with self.store.write(("strand", "msg")) as tx:
            ts = float(self.clock()) if now is None else float(now)
            notice = None
            if notice_body is not None and notice_key is not None:
                notice = self.mail.send(
                    key=notice_key, kind="notice", when="now", sender="engine",
                    recipient=f"session:{session}", body=notice_body, authority="system",
                    sender_actor="strand", sender_class="system", author_kind="system_notice", tx=tx,
                )
            for loss in losses:
                status = "pending" if notice is not None else str(loss.get("status") or "found")
                message_id = notice["id"] if notice is not None else loss.get("message")
                cause = str(loss["cause"] or "restart")
                if cause not in ("restart", "reload"):
                    cause = "restart"   # strand_losses' closed vocabulary; the cutover normalizes the same way
                tx.execute(
                    "INSERT INTO strand_losses(job, session, cause, lost_at, noted_at, status, message) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(job) DO UPDATE SET session=excluded.session, cause=excluded.cause, "
                    "lost_at=excluded.lost_at, noted_at=excluded.noted_at, status=excluded.status, "
                    "message=excluded.message",
                    (loss["job"], session, cause, loss["lost_at"], loss["noted_at"], status, message_id),
                )
            tx.event("strand.recorded", at=ts, session=session, subject=notice_key, module="strand",
                     count=len(losses), message=notice["id"] if notice is not None else None)
            return {"recorded": len(losses), "notice": notice}
