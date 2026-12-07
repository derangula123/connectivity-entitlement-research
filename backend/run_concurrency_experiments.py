import concurrent.futures
import csv
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import requests

API_BASE = "http://127.0.0.1:8000"
OUTPUT_FILE = Path(__file__).parent.parent / "experiments" / "concurrency_results.csv"

# Initial experiment configuration
REPETITIONS = 5
INITIAL_QUOTA_GB = 2
PREPARATION_CONSUMPTION_GB = 1
REQUEST_GB = 0.8


def create_test_account(owner_id):
    response = requests.post(
        f"{API_BASE}/accounts",
        json={"owner_id": owner_id, "initial_quota_gb": INITIAL_QUOTA_GB},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def create_test_delegation(delegator_id, delegatee_id):
    response = requests.post(
        f"{API_BASE}/delegations",
        json={
            "delegator_id": delegator_id,
            "delegatee_id": delegatee_id,
            "quota_gb": INITIAL_QUOTA_GB,
            "duration_hours": 24,
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def consume_quota(delegation_ref, requested_gb, enforcement_point):
    response = requests.post(
        f"{API_BASE}/consumption",
        json={
            "delegation_ref": delegation_ref,
            "requested_gb": requested_gb,
            "enforcement_point": enforcement_point,
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def run_one_experiment(run_number):
    # Use unique account IDs so each run has independent test data.
    suffix = f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}_{run_number}"
    owner_id = f"experiment-a-{suffix}"
    delegatee_id = f"experiment-b-{suffix}"

    create_test_account(owner_id)
    delegation = create_test_delegation(owner_id, delegatee_id)
    delegation_ref = str(delegation["delegation_ref"]).strip()

    # Reduce the 2 GB delegation to exactly 1 GB remaining.
    preparation = consume_quota(
        delegation_ref,
        PREPARATION_CONSUMPTION_GB,
        "B1",
    )
    if preparation["authorized_bytes"] != 1_000_000_000:
        raise RuntimeError(
            f"Run {run_number}: preparation did not consume exactly 1 GB."
        )

    # Start both requests together as closely as practical.
    start_barrier = __import__("threading").Barrier(2)

    def concurrent_request(point):
        start_barrier.wait()
        started = time.perf_counter()
        result = consume_quota(delegation_ref, REQUEST_GB, point)
        elapsed_ms = (time.perf_counter() - started) * 1000
        return result, elapsed_ms

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(concurrent_request, "B1"),
            executor.submit(concurrent_request, "B2"),
        ]
        results = [future.result() for future in futures]

    responses = [item[0] for item in results]
    elapsed_times = [item[1] for item in results]

    total_authorized = sum(item["authorized_bytes"] for item in responses)
    expected_available = 1_000_000_000
    overshoot_bytes = max(0, total_authorized - expected_available)

    return {
        "run_number": run_number,
        "delegation_ref": delegation_ref,
        "total_authorized_bytes": total_authorized,
        "expected_available_bytes": expected_available,
        "overshoot_bytes": overshoot_bytes,
        "quota_check_passed": total_authorized <= expected_available,
        "b1_authorized_bytes": responses[0]["authorized_bytes"],
        "b2_authorized_bytes": responses[1]["authorized_bytes"],
        "b1_outcome": responses[0]["outcome"],
        "b2_outcome": responses[1]["outcome"],
        "b1_api_latency_ms": responses[0]["latency_ms"],
        "b2_api_latency_ms": responses[1]["latency_ms"],
        "b1_round_trip_ms": round(elapsed_times[0], 3),
        "b2_round_trip_ms": round(elapsed_times[1], 3),
        "run_max_round_trip_ms": round(max(elapsed_times), 3),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }


def main():
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    rows = []

    print(f"Running {REPETITIONS} concurrency experiments...")

    for run_number in range(1, REPETITIONS + 1):
        row = run_one_experiment(run_number)
        rows.append(row)
        print(
            f"Run {run_number}: "
            f"authorized={row['total_authorized_bytes']:,} bytes, "
            f"overshoot={row['overshoot_bytes']:,} bytes, "
            f"passed={row['quota_check_passed']}"
        )

    fieldnames = list(rows[0].keys())
    with OUTPUT_FILE.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    latencies = [row["run_max_round_trip_ms"] for row in rows]
    print(f"\nResults saved to: {OUTPUT_FILE}")
    print(f"Runs passed: {sum(row['quota_check_passed'] for row in rows)}/{len(rows)}")
    print(f"Median maximum round-trip latency: {median(latencies):.3f} ms")
    print(f"Maximum observed overshoot: {max(row['overshoot_bytes'] for row in rows):,} bytes")


if __name__ == "__main__":
    main()