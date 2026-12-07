from uuid import uuid4
from datetime import datetime, timezone

from db import get_connection
from quota_service import QuotaError


def allocate_partition(
    delegation_ref: str,
    enforcement_point: str,
    quota_bytes: int,
) -> dict:
    """Allocate an exclusive portion of a delegation to one enforcement point."""

    if not enforcement_point.strip():
        raise QuotaError("Enforcement point cannot be empty.")

    if quota_bytes <= 0:
        raise QuotaError("Partition quota must be greater than zero.")

    with get_connection() as connection:
        with connection.cursor() as cursor:
            # Lock the delegation to prevent concurrent allocations
            # from exceeding its total quota.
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

            delegation_id, total_quota, status, expires_at = delegation

            if status != "active":
                raise QuotaError(f"Delegation is not active: {status}.")

            if expires_at <= datetime.now(timezone.utc):
                raise QuotaError("Delegation has expired.")

            # Calculate how much quota is already assigned to partitions.
            cursor.execute(
                """
                SELECT COALESCE(SUM(allocated_quota_bytes), 0)
                FROM quota_partitions
                WHERE delegation_id = %s
                """,
                (delegation_id,),
            )
            allocated_partitions = cursor.fetchone()[0]

            if allocated_partitions + quota_bytes > total_quota:
                raise QuotaError(
                    "Partition allocation would exceed the delegation quota."
                )

            # Insert the new exclusive partition.
            cursor.execute(
                """
                INSERT INTO quota_partitions (
                    delegation_id,
                    enforcement_point,
                    allocated_quota_bytes
                )
                VALUES (%s, %s, %s)
                RETURNING id, allocated_quota_bytes, consumed_quota_bytes
                """,
                (delegation_id, enforcement_point, quota_bytes),
            )
            partition = cursor.fetchone()

    return {
        "partition_id": partition[0],
        "delegation_ref": delegation_ref,
        "enforcement_point": enforcement_point,
        "allocated_quota_bytes": partition[1],
        "consumed_quota_bytes": partition[2],
        "remaining_quota_bytes": partition[1] - partition[2],
    }


def authorize_partition_consumption(
    delegation_ref: str,
    enforcement_point: str,
    requested_bytes: int,
) -> dict:
    """Authorize consumption only against the named enforcement point's partition."""

    if requested_bytes <= 0:
        raise QuotaError("Requested bytes must be greater than zero.")

    if not enforcement_point.strip():
        raise QuotaError("Enforcement point cannot be empty.")

    transaction_ref = uuid4()
    started_at = datetime.now(timezone.utc)

    with get_connection() as connection:
        with connection.cursor() as cursor:
            # Lock the delegation first, establishing a consistent lock order
            # with allocate_partition.
            cursor.execute(
                """
                SELECT id, status, expires_at
                FROM delegations
                WHERE delegation_ref = %s
                FOR UPDATE
                """,
                (delegation_ref,),
            )
            delegation = cursor.fetchone()

            if delegation is None:
                raise QuotaError("Delegation not found.")

            delegation_id, status, expires_at = delegation

            if status != "active":
                raise QuotaError(f"Delegation is not active: {status}.")

            if expires_at <= datetime.now(timezone.utc):
                raise QuotaError("Delegation has expired.")

            # Lock this enforcement point's partition.
            cursor.execute(
                """
                SELECT id, allocated_quota_bytes, consumed_quota_bytes
                FROM quota_partitions
                WHERE delegation_id = %s
                  AND enforcement_point = %s
                FOR UPDATE
                """,
                (delegation_id, enforcement_point),
            )
            partition = cursor.fetchone()

            if partition is None:
                raise QuotaError(
                    f"No quota partition exists for {enforcement_point}."
                )

            partition_id, allocated_bytes, consumed_bytes = partition
            remaining_bytes = allocated_bytes - consumed_bytes
            authorized_bytes = min(requested_bytes, remaining_bytes)

            if authorized_bytes == 0:
                outcome = "rejected"
            elif authorized_bytes < requested_bytes:
                outcome = "partially_approved"
            else:
                outcome = "approved"

            if authorized_bytes > 0:
                cursor.execute(
                    """
                    UPDATE quota_partitions
                    SET consumed_quota_bytes = consumed_quota_bytes + %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    (authorized_bytes, partition_id),
                )

                cursor.execute(
                    """
                    UPDATE delegations
                    SET consumed_quota_bytes = consumed_quota_bytes + %s
                    WHERE id = %s
                    """,
                    (authorized_bytes, delegation_id),
                )

            completed_at = datetime.now(timezone.utc)
            latency_ms = (completed_at - started_at).total_seconds() * 1000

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
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(transaction_ref),
                    delegation_id,
                    enforcement_point,
                    requested_bytes,
                    authorized_bytes,
                    outcome,
                    started_at,
                    completed_at,
                    latency_ms,
                ),
            )

    return {
        "transaction_ref": str(transaction_ref),
        "delegation_ref": delegation_ref,
        "enforcement_point": enforcement_point,
        "requested_bytes": requested_bytes,
        "authorized_bytes": authorized_bytes,
        "remaining_partition_bytes": remaining_bytes - authorized_bytes,
        "outcome": outcome,
        "latency_ms": round(latency_ms, 3),
    }
