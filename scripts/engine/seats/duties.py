"""The closed list of duty kinds (spec [ap:D0GOY0] §11.1, §13): a role's declaration names only these kinds, and an
unknown kind refuses to load, loudly (P7's closed-list rule). Each kind's own keys, besides ``name`` and ``kind``:

- ``wake``   deliver a fixed ``text`` to the holder when due, ``every`` so often (the holder's ``done`` may set the next).
- ``nudge``  re-deliver to the holder while its queue holds work older than ``after``.
- ``batch``  the inbox's batch (§13.3); its window comes from the delivery table (§17).

S-B gives each kind its step in the keeper's pass; a new kind is code, and the only code a new standing seat may need.
"""
KINDS = ("wake", "nudge", "batch")
KEYS = {"wake": ("every", "text"), "nudge": ("after",), "batch": ()}   # each kind's keys; every one is required
DURATIONS = ("every", "after")                                         # keys written as durations ("50m")
