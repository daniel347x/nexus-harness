"""The engine: the Engine Room's standing work as a few deep modules on one store, one door and one loop.

Contract: spec [ap:D0GOY0] (rev 1, LOCKED), Part A. Its modules and what a caller learns of each:

- ``engine.store`` · the one store (§3): one SQLite file, every module writing only its own tables, once-only acts.
- ``engine.door`` · the one door into a session (§4): an exact, once-only send to a Claude or OpenCode session.
- ``engine.seats`` · the standing seats core (§6, §11–§16): who holds each standing role; only a handover changes it.
- The keeper (§5) and unit 2's Meta (§7) and Switchboard (§8) join this package later, on the same store and door.

Rules every module keeps (§9): Seats imports the Store and the Door only; nothing outside this package opens the
store's file; no module keeps a second store, a second loop or a second exactly-once send.
"""
