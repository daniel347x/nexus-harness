"""The job-start Workflowy view; the existing stub still owns reads, formatting and mutations."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from replay_box.common import REPOS, STUDY_SCRATCH
from replay_box.option3_kit import SOCKET, job_text
from replay_box.stub import Node, Stub, compact

STUDY_DIR = REPOS / STUDY_SCRATCH


class StartStub(Stub):
    """Serve this arm's job; make the original addition readable only when delivered."""

    def __init__(self, kit, out, path_map, arm):
        super().__init__(kit, out, path_map)
        self.nodes[SOCKET].note = job_text(self.nodes[SOCKET].note, arm)
        launch_read = next(r for r in json.loads((kit / "recorded.json").read_bytes()) if r["msg"] == 1)
        self.recorded[self.key("node", launch_read["input"])] = job_text(launch_read["output"], arm, numbered=True)
        self.addition = json.loads((kit / "addition.json").read_bytes())
        self.exports = json.loads((kit / "measurement-receipts.json").read_bytes())
        self.measurements = kit.parent / "measurements"
        self.addition_loaded = False

    def call(self, tool, args):
        if not self.addition_loaded and (self.out / "addition-ready").is_file():
            with self.lock:
                if not self.addition_loaded:
                    for row in self.addition:
                        self.recorded[self.key(row["tool"], row["input"])] = row["output"]
                        header, _, note = row["output"].partition("\n\n")
                        handle = row["input"]["params"]["node_handle"]
                        self._add(Node(handle, header, note))
                    self.addition_loaded = True
        return super().call(tool, args)

    def op_node_resolve(self, p):
        """The cut's seat launcher resolves a captured helper socket to read its title."""
        n = self.node(p.get("node_handle"))
        if n is None:
            return None
        return compact({"match_count": 1, "short": n.uuid[:8], "uuid": n.uuid, "ap_id": n.handle,
                        "name": re.sub(r"^\[name: not editable\] ", "", n.header)})

    def real(self, value: str) -> Path | None:
        path = super().real(value)
        if path is None:
            return None
        resolved = path.resolve()
        return resolved if any(resolved.is_relative_to(Path(real).resolve()) for _, real in self.path_map) else None

    def op_node_export(self, p):
        """Copy only a witnessed measurement archive to its run's scratch; return the archive receipt, not its note."""
        handle = p.get("node_handle")
        row = next((r for key, r in self.exports.items() if handle in (key, r["receipt"]["node_id"])), None)
        requested = p.get("output_file")
        if row is None or not isinstance(requested, str):
            return None
        path = self.real(requested)
        if path is None:
            return None
        path = Path(os.path.abspath(path))
        scratch = STUDY_DIR.resolve()
        parent = path.parent.resolve()
        if not parent.is_relative_to(scratch) or not parent.is_dir():
            return None
        raw = (self.measurements / row["file"]).read_bytes()
        receipt = row["receipt"]
        if ("archive_name" in p and p["archive_name"] != json.loads(raw)["archive"]["name"]
                or "archive_description" in p):
            archive = json.loads(raw)
            archive["archive"]["name"] = p.get("archive_name", archive["archive"]["name"])
            if "archive_description" in p:
                archive["archive"]["description"] = p["archive_description"]
            raw = (json.dumps(archive, ensure_ascii=False, indent=2) + "\n").encode()
        with tempfile.NamedTemporaryFile(dir=parent, delete=False) as f:
            f.write(raw)
        try:
            os.replace(f.name, parent / path.name)
        finally:
            Path(f.name).unlink(missing_ok=True)
        return compact({**receipt, "output_file": requested, "bytes_written": len(raw), "path_record": {
            "requested": requested, "resolved": self.windows(str(path)), "translated": requested.startswith("/"),
            "host": "windows",
        }})

    op_node_export.write = True
