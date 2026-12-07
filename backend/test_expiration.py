
from datetime import datetime, timedelta, timezone

from db import get_connection
from quota_service import authorize_consumption, create_quota_account, create_delegation

BYTES_PER_GB = 1_000_000_000


def main():
    suffix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    owner_id = f"expiry-test-a-{suffix}"
    delegatee_id = f"expiry-test-b-{suffix}"

    create_quota_account(owner_id, BYTES_PER_GB)

    delegation = create_delegation(
        delegator_id=owner_id,
        delegatee_id=delegatee_id,
        quota_bytes=BYTES_PER_GB // 2,
        duration_hours=1,
    )

    delegation_ref = delegation["delegation_ref"]

    # Force this test delegation to expire in the database.
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE delegations
                SET expires_at = %s
                WHERE delegation_ref = %s
                """,
                (
                    datetime.now(timezone.utc) - timedelta(seconds=1),
                    delegation_ref,
                ),
            )

    result = authorize_consumption(
        delegation_ref=delegation_ref,
        requested_bytes=100_000_000,
        enforcement_point="B1",
    )

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT status
                FROM delegations
                WHERE delegation_ref = %s
                """,
                (delegation_ref,),
            )
            status = cursor.fetchone()[0]

    print("Authorization outcome:", result["outcome"])
    print("Authorized bytes:", result["authorized_bytes"])
    print("Stored delegation status:", status)

    assert result["outcome"] == "rejected"
    assert result["authorized_bytes"] == 0
    assert status == "expired"

    print("PASS: Expired delegation was rejected correctly.")


if __name__ == "__main__":
    main()
