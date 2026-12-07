
from datetime import datetime, timezone
from uuid import uuid4
import json

from quota_service import create_quota_account, create_delegation
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)

BYTES_PER_GB = 1_000_000_000
MB = 1_000_000

B1 = "G6A-B1"
B2 = "G6A-B2"


def main():
    suffix = uuid4().hex[:12]

    owner_id = f"m2-g6a-owner-{suffix}"
    delegatee_id = f"m2-g6a-user-{suffix}"

    print("=" * 70)
    print("M2-G6-A: ACCOUNTING CONSISTENCY")
    print("=" * 70)

    # 1. Create a fresh delegation.
    print("\n[1] Creating fresh 2 GB delegation...")

    create_quota_account(
        owner_id,
        2 * BYTES_PER_GB
    )

    delegation = create_delegation(
        delegator_id=owner_id,
        delegatee_id=delegatee_id,
        quota_bytes=2 * BYTES_PER_GB,
        duration_hours=24,
    )

    delegation_ref = delegation["delegation_ref"]

    print("Delegation reference:", delegation_ref)

    # 2. Allocate independent local partitions.
    print("\n[2] Allocating 1 GB to each enforcement point...")

    b1_partition = allocate_partition(
        delegation_ref, B1, BYTES_PER_GB
    )

    b2_partition = allocate_partition(
        delegation_ref, B2, BYTES_PER_GB
    )

    print("B1:", b1_partition)
    print("B2:", b2_partition)

    # 3. Controlled consumption workload.
    workloads = {
        B1: [200, 300, 100],
        B2: [300, 200, 100],
    }

    results = {B1: [], B2: []}

    print("\n[3] Executing controlled consumption...")

    for enforcement_point, requests in workloads.items():
        for index, amount_mb in enumerate(requests, start=1):

            result = authorize_partition_consumption(
                delegation_ref,
                enforcement_point,
                amount_mb * MB,
            )

            results[enforcement_point].append(result)

            print(
                f"{enforcement_point} request {index} "
                f"({amount_mb} MB):"
            )
            print(json.dumps(result, indent=2))

            assert result["authorized_bytes"] == amount_mb * MB
            assert result["outcome"] == "approved"

    # 4. Verify local accounting returned by authorization.
    print("\n[4] Checking local accounting...")

    expected_per_point = 600 * MB

    for enforcement_point in [B1, B2]:
        point_results = results[enforcement_point]

        authorized_total = sum(
            item["authorized_bytes"] for item in point_results
        )

        final_consumed = point_results[-1]["consumed_quota_bytes"]

        assert authorized_total == expected_per_point
        assert final_consumed == expected_per_point

        print({
            "enforcement_point": enforcement_point,
            "transaction_count": len(point_results),
            "authorized_total_bytes": authorized_total,
            "final_local_consumed_bytes": final_consumed,
        })

    # 5. Capture transaction references before synchronization.
    transaction_refs = {
        point: [
            item["transaction_ref"]
            for item in results[point]
        ]
        for point in [B1, B2]
    }

    print("\n[5] Local transaction references:")
    print(json.dumps(transaction_refs, indent=2))

    # 6. Synchronize each enforcement point separately.
    print("\n[6] First synchronization...")

    first_sync = {}

    for enforcement_point in [B1, B2]:
        first_sync[enforcement_point] = sync_partition_state(
            delegation_ref,
            enforcement_point,
        )

        print(enforcement_point, first_sync[enforcement_point])

    assert first_sync[B1]["transactions_synchronized"] == 3
    assert first_sync[B2]["transactions_synchronized"] == 3

    # 7. Repeat synchronization to test idempotency.
    print("\n[7] Repeated synchronization...")

    second_sync = {}

    for enforcement_point in [B1, B2]:
        second_sync[enforcement_point] = sync_partition_state(
            delegation_ref,
            enforcement_point,
        )

        print(enforcement_point, second_sync[enforcement_point])

        assert (
            second_sync[enforcement_point]["transactions_synchronized"] == 0
        )

    # 8. Final execution summary.
    print("\n" + "=" * 70)
    print("M2-G6-A EXECUTION SUMMARY")
    print("=" * 70)

    summary = {
        "delegation_ref": delegation_ref,
        "enforcement_points": [B1, B2],
        "expected_transactions": 6,
        "expected_authorized_bytes_per_point": expected_per_point,
        "expected_total_authorized_bytes": 1200 * MB,
        "transaction_refs": transaction_refs,
        "first_sync": first_sync,
        "second_sync": second_sync,
        "result": "EXECUTION CHECKS PASSED",
    }

    print(json.dumps(summary, indent=2))

    print("\nIMPORTANT:")
    print("Verify local SQLite and PostgreSQL records using SQL.")
    print("Do not conclude accounting consistency from this script alone.")


if __name__ == "__main__":
    main()
