"""Measure transfer overhead with enforcement enabled in the C1 testbed.

The benchmark loads the existing FastAPI transfer harness privately and sends
requests with an in-process ASGI transport. It does not start a listener.
"""
import argparse
import asyncio
import csv
import importlib.util
import json
from pathlib import Path
import random
from statistics import median
import sys
from time import perf_counter_ns
from uuid import uuid4

import httpx

MECHANISMS = {
    "M1": "centralized",
    "M2": "exclusive_partition",
    "M3": "voucher",
}
ARMS = ("baseline", "enforced")
BLOCKS = 5
WARMUP_PAIRS = 2
MEASURED_PAIRS = 10
PAYLOAD_BYTES = 1_000_000
SEED = 81467


def load_harness(backend):
    sys.path.insert(0, str(backend))
    import run_c1_comparative_latency as c1

    source = backend / "traffic_enforcement.py"
    spec = importlib.util.spec_from_file_location("_c1_matched_http_harness", source)
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    return c1, harness


async def run(backend, c1, harness):
    run_id = uuid4().hex[:12]
    results = backend.parent / "experiments" / "results"
    results.mkdir(parents=True, exist_ok=True)
    csv_path = results / f"C1_matched_http_{run_id}.csv"
    journal_path = results / f"C1_matched_http_server_{run_id}.jsonl"
    expected_calls = (PAYLOAD_BYTES + harness.CHUNK_SIZE - 1) // harness.CHUNK_SIZE
    rng = random.Random(SEED)
    deltas = {mechanism: [] for mechanism in MECHANISMS}
    normal_authorize = harness.authorize_chunk
    latest_record = None
    current_arm = None

    def authorize_for_arm(**kwargs):
        if current_arm == "enforced":
            return normal_authorize(**kwargs)
        if current_arm == "baseline":
            return {"authorized_bytes": kwargs["requested_bytes"]}
        raise RuntimeError("No benchmark arm selected.")

    original_record = harness.record_result

    with csv_path.open("x", encoding="utf-8", newline="") as csv_file, \
            journal_path.open("x", encoding="utf-8") as journal:

        def record(result):
            nonlocal latest_record
            latest_record = result
            journal.write(json.dumps({"run_id": run_id, "arm": current_arm, **result}) + "\n")

        harness.authorize_chunk = authorize_for_arm
        harness.record_result = record
        writer = csv.writer(csv_file)
        writer.writerow((
            "run_id", "block", "mechanism", "pair", "phase", "arm", "position",
            "transfer_id", "http_status", "outcome", "chunk_size_bytes",
            "requested_bytes", "authorized_bytes", "server_stream_bytes",
            "client_received_bytes", "authorization_calls",
            "server_duration_ms", "client_elapsed_ns",
        ))
        print(f"CSV: {csv_path}", flush=True)
        print(f"Server journal: {journal_path}", flush=True)
        try:
            transport = httpx.ASGITransport(app=harness.app)
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://benchmark.invalid") as client:
                for block in range(1, BLOCKS + 1):
                    c1.RUN_ID = f"http-{run_id}-{block}"
                    params_by_mechanism = {}
                    for mechanism, service in MECHANISMS.items():
                        delegation, point, voucher = c1.setup(mechanism)
                        params = dict(mechanism=service, enforcement_point=point,
                                      payload_bytes=PAYLOAD_BYTES, delegation_ref=delegation)
                        if voucher is not None:
                            params["voucher_ref"] = voucher
                        params_by_mechanism[mechanism] = params

                    # Alternate which arm runs first. Each measured block
                    # has exactly five pairs of each execution order.
                    first_arm = {mechanism: rng.randrange(2) for mechanism in MECHANISMS}
                    for pair in range(1, WARMUP_PAIRS + MEASURED_PAIRS + 1):
                        order = list(MECHANISMS)
                        rng.shuffle(order)
                        phase = "warmup" if pair <= WARMUP_PAIRS else "measured"
                        for mechanism in order:
                            index = (pair + first_arm[mechanism]) % 2
                            arm_order = (ARMS[index], ARMS[1 - index])
                            elapsed_by_arm = {}
                            for position, arm in enumerate(arm_order, start=1):
                                current_arm = arm
                                latest_record = None
                                params = params_by_mechanism[mechanism]

                                started = perf_counter_ns()
                                response = await client.get("/transfer", params=params)
                                elapsed = perf_counter_ns() - started

                                response.raise_for_status()
                                client_bytes = len(response.content)
                                transfer_id = response.headers["X-Transfer-ID"]
                                result = latest_record
                                if (result is None or result["transfer_id"] != transfer_id
                                        or result["outcome"] != "completed"
                                        or result["error"] is not None
                                        or result["authorization_calls"] != expected_calls
                                        or result["requested_bytes"] != PAYLOAD_BYTES
                                        or result["authorized_bytes"] != PAYLOAD_BYTES
                                        or result["server_stream_bytes"] != PAYLOAD_BYTES
                                        or client_bytes != PAYLOAD_BYTES):
                                    raise RuntimeError(
                                        f"Transfer validation failed for {mechanism}/{arm}: {result}"
                                    )

                                writer.writerow((
                                    run_id, block, mechanism, pair, phase, arm, position,
                                    transfer_id, response.status_code, result["outcome"],
                                    harness.CHUNK_SIZE, PAYLOAD_BYTES, result["authorized_bytes"],
                                    result["server_stream_bytes"], client_bytes,
                                    result["authorization_calls"], result["duration_ms"], elapsed,
                                ))
                                elapsed_by_arm[arm] = elapsed
                            if phase == "measured":
                                deltas[mechanism].append(
                                    elapsed_by_arm["enforced"] - elapsed_by_arm["baseline"]
                                )
                    csv_file.flush()
                    journal.flush()
                    print(f"Completed block {block}/{BLOCKS}", flush=True)
        finally:
            harness.authorize_chunk = normal_authorize
            harness.record_result = original_record
    for mechanism, timings in deltas.items():
        print(f"{mechanism}: {len(timings)} measured pairs, "
              f"median paired overhead {median(timings) / 1_000_000:.3f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args()
    backend = args.repo.resolve() / "backend"
    c1, harness = load_harness(backend)
    asyncio.run(run(backend, c1, harness))


if __name__ == "__main__":
    main()
