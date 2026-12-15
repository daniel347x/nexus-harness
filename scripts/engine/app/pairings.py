"""Single-owner Cloudflare-authenticated device pairing transitions and door validators (F4 §3.14.1–§3.14.2)."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import hmac
import math
import secrets
import sqlite3
import time
from typing import Any

from .. import identity
from ..identity import IdentityRefused
from ..state import StateRefused
from ..store import Store


def is_cloudflare_door(door: Any) -> bool:
    """Return True iff `door` is a verified Dan door 1 (`cloudflare_access:<non-empty>`)."""
    return (
        isinstance(door, str)
        and door.startswith("cloudflare_access:")
        and len(door) > 18
        and door[18:].strip() == door[18:]
        and bool(door[18:])
    )


def is_paired_door(door: Any) -> bool:
    """Return True iff `door` is a verified Dan door 2 (`paired:<non-empty>`)."""
    return (
        isinstance(door, str)
        and door.startswith("paired:")
        and len(door) > 7
        and door[7:].strip() == door[7:]
        and bool(door[7:])
    )


def is_dan_door(door: Any) -> bool:
    """Return True iff `door` is Dan door 1 (`cloudflare_access:*`) or Dan door 2 (`paired:*`)."""
    return is_cloudflare_door(door) or is_paired_door(door)


def is_any_door(door: Any) -> bool:
    """Return True iff `door` is one of the three declared App doors (`loopback` or Dan door 1/2)."""
    return door == "loopback" or is_dan_door(door)


def sha256_hex(secret: str) -> str:
    """Return the lowercase 64-hex SHA-256 digest of a UTF-8 secret string."""
    if not isinstance(secret, str):
        raise StateRefused("invalid_argument", "secret must be a string")
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def verify_credential_secret(credential_sha256: str, raw_secret: str) -> bool:
    """Constant-time verification of a raw device credential secret against its stored SHA-256 hex digest."""
    if not isinstance(credential_sha256, str) or not isinstance(raw_secret, str):
        return False
    return hmac.compare_digest(credential_sha256, sha256_hex(raw_secret))


def _normalize_code(code: Any) -> str:
    if not isinstance(code, str) or not code.strip():
        raise StateRefused("invalid_argument", "code must be a non-empty string")
    return code.strip().upper()


def _validate_now(now: float | None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
        raise StateRefused("invalid_argument", f"now must be a finite numeric epoch, got {now!r}")
    return float(now)


def _attested_app_pairing(env: Mapping[str, Any] | None) -> str:
    try:
        kind, bare_unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as err:
        raise StateRefused(err.code, err.message) from None
    if kind != "app":
        raise StateRefused(
            "no_authority",
            f"only an attested app unit may perform 'pairing', got {kind}:{bare_unit}",
        )
    row = actors.get(f"{bare_unit}.service")
    if row is None or "pairing" not in row["acts"]:
        raise StateRefused(
            "act_not_listed",
            f"app:{bare_unit} does not list act 'pairing' in config/field_ownership.toml",
        )
    return f"app:{bare_unit}"


# @beacon[
#   id=engine.app.pairings@request_pairing,
#   slice_labels=opc-data-map,opc-pane,
#   kind=ast,
#   comment=Attested App pairing step 1 inside Store.write('app'): validates non-empty device_label and any declared door, inserts state='requested' storing only code_sha256 (retrying solely on app_pairings_code_sha256 unique collision), and returns id plus one-time code with zero hash leakage.,
# ]
def request_pairing(
    store: Store,
    *,
    device_label: str,
    door: str,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Create a pending device pairing request and return its one-time code once."""
    _attested_app_pairing(env)
    if not isinstance(device_label, str) or not device_label.strip():
        raise StateRefused("invalid_argument", "device_label must be a non-empty string")
    label = device_label.strip()
    if not is_any_door(door):
        raise StateRefused("invalid_door", f"invalid pairing request door: {door!r}")
    ts = _validate_now(now)

    with store.write("app") as tx:
        # Sole locked SQLite unique-collision retry loop (§3.14.2:71).
        while True:
            pairing_id = f"pair-{secrets.token_hex(12)}"
            code = f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
            code_hash = sha256_hex(code)
            try:
                tx.execute(
                    """INSERT INTO app_pairings (
                        id, device_label, state, code_sha256,
                        credential_id, credential_sha256,
                        requested_at, requested_door,
                        approved_at, approved_by, issued_at, revoked_at, revoked_by
                    ) VALUES (
                        ?, ?, 'requested', ?,
                        NULL, NULL,
                        ?, ?,
                        NULL, NULL, NULL, NULL, NULL
                    )""",
                    (pairing_id, label, code_hash, ts, door),
                )
                break
            except sqlite3.IntegrityError as exc:
                if "code_sha256" in str(exc):
                    continue
                raise

    return {
        "id": pairing_id,
        "code": code,
        "device_label": label,
        "state": "requested",
        "requested_at": ts,
        "requested_door": door,
    }


# @beacon[
#   id=engine.app.pairings@approve_pairing,
#   slice_labels=opc-data-map,opc-pane,
#   kind=ast,
#   comment=Attested App pairing step 2 inside Store.write('app'): requires Cloudflare Access door 1 exclusively (refusing cloudflare_access_required on door 2/loopback), looks up code_sha256 via app_pairings_code_sha256 with constant-time compare, CAS-transitions requested -> approved, and returns metadata with zero hashes.,
# ]
def approve_pairing(
    store: Store,
    *,
    code: str,
    door: str,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Approve a pending pairing strictly through Cloudflare Access door 1 by typed code."""
    _attested_app_pairing(env)
    if not is_cloudflare_door(door):
        raise StateRefused(
            "cloudflare_access_required",
            f"approve_pairing requires Cloudflare Access door 1, got {door!r}",
        )
    norm_code = _normalize_code(code)
    code_hash = sha256_hex(norm_code)
    ts = _validate_now(now)

    with store.write("app") as tx:
        row = tx.execute(
            """SELECT id, device_label, state, code_sha256, requested_at, requested_door
               FROM app_pairings INDEXED BY app_pairings_code_sha256
               WHERE code_sha256 = ?""",
            (code_hash,),
        ).fetchone()
        if row is None or not hmac.compare_digest(row["code_sha256"], code_hash):
            raise StateRefused("pairing_code_unknown", "pairing code is unknown")
        if row["state"] != "requested":
            raise StateRefused(
                "pairing_not_pending",
                f"pairing {row['id']} is in state {row['state']!r}, not 'requested'",
            )
        cur = tx.execute(
            """UPDATE app_pairings
               SET state = 'approved', approved_at = ?, approved_by = ?
               WHERE id = ? AND state = 'requested'""",
            (ts, door, row["id"]),
        )
        if cur.rowcount != 1:
            raise StateRefused("pairing_not_pending", f"pairing {row['id']} is no longer pending")

    return {
        "id": row["id"],
        "device_label": row["device_label"],
        "state": "approved",
        "requested_at": row["requested_at"],
        "requested_door": row["requested_door"],
        "approved_at": ts,
        "approved_by": door,
    }


# @beacon[
#   id=engine.app.pairings@finish_pairing,
#   slice_labels=opc-data-map,opc-pane,
#   kind=ast,
#   comment=Attested App pairing step 3 inside Store.write('app'): validates code_sha256 and optional pairing_id constant-time, enforces exact state refusals (pairing_request_mismatch, pairing_already_issued, pairing_revoked, pairing_not_approved), mints credential_id and 256-bit raw credential stored as SHA-256 only, and returns cookie_value once.,
# ]
def finish_pairing(
    store: Store,
    *,
    code: str,
    pairing_id: str | None = None,
    door: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Complete an approved pairing once, minting and returning its raw credential secret."""
    _attested_app_pairing(env)
    if door is not None and not is_any_door(door):
        raise StateRefused("invalid_door", f"invalid pairing finish door: {door!r}")
    if pairing_id is not None and (not isinstance(pairing_id, str) or not pairing_id.strip()):
        raise StateRefused("invalid_argument", "pairing_id must be a non-empty string when provided")
    norm_code = _normalize_code(code)
    code_hash = sha256_hex(norm_code)
    ts = _validate_now(now)

    with store.write("app") as tx:
        row = tx.execute(
            """SELECT id, device_label, state, code_sha256, approved_by
               FROM app_pairings INDEXED BY app_pairings_code_sha256
               WHERE code_sha256 = ?""",
            (code_hash,),
        ).fetchone()
        if (
            row is None
            or not hmac.compare_digest(row["code_sha256"], code_hash)
            or (pairing_id is not None and not hmac.compare_digest(row["id"], pairing_id))
        ):
            raise StateRefused("pairing_request_mismatch", "pairing code or request id does not match")
        state = row["state"]
        if state == "issued":
            raise StateRefused("pairing_already_issued", f"pairing {row['id']} has already been issued")
        if state == "revoked":
            raise StateRefused("pairing_revoked", f"pairing {row['id']} has been revoked")
        if state == "requested":
            raise StateRefused("pairing_not_approved", f"pairing {row['id']} has not been approved")

        credential_id = f"cred-{secrets.token_hex(12)}"
        credential = secrets.token_hex(32)
        credential_hash = sha256_hex(credential)
        cur = tx.execute(
            """UPDATE app_pairings
               SET state = 'issued', credential_id = ?, credential_sha256 = ?, issued_at = ?
               WHERE id = ? AND state = 'approved'""",
            (credential_id, credential_hash, ts, row["id"]),
        )
        if cur.rowcount != 1:
            raise StateRefused("pairing_already_issued", f"pairing {row['id']} is no longer approved")

    return {
        "id": row["id"],
        "device_label": row["device_label"],
        "state": "issued",
        "credential_id": credential_id,
        "credential": credential,
        "cookie_value": f"{credential_id}.{credential}",
        "issued_at": ts,
        "approved_by": row["approved_by"],
    }


# @beacon[
#   id=engine.app.pairings@revoke_pairing,
#   slice_labels=opc-data-map,opc-pane,
#   kind=ast,
#   comment=Attested App pairing step 4 inside Store.write('app'): requires Dan door 1 or 2 (dan_door_required), looks up pairing_id by PK (not_found), returns changed=False idempotently when already revoked, else CAS-transitions requested|approved|issued -> revoked recording revoked_at and revoked_by.,
# ]
def revoke_pairing(
    store: Store,
    *,
    pairing_id: str,
    door: str,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Revoke a device pairing idempotently through Dan door 1 or 2."""
    _attested_app_pairing(env)
    if not is_dan_door(door):
        raise StateRefused(
            "dan_door_required",
            f"revoke_pairing requires Dan door 1 or 2, got {door!r}",
        )
    if not isinstance(pairing_id, str) or not pairing_id.strip():
        raise StateRefused("invalid_argument", "pairing_id must be a non-empty string")
    ts = _validate_now(now)

    with store.write("app") as tx:
        row = tx.execute(
            "SELECT id, device_label, state, revoked_at, revoked_by FROM app_pairings WHERE id = ?",
            (pairing_id,),
        ).fetchone()
        if row is None:
            raise StateRefused("not_found", f"pairing {pairing_id!r} not found")
        if row["state"] == "revoked":
            return {
                "id": row["id"],
                "device_label": row["device_label"],
                "state": "revoked",
                "changed": False,
                "revoked_at": row["revoked_at"],
                "revoked_by": row["revoked_by"],
            }
        cur = tx.execute(
            """UPDATE app_pairings
               SET state = 'revoked', revoked_at = ?, revoked_by = ?
               WHERE id = ? AND state IN ('requested', 'approved', 'issued')""",
            (ts, door, pairing_id),
        )
        if cur.rowcount != 1:
            latest = tx.execute(
                "SELECT id, device_label, state, revoked_at, revoked_by FROM app_pairings WHERE id = ?",
                (pairing_id,),
            ).fetchone()
            return {
                "id": latest["id"],
                "device_label": latest["device_label"],
                "state": latest["state"],
                "changed": False,
                "revoked_at": latest["revoked_at"],
                "revoked_by": latest["revoked_by"],
            }

    return {
        "id": row["id"],
        "device_label": row["device_label"],
        "state": "revoked",
        "changed": True,
        "revoked_at": ts,
        "revoked_by": door,
    }
