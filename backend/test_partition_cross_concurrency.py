
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from quota_service import create_quota_account, create_delegation
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)

BYTES_PER_GB = 1_000_000_000
REQUEST_BYTES = 800_000_000


def main():
    unique_id = uuid.uuid4().hex[:12]
    owner_id = f"m2_g3b_owner_{unique_id}"
    delegatee_id = f"m2_g3b_user_{unique_id}"

    print("1. Creating a fresh 2 GB quota account...")
    create_quota_account(owner_id, 2 * BYTES_PER_GB)

    print("2. Creating a fresh 2 GB delegation...")
    delegation = create_delegation(
        delegator_id=owner_id,
        delegatee_id=delegatee_id,
        quota_bytes=2 * BYTES_PER_GB,
        duration_hours=24,
    )

    delegation_ref = delegation["delegation_ref"]
    print("Delegation reference:", delegation_ref)

    print("3. Allocating 1 GB to B1 and 1 GB to B2...")
    b1 = allocate_partition(delegation_ref, "B1", BYTES_PER_GB)
    b2 = allocate_partition(delegation_ref, "B2", BYTES_PER_GB)

    print("B1 partition:", b1)
    print("B2 partition:", b2)

    print("4. Sending simultaneous requests to B1 and B2...")
    barrier = threading.Barrier(2)

    def consume(enforcement_point):
        barrier.wait(timeout=10)
        return authorize_partition_consumption(
            delegation_ref,
            enforcement_point,
            REQUEST_BYTES,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(consume, "B1"),
            executor.submit(consume, "B2"),
        ]
        results = [
            future.result(timeout=30)
            for future in futures
        ]

    for result in results:
        print(result)

    by_point = {
        result["enforcement_point"]: result
        for result in results
    }

    assert by_point["B1"]["authorized_bytes"] == REQUEST_BYTES
    assert by_point["B2"]["authorized_bytes"] == REQUEST_BYTES

    assert by_point["B1"]["consumed_quota_bytes"] == REQUEST_BYTES
    assert by_point["B2"]["consumed_quota_bytes"] == REQUEST_BYTES

    assert by_point["B1"]["remaining_bytes"] == 200_000_000
    assert by_point["B2"]["remaining_bytes"] == 200_000_000

    print("5. Synchronizing both partitions with PostgreSQL...")
    sync_b1 = sync_partition_state(delegation_ref, "B1")
    sync_b2 = sync_partition_state(delegation_ref, "B2")

    print("B1 synchronization:", sync_b1)
    print("B2 synchronization:", sync_b2)

    assert sync_b1["local_consumed_quota_bytes"] == REQUEST_BYTES
    assert sync_b2["local_consumed_quota_bytes"] == REQUEST_BYTES

    print("PASS: B1 authorized its request independently.")
    print("PASS: B2 authorized its request independently.")
    print("PASS: Both partitions remained within their allocations.")
    print("PASS: Both partition states synchronized successfully.")
    print("PASS: M2-G3B cross-partition concurrency completed.")

    print("Delegation reference for SQL verification:", delegation_ref)


if __name__ == "__main__":
    main()
