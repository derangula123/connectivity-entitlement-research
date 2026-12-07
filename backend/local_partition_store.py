"""Persistent local quota enforcement for individual enforcement points.

Each enforcement point has its own SQLite database. Authorization uses
only that local database. PostgreSQL synchronization is handled separately
by partition_service.py.
"""

import hashlib
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


BASE_DIR = Path(__file__).resolve().parent
LOCAL_STATE_DIR = Path(
    os.environ.get(
        "LOCAL_STATE_DIR",
        str(BASE_DIR / "local_state"),
    )
)


class LocalPartitionError(Exception):
    """Raised when local partition state cannot be used safely."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _database_path(enforcement_point: str) -> Path:
    """Return a stable, safe database path for an enforcement point."""

    if not enforcement_point or not enforcement_point.strip():
        raise LocalPartitionError("Enforcement point cannot be empty.")

    LOCAL_STATE_DIR.mkdir(parents=True, exist_ok=True)

    safe_name = re.sub(
        r"[^A-Za-z0-9_-]",
        "_",
        enforcement_point,
    )[:40]

    digest = hashlib.sha256(
        enforcement_point.encode("utf-8")
    ).hexdigest()[:12]

    return LOCAL_STATE_DIR / f"{safe_name}_{digest}.sqlite3"


def _connect(enforcement_point: str) -> sqlite3.Connection:
    connection = sqlite3.connect(
        _database_path(enforcement_point),
        timeout=15,
        isolation_level=None,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 15000")
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _initialize_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS local_partitions (
            delegation_ref TEXT PRIMARY KEY,
            partition_id INTEGER NOT NULL,
            enforcement_point TEXT NOT NULL,
            allocated_quota_bytes INTEGER NOT NULL
                CHECK (allocated_quota_bytes > 0),
            consumed_quota_bytes INTEGER NOT NULL DEFAULT 0
                CHECK (
                    consumed_quota_bytes >= 0
                    AND consumed_quota_bytes <= allocated_quota_bytes
                ),
            status TEXT NOT NULL
                CHECK (
                    status IN (
                        'pending',
                        'active',
                        'revoked',
                        'expired'
                    )
                ),
            expires_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS local_consumption_transactions (
            transaction_ref TEXT PRIMARY KEY,
            delegation_ref TEXT NOT NULL,
            enforcement_point TEXT NOT NULL,
            requested_bytes INTEGER NOT NULL CHECK (requested_bytes > 0),
            authorized_bytes INTEGER NOT NULL
                CHECK (authorized_bytes >= 0),
            outcome TEXT NOT NULL
                CHECK (
                    outcome IN (
                        'approved',
                        'partially_approved',
                        'rejected',
                        'failed'
                    )
                ),
            request_started_at TEXT NOT NULL,
            authorization_completed_at TEXT NOT NULL,
            latency_ms REAL NOT NULL CHECK (latency_ms >= 0),
            synced INTEGER NOT NULL DEFAULT 0
                CHECK (synced IN (0, 1))
        );

        CREATE INDEX IF NOT EXISTS idx_local_transactions_unsynced
            ON local_consumption_transactions (synced);
        """
    )


def initialize_local_partition(
    *,
    delegation_ref: str,
    partition_id: int,
    enforcement_point: str,
    allocated_quota_bytes: int,
    expires_at: datetime,
) -> None:
    """Create pending local state without resetting existing consumption."""

    if partition_id <= 0:
        raise LocalPartitionError("Partition ID must be positive.")

    if allocated_quota_bytes <= 0:
        raise LocalPartitionError("Partition quota must be positive.")

    connection = _connect(enforcement_point)

    try:
        _initialize_schema(connection)
        connection.execute("BEGIN IMMEDIATE")

        existing = connection.execute(
            """
            SELECT partition_id, enforcement_point,
                   allocated_quota_bytes, expires_at
            FROM local_partitions
            WHERE delegation_ref = ?
            """,
            (delegation_ref,),
        ).fetchone()

        expected_expiry = _iso(expires_at)

        if existing:
            same_partition = (
                existing["partition_id"] == partition_id
                and existing["enforcement_point"] == enforcement_point
                and existing["allocated_quota_bytes"]
                    == allocated_quota_bytes
            )

            # ISO timestamps may have different representations, so compare
            # parsed UTC instants rather than the raw strings.
            try:
                same_expiry = (
                    datetime.fromisoformat(existing["expires_at"])
                    == datetime.fromisoformat(expected_expiry)
                )
            except ValueError:
                same_expiry = (
                    existing["expires_at"] == expected_expiry
                )

            if not same_partition or not same_expiry:
                raise LocalPartitionError(
                    "Existing local partition differs from the "
                    "coordinator's allocation. Refusing to overwrite it."
                )

            # Important: never reset consumption on repeated initialization.
        else:
            connection.execute(
                """
                INSERT INTO local_partitions (
                    delegation_ref,
                    partition_id,
                    enforcement_point,
                    allocated_quota_bytes,
                    consumed_quota_bytes,
                    status,
                    expires_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, 0, 'pending', ?, ?)
                """,
                (
                    delegation_ref,
                    partition_id,
                    enforcement_point,
                    allocated_quota_bytes,
                    expected_expiry,
                    _iso(_utc_now()),
                ),
            )

        connection.commit()

    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()


def activate_local_partition(
    delegation_ref: str,
    enforcement_point: str,
) -> None:
    """Activate a pending partition after coordinator activation."""

    connection = _connect(enforcement_point)

    try:
        _initialize_schema(connection)
        connection.execute("BEGIN IMMEDIATE")

        row = connection.execute(
            """
            SELECT status, expires_at
            FROM local_partitions
            WHERE delegation_ref = ?
            """,
            (delegation_ref,),
        ).fetchone()

        if row is None:
            raise LocalPartitionError(
                "Local partition does not exist."
            )

        if row["status"] == "expired":
            raise LocalPartitionError(
                "Expired local partition cannot be activated."
            )

        if row["status"] == "revoked":
            raise LocalPartitionError(
                "Revoked local partition cannot be activated."
            )

        expiry = datetime.fromisoformat(row["expires_at"])

        if expiry <= _utc_now():
            connection.execute(
                """
                UPDATE local_partitions
                SET status = 'expired', updated_at = ?
                WHERE delegation_ref = ?
                """,
                (_iso(_utc_now()), delegation_ref),
            )
            connection.commit()
            raise LocalPartitionError(
                "Partition expired before activation."
            )

        connection.execute(
            """
            UPDATE local_partitions
            SET status = 'active', updated_at = ?
            WHERE delegation_ref = ? AND status = 'pending'
            """,
            (_iso(_utc_now()), delegation_ref),
        )

        connection.commit()

    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()


def authorize_local_consumption(
    *,
    delegation_ref: str,
    enforcement_point: str,
    requested_bytes: int,
) -> dict:
    """Atomically authorize consumption using only local SQLite state."""

    if requested_bytes <= 0:
        raise LocalPartitionError(
            "Requested bytes must be greater than zero."
        )

    request_started_at = _utc_now()
    transaction_ref = str(uuid4())
    connection = _connect(enforcement_point)

    try:
        _initialize_schema(connection)
        connection.execute("BEGIN IMMEDIATE")

        row = connection.execute(
            """
            SELECT partition_id, allocated_quota_bytes,
                   consumed_quota_bytes, status, expires_at
            FROM local_partitions
            WHERE delegation_ref = ?
              AND enforcement_point = ?
            """,
            (delegation_ref, enforcement_point),
        ).fetchone()

        if row is None:
            raise LocalPartitionError(
                "No local partition exists for this delegation "
                "and enforcement point."
            )

        now = _utc_now()
        status = row["status"]

        if status == "active" and (
            datetime.fromisoformat(row["expires_at"]) <= now
        ):
            status = "expired"
            connection.execute(
                """
                UPDATE local_partitions
                SET status = 'expired', updated_at = ?
                WHERE delegation_ref = ?
                """,
                (_iso(now), delegation_ref),
            )

        if status != "active":
            authorized_bytes = 0
            outcome = "rejected"
        else:
            remaining_bytes = (
                row["allocated_quota_bytes"]
                - row["consumed_quota_bytes"]
            )

            authorized_bytes = min(
                requested_bytes,
                remaining_bytes,
            )

            if authorized_bytes == 0:
                outcome = "rejected"
            elif authorized_bytes < requested_bytes:
                outcome = "partially_approved"
            else:
                outcome = "approved"

            if authorized_bytes > 0:
                connection.execute(
                    """
                    UPDATE local_partitions
                    SET consumed_quota_bytes =
                            consumed_quota_bytes + ?,
                        updated_at = ?
                    WHERE delegation_ref = ?
                      AND status = 'active'
                      AND consumed_quota_bytes + ?
                            <= allocated_quota_bytes
                    """,
                    (
                        authorized_bytes,
                        _iso(now),
                        delegation_ref,
                        authorized_bytes,
                    ),
                )

                updated = connection.execute(
                    "SELECT changes()"
                ).fetchone()[0]

                if updated != 1:
                    raise LocalPartitionError(
                        "Atomic local quota update failed."
                    )

        completed_at = _utc_now()
        latency_ms = (
            completed_at - request_started_at
        ).total_seconds() * 1000

        connection.execute(
            """
            INSERT INTO local_consumption_transactions (
                transaction_ref,
                delegation_ref,
                enforcement_point,
                requested_bytes,
                authorized_bytes,
                outcome,
                request_started_at,
                authorization_completed_at,
                latency_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                transaction_ref,
                delegation_ref,
                enforcement_point,
                requested_bytes,
                authorized_bytes,
                outcome,
                _iso(request_started_at),
                _iso(completed_at),
                max(0.0, latency_ms),
            ),
        )

        final_row = connection.execute(
            """
            SELECT allocated_quota_bytes, consumed_quota_bytes, status
            FROM local_partitions
            WHERE delegation_ref = ?
            """,
            (delegation_ref,),
        ).fetchone()

        connection.commit()

        return {
            "transaction_ref": transaction_ref,
            "delegation_ref": delegation_ref,
            "enforcement_point": enforcement_point,
            "requested_bytes": requested_bytes,
            "authorized_bytes": authorized_bytes,
            "consumed_quota_bytes": final_row[
                "consumed_quota_bytes"
            ],
            "remaining_bytes": (
                final_row["allocated_quota_bytes"]
                - final_row["consumed_quota_bytes"]
            ),
            "status": final_row["status"],
            "outcome": outcome,
            "latency_ms": round(latency_ms, 3),
            "authorization_completed_at": _iso(completed_at),
        }

    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()


def get_local_partition(
    delegation_ref: str,
    enforcement_point: str,
) -> dict | None:
    """Read local partition state for reporting and synchronization."""

    connection = _connect(enforcement_point)

    try:
        _initialize_schema(connection)

        row = connection.execute(
            """
            SELECT *
            FROM local_partitions
            WHERE delegation_ref = ?
              AND enforcement_point = ?
            """,
            (delegation_ref, enforcement_point),
        ).fetchone()

        return dict(row) if row else None
    finally:
        connection.close()


def get_unsynced_transactions(
    enforcement_point: str,
) -> list[dict]:
    """Return a snapshot of transactions awaiting central synchronization."""

    connection = _connect(enforcement_point)

    try:
        _initialize_schema(connection)

        rows = connection.execute(
            """
            SELECT *
            FROM local_consumption_transactions
            WHERE enforcement_point = ? AND synced = 0
            ORDER BY request_started_at, transaction_ref
            """,
            (enforcement_point,),
        ).fetchall()

        return [dict(row) for row in rows]
    finally:
        connection.close()


def mark_transactions_synced(
    enforcement_point: str,
    transaction_refs: list[str],
) -> None:
    """Mark only the synchronized transaction IDs as uploaded."""

    if not transaction_refs:
        return

    connection = _connect(enforcement_point)

    try:
        _initialize_schema(connection)
        connection.execute("BEGIN IMMEDIATE")

        connection.executemany(
            """
            UPDATE local_consumption_transactions
            SET synced = 1
            WHERE transaction_ref = ?
            """,
            [(ref,) for ref in transaction_refs],
        )

        connection.commit()
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()


def set_local_partition_status(
    delegation_ref: str,
    enforcement_point: str,
    new_status: str,
) -> None:
    """Apply a control-plane status update to a local partition."""

    if new_status not in {"revoked", "expired"}:
        raise LocalPartitionError(
            "Only revoked or expired status updates are supported."
        )

    connection = _connect(enforcement_point)

    try:
        _initialize_schema(connection)
        connection.execute("BEGIN IMMEDIATE")

        cursor = connection.execute(
            """
            UPDATE local_partitions
            SET status = ?, updated_at = ?
            WHERE delegation_ref = ?
              AND enforcement_point = ?
              AND status IN ('pending', 'active')
            """,
            (
                new_status,
                _iso(_utc_now()),
                delegation_ref,
                enforcement_point,
            ),
        )

        connection.commit()

        return cursor.rowcount == 1

    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()