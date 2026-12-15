"""The shared tag filter travels through the actual standalone and pane proxy handlers."""
from __future__ import annotations

import http.client
import importlib.util
from pathlib import Path
import sys
import threading

PANE = Path(__file__).resolve().parents[1]
REPO = PANE.parent
for directory in (REPO / "scripts", REPO / "manager-v2", PANE):
    sys.path.insert(0, str(directory))

import server as pane_server


def test_shared_tag_filter_real_standalone_and_proxy_delivery(tmp_path, monkeypatch):
    """No fixture alias: both real handlers deliver the sole shared file, not a V2 copy."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    spec = importlib.util.spec_from_file_location("tag_filter_v2_server", REPO / "manager-v2" / "server.py")
    v2_server = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = v2_server
    spec.loader.exec_module(v2_server)
    upstream = v2_server.build_server(
        host="127.0.0.1", port=0, db_path=tmp_path / "v2.sqlite3", start_updater=False, quiet_logs=True,
    )
    pane = pane_server.ThreadingHTTPServer(("127.0.0.1", 0), pane_server.Handler)
    pane.remote_origin_policy = pane_server.RemoteOriginPolicy(None, None, None)
    pane.v2_base = f"http://127.0.0.1:{upstream.server_port}"
    threads = [threading.Thread(target=instance.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
               for instance in (upstream, pane)]
    for thread in threads:
        thread.start()
    try:
        expected = (PANE / "static" / "tag-filter.js").read_bytes()
        assert not (REPO / "manager-v2" / "static" / "tag-filter.js").exists()
        for instance, route in ((upstream, "/tag-filter.js"), (upstream, "/v2/tag-filter.js"),
                                (pane, "/v2/tag-filter.js")):
            connection = http.client.HTTPConnection("127.0.0.1", instance.server_port, timeout=5)
            try:
                connection.request("GET", route)
                response = connection.getresponse()
                assert response.status == 200, (route, response.status, response.read())
                assert "javascript" in response.getheader("Content-Type", "")
                assert response.read() == expected
            finally:
                connection.close()
        # Only this shared filename was registered, not the neighbouring View module.
        connection = http.client.HTTPConnection("127.0.0.1", pane.server_port, timeout=5)
        try:
            connection.request("GET", "/v2/item-tags.js")
            response = connection.getresponse()
            assert response.status == 404
            response.read()
        finally:
            connection.close()
    finally:
        for instance in (pane, upstream):
            instance.shutdown()
            instance.server_close()
        upstream.v2_reader.close()
        for thread in threads:
            thread.join(timeout=2)
        sys.modules.pop(spec.name, None)
