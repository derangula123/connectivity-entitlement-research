"""Exclusive quota partitioning with local authorization and batch sync."""

from datetime import datetime, timezone

from db import get_connection
from quota_service import QuotaError

from local_partition_store import (
    LocalPartitionError,
    activate_local_partition,
    authorize_local_consumption,
    get_local_partition,
    get_unsynced_transactions,
    initialize_local_partition,
    mark_transactions_synced,
)


def _utc_now():
    return datetime.now(timezone.utc)


def allocate_partition(
    delegation_ref: str,
    enforcement_point: str,
    quota_bytes: int,
) -> dict:
    """Allocate quota centrally, then initialize local enforcement state."""

    if not enforcement_point or not enforcement_point.strip():
        raise QuotaError("Enforcement point cannot be empty.")

    if quota_bytes <= 0:
        raise QuotaError("Partition quota must be greater than zero.")

    # Step 1: validate the delegation and create or recover the coordinator
    # allocation. New allocations remain pending until local setup succeeds.
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, allocated_quota_bytes, status, expires_at
                FROM delegations
                WHERE delegation_ref = %s
                FOR UPDATE
                """,
                (delegation_ref,),
            )
            delegation = cursor.fetchone()

            if delegation is None:
                raise QuotaError("Delegation not found.")

            (
                delegation_id,
                delegation_quota,
                delegation_status,
                expires_at,
            ) = delegation

            if delegation_status != "active":
                raise QuotaError(
                    f"Delegation is not active: {delegation_status}."
                )

            if expires_at <= _utc_now():
                raise QuotaError("Delegation has expired.")

            cursor.execute(
                """
                SELECT id, allocated_quota_bytes,
                       consumed_quota_bytes, status
                FROM quota_partitions
                WHERE delegation_id = %s
                  AND enforcement_point = %s
                FOR UPDATE
                """,
                (delegation_id, enforcement_point),
            )
            existing = cursor.fetchone()

            if existing is not None:
                (
                    partition_id,
                    existing_quota,
                    central_consumed,
                    partition_status,
                ) = existing

                if existing_quota != quota_bytes:
                    raise QuotaError(
                        "This enforcement point already has a partition "
                        "with a different allocation. Do not overwrite it."
                    )

                if partition_status == "failed":
                    raise QuotaError(
                        "The existing partition is marked failed."
                    )

                # If local state has disappeared after consumption, starting
                # it from zero would risk authorizing quota twice.
                local_state = get_local_partition(
                    delegation_ref,
                    enforcement_point,
                )

                if local_state is None and central_consumed > 0:
                    raise QuotaError(
                        "Local partition state is missing but the "
                        "coordinator records previous consumption. "
                        "Refusing unsafe reinitialization."
                    )

            else:
                cursor.execute(
                    """
                    SELECT COALESCE(SUM(allocated_quota_bytes), 0)
                    FROM quota_partitions
                    WHERE delegation_id = %s
                    """,
                    (delegation_id,),
                )
                already_allocated = cursor.fetchone()[0]

                if already_allocated + quota_bytes > delegation_quota:
                    raise QuotaError(
                        "Partition allocation exceeds the delegation quota."
                    )

                cursor.execute(
                    """
                    INSERT INTO quota_partitions (
                        delegation_id,
                        enforcement_point,
                        allocated_quota_bytes,
                        consumed_quota_bytes,
                        status
                    )
                    VALUES (%s, %s, %s, 0, 'pending')
                    RETURNING id, allocated_quota_bytes,
                              consumed_quota_bytes, status
                    """,
                    (
                        delegation_id,
                        enforcement_point,
                        quota_bytes,
                    ),
                )
                (
                    partition_id,
                    existing_quota,
                    central_consumed,
                    partition_status,
                ) = cursor.fetchone()

    # The PostgreSQL transaction above has committed.
    # Initialize local state as pending; this never resets existing usage.
    try:
        initialize_local_partition(
            delegation_ref=delegation_ref,
            partition_id=partition_id,
            enforcement_point=enforcement_point,
            allocated_quota_bytes=existing_quota,
            expires_at=expires_at,
        )

        # Activate centrally first. If local activation then fails, the local
        # partition remains pending and therefore fails closed.
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT status FROM delegations WHERE id = %s FOR UPDATE",
                    (delegation_id,),
                )
                parent = cursor.fetchone()
                if parent is None or parent[0] != "active":
                    raise QuotaError("Delegation is no longer active.")
                cursor.execute(
                    """
                    UPDATE quota_partitions
                    SET status = 'active', updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s AND status IN ('pending', 'active')
                    """,
                    (partition_id,),
                )

                if cursor.rowcount != 1:
                    raise QuotaError(
                        "Coordinator could not activate the partition."
                    )

        activate_local_partition(
            delegation_ref,
            enforcement_point,
        )

    except LocalPartitionError as exc:
        raise QuotaError(
            "Local partition initialization or activation failed. "
            "Authorization remains unavailable until safely recovered. "
            f"Details: {exc}"
        ) from exc

    return {
        "id": partition_id,
        "delegation_ref": delegation_ref,
        "enforcement_point": enforcement_point,
        "allocated_quota_bytes": existing_quota,
        "consumed_quota_bytes": (
            get_local_partition(
                delegation_ref,
                enforcement_point,
            )["consumed_quota_bytes"]
        ),
        "status": "active",
    }


def authorize_partition_consumption(
    delegation_ref: str,
    enforcement_point: str,
    requested_bytes: int,
) -> dict:
    """Authorize a request against local state without a PostgreSQL quota check."""

    if requested_bytes <= 0:
        raise QuotaError("Requested bytes must be greater than zero.")

    if not enforcement_point or not enforcement_point.strip():
        raise QuotaError("Enforcement point cannot be empty.")

    try:
        return authorize_local_consumption(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
            requested_bytes=requested_bytes,
        )
    except LocalPartitionError as exc:
        raise QuotaError(str(exc)) from exc


def sync_partition_state(
    delegation_ref: str,
    enforcement_point: str,
) -> dict:
    """Upload local transactions and usage to PostgreSQL in a batch.

    Authorization does not call this function automatically.
    It is intended for explicit synchronization and experiment collection.
    """

    local_state = get_local_partition(
        delegation_ref,
        enforcement_point,
    )

    if local_state is None:
        raise QuotaError("Local partition state was not found.")

    local_consumed = local_state["consumed_quota_bytes"]
    partition_id = local_state["partition_id"]

    pending_transactions = get_unsynced_transactions(
        enforcement_point,
    )

    # Keep only transactions belonging to the requested delegation.
    pending_transactions = [
        transaction
        for transaction in pending_transactions
        if transaction["delegation_ref"] == delegation_ref
    ]

    synced_refs = []

    # PostgreSQL writes are performed as one transaction. If this fails,
    # local records remain unsynced and can safely be retried.
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id
                FROM delegations
                WHERE delegation_ref = %s
                FOR UPDATE
                """,
                (delegation_ref,),
            )
            delegation_row = cursor.fetchone()

            if delegation_row is None:
                raise QuotaError("Delegation not found during synchronization.")

            delegation_id = delegation_row[0]

            cursor.execute(
                """
                SELECT id, consumed_quota_bytes, status
                FROM quota_partitions
                WHERE id = %s
                  AND enforcement_point = %s
                  AND delegation_id = %s
                FOR UPDATE
                """,
                (partition_id, enforcement_point, delegation_id),
            )
            central_partition = cursor.fetchone()

            if central_partition is None:
                raise QuotaError(
                    "Coordinator partition record was not found."
                )

            _, central_consumed, central_status = central_partition

            if central_status not in ("active", "revoked"):
                raise QuotaError(
                    "Coordinator partition is not in a synchronizable state: "
                    f"{central_status}."
                )

            if central_consumed > local_consumed:
                raise QuotaError(
                    "Coordinator consumption exceeds local consumption. "
                    "This may indicate lost or rolled-back local state. "
                    "Refusing to overwrite the higher central value."
                )


            for transaction in pending_transactions:
                cursor.execute(
                    """
                    INSERT INTO consumption_transactions (
                        transaction_ref,
                        delegation_id,
                        enforcement_point,
                        requested_bytes,
                        authorized_bytes,
                        outcome,
                        request_started_at,
                        authorization_completed_at,
                        latency_ms
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (transaction_ref) DO NOTHING
                    """,
                    (
                        transaction["transaction_ref"],
                        delegation_id,
                        enforcement_point,
                        transaction["requested_bytes"],
                        transaction["authorized_bytes"],
                        transaction["outcome"],
                        transaction["request_started_at"],
                        transaction["authorization_completed_at"],
                        transaction["latency_ms"],
                    ),
                )

                # If a previous synchronization committed but marking the
                # local transaction failed, this insert is safely repeatable.
                synced_refs.append(transaction["transaction_ref"])

            cursor.execute(
                """
                UPDATE quota_partitions
                SET consumed_quota_bytes = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND consumed_quota_bytes <= %s
                """,
                (local_consumed, partition_id, local_consumed),
            )

            if cursor.rowcount != 1:
                raise QuotaError(
                    "Could not safely update coordinator partition usage."
                )

            # The delegation-level value is a central snapshot. It becomes
            # fully up to date as all enforcement-point partitions sync.
            cursor.execute(
                """
                UPDATE delegations
                SET consumed_quota_bytes = (
                    SELECT COALESCE(SUM(consumed_quota_bytes), 0)
                    FROM quota_partitions
                    WHERE delegation_id = %s
                )
                WHERE id = %s
                """,
                (delegation_id, delegation_id),
            )

    # Mark records only after the PostgreSQL transaction has committed.
    # If this step fails, a retry is safe because central inserts are idempotent.
    mark_transactions_synced(
        enforcement_point,
        synced_refs,
    )

    return {
        "delegation_ref": delegation_ref,
        "enforcement_point": enforcement_point,
        "local_consumed_quota_bytes": local_consumed,
        "transactions_synchronized": len(synced_refs),
        "status": "synchronized",
    }