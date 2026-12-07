import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from main import (
    CreateAccountRequest,
    CreateDelegationRequest,
    create_account_endpoint,
    create_delegation_endpoint,
)
from quota_service import (
    QuotaError,
    create_delegation,
    create_quota_account,
    duration_to_timedelta,
)


class FakeCursor:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        self.executed.append((query, params))

    def fetchone(self):
        return next(self.rows)


class FakeConnection:
    def __init__(self, cursor):
        self.fake_cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.fake_cursor


class ConfigurableQuotaTests(unittest.TestCase):
    def test_account_service_stores_quota_bytes_and_expiry(self):
        now = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
        expected_expiry = now + timedelta(hours=2)
        cursor = FakeCursor(
            [
                (now,),
                ("custom-account", 500_000_000, 500_000_000, expected_expiry),
            ]
        )
        connection = FakeConnection(cursor)

        with patch("quota_service.get_connection", return_value=connection):
            account = create_quota_account(
                owner_id="custom-account",
                total_quota_bytes=500_000_000,
                validity_duration=Decimal("2"),
                validity_unit="hours",
            )

        self.assertEqual(account["total_quota_bytes"], 500_000_000)
        self.assertEqual(account["expires_at"], expected_expiry.isoformat())
        self.assertEqual(cursor.executed[1][1], (
            "custom-account",
            500_000_000,
            500_000_000,
            expected_expiry,
        ))

    def test_account_api_converts_custom_mb_exactly(self):
        cases = [
            ("500", "2", "hours", 500_000_000),
            ("2500", "1", "days", 2_500_000_000),
        ]

        for amount, duration, unit, expected_bytes in cases:
            with self.subTest(amount=amount, duration=duration, unit=unit):
                request = CreateAccountRequest(
                    owner_id="custom-account",
                    initial_quota_mb=Decimal(amount),
                    validity_duration=Decimal(duration),
                    validity_unit=unit,
                )
                with patch("main.create_quota_account", return_value={}) as create:
                    create_account_endpoint(request)

                create.assert_called_once_with(
                    owner_id="custom-account",
                    total_quota_bytes=expected_bytes,
                    validity_duration=Decimal(duration),
                    validity_unit=unit,
                )

    def test_delegation_api_converts_custom_mb_and_duration(self):
        cases = [
            ("750", "2", "hours", 750_000_000),
            ("1500", "12", "hours", 1_500_000_000),
            ("3000", "3", "days", 3_000_000_000),
        ]

        for amount, duration, unit, expected_bytes in cases:
            with self.subTest(amount=amount, duration=duration, unit=unit):
                request = CreateDelegationRequest(
                    delegator_id="parent",
                    delegatee_id="child",
                    quota_mb=Decimal(amount),
                    validity_duration=Decimal(duration),
                    validity_unit=unit,
                )
                with patch("main.create_delegation", return_value={}) as create:
                    create_delegation_endpoint(request)

                create.assert_called_once_with(
                    delegator_id="parent",
                    delegatee_id="child",
                    quota_bytes=expected_bytes,
                    duration_hours=None,
                    validity_duration=Decimal(duration),
                    validity_unit=unit,
                )

    def test_legacy_gb_and_hours_api_contract_remains_supported(self):
        request = CreateDelegationRequest(
            delegator_id="parent",
            delegatee_id="child",
            quota_gb=Decimal("1"),
            duration_hours=24,
        )

        with patch("main.create_delegation", return_value={}) as create:
            create_delegation_endpoint(request)

        create.assert_called_once_with(
            delegator_id="parent",
            delegatee_id="child",
            quota_bytes=1_000_000_000,
            duration_hours=24,
            validity_duration=None,
            validity_unit="hours",
        )

    def test_invalid_quota_and_duration_are_rejected(self):
        with self.assertRaises(ValidationError):
            CreateAccountRequest(
                owner_id="owner",
                initial_quota_mb=Decimal("0"),
                validity_duration=Decimal("2"),
                validity_unit="hours",
            )

        with self.assertRaises(ValidationError):
            CreateDelegationRequest(
                delegator_id="parent",
                delegatee_id="child",
                quota_mb=Decimal("100"),
                validity_duration=Decimal("-1"),
                validity_unit="days",
            )

        request = CreateAccountRequest(
            owner_id="owner",
            initial_quota_mb=Decimal("0.0000001"),
            validity_duration=Decimal("2"),
            validity_unit="hours",
        )
        with self.assertRaises(HTTPException) as raised:
            create_account_endpoint(request)
        self.assertEqual(raised.exception.status_code, 400)
        self.assertIn("whole number of bytes", raised.exception.detail)

    def test_duration_conversion_and_delegation_expiry_cap(self):
        self.assertEqual(
            duration_to_timedelta(Decimal("2"), "hours"),
            timedelta(hours=2),
        )
        self.assertEqual(
            duration_to_timedelta(Decimal("1"), "days"),
            timedelta(days=1),
        )
        with self.assertRaises(QuotaError):
            duration_to_timedelta(Decimal("0"), "minutes")

        now = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
        parent_expiry = now + timedelta(hours=6)
        delegation_ref = uuid4()
        cursor = FakeCursor(
            [
                (2_000_000_000, parent_expiry, now),
                (1, delegation_ref, now, parent_expiry),
            ]
        )
        connection = FakeConnection(cursor)

        with patch("quota_service.get_connection", return_value=connection):
            result = create_delegation(
                delegator_id="parent",
                delegatee_id="child",
                quota_bytes=750_000_000,
                duration_hours=None,
                validity_duration=Decimal("2"),
                validity_unit="days",
            )

        self.assertEqual(result["expires_at"], parent_expiry.isoformat())
        self.assertEqual(cursor.executed[2][1][-1], parent_expiry)

    def test_expired_parent_account_cannot_create_delegation(self):
        now = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
        cursor = FakeCursor([(2_000_000_000, now - timedelta(seconds=1), now)])
        connection = FakeConnection(cursor)

        with patch("quota_service.get_connection", return_value=connection):
            with self.assertRaisesRegex(QuotaError, "account has expired"):
                create_delegation(
                    delegator_id="parent",
                    delegatee_id="child",
                    quota_bytes=750_000_000,
                    duration_hours=None,
                    validity_duration=Decimal("2"),
                    validity_unit="hours",
                )

        self.assertEqual(len(cursor.executed), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
