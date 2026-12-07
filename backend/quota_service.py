
from uuid import uuid4
import logging

from db import get_connection
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException, localcontext
from typing import Literal

log = logging.getLogger("quota_service")

BYTES_PER_GB = 1_000_000_000
BYTES_PER_MB = 1_000_000
MAX_BIGINT = 2**63 - 1
MAX_DURATION_MICROSECONDS = (
    (timedelta.max.days * 86_400 + timedelta.max.seconds) * 1_000_000
    + timedelta.max.microseconds
)
DurationUnit = Literal["minutes", "hours", "days"]


class QuotaError(Exception):
    """Raised when a quota operation cannot be completed."""


def quota_amount_to_bytes(
    amount: Decimal,
    bytes_per_unit: int,
    unit_name: str,
) -> int:
    """Convert a decimal quota to an exact number of bytes."""
    if not amount.is_finite() or amount <= 0:
        raise QuotaError(f"{unit_name} quota must be a positive number.")

    try:
        with localcontext() as context:
            context.prec = len(amount.as_tuple().digits) + len(str(bytes_per_unit)) + 2
            byte_amount = amount * bytes_per_unit
    except DecimalException as exc:
        raise QuotaError(f"{unit_name} quota is outside the supported range.") from exc

    if byte_amount > MAX_BIGINT:
        raise QuotaError("Quota exceeds the maximum supported byte value.")

    if byte_amount != byte_amount.to_integral_value():
        raise QuotaError(
            f"{unit_name} quota must resolve to a whole number of bytes."
        )

    quota_bytes = int(byte_amount)
    return quota_bytes


def duration_to_timedelta(
    duration: Decimal,
    unit: DurationUnit,
) -> timedelta:
    """Convert a positive duration to an exact, database-storable interval."""
    unit_microseconds = {
        "minutes": 60_000_000,
        "hours": 3_600_000_000,
        "days": 86_400_000_000,
    }

    if not duration.is_finite() or duration <= 0:
        raise QuotaError("Validity duration must be a positive number.")

    try:
        multiplier = unit_microseconds[unit]
    except KeyError as exc:
        raise QuotaError(
            "Validity unit must be minutes, hours, or days."
        ) from exc

    try:
        with localcontext() as context:
            context.prec = len(duration.as_tuple().digits) + len(str(multiplier)) + 2
            total_microseconds = duration * multiplier
    except DecimalException as exc:
        raise QuotaError("Validity duration is outside the supported range.") from exc

    if total_microseconds > MAX_DURATION_MICROSECONDS:
        raise QuotaError("Validity duration exceeds the supported date range.")

    if total_microseconds != total_microseconds.to_integral_value():
        raise QuotaError(
            "Validity duration must resolve to at least one whole microsecond."
        )

    try:
        return timedelta(microseconds=int(total_microseconds))
    except OverflowError as exc:
        raise QuotaError("Validity duration exceeds the supported date range.") from exc


def _expiry_after(start: datetime, interval: timedelta) -> datetime:
    try:
        return start + interval
    except OverflowError as exc:
        raise QuotaError("Validity duration exceeds the supported date range.") from exc


def create_quota_account(
    owner_id: str,
    total_quota_bytes: int,
    validity_duration: Decimal | None = None,
    validity_unit: DurationUnit = "hours",
) -> dict:
    """Create an account with an initial available quota."""

    if not owner_id.strip():
        raise QuotaError("Owner ID cannot be empty.")

    if total_quota_bytes <= 0:
        raise QuotaError("Initial quota must be greater than zero.")
    if total_quota_bytes > MAX_BIGINT:
        raise QuotaError("Initial quota exceeds the maximum supported byte value.")

    validity_interval = (
        duration_to_timedelta(validity_duration, validity_unit)
        if validity_duration is not None
        else None
    )

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT CURRENT_TIMESTAMP")
            now = cursor.fetchone()[0].astimezone(timezone.utc)
            expires_at = (
                _expiry_after(now, validity_interval)
                if validity_interval is not None
                else None
            )

            cursor.execute(
                """
                INSERT INTO quota_accounts (
                    owner_id,
                    total_quota_bytes,
                    available_quota_bytes,
                    expires_at
                )
                VALUES (%s, %s, %s, %s)
                RETURNING owner_id, total_quota_bytes,
                          available_quota_bytes, expires_at
                """,
                (
                    owner_id,
                    total_quota_bytes,
                    total_quota_bytes,
                    expires_at,
                ),
            )

            account = cursor.fetchone()

    return {
        "owner_id": account[0],
        "total_quota_bytes": account[1],
        "available_quota_bytes": account[2],
        "expires_at": account[3].isoformat() if account[3] else None,
    }


def get_quota_account(owner_id: str) -> dict | None:
    """Return an account's quota, or None if it does not exist."""

    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT owner_id, total_quota_bytes,
                       available_quota_bytes, expires_at
                FROM quota_accounts
                WHERE owner_id = %s
                """,
                (owner_id,),
            )
            account = cursor.fetchone()

    if account is None:
        return None

    return {
        "owner_id": account[0],
        "total_quota_bytes": account[1],
        "available_quota_bytes": account[2],
        "expires_at": account[3].isoformat() if account[3] else None,
    }


def create_delegation(
    delegator_id: str,
    delegatee_id: str,
    quota_bytes: int,
    duration_hours: int | None = 24,
    validity_duration: Decimal | None = None,
    validity_unit: DurationUnit = "hours",
) -> dict:
    """Reserve quota and create a time-limited delegation."""

    if not delegator_id.strip() or not delegatee_id.strip():
        raise QuotaError("Both user IDs are required.")

    if delegator_id == delegatee_id:
        raise QuotaError("A user cannot delegate quota to themselves.")

    if quota_bytes <= 0:
        raise QuotaError("Delegated quota must be greater than zero.")
    if quota_bytes > MAX_BIGINT:
        raise QuotaError("Delegated quota exceeds the maximum supported byte value.")

    if validity_duration is None:
        if duration_hours is None or duration_hours <= 0:
            raise QuotaError("Delegation duration must be positive.")
        validity_duration = Decimal(duration_hours)

    validity_interval = duration_to_timedelta(
        validity_duration,
        validity_unit,
    )

    delegation_ref = uuid4()

    with get_connection() as connection:
        with connection.cursor() as cursor:
            # Lock the delegator's account so concurrent delegations
            # cannot reserve the same available quota.
            cursor.execute(
                """
                SELECT available_quota_bytes, expires_at, CURRENT_TIMESTAMP
                FROM quota_accounts
                WHERE owner_id = %s
                FOR UPDATE
                """,
                (delegator_id,),
            )

            account = cursor.fetchone()

            if account is None:
                raise QuotaError(
                    f"Quota account not found for {delegator_id}."
                )

            available_bytes, account_expires_at, database_now = account
            database_now = database_now.astimezone(timezone.utc)

            if account_expires_at is not None:
                account_expires_at = account_expires_at.astimezone(timezone.utc)
                if account_expires_at <= database_now:
                    raise QuotaError("Quota account has expired.")

            if available_bytes < quota_bytes:
                raise QuotaError(
                    "Insufficient available quota for this delegation."
                )

            expires_at = _expiry_after(database_now, validity_interval)
            if account_expires_at is not None:
                expires_at = min(expires_at, account_expires_at)

            # Reserve quota from User A.
            cursor.execute(
                """
                UPDATE quota_accounts
                SET available_quota_bytes =
                        available_quota_bytes - %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE owner_id = %s
                """,
                (quota_bytes, delegator_id),
            )

            # Keep each delegation within its parent account's validity.
            cursor.execute(
                """
                INSERT INTO delegations (
                    delegation_ref,
                    delegator_id,
                    delegatee_id,
                    allocated_quota_bytes,
                    expires_at
                )
                VALUES (
                    %s,
                    %s,
                    %s,
                    %s,
                    %s
                )
                RETURNING id, delegation_ref, created_at, expires_at
                """,
                (
                    str(delegation_ref),
                    delegator_id,
                    delegatee_id,
                    quota_bytes,
                    expires_at,
                ),
            )

            delegation = cursor.fetchone()

    # The connection context commits both changes together.
    return {
        "id": delegation[0],
        "delegation_ref": str(delegation[1]),
        "delegator_id": delegator_id,
        "delegatee_id": delegatee_id,
        "allocated_quota_bytes": quota_bytes,
        "created_at": delegation[2].isoformat(),
        "expires_at": delegation[3].isoformat(),
        "status": "active",
    }

def authorize_consumption(
    delegation_ref: str,
    requested_bytes: int,
    enforcement_point: str = "B1",
    session_id: str | None = None,
    auth_phase: str = "payload",
) -> dict:
    """Authorize consumption against a centrally managed delegation."""

    if requested_bytes <= 0:
        raise QuotaError("Requested bytes must be greater than zero.")

    if not enforcement_point.strip():
        raise QuotaError("Enforcement point cannot be empty.")

    transaction_ref = uuid4()
    request_started_at = datetime.now(timezone.utc)

    with get_connection() as connection:
        with connection.cursor() as cursor:
            # Lock the delegation so simultaneous requests cannot
            # spend the same remaining quota.
            cursor.execute(
                """
                SELECT
                    id,
                    allocated_quota_bytes,
                    consumed_quota_bytes,
                    status,
                    expires_at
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
                allocated_bytes,
                consumed_bytes,
                status,
                expires_at,
            ) = delegation

            now = datetime.now(timezone.utc)

            if status != "active":
                log.warning(
                    "DELEGATION REJECTED: not active delegation_ref=%s status=%s",
                    delegation_ref, status,
                )
                raise QuotaError(
                    f"Delegation is not active: {status}."
                )

            if expires_at <= now:
                log.warning(
                    "DELEGATION EXPIRED: delegation_ref=%s expired_at=%s",
                    delegation_ref, expires_at,
                )
                cursor.execute(
                    """
                    UPDATE delegations
                    SET status = 'expired'
                    WHERE id = %s
                    """,
                    (delegation_id,),
                )
                authorization_completed_at = datetime.now(timezone.utc)

                latency_ms = (
                    authorization_completed_at - request_started_at
                ).total_seconds() * 1000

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
                        latency_ms,
                        session_id,
                        auth_phase
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        str(transaction_ref),
                        delegation_id,
                        enforcement_point,
                        requested_bytes,
                        0,
                        "rejected",
                        request_started_at,
                        authorization_completed_at,
                        latency_ms,
                        session_id,
                        auth_phase,
                    ),
                )

                cursor.execute(
                    """
                    INSERT INTO audit_events (
                        delegation_id,
                        event_type,
                        details,
                        occurred_at
                    )
                    VALUES (
                        %s,
                        'delegation_expired',
                        %s,
                        CURRENT_TIMESTAMP
                    )
                    """,
                    (
                        delegation_id,
                        '{"reason": "authorization_request_after_expiry"}',
                    ),
                )

                # Return normally so the transaction can commit
                # the status change and audit event.
                return {
                    "transaction_ref": str(transaction_ref),
                    "delegation_ref": delegation_ref,
                    "enforcement_point": enforcement_point,
                    "requested_bytes": requested_bytes,
                    "authorized_bytes": 0,
                    "remaining_bytes": max(
                        0, allocated_bytes - consumed_bytes
                    ),
                    "outcome": "rejected",
                    "latency_ms": round(latency_ms, 3),
                }
            remaining_bytes = allocated_bytes - consumed_bytes

            authorized_bytes = min(
                requested_bytes,
                remaining_bytes,
            )

            if authorized_bytes == 0:
                outcome = "rejected"
                log.warning(
                    "QUOTA EXHAUSTED: delegation_ref=%s requested=%d "
                    "allocated=%d consumed=%d remaining=0",
                    delegation_ref, requested_bytes,
                    allocated_bytes, consumed_bytes,
                )
            elif authorized_bytes < requested_bytes:
                outcome = "partially_approved"
                log.info(
                    "PARTIAL APPROVAL: delegation_ref=%s requested=%d "
                    "authorized=%d remaining=%d",
                    delegation_ref, requested_bytes,
                    authorized_bytes, remaining_bytes - authorized_bytes,
                )
            else:
                outcome = "approved"

            # Update the authoritative consumption balance.
            if authorized_bytes > 0:
                cursor.execute(
                    """
                    UPDATE delegations
                    SET consumed_quota_bytes =
                        consumed_quota_bytes + %s
                    WHERE id = %s
                    """,
                    (authorized_bytes, delegation_id),
                )

            authorization_completed_at = datetime.now(timezone.utc)

            latency_ms = (
                authorization_completed_at - request_started_at
            ).total_seconds() * 1000

            # Store every successfully processed request, including
            # requests rejected because no quota remains.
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
                    latency_ms,
                    session_id,
                    auth_phase
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(transaction_ref),
                    delegation_id,
                    enforcement_point,
                    requested_bytes,
                    authorized_bytes,
                    outcome,
                    request_started_at,
                    authorization_completed_at,
                    latency_ms,
                    session_id,
                    auth_phase,
                ),
            )

            return {
                "transaction_ref": str(transaction_ref),
                "delegation_ref": delegation_ref,
                "enforcement_point": enforcement_point,
                "requested_bytes": requested_bytes,
                "authorized_bytes": authorized_bytes,
                "remaining_bytes": remaining_bytes - authorized_bytes,
                "outcome": outcome,
                "latency_ms": round(latency_ms, 3),
                "session_id": session_id,
                "auth_phase": auth_phase,
            }