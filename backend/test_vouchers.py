import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests

from voucher_service import (
    issue_voucher,
    redeem_voucher,
    sync_voucher_state,
    _local_connection,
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
    owner_id = f"voucher_owner_{unique_id}"
    delegatee_id = f"voucher_user_{unique_id}"

    # ---------------------------------------------------------
    # 1. Create a fresh account
    # ---------------------------------------------------------
    print("1. Creating a fresh 1 GB account...")

    account = post_json(
        "/accounts",
        {
            "owner_id": owner_id,
            "initial_quota_gb": 1.0,
        },
    )

    print(f"Account: {account}")

    # ---------------------------------------------------------
    # 2. Create a fresh delegation
    # ---------------------------------------------------------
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

    # ---------------------------------------------------------
    # 3. Issue a voucher
    # ---------------------------------------------------------
    print("3. Issuing one 1 GB voucher to B1...")

    voucher = issue_voucher(
        delegation_ref,
        "B1",
        BYTES_PER_GB,
    )

    voucher_ref = voucher["voucher_ref"]

    print(f"Voucher: {voucher}")

    # ---------------------------------------------------------
    # 4. Test concurrent voucher redemption
    # ---------------------------------------------------------
    print("4. Sending two simultaneous 0.8 GB redemption requests...")

    barrier = threading.Barrier(2)

    def redeem():
        barrier.wait(timeout=10)

        return redeem_voucher(
            voucher_ref,
            "B1",
            800_000_000,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(redeem),
            executor.submit(redeem),
        ]

        results = [
            future.result(timeout=30)
            for future in futures
        ]

    for result in results:
        print(result)

    total_authorized = sum(
        result["authorized_bytes"]
        for result in results
    )

    print(f"Total authorized: {total_authorized:,} bytes")
    print(f"Voucher value:    {BYTES_PER_GB:,} bytes")

    assert total_authorized <= BYTES_PER_GB, (
        "FAIL: Voucher quota was exceeded."
    )

    assert total_authorized == BYTES_PER_GB, (
        "FAIL: Expected both requests to consume exactly 1 GB in total."
    )

    outcomes = sorted(
        result["outcome"]
        for result in results
    )

    assert outcomes == [
        "approved",
        "partially_approved",
    ], f"Unexpected outcomes: {outcomes}"

    print("PASS: Concurrent redemption did not exceed the voucher value.")
    print("PASS: Total authorization equals exactly 1 GB.")

    # ---------------------------------------------------------
    # 5. Perform the FIRST reconciliation
    # ---------------------------------------------------------
    print("5. Reconciling local voucher records with PostgreSQL...")

    sync_result = sync_voucher_state(
        delegation_ref,
        "B1",
    )

    print(f"Reconciliation: {sync_result}")

    assert sync_result["transactions_synchronized"] == 2, (
        "Expected the first reconciliation to synchronize 2 transactions; "
        f"got {sync_result['transactions_synchronized']}."
    )

    assert (
        int(sync_result["central_consumed_quota_bytes"])
        == BYTES_PER_GB
    ), (
        "PostgreSQL accounting should reflect exactly 1 GB consumed."
    )

    print("PASS: Both transactions were synchronized.")
    print("PASS: PostgreSQL accounting reflects 1 GB consumed.")

    # ---------------------------------------------------------
    # 6. Verify all local transactions are marked as synced
    # ---------------------------------------------------------
    print("6. Checking local synchronization status...")

    local = _local_connection("B1")

    try:
        unsynced_before = local.execute(
            """
            SELECT COUNT(*)
            FROM local_voucher_transactions
            WHERE delegation_ref = ?
              AND synced = 0
            """,
            (delegation_ref,),
        ).fetchone()[0]
    finally:
        local.close()

    assert unsynced_before == 0, (
        "Expected no unsynced transactions after the first reconciliation; "
        f"found {unsynced_before}."
    )

    print("PASS: No unsynced voucher transactions remain.")

    # ---------------------------------------------------------
    # 7. Test repeated reconciliation
    # ---------------------------------------------------------
    print("7. Testing repeated voucher reconciliation...")

    repeated_sync = sync_voucher_state(
        delegation_ref,
        "B1",
    )

    print(f"Repeated reconciliation: {repeated_sync}")

    assert repeated_sync["transactions_synchronized"] == 0, (
        "Repeated reconciliation unexpectedly synchronized transactions; "
        f"got {repeated_sync['transactions_synchronized']}."
    )

    assert (
        int(repeated_sync["central_consumed_quota_bytes"])
        == BYTES_PER_GB
    ), (
        "Repeated reconciliation changed the expected central quota "
        "accounting."
    )

    print("PASS: Repeated reconciliation synchronized zero new transactions.")
    print("PASS: Repeated reconciliation did not double-count quota.")

    print("\nALL VOUCHER TESTS PASSED.")


if __name__ == "__main__":
    run_test()
