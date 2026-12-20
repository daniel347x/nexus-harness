"""First-class engine state primitives and ONE static filler registry (Destination 2, 2c)."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

VALID_EXTENSION_INTERFACES: frozenset[str] = frozenset({
    "X1",
    "X2",
    "X3",
    "X4",
    "X5",
    "X6",
    "X7",
    "X8",
    "X9",
    "X10",
    "X12",
    "X13",
    "X14",
    "X15",
    "X18",
    "X19",
    "X20",
    "X21",
    "X22",
})

VALID_FILLER_STORE_MODULES: frozenset[str] = frozenset({
    "alloc",
    "desk",
    "purge",
    "supervision",
    "operations",
})


class StateRefused(Exception):
    """Typed refusal raised by engine.state core writers and filler gates; rolls back tx."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.details: dict[str, Any] = dict(details) if details is not None else {}
        super().__init__(f"{code}: {message}")


class FillerLoadError(StateRefused):
    """Raised loudly when config/field_ownership.toml or a declared filler fails validation/import."""

    def __init__(
        self,
        message: str,
        *,
        piece: str | None = None,
        code: str = "filler_load_failed",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.piece = piece
        super().__init__(code, message, details=details)


class BoundFillerContext:
    """Per-piece capability object handed to a filler factory by load_extension_fillers()."""

    __slots__ = ("_piece", "_key_prefixes")

    def __init__(self, piece: str, key_prefixes: Iterable[str]) -> None:
        object.__setattr__(self, "_piece", piece)
        object.__setattr__(self, "_key_prefixes", tuple(key_prefixes))

    @property
    def piece(self) -> str:
        return self._piece

    @property
    def key_prefixes(self) -> tuple[str, ...]:
        return self._key_prefixes

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("BoundFillerContext is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("BoundFillerContext is immutable")

    def return_waiting(self, tx: Any, *, key: str, why: str) -> bool:
        """Return a waiting message belonging strictly to this piece's declared key families."""
        from .messages import _return_waiting_bound

        return _return_waiting_bound(
            tx,
            piece=self._piece,
            key_prefixes=self._key_prefixes,
            key=key,
            why=why,
        )

    def send_ring(
        self,
        tx: Any,
        *,
        sender: str | None,
        key: str,
        to: str,
        wake: str,
        body: str,
        supersedes: int | None = None,
        now: float | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Insert a key-family-bound supervision ring (`kind='ring'`, `delivery='steer'`) to a canonical reporting recipient."""
        from .messages import _send_ring_bound

        return _send_ring_bound(
            tx,
            piece=self._piece,
            key_prefixes=self._key_prefixes,
            sender=sender,
            key=key,
            to=to,
            wake=wake,
            body=body,
            supersedes=supersedes,
            now=now,
        )


# @beacon[
#   id=engine.state@CoreExtensions,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Immutable single-registry container built solely by engine.identity.load_extension_fillers() holding validated X1-X10, X12-X15 and X18-X22 bound hooks (X11 is core; X22 is the everyday-park routing-close hook filled only by F5), per-(piece, iface) store_modules in {alloc, desk, purge, supervision, operations}, and BoundFillerContext instances (return_waiting and CH-S send_ring).,
# ]
class CoreExtensions:
    """Immutable bound extension-filler registry constructed solely by load_extension_fillers()."""

    __slots__ = ("_hooks", "_by_piece_iface", "_store_modules", "_contexts", "_pieces")

    def __init__(
        self,
        *,
        hooks: Mapping[str, Sequence[tuple[str, Callable[..., Any]]]],
        store_modules: Mapping[tuple[str, str], Iterable[str]],
        contexts: Mapping[str, BoundFillerContext],
        pieces: Iterable[str],
    ) -> None:
        frozen_hooks: dict[str, tuple[tuple[str, Callable[..., Any]], ...]] = {}
        by_piece_iface: dict[tuple[str, str], Callable[..., Any]] = {}
        for iface, entries in hooks.items():
            packed = tuple((p, fn) for p, fn in entries)
            frozen_hooks[iface] = packed
            for piece_name, fn in packed:
                by_piece_iface[(piece_name, iface)] = fn
        frozen_store_modules = {
            (p, iface): frozenset(mods)
            for (p, iface), mods in store_modules.items()
        }
        object.__setattr__(self, "_hooks", frozen_hooks)
        object.__setattr__(self, "_by_piece_iface", by_piece_iface)
        object.__setattr__(self, "_store_modules", frozen_store_modules)
        object.__setattr__(self, "_contexts", dict(contexts))
        object.__setattr__(self, "_pieces", frozenset(pieces))

    @property
    def pieces(self) -> frozenset[str]:
        return self._pieces

    def hooks_for(self, interface: str) -> tuple[tuple[str, Callable[..., Any]], ...]:
        return self._hooks.get(interface, ())

    def get_hook(self, piece: str, interface: str) -> Callable[..., Any] | None:
        return self._by_piece_iface.get((piece, interface))

    def store_modules_for(self, piece: str, interface: str) -> frozenset[str]:
        return self._store_modules.get((piece, interface), frozenset())

    def context_for(self, piece: str) -> BoundFillerContext | None:
        return self._contexts.get(piece)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("CoreExtensions is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("CoreExtensions is immutable")


def require_executable_filler(
    piece: str,
    interface: str,
    *,
    registry: CoreExtensions | None = None,
) -> Callable[..., Any]:
    """Verify required piece is declared, loadable, and bound to a live callable for interface."""
    if registry is None:
        from ..identity import load_extension_fillers

        try:
            registry = load_extension_fillers()
        except FillerLoadError as exc:
            if exc.piece == piece:
                raise StateRefused(
                    f"required_piece_missing:{piece}",
                    f"required filler {piece} failed to load for {interface}: {exc.message}",
                    details={"piece": piece, "interface": interface},
                ) from None
            raise

    hook = registry.get_hook(piece, interface)
    if hook is None or not callable(hook):
        raise StateRefused(
            f"required_piece_missing:{piece}",
            f"required filler {piece} is not declared and bound for {interface}",
            details={"piece": piece, "interface": interface},
        )
    return hook


def _write_modules_for(
    interfaces: Iterable[str],
    *,
    exts: CoreExtensions | None = None,
    extra_modules: Iterable[str] = (),
) -> str | tuple[str, ...]:
    """Resolve Store.write module or static canonical tuple required by bound fillers across interfaces."""
    from .. import store as engine_store
    from ..identity import load_extension_fillers

    ifaces = tuple(interfaces)
    loaded = load_extension_fillers() if exts is None else exts
    mods: set[str] = set(extra_modules)
    for iface in ifaces:
        for piece, _hook in loaded.hooks_for(iface):
            mods.update(loaded.store_modules_for(piece, iface))
    mods.discard("state")
    if not mods:
        return "state"
    comp = tuple(sorted(mods | {"state"}))
    if comp not in engine_store.ALLOWED_MODULE_COMPOSITIONS:
        raise StateRefused(
            "invalid_store_composition",
            f"bound fillers for {ifaces!r} require unadmitted Store.write composition {comp!r}",
            details={"interfaces": list(ifaces), "composition": list(comp)},
        )
    return comp


def check_tx_modules(
    tx: Any,
    exts: CoreExtensions,
    interfaces: Iterable[str],
) -> None:
    """Verify tx.modules covers every bound filler's store_modules across interfaces, else missing_store_module."""
    missing: set[str] = set()
    tx_mods = getattr(tx, "modules", frozenset())
    for iface in interfaces:
        for piece, _hook in exts.hooks_for(iface):
            req = exts.store_modules_for(piece, iface)
            if not (req <= tx_mods):
                missing.update(req - tx_mods)
    if missing:
        needed = sorted(missing)
        raise StateRefused(
            "missing_store_module",
            f"transaction modules {sorted(tx_mods)!r} missing required filler store modules {needed!r}",
            details={"missing_modules": needed, "tx_modules": sorted(tx_mods)},
        )


# @beacon[
#   id=engine.state@seal_write_modules,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single-registry multi-module selector for Store.write(...) across bound X6/X7 fillers (CH-W): returns 'state' or canonical sorted tuple in ALLOWED_MODULE_COMPOSITIONS; paired with stop/start/seat/birth(X1,X2,X12,X6)/close(X6,X19)/resume/reopen/drain/failed_start/pre_effect(X1,X12)/claim(X3)_write_modules and check_tx_modules.,
# ]
def seal_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X6/X7 fillers."""
    return _write_modules_for(("X6", "X7"))


def stop_write_modules(*, kind: str, close: bool = False) -> str | tuple[str, ...]:
    """Return 'state' or the Store.write tuple for bound X5 fillers, plus X6/X7 (seal) and X22 (own everyday park) on --done, X22 on --close."""
    if kind == "done":
        return _write_modules_for(("X5", "X6", "X7", "X22"))
    if close:
        return _write_modules_for(("X5", "X22"))
    return _write_modules_for(("X5",))


# @beacon[
#   id=engine.state@park_write_modules,
#   slice_labels=opc-data-map,opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=Store.write selector for sessions.park: 'state' plus the store modules of the bound X22 everyday-park filler (F5 supervision); every everyday door opens its park transaction with it.,
# ]
def park_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by the bound X22 everyday-park filler."""
    return _write_modules_for(("X22",))


def start_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X1/X12/X6 fillers."""
    return _write_modules_for(("X1", "X12", "X6"))


def seat_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X2/X12/X6 fillers."""
    return _write_modules_for(("X2", "X12", "X6"))


def birth_write_modules(*, queue: bool = False) -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X1/X2/X12/X6 fillers (+ 'alloc' when queue=True)."""
    return _write_modules_for(
        ("X1", "X2", "X12", "X6"),
        extra_modules=("alloc",) if queue else (),
    )


def close_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X6/X19 fillers."""
    return _write_modules_for(("X6", "X19"))


def resume_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X1/X20 fillers."""
    return _write_modules_for(("X1", "X20"))


def reopen_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X12 fillers."""
    return _write_modules_for(("X12",))


def drain_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X12 fillers."""
    return _write_modules_for(("X12",))


def failed_start_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X6/X12 fillers."""
    return _write_modules_for(("X6", "X12"))


def pre_effect_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X1/X12 fillers."""
    return _write_modules_for(("X1", "X12"))


def claim_write_modules() -> str | tuple[str, ...]:
    """Return 'state' or the canonical sorted Store.write tuple needed by bound X3 fillers."""
    return _write_modules_for(("X3",))


__all__ = [
    "BoundFillerContext",
    "CoreExtensions",
    "FillerLoadError",
    "StateRefused",
    "VALID_EXTENSION_INTERFACES",
    "VALID_FILLER_STORE_MODULES",
    "birth_write_modules",
    "check_tx_modules",
    "claim_write_modules",
    "close_write_modules",
    "drain_write_modules",
    "failed_start_write_modules",
    "park_write_modules",
    "pre_effect_write_modules",
    "reopen_write_modules",
    "require_executable_filler",
    "resume_write_modules",
    "seal_write_modules",
    "seat_write_modules",
    "start_write_modules",
    "stop_write_modules",
]
