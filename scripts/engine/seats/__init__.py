"""Seats, the standing seats core (spec [ap:D0GOY0] §6, §11–§16): who holds each standing role (the inbox, the
allocator, the primary, the watch), and only a handover changes it.

The interface is five verbs, the same from Python and from ``oc.sh standing``: ``holder``, ``deliver``, ``hand_over``,
``done``, ``health``. S-0 built ``holder``, ``hand_over``'s commit step and ``holds`` (whether a session holds a role
now, §14.3). S-A adds ``deliver`` with ``resolve`` (addresses, §12), ``hand_over``'s prepare and tell steps (§14.1),
``stand_down``, and ``health`` from what the store holds (§16); S-B adds ``done``, the keeper's duty steps and the
rest of ``health``.

Seats imports the Store and the Door only (§9): never Meta, never the Switchboard.
"""
from __future__ import annotations

from ..door import Door
from ..store import Store
from . import address, handover, health as _health, tenures
from .address import Delivery, Resolved, Unheld
from .handover import Handover
from .health import Health
from .roles import Roles, load
from .tenures import Hold, HandoverConflict, Tenure

__all__ = ["Seats", "Tenure", "Hold", "HandoverConflict", "Handover", "Health", "Delivery", "Resolved", "Unheld",
           "Roles", "load"]


# @beacon[
#   id=engine-seats@Seats,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Seats' one Python interface over the store, the Door and the declarations (config/standing_roles.toml): holder(role) · deliver(address, text, label=, key=) (resolved to the role's holder at delivery time; pages and sessions of ended tenures redirect) · resolve(address) · hand_over(role) (prepare: ladder seat, page from the role's template, start; commit; tell the predecessor) · stand_down(role) · health(role) · holds(role, session) (§14.3's refusal); S-B adds done.,
# ]
class Seats:
    """The standing seats on one store, as the declarations name them."""

    def __init__(self, store: Store, roles: Roles | None = None, door: Door | None = None):
        self.store = store
        self.roles = roles if roles is not None else load()
        self.door = door if door is not None else Door(store)

    @classmethod
    def open(cls, roles: Roles | None = None) -> "Seats":
        """Seats on the live store (``Store.open()``) and the shipped declarations."""
        return cls(Store.open(), roles)

    def holder(self, role: str) -> Tenure | None:
        """The role's current tenure, or None."""
        return tenures.holder(self.store, self.roles, role)

    def resolve(self, address_: str, *, inbox_health: str | None = None) -> Resolved:
        """What an address names now: a role and its holder (with the redirection line), or a program's handle."""
        return address.resolve(self, address_, inbox_health=inbox_health)

    def deliver(self, address_: str, text: str, *, label, key: str | None = None, when: str = "now",
                sender: str | None = None, kind: str | None = None) -> Delivery:
        """Send ``text`` to the holder of the role ``address_`` names, once per ``key``, never to a retired holder."""
        return address.deliver(self, address_, text, label=label, key=key, when=when, sender=sender, kind=kind)

    def hand_over(self, role: str, *, to: str | None = None, page: str | None = None, title: str | None = None,
                  agent: str | None = None, carry: str | None = None, expect: int | None = None,
                  ending: str = "handover", starter=None, tell: bool = True, now: float | None = None) -> Handover:
        """End the role's tenure and open the next (prepared from the ladder and the template unless ``to`` is
        given), then tell the predecessor. → the Handover (its new tenure's fields read through it)."""
        return handover.hand_over(self, role, to=to, page=page, title=title, agent=agent, carry=carry, expect=expect,
                                  ending=ending, starter=starter, tell=tell, now=now)

    def stand_down(self, role: str, *, now: float | None = None, tell: bool = True) -> Tenure:
        """End the role's tenure with no successor (the Manager's stop) → the ended tenure."""
        return handover.stand_down(self, role, now=now, tell=tell)

    def health(self, role: str, *, now: float | None = None, check_host: bool = False, alive=None) -> Health:
        """The role's one reading (``check_host`` adds the holder's liveness from its backend)."""
        return _health.health(self, role, now=now, check_host=check_host, alive=alive)

    def holds(self, role: str, session: str) -> Hold:
        """Whether ``session`` holds ``role`` now; else the refusal line its verbs print."""
        return tenures.holds(self.store, self.roles, role, session)
