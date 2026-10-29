"""Small Manager notifications; detailed evidence stays in the existing local records."""
from .restart_state import public_value


MAX_NOTICE_BYTES = 4096


def _clip(text, limit):
    encoded = text.encode('utf-8')
    if len(encoded) <= limit:
        return text
    return encoded[:limit - 3].decode('utf-8', errors='ignore') + '…'


def notice_value(value, limit=160):
    """One capped scalar, never str/repr/JSON of a receipt, session map or list."""
    if value is None:
        return 'unknown'
    if not isinstance(value, (str, int, float, bool)):
        return 'details retained locally'
    return _clip(' '.join(str(public_value(value)).split()), limit)


def bounded_notice(text, *, footer=''):
    """Hard UTF-8 ceiling, reserving the status/recovery pointers before cropping prose."""
    footer = _clip(footer, MAX_NOTICE_BYTES // 2)
    tail = '\n\n' + footer if footer else ''
    return _clip(text, MAX_NOTICE_BYTES - len(tail.encode('utf-8'))) + tail
