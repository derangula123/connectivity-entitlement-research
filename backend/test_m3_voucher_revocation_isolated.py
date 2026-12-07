"""Test revocation of a delegation containing two vouchers."""

from uuid import uuid4

from db import get_connection
from quota_service import create_quota_account, create_delegation
from voucher_service import (
    issue_voucher,
    redeem_voucher,
    sync_voucher_state,
    _local_connection,
)
from revocation_service import (
    request_revocation,
    propagate_revocation,
)


BYTES_PER_MB = 1_000_000
BYTES_PER_GB = 1_000_000_000


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def main():
    suffix = uuid4().hex[:12]
    owner = f"revoke_owner_{suffix}"
    delegatee = f"revoke_user_{suffix}"

    print("\n1. Creating a fresh 2 GB account and delegation...")

    create_quota_account(
        owner_id=owner,
        total_quota_bytes=2 * BYTES_PER_GB,
    )

    delegation = create_delegation(
        delegator_id=owner,
        delegatee_id=delegatee,
        quota_bytes=2 * BYTES_PER_GB,
        duration_hours=24,
    )

    delegation_ref = delegation["delegation_ref"]
    print("Delegation:", delegation_ref)

    print("\n2. Issuing two vouchers...")

    voucher_b1 = issue_voucher(
        delegation_ref=delegation_ref,
        enforcement_point="M3REV-B1",
        value_bytes=500 * BYTES_PER_MB,
    )

    voucher_b2 = issue_voucher(
        delegation_ref=delegation_ref,
        enforcement_point="M3REV-B2",
        value_bytes=1500 * BYTES_PER_MB,
    )

    ref_b1 = voucher_b1["voucher_ref"]
    ref_b2 = voucher_b2["voucher_ref"]

    print("B1 voucher: 500 MB:", ref_b1)
    print("B2 voucher: 1,500 MB:", ref_b2)

    print("\n3. Consuming part of each voucher...")

    first = redeem_voucher(
        voucher_ref=ref_b1,
        enforcement_point="M3REV-B1",
        requested_bytes=100 * BYTES_PER_MB,
    )

    second = redeem_voucher(
        voucher_ref=ref_b2,
        enforcement_point="M3REV-B2",
        requested_bytes=300 * BYTES_PER_MB,
    )

    check(
        first["authorized_bytes"] == 100 * BYTES_PER_MB,
        "B1 initially authorizes 100 MB.",
    )
    check(
        second["authorized_bytes"] == 300 * BYTES_PER_MB,
        "B2 initially authorizes 300 MB.",
    )

    # Synchronize the initial redemptions before requesting revocation.
    sync_voucher_state(delegation_ref, "M3REV-B1")
    sync_voucher_state(delegation_ref, "M3REV-B2")

    print("\n4. Requesting revocation at both enforcement points...")

    requested = request_revocation(
        delegation_ref=delegation_ref,
        mechanism="voucher",
        enforcement_points=["M3REV-B1", "M3REV-B2"],
    )

    check(
        requested["status"] == "revocation_pending",
        "Delegation enters revocation_pending.",
    )

    print("\n5. Propagating revocation to B1 and B2...")

    result_b1 = propagate_revocation(
        delegation_ref=delegation_ref,
        enforcement_point="M3REV-B1",
        mechanism="voucher",
    )

    result_b2 = propagate_revocation(
        delegation_ref=delegation_ref,
        enforcement_point="M3REV-B2",
        mechanism="voucher",
    )

    print("B1 propagation:", result_b1)
    print("B2 propagation:", result_b2)

    check(
        result_b1["remaining_enforcement_points"] == 1,
        "One enforcement point remains after B1 processes revocation.",
    )
    check(
        result_b2["remaining_enforcement_points"] == 0,
        "All enforcement points have processed revocation.",
    )
    check(
        result_b2["status"] == "revoked",
        "Delegation reaches revoked status.",
    )

    print("\n6. Attempting further redemption through both vouchers...")

    after_b1 = redeem_voucher(
        voucher_ref=ref_b1,
        enforcement_point="M3REV-B1",
        requested_bytes=50 * BYTES_PER_MB,
    )

    after_b2 = redeem_voucher(
        voucher_ref=ref_b2,
        enforcement_point="M3REV-B2",
        requested_bytes=50 * BYTES_PER_MB,
    )

    print("B1 post-revocation request:", after_b1)
    print("B2 post-revocation request:", after_b2)

    check(
        after_b1["authorized_bytes"] == 0,
        "B1 cannot authorize additional bytes after revocation.",
    )
    check(
        after_b2["authorized_bytes"] == 0,
        "B2 cannot authorize additional bytes after revocation.",
    )

    print("\n7. Reconciling both enforcement points...")

    sync_b1 = sync_voucher_state(delegation_ref, "M3REV-B1")
    sync_b2 = sync_voucher_state(delegation_ref, "M3REV-B2")

    print("B1 reconciliation:", sync_b1)
    print("B2 reconciliation:", sync_b2)

    print("\n8. Verifying local and central records...")

    for point, voucher_ref in [("M3REV-B1", ref_b1), ("M3REV-B2", ref_b2)]:
        local = _local_connection(point)
        try:
            row = local.execute(
                """
                SELECT status, redeemed_bytes, value_bytes
                FROM local_vouchers
                WHERE voucher_ref = ?
                """,
                (voucher_ref,),
            ).fetchone()
        finally:
            local.close()

        check(row is not None, f"{point} local voucher exists.")
        check(
            row["status"] == "revoked",
            f"{point} local voucher remains revoked.",
        )

        expected_redeemed = (
            100 * BYTES_PER_MB
            if point == "M3REV-B1"
            else 300 * BYTES_PER_MB
        )

        check(
            row["redeemed_bytes"] == expected_redeemed,
            f"{point} preserves previously redeemed bytes.",
        )

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT d.status, d.consumed_quota_bytes,
                       v.voucher_ref, v.status, v.redeemed_bytes
                FROM delegations d
                JOIN vouchers v ON v.delegation_id = d.id
                WHERE d.delegation_ref = %s
                ORDER BY v.value_bytes
                """,
                (delegation_ref,),
            )
            rows = cursor.fetchall()

    check(len(rows) == 2, "Exactly two central vouchers exist.")
    check(
        all(row[0] == "revoked" for row in rows),
        "Central delegation status is revoked for both voucher records.",
    )
    check(
        all(row[3] == "revoked" for row in rows),
        "Both central vouchers are marked revoked.",
    )
    check(
        sum(row[4] for row in rows) == 400 * BYTES_PER_MB,
        "Central accounting preserves the 400 MB already redeemed.",
    )
    check(
        rows[0][1] == 400 * BYTES_PER_MB,
        "Delegation consumption equals the previously redeemed 400 MB.",
    )

    print("\nALL REVOCATION CHECKS PASSED.")


if __name__ == "__main__":
    main()
