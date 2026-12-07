import csv
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from quota_service import create_quota_account, create_delegation
from partition_service import allocate_partition
from voucher_service import issue_voucher

MB = 1_000_000
QUOTA = 2_000 * MB
REPETITIONS = 10
RUN_ID = uuid4().hex[:12]

RESULTS = Path(__file__).resolve().parent.parent / "experiments" / "results"
CSV_PATH = RESULTS / f"C5_setup_overhead_{RUN_ID}.csv"


def percentile(values, p):
    ordered = sorted(values)
    position = (len(ordered) - 1) * p / 100
    lower = int(position)
    fraction = position - lower
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def main():
    observations = []

    print("C5 RUN ID:", RUN_ID)
    print("Repetitions per mechanism:", REPETITIONS)
    print("Quota bytes:", QUOTA)

    for repetition in range(1, REPETITIONS + 1):
        order = ["M2", "M3"] if repetition % 2 else ["M3", "M2"]

        for mechanism in order:
            owner = f"C5-{mechanism}-owner-{RUN_ID}-{repetition}"
            delegatee = f"C5-{mechanism}-user-{RUN_ID}-{repetition}"
            point = f"C5-{mechanism}-EP-{RUN_ID}-{repetition}"

            create_quota_account(owner, QUOTA)

            delegation = create_delegation(
                owner,
                delegatee,
                QUOTA,
                duration_hours=24,
            )

            delegation_ref = delegation["delegation_ref"]

            start = time.perf_counter()

            if mechanism == "M2":
                result = allocate_partition(
                    delegation_ref,
                    point,
                    QUOTA,
                )
            else:
                result = issue_voucher(
                    delegation_ref,
                    point,
                    QUOTA,
                )

            elapsed_ms = (time.perf_counter() - start) * 1000

            if mechanism == "M2":
                assert result["status"] == "active"
            else:
                assert result["value_bytes"] == QUOTA
                assert result["enforcement_point"] == point

            observations.append({
                "run_id": RUN_ID,
                "repetition": repetition,
                "mechanism": mechanism,
                "delegation_ref": delegation_ref,
                "enforcement_point": point,
                "quota_bytes": QUOTA,
                "setup_latency_ms": round(elapsed_ms, 6),
                "completed_at_utc": datetime.now(timezone.utc).isoformat(),
                "outcome": "success",
            })

            print(
                f"Repetition={repetition:02d} "
                f"Mechanism={mechanism} "
                f"SetupLatency={elapsed_ms:.3f}ms "
                f"Status=success"
            )

    RESULTS.mkdir(parents=True, exist_ok=True)

    with CSV_PATH.open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(observations[0]))
        writer.writeheader()
        writer.writerows(observations)

    print("\nC5 SETUP SUMMARY")
    print("-" * 65)

    for mechanism in ["M2", "M3"]:
        values = [
            row["setup_latency_ms"]
            for row in observations
            if row["mechanism"] == mechanism
        ]

        assert len(values) == REPETITIONS

        print(
            mechanism,
            "count=", len(values),
            "mean_ms=", round(statistics.mean(values), 3),
            "median_ms=", round(statistics.median(values), 3),
            "p95_ms=", round(percentile(values, 95), 3),
            "min_ms=", round(min(values), 3),
            "max_ms=", round(max(values), 3),
        )

    print("CSV:", CSV_PATH)
    print("C5 SETUP BENCHMARK COMPLETE")


if __name__ == "__main__":
    main()
