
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
    owner_id = f"m2-g4-owner-{suffix}"
    delegatee_id = f"m2-g4-delegatee-{suffix}"

    # Create a fresh 2 GB delegation.
    create_quota_account(owner_id, 2 * BYTES_PER_GB)

    delegation = create_delegation(
        delegator_id=owner_id,
        delegatee_id=delegatee_id,
        quota_bytes=2 * BYTES_PER_GB,
        duration_hours=24,
    )
    delegation_ref = delegation["delegation_ref"]

    # Allocate 1 GB independently to each enforcement point.
    b1 = allocate_partition(delegation_ref, "B1", BYTES_PER_GB)
    b2 = allocate_partition(delegation_ref, "B2", BYTES_PER_GB)

    print("Delegation reference:", delegation_ref)
    print("B1 partition:", b1)
    print("B2 partition:", b2)

    # B1 consumes 300 MB, leaving 700 MB unused.
    b1_r1 = authorize_partition_consumption(
        delegation_ref, "B1", 300 * MB
    )

    # B2 consumes its entire 1 GB allocation.
    b2_r1 = authorize_partition_consumption(
        delegation_ref, "B2", BYTES_PER_GB
    )

    # B2 requests another 500 MB despite its exhausted partition.
    b2_r2 = authorize_partition_consumption(
        delegation_ref, "B2", 500 * MB
    )

    results = [
        ("B1 consumption (300 MB)", b1_r1),
        ("B2 consumption (1 GB)", b2_r1),
        ("B2 additional request (500 MB)", b2_r2),
    ]

    for label, result in results:
        print(label + ":", result)

    # Validate B1's unused quota.
    assert b1_r1["authorized_bytes"] == 300 * MB
    assert b1_r1["consumed_quota_bytes"] == 300 * MB
    assert b1_r1["remaining_bytes"] == 700 * MB

    # Validate B2's exhaustion.
    assert b2_r1["authorized_bytes"] == BYTES_PER_GB
    assert b2_r1["remaining_bytes"] == 0

    # Validate rejection after exhaustion.
    assert b2_r2["authorized_bytes"] == 0
    assert b2_r2["outcome"] == "rejected"
    assert b2_r2["consumed_quota_bytes"] == BYTES_PER_GB
    assert b2_r2["remaining_bytes"] == 0

    print("PASS: B1 retains 700 MB unused.")
    print("PASS: B2 reaches its 1 GB partition limit.")
    print("PASS: B2's additional 500 MB request is rejected.")

    # Synchronize both partitions with the coordinator.
    sync_b1 = sync_partition_state(delegation_ref, "B1")
    sync_b2 = sync_partition_state(delegation_ref, "B2")

    print("B1 synchronization:", sync_b1)
    print("B2 synchronization:", sync_b2)

    assert sync_b1["local_consumed_quota_bytes"] == 300 * MB
    assert sync_b2["local_consumed_quota_bytes"] == BYTES_PER_GB

    total_consumed = (
        sync_b1["local_consumed_quota_bytes"]
        + sync_b2["local_consumed_quota_bytes"]
    )
    total_unused = 2 * BYTES_PER_GB - total_consumed

    print("Total delegated bytes:", 2 * BYTES_PER_GB)
    print("Total consumed bytes:", total_consumed)
    print("Total unused bytes:", total_unused)
    print("Overall utilization (%):", total_consumed / (2 * BYTES_PER_GB) * 100)

    print("PASS: M2-G4 fixed-partition stranded quota test completed.")


if __name__ == "__main__":
    main()
