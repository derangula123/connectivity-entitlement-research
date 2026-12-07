"""P07-C3: Controlled comparative revocation benchmark."""
import csv
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
load_dotenv(Path(__file__).with_name(".env"))

from quota_service import (
    QuotaError, create_quota_account, create_delegation,
    authorize_consumption,
)
from partition_service import (
    allocate_partition, authorize_partition_consumption,
    sync_partition_state,
)
from voucher_service import (
    issue_voucher, redeem_voucher, sync_voucher_state,
)
from revocation_service import request_revocation, propagate_revocation

MB = 1_000_000
REPETITIONS = 5
RUN_ID = uuid4().hex[:12]
RESULTS = Path(__file__).resolve().parent.parent / "experiments" / "results"
OUTPUT = RESULTS / f"C3_comparative_revocation_{RUN_ID}.csv"


def timed(function, **kwargs):
    started = time.perf_counter()
    result = function(**kwargs)
    return result, (time.perf_counter() - started) * 1000


def prepare(mechanism, repetition):
    suffix = f"C3-{RUN_ID}-{mechanism}-{repetition}"
    owner = f"{suffix}-owner"
    points = [f"{suffix}-B1", f"{suffix}-B2"]

    create_quota_account(owner_id=owner, total_quota_bytes=2000 * MB)
    delegation = create_delegation(
        delegator_id=owner,
        delegatee_id=f"{suffix}-user",
        quota_bytes=2000 * MB,
        duration_hours=24,
    )
    ref = delegation["delegation_ref"]
    vouchers = {}

    for point in points:
        if mechanism == "M2":
            allocate_partition(
                delegation_ref=ref,
                enforcement_point=point,
                quota_bytes=1000 * MB,
            )
        elif mechanism == "M3":
            voucher = issue_voucher(
                delegation_ref=ref,
                enforcement_point=point,
                value_bytes=1000 * MB,
            )
            vouchers[point] = voucher["voucher_ref"]

    config = {"ref": ref, "points": points, "vouchers": vouchers}

    for point in points:
        result = authorize(config, mechanism, point, 100 * MB)
        assert result["authorized_bytes"] == 100 * MB, (
            f"Initial authorization failed: {mechanism} {point}"
        )

        if mechanism == "M2":
            sync_partition_state(ref, point)
        elif mechanism == "M3":
            sync_voucher_state(ref, point)

    return config


def authorize(config, mechanism, point, requested_bytes):
    if mechanism == "M1":
        return authorize_consumption(
            delegation_ref=config["ref"],
            enforcement_point=point,
            requested_bytes=requested_bytes,
        )
    if mechanism == "M2":
        return authorize_partition_consumption(
            delegation_ref=config["ref"],
            enforcement_point=point,
            requested_bytes=requested_bytes,
        )
    return redeem_voucher(
        voucher_ref=config["vouchers"][point],
        enforcement_point=point,
        requested_bytes=requested_bytes,
    )


def rejected_probe(config, mechanism, point):
    try:
        result = authorize(config, mechanism, point, 50 * MB)
    except QuotaError as exc:
        if mechanism == "M1" and "not active: revoked" in str(exc):
            return 0, "rejected_by_revocation_exception"
        raise

    authorized = int(result["authorized_bytes"])
    assert authorized == 0, (
        f"Post-revocation authorization occurred: {mechanism} "
        f"{point} authorized {authorized} bytes"
    )
    return authorized, result.get("outcome", "rejected")


def execute(mechanism, repetition):
    config = prepare(mechanism, repetition)
    ref = config["ref"]
    points = config["points"]
    revocation_mechanism = {
        "M1": "centralized",
        "M2": "exclusive_partition",
        "M3": "voucher",
    }[mechanism]

    request_kwargs = {
        "delegation_ref": ref,
        "mechanism": revocation_mechanism,
    }
    if mechanism != "M1":
        request_kwargs["enforcement_points"] = points

    requested, request_ms = timed(request_revocation, **request_kwargs)
    expected = "revoked" if mechanism == "M1" else "revocation_pending"
    assert requested["status"] == expected

    propagation = {}
    if mechanism != "M1":
        for point in points:
            result, operation_ms = timed(
                propagate_revocation,
                delegation_ref=ref,
                enforcement_point=point,
                mechanism=revocation_mechanism,
            )
            propagation[point] = {
                "result": result,
                "operation_ms": operation_ms,
            }

        assert propagation[points[-1]]["result"]["status"] == "revoked"

    rows = []
    for point in points:
        authorized, outcome = rejected_probe(config, mechanism, point)

        if mechanism == "M1":
            delay = None
            operation_ms = None
            additional = 0
        else:
            data = propagation[point]
            delay = data["result"]["propagation_delay_ms"]
            operation_ms = data["operation_ms"]
            additional = data["result"]["additional_authorized_bytes"]

        assert additional == 0, (
            f"Unexpected post-request consumption: {mechanism} {point}"
        )

        rows.append({
            "run_id": RUN_ID,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "mechanism": mechanism,
            "repetition": repetition,
            "delegation_ref": ref,
            "enforcement_point": point,
            "request_latency_ms": round(request_ms, 3),
            "recorded_propagation_delay_ms": delay,
            "propagation_operation_ms": (
                round(operation_ms, 3)
                if operation_ms is not None else None
            ),
            "additional_authorized_bytes": additional,
            "post_revocation_authorized_bytes": authorized,
            "post_revocation_outcome": outcome,
        })

    return rows


def main():
    RESULTS.mkdir(parents=True, exist_ok=True)
    print("C3 RUN ID:", RUN_ID)
    print("Repetitions:", REPETITIONS)
    print("Output:", OUTPUT)

    rows = []
    for repetition in range(1, REPETITIONS + 1):
        for mechanism in ("M1", "M2", "M3"):
            results = execute(mechanism, repetition)
            rows.extend(results)
            print(
                "PASS:",
                mechanism,
                "repetition", repetition,
                "request_ms", results[0]["request_latency_ms"],
                "propagation_ms",
                [r["recorded_propagation_delay_ms"] for r in results],
            )

    with OUTPUT.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    assert len(rows) == REPETITIONS * 3 * 2
    print("C3 PASSED:", len(rows), "enforcement-point observations")
    print("CSV:", OUTPUT)


if __name__ == "__main__":
    main()
