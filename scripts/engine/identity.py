"""Single caller session-identity reader and Linux cgroup-v2 system-unit attestation (I-3, Design §3.1)."""
from __future__ import annotations

import importlib
import os
from collections.abc import Mapping as MappingABC
from pathlib import Path
import re
import socket
import stat
import tomllib
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    from .state import CoreExtensions

SESSION_ENV_VARS: tuple[str, ...] = (
    "CC_CONTEXT_EXECUTION_ID",
    "AGY_CONTEXT_EXECUTION_ID",
    "OPENCODE_SESSION_ID",
)
INIT_CGROUP_NS = "cgroup:[4026531835]"
# WSL 3.x runs the whole distro, systemd (PID 1) included, in a non-initial cgroup namespace whose inode
# changes per boot. Service users cannot read /proc/1/ns/cgroup, so root pins PID 1's namespace at boot
# (scripts/systemd/oc-cgroup-ns-pin.service, ordered before sysinit.target) into this root-owned file.
DEFAULT_NS_PIN = Path("/run/oc-cgroup-ns-pin/init-cgroup-ns")
_NS_TARGET_RE = re.compile(r"^cgroup:\[[0-9]+\]$")
_SYSTEM_UNIT_RE = re.compile(r"^0::/system\.slice/([^/\s]+)\.service$")
DEFAULT_OWNERSHIP_CONFIG = Path(__file__).resolve().parents[2] / "config" / "field_ownership.toml"
DEFAULT_CGROUP_FILE = Path("/proc/self/cgroup")
DEFAULT_NS_LINK = Path("/proc/self/ns/cgroup")
_PROC_ROOT = Path("/proc")
_SO_PEERPIDFD = 77  # Linux 6.5+ / 6.6.87 literal option; Python 3.12 defines no socket.SO_PEERPIDFD
VALID_ACTOR_KINDS = frozenset({"job", "app"})


class IdentityRefused(Exception):
    """Refusal raised when caller identity or system-unit attestation cannot be established."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def _non_empty_session_vars(env: Mapping[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name in SESSION_ENV_VARS:
        value = env.get(name)
        if isinstance(value, str) and bool(value.strip()):
            found.append((name, value.strip()))
    return found


# @beacon[
#   id=engine.identity@session_identity,
#   slice_labels=opc-data-map,opc-program-core,
#   kind=ast,
#   comment=Single caller session-identity reader: requires exactly one non-empty value among CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID, and OPENCODE_SESSION_ID; raises IdentityRefused(no_identity | several_identities) with zero precedence, fallback, or process-tree walk.,
# ]
def session_identity(environ: Mapping[str, Any] | None = None) -> str:
    """Return the caller's sole non-empty launcher session identity, or raise IdentityRefused."""
    env = os.environ if environ is None else environ
    found = _non_empty_session_vars(env)
    if not found:
        raise IdentityRefused("no_identity", "no session identity environment variable is set")
    if len(found) > 1:
        names = ", ".join(name for name, _ in found)
        raise IdentityRefused("several_identities", f"multiple session identity environment variables set: {names}")
    return found[0][1]


def load_non_session_actors(config_path: str | os.PathLike[str] | None = None) -> dict[str, dict[str, Any]]:
    """Sole runtime parser of config/field_ownership.toml non_session_actors, keyed by systemd unit name."""
    path = DEFAULT_OWNERSHIP_CONFIG if config_path is None else Path(os.fspath(config_path))
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, ValueError) as error:
        raise IdentityRefused("not_attested", f"cannot load non_session_actors from {path}: {error}") from None

    if not isinstance(data, dict) or "non_session_actors" not in data:
        raise IdentityRefused("not_attested", f"{path}: missing non_session_actors list")
    raw_actors = data["non_session_actors"]
    if not isinstance(raw_actors, list):
        raise IdentityRefused("not_attested", f"{path}: non_session_actors must be a list")

    by_unit: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()
    for idx, row in enumerate(raw_actors):
        if not isinstance(row, dict):
            raise IdentityRefused("not_attested", f"{path}: non_session_actors[{idx}] must be a table")
        actor_id = row.get("id")
        kind = row.get("kind")
        unit = row.get("unit")
        acts = row.get("acts")
        if not isinstance(actor_id, str) or not actor_id.strip() or actor_id != actor_id.strip():
            raise IdentityRefused("not_attested", f"{path}: non_session_actors[{idx}].id must be a non-empty string")
        if not isinstance(kind, str) or kind not in VALID_ACTOR_KINDS:
            raise IdentityRefused("not_attested", f"{path}: non_session_actors[{idx}].kind invalid: {kind!r}")
        if (
            not isinstance(unit, str)
            or not unit.endswith(".service")
            or len(unit) <= len(".service")
            or unit != unit.strip()
            or "/" in unit
            or any(ch.isspace() for ch in unit)
        ):
            raise IdentityRefused("not_attested", f"{path}: non_session_actors[{idx}].unit invalid: {unit!r}")
        bare_unit = unit[: -len(".service")]
        expected_id = f"{kind}:{bare_unit}"
        if actor_id != expected_id:
            raise IdentityRefused(
                "not_attested",
                f"{path}: non_session_actors[{idx}].id {actor_id!r} does not match {expected_id!r}",
            )
        if unit in by_unit:
            raise IdentityRefused("not_attested", f"{path}: duplicate unit {unit!r} in non_session_actors")
        if actor_id in seen_ids:
            raise IdentityRefused("not_attested", f"{path}: duplicate id {actor_id!r} in non_session_actors")
        if not isinstance(acts, list) or not all(isinstance(act, str) and bool(act.strip()) for act in acts):
            raise IdentityRefused(
                "not_attested",
                f"{path}: non_session_actors[{idx}].acts must be a list of non-empty strings",
            )
        by_unit[unit] = {"id": actor_id, "kind": kind, "unit": unit, "acts": list(acts)}
        seen_ids.add(actor_id)
    return by_unit


def pinned_init_cgroup_ns(pin_path: str | os.PathLike[str] | None = None, *, owner_uid: int = 0) -> str:
    """Read PID 1's boot-pinned cgroup namespace; refuse unless the pin and its directory are root-owned,
    not group/other-writable, not symlinks, and the content is exactly one `cgroup:[<inode>]` value."""
    path = Path(os.fspath(DEFAULT_NS_PIN if pin_path is None else pin_path))
    try:
        dir_st = os.lstat(path.parent)
    except OSError as error:
        raise IdentityRefused("not_attested", f"cannot read cgroup namespace pin directory {path.parent}: {error}") from None
    if not stat.S_ISDIR(dir_st.st_mode) or dir_st.st_uid != owner_uid or dir_st.st_mode & 0o022:
        raise IdentityRefused(
            "not_attested",
            f"cgroup namespace pin directory {path.parent} must be a uid-{owner_uid} directory without group/other write",
        )
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        raise IdentityRefused("not_attested", f"cannot open cgroup namespace pin {path}: {error}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != owner_uid or st.st_mode & 0o022:
            raise IdentityRefused(
                "not_attested",
                f"cgroup namespace pin {path} must be a uid-{owner_uid} regular file without group/other write",
            )
        raw = os.read(fd, 256)
    finally:
        os.close(fd)
    try:
        value = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        raise IdentityRefused("not_attested", f"cgroup namespace pin {path} is not ASCII") from None
    if not _NS_TARGET_RE.match(value):
        raise IdentityRefused("not_attested", f"cgroup namespace pin {path} holds no cgroup:[<inode>] value: {value!r}")
    return value


# @beacon[
#   id=engine.identity@require_system_cgroup_ns,
#   slice_labels=opc-data-map,opc-program-core,
#   kind=ast,
#   comment=Accepts the kernel's initial cgroup namespace or exactly PID 1's root boot pin; refuses a missing, unsafe or malformed pin.,
# ]
def require_system_cgroup_ns(
    ns_target: str,
    where: str,
    *,
    pin_path: str | os.PathLike[str] | None = None,
    owner_uid: int = 0,
) -> None:
    """Accept only the kernel's initial cgroup namespace or PID 1's root-pinned namespace; refuse anything else."""
    if ns_target == INIT_CGROUP_NS:
        return
    pinned = pinned_init_cgroup_ns(pin_path, owner_uid=owner_uid)
    if ns_target != pinned:
        raise IdentityRefused(
            "not_attested",
            f"non-system cgroup namespace at {where}: {ns_target!r} "
            f"(expected {INIT_CGROUP_NS!r} or PID 1's pinned {pinned!r})",
        )


# @beacon[
#   id=engine.identity@attested_unit,
#   slice_labels=opc-data-map,opc-program-core,
#   kind=ast,
#   comment=Linux cgroup-v2 system-unit attestation in the caller's own process: requires PID 1's cgroup namespace (the kernel's initial one, or the root boot pin /run/oc-cgroup-ns-pin/init-cgroup-ns), single line 0::/system.slice/<unit>.service, no session identity env var, and a listed non_session_actors row (job:* and app:* units) in config/field_ownership.toml; returns (kind, bare_unit) or raises IdentityRefused(not_attested).,
# ]
def attested_unit(
    cgroup_file: str | os.PathLike[str] | None = None,
    *,
    ns_link: str | os.PathLike[str] | None = None,
    environ: Mapping[str, Any] | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> tuple[str, str]:
    """Attest the calling process's systemd system unit in PID 1's cgroup namespace: the kernel's initial one,
    or the root boot pin `/run/oc-cgroup-ns-pin/init-cgroup-ns`."""
    ns_path = os.fspath(DEFAULT_NS_LINK if ns_link is None else ns_link)
    try:
        ns_target = os.readlink(ns_path)
    except OSError as error:
        raise IdentityRefused("not_attested", f"cannot read cgroup namespace {ns_path}: {error}") from None
    require_system_cgroup_ns(ns_target, ns_path)

    cg_path = Path(os.fspath(DEFAULT_CGROUP_FILE if cgroup_file is None else cgroup_file))
    try:
        text = cg_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise IdentityRefused("not_attested", f"cannot read cgroup file {cg_path}: {error}") from None
    lines = text.splitlines()
    if len(lines) != 1:
        raise IdentityRefused(
            "not_attested",
            f"expected single cgroup v2 line at {cg_path}, got {len(lines)} lines: {lines!r}",
        )
    match = _SYSTEM_UNIT_RE.match(lines[0])
    if match is None:
        raise IdentityRefused(
            "not_attested",
            f"cgroup line at {cg_path} is not a system service unit: {lines[0]!r}",
        )
    bare_unit = match.group(1)

    env = os.environ if environ is None else environ
    found = _non_empty_session_vars(env)
    if found:
        names = ", ".join(name for name, _ in found)
        raise IdentityRefused(
            "not_attested",
            f"session identity present beside system unit {bare_unit}.service: {names}",
        )

    actors = load_non_session_actors(config_path=config_path)
    unit_name = f"{bare_unit}.service"
    row = actors.get(unit_name)
    if row is None:
        raise IdentityRefused("not_attested", f"system unit {unit_name!r} is not listed in non_session_actors")
    return (row["kind"], bare_unit)


def _read_pidfd_pid(pidfd: int) -> int:
    fdinfo_path = _PROC_ROOT / "self" / "fdinfo" / str(pidfd)
    try:
        text = fdinfo_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise IdentityRefused("not_attested", f"cannot read peer pidfd fdinfo {fdinfo_path}: {error}") from None
    for line in text.splitlines():
        if line.startswith("Pid:"):
            raw = line[len("Pid:") :].strip()
            try:
                pid = int(raw)
            except ValueError:
                raise IdentityRefused("not_attested", f"invalid Pid line in {fdinfo_path}: {line!r}") from None
            if pid <= 0:
                raise IdentityRefused("not_attested", f"peer process for pidfd {pidfd} is no longer live (Pid: {pid})")
            return pid
    raise IdentityRefused("not_attested", f"missing Pid line in {fdinfo_path}")


def _parse_proc_environ(raw: bytes) -> dict[str, str]:
    env: dict[str, str] = {}
    for entry in raw.split(b"\x00"):
        if not entry or b"=" not in entry:
            continue
        key_b, val_b = entry.split(b"=", 1)
        env[key_b.decode("utf-8", errors="replace")] = val_b.decode("utf-8", errors="replace")
    return env


# @beacon[
#   id=engine.identity@attested_peer_unit,
#   slice_labels=opc-data-map,opc-program-core,
#   kind=ast,
#   comment=Unix-socket peer attestation exclusively via kernel SO_PEERPIDFD literal option 77 (zero fallback): pins peer pid via /proc/self/fdinfo/<pidfd>, requires PID 1's cgroup namespace (the kernel's initial one, or the root boot pin /run/oc-cgroup-ns-pin/init-cgroup-ns), single-line system unit _SYSTEM_UNIT_RE, zero non-empty session env vars (P1 invariant), re-verifies pidfd Pid: before close, and checks listed non_session_actors and optional required_act (not_attested | act_not_listed).,
# ]
def attested_peer_unit(
    sock: Any,
    *,
    required_act: str | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> tuple[str, str]:
    """Attest a Unix-socket peer's systemd system unit exclusively via kernel SO_PEERPIDFD (option 77)."""
    try:
        pidfd = sock.getsockopt(socket.SOL_SOCKET, _SO_PEERPIDFD)
    except (OSError, AttributeError, TypeError, ValueError) as error:
        raise IdentityRefused("not_attested", f"SO_PEERPIDFD(77) peer attestation unavailable: {error}") from None

    if isinstance(pidfd, bool) or not isinstance(pidfd, int) or pidfd < 0:
        raise IdentityRefused("not_attested", f"invalid SO_PEERPIDFD(77) descriptor: {pidfd!r}")

    try:
        pid = _read_pidfd_pid(pidfd)

        ns_path = _PROC_ROOT / str(pid) / "ns" / "cgroup"
        try:
            ns_target = os.readlink(ns_path)
        except OSError as error:
            raise IdentityRefused("not_attested", f"cannot read peer cgroup namespace {ns_path}: {error}") from None
        require_system_cgroup_ns(ns_target, f"peer {ns_path}")

        cg_path = _PROC_ROOT / str(pid) / "cgroup"
        try:
            cg_text = cg_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise IdentityRefused("not_attested", f"cannot read peer cgroup file {cg_path}: {error}") from None
        cg_lines = cg_text.splitlines()
        if len(cg_lines) != 1:
            raise IdentityRefused(
                "not_attested",
                f"expected single cgroup v2 line at {cg_path}, got {len(cg_lines)} lines: {cg_lines!r}",
            )
        match = _SYSTEM_UNIT_RE.match(cg_lines[0])
        if match is None:
            raise IdentityRefused(
                "not_attested",
                f"peer cgroup line at {cg_path} is not a system service unit: {cg_lines[0]!r}",
            )
        bare_unit = match.group(1)

        env_path = _PROC_ROOT / str(pid) / "environ"
        try:
            raw_env = env_path.read_bytes()
        except OSError as error:
            raise IdentityRefused("not_attested", f"cannot read peer environ {env_path}: {error}") from None
        peer_env = _parse_proc_environ(raw_env)
        found = _non_empty_session_vars(peer_env)
        if found:
            names = ", ".join(name for name, _ in found)
            raise IdentityRefused(
                "not_attested",
                f"session identity present in peer {bare_unit}.service: {names}",
            )

        # Re-confirm pinned pidfd still holds the exact same live pid (closes pid reuse).
        pid_after = _read_pidfd_pid(pidfd)
        if pid_after != pid:
            raise IdentityRefused(
                "not_attested",
                f"peer pidfd {pidfd} changed live pid from {pid} to {pid_after}",
            )
    finally:
        try:
            os.close(pidfd)
        except OSError:
            pass

    actors = load_non_session_actors(config_path=config_path)
    unit_name = f"{bare_unit}.service"
    row = actors.get(unit_name)
    if row is None:
        raise IdentityRefused("not_attested", f"peer system unit {unit_name!r} is not listed in non_session_actors")
    if required_act is not None and required_act not in row["acts"]:
        raise IdentityRefused(
            "act_not_listed",
            f"{row['kind']}:{bare_unit} does not list act {required_act!r} in config/field_ownership.toml",
        )
    return (row["kind"], bare_unit)


# @beacon[
#   id=engine.identity@load_extension_fillers,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Single zero-parameter runtime reader of config/field_ownership.toml extension_fillers and message_key_families via DEFAULT_OWNERSHIP_CONFIG: validates interfaces in {X1-X10, X12-X22} (X11 core), store_modules in {alloc, desk, purge, supervision, operations}, and unique key prefixes, imports declared module:factory callables into immutable CoreExtensions and BoundFillerContext instances, and raises FillerLoadError on malformed config or broken fillers.,
# ]
def load_extension_fillers() -> "CoreExtensions":
    """Read DEFAULT_OWNERSHIP_CONFIG fresh and build the ONE bound CoreExtensions registry."""
    from .state import (
        BoundFillerContext,
        CoreExtensions,
        FillerLoadError,
        VALID_EXTENSION_INTERFACES,
        VALID_FILLER_STORE_MODULES,
    )

    path = Path(os.fspath(DEFAULT_OWNERSHIP_CONFIG))
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, ValueError) as error:
        raise FillerLoadError(f"cannot load extension fillers from {path}: {error}", piece=None) from None

    if not isinstance(data, dict):
        raise FillerLoadError(f"{path}: top-level TOML document must be a table", piece=None)
    if "extension_fillers" not in data or not isinstance(data["extension_fillers"], list):
        raise FillerLoadError(f"{path}: extension_fillers must be present as a list", piece=None)
    if "message_key_families" not in data or not isinstance(data["message_key_families"], list):
        raise FillerLoadError(f"{path}: message_key_families must be present as a list", piece=None)

    raw_fillers = data["extension_fillers"]
    raw_families = data["message_key_families"]

    parsed_fillers: list[tuple[str, str, list[str], tuple[str, ...]]] = []
    seen_pieces: set[str] = set()
    for idx, row in enumerate(raw_fillers):
        if not isinstance(row, dict):
            raise FillerLoadError(f"{path}: extension_fillers[{idx}] must be a table", piece=None)
        piece = row.get("piece")
        if not isinstance(piece, str) or not piece.strip() or piece != piece.strip():
            raise FillerLoadError(
                f"{path}: extension_fillers[{idx}].piece must be a non-empty string",
                piece=None,
            )
        if piece in seen_pieces:
            raise FillerLoadError(
                f"{path}: duplicate extension_fillers piece {piece!r}",
                piece=piece,
            )
        seen_pieces.add(piece)

        factory_spec = row.get("factory")
        if (
            not isinstance(factory_spec, str)
            or not factory_spec.strip()
            or factory_spec != factory_spec.strip()
            or ":" not in factory_spec
        ):
            raise FillerLoadError(
                f"{path}: extension_fillers[{idx}].factory for {piece!r} must be 'module.path:callable'",
                piece=piece,
            )
        mod_name, attr_name = factory_spec.split(":", 1)
        if not mod_name or not attr_name or ":" in attr_name:
            raise FillerLoadError(
                f"{path}: invalid factory specifier {factory_spec!r} for {piece!r}",
                piece=piece,
            )

        interfaces = row.get("interfaces")
        if (
            not isinstance(interfaces, list)
            or not interfaces
            or not all(isinstance(iface, str) and iface in VALID_EXTENSION_INTERFACES for iface in interfaces)
        ):
            raise FillerLoadError(
                f"{path}: extension_fillers[{idx}].interfaces for {piece!r} must be a non-empty list of valid interfaces",
                piece=piece,
            )
        if len(set(interfaces)) != len(interfaces):
            raise FillerLoadError(
                f"{path}: duplicate interface in extension_fillers[{idx}].interfaces for {piece!r}",
                piece=piece,
            )

        raw_store_modules = row.get("store_modules", [])
        if (
            not isinstance(raw_store_modules, list)
            or not all(isinstance(mod, str) and mod in VALID_FILLER_STORE_MODULES for mod in raw_store_modules)
        ):
            raise FillerLoadError(
                f"{path}: extension_fillers[{idx}].store_modules for {piece!r} must be a subset of {sorted(VALID_FILLER_STORE_MODULES)}",
                piece=piece,
            )

        parsed_fillers.append((piece, factory_spec, list(interfaces), tuple(dict.fromkeys(raw_store_modules))))

    prefixes_by_piece: dict[str, list[str]] = {piece: [] for piece in seen_pieces}
    prefix_owner: dict[str, str] = {}
    seen_family_pieces: set[str] = set()
    for idx, row in enumerate(raw_families):
        if not isinstance(row, dict):
            raise FillerLoadError(f"{path}: message_key_families[{idx}] must be a table", piece=None)
        piece = row.get("piece")
        if not isinstance(piece, str) or not piece.strip() or piece != piece.strip():
            raise FillerLoadError(
                f"{path}: message_key_families[{idx}].piece must be a non-empty string",
                piece=None,
            )
        if piece not in seen_pieces:
            raise FillerLoadError(
                f"{path}: message_key_families[{idx}].piece {piece!r} is not declared in extension_fillers",
                piece=None,
            )
        if piece in seen_family_pieces:
            raise FillerLoadError(
                f"{path}: duplicate message_key_families entry for piece {piece!r}",
                piece=piece,
            )
        seen_family_pieces.add(piece)

        prefixes = row.get("prefixes")
        if (
            not isinstance(prefixes, list)
            or not prefixes
            or not all(isinstance(p, str) and bool(p.strip()) and p == p.strip() for p in prefixes)
        ):
            raise FillerLoadError(
                f"{path}: message_key_families[{idx}].prefixes for {piece!r} must be a non-empty list of non-empty strings",
                piece=piece,
            )
        for prefix in prefixes:
            existing_owner = prefix_owner.get(prefix)
            if existing_owner is not None and existing_owner != piece:
                raise FillerLoadError(
                    f"{path}: message key prefix {prefix!r} owned by both {existing_owner!r} and {piece!r}",
                    piece=None,
                )
            prefix_owner[prefix] = piece
            if prefix not in prefixes_by_piece[piece]:
                prefixes_by_piece[piece].append(prefix)

    contexts: dict[str, BoundFillerContext] = {
        piece: BoundFillerContext(piece, prefixes_by_piece[piece])
        for piece in seen_pieces
    }
    hooks_by_iface: dict[str, list[tuple[str, Any]]] = {}
    store_modules_by_pair: dict[tuple[str, str], tuple[str, ...]] = {}

    for piece, factory_spec, declared_ifaces, row_store_modules in parsed_fillers:
        mod_name, attr_name = factory_spec.split(":", 1)
        try:
            module = importlib.import_module(mod_name)
            factory_fn = getattr(module, attr_name)
        except Exception as error:
            raise FillerLoadError(
                f"failed to import factory {factory_spec!r} for piece {piece!r}: {error}",
                piece=piece,
            ) from None
        if not callable(factory_fn):
            raise FillerLoadError(
                f"factory {factory_spec!r} for piece {piece!r} is not callable",
                piece=piece,
            )
        try:
            result = factory_fn(contexts[piece])
        except FillerLoadError:
            raise
        except Exception as error:
            raise FillerLoadError(
                f"factory {factory_spec!r} for piece {piece!r} raised {type(error).__name__}: {error}",
                piece=piece,
            ) from None
        if not isinstance(result, MappingABC):
            raise FillerLoadError(
                f"factory {factory_spec!r} for piece {piece!r} must return a mapping of interface hooks",
                piece=piece,
            )
        declared_set = set(declared_ifaces)
        extra_keys = sorted(str(k) for k in result.keys() if k not in declared_set)
        if extra_keys:
            raise FillerLoadError(
                f"factory {factory_spec!r} for piece {piece!r} returned undeclared interfaces: {extra_keys}",
                piece=piece,
            )
        for iface in declared_ifaces:
            if iface not in result or not callable(result[iface]):
                raise FillerLoadError(
                    f"factory {factory_spec!r} for piece {piece!r} missing callable hook for {iface}",
                    piece=piece,
                )
            hooks_by_iface.setdefault(iface, []).append((piece, result[iface]))
            store_modules_by_pair[(piece, iface)] = row_store_modules

    return CoreExtensions(
        hooks=hooks_by_iface,
        store_modules=store_modules_by_pair,
        contexts=contexts,
        pieces=seen_pieces,
    )
