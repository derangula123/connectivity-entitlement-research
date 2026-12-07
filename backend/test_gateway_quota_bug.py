"""
Focused regression tests for the phone-proxy quota bug.

Root cause confirmed:
  Delegation 54b817c2-891d-4d6a-ba04-8903bf593c79 was created with only
  50 MB of quota (delegator='A', account total=100 MB, half already
  reserved). That quota was fully consumed by prior phone sessions.
  The gateway correctly rejected further traffic; the *problem* was:

  1. The termination_reason field in the JSONL log showed a generic
     "quota_exhausted_or_revoked" for HTTPS and
     "quota_insufficient_for_http_headers" for HTTP, masking whether
     the delegation was exhausted, expired, revoked, or had a DB error.

  2. For HTTPS (CONNECT), the gateway sent "200 Connection Established"
     *before* checking quota, so the phone opened a TLS handshake that
     immediately failed -- confusing the client.

  3. quota_service.authorize_consumption raised QuotaError for known
     business-logic rejections, but the gateway's authorize() method
     caught all exceptions with the same handler, hiding the error type.

These tests verify the fixed behavior without touching the database.
They import and exercise the real quota_service + gateway logic via
unit-level mocking of the database layer.
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure the backend directory is on sys.path
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_args(delegation_ref: str = "test-ref-0000", enforcement_point: str = "B1",
               allow_client=None):
    args = MagicMock()
    args.delegation_ref = delegation_ref
    args.enforcement_point = enforcement_point
    args.allow_client = allow_client or ["127.0.0.1"]
    return args


# ---------------------------------------------------------------------------
# Test: authorize_consumption raises QuotaError for exhausted quota
# ---------------------------------------------------------------------------

class TestQuotaServiceExhaustion(unittest.TestCase):
    """Verify authorize_consumption returns authorized_bytes=0 when quota is exhausted."""

    def test_exhausted_delegation_returns_zero(self):
        """
        When consumed_quota_bytes == allocated_quota_bytes, every call must
        return authorized_bytes=0 and outcome='rejected'.
        """
        from quota_service import authorize_consumption
        import datetime as dt

        future_dt = dt.datetime(2099, 1, 1, tzinfo=dt.timezone.utc)
        mock_row = (999, 100_000, 100_000, "active", future_dt)

        mock_cursor = MagicMock()
        mock_cursor.__enter__ = lambda s: s
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_cursor.fetchone.return_value = mock_row

        mock_conn = MagicMock()
        mock_conn.__enter__ = lambda s: s
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cursor

        with patch("quota_service.get_connection", return_value=mock_conn):
            result = authorize_consumption(
                delegation_ref="test-ref",
                requested_bytes=1024,
                enforcement_point="B1",
            )

        self.assertEqual(result["authorized_bytes"], 0,
                         "Exhausted delegation must authorize 0 bytes")
        self.assertEqual(result["outcome"], "rejected",
                         "Exhausted delegation outcome must be 'rejected'")
        self.assertEqual(result["remaining_bytes"], 0,
                         "remaining_bytes must be 0 when fully consumed")

    def test_active_delegation_authorizes_partial(self):
        """When only some quota remains, authorized_bytes == remaining_bytes."""
        from quota_service import authorize_consumption
        import datetime as dt

        future_dt = dt.datetime(2099, 1, 1, tzinfo=dt.timezone.utc)
        remaining = 500
        mock_row = (999, 1000, 500, "active", future_dt)

        mock_cursor = MagicMock()
        mock_cursor.__enter__ = lambda s: s
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_cursor.fetchone.return_value = mock_row

        mock_conn = MagicMock()
        mock_conn.__enter__ = lambda s: s
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cursor

        with patch("quota_service.get_connection", return_value=mock_conn):
            result = authorize_consumption(
                delegation_ref="test-ref",
                requested_bytes=1000,
                enforcement_point="B1",
            )

        self.assertEqual(result["authorized_bytes"], remaining,
                         f"Should authorize only the remaining {remaining} bytes")
        self.assertEqual(result["outcome"], "partially_approved")
        self.assertEqual(result["remaining_bytes"], 0)

    def test_not_found_delegation_raises_quota_error(self):
        """authorize_consumption must raise QuotaError when delegation row is missing."""
        from quota_service import authorize_consumption, QuotaError

        mock_cursor = MagicMock()
        mock_cursor.__enter__ = lambda s: s
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_cursor.fetchone.return_value = None  # row not found

        mock_conn = MagicMock()
        mock_conn.__enter__ = lambda s: s
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cursor

        with patch("quota_service.get_connection", return_value=mock_conn):
            with self.assertRaises(QuotaError) as ctx:
                authorize_consumption(
                    delegation_ref="nonexistent-ref",
                    requested_bytes=1024,
                    enforcement_point="B1",
                )

        self.assertIn("not found", str(ctx.exception).lower())

    def test_inactive_delegation_raises_quota_error(self):
        """QuotaError must be raised with 'not active' message for revoked delegations."""
        from quota_service import authorize_consumption, QuotaError
        import datetime as dt

        future_dt = dt.datetime(2099, 1, 1, tzinfo=dt.timezone.utc)
        mock_row = (999, 1_000_000, 0, "revoked", future_dt)

        mock_cursor = MagicMock()
        mock_cursor.__enter__ = lambda s: s
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_cursor.fetchone.return_value = mock_row

        mock_conn = MagicMock()
        mock_conn.__enter__ = lambda s: s
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cursor

        with patch("quota_service.get_connection", return_value=mock_conn):
            with self.assertRaises(QuotaError) as ctx:
                authorize_consumption(
                    delegation_ref="revoked-ref",
                    requested_bytes=1024,
                    enforcement_point="B1",
                )

        self.assertIn("not active", str(ctx.exception).lower())


# ---------------------------------------------------------------------------
# Test: GatewaySession.authorize() correctly classifies error types
# ---------------------------------------------------------------------------

class TestGatewayAuthorizeReasonCodes(unittest.TestCase):
    """
    Verify that GatewaySession.authorize() sets distinct self.reason codes
    for QuotaError subtypes vs unexpected exceptions.
    """

    def setUp(self):
        from internet_gateway import GatewaySession
        self.GatewaySession = GatewaySession

    def _run(self, coro):
        return asyncio.get_event_loop().run_until_complete(coro)

    def test_quota_error_delegation_not_found_sets_reason(self):
        from quota_service import QuotaError
        session = self.GatewaySession(_make_args(), "127.0.0.1", "example.com:443")

        with patch("internet_gateway.authorize_consumption",
                   side_effect=QuotaError("Delegation not found.")):
            result = self._run(session.authorize(1024))

        self.assertEqual(result, 0)
        self.assertIn("delegation_not_found", session.reason,
                      f"Expected 'delegation_not_found' in reason, got: {session.reason!r}")

    def test_quota_error_revoked_sets_reason(self):
        from quota_service import QuotaError
        session = self.GatewaySession(_make_args(), "127.0.0.1", "example.com:443")

        with patch("internet_gateway.authorize_consumption",
                   side_effect=QuotaError("Delegation is not active: revoked.")):
            result = self._run(session.authorize(1024))

        self.assertEqual(result, 0)
        self.assertIn("revoked", session.reason,
                      f"Expected 'revoked' in reason, got: {session.reason!r}")

    def test_unexpected_db_error_sets_unexpected_reason(self):
        """A raw Exception (e.g., psycopg OperationalError) must set 'unexpected' reason."""
        session = self.GatewaySession(_make_args(), "127.0.0.1", "example.com:443")

        with patch("internet_gateway.authorize_consumption",
                   side_effect=RuntimeError("connection refused")):
            result = self._run(session.authorize(1024))

        self.assertEqual(result, 0)
        self.assertIn("unexpected", session.reason,
                      f"Expected 'unexpected' in reason, got: {session.reason!r}")

    def test_exhausted_quota_returns_zero_no_exception(self):
        """When the DB returns authorized_bytes=0, authorize() returns 0 without raising."""
        session = self.GatewaySession(_make_args(), "127.0.0.1", "example.com:443")
        exhausted_response = {
            "authorized_bytes": 0,
            "remaining_bytes": 0,
            "outcome": "rejected",
            "latency_ms": 5.0,
        }

        with patch("internet_gateway.authorize_consumption",
                   return_value=exhausted_response):
            result = self._run(session.authorize(65536))

        self.assertEqual(result, 0)
        # reason must NOT be set to an error code -- it's a normal exhaustion
        self.assertNotIn("authorization_error", session.reason,
                         "Quota exhaustion must not set an authorization_error reason")

    def test_partial_authorization_returns_partial(self):
        """authorize() must return the partial amount, not the full request."""
        session = self.GatewaySession(_make_args(), "127.0.0.1", "example.com:443")
        partial_response = {
            "authorized_bytes": 100,
            "remaining_bytes": 0,
            "outcome": "partially_approved",
            "latency_ms": 3.0,
        }

        with patch("internet_gateway.authorize_consumption",
                   return_value=partial_response):
            result = self._run(session.authorize(65536))

        self.assertEqual(result, 100)


# ---------------------------------------------------------------------------
# Test: Live DB confirms known delegation state
# ---------------------------------------------------------------------------

class TestDelegationStartupDiagnostic(unittest.TestCase):
    """
    Confirm that the live database query for delegation 54b817c2...
    returns the state we measured: consumed == allocated (quota exhausted).
    Skipped if DB is unreachable.
    """

    DELEGATION_REF = "54b817c2-891d-4d6a-ba04-8903bf593c79"

    def _get_conn(self):
        try:
            from db import get_connection
            return get_connection
        except Exception as exc:
            self.skipTest(f"DB import failed: {exc}")

    def test_known_delegation_is_exhausted(self):
        """The delegation used during the phone test must show zero remaining quota."""
        get_connection = self._get_conn()

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            status,
                            allocated_quota_bytes,
                            consumed_quota_bytes,
                            allocated_quota_bytes - consumed_quota_bytes AS remaining
                        FROM delegations
                        WHERE delegation_ref = %s
                        """,
                        (self.DELEGATION_REF,),
                    )
                    row = cur.fetchone()
        except Exception as exc:
            self.skipTest(f"DB unreachable: {exc}")

        self.assertIsNotNone(row,
                             f"Delegation {self.DELEGATION_REF} must exist in DB")
        status, allocated, consumed, remaining = row
        self.assertEqual(status, "active")
        self.assertEqual(remaining, 0,
                         f"Confirms root cause: 50 MB quota fully consumed "
                         f"(allocated={allocated}, consumed={consumed})")

    def test_phone_test_owner_has_quota_available(self):
        """
        phone-test-owner has available quota; a fresh delegation from this
        owner will restore phone internet access.
        """
        get_connection = self._get_conn()

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT total_quota_bytes, available_quota_bytes
                        FROM quota_accounts
                        WHERE owner_id = 'phone-test-owner'
                        """,
                    )
                    row = cur.fetchone()
        except Exception as exc:
            self.skipTest(f"DB unreachable: {exc}")

        self.assertIsNotNone(row, "quota_accounts row for phone-test-owner must exist")
        total, available = row
        self.assertGreater(available, 0,
                           f"phone-test-owner has {available} bytes available")


if __name__ == "__main__":
    unittest.main(verbosity=2)
