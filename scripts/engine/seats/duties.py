"""The closed list of duty kinds (spec [ap:D0GOY0] §11.1, §13): a role's declaration names only these kinds, and an
unknown kind refuses to load, loudly (P7's closed-list rule). Each kind's own keys, besides ``name`` and ``kind``:

- ``wake``   deliver a fixed ``text`` to the holder when due, ``every`` so often (the holder's ``done`` may set the next).
- ``nudge``  re-deliver to the holder while its queue holds work older than ``after`` (``gates_coverage = false``
  keeps that backlog out of the role's coverage reading: the watch's items are a queue, not its check-in).
- ``batch``  the inbox's batch (§13.3); its window comes from the delivery table (§17).

Each kind's step is the keeper's registry (``step(kind)``): one call per pass and per declared duty,
``step(seats, role, duty, *, now, **world) → what it did, or None``. A new kind is code, and the only code a new
standing seat may need: one more name here, its keys, and its step.
"""
KINDS = ("wake", "nudge", "batch")
KEYS = {"wake": ("every", "text"), "nudge": ("after",), "batch": ()}   # each kind's keys; every one is required
OPTIONAL = {"nudge": ("gates_coverage",)}                              # optional per-kind keys; absent kinds have ()
DURATIONS = ("every", "after")                                         # keys written as durations ("50m")


# @beacon[
#   id=engine-seats@duty_step,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The keeper's duty-kind registry (§11.1, §13): each closed kind's one step per pass, called as step(seats, role, duty, now=…): wake and nudge are the role clock's (clock.wake, clock.nudge: the holder now, once per due time), batch is the inbox's state machine (batch.advance). A new kind of duty is one entry here; a new standing seat with wake and nudge duties needs no code.,
# ]
def step(kind: str):
    """The step for one duty kind (imported when asked, so the declaration loader stays light)."""
    if kind not in KINDS:
        raise ValueError(f"unknown duty kind {kind!r} (the closed list: {', '.join(KINDS)})")
    from . import batch, clock
    return {"wake": clock.wake, "nudge": clock.nudge, "batch": batch.advance}[kind]
