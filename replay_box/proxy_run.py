"""Run the box's private payload proxy (the kit's copy of proxy/oc_payload_proxy.py at bc8638d9), unchanged, on the
box's own 127.0.0.1:4097, recording every OpenAI /v1/responses body exactly as OpenCode sent it (before the proxy's
own transform) into --capture/NNNN.json. With --capture-only the OpenAI route points at a closed port or a local
fixture, so the first-request diff needs no model call. Option 3 proof runs also close the other provider routes. With
--bearer-file, every api.openai.com request carries the box grant's current token (replay_box/login.py).
Option 3 may substitute its static Go key or play the original opening tool call in offline capture mode.
"""
from __future__ import annotations

import argparse
import importlib.util
import itertools
import sys
import threading
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="proxy_run")
    ap.add_argument("--proxy-dir", required=True)
    ap.add_argument("--capture", required=True)
    ap.add_argument("--capture-only", action="store_true")
    ap.add_argument("--all-offline", action="store_true", help="close the other routes during an Option 3 proof")
    ap.add_argument("--port", default="4097")
    ap.add_argument("--bearer-file", help="the refresher's current token, sent on every api.openai.com request")
    ap.add_argument("--go-key-file", help="Option 3's static key, used only for OpenCode Go")
    ap.add_argument("--opening-fixture", help="Option 3's archived first tool call, only for capture without upstream")
    a, rest = ap.parse_known_args(argv)
    if (a.opening_fixture or a.all_offline) and not a.capture_only:
        ap.error("--opening-fixture and --all-offline require --capture-only")
    spec = importlib.util.spec_from_file_location("oc_payload_proxy", Path(a.proxy_dir) / "oc_payload_proxy.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["oc_payload_proxy"] = mod
    spec.loader.exec_module(mod)
    out = Path(a.capture)
    out.mkdir(parents=True, exist_ok=True)
    counter, lock = itertools.count(1), threading.Lock()
    original_transform, original_route = mod.transform_responses_body, mod.route
    fixture = None
    if a.opening_fixture:
        import json
        from replay_box.option3_capture import start_opening_fixture
        message = json.loads(Path(a.opening_fixture).read_bytes())["first_reply"]
        fixture = start_opening_fixture(message)

    def recording_transform(body: bytes):
        with lock:
            (out / f"{next(counter):04d}.json").write_bytes(body)
        return original_transform(body)

    def closed_route(path: str):
        name, origin, up_path = original_route(path)
        if name == "openai":
            return name, f"http://127.0.0.1:{fixture.server_port if fixture else 9}", up_path
        if a.all_offline or fixture:
            return name, "http://127.0.0.1:9", up_path
        return name, origin, up_path

    mod.transform_responses_body = recording_transform
    if a.capture_only:
        mod.route = closed_route
    if a.bearer_file or a.go_key_file:
        base = mod.HTTPSConnection
        go_key = Path(a.go_key_file).read_text(encoding="utf-8").strip() if a.go_key_file else None
        grant = Path(a.bearer_file) if a.bearer_file else None

        class RefreshedBearer(base):
            """Use the current box grant for OpenAI and the static Option 3 key for Go, at their own hosts."""

            def request(self, method, url, body=None, headers=None, **kw):
                secret = grant.read_text(encoding="utf-8").strip() if self.host == "api.openai.com" and grant else (
                    go_key if self.host == "opencode.ai" else None)
                if headers is not None and secret is not None:
                    headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
                    headers["Authorization"] = "Bearer " + secret
                return super().request(method, url, body=body, headers=headers, **kw)

        mod.HTTPSConnection = RefreshedBearer
    sys.argv = ["oc_payload_proxy.py", "--port", a.port, *rest]
    try:
        return mod.main()
    finally:
        if fixture:
            fixture.shutdown()
            fixture.server_close()


if __name__ == "__main__":
    sys.exit(main())
