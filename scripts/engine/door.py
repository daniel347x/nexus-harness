"""The engine's one door into a session (spec [ap:D0GOY0] §4): every message the engine sends goes through here.

What a caller learns:

- ``door.send(session, text, *, key, label, when="now")`` → a ``Receipt``. ``session`` is an exact ``cc-…`` (Claude),
  ``agy-…`` (Antigravity) or ``ses_…`` (OpenCode) id; whom to send to is the caller's question, never the
  Door's. ``key`` makes the send once-only: the same key never produces a second message, however often it is sent
  and whatever crashed in between. ``label`` is who speaks: a sender of the label grammar (``"Seat allocator"``,
  ``"Inbox-037"`` …), composed as that sender's own message, or a mapping of ``oc_steer.compose``'s voice
  (``sender``, ``rules``, ``nnn``, ``under``, ``reply``, ``via``, ``adds``, ``reminder``, ``worker_reminder``) plus
  ``who``, the send stamp's identity (default: the engine, a script). ``when="now"`` lands at the session's next tool
  step; ``when="idle"`` never enters a turn in progress (OpenCode holds it until the turn ends; a busy Claude session
  refuses it, nothing sent, and the caller sends the same key again later). Antigravity is always idle-only:
  a typed busy refusal follows that same existing retry path, even for ``now``. ``guard`` is the caller's read-only
  predicate (a ``ReadSnapshot`` → bool): consulted under the writer lock right before a first intent (falsy:
  ``OnceCancelled``, no row written) and, on a retry whose message the session shows no trace of, right before the
  resend (falsy: nothing sent, the receipt pending, the intent kept for query-only reconciliation).
- ``door.receipt(key)`` → the key's ``Receipt`` (reconciled with the session's own record when the act had no final
  outcome), or ``None`` when nothing was ever intended under it.
- ``door.send_prepared(session, body, *, message_id, when, stamp=None, mail_meta=None, resume=False)`` → a ``Native``:
  the strictly additive delivery seam for a body a caller has already composed (Mail composes the exact body and the
  ``with_next`` notes before its ``body_sha`` and write mark). It writes no ``engine_once`` row and runs no ``attach``
  hook, ``door.mint_id(session)`` chooses the native id it is sent under, ``door.once_per_id(session)`` says whether the
  backend admits that same id once, and ``door.look(session, message_id)`` is the read-only query of that id's record —
  admission is ``state``, model consumption is ``Native.consumed_state`` (``consumed`` / ``not_consumed`` / ``unknown``),
  never the same question.

A receipt's ``state``:
  delivered  the session has the message.
  pending    the message is with the session, not yet taken (or the Door still holds its intent and reconciles that
             exact message id): never resend it; ask ``receipt(key)`` later.
  uncertain  the session's record contradicts the intent, or the host could not confirm delivery: never replayed.
  refused    nothing was sent (the session refused it before anything was written): the key is free again.

A refused receipt's ``code`` types the refusal (design [ap:E7O4O0] §6.3): ``SEND_BUSY`` when the holder is busy (the
host's typed SendBusy or a host refusal coded busy, an idle send meeting an open Claude turn, an Antigravity gate's
``wait``), else None. Callers read the code, never the detail's words.

What it hides: runtime adapters (native host exact UUIDs, Send gates, same-execution resume and idle admission;
OpenCode caller-chosen ``msg_`` ids and exact evidence), reached through the existing send owners and ``oc_steer``'s
exact-receipt sends, so labels and send stamps stay that one composer's (``oc_steer.compose``, ``steer_stamp``); the
message id and recipient written through ``store.once(key)`` before the send; reconciliation by that exact id, so a
retry never sends a second message.
"""
from __future__ import annotations

import contextlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import io
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Mapping, Protocol
import uuid

from .store import ReadSnapshot, Store

STATES = ("delivered", "pending", "uncertain", "refused")
WHEN = ("now", "idle")
SENDS_ENV = "OC_ENGINE_SENDS"   # "off": a Door built without adapters refuses every send (the test suite sets it)
ENGINE_WHO = {"conversation": "engine", "kind": "script"}   # the send stamp's sender of the engine's own messages
VOICE = ("sender", "rules", "nnn", "under", "reply", "via", "adds", "reminder", "worker_reminder", "who")


def _host_lifecycle(method, *, timeout=10.0, **params):
    """One bounded local request, preserving the frozen result rather than inventing a success."""
    if os.environ.get(SENDS_ENV) == "off":
        return {"ok": False, "status": "error", "code": "actuators_off", "error": "native actuators are off"}
    from claude_headless.client import Client, HostReplyLost
    try:
        host = Client(**({"socket_path": os.environ["OC_CLAUDE_HOST_SOCKET"]}
                         if os.environ.get("OC_CLAUDE_HOST_SOCKET") else {}))
        response = host.request(method, connect_wait=False, deadline=time.monotonic() + timeout, **params)
        if not isinstance(response, dict):
            return {"ok": False, "status": "error", "error": "invalid lifecycle response"}
        return response
    except (OSError, HostReplyLost) as error:
        return {"ok": False, "status": "host_unreachable", "error": f"{type(error).__name__}: {error}"}
    except Exception as error:
        return {"ok": False, "status": "error", "code": getattr(error, "code", None),
                "error": f"{type(error).__name__}: {error}"}


def calling_ancestry(pid=None):
    """Caller through its shell root, excluding shared service ancestors, never a process kill list."""
    result, seen = [], set()
    pid = os.getpid() if pid is None else pid
    while isinstance(pid, int) and pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            text = Path(f"/proc/{pid}/stat").read_text()
            end = text.rfind(")")
            name = text[text.find("(") + 1:end]
            fields = text[end + 2:].split()
            if name in ("opencode", "systemd", "init"):
                break
            result.append(pid)
            pid = int(fields[1])
        except (OSError, ValueError, IndexError):
            break
    return tuple(result)
SEND_BUSY = "send_busy"   # a refusal's typed code: the holder is busy, nothing was sent (the host's own SendBusy code)
RESUME_FAILED = "resume_failed"   # a refusal's typed code: a closed execution could not be resumed, nothing was sent


@dataclass(frozen=True)
class Receipt:
    """What became of one keyed send. ``code`` types a first refusal (``SEND_BUSY``: the holder is busy; None
    otherwise, and on every other state)."""
    key: str
    state: str
    session: str
    message_id: str | None
    detail: str
    code: str | None = None


@dataclass(frozen=True)
class Native:
    """What an adapter saw of one message id on its backend: a state of ``STATES`` and, when readable, the body the
    backend holds for that id (compared with the intent's; a different body is never acknowledged). ``code`` types a
    refusal the adapter classified (``SEND_BUSY``, ``RESUME_FAILED``), carried onto the Door's receipt.
    ``consumed_state`` is the separate model-consumption question a prepared delivery asks (``consumed`` only on
    positive model output, ``not_consumed`` on proved zero-output failure, ``unknown`` when nothing proves either;
    ``None`` on a plain send, whose admission state is all it reports). ``evidence`` is the read-only witness behind a
    consumption verdict (for the OpenCode HTTP 400 case, the assistant step's error)."""
    state: str
    detail: str
    text: str | None = None
    code: str | None = None
    consumed_state: str | None = None
    evidence: Mapping[str, Any] | None = None


class Adapter(Protocol):
    """One backend behind the Door (an internal seam: Claude, OpenCode, and the tests' fakes)."""
    backend: str

    def mint(self) -> str:
        """A fresh native message id, chosen before the send."""

    def send(self, session: str, message: str, *, message_id: str, stamp: dict | None, when: str) -> Native:
        """Send ``message`` under ``message_id``. Returns what is known; raises when the outcome is unknown."""

    def look(self, session: str, message_id: str) -> Native | None:
        """The backend's record of ``message_id`` (``None``: no trace of it). Raises when it cannot be read."""

    def send_prepared(self, session: str, message: str, *, message_id: str, when: str, stamp: dict | None = None,
                      mail_meta: Mapping[str, Any] | None = None, resume: bool = False) -> Native:
        """Send an already composed body under ``message_id`` without a keyed intent or hook: no ``engine_once`` row,
        no recomposition. ``resume`` admits a closed execution's frontend first; ``mail_meta`` rides the backend's
        receipt beside the send stamp."""


# @beacon[
#   id=engine@Door,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Compose shared labels and stamps and retain keyed intent before sending through Claude, OpenCode or Antigravity. A caller's read-only guard decides under the writer lock whether the first intent may be written (a refusal raises OnceCancelled with zero rows) and, on a retry the session holds no trace of, whether it may resend (a refusal sends nothing, releases nothing and leaves the receipt pending for query-only reconciliation). Reconcile unresolved delivery by exact message identity; absent receipt evidence additionally asks the caller's lifecycle predicate before releasing intent. Pending or uncertain input is never replaced, while definite first-attempt refusal frees the key for the existing caller retry and carries the adapter's typed refusal code (send_busy: the holder is busy) on the receipt, so callers never read the detail's words. Callers own settlement and retry cadence. Strictly additive prepared delivery sits beside the keyed send: send_prepared sends a caller-composed body under a caller-chosen native id with zero engine_once rows and zero hook runs, mint_id chooses that id, once_per_id reports whether the backend admits the same id once, and look queries the id's record — admission state and consumed_state answer separately, so admission is never read as model consumption. Own keyed sends and bounded lifecycle transports across Claude OpenCode and Neon without importing policy owners. Preserve exact delivery identity and typed refusals; expose close seed and health futures for non-blocking keeper admission and retire only the named OpenCode session's shells excluding the caller's process ancestry.,
# ]
class Door:
    """The one keyed send owner across all runtimes; adapters translate native evidence, not caller policy. The keyed send and lifecycle transport owner; adapters translate evidence, never close policy."""

    def __init__(self, store: Store, adapters: Mapping[str, Adapter] | None = None, *, attach=None):
        self.store = store
        self._adapters = dict(adapters) if adapters is not None else None
        # The message hook (R1 of the LOCK [ap:9KTKSP]): attach(session, message) → (message, taken), none by default.
        # The keeper installs the Switchboard's digest here; the Door never imports the Switchboard or Meta.
        self.attach = attach
        self._lifecycle_pool = None

    def _submit(self, method, *args, **kwargs):
        if self._lifecycle_pool is None:
            self._lifecycle_pool = ThreadPoolExecutor(thread_name_prefix="engine-close")
        return self._lifecycle_pool.submit(method, *args, **kwargs)

    def begin_close(self, sid, **params):
        """Transport only: the Close owner polls this future and commits the actual admission response."""
        return self._submit(self.close_session, sid, **params)

    def begin_seed_readback(self, sid, **params):
        return self._submit(self.seed_readback, sid, **params)

    def begin_health(self):
        return self._submit(self.lifecycle_health)

    def begin_retirement_witness(self, sid):
        return self._submit(self.retirement_witness, sid)

    def retirement_witness(self, sid, *, timeout=10.0):
        """Native shell facts only, for the keeper's qualified self-resume drain branch."""
        from oc_client import oc_get, oc_running_shells
        if os.environ.get(SENDS_ENV) == "off":
            return {"ok": False, "only_self_shell": False}
        try:
            deadline = time.monotonic() + timeout
            shells = oc_running_shells(timeout=timeout).get(sid, [])
            pending = oc_get(f"/api/session/{sid}/inbox", timeout=max(0.001, deadline - time.monotonic()))
            return {"ok": True, "only_self_shell": bool(shells) and all(
                "oc_self_resume.sh" in str(s.get("command") or "") for s in shells),
                "pending_inputs": len(pending) if isinstance(pending, list) else None,
                "shell_ids": [s["id"] for s in shells]}
        except Exception as error:
            return {"ok": False, "only_self_shell": False, "error": str(error)}
    def lifecycle_health(self, *, timeout=10.0):
        if os.environ.get(SENDS_ENV) == "off":
            return {"error": "actuators_off"}
        return _host_lifecycle("health", timeout=timeout)

    # @beacon[
    #   id=engine@Door.close_session,
    #   slice_labels=opc-engine,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Translate exact generation close identity and decider to the frozen host admission RPC; OpenCode handover retires owned shells and other modes settle logically. Never await native process exit; keeper callers use begin_close futures.,
    # ]
    def close_session(self, sid: str, *, generation: int, close_id: str, mode: str,
                      decider: dict, timeout: float = 10.0) -> dict:
        """One bounded admission, preserving the host success shape and typed transport failures."""
        adapter = self._adapter(sid)
        if sid.startswith("ses_"):
            if mode == "handover":
                retired = self.retire_session(sid, exclude_pids=calling_ancestry(), timeout=timeout)
                if not retired["ok"] or retired["remaining_shells"]:
                    preempted = retired["error"] == "pending_input"
                    status = "preempted" if preempted else "host_unreachable" if not retired["ok"] else "error"
                    return {"ok": False, "status": status,
                            "code": "close_preempted:pending_input" if preempted else "shells_remaining",
                            "error": retired["error"],
                            "close_id": close_id, "generation": generation, "retirement": retired}
            now = time.time()
            return {"ok": True, "status": "already_absent", "code": None, "close_id": close_id,
                    "generation": generation, "absence_proved": True, "finished_by": "already_absent",
                    "exited_at": now, "release": {"generation": generation, "outstanding": [], "released_at": now}}
        if not hasattr(adapter, "close_session"):
            return {"ok": False, "status": "error", "code": "actuators_off", "error": "native actuators are off"}
        return adapter.close_session(sid, generation=generation, close_id=close_id, mode=mode,
                                     decider=decider, timeout=timeout)

    # @beacon[
    #   id=engine@Door.seed_readback,
    #   slice_labels=opc-engine,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Request a Claude background-level seed readback under its own transport budget and no close slot; begin_seed_readback exposes the same exact request as a keeper-polled future.,
    # ]
    def seed_readback(self, sid: str, *, generation: int, timeout: float = 10.0) -> dict:
        """Claude-only observation request, never a close or process wait."""
        if not sid.startswith("cc-"):
            return {"ok": False, "status": "error", "error": "seed readback is Claude-only"}
        adapter = self._adapter(sid)
        if not hasattr(adapter, "seed_readback"):
            return {"ok": False, "status": "error", "error": "native actuators are off"}
        return adapter.seed_readback(sid, generation=generation, timeout=timeout)

    # @beacon[
    #   id=engine@Door.retire_session,
    #   slice_labels=opc-engine,opc-opencode-sessions,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Retire only one OpenCode session's running shells by native location-aware DELETE after a fresh pending-input read. Exclude the calling shell ancestry and preserve its active handoff turn; delete sibling shells then interrupt a busy wake and re-read the registry before claiming completion.,
    # ]
    def retire_session(self, sid: str, *, exclude_pids=(), timeout: float = 20.0) -> dict:
        """No session deletion and no direct signal; shell deletion belongs to the native registry."""
        from urllib.parse import parse_qs, urlsplit
        from oc_client import oc_delete_shell, oc_get, oc_interrupt, oc_running_shells
        result = {"ok": False, "session_id": sid, "deleted_shells": [], "excluded_shells": [],
                  "interrupted": False, "remaining_shells": [], "error": None}
        if not sid.startswith("ses_"):
            result["error"] = "retirement is OpenCode-only"
            return result
        if os.environ.get(SENDS_ENV) == "off":
            result["error"] = "native actuators are off"
            return result
        deadline = time.monotonic() + timeout
        excluded = set(exclude_pids) | set(calling_ancestry())
        for pid in tuple(excluded):
            excluded.update(calling_ancestry(pid))

        def remaining():
            value = deadline - time.monotonic()
            if value <= 0:
                raise TimeoutError("OpenCode retirement transport budget elapsed")
            return value

        def located_get(path, timeout):
            value = oc_get(path, timeout=timeout)
            if path.startswith("/api/shell"):
                directory = parse_qs(urlsplit(path).query).get("location[directory]", [None])[0]
                return [{**shell, "directory": directory} for shell in value]
            return value

        try:
            shells = oc_running_shells(timeout=remaining(), get=located_get).get(sid, [])
            pending = oc_get(f"/api/session/{sid}/inbox", timeout=remaining())
            if not isinstance(pending, list) or pending:
                result["remaining_shells"] = [shell["id"] for shell in shells]
                result["error"] = "pending_input" if isinstance(pending, list) else "witness_missing"
                return result
            for shell in shells:
                pid = shell.get("pid")
                # Compare shell roots with caller ancestry, not their shared daemon
                # ancestors: sibling wait shells must not become accidental exclusions.
                if isinstance(pid, int) and pid in excluded:
                    result["excluded_shells"].append(shell["id"])
                    continue
                deleted = oc_delete_shell(shell["id"], shell.get("directory"), timeout=remaining())
                if deleted.get("ok"):
                    result["deleted_shells"].append(shell["id"])
                else:
                    result["error"] = deleted.get("error")
            active = oc_get("/api/session/active", timeout=remaining()) or {}
            # The immediate self-resume caller is still inside its active handoff tool.
            if sid in active and not result["excluded_shells"]:
                code, answer = oc_interrupt(sid, timeout=remaining())
                if code in (200, 204, 404):
                    result["interrupted"] = True
                else:
                    result["error"] = f"interrupt HTTP {code}: {answer}"
            result["remaining_shells"] = [s["id"] for s in
                oc_running_shells(timeout=remaining(), get=located_get).get(sid, [])]
            result["ok"] = result["error"] is None
        except Exception as error:
            result["error"] = f"{type(error).__name__}: {error}"
        return result

    def hold_session(self, sid, *, ref, hold_class="stays", expiry=None, decider=None):
        """Forward the existing host hold protocol; no local hold policy."""
        if sid.startswith("ses_"):
            return {"ok": False, "code": "no_holds", "error": "OpenCode has no owner process to hold"}
        params = {"execution_id": sid, "class": hold_class, "ref": ref, "expiry": expiry}
        if decider is not None:
            params["decider"] = decider
        return _host_lifecycle("antigravity" if sid.startswith("agy-") else "hold",
                               **({"operation": "hold", **params} if sid.startswith("agy-") else params))

    def release_session_hold(self, sid, *, ref, decider):
        if sid.startswith("ses_"):
            return {"ok": False, "code": "no_holds", "error": "OpenCode has no owner process to hold"}
        params = {"execution_id": sid, "ref": ref, "decider": decider}
        return _host_lifecycle("antigravity" if sid.startswith("agy-") else "release",
                               **({"operation": "release", **params} if sid.startswith("agy-") else params))

    def send(self, session: str, text: str, *, key: str, label: str | Mapping[str, Any], when: str = "now",
             guard: Callable[[ReadSnapshot], bool] | None = None) -> Receipt:
        """Send ``text`` to ``session`` once under ``key``; a repeat returns the key's receipt or reconciles it.
        ``guard`` is the caller's read-only predicate: a falsy answer cancels a first intent (``OnceCancelled``, no row
        written) and refuses a resend whose message the session holds no trace of (nothing sent, intent kept)."""
        if when not in WHEN:
            raise ValueError(f"when is one of {WHEN}, not {when!r}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("a message has text")
        adapter = self._adapter(session)
        message, who = _compose(text, label)
        taken = None
        with self.store.once(key) as act:
            if act.outcome is not None:
                return _receipt(act, act.outcome, (act.evidence or {}).get("detail", ""))
            intent = act.intent
            retry = intent is not None
            if retry:
                if (intent.get("session"), intent.get("base", intent.get("message"))) != (session, message):
                    raise ValueError(f"key {key!r} already carries a different message or recipient "
                                     f"({intent.get('session')}); a key names one message to one session")
                seen = _quietly(adapter.look, session, intent["message_id"])
                if isinstance(seen, Native):
                    return self._settle(act, seen, retry=True)
                if seen is None and guard is not None and not self._allowed(guard):
                    return Receipt(key, "pending", session, intent["message_id"],
                                   "caller guard refused resend on existing intent; intent kept for query-only "
                                   "Door.receipt reconciliation")
            else:
                base = message
                if self.attach is not None:   # what the hook adds rides this message; a retry resends the intent's
                    message, taken = self.attach(session, message)
                stamp = _stamp(message, who)
                intent = act.intend({"session": session, "backend": adapter.backend, "message_id": adapter.mint(),
                                     "message": message, "base": base, "stamp": stamp, "when": when}, guard=guard)
            try:
                native = adapter.send(session, intent["message"], message_id=intent["message_id"],
                                      stamp=intent.get("stamp"), when=when)
            except Exception as error:  # noqa: BLE001 — the outcome is unknown: look by the exact id, never resend
                seen = _quietly(adapter.look, session, intent["message_id"])
                if isinstance(seen, Native):
                    return self._settle(act, seen, retry=True)
                return _took(taken, key, Receipt(key, "pending", session, intent["message_id"],
                               f"the send's outcome is unknown ({_one_line(error)}); its intent and message id are "
                               "kept, and the next send or receipt of this key reconciles that id: never a second "
                               "message"))
            return _took(taken, key, self._settle(act, native, retry=retry))

    def receipt(self, key: str) -> Receipt | None:
        """The key's receipt: its recorded outcome, refreshed from the session when it is not final."""
        with self.store.once(key) as act:
            intent = act.intent
            if intent is None:
                return None
            if act.outcome in ("delivered", "uncertain"):
                return _receipt(act, act.outcome, (act.evidence or {}).get("detail", ""))
            adapter = self._adapter(intent["session"])
            seen = _quietly(adapter.look, intent["session"], intent["message_id"])
            if act.outcome is None:
                if isinstance(seen, Native):
                    return self._settle(act, seen, retry=True)
                why = "no trace of it yet" if seen is None else f"its record could not be read ({seen})"
                return _receipt(act, "pending", f"intent kept, {why}; the same message id is reconciled, never "
                                                "resent as a new message")
            if isinstance(seen, Native):   # an admitted message, read again: delivered now, or still pending
                seen = _checked(seen, intent)
                return _receipt(act, seen.state, seen.detail)
            if seen is None:
                return _receipt(act, "uncertain", "it was admitted, and the session no longer shows it: effects "
                                                  "unknown, never replayed")
            return _receipt(act, act.outcome, f"{(act.evidence or {}).get('detail', '')} (not re-read: {seen})")

    def settle(self, key: str, *, gone) -> Receipt | None:
        """Reconcile one intent recorded with no outcome (a crash, or an unknown outcome, between intent and act): the
        session's own record settles it when it shows the message id; with no trace of it, the key is released only
        when ``gone(session)`` proves nothing can arrive any more (the session no longer exists). Otherwise the intent
        is kept. → the key's receipt, or None once released (S-0's point 8c; the keeper's first step)."""
        receipt = self.receipt(key)
        if receipt is None or receipt.state != "pending":
            return receipt
        with self.store.once(key) as act:
            if act.outcome is not None or act.intent is None:
                return receipt
            session = act.intent["session"]
            seen = _quietly(self._adapter(session).look, session, act.intent["message_id"])
            if seen is None and gone(session):
                act.release()
                return None
        return receipt

    # ------------------------------------------------------------------ prepared delivery

    def mint_id(self, session: str) -> str:
        """A fresh native message id for ``session``, chosen before a prepared send."""
        return self._adapter(session).mint()

    def once_per_id(self, session: str) -> bool:
        """Whether this backend admits one native id once, so the same id may be re-taken after an unknown outcome."""
        return bool(getattr(self._adapter(session), "once_per_id", False))

    def look(self, session: str, message_id: str) -> Native | None:
        """Read-only: the backend's record of ``message_id`` (``None``: no trace of it). Never sends anything."""
        return self._adapter(session).look(session, message_id)

    # @beacon[
    #   id=engine@Door.send_prepared,
    #   slice_labels=opc-engine,opc-host-callers,opc-mail,
    #   kind=ast,
    #   comment=Send an already composed body under a caller-chosen native id without keyed intent or hook: no engine_once row, no recomposition, no attach digest, so Mail's own body_sha and write mark stay the only write authority. Validates its declared required arguments before any adapter or I/O is touched and delegates the whole backend question to the runtime adapter with mail_meta and resume carried through.,
    # ]
    def send_prepared(self, session: str, body: str, *, message_id: str, when: str,
                      stamp: dict | None = None, mail_meta: Mapping[str, Any] | None = None,
                      resume: bool = False) -> Native:
        """Send ``body`` under ``message_id`` exactly as composed: nothing is added, nothing is recorded here."""
        if when not in WHEN:
            raise ValueError(f"when is one of {WHEN}, not {when!r}")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("a prepared message requires non-empty body")
        if not isinstance(message_id, str) or not message_id.strip():
            raise ValueError("a prepared message requires non-empty message_id")
        adapter = self._adapter(session)
        return adapter.send_prepared(session, body, message_id=message_id, when=when, stamp=stamp,
                                     mail_meta=mail_meta, resume=resume)

    # ------------------------------------------------------------------ hidden

    def _allowed(self, guard) -> bool:
        """The caller's read-only guard, its reads taken in one snapshot of the store: a falsy answer cancels."""
        with self.store.read_snapshot() as snap:
            return bool(guard(snap))

    def _adapter(self, session: str) -> Adapter:
        """Select the existing runtime owner from an explicit execution id, including native agy ids."""
        if not isinstance(session, str):
            raise ValueError("a session is its exact id")
        backend = ("claude" if session.startswith("cc-") else "opencode" if session.startswith("ses_")
                   else "antigravity" if session.startswith("agy-") else None)
        if backend is None:
            raise ValueError(f"{session!r} is not an exact session id (cc-…, ses_… or agy-…)")
        if self._adapters is None:
            import os
            if os.environ.get(SENDS_ENV) == "off":   # never a live session from a test that forgot its fakes
                self._adapters = {b: _Off(b) for b in ("claude", "opencode", "antigravity")}
            else:
                self._adapters = {"claude": ClaudeAdapter(), "opencode": OpenCodeAdapter(), "antigravity": AgyAdapter()}
        return self._adapters[backend]

    # @beacon[
    #   id=engine@Door._settle,
    #   slice_labels=opc-engine,opc-data-questions,
    #   kind=ast,
    #   comment=Record a backend send outcome on an engine_once intent: frees the key on first-attempt refusal, preserves unknown-outcome intents for later settlement, and marks delivered or pending outcomes via act.done (settled 'pending' rows leave outcome non-NULL).,
    # ]
    def _settle(self, act, native: Native, *, retry: bool) -> Receipt:
        """Record what the backend said. A refusal frees the key only on its first attempt, its receipt carrying the
        adapter's typed code (``SEND_BUSY``); once an attempt's outcome was unknown, that intent is kept until the
        session's own record settles it."""
        native = _checked(native, act.intent)
        if native.state == "refused":
            if not retry:
                session = act.intent["session"]
                act.release()
                return Receipt(act.key, "refused", session, None, native.detail, native.code)
            return _receipt(act, "pending", f"not admitted yet ({native.detail}); this message id is tried again, "
                                            "never a new one")
        act.done(native.state, {"detail": native.detail})
        return _receipt(act, act.outcome, (act.evidence or {}).get("detail", native.detail))


def _took(taken, key: str, receipt: Receipt) -> Receipt:
    """The hook's lines are taken under this message's key only on a delivered or pending receipt."""
    if taken is not None:
        try:
            taken(receipt.state, key)
        except Exception:  # noqa: BLE001 — the lines stay queued and ride the next message
            pass
    return receipt


def _receipt(act, state: str, detail: str) -> Receipt:
    intent = act.intent or {}
    return Receipt(act.key, state, intent.get("session", ""), intent.get("message_id"), detail)


def _checked(native: Native, intent: dict | None) -> Native:
    """A body the backend holds for this id that is not the intent's is never acknowledged."""
    if native.state not in STATES:
        return Native("uncertain", f"unknown native state {native.state!r}: {native.detail}")
    message = (intent or {}).get("message")
    if native.text is not None and message is not None and native.text != message and native.state != "refused":
        return Native("uncertain", "the session holds a different body under this message id: never acknowledged, "
                                   "never replayed")
    return native


def _quietly(look, session: str, message_id: str) -> Native | None | str:
    """A look that may fail: the Native, None (no trace), or the failure's one line."""
    try:
        return look(session, message_id)
    except Exception as error:  # noqa: BLE001
        return _one_line(error)


def _one_line(error: BaseException) -> str:
    text = " ".join(str(error).split())
    return f"{type(error).__name__}: {text[:240]}" if text else type(error).__name__


def _compose(text: str, label: str | Mapping[str, Any]) -> tuple[str, dict]:
    """The message in the label grammar, by the one composer, and the identity its send stamp names."""
    import oc_steer
    if isinstance(label, str):
        if not label.strip():
            raise ValueError("a label names its sender")
        return oc_steer.compose(text, False, None, sender=label), dict(ENGINE_WHO)
    if not isinstance(label, Mapping):
        raise ValueError("a label is a sender (str) or oc_steer.compose's voice (a mapping)")
    unknown = sorted(set(label) - set(VOICE))
    if unknown:
        raise ValueError(f"a label's voice has no {', '.join(unknown)} (it takes {', '.join(VOICE)})")
    voice = dict(label)
    who = voice.pop("who", None) or dict(ENGINE_WHO)
    rules, nnn = bool(voice.pop("rules", False)), voice.pop("nnn", None)
    return oc_steer.compose(text, rules, nnn, **voice), who


def _stamp(message: str, who: dict) -> dict | None:
    """The send stamp ``oc_steer.steer_stamp`` writes for this message; its printed warnings are kept out of the way."""
    import oc_steer
    with contextlib.redirect_stdout(io.StringIO()):
        return oc_steer.steer_stamp(message, who)


# ---------------------------------------------------------------------------------------------- the two adapters

class _Off:
    """The adapter of a Door whose live sends are off (``OC_ENGINE_SENDS=off``): every send is refused, unsent."""

    once_per_id = False

    def __init__(self, backend: str):
        self.backend = backend

    def mint(self) -> str:
        return str(uuid.uuid4())

    def send(self, session: str, message: str, *, message_id: str, stamp: dict | None, when: str) -> Native:
        return Native("refused", f"live sends are off ({SENDS_ENV}=off): nothing was sent to {session}")

    def send_prepared(self, session: str, message: str, *, message_id: str, when: str, stamp: dict | None = None,
                      mail_meta: Mapping[str, Any] | None = None, resume: bool = False) -> Native:
        return Native("refused", f"live sends are off ({SENDS_ENV}=off): nothing was sent to {session}")

    def look(self, session: str, message_id: str) -> Native | None:
        return None


class ClaudeAdapter:
    """Claude Code through the host: the Send gate (``oc_steer.claude_gate``), then ``oc_steer.claude_send`` (open or
    resume) or ``oc_claude.steer`` (mid-turn), each with the Door's pre-chosen message UUID; the receipt by that UUID.
    Nothing of the message reaching the host (``oc_claude.NotSent``: a resume still not ready at the end of its watch,
    or a Send or steer never written) is refused: the Door's refusal path frees a first attempt's key for its caller's
    retry, and keeps a retried intent pending under the same id. Never a pending reading for a message the host never
    had: no caller would send it again. A busy holder's refusal is typed ``SEND_BUSY``: the host's SendBusy, a host
    refusal whose own code is busy (``_busy``), or an idle send meeting an open turn; the gate's other ``wait`` reasons
    (starting, closing, a recovery or settings readback in progress) are not."""
    backend = "claude"
    once_per_id = False   # the host binds its own UUID to one input and never takes a second under it
    STEER_WATCH = 5.0   # seconds a send's acknowledgement is watched before it is reported pending (observation only;
    #                     S-0's point 8b: a keeper pass never waits oc_claude.deliver's 120 s; the receipt reads it later)
    #                     Inside a keeper pass it also bounds a resume's readiness watch (oc_claude.pass_ready_budget).

    def close_session(self, sid, *, timeout=10.0, **params):
        return _host_lifecycle("close_session", execution_id=sid, timeout=timeout, **params)

    def seed_readback(self, sid, *, generation, timeout=10.0):
        return _host_lifecycle("seed_readback", execution_id=sid, generation=generation, timeout=timeout)

    def mint(self) -> str:
        return str(uuid.uuid4())

    def send(self, session: str, message: str, *, message_id: str, stamp: dict | None, when: str) -> Native:
        import oc_backend
        import oc_claude
        import oc_steer
        out = io.StringIO()
        try:   # everything before the Send only reads: a failure here means nothing was sent
            host = oc_claude.connect(require_seats=False, wait=False)
            record = host.call("state", execution_id=session, wait=False)
            verdict, reason = oc_steer.claude_gate(
                record, oc_steer.claude_recovery(host, session, record, wait=False),
                steers=oc_claude.host_steers(host), records_escalations=oc_claude.host_records_escalations(host),
                manager=True, stuck=oc_claude.undelivered(host, session, record, wait=False))
        except Exception as error:  # noqa: BLE001
            return Native("refused", f"the Claude host could not be read before the send: {_one_line(error)}")
        if verdict in ("refuse", "wait"):
            return Native("refused", f"{verdict}: {reason}")
        if verdict == "steer" and when == "idle":
            return Native("refused", f"busy ({reason}): never sent into a turn in progress", code=SEND_BUSY)
        stamp = stamp if oc_claude.host_send_stamps(host) else None
        try:
            with contextlib.redirect_stdout(out):
                if verdict == "steer":
                    receipt = oc_claude.steer(host, session, record["generation"], message, budget=self.STEER_WATCH,
                                              out=out.write, stamp=stamp, message_uuid=message_id)
                else:
                    receipt = oc_steer.claude_send(host, session, verdict, record, message, out=out.write,
                                                   stamp=stamp, only_if_idle=when == "idle", message_uuid=message_id,
                                                   budget=self.STEER_WATCH)
        except oc_backend.SeatBusy as busy:
            reason = busy.reason or (busy.extra or {}).get("reason") or "busy"
            return Native("refused", f"busy ({reason}): nothing was delivered", code=SEND_BUSY)
        except oc_claude.NotSent as error:   # nothing of it reached the host: no look needed, none could find it
            return Native("refused", f"nothing was sent: {_one_line(error)}", code=_busy(error))
        except oc_backend.SeatError as error:
            if error.exit_code == oc_backend.EXIT_UNKNOWN:
                raise   # the host may have it: the Door looks by the UUID
            seen = self.look(session, message_id)
            return seen if seen is not None else Native("refused", f"the host refused it: {_one_line(error)}",
                                                        code=_busy(error))
        return _claude_native(receipt)

    # @beacon[
    #   id=engine@ClaudeAdapter.send_prepared,
    #   slice_labels=opc-engine,opc-claude-seats,opc-host-callers,
    #   kind=ast,
    #   comment=Send one already composed body to an exact Claude session through the host's own send or steer RPC, carrying the prepared message id, send stamp and validated mail_meta directly so the receipt keeps mail metadata outside the eight-key stamp. Gate first (never a write), resume the same execution only when the caller granted it, and treat a lost or unknown reply as look-only. Keeps the legacy keyed send untouched.,
    # ]
    def send_prepared(self, session: str, message: str, *, message_id: str, when: str, stamp: dict | None = None,
                      mail_meta: Mapping[str, Any] | None = None, resume: bool = False) -> Native:
        """Admit one exact prepared input; a closed execution is resumed only under ``resume=True``. The RPC is
        called directly, so ``mail_meta`` reaches the host untouched by the send owner's older signatures."""
        import oc_backend
        import oc_claude
        import oc_steer
        out = io.StringIO()
        try:   # everything before the Send only reads: a failure here means nothing was sent
            host = oc_claude.connect(require_seats=False, wait=False)
            record = host.call("state", execution_id=session, wait=False)
            verdict, reason = oc_steer.claude_gate(
                record, oc_steer.claude_recovery(host, session, record, wait=False),
                steers=oc_claude.host_steers(host), records_escalations=oc_claude.host_records_escalations(host),
                manager=True, stuck=oc_claude.undelivered(host, session, record, wait=False))
        except Exception as error:  # noqa: BLE001
            return Native("refused", f"the Claude host could not be read before the send: {_one_line(error)}")
        if verdict in ("refuse", "wait"):
            return Native("refused", f"{verdict}: {reason}")
        if verdict == "steer" and when == "idle":
            return Native("refused", f"busy ({reason}): never sent into a turn in progress", code=SEND_BUSY)
        if verdict == "resume":
            if not resume:
                return Native("refused", f"closed ({reason}): resume=False", code=RESUME_FAILED)
            try:
                host.call("resume", execution_id=session)
                record = oc_claude.wait_ready(host, session, out=out.write,
                                              budget=oc_claude.pass_ready_budget(self.STEER_WATCH))
            except oc_backend.SeatBusy as busy:
                return Native("refused", f"busy ({busy.reason or 'busy'}): nothing was delivered", code=SEND_BUSY)
            except oc_backend.SeatError as error:
                return Native("refused", f"resume failed: {_one_line(error)}", code=RESUME_FAILED)
        method = "steer" if verdict == "steer" else "send"
        params = {"execution_id": session, "generation": record["generation"], "mid": message_id,
                  "submitted": message, "original": message, "wait": True}
        if stamp is not None and oc_claude.host_send_stamps(host):
            params["stamp"] = stamp
        if method == "send" and when == "idle" and oc_claude.host_sends_only_if_idle(host):
            params["only_if_idle"] = True
        if mail_meta is not None:
            params["mail_meta"] = dict(mail_meta)
        try:
            receipt = host.call(method, **params)
        except oc_backend.SeatBusy as busy:
            return Native("refused", f"busy ({busy.reason or 'busy'}): nothing was delivered", code=SEND_BUSY)
        except oc_backend.SeatError as error:
            if error.lost or error.exit_code == oc_backend.EXIT_UNKNOWN:
                seen = _quietly(self.look, session, message_id)
                if isinstance(seen, Native):
                    return seen
                return Native("uncertain", f"native input outcome unknown ({_one_line(error)}); query only, "
                                           "never replayed", consumed_state="unknown")
            return Native("refused", f"the host refused it: {_one_line(error)}", code=_busy(error))
        return _claude_native(receipt)

    def look(self, session: str, message_id: str) -> Native | None:
        import oc_claude
        host = oc_claude.connect(require_seats=False, wait=False)
        receipt = host.call("receipt", execution_id=session, message_uuid=message_id, wait=False)
        return _claude_native(receipt) if receipt else None


def _busy(error: BaseException) -> str | None:
    """``SEND_BUSY`` for a host refusal whose own code says its holder is busy (``claude_headless.errors.BUSY_CODES``:
    send_busy, own_turn_busy, input_pending, retry_active, recovery_active, control_busy), else None."""
    from claude_headless.errors import BUSY_CODES
    return SEND_BUSY if getattr(error, "code", None) in BUSY_CODES else None


def _claude_native(receipt: dict) -> Native:
    """A host receipt read the way the host's own notices read theirs (watch_coordination's reconcile). Admission and
    consumption stay separate: only a started, completed or delivered receipt proves the model took the input."""
    released = any(receipt.get(k) for k in ("superseded_by_recovery", "released_by_reconnect",
                                             "released_by_operator", "released_as_stale"))
    text = receipt.get("submitted") if isinstance(receipt.get("submitted"), str) else None
    if any(receipt.get(k) for k in ("acknowledged", "delivered", "started", "completed")):
        consumed = "consumed" if any(receipt.get(k) for k in ("completed", "started", "delivered")) else "unknown"
        return Native("delivered", "Claude received it", text, consumed_state=consumed)
    if released or receipt.get("status") in ("uncertain", "cancelled", "withheld"):
        return Native("uncertain", f"the host cannot confirm delivery ({receipt.get('status') or 'released'}); "
                                   "never replayed", text, consumed_state="unknown")
    return Native("pending", "accepted and durable on the host, not yet acknowledged by Claude", text,
                  consumed_state="not_consumed")


def _is_prewrite_refused_agy_receipt(receipt: dict | None) -> bool:
    """True for a strictly pre-input rolled-back Neon receipt (P2 rev 2.7 §5.3 rule 4, C16): zero bytes written."""
    return (isinstance(receipt, dict)
            and receipt.get("status") == "not admitted"
            and not receipt.get("write_intent")
            and not receipt.get("written")
            and not receipt.get("possible_write"))


# @beacon[
#   id=engine@AgyAdapter,
#   slice_labels=opc-engine,opc-manager,opc-claude-seats,opc-host-callers,
#   kind=ast,
#   comment=Keep legacy keyed sends idle-only; prepared when=now admits active mid-turn inputs while when=idle preserves idle-only admission, exact receipts and typed pre-input busy refusals. Closed prepared frontends resume only on the caller's grant through oc_agy.resume_frontend with reopen=False; mail_meta stays separate on the native receipt. Lifecycle forwarding and look-only uncertain outcomes remain unchanged.,
# ]
class AgyAdapter:
    """Native delivery: legacy send stays idle-only; prepared now inputs admit active mid-turn delivery."""
    backend = "antigravity"
    once_per_id = False   # a native input is bound to one UUID; a second under it is never taken

    def close_session(self, sid, *, timeout=10.0, **params):
        return _host_lifecycle("close_session", execution_id=sid, timeout=timeout, **params)

    def mint(self) -> str:
        return str(uuid.uuid4())

    def send(self, session: str, message: str, *, message_id: str, stamp: dict | None, when: str) -> Native:
        """Admit one exact input; a busy first attempt (the gate's ``wait``, a frontend not ready yet included, or the
        host's SendBusy including ``bg_rpc_open`` / ``episode_open``) is strictly pre-input, typed ``SEND_BUSY``, and
        preserves the typed refusal code for callers and Mail."""
        import oc_agy
        import oc_backend
        import oc_steer
        try:
            host = oc_agy.connect(wait=False)
            old = oc_agy.call(host, "receipt", execution_id=session, message_uuid=message_id)
            if old is not None and not _is_prewrite_refused_agy_receipt(old):
                return _agy_native(old, session, message_id)
            record = oc_agy.state(host, session)
            if record is None:
                return Native("refused", "no native execution: nothing sent")
            verdict, reason = oc_steer.agy_gate(record, manager=True)
        except Exception as error:  # noqa: BLE001 — no Send was attempted
            return Native("refused", f"the Antigravity host could not be read before the send: {_one_line(error)}")
        if verdict in ("refuse", "wait"):
            return Native("refused", f"{'busy' if verdict == 'wait' else 'refuse'}: {reason}",
                          code=SEND_BUSY if verdict == "wait" else None)
        try:
            receipt = oc_steer.agy_send(host, session, record, message, stamp=stamp, message_uuid=message_id)
        except oc_backend.SeatBusy as busy:
            reason = busy.reason or (busy.extra or {}).get("reason") or "busy"
            return Native("refused", f"busy ({reason}): nothing was delivered", code=SEND_BUSY)
        except oc_backend.SeatError as error:
            seen = _quietly(self.look, session, message_id)
            if isinstance(seen, Native):
                return seen
            if error.lost or error.exit_code == oc_backend.EXIT_UNKNOWN or isinstance(seen, str):
                return Native("uncertain", f"native input outcome unknown ({_one_line(error)}); query only, never replayed")
            return Native("refused", f"the native host refused it: {_one_line(error)}", code=_busy(error))
        return _agy_native(receipt, session, message_id)

    # @beacon[
    #   id=engine@AgyAdapter.send_prepared,
    #   slice_labels=opc-engine,opc-claude-seats,opc-neon-host,opc-mail,
    #   kind=ast,
    #   comment=Deliver one prepared body to an exact Neon execution: exact receipt first, closed frontend resume only with reopen=False, idle-only when=idle or active mid-turn when=now through the shared card gate, then deliver with the matching only_if_idle and mail_meta. A lost or unknown reply remains look-only, never a replay; legacy keyed sends stay idle-only.,
    # ]
    def send_prepared(self, session: str, message: str, *, message_id: str, when: str, stamp: dict | None = None,
                      mail_meta: Mapping[str, Any] | None = None, resume: bool = False) -> Native:
        """Admit prepared now inputs mid-turn or idle inputs at their gate; resume a closed execution only if granted."""
        import oc_agy
        import oc_backend
        import oc_steer
        idle_only = when == "idle"
        try:
            host = oc_agy.connect(wait=False)
            old = oc_agy.call(host, "receipt", execution_id=session, message_uuid=message_id)
            if old is not None and not _is_prewrite_refused_agy_receipt(old):
                return _agy_native(old, session, message_id)
            record = oc_agy.state(host, session)
            if record is None:
                return Native("refused", "no native execution: nothing sent")
            if record.get("owner") in ("gone", "collected") or record.get("state") == "closed":
                if not resume:
                    return Native("refused", "closed native execution: resume=False", code=RESUME_FAILED)
                resumed = oc_agy.resume_frontend(session, host=host, reopen=False)
                if not resumed.get("ok"):
                    return Native("refused", f"resume failed: {resumed.get('detail')}", code=RESUME_FAILED)
                try:
                    record = oc_agy.wait_ready(host, session)
                except oc_backend.SeatError as error:
                    return Native("refused", f"resume failed: {_one_line(error)}", code=RESUME_FAILED)
            if idle_only:
                verdict, reason = oc_steer.agy_gate(record, manager=True)
                if verdict == "wait":
                    return Native("refused", f"busy: {reason}", code=SEND_BUSY)
                if verdict == "refuse":
                    return Native("refused", f"refuse: {reason}")
            else:
                from claude_headless import antigravity
                owner, state = record.get("owner"), record.get("state")
                if owner != "owned":
                    return Native("refused", f"native owner is {owner or 'unavailable'}")
                if record.get("durability") != "verified":
                    return Native("refused", "native logging durability is not verified")
                if record.get("start_failure") or state in ("launch_failed", "launch_blocked", "closing failed start"):
                    return Native("refused", f"its launch did not complete ({state or 'start_failure'})")
                if state in ("closing", "closed"):
                    return Native("refused", f"not_ready: native frontend is {state}")
                choices = record.get("choices")
                if (state in ("launching", "initializing", "registered", "starting") or record.get("ready") is False
                        or record.get("setup_complete") is False
                        or (isinstance(choices, dict) and choices.get("verified") is False)):
                    return Native("refused", "not_ready: native frontend is not ready yet", code=SEND_BUSY)
                if state != "ready":
                    return Native("refused", f"state {state}, owner {owner}")
                blocker = antigravity.idle_blocker(record, include_tasks=False, only_if_idle=False)
                if blocker is not None:
                    code, detail = blocker
                    if code in ("own_turn", "pending_input", "wake_due", "retry", "bg_rpc_open",
                                "episode_open", "not_ready", "closing"):
                        return Native("refused", f"busy ({code}): {detail}", code=SEND_BUSY)
                    return Native("refused", f"refuse ({code}): {detail}")
        except Exception as error:  # noqa: BLE001 — no Send was attempted
            return Native("refused", f"the Antigravity host could not be read before the send: {_one_line(error)}")
        try:
            receipt = oc_agy.deliver(host, session, record["generation"], message, message_id, stamp=stamp,
                                     only_if_idle=idle_only,
                                     mail_meta=dict(mail_meta) if mail_meta is not None else None)
        except oc_backend.SeatBusy as busy:
            reason = busy.reason or (busy.extra or {}).get("reason") or "busy"
            return Native("refused", f"busy ({reason}): nothing was delivered", code=SEND_BUSY)
        except oc_backend.SeatError as error:
            seen = _quietly(self.look, session, message_id)
            if isinstance(seen, Native):
                return seen
            if error.lost or error.exit_code == oc_backend.EXIT_UNKNOWN or isinstance(seen, str):
                return Native("uncertain", f"native input outcome unknown ({_one_line(error)}); query only, "
                                           "never replayed", consumed_state="unknown")
            return Native("refused", f"the native host refused it: {_one_line(error)}", code=_busy(error))
        return _agy_native(receipt, session, message_id)

    def look(self, session: str, message_id: str) -> Native | None:
        """Query this exact receipt across native resume; its original generation remains the witness."""
        import oc_agy
        receipt = oc_agy.call(oc_agy.connect(wait=False), "receipt", execution_id=session, message_uuid=message_id)
        if receipt is None or _is_prewrite_refused_agy_receipt(receipt):
            return None
        return _agy_native(receipt, session, message_id)


def _agy_native(receipt: dict, session: str, message_id: str) -> Native:
    """Translate exact native consumption evidence, retaining submitted bytes for the Door's comparison. Admission
    (``pending``/``delivered``) and native consumption (``consumed_state``) stay separate questions."""
    import oc_agy
    if (not isinstance(receipt, dict) or receipt.get("execution_id") != session
            or receipt.get("message_uuid") != message_id):
        return Native("uncertain", "the native receipt names a different execution or message UUID; never replayed",
                      consumed_state="unknown")
    text = receipt.get("submitted") if isinstance(receipt.get("submitted"), str) else None
    state = oc_agy.receipt_state(receipt)
    if text is None or receipt.get("original") != text:
        return Native("uncertain", "the native receipt has a different body or lacks exact input bytes; never acknowledged",
                      text, consumed_state="unknown")
    if state in ("completed", "consumed"):
        return Native("delivered", f"Antigravity {state} this input", text, consumed_state="consumed")
    if state == "consumption_unknown" or state in ("uncertain", "cancelled", "withheld"):
        return Native("uncertain", f"native consumption is {state}; query only, never replayed", text,
                      consumed_state="unknown")
    if state in ("accepted", "admitted"):
        return Native("pending", f"native receipt {state}: accepted input is not yet consumed", text,
                      consumed_state="not_consumed")
    return Native("uncertain", f"native receipt state {state} does not prove admission or consumption; never replayed",
                  text, consumed_state="unknown")


class OpenCodeAdapter:
    """OpenCode: ``oc_client.oc_prompt`` with the Door's pre-chosen ``msg_`` id and the send stamp in its metadata
    (``steer`` only: the legacy native ``queue`` hand-off is gone), then ``oc_client.prompt_evidence`` by that exact id.
    ``look`` keeps admission (inbox pending · history delivered) apart from model consumption, and never calls a
    history-present input consumed on a zero-output HTTP 400 step or without positive output on a following assistant
    step."""
    backend = "opencode"
    once_per_id = True   # OpenCode admits one msg_ id once: the same id may be re-taken after an unknown outcome

    def mint(self) -> str:
        import time
        from oc_client import new_message_id
        return new_message_id(time.time() * 1000)

    # @beacon[
    #   id=engine@OpenCodeAdapter.send,
    #   slice_labels=opc-engine,opc-opencode-sessions,opc-mail,
    #   kind=ast,
    #   comment=Deliver one body as a steer under the caller-chosen msg_ id and return the exact evidence read back; the legacy native queue hand-off is gone, so an idle-class body is admitted as a steer instead of being parked.,
    # ]
    def send(self, session: str, message: str, *, message_id: str, stamp: dict | None, when: str) -> Native:
        from oc_client import oc_prompt
        code, item = oc_prompt(session, message, delivery="steer", id=message_id,
                               metadata={"stamp": stamp} if stamp else None)
        if 400 <= code < 500:
            return Native("refused", f"OpenCode refused the prompt ({code}: {str(item)[:200]})")
        if code != 200:
            raise RuntimeError(f"OpenCode answered {code} to the prompt: {str(item)[:200]}")
        seen = self.look(session, message_id)
        if seen is None:
            return Native("uncertain", "admitted, and absent from the session's inbox and history: effects unknown, "
                                       "never replayed")
        return seen

    # @beacon[
    #   id=engine@OpenCodeAdapter.send_prepared,
    #   slice_labels=opc-engine,opc-opencode-sessions,opc-mail,
    #   kind=ast,
    #   comment=Queue one prepared body as a steer under the caller-chosen msg_ id and return the exact evidence read back. An idle-class prepared send checks the active-turn registry strictly before any input and refuses typed SEND_BUSY, so it never uses the legacy queue; stamp and mail_meta ride the prompt metadata. Never recomposes, never writes engine_once.,
    # ]
    def send_prepared(self, session: str, message: str, *, message_id: str, when: str, stamp: dict | None = None,
                      mail_meta: Mapping[str, Any] | None = None, resume: bool = False) -> Native:
        """Strictly pre-input idle check, then one steer-class prompt under ``message_id``; never the legacy queue."""
        import oc_client
        if when == "idle":
            ok, active = oc_client.oc_status()
            if not ok or session in active:
                return Native("refused", "busy: idle send waits for turn boundary", code=SEND_BUSY)
        meta = {}
        if stamp:
            meta["stamp"] = stamp
        if mail_meta is not None:
            meta["mail_meta"] = dict(mail_meta)
        code, item = oc_client.oc_prompt(session, message, delivery="steer", id=message_id,
                                         metadata=meta or None)
        if 400 <= code < 500:
            return Native("refused", f"OpenCode refused the prompt ({code}: {str(item)[:200]})")
        if code != 200:
            raise RuntimeError(f"OpenCode answered {code} to the prompt: {str(item)[:200]}")
        seen = self.look(session, message_id)
        if seen is None:
            return Native("uncertain", "admitted, and absent from the session's inbox and history: effects unknown, "
                                       "never replayed", consumed_state="unknown")
        return seen

    # @beacon[
    #   id=engine@OpenCodeAdapter.look,
    #   slice_labels=opc-engine,opc-opencode-sessions,opc-mail,
    #   kind=ast,
    #   comment=Read one exact msg_ id's admission (inbox pending · history delivered · missing) and, separately, whether the model consumed it: positive model output on a following assistant step before the next user input is consumed; an immediate zero-output provider.invalid-request / HTTP 400 step is not_consumed with its error as evidence, never consumed; an absent, unreadable or ambiguous following step (an ended session alone included) is unknown. Read-only: never sends, never fabricates consumption.,
    # ]
    def look(self, session: str, message_id: str) -> Native | None:
        """Query the exact id; admission is the state, model consumption its own ``consumed_state`` verdict."""
        import oc_client
        state, item = oc_client.prompt_evidence(session, message_id)
        if state == "missing":
            return None
        text = _opencode_text(item)
        if state == "pending":
            return Native("pending", "in the session's inbox", text, consumed_state="not_consumed")
        if state != "delivered":
            return Native("uncertain", f"unrecognised admission state {state!r}; never acknowledged", text,
                          consumed_state="unknown")
        try:   # the ordered history is where a following model step can be read
            rows = oc_client.oc_messages(session)
        except Exception:  # noqa: BLE001 — an unread history proves nothing about consumption
            return Native("delivered", "in session history; history unreadable, consumption unproved", text,
                          consumed_state="unknown")
        index = None
        if isinstance(rows, list):
            index = next((i for i, row in enumerate(rows)
                          if isinstance(row, dict) and row.get("id") == message_id), None)
        if index is None:
            return Native("delivered", "in session history; consumption unproved", text, consumed_state="unknown")
        assistants = []
        for row in rows[index + 1:]:
            if not isinstance(row, dict):
                continue
            if oc_client.msg_type(row) == "user":
                break
            if oc_client.msg_type(row) == "assistant":
                assistants.append(row)
        if any(_has_model_output(row) for row in assistants):
            return Native("delivered", "consumed by model step", text, consumed_state="consumed")
        if assistants:
            first = assistants[0]
            raw = first.get("error")
            error = oc_client.msg_error(first)
            searchable = " ".join(part for part in [
                error,
                str(raw.get("name") or "") if isinstance(raw, dict) else "",
                str(raw.get("code") or "") if isinstance(raw, dict) else "",
                str(raw.get("status") or "") if isinstance(raw, dict) else "",
            ] if part)
            if (re.search(r"provider\.invalid-request|\bhttp\s*400\b", searchable, re.IGNORECASE)
                    or (isinstance(raw, dict) and raw.get("status") == 400)):
                return Native("delivered", "history-present user input failed zero-output HTTP 400; not consumed",
                              text, consumed_state="not_consumed",
                              evidence={"error": (error or str(raw))[:300]})
        # No following step, an ambiguous failure, or an ended session: nothing proves either answer.
        return Native("delivered", "in session history; consumption unproved", text, consumed_state="unknown")


def _has_model_output(message: dict) -> bool:
    """Positive model processing: readable text or reasoning, a tool call, or output/reasoning tokens (never admission)."""
    import oc_client
    tokens = oc_client.msg_tokens(message)
    return bool(oc_client.msg_text(message).strip()) or bool(oc_client.msg_reasoning(message).strip()) \
        or bool(oc_client.msg_tools(message)) or tokens["output"] > 0 or tokens["reasoning"] > 0


def _opencode_text(item: dict | None) -> str | None:
    """The body OpenCode holds under the id, read as ``oc_ask`` reads a question back (``oc_client.msg_text``: an
    inbox payload or a history message's text), else its text parts (watch_coordination's reading); None when unread."""
    if not isinstance(item, dict):
        return None
    from oc_client import msg_text
    text = msg_text(item)
    if text:
        return text
    parts = [p.get("text", "") for p in item.get("content") or [] if isinstance(p, dict) and p.get("type") == "text"]
    return "".join(parts) if parts else None
