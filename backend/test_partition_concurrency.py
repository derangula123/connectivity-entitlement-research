import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests

from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)

BASE_URL = "http://127.0.0.1:8000"
BYTES_PER_GB = 1_000_000_000


def post_json(path, payload):
    response = requests.post(
        f"{BASE_URL}{path}",
        json=payload,
        timeout=30,
    )

    if not response.ok:
        raise RuntimeError(
            f"POST {path} failed: "
            f"HTTP {response.status_code}: {response.text}"
        )

    return response.json()


def run_test():
    unique_id = uuid.uuid4().hex[:12]
    owner_id = f"partition_concurrency_owner_{unique_id}"
    delegatee_id = f"partition_concurrency_user_{unique_id}"

    print("1. Creating a fresh 1 GB quota account...")

    account = post_json(
        "/accounts",
        {
            "owner_id": owner_id,
            "initial_quota_gb": 1.0,
        },
    )
    print(f"Account created: {account}")

    print("2. Creating a fresh 1 GB delegation...")

    delegation = post_json(
        "/delegations",
        {
            "delegator_id": owner_id,
            "delegatee_id": delegatee_id,
            "quota_gb": 1.0,
            "duration_hours": 24,
        },
    )

    delegation_ref = delegation["delegation_ref"]
    print(f"Delegation reference: {delegation_ref}")

    print("3. Allocating the complete 1 GB partition to B1...")

    partition = allocate_partition(
        delegation_ref,
        "B1",
        BYTES_PER_GB,
    )
    print(f"Partition: {partition}")

    print("4. Sending two simultaneous 0.8 GB requests to B1...")

    barrier = threading.Barrier(2)

    def consume():
        barrier.wait(timeout=10)

        return authorize_partition_consumption(
            delegation_ref,
            "B1",
            800_000_000,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(consume),
            executor.submit(consume),
        ]
        results = [future.result(timeout=30) for future in futures]

    for result in results:
        print(result)

    total_authorized = sum(
        result["authorized_bytes"] for result in results
    )

    print(f"Total authorized: {total_authorized:,} bytes")
    print(f"Partition quota:  {BYTES_PER_GB:,} bytes")

    assert total_authorized <= BYTES_PER_GB, (
        "FAIL: Concurrent requests exceeded the partition quota."
    )

    assert total_authorized == BYTES_PER_GB, (
        "FAIL: Expected the two requests to consume exactly 1 GB."
    )

    outcomes = sorted(result["outcome"] for result in results)

    assert outcomes == ["approved", "partially_approved"], (
        f"Unexpected outcomes: {outcomes}"
    )

    print("5. Synchronizing local accounting with PostgreSQL...")

    sync_result = sync_partition_state(
        delegation_ref,
        "B1",
    )
    print(f"Synchronization result: {sync_result}")

    print("PASS: Concurrent requests did not exceed the partition quota.")
    print("PASS: Total authorization equals exactly 1 GB.")
    print("PASS: One request was approved and the other partially approved.")
    print("PASS: Local accounting synchronization completed.")


if __name__ == "__main__":
    run_test()
