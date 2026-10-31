"""One JSON read, preservation, publication and WSL-lock discipline for mark stores."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile


# @beacon[
#   id=mark_files@read_document,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Classifies a fresh JSON read as absent/ok/unreadable/unparseable; mutations fail on I/O errors and preserve unparseable bytes before using empty state.,
# ]
def read_document(path):
    """Return (state, data, error); valid JSON of any type is an ok read."""
    try:
        text = Path(path).read_text(encoding='utf-8')
    except FileNotFoundError:
        return 'absent', None, None
    except OSError as error:
        return 'unreadable', None, error
    except UnicodeError as error:
        return 'unparseable', None, error
    try:
        return 'ok', json.loads(text), None
    except ValueError as error:
        return 'unparseable', None, error


def preserve_unreadable(path):
    """Keep unparseable bytes beside their file, reporting a failed copy without blocking."""
    path = Path(path)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    saved = path.with_name(path.name + '.unreadable-' + stamp)
    try:
        data = path.read_bytes()
        with saved.open('xb') as stream:
            stream.write(data)
        return saved
    except OSError as error:
        print(f'Could not preserve {path} as {saved}: {error}', file=sys.stderr)
        return None


# @beacon[
#   id=mark_files@publish,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Publishes document bytes by same-folder hidden temp plus fsync/replace/read-back; never chmods a Library folder and tolerates DrvFs fchmod failure.,
# ]
def publish(path, data: bytes):
    """Atomically publish and verify exact bytes; E: mode bits are not asserted."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            try:
                os.fchmod(stream.fileno(), 0o600)
            except OSError:
                pass
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if path.read_bytes() != data:
            raise OSError(f'{path}: read-back differs from published bytes')
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


@contextmanager
def locked(lock_path):
    """Hold an exclusive flock at the loader's WSL path, never beside Library data."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path.parent.chmod(0o700)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)
