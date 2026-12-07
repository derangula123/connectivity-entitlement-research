"""P13 no-delegation-check function-call latency baseline."""

import csv
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

MB = 1_000_000
WARMUP = 10
MEASURED = 100
RUN_ID = uuid4().hex[:12]

RESULTS = (
    Path(__file__).resolve().parent.parent
    / "experiments"
    / "results"
)


def percentile(values, p):
    values = sorted(values)
    position = (len(values) - 1) * p / 100
    lower = int(position)
    fraction = position - lower

    return (
        values[lower] * (1 - fraction)
        + values[min(lower + 1, len(values) - 1)] * fraction
    )


def authorize_without_delegation_check(
    requested_bytes,
    enforcement_point,
):
    if not isinstance(requested_bytes, int):
        raise TypeError("requested_bytes must be an integer")

    if requested_bytes <= 0:
        raise ValueError("requested_bytes must be positive")

    if not enforcement_point:
        raise ValueError("enforcement_point is required")

    return {
        "authorized_bytes": requested_bytes,
        "outcome": "approved",
        "transaction_ref": None,
    }


def main():
    RESULTS.mkdir(parents=True, exist_ok=True)

    output = (
        RESULTS
        / f"P13_no_delegation_check_baseline_{RUN_ID}.csv"
    )

    observations = []
    point = f"P13-BASELINE-EP-{RUN_ID}"

    print("STEP 230 — NO-DELEGATION-CHECK BASELINE")
    print("RUN ID:", RUN_ID)
    print("Request size:", MB)
    print("Warmup:", WARMUP)
    print("Measured:", MEASURED)

    for phase, count in (
        ("warmup", WARMUP),
        ("measured", MEASURED),
    ):
        for index in range(count):
            start = time.perf_counter()

            result = authorize_without_delegation_check(
                requested_bytes=MB,
                enforcement_point=point,
            )

            elapsed_ms = (
                time.perf_counter() - start
            ) * 1000

            if (
                result["authorized_bytes"] != MB
                or result["outcome"] != "approved"
            ):
                raise RuntimeError(
                    "Unexpected baseline authorization result"
                )

            observations.append({
                "run_id": RUN_ID,
                "phase": phase,
                "mechanism": "NO_DELEGATION_CHECK",
                "request_number": index + 1,
                "timestamp_utc": datetime.now(
                    timezone.utc
                ).isoformat(),
                "latency_ms": round(elapsed_ms, 6),
                "requested_bytes": MB,
                "authorized_bytes": result[
                    "authorized_bytes"
                ],
                "outcome": result["outcome"],
                "transaction_ref": "",
            })

    with output.open(
        "x",
        newline="",
        encoding="utf-8",
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(observations[0]),
        )
        writer.writeheader()
        writer.writerows(observations)

    values = [
        row["latency_ms"]
        for row in observations
        if row["phase"] == "measured"
    ]

    print("Count:", len(values))
    print("Mean ms:", round(statistics.mean(values), 6))
    print("Median ms:", round(statistics.median(values), 6))
    print("P95 ms:", round(percentile(values, 95), 6))
    print("Minimum ms:", round(min(values), 6))
    print("Maximum ms:", round(max(values), 6))
    print("Evidence:", output)
    print("BASELINE COMPLETE")


if __name__ == "__main__":
    main()
