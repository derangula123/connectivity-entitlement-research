from __future__ import annotations

import sys
import time
from pathlib import Path

import requests

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from quota_service import authorize_consumption
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)
from voucher_service import (
    issue_voucher,
    redeem_voucher,
    sync_voucher_state,
)

API_BASE_URL = "http://127.0.0.1:8000"

GB = 1_000_000_000
TOTAL_QUOTA = 2 * GB
PARTITION_QUOTA = GB


def create_delegation(quota_gb: float = 2.0) -> str:
    """Create a fresh account and delegation through the existing API."""

    unique_id = time.time_ns()
    owner_id = f"exhaustion-owner-{unique_id}"
    delegatee_id = f"exhaustion-delegatee-{unique_id}"

    account_response = requests.post(
        f"{API_BASE_URL}/accounts",
        json={
            "owner_id": owner_id,
            "initial_quota_gb": quota_gb,
        },
        timeout=30,
    )
    account_response.raise_for_status()

    delegation_response = requests.post(
        f"{API_BASE_URL}/delegations",
        json={
            "delegator_id": owner_id,
            "delegatee_id": delegatee_id,
            "quota_gb": quota_gb,
            "duration_hours": 24,
        },
        timeout=30,
    )
    delegation_response.raise_for_status()

    delegation_ref = delegation_response.json().get("delegation_ref")

    if not delegation_ref:
        raise AssertionError(
            "The API response did not contain delegation_ref."
        )

    return str(delegation_ref)


def authorized_bytes(result: dict) -> int:
    return int(result.get("authorized_bytes", 0))


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def test_centralized_exhaustion() -> None:
    print("\n[TEST] Centralized quota exhaustion")

    delegation_ref = create_delegation()

    first = authorize_consumption(
        delegation_ref=delegation_ref,
        requested_bytes=1_200_000_000,
        enforcement_point="B1",
    )

    second = authorize_consumption(
        delegation_ref=delegation_ref,
        requested_bytes=1_200_000_000,
        enforcement_point="B2",
    )

    third = authorize_consumption(
        delegation_ref=delegation_ref,
        requested_bytes=100_000_000,
        enforcement_point="B1",
    )

    total = (
        authorized_bytes(first)
        + authorized_bytes(second)
        + authorized_bytes(third)
    )

    check(
        total == TOTAL_QUOTA,
        f"Expected exactly {TOTAL_QUOTA} authorized bytes; got {total}.",
    )

    check(
        authorized_bytes(third) == 0,
        "A request after exhausting the centralized quota was authorized.",
    )

    print(f"First request:  {authorized_bytes(first):,} bytes")
    print(f"Second request: {authorized_bytes(second):,} bytes")
    print(f"Third request:  {authorized_bytes(third):,} bytes")
    print(f"Total:          {total:,} bytes")
    print("[PASS] Centralized quota exhaustion")


def test_partition_exhaustion() -> None:
    print("\n[TEST] Exclusive partition exhaustion")

    delegation_ref = create_delegation()

    for enforcement_point in ("B1", "B2"):
        allocate_partition(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
            quota_bytes=PARTITION_QUOTA,
        )

    results = {}

    for enforcement_point in ("B1", "B2"):
        first = authorize_partition_consumption(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
            requested_bytes=800_000_000,
        )

        second = authorize_partition_consumption(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
            requested_bytes=400_000_000,
        )

        third = authorize_partition_consumption(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
            requested_bytes=100_000_000,
        )

        total = (
            authorized_bytes(first)
            + authorized_bytes(second)
            + authorized_bytes(third)
        )

        check(
            total == PARTITION_QUOTA,
            f"{enforcement_point} should authorize exactly "
            f"{PARTITION_QUOTA:,} bytes; got {total:,}.",
        )

        check(
            authorized_bytes(third) == 0,
            f"{enforcement_point} authorized bytes after exhaustion.",
        )

        results[enforcement_point] = total

    for enforcement_point in ("B1", "B2"):
        sync_partition_state(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
        )

    check(
        sum(results.values()) == TOTAL_QUOTA,
        "The combined partitions exceeded or failed to use the "
        "expected total quota.",
    )

    print(f"B1 authorized: {results['B1']:,} bytes")
    print(f"B2 authorized: {results['B2']:,} bytes")
    print(f"Combined:      {sum(results.values()):,} bytes")
    print("[PASS] Exclusive partition exhaustion")


def test_voucher_exhaustion() -> None:
    print("\n[TEST] Voucher quota exhaustion")

    delegation_ref = create_delegation()
    vouchers = {}

    for enforcement_point in ("B1", "B2"):
        result = issue_voucher(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
            value_bytes=PARTITION_QUOTA,
        )

        voucher_ref = result.get("voucher_ref")

        check(
            bool(voucher_ref),
            f"Voucher issuance at {enforcement_point} "
            "did not return voucher_ref.",
        )

        vouchers[enforcement_point] = str(voucher_ref)

    results = {}

    for enforcement_point in ("B1", "B2"):
        voucher_ref = vouchers[enforcement_point]

        first = redeem_voucher(
            voucher_ref=voucher_ref,
            enforcement_point=enforcement_point,
            requested_bytes=800_000_000,
        )

        second = redeem_voucher(
            voucher_ref=voucher_ref,
            enforcement_point=enforcement_point,
            requested_bytes=400_000_000,
        )

        third = redeem_voucher(
            voucher_ref=voucher_ref,
            enforcement_point=enforcement_point,
            requested_bytes=100_000_000,
        )

        total = (
            authorized_bytes(first)
            + authorized_bytes(second)
            + authorized_bytes(third)
        )

        check(
            total == PARTITION_QUOTA,
            f"{enforcement_point} voucher should authorize exactly "
            f"{PARTITION_QUOTA:,} bytes; got {total:,}.",
        )

        check(
            authorized_bytes(third) == 0,
            f"{enforcement_point} voucher authorized bytes after exhaustion.",
        )

        results[enforcement_point] = total

    for enforcement_point in ("B1", "B2"):
        sync_voucher_state(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
        )

    check(
        sum(results.values()) == TOTAL_QUOTA,
        "Combined voucher authorization does not equal the expected quota.",
    )

    print(f"B1 voucher authorized: {results['B1']:,} bytes")
    print(f"B2 voucher authorized: {results['B2']:,} bytes")
    print(f"Combined:              {sum(results.values()):,} bytes")
    print("[PASS] Voucher quota exhaustion")


def main() -> None:
    print("=" * 60)
    print("CONNECTIVITY ENTITLEMENT QUOTA-EXHAUSTION TESTS")
    print("=" * 60)

    # Check that the API is available before creating test data.
    response = requests.get(
        f"{API_BASE_URL}/health",
        timeout=10,
    )
    response.raise_for_status()

    test_centralized_exhaustion()
    test_partition_exhaustion()
    test_voucher_exhaustion()

    print("\n" + "=" * 60)
    print("ALL QUOTA-EXHAUSTION TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":
    main()