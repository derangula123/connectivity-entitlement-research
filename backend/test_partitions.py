from datetime import datetime, timezone

from db import get_connection
from quota_service import create_quota_account, create_delegation, QuotaError
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)

BYTES_PER_GB = 1_000_000_000


def main():
    suffix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    owner_id = f"partition-test-a-{suffix}"
    delegatee_id = f"partition-test-b-{suffix}"

    # Create a 2 GB account and delegate 2 GB.
    create_quota_account(owner_id, 2 * BYTES_PER_GB)
    delegation = create_delegation(
        delegator_id=owner_id,
        delegatee_id=delegatee_id,
        quota_bytes=2 * BYTES_PER_GB,
        duration_hours=24,
    )
    delegation_ref = delegation["delegation_ref"]

    # Partition the delegation: B1 gets 1.2 GB, B2 gets 0.8 GB.
    b1 = allocate_partition(
        delegation_ref, "B1", 1_200_000_000
    )
    b2 = allocate_partition(
        delegation_ref, "B2", 800_000_000
    )

    print("B1 partition:", b1)
    print("B2 partition:", b2)

    # B1 requests 1.5 GB but must not exceed its 1.2 GB partition.
    result_b1 = authorize_partition_consumption(
        delegation_ref, "B1", 1_500_000_000
    )
    print("B1 consumption:", result_b1)

    # B1 has exhausted its partition, so another request must be rejected.
    result_b1_again = authorize_partition_consumption(
        delegation_ref, "B1", 100_000_000
    )
    print("B1 second request:", result_b1_again)

    # B2 should still have its own 0.8 GB available.
    result_b2 = authorize_partition_consumption(
        delegation_ref, "B2", 800_000_000
    )
    print("B2 consumption:", result_b2)
    sync_partition_state(
    delegation_ref=delegation_ref,
    enforcement_point="B1",
    )

    sync_partition_state(
        delegation_ref=delegation_ref,
        enforcement_point="B2",
    )
    print("Testing repeated partition reconciliation...")

    repeated_b1 = sync_partition_state(
        delegation_ref=delegation_ref,
        enforcement_point="B1",
    )
    repeated_b2 = sync_partition_state(
        delegation_ref=delegation_ref,
        enforcement_point="B2",
    )

    assert repeated_b1["transactions_synchronized"] == 0
    assert repeated_b2["transactions_synchronized"] == 0

    assert (
        repeated_b1["local_consumed_quota_bytes"] == 1_200_000_000
    )
    assert (
        repeated_b2["local_consumed_quota_bytes"] == 800_000_000
    )

    print("PASS: Repeated partition reconciliation creates no duplicate transactions.")


    assert result_b1["authorized_bytes"] == 1_200_000_000
    assert result_b1["outcome"] == "partially_approved"
    assert result_b1_again["authorized_bytes"] == 0
    assert result_b1_again["outcome"] == "rejected"
    assert result_b2["authorized_bytes"] == 800_000_000

    # Attempting to allocate more than the total quota must fail.
    try:
        allocate_partition(
            delegation_ref, "B3", 1
        )
    except QuotaError:
        print("PASS: Excess partition allocation was rejected.")
    else:
        raise AssertionError(
            "Excess partition allocation was incorrectly accepted."
        )

    print("PASS: Exclusive partition tests completed successfully.")


if __name__ == "__main__":
    main()
