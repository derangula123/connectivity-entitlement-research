from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from uuid import uuid4

from db import get_connection
from local_partition_store import _database_path


BYTES_PER_GB = 1_000_000_000


class VoucherError(Exception):
    """Raised when a voucher operation cannot be completed."""


def _utc_now():
    return datetime.now(timezone.utc)


def _local_connection(enforcement_point: str):
    """Open the persistent local database for an enforcement point."""
    path = Path(_database_path(enforcement_point))
    path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(
        str(path),
        timeout=30,
        isolation_level=None,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 30000")

    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS local_vouchers (
            voucher_ref TEXT PRIMARY KEY,
            delegation_ref TEXT NOT NULL,
            enforcement_point TEXT NOT NULL,
            value_bytes INTEGER NOT NULL CHECK (value_bytes > 0),
            redeemed_bytes INTEGER NOT NULL DEFAULT 0
                CHECK (redeemed_bytes >= 0),
            status TEXT NOT NULL
                CHECK (status IN (
                    'pending', 'issued', 'partially_redeemed',
                    'redeemed', 'expired', 'revoked'
                )),
            expires_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (redeemed_bytes <= value_bytes)
        );

        CREATE TABLE IF NOT EXISTS local_voucher_transactions (
            transaction_ref TEXT PRIMARY KEY,
            voucher_ref TEXT NOT NULL,
            delegation_ref TEXT NOT NULL,
            enforcement_point TEXT NOT NULL,
            requested_bytes INTEGER NOT NULL CHECK (requested_bytes > 0),
            authorized_bytes INTEGER NOT NULL DEFAULT 0
                CHECK (authorized_bytes >= 0),
            outcome TEXT NOT NULL
                CHECK (outcome IN (
                    'approved', 'partially_approved', 'rejected'
                )),
            request_started_at TEXT NOT NULL,
            authorization_completed_at TEXT NOT NULL,
            latency_ms REAL NOT NULL CHECK (latency_ms >= 0),
            synced INTEGER NOT NULL DEFAULT 0 CHECK (synced IN (0, 1)),
            CHECK (authorized_bytes <= requested_bytes)
        );

        CREATE INDEX IF NOT EXISTS idx_local_voucher_transactions_sync
        ON local_voucher_transactions(synced);
        """
    )

    return connection


def issue_voucher(
    delegation_ref: str,
    enforcement_point: str,
    value_bytes: int,
) -> dict:
    """
    Issue a uniquely identified voucher and provision it to one
    enforcement point.

    The sum of all vouchers issued for a delegation cannot exceed
    that delegation's allocated quota.
    """
    if not enforcement_point.strip():
        raise VoucherError("Enforcement point cannot be empty.")

    if value_bytes <= 0:
        raise VoucherError("Voucher value must be greater than zero.")

    voucher_ref = str(uuid4())

    # Reserve the voucher amount centrally before provisioning it locally.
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
                raise VoucherError("Delegation not found.")

            delegation_id, allocated_bytes, status, expires_at = delegation

            if status != "active":
                raise VoucherError(
                    f"Delegation is not active: {status}."
                )

            if expires_at <= _utc_now():
                raise VoucherError("Delegation has expired.")

            cursor.execute(
                """
                SELECT COALESCE(SUM(value_bytes), 0)
                FROM vouchers
                WHERE delegation_id = %s
                """,
                (delegation_id,),
            )
            previously_issued_bytes = cursor.fetchone()[0]

            if previously_issued_bytes + value_bytes > allocated_bytes:
                raise VoucherError(
                    "Issuing this voucher would exceed the delegation quota."
                )

            cursor.execute(
                """
                INSERT INTO vouchers (
                    voucher_ref,
                    delegation_id,
                    value_bytes,
                    expires_at,
                    enforcement_point
                )
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, issued_at, expires_at
                """,
                (
                    voucher_ref,
                    delegation_id,
                    value_bytes,
                    expires_at,
                    enforcement_point,
                ),
            )
            voucher = cursor.fetchone()

    # The central voucher is durable now. Provisioning can be retried
    # if the local database is temporarily unavailable.
    provision_voucher(voucher_ref, enforcement_point)

    return {
        "voucher_ref": voucher_ref,
        "delegation_ref": delegation_ref,
        "enforcement_point": enforcement_point,
        "value_bytes": value_bytes,
        "redeemed_bytes": 0,
        "status": "issued",
        "issued_at": voucher[1].isoformat(),
        "expires_at": voucher[2].isoformat(),
    }

def provision_voucher(
    voucher_ref: str,
    enforcement_point: str,
) -> dict:
    """
    Provision an existing central voucher to its assigned local
    enforcement point. Safe to retry after a provisioning failure.
    """
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    v.voucher_ref,
                    d.delegation_ref,
                    v.value_bytes,
                    v.redeemed_bytes,
                    v.status,
                    v.expires_at,
                    v.enforcement_point,
                    d.status
                FROM vouchers v
                JOIN delegations d ON d.id = v.delegation_id
                WHERE v.voucher_ref = %s
                FOR UPDATE OF d
                """,
                (voucher_ref,),
            )
            voucher = cursor.fetchone()

        if voucher is None:
            raise VoucherError("Voucher not found.")

        (
            central_ref,
            delegation_ref,
            value_bytes,
            redeemed_bytes,
            status,
            expires_at,
            assigned_point,
            delegation_status,
        ) = voucher

        if assigned_point is None:
            raise VoucherError(
                "Legacy voucher has no exclusive enforcement-point assignment. "
                "Provisioning is blocked pending migration review."
            )

        if assigned_point != enforcement_point:
            raise VoucherError("Voucher is assigned to a different enforcement point.")

        if delegation_status != "active":
            raise VoucherError(f"Delegation is not active: {delegation_status}.")

        connection = _local_connection(enforcement_point)

        try:
            connection.execute("BEGIN IMMEDIATE")

            existing = connection.execute(
                """
                SELECT delegation_ref, value_bytes
                FROM local_vouchers
                WHERE voucher_ref = ?
                """,
                (str(central_ref),),
            ).fetchone()

            if existing is not None:
                if (
                    existing["delegation_ref"] != str(delegation_ref)
                    or existing["value_bytes"] != value_bytes
                ):
                    raise VoucherError(
                        "Existing local voucher does not match central state."
                    )

                connection.commit()
                return {
                    "voucher_ref": str(central_ref),
                    "enforcement_point": enforcement_point,
                    "status": "already_provisioned",
                }

            local_status = status
            if status == "issued" and redeemed_bytes > 0:
                local_status = (
                    "redeemed"
                    if redeemed_bytes == value_bytes
                    else "partially_redeemed"
                )

            connection.execute(
                """
                INSERT INTO local_vouchers (
                    voucher_ref,
                    delegation_ref,
                    enforcement_point,
                    value_bytes,
                    redeemed_bytes,
                    status,
                    expires_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(central_ref),
                    str(delegation_ref),
                    enforcement_point,
                    value_bytes,
                    redeemed_bytes,
                    local_status,
                    expires_at.isoformat(),
                    _utc_now().isoformat(),
                ),
            )

            connection.commit()

        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

        return {
            "voucher_ref": str(central_ref),
            "enforcement_point": enforcement_point,
            "status": "provisioned",
        }


def validate_voucher_for_gateway(
    voucher_ref: str,
    delegation_ref: str,
    enforcement_point: str,
) -> None:
    connection = _local_connection(enforcement_point)

    try:
        voucher = connection.execute(
            """
            SELECT status, expires_at, value_bytes, redeemed_bytes
            FROM local_vouchers
            WHERE voucher_ref = ?
              AND delegation_ref = ?
              AND enforcement_point = ?
            """,
            (voucher_ref, delegation_ref, enforcement_point),
        ).fetchone()
    finally:
        connection.close()

    if voucher is None:
        raise VoucherError(
            "Voucher is not provisioned for this delegation at this enforcement point."
        )
    if datetime.fromisoformat(voucher["expires_at"]) <= _utc_now():
        raise VoucherError("Voucher has expired.")
    if voucher["redeemed_bytes"] >= voucher["value_bytes"]:
        raise VoucherError("Voucher has no remaining balance.")
    if voucher["status"] not in ("issued", "partially_redeemed"):
        raise VoucherError(f"Voucher is not usable: {voucher['status']}.")


def redeem_voucher(
    voucher_ref: str,
    enforcement_point: str,
    requested_bytes: int,
) -> dict:
    """
    Redeem a voucher locally, without a PostgreSQL request on the
    normal authorization path.
    """
    if requested_bytes <= 0:
        raise VoucherError("Requested bytes must be greater than zero.")

    if not enforcement_point.strip():
        raise VoucherError("Enforcement point cannot be empty.")

    transaction_ref = str(uuid4())
    started_at = _utc_now()
    connection = _local_connection(enforcement_point)

    try:
        # Serializes concurrent local redemptions.
        connection.execute("BEGIN IMMEDIATE")

        voucher = connection.execute(
            """
            SELECT *
            FROM local_vouchers
            WHERE voucher_ref = ?
              AND enforcement_point = ?
            """,
            (voucher_ref, enforcement_point),
        ).fetchone()

        if voucher is None:
            raise VoucherError(
                "Voucher is not provisioned at this enforcement point."
            )

        now = _utc_now()
        current_status = voucher["status"]

        if current_status in ("revoked", "expired", "pending"):
            authorized_bytes = 0
        elif datetime.fromisoformat(voucher["expires_at"]) <= now:
            authorized_bytes = 0
            current_status = "expired"
        else:
            remaining_bytes = (
                voucher["value_bytes"] - voucher["redeemed_bytes"]
            )
            authorized_bytes = min(requested_bytes, remaining_bytes)

        if authorized_bytes == 0:
            outcome = "rejected"
        elif authorized_bytes < requested_bytes:
            outcome = "partially_approved"
        else:
            outcome = "approved"

        new_redeemed_bytes = (
            voucher["redeemed_bytes"] + authorized_bytes
        )

        if current_status == "expired":
            new_status = "expired"
        elif current_status == "revoked":
            new_status = "revoked"
        elif new_redeemed_bytes == voucher["value_bytes"]:
            new_status = "redeemed"
        elif new_redeemed_bytes > 0:
            new_status = "partially_redeemed"
        else:
            new_status = current_status

        completed_at = _utc_now()
        latency_ms = (completed_at - started_at).total_seconds() * 1000

        connection.execute(
            """
            UPDATE local_vouchers
            SET redeemed_bytes = ?,
                status = ?,
                updated_at = ?
            WHERE voucher_ref = ?
            """,
            (
                new_redeemed_bytes,
                new_status,
                completed_at.isoformat(),
                voucher_ref,
            ),
        )

        connection.execute(
            """
            INSERT INTO local_voucher_transactions (
                transaction_ref,
                voucher_ref,
                delegation_ref,
                enforcement_point,
                requested_bytes,
                authorized_bytes,
                outcome,
                request_started_at,
                authorization_completed_at,
                latency_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                transaction_ref,
                voucher_ref,
                voucher["delegation_ref"],
                enforcement_point,
                requested_bytes,
                authorized_bytes,
                outcome,
                started_at.isoformat(),
                completed_at.isoformat(),
                latency_ms,
            ),
        )

        connection.commit()

        return {
            "transaction_ref": transaction_ref,
            "voucher_ref": voucher_ref,
            "delegation_ref": voucher["delegation_ref"],
            "enforcement_point": enforcement_point,
            "requested_bytes": requested_bytes,
            "authorized_bytes": authorized_bytes,
            "voucher_redeemed_bytes": new_redeemed_bytes,
            "voucher_remaining_bytes": (
                voucher["value_bytes"] - new_redeemed_bytes
            ),
            "outcome": outcome,
            "status": new_status,
            "latency_ms": round(latency_ms, 3),
        }

    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def sync_voucher_state(
    delegation_ref: str,
    enforcement_point: str,
) -> dict:
    """
    Reconcile unsynchronized local voucher transactions with PostgreSQL.

    Central state is updated before local transactions are marked synced.
    If the process fails between those steps, a retry is safe because
    transaction_ref is unique in PostgreSQL.
    """
    local = _local_connection(enforcement_point)

    try:
        rows = local.execute(
            """
            SELECT *
            FROM local_voucher_transactions
            WHERE synced = 0 AND delegation_ref = ?
            ORDER BY request_started_at, transaction_ref
            """,
            (delegation_ref,),
        ).fetchall()

        local_vouchers = local.execute(
            """
            SELECT *
            FROM local_vouchers
            WHERE enforcement_point = ? AND delegation_ref = ?
            """,
            (enforcement_point, delegation_ref),
        ).fetchall()

        transaction_refs = [row["transaction_ref"] for row in rows]
        local_states = {
            row["voucher_ref"]: row for row in local_vouchers
        }

        # An enforcement point with no local voucher state must not
        # report successful reconciliation for this delegation.
        if not local_states:
            raise VoucherError(
                "No local vouchers exist for this delegation "
                "at the requested enforcement point."
            )


        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, status
                    FROM delegations
                    WHERE delegation_ref = %s
                    FOR UPDATE
                    """,
                    (delegation_ref,),
                )
                delegation = cursor.fetchone()

                if delegation is None:
                    raise VoucherError("Delegation not found.")

                delegation_id, delegation_status = delegation

                for row in rows:
                    cursor.execute(
                        """
                        SELECT id
                        FROM vouchers
                        WHERE voucher_ref = %s
                          AND delegation_id = %s
                        FOR UPDATE
                        """,
                        (row["voucher_ref"], delegation_id),
                    )
                    central_voucher = cursor.fetchone()

                    if central_voucher is None:
                        raise VoucherError(
                            "Local transaction refers to an unknown voucher."
                        )

                    voucher_id = central_voucher[0]

                    cursor.execute(
                        """
                        INSERT INTO consumption_transactions (
                            transaction_ref,
                            delegation_id,
                            voucher_id,
                            enforcement_point,
                            requested_bytes,
                            authorized_bytes,
                            outcome,
                            request_started_at,
                            authorization_completed_at,
                            latency_ms
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        ON CONFLICT (transaction_ref) DO NOTHING
                        """,
                        (
                            row["transaction_ref"],
                            delegation_id,
                            voucher_id,
                            enforcement_point,
                            row["requested_bytes"],
                            row["authorized_bytes"],
                            row["outcome"],
                            datetime.fromisoformat(
                                row["request_started_at"]
                            ),
                            datetime.fromisoformat(
                                row["authorization_completed_at"]
                            ),
                            row["latency_ms"],
                        ),
                    )

                for voucher_ref, state in local_states.items():
                    cursor.execute(
                        """
                        SELECT id, value_bytes, redeemed_bytes, status
                        FROM vouchers
                        WHERE voucher_ref = %s
                          AND delegation_id = %s
                        FOR UPDATE
                        """,
                        (voucher_ref, delegation_id),
                    )
                    central_voucher = cursor.fetchone()

                    if central_voucher is None:
                        raise VoucherError(
                            "Local voucher is missing from central state."
                        )

                    (
                        voucher_id,
                        value_bytes,
                        central_redeemed_bytes,
                        central_status,
                    ) = central_voucher

                    # Validate independently recorded authorization totals.
                    # Historical vouchers remain unchanged for reproducibility.
                    cursor.execute(
                        """
                        SELECT enforcement_point
                        FROM vouchers
                        WHERE id = %s
                        """,
                        (voucher_id,),
                    )
                    assigned_point = cursor.fetchone()[0]

                    if assigned_point is not None:
                        if assigned_point != enforcement_point:
                            raise VoucherError(
                                "Voucher reconciliation attempted from "
                                "an unassigned enforcement point."
                            )

                        cursor.execute(
                            """
                            SELECT COALESCE(SUM(authorized_bytes), 0)
                            FROM consumption_transactions
                            WHERE voucher_id = %s
                            """,
                            (voucher_id,),
                        )
                        ledger_bytes = cursor.fetchone()[0]

                        if ledger_bytes > value_bytes:
                            raise VoucherError(
                                "Voucher accounting violation: authorized "
                                "transactions exceed the voucher limit."
                            )

                        if ledger_bytes != state["redeemed_bytes"]:
                            raise VoucherError(
                                "Voucher accounting mismatch between "
                                "transaction ledger and local redemption."
                            )

                    if state["value_bytes"] != value_bytes:
                        raise VoucherError(
                            "Local and central voucher values disagree."
                        )

                    if central_redeemed_bytes > state["redeemed_bytes"]:
                        raise VoucherError(
                            "Central redeemed amount exceeds local state; "
                            "manual investigation is required."
                        )

                    # Never overwrite a revocation with an ordinary
                    # redemption status.
                    if central_status != "revoked":
                        if state["status"] == "expired":
                            new_status = "expired"
                        elif state["redeemed_bytes"] == value_bytes:
                            new_status = "redeemed"
                        elif state["redeemed_bytes"] > 0:
                            new_status = "partially_redeemed"
                        else:
                            new_status = central_status

                        cursor.execute(
                            """
                            UPDATE vouchers
                            SET redeemed_bytes = %s, status = %s
                            WHERE id = %s
                            """,
                            (
                                state["redeemed_bytes"],
                                new_status,
                                voucher_id,
                            ),
                        )

                # For this voucher mechanism, central consumption is
                # derived from voucher redemption, not added per retry.
                cursor.execute(
                    """
                    SELECT COALESCE(SUM(redeemed_bytes), 0)
                    FROM vouchers
                    WHERE delegation_id = %s
                    """,
                    (delegation_id,),
                )
                total_redeemed_bytes = cursor.fetchone()[0]

                cursor.execute(
                    """
                    UPDATE delegations
                    SET consumed_quota_bytes = %s
                    WHERE id = %s
                    """,
                    (total_redeemed_bytes, delegation_id),
                )

        # PostgreSQL has committed. Mark local transactions synced.
        if transaction_refs:
            local.execute("BEGIN IMMEDIATE")
            local.executemany(
                """
                UPDATE local_voucher_transactions
                SET synced = 1
                WHERE transaction_ref = ?
                """,
                [(ref,) for ref in transaction_refs],
            )
            local.commit()

        return {
            "delegation_ref": delegation_ref,
            "enforcement_point": enforcement_point,
            "transactions_synchronized": len(transaction_refs),
            "local_vouchers_examined": len(local_states),
            "central_consumed_quota_bytes": total_redeemed_bytes,
            "status": "synchronized",
        }

    except Exception:
        if local.in_transaction:
            local.rollback()
        raise
    finally:
        local.close()