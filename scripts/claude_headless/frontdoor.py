"""The front door (contract rev 1 §6; line B): one public socket; a Reader verb's connection is handed to the
Reader. K0: empty.

Hook shape the core calls (``Host.connection``, right after the first packet is read): ``attach(host)`` answers
None or an object whose ``take(packet, reader, writer)`` answers True when it took the connection (handed off or
answered; the core then returns without dispatching) and False to let the core dispatch as today. It never awaits
the Reader.
"""


def attach(host):
    """K0: nothing attached (line B writes this module)."""
    return None
