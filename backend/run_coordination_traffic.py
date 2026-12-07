"""Measure PostgreSQL protocol traffic for matched C1 authorization workloads.

Only connections created by this benchmark pass through a temporary loopback
relay. The CSV contains counts, never message bodies or connection parameters.
"""
import argparse
from collections import Counter
import csv
import os
from pathlib import Path
import select
import socket
import socketserver
import sys
from threading import Thread, Lock
from uuid import uuid4

MECHANISMS = ("M1", "M2", "M3")
TRIALS = 3
BATCHES = 5
REQUESTS_PER_BATCH = 20


class ProtocolFrames:
    """Count PostgreSQL v3 messages across arbitrary TCP read boundaries."""

    def __init__(self, startup=False):
        self.startup = startup
        self.pending = bytearray()
        self.count = 0
        self.byte_count = 0

    def feed(self, data):
        self.byte_count += len(data)
        self.pending.extend(data)
        while True:
            prefix = 0 if self.startup else 1
            if len(self.pending) < prefix + 4:
                return
            length = int.from_bytes(self.pending[prefix:prefix + 4], "big")
            if not 4 <= length <= 64 * 1024 * 1024:
                raise ValueError("Invalid PostgreSQL message length.")
            if len(self.pending) < prefix + length:
                return
            if self.startup and (length < 8 or self.pending[4:8] != b"\x00\x03\x00\x00"):
                raise ValueError("Expected a plaintext PostgreSQL v3 startup message.")
            del self.pending[:prefix + length]
            self.startup = False
            self.count += 1


class RelayHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.forward()
        except (OSError, ValueError) as exc:
            with self.server.lock:
                self.server.errors.append(type(exc).__name__)

    def forward(self):
        incoming = self.request
        incoming.settimeout(15)
        client = ProtocolFrames(startup=True)
        database = ProtocolFrames()
        with socket.create_connection(self.server.target, timeout=15) as upstream:
            peers = {incoming: (upstream, client), upstream: (incoming, database)}
            while peers:
                readable, _, _ = select.select(list(peers), [], [], 15)
                if not readable:
                    raise TimeoutError("PostgreSQL relay timed out.")
                for source in readable:
                    target, frames = peers[source]
                    data = source.recv(65536)
                    if not data:
                        del peers[source]
                        target.shutdown(socket.SHUT_WR)
                        continue
                    target.sendall(data)
                    frames.feed(data)
        if client.pending or database.pending or not client.count or not database.count:
            raise ValueError("Incomplete PostgreSQL protocol stream.")
        with self.server.lock:
            self.server.counts.update({
                "connections": 1,
                "client_messages": client.count,
                "server_messages": database.count,
                "client_bytes": client.byte_count,
                "server_bytes": database.byte_count,
            })


class Relay(socketserver.ThreadingTCPServer):
    def __init__(self, target):
        super().__init__(("127.0.0.1", 0), RelayHandler)
        self.target = target
        self.lock = Lock()
        self.errors = []
        self.counts = Counter()


def measure(target, original_url, make_conninfo, operation):
    with Relay(target) as relay:
        thread = Thread(target=relay.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            os.environ["DATABASE_URL"] = make_conninfo(
                original_url, host="127.0.0.1", hostaddr="127.0.0.1",
                port=relay.server_address[1], sslmode="disable", gssencmode="disable",
            )
            result = operation()
        finally:
            os.environ["DATABASE_URL"] = original_url
            relay.shutdown()
            thread.join()
    if relay.errors:
        raise RuntimeError(f"PostgreSQL measurement failed: {', '.join(relay.errors)}")
    return result, relay.counts


def run(backend):
    sys.path.insert(0, str(backend))
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    import run_c1_comparative_latency as c1

    original_url = os.environ.get("DATABASE_URL")
    if not original_url:
        raise RuntimeError("DATABASE_URL is required for the local test database.")
    params = conninfo_to_dict(original_url)
    host = params.get("hostaddr") or params.get("host")
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("This benchmark expects the local test database on loopback.")
    target = host, int(params.get("port", "5432"))
    run_id = uuid4().hex[:12]
    destination = c1.RESULTS / f"coordination_traffic_{run_id}.csv"
    fields = ("connections", "client_messages", "server_messages", "client_bytes", "server_bytes")
    print(f"CSV: {destination}", flush=True)
    totals = {mechanism: Counter() for mechanism in MECHANISMS}
    with destination.open("x", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(("run_id", "trial", "mechanism", "batch", "phase",
                         "requests", "authorized_bytes", "synced_rows", *fields))
        for trial in range(1, TRIALS + 1):
            order = MECHANISMS[trial - 1:] + MECHANISMS[:trial - 1]
            for mechanism in order:
                c1.RUN_ID = f"coord-{run_id}-{trial}"
                configuration, counts = measure(
                    target, original_url, make_conninfo, lambda: c1.setup(mechanism)
                )
                writer.writerow((run_id, trial, mechanism, 0, "setup",
                                 0, 0, 0, *(counts[field] for field in fields)))
                ref, point, _ = configuration

                def authorize_batch():
                    for _ in range(REQUESTS_PER_BATCH):
                        result = c1.authorize(mechanism, configuration)
                        if (result["outcome"], result["authorized_bytes"]) != ("approved", c1.MB):
                            raise RuntimeError(f"Unexpected authorization for {mechanism}.")

                for batch in range(1, BATCHES + 1):
                    _, counts = measure(target, original_url, make_conninfo, authorize_batch)
                    if mechanism == "M1" and counts["connections"] == 0:
                        raise RuntimeError("Expected PostgreSQL traffic during M1 authorization.")
                    totals[mechanism].update(counts)
                    writer.writerow((run_id, trial, mechanism, batch, "authorization",
                                     REQUESTS_PER_BATCH, REQUESTS_PER_BATCH * c1.MB, 0,
                                     *(counts[field] for field in fields)))
                    if mechanism == "M1":
                        continue
                    sync = c1.sync_partition_state if mechanism == "M2" else c1.sync_voucher_state
                    result, counts = measure(
                        target, original_url, make_conninfo, lambda: sync(ref, point)
                    )
                    synced = result["transactions_synchronized"]
                    if synced != REQUESTS_PER_BATCH or counts["connections"] == 0:
                        raise RuntimeError(f"Incomplete {mechanism} synchronization.")
                    totals[mechanism].update(counts)
                    writer.writerow((run_id, trial, mechanism, batch, "reconciliation",
                                     0, 0, synced, *(counts[field] for field in fields)))
                output.flush()
                print(f"Completed trial {trial}/{TRIALS}: {mechanism}", flush=True)

    for mechanism, counts in totals.items():
        print(f"{mechanism}: {TRIALS * BATCHES * REQUESTS_PER_BATCH} requests, "
              f"{counts['client_messages'] + counts['server_messages']} PostgreSQL messages, "
              f"{counts['client_bytes'] + counts['server_bytes']} TCP payload bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args()
    run(args.repo.resolve() / "backend")


if __name__ == "__main__":
    main()
