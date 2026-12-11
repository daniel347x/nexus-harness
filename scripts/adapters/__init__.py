"""Offline OS probe adapters (pure stdlib) shared by backup decisions, backup vault and the daily census.

`os_probes` owns the multi-caller `/proc` and Chromium `SingletonLock` probes and delegates every PID liveness
question to `scripts/proc_witness.py`, so no second `/proc/<pid>/stat` parser and no `os.kill(pid, 0)` exists.
Single-caller three-line helpers stay in their one caller (`backup/vault.py`).
"""
from __future__ import annotations
