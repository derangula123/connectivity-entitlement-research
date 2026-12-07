"""Test revocation of exclusive quota partitions at B1 and B2."""

from uuid import uuid4

from db import get_connection
from quota_service import create_quota_account, create_delegation
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)
from local_partition_store import get_local_partition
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
    owner = f"partition_revoke_owner_{suffix}"
    delegatee = f"partition_revoke_user_{suffix}"

    print("\n1. Creating a fresh 2 GB delegation...")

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

    print("\n2. Allocating 1 GB to each enforcement point...")

    p1 = allocate_partition(
        delegation_ref=delegation_ref,
        enforcement_point="B1",
        quota_bytes=BYTES_PER_GB,
    )

    p2 = allocate_partition(
        delegation_ref=delegation_ref,
        enforcement_point="B2",
        quota_bytes=BYTES_PER_GB,
    )

    check(p1["status"] == "active", "B1 partition is active.")
    check(p2["status"] == "active", "B2 partition is active.")

    print("\n3. Consuming part of each partition...")

    before_b1 = authorize_partition_consumption(
        delegation_ref=delegation_ref,
        enforcement_point="B1",
        requested_bytes=200 * BYTES_PER_MB,
    )

    before_b2 = authorize_partition_consumption(
        delegation_ref=delegation_ref,
        enforcement_point="B2",
        requested_bytes=300 * BYTES_PER_MB,
    )

    check(
        before_b1["authorized_bytes"] == 200 * BYTES_PER_MB,
        "B1 authorizes 200 MB before revocation.",
    )
    check(
        before_b2["authorized_bytes"] == 300 * BYTES_PER_MB,
        "B2 authorizes 300 MB before revocation.",
    )

    # Reconcile the initial consumption before requesting revocation.
    sync_partition_state(delegation_ref, "B1")
    sync_partition_state(delegation_ref, "B2")

    print("\n4. Requesting revocation at B1 and B2...")

    requested = request_revocation(
        delegation_ref=delegation_ref,
        mechanism="exclusive_partition",
        enforcement_points=["B1", "B2"],
    )

    check(
        requested["status"] == "revocation_pending",
        "Delegation enters revocation_pending.",
    )

    print("\n5. Propagating revocation to both enforcement points...")

    result_b1 = propagate_revocation(
        delegation_ref=delegation_ref,
        enforcement_point="B1",
        mechanism="exclusive_partition",
    )

    result_b2 = propagate_revocation(
        delegation_ref=delegation_ref,
        enforcement_point="B2",
        mechanism="exclusive_partition",
    )

    print("B1 propagation:", result_b1)
    print("B2 propagation:", result_b2)

    check(
        result_b1["remaining_enforcement_points"] == 1,
        "One enforcement point remains after B1 processes revocation.",
    )
    check(
        result_b2["remaining_enforcement_points"] == 0,
        "No enforcement points remain after B2 processes revocation.",
    )
    check(
        result_b2["status"] == "revoked",
        "Delegation reaches revoked status.",
    )

    print("\n6. Trying to authorize more data after revocation...")

    after_b1 = authorize_partition_consumption(
        delegation_ref=delegation_ref,
        enforcement_point="B1",
        requested_bytes=50 * BYTES_PER_MB,
    )

    after_b2 = authorize_partition_consumption(
        delegation_ref=delegation_ref,
        enforcement_point="B2",
        requested_bytes=50 * BYTES_PER_MB,
    )

    print("B1 post-revocation request:", after_b1)
    print("B2 post-revocation request:", after_b2)

    check(
        after_b1["authorized_bytes"] == 0,
        "B1 rejects additional authorization after revocation.",
    )
    check(
        after_b2["authorized_bytes"] == 0,
        "B2 rejects additional authorization after revocation.",
    )

    print("\n7. Reconciling the final partition state...")

    sync_b1 = sync_partition_state(delegation_ref, "B1")
    sync_b2 = sync_partition_state(delegation_ref, "B2")

    print("B1 reconciliation:", sync_b1)
    print("B2 reconciliation:", sync_b2)

    print("\n8. Verifying local and PostgreSQL records...")

    expected = {"B1": 200 * BYTES_PER_MB, "B2": 300 * BYTES_PER_MB}

    for point in ("B1", "B2"):
        state = get_local_partition(delegation_ref, point)

        check(state is not None, f"{point} local partition exists.")
        check(
            state["status"] == "revoked",
            f"{point} local partition is revoked.",
        )
        check(
            state["consumed_quota_bytes"] == expected[point],
            f"{point} preserves its previously consumed bytes.",
        )

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT d.status, d.consumed_quota_bytes,
                       qp.enforcement_point, qp.status,
                       qp.consumed_quota_bytes
                FROM delegations AS d
                JOIN quota_partitions AS qp
                  ON qp.delegation_id = d.id
                WHERE d.delegation_ref = %s
                ORDER BY qp.enforcement_point
                """,
                (delegation_ref,),
            )
            rows = cursor.fetchall()

    check(len(rows) == 2, "Exactly two central partitions exist.")
    check(
        all(row[0] == "revoked" for row in rows),
        "The central delegation is revoked.",
    )
    check(
        all(row[3] == "revoked" for row in rows),
        "Both central partitions are marked revoked.",
    )
    check(
        sum(row[4] for row in rows) == 500 * BYTES_PER_MB,
        "Central partition accounting preserves 500 MB consumed.",
    )
    check(
        all(row[1] == 500 * BYTES_PER_MB for row in rows),
        "Delegation consumption matches the sum of both partitions.",
    )

    print("\nALL EXCLUSIVE-PARTITION REVOCATION CHECKS PASSED.")


if __name__ == "__main__":
    main()
