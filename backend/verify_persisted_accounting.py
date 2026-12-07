"""Independently verify persisted quota accounting for all mechanisms."""

import uuid

import requests

from db import get_connection
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)
from quota_service import authorize_consumption
from voucher_service import (
    issue_voucher,
    redeem_voucher,
    sync_voucher_state,
)

BASE_URL = "http://127.0.0.1:8000"
GB = 1_000_000_000
TOTAL_QUOTA = 2 * GB


def create_delegation():
    """Create a fresh account and 2 GB delegation through the API."""
    suffix = uuid.uuid4().hex[:12]
    owner_id = f"verify_owner_{suffix}"
    delegatee_id = f"verify_user_{suffix}"

    response = requests.post(
        f"{BASE_URL}/accounts",
        json={
            "owner_id": owner_id,
            "initial_quota_gb": 2,
        },
        timeout=15,
    )
    response.raise_for_status()

    response = requests.post(
        f"{BASE_URL}/delegations",
        json={
            "delegator_id": owner_id,
            "delegatee_id": delegatee_id,
            "quota_gb": 2,
            "duration_hours": 24,
        },
        timeout=15,
    )
    response.raise_for_status()

    return response.json()["delegation_ref"]


def read_delegation(ref):
    """Read authoritative delegation accounting directly from PostgreSQL."""
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT allocated_quota_bytes, consumed_quota_bytes, status
                FROM delegations
                WHERE delegation_ref = %s
                """,
                (ref,),
            )
            row = cursor.fetchone()

    assert row is not None, f"Delegation {ref} was not found in PostgreSQL."
    return {
        "allocated": row[0],
        "consumed": row[1],
        "status": row[2],
    }


def verify_centralized():
    print("\n[1/3] Verifying centralized accounting")

    ref = create_delegation()

    first = authorize_consumption(ref, 1_200_000_000, "B1")
    second = authorize_consumption(ref, 1_200_000_000, "B2")
    third = authorize_consumption(ref, 100_000_000, "B1")

    assert first["authorized_bytes"] == 1_200_000_000
    assert second["authorized_bytes"] == 800_000_000
    assert third["authorized_bytes"] == 0

    saved = read_delegation(ref)
    assert saved["allocated"] == TOTAL_QUOTA
    assert saved["consumed"] == TOTAL_QUOTA, saved

    print(f"Delegation: {ref}")
    print(f"PostgreSQL consumed: {saved['consumed']:,} bytes")
    print("[PASS] Centralized accounting matches the authorization results.")


def verify_partitions():
    print("\n[2/3] Verifying exclusive-partition accounting")

    ref = create_delegation()

    for point in ("B1", "B2"):
        allocate_partition(ref, point, GB)

    # Each partition receives 1 GB. The requests total 1.2 GB,
    # so the first is approved for 800 MB and the second for 200 MB.
    for point in ("B1", "B2"):
        first = authorize_partition_consumption(ref, point, 800_000_000)
        second = authorize_partition_consumption(ref, point, 400_000_000)

        assert first["authorized_bytes"] == 800_000_000
        assert second["authorized_bytes"] == 200_000_000

        sync_partition_state(ref, point)

        # Reconciliation must be idempotent.
        sync_partition_state(ref, point)

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT qp.enforcement_point,
                       qp.allocated_quota_bytes,
                       qp.consumed_quota_bytes
                FROM quota_partitions AS qp
                JOIN delegations AS d ON d.id = qp.delegation_id
                WHERE d.delegation_ref = %s
                ORDER BY qp.enforcement_point
                """,
                (ref,),
            )
            rows = cursor.fetchall()

    saved = read_delegation(ref)
    partitions = {row[0]: (row[1], row[2]) for row in rows}

    assert partitions == {
        "B1": (GB, GB),
        "B2": (GB, GB),
    }, partitions
    assert saved["consumed"] == TOTAL_QUOTA, saved

    print(f"Delegation: {ref}")
    print(f"Persisted partitions: {partitions}")
    print(f"PostgreSQL delegation consumption: {saved['consumed']:,} bytes")
    print("[PASS] Both partitions and delegation accounting are consistent.")


def verify_vouchers():
    print("\n[3/3] Verifying voucher accounting")

    ref = create_delegation()
    issued = {}

    for point in ("B1", "B2"):
        voucher = issue_voucher(ref, point, GB)
        issued[point] = voucher["voucher_ref"]

    for point in ("B1", "B2"):
        voucher_ref = issued[point]

        first = redeem_voucher(voucher_ref, point, 800_000_000)
        second = redeem_voucher(voucher_ref, point, 400_000_000)

        assert first["authorized_bytes"] == 800_000_000
        assert second["authorized_bytes"] == 200_000_000

        sync_voucher_state(ref, point)

        # A repeated reconciliation must not count transactions twice.
        sync_voucher_state(ref, point)

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT v.voucher_ref, v.value_bytes,
                       v.redeemed_bytes, v.status
                FROM vouchers AS v
                JOIN delegations AS d ON d.id = v.delegation_id
                WHERE d.delegation_ref = %s
                ORDER BY v.voucher_ref
                """,
                (ref,),
            )
            rows = cursor.fetchall()

    saved = read_delegation(ref)
    vouchers = {
        row[0]: {
            "value": row[1],
            "redeemed": row[2],
            "status": row[3],
        }
        for row in rows
    }

    assert len(vouchers) == 2, vouchers
    assert all(
        item["value"] == GB and item["redeemed"] == GB
        for item in vouchers.values()
    ), vouchers
    assert saved["consumed"] == TOTAL_QUOTA, saved

    print(f"Delegation: {ref}")
    print(f"Persisted vouchers: {vouchers}")
    print(f"PostgreSQL delegation consumption: {saved['consumed']:,} bytes")
    print("[PASS] Voucher redemption and delegation accounting are consistent.")


def main():
    print("=" * 65)
    print("INDEPENDENT POSTGRESQL ACCOUNTING VERIFICATION")
    print("=" * 65)

    # Confirm the API is available before creating test records.
    response = requests.get(f"{BASE_URL}/db-health", timeout=10)
    response.raise_for_status()

    verify_centralized()
    verify_partitions()
    verify_vouchers()

    print("\n" + "=" * 65)
    print("ALL POSTGRESQL ACCOUNTING CHECKS PASSED")
    print("=" * 65)


if __name__ == "__main__":
    main()
