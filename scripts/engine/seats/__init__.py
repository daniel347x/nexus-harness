"""Seats, the standing seats core (spec [ap:D0GOY0] §6, §11–§16): who holds each standing role (the inbox, the
allocator, the primary, the watch), and only a handover changes it.

The interface is five verbs, the same from Python and from ``oc.sh standing``: ``holder``, ``deliver``, ``hand_over``,
``done``, ``health``. S-0 builds ``holder``, ``hand_over``'s commit step and ``holds`` (whether a session holds a role
now, §14.3); S-A adds ``deliver`` and ``hand_over``'s prepare and tell steps, S-B ``done`` and ``health``.

Seats imports the Store and the Door only (§9): never Meta, never the Switchboard.
"""
from __future__ import annotations

from ..store import Store
from . import tenures
from .roles import Roles, load
from .tenures import Hold, HandoverConflict, Tenure

__all__ = ["Seats", "Tenure", "Hold", "HandoverConflict", "Roles", "load"]


# @beacon[
#   id=engine-seats@Seats,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Seats' one Python interface over the store and the declarations (config/standing_roles.toml): holder(role) · hand_over(role, to=…, page=…) (the commit step; S-A adds the prepare and tell steps) · holds(role, session) (§14.3's check); S-A adds deliver, S-B done and health.,
# ]
class Seats:
    """The standing seats on one store, as the declarations name them."""

    def __init__(self, store: Store, roles: Roles | None = None):
        self.store = store
        self.roles = roles if roles is not None else load()

    @classmethod
    def open(cls, roles: Roles | None = None) -> "Seats":
        """Seats on the live store (``Store.open()``) and the shipped declarations."""
        return cls(Store.open(), roles)

    def holder(self, role: str) -> Tenure | None:
        """The role's current tenure, or None."""
        return tenures.holder(self.store, self.roles, role)

    def hand_over(self, role: str, *, to: str | None = None, page: str | None = None, title: str | None = None,
                  agent: str | None = None, expect: int | None = None, ending: str = "handover",
                  now: float | None = None) -> Tenure:
        """End the role's tenure and open the next, held by ``to`` (see ``tenures.hand_over``)."""
        if to is None:
            raise NotImplementedError("hand_over without `to` picks, pages and starts a successor (§14.1 prepare): "
                                      "that arrives with S-A; pass the successor's session")
        return tenures.hand_over(self.store, self.roles, role, to=to, page=page, title=title, agent=agent,
                                 expect=expect, ending=ending, now=now)

    def holds(self, role: str, session: str) -> Hold:
        """Whether ``session`` holds ``role`` now; else the refusal line its verbs print."""
        return tenures.holds(self.store, self.roles, role, session)
