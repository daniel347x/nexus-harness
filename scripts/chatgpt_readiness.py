"""Native ChatGPT activation -> available catalogs -> one exact-model turn, with rollback.

Only public integration/model/session APIs are read. Credential.activate is the native
selection writer; this module never reads a credential value or owns OAuth renewal.
Catalogs are Location-local, not a fleet-wide switch barrier. We check the service
default, probe folder and the running-session Locations observed for this operation.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import math
import os
import time
from urllib.parse import quote, urlencode
import uuid

import chatgpt_accounts as accounts
import oc_client

MODEL = {"providerID": "openai", "id": "gpt-6.2-sol-fast", "variant": "low"}
MODEL_NAME = "openai/gpt-6.2-sol-fast"
PROBE_DIRECTORY = "/tmp"
CATALOG_TIMEOUT = 30.0
PROBE_TIMEOUT = 180.0
SCOPE = "observed running/default/probe Locations; not an atomic fleet switch"


class ReadinessError(RuntimeError):
    """A plain, credential-free readiness failure."""


class SelectionChanged(ReadinessError):
    """Selection does not match the requested login; never label another login as our proof."""


def positive_seconds(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("timeouts must be finite positive seconds")
    return value


@contextmanager
def switch_lock(path=None):
    """Serialize this command and the pane's activation/probe/rollback, not running work.

    Native CLI activation has no CAS and does not take this lock. Public readbacks
    detect an observed external change; no wrapper can make that boundary atomic.
    """
    path = path or accounts.state_dir() / "chatgpt-ready.lock"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


class ChatGptReadiness:
    """Shared bounded verifier and switch-back owner for CLI and Manager App."""

    def __init__(self, *, call=None, inventory=None, activate=None, clock=time.monotonic,
                 sleep=time.sleep, directory=PROBE_DIRECTORY, timeout=CATALOG_TIMEOUT,
                 probe_timeout=PROBE_TIMEOUT, lock_path=None, verify=None):
        self.call = call or oc_client.oc_call
        self.inventory = inventory or (lambda: accounts.native_inventory(get=self._get, timeout=5))
        self.injected_inventory = inventory
        self.activate = activate or self._activate
        self.clock, self.sleep = clock, sleep
        self.directory = os.path.abspath(directory)
        self.timeout, self.probe_timeout = positive_seconds(timeout), positive_seconds(probe_timeout)
        self.lock_path = lock_path
        self.verify_login = verify or self.verify

    def _get(self, path, timeout=10):
        return self.call("GET", path, timeout=timeout)

    def _activate(self, credential_id):
        self.call("POST", "/api/credential/" + quote(credential_id, safe="") + "/activate", timeout=15)

    def _remaining(self, deadline, stage):
        left = deadline - self.clock()
        if left <= 0:
            raise ReadinessError(stage)
        return min(5.0, left)

    def _active(self, credential_id=None, deadline=None, stage="active-login read timed out"):
        native = (accounts.native_inventory(get=self._get, timeout=self._remaining(deadline, stage))
                  if deadline is not None and self.injected_inventory is None else self.inventory())
        active = native["active"]
        if not active.get("known"):
            raise ReadinessError("active login could not be read")
        if credential_id is not None and active["credential_id"] != credential_id:
            raise SelectionChanged("the requested login is not currently active")
        return active

    def _locations(self, deadline):
        """Certify the working set, not unused/possibly GPT-disabled loaded Locations.

        /api/debug/location also lists idle graphs. They settle independently and are
        deliberately not claimed here; checking unrelated idle configurations must
        not prevent switching the Locations actually running work.
        """
        stage = f"Location discovery did not finish within {self.timeout:g} s"
        default = self._get("/api/location", timeout=self._remaining(deadline, stage))
        if not isinstance(default, dict) or not isinstance(default.get("directory"), str):
            raise ReadinessError("OpenCode returned an unexpected default Location")
        directories = {self.directory, default["directory"]}
        running = self._get("/api/session/active", timeout=self._remaining(deadline, stage))
        if not isinstance(running, dict):
            raise ReadinessError("OpenCode returned an unexpected running-session inventory")
        for sid in running:
            try:
                session = self._get("/api/session/" + quote(sid, safe=""),
                                    timeout=self._remaining(deadline, stage))
            except oc_client.OpenCodeError as error:
                if error.status == 404:  # a session that finished and was deleted during discovery
                    continue
                raise
            directory = (session.get("location") or {}).get("directory") if isinstance(session, dict) else None
            if not isinstance(directory, str) or not directory:
                raise ReadinessError("a running session's Location could not be read")
            directories.add(directory)
        return sorted(directories)

    # @beacon[
    #   id=chatgpt-ready@wait_catalogs,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Polls the public available model API in each observed Location while matching the active credential; provider snapshots reread native selection and exclude the previous account's source. No timing or log-based success.,
    # ]
    def wait_catalogs(self, credential_id, directories, deadline):
        """Availability is substantive: Model.available rereads Provider.snapshot -> credentials.all."""
        stage = f"catalogs did not become ready within {self.timeout:g} s"
        pending = list(directories)
        while True:
            self._active(credential_id, deadline, stage)
            pending = []
            for directory in directories:
                try:
                    models = self._get("/api/model?" + urlencode({"location[directory]": directory}),
                                       timeout=self._remaining(deadline, stage))
                    if not isinstance(models, list) or any(not isinstance(m, dict) for m in models):
                        raise ReadinessError("OpenCode returned an unexpected available-model catalog")
                    if not any(m.get("providerID") == MODEL["providerID"] and m.get("id") == MODEL["id"]
                               and m.get("enabled") is True for m in models):
                        pending.append(directory)
                except ReadinessError:
                    raise
                except Exception:
                    # A transient service/read failure is not readiness. Bound the next read by the SAME deadline.
                    pending.append(directory)
            self._active(credential_id, deadline, stage)
            if not pending:
                return
            self.sleep(min(0.5, self._remaining(deadline, stage)))

    # @beacon[
    #   id=chatgpt-ready@probe,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Runs one named low-effort exact Sol Fast turn through the live service/proxy; requires successful idle plus exact OK and matching model with no tools/errors. Attempts exact owned-session deletion on every exit and reports cleanup failure without undoing a working login.,
    # ]
    def probe(self, credential_id):
        """One named model/prompt, no title turn; returns a cleanup warning if deletion fails."""
        deadline = self.clock() + self.probe_timeout
        stage = f"the exact-model probe did not finish within {self.probe_timeout:g} s"
        # Native session IDs accept a ses_ prefix and alphanumerics. A caller-known ID
        # permits exact cleanup even when the create reply is lost; never retry create/send.
        sid = "ses_" + uuid.uuid4().hex
        path = "/api/session/" + sid
        problem = None
        cleanup_warning = None
        try:
            self._active(credential_id, deadline, stage)
            session = self.call("POST", "/api/session", {
                "id": sid, "title": "ChatGPT account readiness probe", "agent": "build",
                "model": MODEL, "location": {"directory": self.directory},
                # OpenCode 2's session rule shape is {action, resource, effect}; the 1.x
                # {permission, pattern, action} shape is refused with HTTP 400.
                "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
            }, timeout=self._remaining(deadline, stage))
            if not isinstance(session, dict) or session.get("id") != sid:
                raise ReadinessError("OpenCode did not confirm the named probe session")
            self.call("POST", path + "/prompt", {"text": "Reply with exactly: OK"},
                      timeout=self._remaining(deadline, stage))
            while True:
                self._active(credential_id, deadline, stage)
                session = self._get(path, timeout=self._remaining(deadline, stage))
                outcome = session.get("outcome")
                if outcome in ("failed", "interrupted"):
                    raise ReadinessError("the exact-model probe failed")
                if outcome == "succeeded" and (session.get("time") or {}).get("idle"):
                    break
                self.sleep(min(0.25, self._remaining(deadline, stage)))
            messages = self._get(path + "/message?" + urlencode({"order": "asc", "limit": 20}),
                                 timeout=self._remaining(deadline, stage))
            # oc_call unwraps this route's data array. This fresh session has exactly one prompt.
            if not isinstance(messages, list):
                raise ReadinessError("OpenCode returned unexpected probe messages")
            assistants = [m for m in messages if m.get("type") == "assistant"]
            if len(assistants) != 1:
                raise ReadinessError("the exact-model probe did not produce one answer")
            answer = assistants[0]
            model = answer.get("model") or {}
            content = answer.get("content") or []
            text = "".join(c.get("text", "") for c in content if c.get("type") == "text")
            if (model.get("providerID") != MODEL["providerID"] or model.get("id") != MODEL["id"]
                    or answer.get("error") or answer.get("finish") != "stop"
                    or any(c.get("type") == "tool" for c in content) or text.strip() != "OK"):
                raise ReadinessError("the exact-model probe did not answer exactly OK successfully")
            self._active(credential_id, deadline, stage)
        except (Exception, KeyboardInterrupt) as error:
            problem = error if isinstance(error, ReadinessError) else ReadinessError(
                "probe interrupted" if isinstance(error, KeyboardInterrupt) else
                "exact-model probe failed (" + accounts._error_name(error) + ")")
        finally:
            try:
                # Native removal cancels this session's runner and background title work.
                self.call("DELETE", path, timeout=5)
            except oc_client.OpenCodeError as error:
                if error.status != 404:
                    cleanup_warning = f"Probe cleanup failed; remove only {sid}."
            except Exception:
                cleanup_warning = f"Probe cleanup unavailable; remove only {sid}."
        if problem:
            if cleanup_warning:
                raise ReadinessError(f"{problem}; {cleanup_warning}")
            raise problem
        return cleanup_warning

    def verify(self, credential_id, *, probe=True):
        deadline = self.clock() + self.timeout
        directories = self._locations(deadline)
        self.wait_catalogs(credential_id, directories, deadline)
        cleanup_warning = None
        if probe:
            cleanup_warning = self.probe(credential_id)
            # Recheck after the turn, including Locations whose workers started while we waited.
            deadline = self.clock() + self.timeout
            directories = sorted(set(directories) | set(self._locations(deadline)))
            self.wait_catalogs(credential_id, directories, deadline)
        return {"credential_id": credential_id, "model": MODEL_NAME, "answer": "OK" if probe else None,
                "locations": directories, "scope": SCOPE, "probed": probe, "cleanupWarning": cleanup_warning}

    def check(self):
        """Read-only catalog check. Never claims a successful login turn without executing one."""
        active = self._active()
        proof = self.verify(active["credential_id"], probe=False)
        return {"ok": True, "active": active, "proof": proof}

    # @beacon[
    #   id=chatgpt-ready@use,
    #   slice_labels=opc-basic,opc-pane,
    #   kind=ast,
    #   comment=Serializes native activation with catalog/exact-model verification and verified switch-back on failure for CLI and pane; saved selection is public truth, quota never gates. External native changes remain non-atomic and are disclosed.,
    # ]
    def use(self, credential_id, *, label=None, expected_active_id=None, before_activate=None):
        """Select and prove, or restore and prove the prior login; nonzero even on good restoration."""
        with switch_lock(self.lock_path):
            native = self.inventory()
            previous = native["active"]
            target = next((row for row in native["accounts"] if row["id"] == credential_id), None)
            if not native["available"] or target is None:
                return {"ok": False, "phase": "failed", "attempted": False,
                        "detail": (native.get("error") or "That credential is no longer a saved OpenAI connection") + "; nothing was selected."}
            if not previous.get("known"):
                return {"ok": False, "phase": "failed", "attempted": False,
                        "detail": "The current login could not be read, so switch-back cannot be retained; nothing was selected."}
            old_id = previous["credential_id"]
            if expected_active_id is not None and expected_active_id != old_id and old_id != credential_id:
                return {"ok": False, "phase": "conflict", "attempted": False,
                        "detail": "The active OpenAI login changed since this view; nothing was selected."}
            label = label or target["label"]
            old_label = self._label(old_id, previous["credential_label"])
            attempted = old_id != credential_id
            native_problem = None
            try:
                if attempted:
                    if before_activate:
                        before_activate(previous, label)
                    try:
                        self.activate(credential_id)
                    except Exception as error:
                        # A lost reply can still have committed. Read and prove, never replay activation.
                        native_problem = accounts._error_name(error)
                self._active(credential_id)
                proof = self.verify_login(credential_id)
                return {"ok": True, "phase": "confirmed", "attempted": attempted,
                        "fromCredentialId": old_id, "label": label, "proof": proof, "nativeProblem": native_problem,
                        "detail": f"{label} ready: {MODEL_NAME} answered OK; catalogs ready in {len(proof['locations'])} observed Locations (not an atomic fleet switch)." +
                                  (" " + proof['cleanupWarning'] if proof.get('cleanupWarning') else "")}
            except (Exception, KeyboardInterrupt) as error:
                reason = (str(error) if isinstance(error, ReadinessError) else
                          "interrupted" if isinstance(error, KeyboardInterrupt) else
                          "verification failed (" + accounts._error_name(error) + ")")
            result = {"ok": False, "phase": "failed", "attempted": attempted,
                      "fromCredentialId": old_id, "nativeProblem": native_problem, "error": reason}
            if native_problem:
                reason = f"native activation returned {native_problem}; {reason}"
            prefix = f"{label}'s login was not verified: {reason}"
            if not attempted:
                return {**result, "detail": prefix + "; it was already active, so no other login was restored."}
            try:
                try:
                    current = self.inventory()["active"]
                except Exception:
                    current = {"known": False}
                if current.get("known") and current["credential_id"] not in (old_id, credential_id):
                    return {**result, "phase": "changed", "detail": prefix +
                            "; another native caller selected a different login; that selection was left alone."}
                # This is a requested rollback, not an automatic account rotation.
                try:
                    self.activate(old_id)
                except Exception:
                    pass  # reconcile a lost rollback reply by the same readback/catalog/turn proof
                self._active(old_id)
                proof = self.verify_login(old_id)
                return {**result, "restored": True, "rollbackProof": proof,
                        "detail": prefix + f"; switched back to {old_label}, which answered OK." +
                                  (" " + proof['cleanupWarning'] if proof.get('cleanupWarning') else "")}
            except Exception as error:
                reason = str(error) if isinstance(error, ReadinessError) else accounts._error_name(error)
                try:
                    active = self.inventory()["active"]
                except Exception:
                    active = {"known": False, "credential_id": None, "credential_label": None}
                who = self._label(active.get("credential_id"), active.get("credential_label") or "unknown")
                return {**result, "phase": "failed" if active.get("known") else "uncertain",
                        "restored": False, "activeAtFinish": active,
                        "detail": prefix + f"; switch-back to {old_label} was NOT verified ({reason}); active login: {who}."}

    @staticmethod
    def _label(credential_id, fallback):
        try:
            registry = accounts.load_registry() or {}
            return next((a.label for a in registry.values() if a.credential_id == credential_id), fallback)
        except accounts.RegistryError:
            return fallback
