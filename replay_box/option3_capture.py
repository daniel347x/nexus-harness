"""An offline Responses stream carrying exactly the original opening tool call, with no provider."""
from __future__ import annotations

import http.server
import json
import threading


def opening_events(message: dict) -> list[dict]:
    """Rebuild the original assistant's single call, with its archived call and native item IDs."""
    tool, = message["content"]
    assert tool["type"] == "tool" and tool["name"] == "workflowy_node"
    assert tool["state"]["input"]["verb"] == "read"
    arguments = json.dumps(tool["state"]["input"], ensure_ascii=False, separators=(",", ":"))
    item_id = tool["native"]["itemId"]
    item = {"type": "function_call", "id": item_id, "call_id": tool["id"], "name": tool["name"]}
    response = {"id": message["native"]["responseId"], "object": "response", "model": "gpt-6.2-sol",
                "created_at": message["time"]["created"] // 1000, "service_tier": message["native"]["serviceTier"],
                "error": None, "incomplete_details": None}
    complete_item = {**item, "arguments": arguments, "status": "completed"}
    tokens = message["tokens"]
    usage = {"input_tokens": tokens["input"], "output_tokens": tokens["output"],
             "total_tokens": tokens["input"] + tokens["output"], "input_tokens_details": {"cached_tokens": 0},
             "output_tokens_details": {"reasoning_tokens": 0}}
    return [
        {"type": "response.created", "response": {**response, "status": "in_progress", "output": [], "usage": None}},
        {"type": "response.output_item.added", "output_index": 0, "item": {**item, "arguments": "",
                                                                        "status": "in_progress"}},
        {"type": "response.function_call_arguments.delta", "item_id": item_id, "output_index": 0, "delta": arguments},
        {"type": "response.function_call_arguments.done", "item_id": item_id, "output_index": 0,
         "arguments": arguments, "name": item["name"]},
        {"type": "response.output_item.done", "output_index": 0, "item": complete_item},
        {"type": "response.completed", "response": {**response, "status": "completed", "output": [complete_item],
                                                   "usage": usage}},
    ]


def start_opening_fixture(message: dict) -> http.server.ThreadingHTTPServer:
    """Listen only in the box's namespace; one opening tool result, then a local terminal error."""
    stream = b"".join(
        f"event: {event['type']}\ndata: {json.dumps({**event, 'sequence_number': i}, ensure_ascii=False)}\n\n".encode()
        for i, event in enumerate(opening_events(message)))
    lock, consumed = threading.Lock(), False

    class Fixture(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            nonlocal consumed
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            with lock:
                first, consumed = not consumed, True
            status, ctype, payload = ((200, "text/event-stream", stream) if first else
                (400, "application/json", b'{"error":{"type":"invalid_request_error","message":"Capture complete"}}'))
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
