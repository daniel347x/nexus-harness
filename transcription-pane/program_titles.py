"""Display-only full program names, batched and cached beside the pane inventories.

Conductor titles intentionally store a 60-character label. The program root's
existing Workflowy title is the full source; never rewrite any session's title.
"""
import json
import re
import threading
import time

from glimpse_client import GlimpseClient


CORE = re.compile(r"^[A-Z0-9]{6}$")
HEADING = re.compile(r"^#+ \[[0-9a-f-]+\] \[ap:([A-Z0-9]{6})\]\s+(.*)$")


def full_program_title(name):
    """The launcher's readable root name, without its 60-character cut or subtitle cut."""
    name = re.sub(r"\s+▸(?:\d+|\?)\s+·\s+desc:.*$", "", name)
    name = re.sub(r"\s+#[\w-]+", "", name).strip()
    name = re.sub(r"^[^\w\[]+", "", name)
    marker = re.search(r"PROGRAM\s*:\s*(.+)", name)
    return (marker.group(1) if marker else name).strip()


def read_titles(markdown, cores):
    """Read only each requested root's own heading, never a parcel alias or an error."""
    titles = {}
    for line in markdown.splitlines() if isinstance(markdown, str) else ():
        match = HEADING.match(line)
        if match and match[1] in cores:
            title = full_program_title(match[2])
            if title:
                titles[match[1]] = title
    return titles


# @beacon[
#   id=opc-pane@ProgramTitles,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Display-only full program-root names on existing inventory replies: one coalesced background estate read for missing/stale cores, shared across backends and cached for 15 minutes. No per-render Workflowy reads, no transcript or title writes, no inventory/Send wait; failures keep last-good names and retry after a minute.,
# ]
class ProgramTitles:
    """The inventory's one name cache; each fill owns a request-local MCP client.

    No timer or startup read: an inventory containing a program schedules a fill.
    The inventory immediately returns its cached names (or the existing labels).
    """

    def __init__(self, *, client_factory=GlimpseClient, clock=time.monotonic, ttl=900, retry=60):
        self.client_factory, self.clock, self.ttl, self.retry = client_factory, clock, ttl, retry
        self.lock = threading.Lock()
        self.titles, self.next_read = {}, {}
        self.pending, self.running = set(), False

    def attach(self, answer):
        cores = set()
        for row in answer.get("sessions", []):
            core = row.get("program") or (row.get("lineage") or {}).get("program")
            if isinstance(core, str) and CORE.fullmatch(core):
                cores.add(core)
        if not cores:
            return answer
        start = False
        with self.lock:
            now = self.clock()
            for core in cores:
                if now >= self.next_read.get(core, float("-inf")):
                    self.pending.add(core)
                    self.next_read[core] = now + self.retry
            if self.pending and not self.running:
                self.running, start = True, True
            names = {core: self.titles[core] for core in cores if core in self.titles}
        if start:
            threading.Thread(target=self._fill, name="pane-program-titles", daemon=True).start()
        return {**answer, "programTitles": names}

    def _fill(self):
        # Let adjacent inventory pages/tabs join the same read, rather than one read per program.
        time.sleep(0.025)
        while True:
            with self.lock:
                if not self.pending:
                    self.running = False
                    return
                cores, self.pending = self.pending, set()
            try:
                markdown = self.client_factory(timeout=120).call("glimpse", "estate", {
                    "handle": json.dumps([{"node": "[ap:" + core + "]"} for core in sorted(cores)]),
                    "headings_only": True, "as_markdown": True})
                names = read_titles(markdown, cores)
            except Exception:  # Cosmetic metadata never fails or holds an inventory/Send.
                names = {}
            with self.lock:
                self.titles.update(names)
                now = self.clock()
                for core in cores:
                    self.next_read[core] = now + (self.ttl if core in names else self.retry)
