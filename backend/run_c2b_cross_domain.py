import csv
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
)
from voucher_service import (
    issue_voucher,
    provision_voucher,
    redeem_voucher,
)

MB = 1_000_000
QUOTA = 100 * MB
REQUEST = 80 * MB
REPETITIONS = 5
RUN_ID = uuid4().hex[:12]

RESULTS_DIR = Path(__file__).resolve().parent.parent / "experiments" / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT = RESULTS_DIR / f"C2B_cross_domain_{RUN_ID}.csv"


def prepare(mechanism, repetition):
    suffix = f"{RUN_ID}-{mechanism}-{repetition}"
    owner = f"C2B-owner-{suffix}"
    delegatee = f"C2B-user-{suffix}"
    b1 = f"C2B-B1-{suffix}"
    b2 = f"C2B-B2-{suffix}"

    create_quota_account(owner, QUOTA)
    delegation = create_delegation(
        owner, delegatee, QUOTA, duration_hours=24
    )
    ref = delegation["delegation_ref"]
    voucher_ref = None

    if mechanism == "M2":
        allocate_partition(ref, b1, QUOTA // 2)
        allocate_partition(ref, b2, QUOTA // 2)

    elif mechanism == "M3":
        voucher_ref = issue_voucher(ref, b1, QUOTA)["voucher_ref"]

        # Deliberate duplicate provisioning to test cross-domain
        # consistency. Uses a fresh, isolated voucher.
        provision_voucher(voucher_ref, b2)

    return ref, b1, b2, voucher_ref


def authorize(mechanism, config, point):
    ref, _, _, voucher_ref = config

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
    barrier = threading.Barrier(2)

    def worker(point):
        try:
            barrier.wait(timeout=30)
            started = time.perf_counter()
            result = authorize(mechanism, config, point)
            elapsed_ms = (time.perf_counter() - started) * 1000

            return {
                "point": point,
                "authorized": int(result["authorized_bytes"]),
                "outcome": result["outcome"],
                "latency_ms": round(elapsed_ms, 3),
                "error": "",
            }
        except Exception as exc:
            return {
                "point": point,
                "authorized": 0,
                "outcome": "error",
                "latency_ms": None,
                "error": f"{type(exc).__name__}: {exc}",
            }

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(worker, config[1]),
            executor.submit(worker, config[2]),
        ]
        responses = [future.result(timeout=120) for future in futures]

    total = sum(r["authorized"] for r in responses)
    errors = [r["error"] for r in responses if r["error"]]

    return {
        "run_id": RUN_ID,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mechanism": mechanism,
        "repetition": repetition,
        "delegation_ref": config[0],
        "voucher_ref": config[3] or "",
        "b1_point": config[1],
        "b2_point": config[2],
        "delegation_quota_bytes": QUOTA,
        "total_requested_bytes": 2 * REQUEST,
        "b1_authorized_bytes": responses[0]["authorized"],
        "b2_authorized_bytes": responses[1]["authorized"],
        "b1_outcome": responses[0]["outcome"],
        "b2_outcome": responses[1]["outcome"],
        "total_authorized_bytes": total,
        "overshoot_bytes": max(0, total - QUOTA),
        "error_count": len(errors),
        "error_details": " | ".join(errors),
        "max_latency_ms": max(
            (r["latency_ms"] for r in responses
             if r["latency_ms"] is not None),
            default=0,
        ),
    }


def main():
    print("C2-B RUN ID:", RUN_ID)
    rows = []

    for repetition in range(1, REPETITIONS + 1):
        for mechanism in ("M1", "M2", "M3"):
            result = execute_run(mechanism, repetition)
            rows.append(result)

            print(
                mechanism,
                "repetition=", repetition,
                "B1=", result["b1_authorized_bytes"],
                "B2=", result["b2_authorized_bytes"],
                "total=", result["total_authorized_bytes"],
                "overshoot=", result["overshoot_bytes"],
                "errors=", result["error_count"],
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
            "total_overshoot=",
            sum(r["overshoot_bytes"] for r in selected),
            "total_errors=",
            sum(r["error_count"] for r in selected),
        )

    print("C2-B COMPLETE")


if __name__ == "__main__":
    main()
