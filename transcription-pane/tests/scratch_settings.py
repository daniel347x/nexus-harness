"""Install a scratch Library and WSL lock home before any pane project import."""
import atexit
import json
import os
from pathlib import Path
import shutil
import tempfile


if 'OC_SESSION_HISTORY_CONFIG' not in os.environ:
    Path('/tmp/opencode').mkdir(parents=True, exist_ok=True)
    _root = Path(tempfile.mkdtemp(prefix='u4-pane-', dir='/tmp/opencode'))
    _config = _root / 'history.json'
    _config.write_text(json.dumps({
        'library_dir': str(_root / 'library'),
        'lock_dir': str(_root / 'locks'),
        'archive_path': str(_root / 'archive.sqlite3'),
        'export_dir': str(_root / 'exports'),
    }), encoding='utf-8')
    os.environ['OC_SESSION_HISTORY_CONFIG'] = str(_config)
    atexit.register(shutil.rmtree, _root, ignore_errors=True)
