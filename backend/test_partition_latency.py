
import csv
import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from quota_service import create_quota_account, create_delegation
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)

BYTES_PER_GB = 1_000_000_000
MB = 1_000_000

REQUESTS_PER_POINT = 100
REQUEST_BYTES = MB

ENFORCEMENT_POINTS = ["G6C-B1", "G6C-B2"]

RESULTS_DIR = (
    Path(__file__).resolve().parent.parent
    / "experiments"
    / "results"
)

RESULTS_FILE = RESULTS_DIR / "M2_G6C_latency.csv"


def calculate_statistics(values):
    ordered = sorted(values)

    return {
        "count": len(ordered),
        "mean_ms": round(statistics.mean(ordered), 3),
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(
            ordered[__import__("math").ceil(0.95 * len(ordered)) - 1],
            3,
        ),
        "min_ms": round(min(ordered), 3),
        "max_ms": round(max(ordered), 3),
    }


def main():
    suffix = uuid4().hex[:12]

    owner_id = f"m2-g6c-owner-{suffix}"
    delegatee_id = f"m2-g6c-user-{suffix}"

    print("=" * 70)
    print("M2-G6-C: ENFORCEMENT LATENCY")
    print("=" * 70)

    # 1. Create a fresh delegation.
    print("\n[1] Creating fresh 2 GB delegation...")

    create_quota_account(owner_id, 2 * BYTES_PER_GB)

    delegation = create_delegation(
        delegator_id=owner_id,
        delegatee_id=delegatee_id,
        quota_bytes=2 * BYTES_PER_GB,
        duration_hours=24,
    )

    delegation_ref = delegation["delegation_ref"]
    print("Delegation reference:", delegation_ref)

    # 2. Allocate isolated partitions.
    print("\n[2] Allocating 1 GB to each enforcement point...")

    for point in ENFORCEMENT_POINTS:
        partition = allocate_partition(
            delegation_ref,
            point,
            BYTES_PER_GB,
        )
        print(point, partition)

    # 3. Execute sequential latency measurements.
    print("\n[3] Executing 200 authorization requests...")

    observations = []

    for point in ENFORCEMENT_POINTS:
        print(f"\nMeasuring {point}...")

        for request_number in range(1, REQUESTS_PER_POINT + 1):

            client_start = time.perf_counter()

            result = authorize_partition_consumption(
                delegation_ref=delegation_ref,
                enforcement_point=point,
                requested_bytes=REQUEST_BYTES,
            )

            client_end = time.perf_counter()

            client_latency_ms = (
                client_end - client_start
            ) * 1000

            assert result["authorized_bytes"] == REQUEST_BYTES
            assert result["outcome"] == "approved"

            observations.append({
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "delegation_ref": delegation_ref,
                "enforcement_point": point,
                "request_number": request_number,
                "transaction_ref": result["transaction_ref"],
                "requested_bytes": REQUEST_BYTES,
                "authorized_bytes": result["authorized_bytes"],
                "outcome": result["outcome"],
                "service_latency_ms": result["latency_ms"],
                "client_round_trip_ms": round(client_latency_ms, 3),
            })

            if request_number % 20 == 0:
                print(
                    f"{point}: {request_number}/"
                    f"{REQUESTS_PER_POINT} completed"
                )

    # 4. Validate quota consumption.
    print("\n[4] Validating quota consumption...")

    for point in ENFORCEMENT_POINTS:
        point_results = [
            item for item in observations
            if item["enforcement_point"] == point
        ]

        total_authorized = sum(
            item["authorized_bytes"] for item in point_results
        )

        assert len(point_results) == REQUESTS_PER_POINT
        assert total_authorized == 100 * MB

        print({
            "enforcement_point": point,
            "requests": len(point_results),
            "authorized_bytes": total_authorized,
        })

    # 5. Calculate latency statistics.
    print("\n[5] Calculating latency statistics...")

    summaries = []

    for point in ENFORCEMENT_POINTS:
        point_results = [
            item for item in observations
            if item["enforcement_point"] == point
        ]

        service_values = [
            item["service_latency_ms"] for item in point_results
        ]

        client_values = [
            item["client_round_trip_ms"] for item in point_results
        ]

        summary = {
            "enforcement_point": point,
            "service_latency": calculate_statistics(service_values),
            "client_round_trip": calculate_statistics(client_values),
        }

        summaries.append(summary)
        print(json.dumps(summary, indent=2))

    # 6. Synchronize only after measurements are complete.
    print("\n[6] Synchronizing both partitions...")

    sync_results = {}

    for point in ENFORCEMENT_POINTS:
        sync_results[point] = sync_partition_state(
            delegation_ref,
            point,
        )
        print(point, sync_results[point])

        assert (
            sync_results[point]["transactions_synchronized"]
            == REQUESTS_PER_POINT
        )

    # 7. Save raw observations and summary rows.
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    fields = [
        "record_type",
        "timestamp_utc",
        "delegation_ref",
        "enforcement_point",
        "request_number",
        "transaction_ref",
        "requested_bytes",
        "authorized_bytes",
        "outcome",
        "service_latency_ms",
        "client_round_trip_ms",
        "sample_count",
        "mean_ms",
        "median_ms",
        "p95_ms",
        "min_ms",
        "max_ms",
    ]

    with RESULTS_FILE.open(
        "x",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()

        for item in observations:
            writer.writerow({
                "record_type": "observation",
                **item,
            })

        for summary in summaries:
            for metric_name, metric in [
                ("service_latency", summary["service_latency"]),
                ("client_round_trip", summary["client_round_trip"]),
            ]:
                writer.writerow({
                    "record_type": metric_name,
                    "delegation_ref": delegation_ref,
                    "enforcement_point": summary["enforcement_point"],
                    "sample_count": metric["count"],
                    "mean_ms": metric["mean_ms"],
                    "median_ms": metric["median_ms"],
                    "p95_ms": metric["p95_ms"],
                    "min_ms": metric["min_ms"],
                    "max_ms": metric["max_ms"],
                })

    print("\n" + "=" * 70)
    print("M2-G6-C EXECUTION SUMMARY")
    print("=" * 70)
    print("Delegation:", delegation_ref)
    print("Total observations:", len(observations))
    print("Results file:", RESULTS_FILE)
    print("Synchronization:", json.dumps(sync_results, indent=2))
    print("RESULT: EXECUTION CHECKS PASSED")


if __name__ == "__main__":
    main()
