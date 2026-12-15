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
})

VALID_FILLER_STORE_MODULES: frozenset[str] = frozenset({"alloc", "desk"})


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


# @beacon[
#   id=engine.state@CoreExtensions,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Immutable single-registry container built solely by engine.identity.load_extension_fillers() holding validated X1-X10 and X12-X15 bound hooks (X11 is core; no X16/X17), per-(piece, iface) store_modules in {alloc, desk}, and BoundFillerContext instances.,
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


# @beacon[
#   id=engine.state@seal_write_modules,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single-registry selector for Store.write(...) on programs.seal and quick-lead done-stop: returns ('alloc', 'state') iff F3's X7 filler is bound with 'alloc' in store_modules, else 'state'.,
# ]
def seal_write_modules() -> str | tuple[str, str]:
    """Return ('alloc', 'state') iff F3's X7 filler is bound with 'alloc' in store_modules, else 'state'."""
    from ..identity import load_extension_fillers

    exts = load_extension_fillers()
    if exts.get_hook("F3", "X7") is not None and "alloc" in exts.store_modules_for("F3", "X7"):
        return ("alloc", "state")
    return "state"
