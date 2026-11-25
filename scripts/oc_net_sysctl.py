#!/usr/bin/env python3
"""oc.sh net_sysctl — the WSL kernel network setting the harness relies on, kept as one sysctl drop-in.

One setting today: ``net.ipv4.tcp_retries2 = 8`` (the Linux default is 15). It bounds how long the kernel keeps
retransmitting data the far end never acknowledges before it fails the connection (ETIMEDOUT): about 100–205 s
instead of 15–17 minutes. A request written into a connection that died in the network (the 2026-11-25 freeze,
[ap:RFHBJ5]) then fails in about two minutes and its owner retries on a fresh connection: Claude Code at once,
the payload proxy before any byte is relayed. A live far end acknowledges every segment within a round trip
whatever its model is doing, so a silent or slow model, a long stream and a slow reader are never cut; only data
that is never acknowledged counts. The disposable proof and the review: [ap:OKUCEJ].

  --install    write /etc/sysctl.d/90-opencode-companion-net.conf when its text differs (sudo -n), apply it
               (sysctl -p on that one file) and check the live value; says "unchanged" when both are in place
  --status     say whether the drop-in and the live value are in place (exit 1 when either is not)
  --uninstall  remove the drop-in and put the kernel default (15) back live

systemd-sysctl applies the drop-in at every WSL boot; --install applies it now. Nothing restarts.
"""
import argparse
import subprocess
import sys
from pathlib import Path

DROPIN = Path("/etc/sysctl.d/90-opencode-companion-net.conf")
PROC_SYS = Path("/proc/sys")
SETTINGS = {"net.ipv4.tcp_retries2": "8"}
KERNEL_DEFAULTS = {"net.ipv4.tcp_retries2": "15"}


def render():
    """The drop-in's exact text: what each value does and where it is explained, then the values."""
    return ("# Written by `oc.sh net_sysctl --install` (opencode-companion); edit the script, not this file.\n"
            "# tcp_retries2 = 8: data the far end never acknowledges fails the connection after about 100-205 s\n"
            "# instead of 15-17 min, so a request sent into a dead connection is retried in about two minutes.\n"
            "# A live peer acknowledges within a round trip, so silent models and long streams are never cut.\n"
            "# Why and the proof: Workflowy [ap:OKUCEJ] (the 2026-11-25 freeze, [ap:RFHBJ5]).\n"
            + "".join(f"{key} = {value}\n" for key, value in SETTINGS.items()))


def live(key, proc_sys=PROC_SYS):
    """The kernel's current value of one sysctl key, read from /proc/sys (no privilege needed)."""
    return (proc_sys / key.replace(".", "/")).read_text(encoding="utf-8").strip()


def sudo(*command, input_text=None):
    """One non-interactive sudo call (Dan's passwordless rule); a refusal names the command and stops."""
    done = subprocess.run(["sudo", "-n", *command], input=input_text, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout or '').strip()[:300]}")
    return done.stdout


def drift(dropin=DROPIN, proc_sys=PROC_SYS):
    """What is not in place: (file_ok, [(key, live, wanted), ...] for every live value that differs)."""
    file_ok = dropin.exists() and dropin.read_text(encoding="utf-8") == render()
    off = [(key, live(key, proc_sys), value) for key, value in SETTINGS.items() if live(key, proc_sys) != value]
    return file_ok, off


# @beacon[
#   id=oc-net-sysctl@install,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh net_sysctl --install: writes the one sysctl drop-in (net.ipv4.tcp_retries2 = 8, so data a dead far end never acknowledges fails the connection in about two minutes, not 15-17) through sudo -n only when its text differs, applies that one file with sysctl -p, re-reads /proc/sys and fails loudly on a mismatch; "unchanged" (no sudo at all) when the file and the live value are already in place.,
# ]
def install(dropin=DROPIN, proc_sys=PROC_SYS, run=sudo, out=print):
    """Idempotent install: write the drop-in when it differs, apply it when anything differs, verify live."""
    file_ok, off = drift(dropin, proc_sys)
    if file_ok and not off:
        out(f"unchanged: {dropin} in place; " + ", ".join(f"{k} = {live(k, proc_sys)}" for k in SETTINGS))
        return 0
    if not file_ok:
        run("tee", str(dropin), input_text=render())
        run("chmod", "0644", str(dropin))
        out(f"installed {dropin}")
    applied = run("sysctl", "-p", str(dropin))
    out((applied or "").strip())
    _, still = drift(dropin, proc_sys)
    if still:
        raise RuntimeError("the live value did not take: " + ", ".join(f"{k} = {v} (wanted {w})" for k, v, w in still))
    out("live: " + ", ".join(f"{k} = {live(k, proc_sys)}" for k in SETTINGS))
    return 0


def status(dropin=DROPIN, proc_sys=PROC_SYS, out=print):
    """Report the drop-in and the live values; exit 1 when either is not in place."""
    file_ok, off = drift(dropin, proc_sys)
    out(f"drop-in {dropin}: " + ("in place" if file_ok else "MISSING or different (run: oc.sh net_sysctl --install)"))
    for key, value in SETTINGS.items():
        now = live(key, proc_sys)
        out(f"{key} = {now}" + ("" if now == value else f"  (wanted {value}: run oc.sh net_sysctl --install)"))
    return 0 if file_ok and not off else 1


def uninstall(dropin=DROPIN, proc_sys=PROC_SYS, run=sudo, out=print):
    """Remove the drop-in and restore the kernel defaults live (the rollback)."""
    if dropin.exists():
        run("rm", "-f", str(dropin))
        out(f"removed {dropin}")
    for key, value in KERNEL_DEFAULTS.items():
        if live(key, proc_sys) != value:
            run("sysctl", "-w", f"{key}={value}")
        out(f"{key} = {live(key, proc_sys)}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--install", action="store_true", help="write and apply the drop-in (sudo -n; idempotent)")
    mode.add_argument("--status", action="store_true", help="is the drop-in and its live value in place (exit 1 if not)")
    mode.add_argument("--uninstall", action="store_true", help="remove the drop-in and restore the kernel default live")
    args = ap.parse_args(argv)
    try:
        if args.install:
            return install()
        if args.uninstall:
            return uninstall()
        return status()
    except RuntimeError as e:
        print(f"net_sysctl: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
