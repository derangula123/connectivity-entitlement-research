
import concurrent.futures
import csv
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import requests


# ---------------------------------------------------------
# M1-E2: Concurrent Multi-Client Consumption
# ---------------------------------------------------------

API_BASE = "http://127.0.0.1:8000"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = PROJECT_ROOT / "experiments" / "results"

REPETITIONS = 5
INITIAL_QUOTA_GB = 2
PREPARATION_CONSUMPTION_GB = 1
REQUEST_GB = 0.8

BYTES_PER_GB = 1_000_000_000
REQUEST_TIMEOUT = 30


def create_test_account(owner_id):
    response = requests.post(
        f"{API_BASE}/accounts",
        json={
            "owner_id": owner_id,
            "initial_quota_gb": INITIAL_QUOTA_GB,
        },
        timeout=REQUEST_TIMEOUT,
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
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def consume_quota(delegation_ref, requested_gb, enforcement_point):
    """
    Return both successful authorization decisions and HTTP errors.

    HTTP 400 is recorded as a rejected request.
    Other HTTP errors are raised because they may indicate
    an unexpected API or server failure.
    """
    started = time.perf_counter()

    try:
        response = requests.post(
            f"{API_BASE}/consumption",
            json={
                "delegation_ref": delegation_ref,
                "requested_gb": requested_gb,
                "enforcement_point": enforcement_point,
            },
            timeout=REQUEST_TIMEOUT,
        )

        elapsed_ms = (time.perf_counter() - started) * 1000

        if response.status_code == 400:
            return {
                "enforcement_point": enforcement_point,
                "requested_bytes": int(requested_gb * BYTES_PER_GB),
                "authorized_bytes": 0,
                "outcome": "http_400_error",
                "api_latency_ms": None,
                "round_trip_ms": round(elapsed_ms, 3),
                "http_status": 400,
                "error": response.text,
            }

        response.raise_for_status()

        result = response.json()

        return {
            "enforcement_point": enforcement_point,
            "requested_bytes": result["requested_bytes"],
            "authorized_bytes": result["authorized_bytes"],
            "outcome": result["outcome"],
            "api_latency_ms": result.get("latency_ms"),
            "round_trip_ms": round(elapsed_ms, 3),
            "http_status": response.status_code,
            "error": "",
            "transaction_ref": result.get("transaction_ref"),
            "remaining_bytes": result.get("remaining_bytes"),
        }

    except requests.RequestException:
        raise


def run_one_experiment(run_number):
    suffix = (
        f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}"
        f"_{run_number}"
    )

    owner_id = f"m1-e2-owner-{suffix}"
    delegatee_id = f"m1-e2-delegatee-{suffix}"

    print(f"\nPreparing run {run_number}...")

    create_test_account(owner_id)

    delegation = create_test_delegation(
        owner_id,
        delegatee_id,
    )

    delegation_ref = str(delegation["delegation_ref"]).strip()

    # Consume 1 GB from the 2 GB delegation.
    # Exactly 1 GB should remain before concurrency.
    preparation = consume_quota(
        delegation_ref,
        PREPARATION_CONSUMPTION_GB,
        "B1",
    )

    if preparation["authorized_bytes"] != BYTES_PER_GB:
        raise RuntimeError(
            f"Run {run_number}: preparation failed. "
            f"Expected 1 GB authorization, got "
            f"{preparation['authorized_bytes']} bytes."
        )

    print(
        f"Run {run_number}: delegation prepared; "
        f"remaining quota = 1,000,000,000 bytes."
    )

    barrier = threading.Barrier(2)

    def concurrent_request(point):
        barrier.wait()

        return consume_quota(
            delegation_ref,
            REQUEST_GB,
            point,
        )

    # Start B1 and B2 requests concurrently.
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=2
    ) as executor:

        future_b1 = executor.submit(
            concurrent_request,
            "B1",
        )

        future_b2 = executor.submit(
            concurrent_request,
            "B2",
        )

        result_b1 = future_b1.result()
        result_b2 = future_b2.result()

    results = [result_b1, result_b2]

    total_authorized = sum(
        item["authorized_bytes"] for item in results
    )

    expected_available = BYTES_PER_GB

    overshoot_bytes = max(
        0,
        total_authorized - expected_available,
    )

    latencies = [
        item["round_trip_ms"] for item in results
    ]

    return {
        "run_number": run_number,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "delegation_ref": delegation_ref,
        "expected_available_bytes": expected_available,
        "total_requested_bytes": sum(
            item["requested_bytes"] for item in results
        ),
        "total_authorized_bytes": total_authorized,
        "overshoot_bytes": overshoot_bytes,
        "quota_check_passed": total_authorized <= expected_available,

        "b1_requested_bytes": result_b1["requested_bytes"],
        "b1_authorized_bytes": result_b1["authorized_bytes"],
        "b1_outcome": result_b1["outcome"],
        "b1_http_status": result_b1["http_status"],
        "b1_api_latency_ms": result_b1["api_latency_ms"],
        "b1_round_trip_ms": result_b1["round_trip_ms"],
        "b1_transaction_ref": result_b1.get("transaction_ref"),

        "b2_requested_bytes": result_b2["requested_bytes"],
        "b2_authorized_bytes": result_b2["authorized_bytes"],
        "b2_outcome": result_b2["outcome"],
        "b2_http_status": result_b2["http_status"],
        "b2_api_latency_ms": result_b2["api_latency_ms"],
        "b2_round_trip_ms": result_b2["round_trip_ms"],
        "b2_transaction_ref": result_b2.get("transaction_ref"),

        "run_max_round_trip_ms": round(max(latencies), 3),
    }


def main():
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime(
        "%Y%m%d_%H%M%S"
    )

    output_file = (
        RESULTS_DIR
        / f"m1_e2_concurrency_{timestamp}.csv"
    )

    rows = []

    print("=" * 60)
    print("M1-E2: CONCURRENT MULTI-CLIENT CONSUMPTION")
    print("=" * 60)
    print(f"Repetitions: {REPETITIONS}")
    print("Concurrent clients: 2")
    print("Enforcement points: B1 and B2")
    print("Initial delegation: 2 GB")
    print("Preparation consumption: 1 GB")
    print("Remaining quota: 1 GB")
    print("Concurrent requests: 0.8 GB each")
    print(f"Output: {output_file}")
    print("=" * 60)

    for run_number in range(1, REPETITIONS + 1):

        row = run_one_experiment(run_number)
        rows.append(row)

        # Save after each completed run so earlier results
        # remain available if a later run fails.
        with output_file.open(
            "w",
            newline="",
            encoding="utf-8",
        ) as file:

            writer = csv.DictWriter(
                file,
                fieldnames=list(rows[0].keys()),
            )

            writer.writeheader()
            writer.writerows(rows)

        print(
            f"\nRun {run_number}: "
            f"authorized={row['total_authorized_bytes']:,} bytes, "
            f"overshoot={row['overshoot_bytes']:,} bytes, "
            f"passed={row['quota_check_passed']}"
        )

        print(
            f"B1: {row['b1_authorized_bytes']:,} bytes "
            f"({row['b1_outcome']})"
        )

        print(
            f"B2: {row['b2_authorized_bytes']:,} bytes "
            f"({row['b2_outcome']})"
        )

    latencies = [
        row["run_max_round_trip_ms"] for row in rows
    ]

    print("\n" + "=" * 60)
    print("M1-E2 RESULTS SUMMARY")
    print("=" * 60)

    print(f"Completed runs: {len(rows)}/{REPETITIONS}")

    print(
        "Quota checks passed: "
        f"{sum(row['quota_check_passed'] for row in rows)}"
        f"/{len(rows)}"
    )

    print(
        "Maximum observed overshoot: "
        f"{max(row['overshoot_bytes'] for row in rows):,} bytes"
    )

    print(
        "Median maximum round-trip latency: "
        f"{median(latencies):.3f} ms"
    )

    print(f"\nResults saved to:\n{output_file}")
    print("=" * 60)


if __name__ == "__main__":
    main()
