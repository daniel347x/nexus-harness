"""oc_client.py — the one client of the OpenCode server API, shared by every oc_* script.

The server is OpenCode's background service (`opencode service`, origin read at the act from
`config/transport_routes.json` `opencode_base`; an explicit `base_url=` parameter is accepted only for throwaway probe
servers). Every route is under /api, replies are wrapped in {"data": …}, lists are paged with {"cursor": {"next": …}},
and errors are {"_tag", "message"}. The service always has a password: Basic auth, user `opencode`. It is read at the
act from the service config, ~/.config/opencode/service.json in WSL (read directly on Linux, through `wsl.exe` on
Windows); an explicit `password=` parameter is accepted only for throwaway probe servers.

A session's history is one flat list of messages typed by `type`: user · assistant · synthetic · system · shell ·
skill · compaction · agent-switched · model-switched · location-switched · idle. An assistant message holds
`content` items (text · reasoning · tool), `agent`, `model {id, providerID, variant}`, `cost`, `tokens {input, output,
reasoning, cache {read, write}}`, `finish`, `error`. The msg_* helpers read them, so no script parses raw shapes.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection
from typing import Any

SERVICE_CONFIG = "~/.config/opencode/service.json"
PAGE = 200


def _base_url(*, base_url: str | None = None) -> str:
    if base_url is not None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("explicit OpenCode base_url must be a non-empty string")
        return base_url.rstrip("/")
    import transport_routes

    return transport_routes.opencode_base()


class OpenCodeError(RuntimeError):
    def __init__(self, status: int, tag: str, message: str):
        super().__init__(f"HTTP {status} {tag}: {message}")
        self.status, self.tag, self.message = status, tag, message


class ProbeGuardError(RuntimeError):
    """Fail-closed guard refusal for unrowed throwaway-probe wait/teardown helpers."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}" if message else code)


def _extract_service_password(data: Any) -> str:
    if not isinstance(data, dict) or not isinstance(data.get("password"), str) or not data["password"]:
        raise ValueError(f"{SERVICE_CONFIG}: missing or invalid non-empty 'password'")
    return data["password"]


def _password(*, password: str | None = None) -> str:
    if password is not None:
        if not isinstance(password, str) or not password:
            raise ValueError("explicit OpenCode password must be a non-empty string")
        return password
    if os.name != "nt":
        with open(os.path.expanduser(SERVICE_CONFIG), encoding="utf-8") as f:
            return _extract_service_password(json.load(f))
    out = subprocess.run(["wsl.exe", "-e", "sh", "-c", 'cat "$HOME/.config/opencode/service.json"'],
                         capture_output=True)
    if out.returncode != 0:
        raise RuntimeError("cannot read the OpenCode service password from WSL ~/.config/opencode/service.json: "
                           + out.stderr.decode("utf-8", "replace").strip()[:300])
    return _extract_service_password(json.loads(out.stdout.decode("utf-8")))


def auth_header(*, password: str | None = None) -> str:
    return "Basic " + base64.b64encode(f"opencode:{_password(password=password)}".encode()).decode()


def _unwrap(parsed: Any) -> Any:
    return parsed["data"] if isinstance(parsed, dict) and "data" in parsed else parsed


# @beacon[
#   id=oc-client@oc_raw,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Shared authenticated OpenCode HTTP boundary reading origin at the act from transport_routes.opencode_base() (or explicit throwaway-probe base_url=); imposes no client timeout by default (passing timeout to urlopen only when explicitly supplied), returning HTTP errors while transport failures raise.,
# ]
def oc_raw(method: str, path: str, body: Any = None, timeout: float | None = None,
           *, password: str | None = None, base_url: str | None = None) -> tuple[int, Any]:
    """(status, parsed JSON — still wrapped — or text). Never raises on HTTP errors."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json", "Authorization": auth_header(password=password)}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(_base_url(base_url=base_url) + path, data=data, method=method, headers=headers)
    open_kwargs: dict[str, Any] = {}
    if timeout is not None:
        open_kwargs["timeout"] = timeout
    try:
        with urllib.request.urlopen(req, **open_kwargs) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    if not raw:
        return status, None
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, raw.decode("utf-8", "replace")


def oc_request(method: str, path: str, body: Any = None, timeout: float | None = None,
               *, password: str | None = None, base_url: str | None = None) -> tuple[int, Any]:
    """(status, unwrapped data, or the server's error object/text). Never raises on HTTP errors."""
    kwargs: dict[str, Any] = {"password": password}
    if base_url is not None:
        kwargs["base_url"] = base_url
    status, parsed = oc_raw(method, path, body, timeout, **kwargs)
    return status, (_unwrap(parsed) if status < 400 else parsed)


def oc_call(method: str, path: str, body: Any = None, timeout: float | None = None,
            *, password: str | None = None, base_url: str | None = None) -> Any:
    """The unwrapped data; raises OpenCodeError on an HTTP error."""
    kwargs: dict[str, Any] = {"password": password}
    if base_url is not None:
        kwargs["base_url"] = base_url
    status, parsed = oc_raw(method, path, body, timeout, **kwargs)
    if status >= 400:
        tag = parsed.get("_tag", "") if isinstance(parsed, dict) else ""
        msg = parsed.get("message", "") if isinstance(parsed, dict) else str(parsed or "")
        raise OpenCodeError(status, tag, msg[:500])
    return _unwrap(parsed)


def oc_get(path: str, timeout: float | None = None, *, password: str | None = None, base_url: str | None = None) -> Any:
    kwargs: dict[str, Any] = {"password": password}
    if base_url is not None:
        kwargs["base_url"] = base_url
    return oc_call("GET", path, None, timeout, **kwargs)


def _query(params: dict[str, Any] | None) -> str:
    items = {k: v for k, v in (params or {}).items() if v is not None}
    return ("?" + urllib.parse.urlencode(items)) if items else ""


# @beacon[
#   id=oc-client@oc_list,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Page native session or message lists through cursor.next with filters only on the first request; imposes no default client timeout and accumulates every item unless a caller supplies max_items, timeout, or a monotonic deadline.,
# ]
def oc_list(path: str, params: dict[str, Any] | None = None, timeout: float | None = None, max_items: int | None = None,
            deadline: float | None = None, *, password: str | None = None, base_url: str | None = None) -> list:
    """Every item of a paged list (following cursor.next), or the first max_items. A cursor already encodes the
    order and the filters, so a follow-up page sends only the cursor and the page size.
    Optional monotonic deadline bounds paging; each request gets at most the remaining time."""
    items: list = []
    first = dict(params or {})
    first.setdefault("limit", PAGE)
    query = _query(first)
    raw_kwargs: dict[str, Any] = {"password": password}
    if base_url is not None:
        raw_kwargs["base_url"] = base_url
    while True:
        if deadline is None:
            remaining = timeout
        else:
            until_deadline = deadline - time.monotonic()
            remaining = until_deadline if timeout is None else min(timeout, until_deadline)
        if remaining is not None and remaining <= 0:
            raise TimeoutError("OpenCode list deadline exceeded")
        status, parsed = oc_raw("GET", path + query, None, remaining, **raw_kwargs)
        if status >= 400:
            tag = parsed.get("_tag", "") if isinstance(parsed, dict) else ""
            raise OpenCodeError(status, tag, (parsed.get("message", "") if isinstance(parsed, dict) else str(parsed))[:500])
        page = (parsed or {}).get("data") or []
        items.extend(page)
        if max_items is not None and len(items) >= max_items:
            return items[:max_items]
        cursor = ((parsed or {}).get("cursor") or {}).get("next")
        if not cursor or len(page) < int(first["limit"]):
            return items
        query = _query({"cursor": cursor, "limit": first["limit"]})


# ----------------------------------------------------------------------------- sessions


def oc_info() -> dict:
    return oc_get("/api/info")


def oc_sessions(**filters: Any) -> list[dict]:
    """Sessions across every project, newest updated first (filters: parentID, directory, project, search)."""
    return oc_list("/api/session", filters)


# @beacon[
#   id=oc-client@oc_session,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Shared native OpenCode GET /api/session/<sid> reader with URL-quoted exact session ID, zero default client timeout, and fail-closed dict validation (raising OpenCodeError 502 read-failure on non-object payloads).,
# ]
def oc_session(sid: str, *, timeout: float | None = None) -> dict:
    """One native session record by exact ID; an optional timeout shares the caller's budget."""
    quoted = urllib.parse.quote(sid, safe="")
    raw = oc_get(f"/api/session/{quoted}", timeout=timeout)
    if not isinstance(raw, dict):
        raise OpenCodeError(502, "read-failure", "OpenCode /api/session returned non-object payload")
    return raw


def oc_import_session(info: dict, messages: list[dict], directory: str) -> tuple[int, Any]:
    """Native import, retaining ids; return HTTP errors intact (409 means verify the winner)."""
    return oc_request('POST', '/api/experimental/session/import', {
        'info': info, 'messages': messages, 'location': {'directory': directory}})


def oc_children(parent_sid: str, *, password: str | None = None, base_url: str | None = None) -> list[dict]:
    """Direct children (workers) of a session, newest updated first."""
    kwargs: dict[str, Any] = {"password": password}
    if base_url is not None:
        kwargs["base_url"] = base_url
    kids = oc_list("/api/session", {"parentID": parent_sid}, **kwargs)
    return sorted(kids, key=lambda s: (s.get("time") or {}).get("updated", 0), reverse=True)


# @beacon[
#   id=oc-client@oc_status,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Read GET /api/session/active active-roster map pinned by UP-04 (oc_upgrade_checks.py), consumed by oc_lifecycle.run_pass Phase 1 and displays, raising OpenCodeError or transport errors visibly with zero swallows or non-object coercion.,
# ]
def oc_status() -> tuple[bool, dict[str, str]]:
    """(True, {session_id: "busy"}) — UP-04 active-roster read (oc_lifecycle Phase 1 & displays); raises visibly on HTTP, transport, or shape failure."""
    d = oc_get("/api/session/active")
    if not isinstance(d, dict):
        raise OpenCodeError(502, "read-failure", "OpenCode /api/session/active returned non-object payload")
    return True, {sid: "busy" for sid in d}


# @beacon[
#   id=oc_client@oc_loaded_locations,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Read GET /api/debug/location (pinned by UP-18) and return validated cached Location directory strings without booting any Location; shared by oc_running_shells and opencode_server.reload_active_locations.,
# ]
def oc_loaded_locations(*, get=None) -> list[str]:
    """Cached Location directories currently loaded in OpenCode (GET /api/debug/location, zero boots)."""
    loaded = _unwrap((get or oc_get)("/api/debug/location"))
    if not isinstance(loaded, list) or any(
        not isinstance(ref, dict) or not isinstance(ref.get("directory"), str) or not ref["directory"]
        for ref in loaded
    ):
        raise ValueError("unexpected loaded-location list")
    return [ref["directory"] for ref in loaded]


# @beacon[
#   id=oc_client@oc_evict_location,
#   slice_labels=opc-opencode-sessions,opc-runtime-code,
#   kind=ast,
#   comment=Evict one cached OpenCode Location by exact directory key via DELETE /api/debug/location?location[directory]=... (pinned by UP-18); raises OpenCodeError/OSError visibly with zero retries or swallows.,
# ]
def oc_evict_location(directory: str, *, call=None) -> None:
    """Dispose one cached Location in OpenCode by exact directory string (DELETE /api/debug/location)."""
    if not isinstance(directory, str) or not directory:
        raise ValueError("directory must be a non-empty string")
    (call or oc_call)("DELETE", "/api/debug/location" + _query({"location[directory]": directory}))


# @beacon[
#   id=oc_client@oc_running_shells,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Read loaded directories via shared oc_loaded_locations (GET /api/debug/location) then GET /api/shell with no 5 s deadline loop and group running Shell.Info by metadata.sessionID for display only (never state); retains D529-1 and Design §6.5 limits.,
# ]
def oc_running_shells(*, directories=None, get=None) -> dict[str, list[dict]]:
    """Running shells grouped by Shell.Info.metadata.sessionID for displays only (decides no state).

    Reads GET /api/debug/location once, then GET /api/shell?location[directory]=… once per loaded
    directory (or its intersection with `directories`), with no deadline loop.
    Stated limits: (1) D529-1: GET /api/debug/location returns only cached booted locations, so this
    view is incomplete after an OpenCode restart for unbooted directories ('not on the list' is never
    'not running'); (2) Design §6.5: Shell.Info.metadata is an opaque caller tag — engine-written for
    OpenCode's own shell creators, while same-user direct POST /api/shell metadata spoofing is outside it.
    """
    get = get or oc_get

    def read(path):
        return _unwrap(get(path))

    locations = set(oc_loaded_locations(get=get))
    if directories is not None:
        locations.intersection_update(directories)
    owners: dict[str, list[dict]] = {}
    for directory in sorted(locations):
        shells = read("/api/shell" + _query({"location[directory]": directory}))
        if not isinstance(shells, list):
            raise ValueError("unexpected shell list")
        for shell in shells:
            if not isinstance(shell, dict) or shell.get("status") != "running":
                continue
            md = shell.get("metadata")
            sid = md.get("sessionID") if isinstance(md, dict) else None
            if isinstance(sid, str) and sid:
                owners.setdefault(sid, []).append(shell)
    return owners


# @beacon[
#   id=oc_client@oc_messages,
#   slice_labels=opc-addressing,opc-opencode-sessions,
#   kind=ast,
#   comment=Read one OpenCode session's full message history oldest-first via paged GET /api/session/<sid>/message with no default client timeout.,
# ]
def oc_messages(sid: str, type: str | None = None) -> list[dict]:
    """The whole history of one session, oldest first. The list index is a stable pin (append-only)."""
    return oc_list(f"/api/session/{sid}/message", {"order": "asc", "type": type})


# @beacon[
#   id=oc_client@oc_recent_messages,
#   slice_labels=opc-addressing,opc-opencode-sessions,
#   kind=ast,
#   comment=Read up to n newest messages of one OpenCode session newest-first via bounded GET /api/session/<sid>/message with no default client timeout and without paging full history.,
# ]
def oc_recent_messages(sid: str, n: int = 20, type: str | None = None) -> list[dict]:
    """The newest `n` messages of one session (optionally one type), newest first, without paging the whole history."""
    return oc_list(f"/api/session/{sid}/message", {"order": "desc", "type": type, "limit": n}, max_items=n)


# @beacon[
#   id=oc-client@oc_inbox,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Single GET /api/session/<sid>/inbox read validating a list of dicts for exact native_id settlement with zero history paging.,
# ]
def oc_inbox(sid: str) -> list[dict]:
    """Prompts accepted and still pending in the session inbox, in delivery order (no history paging)."""
    raw = oc_get(f"/api/session/{sid}/inbox")
    if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
        raise OpenCodeError(502, "read-failure", "OpenCode session inbox has an unexpected shape")
    return raw


# @beacon[
#   id=oc-client@oc_create_session,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Create a persistent native OpenCode session with explicit model, location, and optional caller-chosen ses_ identity; writes no metadata stamp.,
# ]
def oc_create_session(*, title: str, agent: str | None = None, model: dict | None = None, parent: str | None = None,
                      directory: str | None = None, permissions: list | None = None,
                      id: str | None = None) -> tuple[int, Any]:
    """Create a session without any metadata stamp. Always pass `model`: a session's agent does NOT supply it.
    `id` is a caller-chosen native `ses_…` id for launch idempotency."""
    body: dict[str, Any] = {"title": title}
    if agent:
        body["agent"] = agent
    if model:
        body["model"] = model
    if parent:
        body["parentID"] = parent
    if directory:
        body["location"] = {"directory": directory}
    if permissions is not None:
        body["permissions"] = permissions
    if id:
        body["id"] = id
    return oc_request("POST", "/api/session", body)


# @beacon[
#   id=oc-client@oc_put_instruction_entry,
#   slice_labels=opc-opencode-sessions,opc-agents-prompts,
#   kind=ast,
#   comment=Install or replace one durable native instruction entry through PUT /api/experimental/session/<sid>/instructions/entries/<key>; returns raw status and body, with 204 as sole success and 404/413 or transport failures explicit. No fallback prompt channel.,
# ]
def oc_put_instruction_entry(
    sid: str, key: str, value: Any, *, timeout: float | None = None,
    base_url: str | None = None, password: str | None = None,
) -> tuple[int, Any]:
    """Put one native instruction entry; the caller must require HTTP 204 before sending input."""
    if not isinstance(sid, str) or not sid.strip():
        raise ValueError("sid must be a non-empty string")
    if not isinstance(key, str) or not key.strip() or "/" in key:
        raise ValueError("key must be a non-empty string without a slash")
    options: dict[str, Any] = {}
    if base_url is not None:
        options["base_url"] = base_url
    if password is not None:
        options["password"] = password
    return oc_request(
        "PUT",
        f"/api/experimental/session/{urllib.parse.quote(sid, safe='')}/instructions/entries/"
        f"{urllib.parse.quote(key, safe='')}",
        {"value": value}, timeout=timeout, **options,
    )


def oc_update_session(sid: str, *, title: str | None = None) -> tuple[int, Any]:
    body: dict[str, Any] = {}
    if title is not None:
        body["title"] = title
    return oc_request("PATCH", f"/api/session/{sid}", body)


# @beacon[
#   id=oc-client@oc_prompt,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Admit one asynchronous prompt with optional delivery ('steer'|'queue') and exact msg_ identity; never sends resume:false and writes no metadata stamp.,
# ]
def oc_prompt(sid: str, text: str, delivery: str | None = None, *, id: str | None = None) -> tuple[int, Any]:
    """Queue a prompt (always asynchronous); 200 → the inbox item {id: msg_…, payload, delivery}.
    delivery: "steer" (taken at the session's next step boundary) | "queue" (taken after the current turn ends).
    Never sends `resume: false` and never writes a `metadata` stamp. `id` is a caller-chosen native `msg_…` id."""
    body: dict[str, Any] = {"text": text}
    if delivery:
        body["delivery"] = delivery
    if id:
        body["id"] = id
    return oc_request("POST", f"/api/session/{sid}/prompt", body)


_ID_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def new_message_id(now_ms: float) -> str:
    """A native msg_ id in OpenCode's own ascending form (Identifier.create: 12 hex of ms·4096+counter, 14 base62), for
    oc_prompt's `id`: chosen and recorded before the send, so a resend after a lost reply is the same input, admitted
    once. Mint it from the current millisecond: OpenCode orders a session's messages by id."""
    import secrets
    value = (int(now_ms) * 0x1000 + 1) & ((1 << 48) - 1)
    return "msg_" + f"{value:012x}" + "".join(secrets.choice(_ID_CHARS) for _ in range(14))


def _require_unrowed_in_room(sid: str, *, room: Any = None) -> None:
    """Fail-closed locked 2b I-4 Room.session guard for throwaway probes (unrowed only)."""
    owned = None
    if room is None:
        try:
            from engine.room import Room
            owned = Room.open()
        except Exception as exc:  # noqa: BLE001
            raise ProbeGuardError("room_unreadable", f"cannot open Room: {exc}") from None
        active_room = owned
    else:
        active_room = room
    try:
        try:
            ans = active_room.session(sid)
        except Exception as exc:  # noqa: BLE001
            raise ProbeGuardError("room_unreadable", f"Room.session({sid!r}) failed: {exc}") from None
        if isinstance(ans, dict) and ans.get("ok") is False and ans.get("code") == "not_found":
            return
        if (isinstance(ans, dict) and ans.get("ok") is True and isinstance(ans.get("data"), dict)
                and ans.get("error") is None):
            raise ProbeGuardError("rowed_session_refused", f"session {sid} has a Room row")
        raise ProbeGuardError("room_unreadable", f"unexpected Room.session({sid!r}) answer")
    finally:
        if owned is not None:
            store = getattr(owned, "store", None)
            if store is not None and hasattr(store, "close"):
                store.close()


# @beacon[
#   id=oc-client@oc_wait,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Throwaway-probe blocking wait over POST /api/experimental/session/<sid>/wait after fail-closed Room.session unrowed check; raises OpenCodeError visibly on HTTP >= 400 or transport timeout with zero retry loop.,
# ]
def oc_wait(sid: str, timeout: int = 3600, *, room: Any = None, password: str | None = None,
            base_url: str | None = None) -> tuple[int, Any]:
    """Wait on one unrowed throwaway-probe session (single RPC); raises ProbeGuardError or OpenCodeError visibly."""
    _require_unrowed_in_room(sid, room=room)
    req_kwargs: dict[str, Any] = {"timeout": timeout, "password": password}
    if base_url is not None:
        req_kwargs["base_url"] = base_url
    try:
        status, data = oc_request("POST", f"/api/experimental/session/{sid}/wait", None, **req_kwargs)
    except TimeoutError:
        raise OpenCodeError(408, "timeout", "this probe's wait did not finish") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise OpenCodeError(408, "timeout", "this probe's wait did not finish") from None
        raise
    if status >= 400:
        tag = data.get("_tag", "") if isinstance(data, dict) else ""
        msg = data.get("message", "") if isinstance(data, dict) else str(data or "")
        raise OpenCodeError(status, tag, msg[:500])
    return status, data


probe_wait = oc_wait


# @beacon[
#   id=oc-client@oc_delete_shell,
#   slice_labels=opc-opencode-sessions,opc-session-lifecycle,
#   kind=ast,
#   comment=Delete one native shell via DELETE /api/shell/<id>; 404 is idempotent already_absent, and transport or non-200/204/404 HTTP errors raise visibly with zero swallow.,
# ]
def oc_delete_shell(shell_id: str, directory: str | None = None, *, timeout: float | None = None) -> dict:
    """Delete one native shell; 404 is idempotent absence, and HTTP/transport failures raise visibly."""
    code, answer = oc_request("DELETE", f"/api/shell/{urllib.parse.quote(shell_id, safe='')}" +
                              _query({"location[directory]": directory}), timeout=timeout)
    if code in (200, 204):
        return {"ok": True, "deleted": True, "shell_id": shell_id}
    if code == 404:
        return {"ok": True, "deleted": False, "already_absent": True, "shell_id": shell_id}
    tag = answer.get("_tag", "") if isinstance(answer, dict) else ""
    msg = answer.get("message", "") if isinstance(answer, dict) else str(answer or "")
    raise OpenCodeError(code, tag, msg[:500])


# @beacon[
#   id=oc-client@oc_interrupt,
#   slice_labels=opc-opencode-sessions,opc-session-lifecycle,
#   kind=ast,
#   comment=Single POST /api/session/<sid>/interrupt call with no resume field and zero state recording.,
# ]
def oc_interrupt(sid: str, *, timeout: float | None = None) -> tuple[int, Any]:
    return oc_request("POST", f"/api/session/{sid}/interrupt", timeout=timeout)


def oc_fork(sid: str, before: str | None = None) -> tuple[int, Any]:
    return oc_request("POST", f"/api/session/{sid}/fork", {"before": before} if before else {})


# @beacon[
#   id=oc-client@oc_delete,
#   slice_labels=opc-opencode-sessions,opc-stores,opc-engine-stores,
#   kind=ast,
#   comment=Pure 1-HTTP-call DELETE /api/session/<sid> primitive (sole production caller: Unit 7 History purge); probe-only unrowed/owned_children guards live in probe_delete.,
# ]
def oc_delete(sid: str, *, password: str | None = None, base_url: str | None = None) -> tuple[int, Any]:
    """Pure 1-HTTP-call DELETE /api/session/{sid} primitive (production caller: Unit 7 purge)."""
    kwargs: dict[str, Any] = {"password": password}
    if base_url is not None:
        kwargs["base_url"] = base_url
    return oc_request("DELETE", f"/api/session/{sid}", **kwargs)


# @beacon[
#   id=oc-client@probe_delete,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Throwaway-probe guarded teardown: verifies unrowed Room.session(sid) and every oc_children(sid) entry against owned_children and Room.session before calling pure oc_delete.,
# ]
def probe_delete(sid: str, *, owned_children: Collection[str] = (), room: Any = None,
                 password: str | None = None, base_url: str | None = None) -> tuple[int, Any]:
    """Fail-closed unrowed throwaway-probe delete checking parent and every child against Room and owned_children."""
    owned_room = None
    if room is None:
        try:
            from engine.room import Room
            owned_room = Room.open()
        except Exception as exc:  # noqa: BLE001
            raise ProbeGuardError("room_unreadable", f"cannot open Room: {exc}") from None
        active_room = owned_room
    else:
        active_room = room
    try:
        _require_unrowed_in_room(sid, room=active_room)
        call_kwargs: dict[str, Any] = {"password": password}
        if base_url is not None:
            call_kwargs["base_url"] = base_url
        try:
            children = oc_children(sid, **call_kwargs)
        except Exception as exc:  # noqa: BLE001
            raise ProbeGuardError("rowed_or_unowned_children", f"cannot inspect children of {sid}: {exc}") from None
        if not isinstance(children, list):
            raise ProbeGuardError("rowed_or_unowned_children", f"unexpected children payload for {sid}")
        owned_set = set(owned_children)
        for child in children:
            cid = child.get("id") if isinstance(child, dict) else None
            if not isinstance(cid, str) or not cid or cid not in owned_set:
                raise ProbeGuardError("rowed_or_unowned_children", f"unowned child {cid!r} under {sid}")
            try:
                _require_unrowed_in_room(cid, room=active_room)
            except ProbeGuardError as exc:
                raise ProbeGuardError(
                    "rowed_or_unowned_children",
                    f"child {cid} refused ({exc.code}): {exc.message}",
                ) from None
        return oc_delete(sid, **call_kwargs)
    finally:
        if owned_room is not None:
            store = getattr(owned_room, "store", None)
            if store is not None and hasattr(store, "close"):
                store.close()


def oc_switch_agent(sid: str, agent: str) -> tuple[int, Any]:
    return oc_request("POST", f"/api/session/{sid}/agent", {"agent": agent})


# @beacon[
#   id=oc-client@oc_switch_model,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Shared native OpenCode model/thinking switch client: URL-quotes session ID, sends native Model.Ref object {providerID, id, variant?} to POST /api/session/<sid>/model via oc_request/oc_raw, and cleanly accepts genuine empty 204 No Content as (204, None).,
# ]
def oc_switch_model(sid: str, model: dict) -> tuple[int, Any]:
    quoted = urllib.parse.quote(sid, safe="")
    return oc_request("POST", f"/api/session/{quoted}/model", {"model": model})


def oc_mcp() -> list[dict]:
    return oc_get("/api/mcp") or []


# @beacon[
#   id=oc-client@oc_models,
#   slice_labels=opc-opencode-sessions,
#   kind=ast,
#   comment=Shared native OpenCode GET /api/model reader with zero default client timeout: validates the unwrapped response is strictly list[dict] (raising OpenCodeError 502 read-failure on empty/corrupt non-list payloads instead of silently returning []).,
# ]
def oc_models(directory: str | None = None, *, timeout: float | None = None) -> list[dict]:
    """Available models at the default or explicit Location; an optional timeout shares the caller's budget."""
    raw = oc_get("/api/model" + _query({"location[directory]": directory}), timeout=timeout)
    if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
        raise OpenCodeError(502, "read-failure", "OpenCode /api/model returned unexpected shape")
    return raw


# ----------------------------------------------------------------------------- models


def parse_model_ref(spec: str) -> dict:
    """'provider/model[#variant]' → {"providerID", "id"[, "variant"]}. Matches OpenCode v2.5.1 Model.Ref.parse."""
    if not isinstance(spec, str):
        raise ValueError(f"model must be provider/model[#variant], got {spec!r}")
    spec = spec.strip()
    provider, sep, rest = spec.partition("/")
    if not sep or not provider or "#" in provider:
        raise ValueError(f"model must be provider/model[#variant], got {spec!r}")
    model, hash_sep, variant = rest.partition("#")
    if not model or (hash_sep and (not variant or "#" in variant)):
        raise ValueError(f"model must be provider/model[#variant], got {spec!r}")
    ref = {"providerID": provider, "id": model}
    if hash_sep:
        ref["variant"] = variant
    return ref


def model_ref_str(ref: Any) -> str:
    if not isinstance(ref, dict):
        return str(ref or "?")
    s = f"{ref.get('providerID', '?')}/{ref.get('id', '?')}"
    return s + (f"#{ref['variant']}" if ref.get("variant") else "")


# ----------------------------------------------------------------------------- messages


def msg_type(m: dict) -> str:
    return str(m.get("type") or "?")


def msg_created(m: dict) -> int:
    return int((m.get("time") or {}).get("created") or 0)


def msg_text(m: dict) -> str:
    """The readable text of a message: a user/synthetic/system message's text, an assistant's text items, a shell
    command and its output, a compaction summary."""
    t = msg_type(m)
    if t == "assistant":
        return "\n".join(c.get("text", "") for c in (m.get("content") or [])
                         if c.get("type") == "text" and c.get("text"))
    if t == "shell":
        out = m.get("output")
        out = out.get("output", "") if isinstance(out, dict) else (out or "")
        return f"$ {m.get('command', '')}\n{out}".rstrip()
    if t == "compaction":
        return str(m.get("summary") or "")
    text = m.get("text")
    if isinstance(text, str):
        return text
    payload = m.get("payload")
    return str(payload.get("text", "")) if isinstance(payload, dict) else ""


def msg_reasoning(m: dict) -> str:
    return "\n".join(c.get("text", "") for c in (m.get("content") or [])
                     if c.get("type") == "reasoning" and c.get("text"))


def tool_output_text(state: dict) -> str:
    parts = state.get("content") or []
    if isinstance(parts, str):
        return parts
    return "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text")


def msg_tools(m: dict) -> list[dict]:
    """An assistant message's tool calls: [{id, name, status, input, output, error, metadata}]; content.id is the
    provider call ID (None when absent), not a v1 prt_… part identity."""
    out = []
    for c in (m.get("content") or []):
        if c.get("type") != "tool":
            continue
        st = c.get("state") or {}
        err = st.get("error")
        out.append({
            "id": c.get("id") if isinstance(c.get("id"), str) else None,
            "name": c.get("name") or "?",
            "status": st.get("status") or "?",
            "input": st.get("input"),
            "output": tool_output_text(st),
            "error": (err.get("message") if isinstance(err, dict) else err) or "",
            "metadata": st.get("metadata") or {},
        })
    return out


def msg_cost(m: dict) -> float:
    c = m.get("cost")
    return float(c) if isinstance(c, (int, float)) else 0.0


def msg_tokens(m: dict) -> dict:
    t = m.get("tokens") or {}
    cache = t.get("cache") or {}
    return {"input": t.get("input", 0) or 0, "output": t.get("output", 0) or 0,
            "reasoning": t.get("reasoning", 0) or 0,
            "cache": {"read": cache.get("read", 0) or 0, "write": cache.get("write", 0) or 0}}


def msg_error(m: dict) -> str:
    e = m.get("error")
    if not e:
        return ""
    return str(e.get("message") or e) if isinstance(e, dict) else str(e)


def who(m: dict) -> str:
    """User with its delivered origin, assistant with its agent, or the other message type."""
    t = msg_type(m)
    if t == "assistant":
        return f"assistant ({m.get('agent')})" if m.get("agent") else "assistant"
    if t == "user" and m.get("origin"):
        return f"user ({m['origin']})"
    return t
