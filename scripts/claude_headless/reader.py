"""The Reader process (contract rev 1 §6; line B): forked from the core's own code, read-only, bounded. K0:
empty.

``attach(host)`` answers None or an object; it registers what it needs in ``host.serve_parts`` (started and stopped
with ``Host.serve``) and ``host.health_parts`` (merged into ``health``).
"""


def attach(host):
    """K0: nothing attached (line B writes this module)."""
    return None
