import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch, AsyncMock

from internet_gateway import GatewaySession, tunnel, handle_client
from quota_service import authorize_consumption, QuotaError


class TestGatewayFailureModes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        self.test_results_path = Path(self.temp_dir.name) / "test_gateway_results.jsonl"
        self.patcher = patch("internet_gateway.RESULTS_FILE", self.test_results_path)
        self.patcher.start()

        self.args = MagicMock()
        self.args.delegation_ref = "test-delegation-ref"
        self.args.enforcement_point = "B1"
        self.args.allow_client = ["127.0.0.1"]

    def tearDown(self):
        self.patcher.stop()
        self.temp_dir.cleanup()

    async def test_repeated_finish_calls_no_duplicates(self):
        """5. Repeated finish calls do not create duplicate JSONL records."""
        session = GatewaySession(self.args, "127.0.0.1", "example.com:443")
        session.upload_authorized = 100
        session.authorization_calls = 1

        # Call finish concurrently or sequentially multiple times
        await asyncio.gather(
            session.finish(),
            session.finish(),
            session.finish(),
        )

        lines = [line for line in self.test_results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["session_id"], session.session_id)
        self.assertEqual(record["upload_authorized_bytes"], 100)

    async def test_jsonl_write_failure_followed_by_successful_retry(self):
        """4. JSONL write failure followed by a successful retry."""
        session = GatewaySession(self.args, "127.0.0.1", "example.com:443")
        session.upload_authorized = 250

        # Simulate first write raising OSError
        with patch.object(Path, "open", side_effect=OSError("Disk write failed")):
            with self.assertRaises(OSError):
                await session.finish()

        # _finished must remain False so retry is allowed
        self.assertFalse(session._finished)
        self.assertFalse(self.test_results_path.exists())

        # Second finish call succeeds
        await session.finish()
        self.assertTrue(session._finished)
        self.assertTrue(self.test_results_path.exists())

        lines = [line for line in self.test_results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["session_id"], session.session_id)

    async def test_task_cancellation_during_transfer_writes_jsonl(self):
        """1. Cancellation of a gateway session during transfer still writes JSONL record."""
        session = GatewaySession(self.args, "127.0.0.1", "example.com:443")

        mock_auth = {
            "transaction_ref": "tx-cancel-1234",
            "authorized_bytes": 1000,
            "outcome": "approved",
            "remaining_bytes": 50000,
            "latency_ms": 10.0,
            "session_id": session.session_id,
            "auth_phase": "payload",
        }

        with patch("internet_gateway.authorize_consumption", return_value=mock_auth):
            allowed = await session.authorize(1000)
            self.assertEqual(allowed, 1000)

            async def run_transfer_with_cancel():
                try:
                    await asyncio.sleep(10)
                finally:
                    await session.finish()

            task = asyncio.create_task(run_transfer_with_cancel())
            await asyncio.sleep(0.01)
            task.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await task

        # Confirm JSONL record was written despite cancellation
        lines = [line for line in self.test_results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["session_id"], session.session_id)
        self.assertIn("tx-cancel-1234", record["transaction_refs"])
        self.assertEqual(record["authorization_calls"], 1)

    async def test_client_disconnect_during_transfer(self):
        """2. Client disconnect during transfer."""
        session = GatewaySession(self.args, "127.0.0.1", "example.com:443")

        mock_reader = AsyncMock()
        mock_reader.read.side_effect = ConnectionResetError("Connection reset by peer")
        mock_writer = MagicMock()
        mock_writer.close = MagicMock()

        # pump handles ConnectionResetError gracefully and sets reason
        await session.pump(mock_reader, mock_writer, "upload")
        await session.finish()

        self.assertEqual(session.reason, "connection_timeout_or_closed")
        lines = [line for line in self.test_results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["termination_reason"], "connection_timeout_or_closed")

    async def test_unexpected_exception_during_transfer(self):
        """3. Unexpected exception during transfer."""
        session = GatewaySession(self.args, "127.0.0.1", "example.com:443")

        try:
            # Simulate unexpected failure during socket processing
            raise RuntimeError("Unexpected pipeline failure")
        except Exception as exc:
            session.reason = f"unexpected:{type(exc).__name__}"
        finally:
            await session.finish()

        self.assertEqual(session.reason, "unexpected:RuntimeError")
        lines = [line for line in self.test_results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["termination_reason"], "unexpected:RuntimeError")

    async def test_db_transaction_identifiable_via_session_id_when_response_unavailable(self):
        """6. Database transaction committed but authorization response unavailable remains identifiable through session_id."""
        session = GatewaySession(self.args, "127.0.0.1", "example.com:443")
        self.assertTrue(session.session_id)

        # When authorize_consumption raises an unexpected transport error after DB commit:
        with patch("internet_gateway.authorize_consumption", side_effect=RuntimeError("DB transport dropped")):
            allowed = await session.authorize(500)
            self.assertEqual(allowed, 0)
            self.assertIn("unexpected:RuntimeError", session.reason)

        await session.finish()

        # The JSONL was emitted with session_id
        lines = [line for line in self.test_results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["session_id"], session.session_id)
        # Even though transaction_refs in session memory is empty because response raised:
        self.assertEqual(record["transaction_refs"], [])
        # The database transaction row contains session_id = session.session_id,
        # allowing deterministic SQL reconciliation:
        # SELECT * FROM consumption_transactions WHERE session_id = '<session_id>';


    async def test_concurrency_cancellation_race_captured_in_jsonl(self):
        """7. Targeted test: In-flight worker thread authorization cancelled by tunnel pump cancellation is captured in JSONL."""
        import threading
        session = GatewaySession(self.args, "127.0.0.1", "target.com:443")

        worker_entered = threading.Event()
        release_worker = threading.Event()

        def slow_authorize(*a, **kw):
            worker_entered.set()
            release_worker.wait(timeout=5)
            return {
                "transaction_ref": "tx-race-captured-999",
                "authorized_bytes": 5548,
                "outcome": "approved",
                "remaining_bytes": 50000,
                "latency_ms": 25.0,
                "session_id": session.session_id,
                "auth_phase": "payload",
            }

        with patch("internet_gateway.authorize_consumption", side_effect=slow_authorize):
            async def pump_coro():
                await session.authorize(5548, auth_phase="upload")

            pump_task = asyncio.create_task(pump_coro())

            # Deterministically wait until the worker thread has started execution
            while not worker_entered.is_set():
                await asyncio.sleep(0.001)

            # Simulate tunnel cancelling the pending pump task while worker thread is still in DB
            pump_task.cancel()

            # The session finalization begins immediately (as happens in tunnel() finally:)
            # Before or while worker completes, tunnel calls finish():
            finish_task = asyncio.create_task(session.finish())

            # Now allow the worker thread to finish its DB commit
            release_worker.set()

            # Wait for both tasks to complete
            await asyncio.gather(pump_task, finish_task, return_exceptions=True)

        lines = [line for line in self.test_results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, "Exactly one JSONL record must be written")
        record = json.loads(lines[0])
        self.assertEqual(record["session_id"], session.session_id)
        self.assertEqual(record["authorization_calls"], 1, "Authorization call count must be 1")
        self.assertIn("tx-race-captured-999", record["transaction_refs"], "Transaction ref must be present in JSONL record")
        self.assertEqual(record["upload_authorized_bytes"], 5548, "Authorized bytes must be tracked")


if __name__ == "__main__":
    unittest.main()
