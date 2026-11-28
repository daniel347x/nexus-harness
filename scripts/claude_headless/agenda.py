"""The agenda (contract rev 1 §9; line E): ``schedule(kind, sid, rid, due_at)``, ``cancel(kind, sid, rid)``,
``due(now, limit)`` over table ``agenda``; every clock pass reads ``due(now)`` and live sessions only. K0: empty.

``attach(host)`` answers None or an object; it may register in ``host.serve_parts`` and ``host.health_parts``.
"""


def attach(host):
    """K0: nothing attached (line E writes this module)."""
    return None
