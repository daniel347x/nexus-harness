"""Pinned historical IPC methods, not a simulation of a modern handshake.

LegacyObservationStore's two methods are verbatim (including indentation) from
b69282155f56479908351b2f59bfac8f73eb7207:proxy/stream_observation.py. Only the
surrounding fixture imports/class and omission of beacon blocks are new. The
remaining store state comes from the tested implementation; these fixtures prove
wire compatibility, not old parser/recovery correctness or live queue completion.

RevisionObservationStore's two methods are verbatim from the pre-repair 6bca70a
pin. The passive legacy client never sends a request.
"""
import json
import os
import select
import socket
import struct

from stream_observation import (
    ObservationStore, live_observation_address, need_key, process_start_ticks,
    resolution_applies, snapshot_owner_alive,
)


class LegacyObservationStore(ObservationStore):
    def _serve_live(self):
        while not self.live_stopped.is_set():
            try:
                if not select.select([self.live_socket], [], [], .05)[0]:
                    continue
                channel, _ = self.live_socket.accept()
                with channel:
                    channel.settimeout(.25)  # observation IPC only, never a model/work timeout
                    _, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.getuid():
                        continue
                    now, reduced = self.clock(), self.enrichment
                    payload = {"schema": 2, "proxy_epoch": self.epoch, "writer": self._writer(), "as_of_ms": now,
                        "streams": [self._project(cell, reduced.get(key), now) for key, cell in list(self.transport.items())]}
                    channel.sendall(json.dumps(payload).encode("utf-8"))
            except (OSError, ValueError):
                # A failed observation read is qualified by the consumer; it
                # never retires this endpoint or affects a relay/backoff.
                continue

    def _sync_live_epochs(self):
        """Discover current original rows AND their coverage obligations, not durable ownership."""
        rows, sources = {}, []
        native_sources = {}
        for data in self.epoch_snapshots.values():
            epoch, writer = data.get("proxy_epoch"), data.get("writer", {})
            if epoch == self.epoch:
                continue
            alive = snapshot_owner_alive(data)
            current = not data.get("final") and alive is True
            live, unavailable = None, False
            if current and writer.get("live_observation"):
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                        channel.settimeout(.25)  # only this off-path observation read can expire
                        channel.connect(live_observation_address(self.state_dir, epoch))
                        pid, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                        if pid != writer["pid"] or uid != os.getuid() or process_start_ticks(pid) != writer.get("start_ticks"):
                            raise ValueError("live_observation_peer")
                        chunks = []
                        while chunk := channel.recv(65536):
                            chunks.append(chunk)
                    live = json.loads(b"".join(chunks))
                    if live.get("schema") != 2 or live.get("proxy_epoch") != epoch or live.get("writer", {}).get("pid") != writer["pid"]:
                        raise ValueError("live_observation_identity")
                    self.live_snapshots[epoch] = live
                except (OSError, ValueError, TypeError, AttributeError, KeyError):
                    unavailable = True
                    live = self.live_snapshots.get(epoch)
            else:
                self.live_snapshots.pop(epoch, None)  # final durable authority, not stale live adoption
            owner = live.get("writer", writer) if live else writer
            codes = ["observer_worker_error"] if owner.get("state") == "failed" else []
            if unavailable:
                codes.append("live_observation_unavailable")
            source = {"proxy_epoch": epoch, "proxy_pid": owner.get("pid"), "worker_state": owner.get("state"),
                      "as_of_ms": live.get("as_of_ms") if live else max((r.get("as_of_ms") or 0 for r in data.get("streams", [])), default=None),
                      "coverage": codes}
            if isinstance(owner.get("failure"), dict):
                source["worker_failure"] = owner["failure"]
            source["session_ids"] = sorted({r["session_id"] for r in (live or {}).get("streams", [])} |
                                           {r["session_id"] for r in self.retained.values() if r.get("proxy_epoch") == epoch})
            if current or source["session_ids"]:
                sources.append(source)
            if live:
                for original in live.get("streams", []):
                    key = need_key(original)
                    if not key or original.get("proxy_epoch") != epoch or not key[0].startswith(str(epoch) + ":"):
                        continue
                    row = {**original, "observer": source,
                           "coverage": sorted(set(original.get("coverage", [])) | {"proxy_other_epoch"} | set(codes))}
                    proof = self.foreign_resolutions.get(key)
                    if proof is None:
                        proof = next((p for d in self.epoch_snapshots.values() for p in d.get("resolutions", [])
                                      if resolution_applies(p, row)), None)
                    if proof and resolution_applies(proof, row):
                        row.update(unresolved=False, resolved_by=proof["resolved_by"])
                    rows[key] = row
                    if row.get("unresolved") or row.get("relay_end_at_ms") is None:
                        native_sources[key] = data
            # Attribute durable failed-source endings too, including after exit.
            for key, row in list(self.retained.items()):
                if row.get("proxy_epoch") == epoch:
                    self.retained[key] = {**row, "observer": source}
        # A live admission may be newer than its original's durable checkpoint.
        # Listing it in the next checkpoint.needs cannot certify bytes consumed
        # (and possibly pruned) before discovery. Reuse the same recovery owner
        # as durable discovery, before _checkpoint can mark the need covered.
        self._rewind_new_needs(native_sources)
        if rows != self.foreign_live:
            self.foreign_live = rows
            self.native_revision += 1
        coverage = set(self.health["coverage"]) - {"other_observer_failed", "live_observation_unavailable"}
        if any(s["worker_state"] == "failed" and s["proxy_epoch"] in self.live_snapshots for s in sources):
            coverage.add("other_observer_failed")
        if any("live_observation_unavailable" in s["coverage"] for s in sources) or (self.worker is not None and self.live_socket is None):
            coverage.add("live_observation_unavailable")
        self.health = {**self.health, "sources": sources, "coverage": sorted(coverage)}


class RevisionObservationStore(ObservationStore):
    def _serve_live(self):
        while not self.live_stopped.is_set():
            try:
                if not select.select([self.live_socket], [], [], .05)[0]:
                    continue
                channel, _ = self.live_socket.accept()
                with channel:
                    channel.settimeout(.25)  # observation IPC only, never a model/work timeout
                    _, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.getuid():
                        continue
                    now, reduced = self.clock(), self.enrichment
                    revision = [self.transport_revision, self.enrichment_revision,
                        self.health["worker_state"], self.health.get("worker_failure"), self.health["coverage"]]
                    try:
                        request = json.loads(channel.recv(65536, socket.MSG_DONTWAIT))
                    except (BlockingIOError, ValueError):
                        request = {}
                    payload = {"schema": 2, "proxy_epoch": self.epoch, "writer": self._writer(), "as_of_ms": now,
                        "revision": revision, "observation": {"progress": self.jobs.snapshot(),
                        "recovering_needs": len(self.recoveries), "native_catchup": self.tail_work is not None}}
                    if request.get("since") == revision:
                        payload["unchanged"] = True
                    else:
                        payload["streams"] = [self._project(cell, reduced.get(key), now) for key, cell in list(self.transport.items())]
                    channel.sendall(json.dumps(payload).encode("utf-8"))
            except (OSError, ValueError):
                # A failed observation read is qualified by the consumer; it
                # never retires this endpoint or affects a relay/backoff.
                continue


    def _sync_live_epochs(self):
        """Discover current original rows AND their coverage obligations, not durable ownership."""
        rows, sources = {}, []
        native_sources = {}
        for data in self.epoch_snapshots.values():
            epoch, writer = data.get("proxy_epoch"), data.get("writer", {})
            if epoch == self.epoch:
                continue
            alive = snapshot_owner_alive(data)
            current = not data.get("final") and alive is True
            live, unavailable = None, False
            if current and writer.get("live_observation"):
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                        channel.settimeout(.25)  # only this off-path observation read can expire
                        channel.connect(live_observation_address(self.state_dir, epoch))
                        pid, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                        if pid != writer["pid"] or uid != os.getuid() or process_start_ticks(pid) != writer.get("start_ticks"):
                            raise ValueError("live_observation_peer")
                        previous = self.live_snapshots.get(epoch, {})
                        channel.sendall(json.dumps({"since": previous.get("revision")}).encode())
                        chunks = []
                        while chunk := channel.recv(65536):
                            chunks.append(chunk)
                    live = json.loads(b"".join(chunks))
                    if live.get("schema") != 2 or live.get("proxy_epoch") != epoch or live.get("writer", {}).get("pid") != writer["pid"]:
                        raise ValueError("live_observation_identity")
                    if live.get("unchanged"):
                        live = {**previous, "as_of_ms": live.get("as_of_ms"), "writer": live["writer"],
                                "observation": live.get("observation", {})}
                    self.live_snapshots[epoch] = live
                except (OSError, ValueError, TypeError, AttributeError, KeyError):
                    unavailable = True
                    live = self.live_snapshots.get(epoch)
            else:
                self.live_snapshots.pop(epoch, None)  # final durable authority, not stale live adoption
            owner = live.get("writer", writer) if live else writer
            codes = ["observer_worker_error"] if owner.get("state") == "failed" else []
            if owner.get("job_failure"):
                codes.append("observer_processing_error")
            if unavailable:
                codes.append("live_observation_unavailable")
            source = {"proxy_epoch": epoch, "proxy_pid": owner.get("pid"), "worker_state": owner.get("state"),
                      "as_of_ms": live.get("as_of_ms") if live else max((r.get("as_of_ms") or 0 for r in data.get("streams", [])), default=None),
                      "coverage": codes}
            if isinstance(owner.get("failure"), dict):
                source["worker_failure"] = owner["failure"]
            if isinstance(owner.get("job_failure"), dict):
                source["job_failure"] = owner["job_failure"]
            if live and isinstance(live.get("observation"), dict):
                source.update((name, live["observation"][name]) for name in ("progress", "native_catchup", "recovering_needs")
                              if name in live["observation"])
            source["session_ids"] = sorted({r["session_id"] for r in (live or {}).get("streams", [])} |
                                           {r["session_id"] for r in self.retained.values() if r.get("proxy_epoch") == epoch})
            if current or source["session_ids"]:
                sources.append(source)
            if live:
                for original in live.get("streams", []):
                    key = need_key(original)
                    if not key or original.get("proxy_epoch") != epoch or not key[0].startswith(str(epoch) + ":"):
                        continue
                    row = {**original, "observer": source,
                           "coverage": sorted(set(original.get("coverage", [])) | {"proxy_other_epoch"} | set(codes))}
                    proof = self.foreign_resolutions.get(key)
                    if proof is None:
                        proof = next((p for p in getattr(self, "proof_index", {}).get(key, []) if resolution_applies(p, row)), None)
                    if proof and resolution_applies(proof, row):
                        row.update(unresolved=False, resolved_by=proof["resolved_by"])
                    rows[key] = row
                    if row.get("unresolved") or row.get("relay_end_at_ms") is None:
                        native_sources[key] = data
            # Attribute durable failed-source endings too, including after exit.
            for key, row in list(self.retained.items()):
                if row.get("proxy_epoch") == epoch:
                    self.retained[key] = {**row, "observer": source}
        # A live admission may be newer than its original's durable checkpoint.
        # Listing it in the next checkpoint.needs cannot certify bytes consumed
        # (and possibly pruned) before discovery. Reuse the same recovery owner
        # as durable discovery, before _checkpoint can mark the need covered.
        self._rewind_new_needs(native_sources, rows)
        if rows != self.foreign_live:
            # Publication clocks are not new semantic/native evidence.
            def facts(row):
                return {k: v for k, v in row.items() if k not in ("as_of_ms", "observer")}
            self.foreign_dirty.update(key for key, row in rows.items() if facts(row) != facts(self.foreign_live.get(key, {})))
            removed = self.foreign_live.keys() - rows.keys()
            self.foreign_live = rows
            for key in removed - self.retained.keys() - set(list(self.transport)):
                self._unindex_row(key)
            if self.foreign_dirty:
                self.foreign_revision += 1
        coverage = set(self.health["coverage"]) - {"other_observer_failed", "live_observation_unavailable"}
        if any(s["worker_state"] == "failed" and s["proxy_epoch"] in self.live_snapshots for s in sources):
            coverage.add("other_observer_failed")
        if any("live_observation_unavailable" in s["coverage"] for s in sources) or (self.worker is not None and self.live_socket is None):
            coverage.add("live_observation_unavailable")
        self.health = {**self.health, "sources": sources, "coverage": sorted(coverage)}
