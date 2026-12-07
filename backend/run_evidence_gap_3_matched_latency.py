"""Evidence Gap 3: interleaved same-run authorization latency comparison."""

import csv
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

BACKEND = Path(__file__).resolve().parent
load_dotenv(BACKEND / ".env")

from run_c1_comparative_latency import setup, authorize, percentile

MB = 1_000_000
WARMUP = 10
MEASURED = 100
RUN_ID = uuid4().hex[:12]

RESULTS = BACKEND.parent / "experiments" / "results"


def no_check(requested_bytes, enforcement_point):
    if not isinstance(requested_bytes, int) or requested_bytes <= 0:
        raise ValueError("Invalid requested_bytes")
    if not enforcement_point:
        raise ValueError("Missing enforcement_point")

    return {
        "authorized_bytes": requested_bytes,
        "outcome": "approved",
        "transaction_ref": None,
    }


def main():
    mechanisms = ["NO_CHECK", "M1", "M2", "M3"]
    configurations = {}

    print("STEP 237 — MATCHED LATENCY BENCHMARK")
    print("Run ID:", RUN_ID)
    print("Preparing fresh experimental delegations...")

    for mechanism in ("M1", "M2", "M3"):
        configurations[mechanism] = setup(mechanism)

    baseline_point = f"EG3-BASELINE-{RUN_ID}"
    observations = []

    for phase, count in (("warmup", WARMUP), ("measured", MEASURED)):
        print("Phase:", phase)

        for index in range(count):
            offset = index % len(mechanisms)
            order = mechanisms[offset:] + mechanisms[:offset]

            for mechanism in order:
                started = time.perf_counter()

                if mechanism == "NO_CHECK":
                    result = no_check(MB, baseline_point)
                else:
                    result = authorize(
                        mechanism,
                        configurations[mechanism],
                    )

                elapsed_ms = (time.perf_counter() - started) * 1000

                if (
                    result["authorized_bytes"] != MB
                    or result["outcome"] != "approved"
                ):
                    raise RuntimeError(
                        f"Authorization failed: {mechanism}: {result}"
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
                })

    RESULTS.mkdir(parents=True, exist_ok=True)
    output = RESULTS / f"evidence_gap_3_matched_latency_{RUN_ID}.csv"

    with output.open("x", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=list(observations[0])
        )
        writer.writeheader()
        writer.writerows(observations)

    print("\nMEASURED LATENCY RESULTS")
    print("-" * 65)

    for mechanism in mechanisms:
        values = [
            row["latency_ms"]
            for row in observations
            if row["phase"] == "measured"
            and row["mechanism"] == mechanism
        ]

        print(
            mechanism,
            "n=", len(values),
            "mean_ms=", round(statistics.mean(values), 6),
            "median_ms=", round(statistics.median(values), 6),
            "p95_ms=", round(percentile(values, 95), 6),
        )

    print("\nEvidence:", output)
    print("PASS — Same-run latency measurements completed")


if __name__ == "__main__":
    main()
