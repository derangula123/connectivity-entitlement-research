"""Revocation and propagation measurements for connectivity entitlements.

A remote revocation event is locked in PostgreSQL while its enforcement point
is updated. The local operation is idempotent, so it can safely be retried if
the process fails after the local commit but before the PostgreSQL commit.
"""

import json
import sqlite3
from datetime import datetime, timezone

from db import get_connection
from local_partition_store import (
    _database_path,
    get_local_partition,
    set_local_partition_status,
    LocalPartitionError,
)
from voucher_service import _local_connection

VALID_MECHANISMS = {"centralized", "exclusive_partition", "voucher"}


class RevocationError(Exception):
    """Raised when a revocation operation cannot be completed."""


def _utc_now():
    return datetime.now(timezone.utc)


def _iso(value):
    return value.isoformat() if value else None


def _load_details(value):
    return json.loads(value) if isinstance(value, str) else value


def _local_snapshot(delegation_ref, enforcement_point, mechanism):
    """Read local consumption before requesting remote revocation."""
    if mechanism == "exclusive_partition":
        partition = get_local_partition(delegation_ref, enforcement_point)
        if partition is None:
            raise RevocationError(
                f"No local partition exists at {enforcement_point}."
            )
        return int(partition["consumed_quota_bytes"])

    local = _local_connection(enforcement_point)
    try:
        row = local.execute(
            """
            SELECT COALESCE(SUM(redeemed_bytes), 0), COUNT(*)
            FROM local_vouchers
            WHERE delegation_ref = ? AND enforcement_point = ?
            """,
            (delegation_ref, enforcement_point),
        ).fetchone()
        if int(row[1]) == 0:
            raise RevocationError(
                f"No local vouchers exist at {enforcement_point}."
            )
        return int(row[0])
    finally:
        local.close()



def _reject_partition_revocation_from_other_page(cursor, delegation_id):
    cursor.execute(
        """
        SELECT 1 FROM quota_partitions
        WHERE delegation_id = %s AND status = 'active'
        LIMIT 1
        """,
        (delegation_id,),
    )
    if cursor.fetchone():
        raise RevocationError("This delegation has an active quota partition. Use the M2 page.")


def _reject_voucher_revocation_from_other_page(cursor, delegation_id):
    cursor.execute(
        """
        SELECT 1 FROM vouchers
        WHERE delegation_id = %s AND expires_at > CURRENT_TIMESTAMP
          AND status IN ('issued', 'partially_redeemed')
        LIMIT 1
        """,
        (delegation_id,),
    )
    if cursor.fetchone():
        raise RevocationError(
            "This delegation has live vouchers. Use Revoke Voucher Delegation on the M3 page."
        )




def request_revocation(delegation_ref: str, mechanism: str, enforcement_points=None, *, managed_voucher: bool = False, managed_partition: bool = False,) -> dict:
    """Request immediate central revocation or distributed revocation."""
    if mechanism not in VALID_MECHANISMS:
        raise RevocationError(f"Unsupported mechanism: {mechanism}.")

    managed = (managed_voucher and mechanism == "voucher") or (
        managed_partition and mechanism == "exclusive_partition"
    )
    if mechanism == "centralized":
        points = ["CENTRAL"]
    elif managed:
        points = []
    else:
        if not enforcement_points:
            raise RevocationError(
                "Provide the enforcement points that must receive the revocation."
            )
        points = list(dict.fromkeys(enforcement_points))
        if any(not isinstance(point, str) or not point.strip() for point in points):
            raise RevocationError("Enforcement-point names cannot be empty.")

    snapshots = {}
    if mechanism != "centralized":
        for point in points:
            snapshots[point] = _local_snapshot(delegation_ref, point, mechanism)

    requested_at = _utc_now()
    new_status = "revoked" if mechanism == "centralized" else "revocation_pending"

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, status FROM delegations
                WHERE delegation_ref = %s FOR UPDATE
                """,
                (delegation_ref,),
            )
            row = cursor.fetchone()
            if row is None:
                raise RevocationError("Delegation not found.")
            delegation_id, status = row

            if managed:
                if mechanism == "voucher":
                    _reject_partition_revocation_from_other_page(cursor, delegation_id)
                else:
                    _reject_voucher_revocation_from_other_page(cursor, delegation_id)

                cursor.execute(
                    """
                    SELECT details->>'enforcement_point', processed_at
                    FROM revocation_events
                    WHERE delegation_id = %s AND details->>'mechanism' = %s
                    """,
                    (delegation_id, mechanism),
                )
                managed_events = cursor.fetchall()
                if status in {"revocation_pending", "revoked"} and managed_events:
                    return {
                        "status": status,
                        "enforcement_points": [
                            point for point, processed_at in managed_events if processed_at is None
                        ],
                    }
                if status not in {"active", "revoked"}:
                    raise RevocationError(f"Cannot revoke a delegation with status '{status}'.")

                if mechanism == "exclusive_partition":
                    cursor.execute(
                        """
                        SELECT enforcement_point FROM quota_partitions
                        WHERE delegation_id = %s AND status = 'active'
                        ORDER BY enforcement_point
                        """,
                        (delegation_id,),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT DISTINCT enforcement_point
                        FROM vouchers
                        WHERE delegation_id = %s AND expires_at > CURRENT_TIMESTAMP
                          AND status IN ('issued', 'partially_redeemed')
                        ORDER BY enforcement_point
                        """,
                        (delegation_id,),
                    )
                points = [point for (point,) in cursor.fetchall()]
                if not points or any(not point for point in points):
                    raise RevocationError("Active entitlements must have recorded enforcement points.")
                snapshots = {
                    point: _local_snapshot(delegation_ref, point, mechanism)
                    for point in points
                }
                requested_at = _utc_now()
            else:
                if mechanism == "centralized" and status == "active":
                    _reject_partition_revocation_from_other_page(cursor, delegation_id)
                    _reject_voucher_revocation_from_other_page(cursor, delegation_id)
                if status in {"revoked", "expired"}:
                    raise RevocationError(f"Cannot revoke a delegation with status '{status}'.")
                if status == "revocation_pending":
                    raise RevocationError("A revocation request is already pending.")
            cursor.execute(
                "UPDATE delegations SET status = %s, revoked_at = %s WHERE id = %s",
                (new_status, requested_at, delegation_id),
            )

            for point in points:
                details = {
                    "mechanism": mechanism,
                    "enforcement_point": point,
                    "snapshot_consumed_bytes": snapshots.get(point, 0),
                }
                processed_at = requested_at if mechanism == "centralized" else None
                cursor.execute(
                    """
                    INSERT INTO revocation_events (
                        delegation_id, requested_at, processed_at,
                        propagation_delay_ms, additional_authorized_bytes, details
                    )
                    VALUES (%s, %s, %s, %s, 0, %s::jsonb)
                    RETURNING id
                    """,
                    (
                        delegation_id, requested_at, processed_at,
                        0.0 if processed_at else None, json.dumps(details),
                    ),
                )
                event_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO audit_events (
                        delegation_id, event_type, enforcement_point, details, occurred_at
                    )
                    VALUES (%s, 'revocation_requested', %s, %s::jsonb, %s)
                    """,
                    (
                        delegation_id, point,
                        json.dumps({**details, "revocation_event_id": event_id}),
                        requested_at,
                    ),
                )

    return {
        "delegation_ref": delegation_ref,
        "mechanism": mechanism,
        "status": new_status,
        "requested_at": _iso(requested_at),
        "enforcement_points": points,
        "message": (
            "Centralized authorization revoked."
            if mechanism == "centralized"
            else "Revocation requested; each remote enforcement point must process it."
        ),
    }

def _apply_local_revocation(
    delegation_ref,
    enforcement_point,
    mechanism,
    requested_at,
):
    """Apply local revocation and return
    (consumed_bytes, last_authorization_at, outstanding_voucher_refs).
    """
    requested_iso = _iso(requested_at)

    if mechanism == "exclusive_partition":
        state = get_local_partition(delegation_ref, enforcement_point)

        if state is None:
            raise RevocationError(
                f"No local partition exists at {enforcement_point}."
            )

        # Disable future authorization at this enforcement point.
        set_local_partition_status(
            delegation_ref,
            enforcement_point,
            "revoked",
        )

        state = get_local_partition(delegation_ref, enforcement_point)

        if state is None:
            raise RevocationError(
                "Local partition disappeared during revocation."
            )

        local = sqlite3.connect(
            str(_database_path(enforcement_point)),
            timeout=30,
        )

        try:
            row = local.execute(
                """
                SELECT MAX(authorization_completed_at)
                FROM local_consumption_transactions
                WHERE delegation_ref = ?
                  AND enforcement_point = ?
                  AND authorized_bytes > 0
                  AND authorization_completed_at >= ?
                """,
                (
                    delegation_ref,
                    enforcement_point,
                    requested_iso,
                ),
            ).fetchone()

            return (
                int(state["consumed_quota_bytes"]),
                row[0],
                [],
            )
        finally:
            local.close()

    if mechanism != "voucher":
        raise RevocationError(
            f"Unsupported revocation mechanism: {mechanism}."
        )

    local = _local_connection(enforcement_point)

    try:
        # Serialize local voucher redemptions against revocation.
        local.execute("BEGIN IMMEDIATE")

        # Identify vouchers that still have unused entitlement.
        # Fully redeemed vouchers must retain their redeemed status.
        rows = local.execute(
            """
            SELECT voucher_ref
            FROM local_vouchers
            WHERE delegation_ref = ?
              AND enforcement_point = ?
              AND redeemed_bytes < value_bytes
            """,
            (
                delegation_ref,
                enforcement_point,
            ),
        ).fetchall()

        outstanding_voucher_refs = [
            row["voucher_ref"] for row in rows
        ]

        if not outstanding_voucher_refs:
            # There may be no outstanding vouchers because all vouchers
            # have already been redeemed. Check that this EP has vouchers
            # for the delegation before treating this as a valid no-op.
            existing = local.execute(
                """
                SELECT COUNT(*)
                FROM local_vouchers
                WHERE delegation_ref = ?
                  AND enforcement_point = ?
                """,
                (
                    delegation_ref,
                    enforcement_point,
                ),
            ).fetchone()[0]

            if existing == 0:
                raise RevocationError(
                    f"No local vouchers exist at {enforcement_point}."
                )

        # Revoke only vouchers that still have unused quota and are
        # currently eligible for revocation.
        local.execute(
            """
            UPDATE local_vouchers
            SET status = 'revoked',
                updated_at = ?
            WHERE delegation_ref = ?
              AND enforcement_point = ?
              AND redeemed_bytes < value_bytes
              AND status IN (
                  'pending',
                  'issued',
                  'partially_redeemed'
              )
            """,
            (
                _iso(_utc_now()),
                delegation_ref,
                enforcement_point,
            ),
        )

        consumed = local.execute(
            """
            SELECT COALESCE(SUM(redeemed_bytes), 0)
            FROM local_vouchers
            WHERE delegation_ref = ?
              AND enforcement_point = ?
            """,
            (
                delegation_ref,
                enforcement_point,
            ),
        ).fetchone()[0]

        last_auth = local.execute(
            """
            SELECT MAX(authorization_completed_at)
            FROM local_voucher_transactions
            WHERE delegation_ref = ?
              AND enforcement_point = ?
              AND authorized_bytes > 0
              AND authorization_completed_at >= ?
            """,
            (
                delegation_ref,
                enforcement_point,
                requested_iso,
            ),
        ).fetchone()[0]

        # Return outstanding refs even on a retry if they have already
        # been revoked but still contain unused quota.
        revoked_rows = local.execute(
            """
            SELECT voucher_ref
            FROM local_vouchers
            WHERE delegation_ref = ?
            AND enforcement_point = ?
            AND status = 'revoked'
            AND redeemed_bytes < value_bytes
            """,
            (
                delegation_ref,
                enforcement_point,
            ),
        ).fetchall()

        outstanding_voucher_refs = [
            row["voucher_ref"] for row in revoked_rows
        ]

        local.commit()

        return (
            int(consumed),
            last_auth,
            outstanding_voucher_refs,
        )

    except Exception:
        if local.in_transaction:
            local.rollback()
        raise

    finally:
        local.close()


def propagate_revocation(delegation_ref: str, enforcement_point: str, mechanism: str) -> dict:
    """Apply one pending remote revocation, serializing work on its event row."""
    if mechanism not in {"exclusive_partition", "voucher"}:
        raise RevocationError("Propagation is only used for remote mechanisms.")

    # Keep the PostgreSQL event-row lock until the event and central voucher
    # updates commit. A retry after a crash is safe because local revocation is idempotent.
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT re.id, re.delegation_id, re.requested_at, re.details, re.processed_at
                FROM revocation_events re
                JOIN delegations d ON d.id = re.delegation_id
                WHERE d.delegation_ref = %s
                  AND re.details->>'mechanism' = %s
                  AND re.details->>'enforcement_point' = %s
                ORDER BY re.id DESC
                LIMIT 1
                FOR UPDATE OF re
                """,
                (delegation_ref, mechanism, enforcement_point),
            )
            event = cursor.fetchone()
            if event is None:
                raise RevocationError(
                    "No revocation event exists for this delegation, mechanism, and enforcement point."
                )

            event_id, delegation_id, requested_at, raw_details, already_processed = event
            if already_processed is not None:
                raise RevocationError("This enforcement point has already processed the revocation.")

            details = _load_details(raw_details)
            snapshot = int(details.get("snapshot_consumed_bytes", 0))

            current_consumed, last_auth, voucher_refs = _apply_local_revocation(
                delegation_ref, enforcement_point, mechanism, requested_at
            )

            if mechanism == "voucher" and voucher_refs:
                # Central vouchers have no enforcement_point column. Update only
                # the voucher IDs found in this enforcement point's local store.
                cursor.execute(
                    """
                    UPDATE vouchers v
                    SET status = 'revoked'
                    WHERE v.voucher_ref = ANY(%s::uuid[])
                      AND v.delegation_id = %s
                      AND v.status IN ('issued', 'partially_redeemed')
                    """,
                    (voucher_refs, delegation_id),
                )
            if mechanism == "exclusive_partition":
                cursor.execute(
                    """
                    UPDATE quota_partitions AS qp
                    SET status = 'revoked',
                        updated_at = CURRENT_TIMESTAMP
                    FROM delegations AS d
                    WHERE qp.delegation_id = d.id
                    AND d.delegation_ref = %s
                    AND qp.enforcement_point = %s
                    AND qp.status IN ('active', 'revoked')
                    """,
                    (delegation_ref, enforcement_point),
                )

                if cursor.rowcount != 1:
                    raise RevocationError(
                        "Could not update the central partition status to revoked."
                    )

            processed_at = _utc_now()
            delay_ms = max(0.0, (processed_at - requested_at).total_seconds() * 1000)
            additional_bytes = max(0, current_consumed - snapshot)

            cursor.execute(
                """
                UPDATE revocation_events
                SET processed_at = %s, last_authorization_at = %s,
                    propagation_delay_ms = %s, additional_authorized_bytes = %s
                WHERE id = %s AND processed_at IS NULL
                """,
                (processed_at, last_auth, delay_ms, additional_bytes, event_id),
            )
            if cursor.rowcount != 1:
                raise RevocationError("The revocation event was already processed.")

            cursor.execute(
                """
                INSERT INTO audit_events (
                    delegation_id, event_type, enforcement_point, details, occurred_at
                )
                VALUES (%s, 'revocation_propagated', %s, %s::jsonb, %s)
                """,
                (
                    delegation_id, enforcement_point,
                    json.dumps({
                        "mechanism": mechanism,
                        "revocation_event_id": event_id,
                        "propagation_delay_ms": round(delay_ms, 3),
                        "additional_authorized_bytes": additional_bytes,
                    }),
                    processed_at,
                ),
            )
            cursor.execute(
                """
                SELECT COUNT(*) FROM revocation_events
                WHERE delegation_id = %s AND processed_at IS NULL
                  AND details->>'mechanism' = %s
                """,
                (delegation_id, mechanism),
            )
            pending_count = int(cursor.fetchone()[0])

            if pending_count == 0:
                cursor.execute(
                    """
                    UPDATE delegations SET status = 'revoked'
                    WHERE id = %s AND status = 'revocation_pending'
                    """,
                    (delegation_id,),
                )
            

    return {
        "delegation_ref": delegation_ref,
        "mechanism": mechanism,
        "enforcement_point": enforcement_point,
        "processed_at": _iso(processed_at),
        "propagation_delay_ms": round(delay_ms, 3),
        "additional_authorized_bytes": additional_bytes,
        "last_authorization_at": last_auth,
        "remaining_enforcement_points": pending_count,
        "status": "revoked" if pending_count == 0 else "revocation_pending",
    }

def revoke_managed_voucher_delegation(delegation_ref: str) -> dict:
    return _revoke_managed_delegation(delegation_ref, "voucher")


def revoke_managed_partition_delegation(delegation_ref: str) -> dict:
    return _revoke_managed_delegation(delegation_ref, "exclusive_partition")


def _revoke_managed_delegation(delegation_ref: str, mechanism: str) -> dict:
    request = request_revocation(
        delegation_ref,
        mechanism,
        managed_voucher=mechanism == "voucher",
        managed_partition=mechanism == "exclusive_partition",
    )
    for point in request["enforcement_points"]:
        try:
            propagate_revocation(delegation_ref, point, mechanism)
        except (RevocationError, LocalPartitionError, sqlite3.Error):
            # Leave failed events pending. The next request resumes those events.
            continue

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT d.status, re.details->>'enforcement_point'
                FROM delegations d
                LEFT JOIN revocation_events re
                  ON re.delegation_id = d.id AND re.processed_at IS NULL
                  AND re.details->>'mechanism' = %s
                WHERE d.delegation_ref = %s
                ORDER BY re.details->>'enforcement_point'
                """,
                (mechanism, delegation_ref),
            )
            state = cursor.fetchall()
    if not state:
        raise RevocationError("Delegation not found.")
    return {
        "status": state[0][0],
        "pending_enforcement_points": [point for _, point in state if point is not None],
    }