
from datetime import datetime, timezone

from quota_service import create_quota_account, create_delegation
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)

BYTES_PER_GB = 1_000_000_000
MB = 1_000_000


def main():
    suffix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    owner_id = f"m2-g2-owner-{suffix}"
    delegatee_id = f"m2-g2-delegatee-{suffix}"

    # Create a fresh 2 GB delegation.
    create_quota_account(owner_id, 2 * BYTES_PER_GB)

    delegation = create_delegation(
        delegator_id=owner_id,
        delegatee_id=delegatee_id,
        quota_bytes=2 * BYTES_PER_GB,
        duration_hours=24,
    )
    delegation_ref = delegation["delegation_ref"]

    # Divide the quota equally between B1 and B2.
    b1 = allocate_partition(
        delegation_ref, "B1", BYTES_PER_GB
    )
    b2 = allocate_partition(
        delegation_ref, "B2", BYTES_PER_GB
    )

    print("Delegation reference:", delegation_ref)
    print("B1 partition:", b1)
    print("B2 partition:", b2)

    # B1: normal consumption, partial approval, exhaustion.
    b1_r1 = authorize_partition_consumption(
        delegation_ref, "B1", 400 * MB
    )
    b1_r2 = authorize_partition_consumption(
        delegation_ref, "B1", 500 * MB
    )
    b1_r3 = authorize_partition_consumption(
        delegation_ref, "B1", 300 * MB
    )
    b1_r4 = authorize_partition_consumption(
        delegation_ref, "B1", 100 * MB
    )

    # B2: independently consume its own partition.
    b2_r1 = authorize_partition_consumption(
        delegation_ref, "B2", 600 * MB
    )
    b2_r2 = authorize_partition_consumption(
        delegation_ref, "B2", 500 * MB
    )
    b2_r3 = authorize_partition_consumption(
        delegation_ref, "B2", 100 * MB
    )

    results = [
        ("B1 request 1 (400 MB)", b1_r1),
        ("B1 request 2 (500 MB)", b1_r2),
        ("B1 request 3 (300 MB)", b1_r3),
        ("B1 request 4 (100 MB)", b1_r4),
        ("B2 request 1 (600 MB)", b2_r1),
        ("B2 request 2 (500 MB)", b2_r2),
        ("B2 request 3 (100 MB)", b2_r3),
    ]

    for label, result in results:
        print(label + ":", result)

    # Validate B1.
    assert b1_r1["authorized_bytes"] == 400 * MB
    assert b1_r1["outcome"] == "approved"

    assert b1_r2["authorized_bytes"] == 500 * MB
    assert b1_r2["outcome"] == "approved"

    assert b1_r3["authorized_bytes"] == 100 * MB
    assert b1_r3["outcome"] == "partially_approved"

    assert b1_r4["authorized_bytes"] == 0
    assert b1_r4["outcome"] == "rejected"

    # Validate B2.
    assert b2_r1["authorized_bytes"] == 600 * MB
    assert b2_r1["outcome"] == "approved"

    assert b2_r2["authorized_bytes"] == 400 * MB
    assert b2_r2["outcome"] == "partially_approved"

    assert b2_r3["authorized_bytes"] == 0
    assert b2_r3["outcome"] == "rejected"

    # Verify final local quota accounting.
    assert b1_r4["consumed_quota_bytes"] == BYTES_PER_GB
    assert b1_r4["remaining_bytes"] == 0

    assert b2_r3["consumed_quota_bytes"] == BYTES_PER_GB
    assert b2_r3["remaining_bytes"] == 0

    print("PASS: B1 consumption and exhaustion verified.")
    print("PASS: B2 consumption and exhaustion verified.")
    print("PASS: Each partition enforced its own quota independently.")

    # Synchronize both partitions with the coordinator.
    sync_b1 = sync_partition_state(
        delegation_ref, "B1"
    )
    sync_b2 = sync_partition_state(
        delegation_ref, "B2"
    )

    print("B1 synchronization:", sync_b1)
    print("B2 synchronization:", sync_b2)

    assert sync_b1["local_consumed_quota_bytes"] == BYTES_PER_GB
    assert sync_b2["local_consumed_quota_bytes"] == BYTES_PER_GB

    print("PASS: Both partition states synchronized successfully.")
    print("PASS: M2-G2 normal consumption and exhaustion tests completed.")


if __name__ == "__main__":
    main()
