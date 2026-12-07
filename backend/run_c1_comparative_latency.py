import csv
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent / ".env")

from quota_service import (
    create_quota_account,
    create_delegation,
    authorize_consumption,
)
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)
from voucher_service import (
    issue_voucher,
    redeem_voucher,
    sync_voucher_state,
)

MB = 1_000_000
WARMUP = 10
MEASURED = 100
RUN_ID = uuid4().hex[:12]

RESULTS = Path(__file__).resolve().parent.parent / "experiments" / "results"
RESULTS.mkdir(parents=True, exist_ok=True)
CSV_PATH = RESULTS / f"C1_comparative_latency_{RUN_ID}.csv"

def percentile(values, p):
    values = sorted(values)
    position = (len(values) - 1) * p / 100
    lower = int(position)
    fraction = position - lower
    return values[lower] * (1 - fraction) + values[min(lower + 1, len(values) - 1)] * fraction

def setup(mechanism):
    owner = f"C1-{mechanism}-owner-{RUN_ID}"
    delegatee = f"C1-{mechanism}-user-{RUN_ID}"
    point = f"C1-{mechanism}-EP-{RUN_ID}"

    create_quota_account(owner, 2_000 * MB)
    delegation = create_delegation(owner, delegatee, 2_000 * MB, duration_hours=24)
    ref = delegation["delegation_ref"]

    if mechanism == "M2":
        allocate_partition(ref, point, 2_000 * MB)
    elif mechanism == "M3":
        voucher = issue_voucher(ref, point, 2_000 * MB)
        return ref, point, voucher["voucher_ref"]

    return ref, point, None

def authorize(mechanism, configuration):
    ref, point, voucher_ref = configuration

    if mechanism == "M1":
        return authorize_consumption(
            delegation_ref=ref,
            requested_bytes=MB,
            enforcement_point=point,
        )
    if mechanism == "M2":
        return authorize_partition_consumption(
            delegation_ref=ref,
            enforcement_point=point,
            requested_bytes=MB,
        )
    return redeem_voucher(
        voucher_ref=voucher_ref,
        enforcement_point=point,
        requested_bytes=MB,
    )

def main():
    mechanisms = ["M1", "M2", "M3"]
    configurations = {}

    print("C1 RUN ID:", RUN_ID)
    print("Preparing isolated delegations...")

    for mechanism in mechanisms:
        configurations[mechanism] = setup(mechanism)
        print(mechanism, configurations[mechanism])

    observations = []

    for phase, count in [("warmup", WARMUP), ("measured", MEASURED)]:
        print("Starting", phase)

        for index in range(count):
            order = mechanisms[index % 3:] + mechanisms[:index % 3]

            for mechanism in order:
                start = time.perf_counter()
                result = authorize(mechanism, configurations[mechanism])
                elapsed_ms = (time.perf_counter() - start) * 1000

                if result["authorized_bytes"] != MB or result["outcome"] != "approved":
                    raise RuntimeError(
                        f"Unexpected authorization: {mechanism} {result}"
                    )

                observations.append({
                    "run_id": RUN_ID,
                    "phase": phase,
                    "mechanism": mechanism,
                    "request_number": index + 1,
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "latency_ms": round(elapsed_ms, 6),
                    "requested_bytes": MB,
                    "authorized_bytes": result["authorized_bytes"],
                    "outcome": result["outcome"],
                    "transaction_ref": result["transaction_ref"],
                })

            if (index + 1) % 20 == 0:
                print(phase, index + 1, "/", count)

    with CSV_PATH.open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(observations[0]))
        writer.writeheader()
        writer.writerows(observations)

    print("CSV:", CSV_PATH)

    for mechanism in mechanisms:
        values = [
            row["latency_ms"]
            for row in observations
            if row["phase"] == "measured"
            and row["mechanism"] == mechanism
        ]
        print(
            mechanism,
            "count=", len(values),
            "mean_ms=", round(statistics.mean(values), 3),
            "median_ms=", round(statistics.median(values), 3),
            "p95_ms=", round(percentile(values, 95), 3),
            "min_ms=", round(min(values), 3),
            "max_ms=", round(max(values), 3),
        )

    print("Synchronizing M2 and M3 after measurements...")
    for mechanism, sync_function in [
        ("M2", sync_partition_state),
        ("M3", sync_voucher_state),
    ]:
        ref, point, _ = configurations[mechanism]
        result = sync_function(ref, point)
        print(mechanism, "sync:", result)
        if result["transactions_synchronized"] != WARMUP + MEASURED:
            raise RuntimeError(f"{mechanism} sync count mismatch: {result}")

    print("C1 COMPLETE")

if __name__ == "__main__":
    main()
