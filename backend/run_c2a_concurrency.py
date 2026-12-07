import csv
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from quota_service import create_quota_account, create_delegation, authorize_consumption
from partition_service import allocate_partition, authorize_partition_consumption
from voucher_service import issue_voucher, redeem_voucher

MB = 1_000_000
QUOTA = 100 * MB
REQUEST = 10 * MB
THREADS = 20
REPETITIONS = 5
RUN_ID = uuid4().hex[:12]

RESULTS_DIR = Path(__file__).resolve().parent.parent / "experiments" / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT = RESULTS_DIR / f"C2A_concurrency_{RUN_ID}.csv"


def prepare(mechanism, repetition):
    suffix = f"{RUN_ID}-{mechanism}-{repetition}"
    owner = f"C2A-owner-{suffix}"
    delegatee = f"C2A-user-{suffix}"
    point = f"C2A-EP-{suffix}"

    create_quota_account(owner, QUOTA)
    delegation = create_delegation(owner, delegatee, QUOTA, duration_hours=24)
    ref = delegation["delegation_ref"]

    voucher_ref = None

    if mechanism == "M2":
        allocate_partition(ref, point, QUOTA)
    elif mechanism == "M3":
        voucher_ref = issue_voucher(ref, point, QUOTA)["voucher_ref"]

    return ref, point, voucher_ref


def authorize(mechanism, config):
    ref, point, voucher_ref = config

    if mechanism == "M1":
        return authorize_consumption(
            delegation_ref=ref,
            requested_bytes=REQUEST,
            enforcement_point=point,
        )
    if mechanism == "M2":
        return authorize_partition_consumption(ref, point, REQUEST)
    return redeem_voucher(voucher_ref, point, REQUEST)


def execute_run(mechanism, repetition):
    config = prepare(mechanism, repetition)
    barrier = threading.Barrier(THREADS)

    def worker(index):
        try:
            barrier.wait(timeout=30)
            started = time.perf_counter()
            result = authorize(mechanism, config)
            elapsed_ms = (time.perf_counter() - started) * 1000

            return {
                "index": index,
                "authorized_bytes": int(result["authorized_bytes"]),
                "outcome": result["outcome"],
                "elapsed_ms": elapsed_ms,
                "error": "",
            }
        except Exception as exc:
            return {
                "index": index,
                "authorized_bytes": 0,
                "outcome": "error",
                "elapsed_ms": None,
                "error": f"{type(exc).__name__}: {exc}",
            }

    with ThreadPoolExecutor(max_workers=THREADS) as executor:
        futures = [executor.submit(worker, i) for i in range(THREADS)]
        responses = [future.result(timeout=120) for future in futures]

    authorized = sum(item["authorized_bytes"] for item in responses)
    errors = [item for item in responses if item["error"]]
    outcomes = Counter(item["outcome"] for item in responses)

    return {
        "run_id": RUN_ID,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mechanism": mechanism,
        "repetition": repetition,
        "delegation_ref": config[0],
        "enforcement_point": config[1],
        "quota_bytes": QUOTA,
        "total_requested_bytes": THREADS * REQUEST,
        "total_authorized_bytes": authorized,
        "overshoot_bytes": max(0, authorized - QUOTA),
        "approved": outcomes["approved"],
        "partially_approved": outcomes["partially_approved"],
        "rejected": outcomes["rejected"],
        "errors": len(errors),
        "error_details": " | ".join(item["error"] for item in errors),
        "max_request_latency_ms": round(
            max(
                (item["elapsed_ms"] for item in responses
                 if item["elapsed_ms"] is not None),
                default=0,
            ),
            3,
        ),
        "quota_check_passed": authorized <= QUOTA,
        "complete_without_errors": len(errors) == 0,
    }


def main():
    print("C2-A RUN ID:", RUN_ID)
    rows = []

    for repetition in range(1, REPETITIONS + 1):
        for mechanism in ("M1", "M2", "M3"):
            result = execute_run(mechanism, repetition)
            rows.append(result)

            print(
                mechanism,
                "repetition=", repetition,
                "authorized=", result["total_authorized_bytes"],
                "overshoot=", result["overshoot_bytes"],
                "errors=", result["errors"],
                "outcomes=",
                (result["approved"], result["partially_approved"], result["rejected"]),
            )

    with OUTPUT.open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    print("CSV:", OUTPUT)

    for mechanism in ("M1", "M2", "M3"):
        selected = [r for r in rows if r["mechanism"] == mechanism]
        print(
            mechanism,
            "runs=", len(selected),
            "total_overshoot=", sum(r["overshoot_bytes"] for r in selected),
            "total_errors=", sum(r["errors"] for r in selected),
        )

    if any(r["overshoot_bytes"] > 0 for r in rows):
        print("C2-A RESULT: QUOTA OVERSHOOT DETECTED")
    elif any(r["errors"] > 0 for r in rows):
        print("C2-A RESULT: NO OBSERVED OVERSHOOT; EXECUTION ERRORS REQUIRE REVIEW")
    else:
        print("C2-A RESULT: ALL RUNS COMPLETED WITHOUT OVERSHOOT")


if __name__ == "__main__":
    main()
