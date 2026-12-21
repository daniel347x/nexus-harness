"""Destination 2 single-job engine loop (`Keeper`, U4-P2): `Mail.step` under Dan's 1h `Type=notify` watchdog.

What a caller learns:
- `Keeper(store).run_pass(now)` executes one `Mail.step` pass, then reconciles catch-up through its bounded
  Room/systemd adapter outside SQLite. Every mutation runs in its own independent `Store.write`
  transaction; any raise rolls back alone, writes its traceback to stderr, and lands in `report["errors"]`.
- `Keeper(store).run(...)` arms capture (when provided), sends `READY=1` once from the main thread before the
  first pass, runs passes every `PASS_SECONDS`, sends `WATCHDOG=1` ONLY from the loop's own main thread and ONLY
  after a pass with zero errors (no skip list, no retry counter, no failure memory, no Python SIGTERM handler),
  and closes the store and exits 75 on `StaleBuildError`.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import os
from pathlib import Path
import socket
import sys
import threading
import time
import traceback
from typing import Any

import allocator_providers

from . import identity
from .msg.store import Mail
from .msg.worker import DEFAULT_HALT_LOCK
from .operations import schema as operations_schema
from .room import Room
from .state import CoreExtensions, FillerLoadError, StateRefused, process as state_process
from .store import StaleBuildError, Store
from .supervision import Deadlines, UnitNotices

PASS_SECONDS = 5.0


def sd_notify(payload: str, *, notify_socket: str | None = None) -> bool:
    """Send one `sd_notify` datagram (`READY=1` or `WATCHDOG=1`) to `NOTIFY_SOCKET`; no-op when unset."""
    addr = os.environ.get("NOTIFY_SOCKET") if notify_socket is None else notify_socket
    if not addr:
        return False
    target = "\0" + addr[1:] if addr.startswith("@") else addr
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(payload.encode("utf-8"), target)
    return True


def line(report: Mapping[str, Any]) -> str:
    """Format one pass report as a concise journal line."""
    parts: list[str] = [f"pass {report.get('pass', 0)}"]
    mail = report.get("mail") or {}
    settled = len(mail.get("settled") or ())
    returned = len(mail.get("returned") or ())
    launched = len(mail.get("launched") or ())
    settlers = len(mail.get("settlers_launched") or ())
    if settled:
        parts.append(f"settled={settled}")
    if returned:
        parts.append(f"returned={returned}")
    if launched:
        parts.append(f"launched={launched}")
    if settlers:
        parts.append(f"settlers={settlers}")
    errors = report.get("errors") or []
    if errors:
        parts.append(f"errors={len(errors)}: " + "; ".join(str(e) for e in errors[:3]))
    return " · ".join(parts)


# @beacon[
#   id=engine@Keeper,
#   slice_labels=opc-engine,opc-mail,
#   kind=ast,
#   comment=Destination 2 loop over Mail.step followed by bounded catch-up reconciliation outside SQLite. Loads the declared provider catalog, keeps no heartbeat, failure memory or skip list, and clears an open engine fault only after a zero-error pass. No second away retry algorithm or writer-history scan lives in Keeper.,
# ]
class Keeper:
    """Single-job Destination 2 engine loop driving `Mail.step` under systemd `Type=notify` supervision."""

    def __init__(
        self,
        store: Store,
        *,
        clock: Callable[[], float] = time.time,
        notify: Callable[[str], Any] = sd_notify,
        mail: Mail | None = None,
        halt_lock_path: Path | str = DEFAULT_HALT_LOCK,
        launch_unit: Callable[[list[str]], Any] | None = None,
        read_proc: Callable[..., str] = state_process.read_process,
        boot_id_path: Path = state_process.BOOT_ID_PATH,
        exts: CoreExtensions | None = None,
        catalog: Mapping[str, Any] | None = None,
        oc_sh: Path | str | None = None,
    ) -> None:
        self.store = store
        self.clock = clock
        self.notify = notify
        self.mail = mail if mail is not None else Mail(store, clock=clock)
        self.halt_lock_path = halt_lock_path
        self.launch_unit = launch_unit
        self.read_proc = read_proc
        self.boot_id_path = boot_id_path
        self.exts = exts
        self.catalog = allocator_providers.load_provider_data() if catalog is None else catalog
        self.oc_sh = oc_sh
        self.number = 0
        self.pass_started_at: float | None = None
        self.step_now: str | None = None

    # @beacon[
    #   id=engine@Keeper.run_pass,
    #   slice_labels=opc-engine,opc-mail,opc-away,
    #   kind=ast,
    #   comment=Run Mail, then bounded oc_away.reconcile_catch_up outside SQLite transactions. Reconciliation alone owns the exact current-revision M1 start predicate; no rich status scan, native I/O, clock or counter is copied into Keeper. Any error suppresses the clean-pass watchdog.,
    # ]
    def run_pass(self, now: float | None = None) -> dict[str, Any]:
        """Run Mail and bounded catch-up reconciliation without sd_notify; return their facts and errors."""
        ts = float(self.clock()) if now is None else float(now)
        start = time.monotonic()
        self.number += 1
        self.pass_started_at = ts
        self.step_now = "mail"
        try:
            summary = self.mail.step(
                now=ts,
                halt_lock_path=self.halt_lock_path,
                launch_unit=self.launch_unit,
                read_proc=self.read_proc,
                boot_id_path=self.boot_id_path,
                exts=self.exts,
                catalog=self.catalog,
                oc_sh=self.oc_sh,
            )
        finally:
            self.step_now = None
        errors = list(summary.get("errors") or [])
        self.step_now = "catch-up reconciliation"
        try:
            from oc_away import reconcile_catch_up
            catch_up = reconcile_catch_up(self.store, launch_unit=self.launch_unit)
            if not catch_up["ok"]:
                errors.append(f"catch-up reconciliation: {catch_up}")
        except StaleBuildError:
            raise
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            errors.append(f"catch-up reconciliation: {type(exc).__name__}: {exc}")
            catch_up = {"ok": False, "error": str(exc)}
        finally:
            self.step_now = None
        ended_at = ts + (time.monotonic() - start)
        if not errors:
            notice_ans = Room(self.store).unit_notice("system", "oc-engine.service")
            if not notice_ans.get("ok"):
                if notice_ans.get("code") != "not_found":
                    err_msg = (
                        f"supervision unit_notice read failed: "
                        f"{notice_ans.get('code')}: {notice_ans.get('message')}"
                    )
                    print(err_msg, file=sys.stderr, flush=True)
                    errors.append(err_msg)
            elif (notice_ans.get("data") or {}).get("meaning") == "fault":
                try:
                    with self.store.write(("state", "supervision")) as tx:
                        UnitNotices.completed_pass(
                            tx,
                            {
                                "manager": "system",
                                "unit": "oc-engine.service",
                                "meaning": "all_clear",
                                "reason": "completed_pass",
                                "source": "completed_pass",
                                "sender": "engine",
                                "invocation_id": os.environ.get("INVOCATION_ID") or None,
                                "observed_at": ended_at,
                            },
                        )
                except StaleBuildError:
                    raise
                except Exception as exc:  # noqa: BLE001 — fail loud and suppress WATCHDOG=1
                    traceback.print_exc(file=sys.stderr)
                    errors.append(f"completed_pass: {type(exc).__name__}: {exc}")
        return {
            "pass": self.number,
            "started_at": ts,
            "ended_at": ended_at,
            "mail": summary,
            "catch_up": catch_up,
            "errors": errors,
        }

    # @beacon[
    #   id=engine@Keeper.run,
    #   slice_labels=opc-engine,opc-mail,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Main-thread loop for oc-engine.service (U4-P2 + [ap:2NMN5L] rev 3 + [ap:0PMKJE] rev 2): arms capture, runs idempotent operations_schema.ensure(self.store) and one finite F5 startup adoption (Deadlines.adopt_covered_reports via self.exts or load_extension_fillers -> context_for('F5'), propagating missing-binding/read failures) before sending READY=1 once, then runs the unchanged Mail.step pass cadence every PASS_SECONDS with main-thread WATCHDOG=1 on zero-error passes, no SIGTERM handler, and exit 75 on StaleBuildError.,
    # ]
    def run(
        self,
        *,
        passes: int | None = None,
        sleep: Callable[[float], Any] = time.sleep,
        out: Callable[[str], Any] | None = None,
        arm_capture: Callable[[], Any] | None = None,
    ) -> None:
        """Run idempotent operations ensure and finite F5 startup adoption before `READY=1`, then `Mail.step` passes."""
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Keeper.run must execute on the main thread")
        try:
            if arm_capture is not None:
                arm_capture()
            operations_schema.ensure(self.store)
            if self.exts is not None:
                startup_exts = self.exts
            else:
                try:
                    startup_exts = identity.load_extension_fillers()
                except FillerLoadError as exc:
                    if exc.piece == "F5":
                        raise StateRefused(
                            "required_piece_missing:F5",
                            f"required filler F5 failed to load for startup adoption: {exc.message}",
                            details={"piece": "F5", "interface": "adopt_covered_reports"},
                        ) from None
                    raise
            f5_ctx = startup_exts.context_for("F5")
            if f5_ctx is None:
                raise StateRefused(
                    "required_piece_missing:F5",
                    "required F5 BoundFillerContext is not bound in CoreExtensions for startup adoption",
                    details={"piece": "F5", "interface": "adopt_covered_reports"},
                )
            Deadlines.adopt_covered_reports(
                self.store,
                ctx=f5_ctx,
                now=float(self.clock()),
            )
            self.notify("READY=1")
            done = 0
            while passes is None or done < passes:
                began = time.monotonic()
                report = self.run_pass()
                done += 1
                if not report["errors"] and threading.current_thread() is threading.main_thread():
                    self.notify("WATCHDOG=1")
                mail = report["mail"]
                moved = bool(
                    mail.get("settled")
                    or mail.get("returned")
                    or mail.get("launched")
                    or mail.get("settlers_launched")
                    or report["errors"]
                )
                if out is not None and moved:
                    out(line(report))
                if passes is None or done < passes:
                    sleep(max(0.0, PASS_SECONDS - (time.monotonic() - began)))
        except StaleBuildError as error:
            try:
                self.store.close()
            except Exception:  # noqa: BLE001 — closing is a courtesy before exit 75
                pass
            print(f"oc-engine keeper stops: {error}", file=sys.stderr, flush=True)
            raise SystemExit(75) from None

    def capture_context(self) -> dict[str, Any]:
        """Plain-attribute snapshot read by `engine.capture` on SIGUSR2 (zero locks)."""
        return {
            "pass": self.number,
            "pass_started_at": self.pass_started_at,
            "step": self.step_now,
        }
