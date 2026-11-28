"""What the core's one thread spends its time on: per-verb counters and the slow-step recorder (contract rev 1
§6 ``verbs``/``slow_steps``; line F). K0: empty.

Hook shape the core calls (``Host.connection``): ``attach(host)`` answers None or an object with ``begin(packet)``
(a token, just before dispatch), ``end(token, reply_bytes, ok)`` (after the reply is written; ``reply_bytes`` None
when it could not be written) and ``release()`` (the connection ending). It may append to ``host.health_parts``
and ``host.serve_parts``.
"""


def attach(host):
    """K0: nothing attached (line F writes this module)."""
    return None
