"""Run the box's private payload proxy (the kit's copy of proxy/oc_payload_proxy.py at bc8638d9), unchanged, on the
box's own 127.0.0.1:4097, recording every OpenAI /v1/responses body exactly as OpenCode sent it (before the proxy's
own transform) into --capture/NNNN.json. With --capture-only nothing goes upstream (the openai route points at a
closed port), so a first request can be recorded without a model call: the first-request diff across arms.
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
    ap.add_argument("--port", default="4097")
    a, rest = ap.parse_known_args(argv)
    spec = importlib.util.spec_from_file_location("oc_payload_proxy", Path(a.proxy_dir) / "oc_payload_proxy.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["oc_payload_proxy"] = mod
    spec.loader.exec_module(mod)
    out = Path(a.capture)
    out.mkdir(parents=True, exist_ok=True)
    counter, lock = itertools.count(1), threading.Lock()
    original_transform, original_route = mod.transform_responses_body, mod.route

    def recording_transform(body: bytes):
        with lock:
            (out / f"{next(counter):04d}.json").write_bytes(body)
        return original_transform(body)

    def closed_route(path: str):
        name, origin, up_path = original_route(path)
        return (name, "http://127.0.0.1:9", up_path) if name == "openai" else (name, origin, up_path)

    mod.transform_responses_body = recording_transform
    if a.capture_only:
        mod.route = closed_route
    sys.argv = ["oc_payload_proxy.py", "--port", a.port, *rest]
    return mod.main()


if __name__ == "__main__":
    sys.exit(main())
