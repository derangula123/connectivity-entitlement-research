
import csv
import math
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx


# ---------------------------------------------------------
# M1-E6: Enforcement Latency Baseline
# ---------------------------------------------------------

BASE_URL = "http://127.0.0.1:8000"

DELEGATION_REF = "253a8740-97c6-4b5f-9142-b0df87752156"
ENFORCEMENT_POINT = "B1"

REQUEST_GB = 0.001  # 1 MB (decimal GB)
REQUEST_BYTES = 1_000_000

WARMUP_REQUESTS = 10
MEASURED_REQUESTS = 100

OUTPUT_DIR = (
    Path(__file__).resolve().parent.parent
    / "experiments"
    / "results"
    / "M1_E6"
)

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
CSV_PATH = OUTPUT_DIR / f"M1_E6_latency_{timestamp}.csv"
SUMMARY_PATH = OUTPUT_DIR / f"M1_E6_latency_summary_{timestamp}.txt"


def percentile(values, percentile_value):
    """Calculate percentile using linear interpolation."""
    ordered = sorted(values)

    if not ordered:
        return None

    position = (len(ordered) - 1) * percentile_value / 100
    lower = math.floor(position)
    upper = math.ceil(position)

    if lower == upper:
        return ordered[lower]

    return (
        ordered[lower] * (upper - position)
        + ordered[upper] * (position - lower)
    )


def send_baseline(client):
    started = time.perf_counter()

    response = client.get(
        f"{BASE_URL}/experiments/m1-e6/baseline"
    )

    elapsed_ms = (time.perf_counter() - started) * 1000

    response.raise_for_status()
    data = response.json()

    if data.get("database_result") != 1:
        raise RuntimeError(f"Unexpected baseline response: {data}")

    return {
        "condition": "baseline",
        "http_status": response.status_code,
        "client_latency_ms": round(elapsed_ms, 3),
        "server_latency_ms": data.get("database_round_trip_ms"),
        "outcome": "success",
    }


def send_m1(client):
    payload = {
        "delegation_ref": DELEGATION_REF,
        "requested_gb": REQUEST_GB,
        "enforcement_point": ENFORCEMENT_POINT,
    }

    started = time.perf_counter()

    response = client.post(
        f"{BASE_URL}/consumption",
        json=payload,
    )

    elapsed_ms = (time.perf_counter() - started) * 1000

    if response.status_code != 200:
        raise RuntimeError(
            f"M1 request failed: HTTP {response.status_code}; "
            f"response={response.text}"
        )

    data = response.json()

    if data.get("authorized_bytes") != REQUEST_BYTES:
        raise RuntimeError(
            f"Unexpected authorization amount: {data}"
        )

    return {
        "condition": "m1_centralized",
        "http_status": response.status_code,
        "client_latency_ms": round(elapsed_ms, 3),
        "server_latency_ms": data.get("latency_ms"),
        "outcome": data.get("outcome"),
    }


def save_csv(records):
    fieldnames = [
        "sequence",
        "phase",
        "condition",
        "http_status",
        "client_latency_ms",
        "server_latency_ms",
        "outcome",
        "timestamp_utc",
    ]

    with CSV_PATH.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()

        for record in records:
            writer.writerow(record)


def summarize(records):
    baseline = [
        r["client_latency_ms"]
        for r in records
        if r["phase"] == "measured"
        and r["condition"] == "baseline"
    ]

    m1 = [
        r["client_latency_ms"]
        for r in records
        if r["phase"] == "measured"
        and r["condition"] == "m1_centralized"
    ]

    baseline_server = [
        r["server_latency_ms"]
        for r in records
        if r["phase"] == "measured"
        and r["condition"] == "baseline"
    ]

    m1_server = [
        r["server_latency_ms"]
        for r in records
        if r["phase"] == "measured"
        and r["condition"] == "m1_centralized"
    ]

    def stats(values):
        return {
            "count": len(values),
            "mean": statistics.mean(values),
            "median": statistics.median(values),
            "p95": percentile(values, 95),
        }

    b = stats(baseline)
    m = stats(m1)
    bs = stats(baseline_server)
    ms = stats(m1_server)

    lines = [
        "M1-E6: ENFORCEMENT LATENCY BASELINE",
        "=" * 55,
        f"Generated UTC: {datetime.now(timezone.utc).isoformat()}",
        f"Delegation reference: {DELEGATION_REF}",
        f"Enforcement point: {ENFORCEMENT_POINT}",
        f"Request size: {REQUEST_BYTES} bytes",
        f"Warm-up requests per condition: {WARMUP_REQUESTS}",
        f"Measured requests per condition: {MEASURED_REQUESTS}",
        "",
        "CLIENT-SIDE HTTP ROUND-TRIP LATENCY (ms)",
        "-" * 55,
        f"Baseline count: {b['count']}",
        f"Baseline mean: {b['mean']:.3f}",
        f"Baseline median: {b['median']:.3f}",
        f"Baseline P95: {b['p95']:.3f}",
        "",
        f"M1 count: {m['count']}",
        f"M1 mean: {m['mean']:.3f}",
        f"M1 median: {m['median']:.3f}",
        f"M1 P95: {m['p95']:.3f}",
        "",
        f"Mean additional latency: {m['mean'] - b['mean']:.3f} ms",
        f"Median additional latency: {m['median'] - b['median']:.3f} ms",
        "",
        "SERVER-REPORTED LATENCY (ms)",
        "-" * 55,
        f"Baseline DB mean: {bs['mean']:.3f}",
        f"Baseline DB median: {bs['median']:.3f}",
        f"Baseline DB P95: {bs['p95']:.3f}",
        f"M1 authorization mean: {ms['mean']:.3f}",
        f"M1 authorization median: {ms['median']:.3f}",
        f"M1 authorization P95: {ms['p95']:.3f}",
        "",
        "Interpretation note:",
        "Baseline is a read-only SELECT 1 database endpoint.",
        "M1 performs centralized delegated-quota authorization.",
        "These are different workloads; the latency difference",
        "is relative to this lightweight database reference.",
    ]

    SUMMARY_PATH.write_text("\n".join(lines), encoding="utf-8")

    print("\n".join(lines))
    print(f"\nCSV saved: {CSV_PATH}")
    print(f"Summary saved: {SUMMARY_PATH}")


def main():
    records = []

    with httpx.Client(
        timeout=30.0,
        trust_env=False,
    ) as client:

        print("Checking baseline endpoint...")
        client.get(
            f"{BASE_URL}/experiments/m1-e6/baseline"
        ).raise_for_status()

        print("Checking delegation and available quota...")
        account_response = client.get(
            f"{BASE_URL}/accounts/m1-e6-owner-20261109"
        )
        account_response.raise_for_status()

        account = account_response.json()

        print(account)

        required_bytes = (
            WARMUP_REQUESTS + MEASURED_REQUESTS
        ) * REQUEST_BYTES

        available_bytes = account["available_quota_bytes"]

        if available_bytes < required_bytes:
            raise RuntimeError(
                f"Insufficient quota. Required {required_bytes}; "
                f"available {available_bytes}."
            )

        print("\nStarting warm-up requests...")

        for index in range(WARMUP_REQUESTS):
            for condition, function in (
                ("baseline", send_baseline),
                ("m1_centralized", send_m1),
            ):
                function(client)

            print(f"Warm-up pair {index + 1}/{WARMUP_REQUESTS}")

        print("\nStarting measured requests...")

        for index in range(MEASURED_REQUESTS):
            # Alternate request order to reduce order bias.
            if index % 2 == 0:
                functions = (
                    ("baseline", send_baseline),
                    ("m1_centralized", send_m1),
                )
            else:
                functions = (
                    ("m1_centralized", send_m1),
                    ("baseline", send_baseline),
                )

            for condition, function in functions:
                result = function(client)

                record = {
                    "sequence": len(records) + 1,
                    "phase": "measured",
                    **result,
                    "timestamp_utc": datetime.now(
                        timezone.utc
                    ).isoformat(),
                }

                records.append(record)

            if (index + 1) % 10 == 0:
                save_csv(records)
                print(
                    f"Measured pairs: {index + 1}/"
                    f"{MEASURED_REQUESTS}"
                )

    save_csv(records)

    if len(records) != MEASURED_REQUESTS * 2:
        raise RuntimeError(
            f"Incomplete measurement set: {len(records)} records"
        )

    summarize(records)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\nEXPERIMENT STOPPED: {exc}", file=sys.stderr)
        print(
            "Any already completed M1 requests remain recorded "
            "in the database.",
            file=sys.stderr,
        )
        sys.exit(1)
