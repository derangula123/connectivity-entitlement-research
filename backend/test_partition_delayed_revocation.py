"""M2-G5-B: Delayed revocation propagation across enforcement points."""

import time
from datetime import datetime, timezone
from uuid import uuid4

from quota_service import create_quota_account, create_delegation
from partition_service import (
    allocate_partition,
    authorize_partition_consumption,
    sync_partition_state,
)
from revocation_service import request_revocation, propagate_revocation


GB = 1_000_000_000
MB = 1_000_000
DELAY_SECONDS = 10


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def show_result(label, result):
    print(f"\n{label}")
    print(result)


def main():
    print("=" * 70)
    print("M2-G5-B: DELAYED REVOCATION PROPAGATION")
    print("=" * 70)

    # 1. Create a fresh account and delegation.
    suffix = uuid4().hex[:10]
    owner_id = f"g5b-owner-{suffix}"
    delegatee_id = f"g5b-user-{suffix}"

    print("\n[1] Creating a fresh 2 GB delegation...")
    account = create_quota_account(owner_id, 2 * GB)
    delegation = create_delegation(
        delegator_id=owner_id,
        delegatee_id=delegatee_id,
        quota_bytes=2 * GB,
        duration_hours=24,
    )
    delegation_ref = str(delegation["delegation_ref"])

    print("Account:", account)
    print("Delegation:", delegation)
    print("Delegation reference:", delegation_ref)

    # 2. Allocate one exclusive 1 GB partition to each point.
    print("\n[2] Allocating 1 GB to B1 and 1 GB to B2...")
    partition_b1 = allocate_partition(delegation_ref, "B1", GB)
    partition_b2 = allocate_partition(delegation_ref, "B2", GB)
    show_result("B1 partition:", partition_b1)
    show_result("B2 partition:", partition_b2)

    # 3. Establish initial consumption before revocation.
    print("\n[3] Recording initial consumption...")
    before_b1 = authorize_partition_consumption(
        delegation_ref, "B1", 200 * MB
    )
    before_b2 = authorize_partition_consumption(
        delegation_ref, "B2", 300 * MB
    )
    show_result("B1 initial consumption (200 MB):", before_b1)
    show_result("B2 initial consumption (300 MB):", before_b2)

    assert before_b1["authorized_bytes"] == 200 * MB
    assert before_b2["authorized_bytes"] == 300 * MB

    # 4. Request revocation for both enforcement points.
    print("\n[4] Requesting revocation for B1 and B2...")
    revocation_requested_at = timestamp()
    request_result = request_revocation(
        delegation_ref=delegation_ref,
        mechanism="exclusive_partition",
        enforcement_points=["B1", "B2"],
    )
    print("Revocation request timestamp:", revocation_requested_at)
    show_result("Revocation request result:", request_result)

    # 5. Propagate to B1 only. B2 remains pending.
    print("\n[5] Propagating revocation to B1 only...")
    b1_propagation_started_at = timestamp()
    b1_result = propagate_revocation(
        delegation_ref=delegation_ref,
        enforcement_point="B1",
        mechanism="exclusive_partition",
    )
    b1_propagation_completed_at = timestamp()
    print("B1 propagation started:", b1_propagation_started_at)
    print("B1 propagation completed:", b1_propagation_completed_at)
    show_result("B1 propagation result:", b1_result)

    # 6. Deliberately leave B2 unprocessed for the defined delay.
    print(f"\n[6] Waiting {DELAY_SECONDS} seconds before B2 propagation...")
    delay_started_at = timestamp()
    time.sleep(DELAY_SECONDS)

    # 7. Attempt authorization at B2 while its revocation is pending.
    print("\n[7] Testing B2 during the delayed propagation window...")
    b2_probe_started_at = timestamp()
    b2_probe = authorize_partition_consumption(
        delegation_ref, "B2", 50 * MB
    )
    b2_probe_completed_at = timestamp()

    print("B2 probe started:", b2_probe_started_at)
    print("B2 probe completed:", b2_probe_completed_at)
    show_result("B2 delayed-window authorization (50 MB):", b2_probe)

    # 8. Now propagate revocation to B2.
    print("\n[8] Propagating revocation to B2...")
    b2_propagation_started_at = timestamp()
    b2_result = propagate_revocation(
        delegation_ref=delegation_ref,
        enforcement_point="B2",
        mechanism="exclusive_partition",
    )
    b2_propagation_completed_at = timestamp()
    print("B2 propagation started:", b2_propagation_started_at)
    print("B2 propagation completed:", b2_propagation_completed_at)
    show_result("B2 propagation result:", b2_result)

    # 9. Verify that both points reject new authorization after propagation.
    print("\n[9] Testing authorization after both revocations...")
    after_b1 = authorize_partition_consumption(
        delegation_ref, "B1", 50 * MB
    )
    after_b2 = authorize_partition_consumption(
        delegation_ref, "B2", 50 * MB
    )
    show_result("B1 post-propagation request:", after_b1)
    show_result("B2 post-propagation request:", after_b2)

    assert after_b1["authorized_bytes"] == 0
    assert after_b2["authorized_bytes"] == 0

    # 10. Synchronize local transactions with the coordinator.
    print("\n[10] Synchronizing B1 and B2...")
    sync_b1 = sync_partition_state(delegation_ref, "B1")
    sync_b2 = sync_partition_state(delegation_ref, "B2")
    show_result("B1 synchronization:", sync_b1)
    show_result("B2 synchronization:", sync_b2)

    print("\n" + "=" * 70)
    print("G5-B EXECUTION FINISHED")
    print("=" * 70)
    print("Delegation reference:", delegation_ref)
    print("Revocation requested:", revocation_requested_at)
    print("B1 propagation completed:", b1_propagation_completed_at)
    print("B2 probe started:", b2_probe_started_at)
    print("B2 propagation completed:", b2_propagation_completed_at)
    print("B2 delayed-window authorized bytes:", b2_probe["authorized_bytes"])
    print("B1 post-propagation authorized bytes:", after_b1["authorized_bytes"])
    print("B2 post-propagation authorized bytes:", after_b2["authorized_bytes"])
    print("\nIMPORTANT: Verify the SQL records before drawing conclusions.")


if __name__ == "__main__":
    main()
