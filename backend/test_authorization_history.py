import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from main import app, list_transaction_history_endpoint


class HistoryCursor:
    def __init__(self, rows):
        self.rows = rows
        self.result = None
        self.query = ""

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=()):
        self.query = query
        if "MAX(id)" in query:
            self.result = (max((row[0] for row in self.rows), default=0),)
        elif "COUNT(*)" in query:
            (snapshot_id,) = params
            self.result = (sum(row[0] <= snapshot_id for row in self.rows),)
        else:
            snapshot_id, page_size, offset = params
            ordered_rows = sorted(
                (row for row in self.rows if row[0] <= snapshot_id),
                key=lambda row: (row[9], row[0]),
                reverse=True,
            )
            self.result = ordered_rows[offset:offset + page_size]

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result


class HistoryConnection:
    def __init__(self, rows):
        self.fake_cursor = HistoryCursor(rows)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.fake_cursor


class AuthorizationHistoryTests(unittest.TestCase):
    def test_valid_page_size_query_returns_history_rows(self):
        timestamp = datetime(2026, 11, 13, tzinfo=timezone.utc)
        rows = [
            (
                row_id,
                f"transaction-{row_id}",
                7,
                "delegation-reference",
                "B1",
                100,
                90,
                "approved",
                1.25,
                timestamp,
            )
            for row_id in range(1, 61)
        ]
        client = TestClient(app, client=("127.0.0.1", 50000))
        with patch("main.get_connection", side_effect=lambda: HistoryConnection(rows)):
            response = client.get("/transactions/history?page=1&page_size=25")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["total"], 60)
        self.assertEqual(payload["page_size"], 25)
        self.assertEqual(len(payload["items"]), 25)
        self.assertEqual(payload["items"][0]["id"], 60)

    def test_pages_use_stable_snapshot_order_and_retain_all_records(self):
        timestamp = datetime(2026, 11, 13, tzinfo=timezone.utc)
        all_rows = [
            (
                row_id,
                f"transaction-{row_id}",
                7,
                "delegation-reference",
                "B1",
                row_id * 100,
                row_id * 90,
                "approved",
                1.25,
                timestamp,
            )
            for row_id in range(1, 231)
        ]

        with patch("main.get_connection", side_effect=lambda: HistoryConnection(all_rows)):
            first = list_transaction_history_endpoint(
                page=1,
                page_size=100,
                snapshot_id=None,
            )
        self.assertEqual(first["total"], 230)
        self.assertEqual(first["snapshot_id"], 230)
        self.assertEqual([row["id"] for row in first["items"]], list(range(230, 130, -1)))

        inserted_later = (
            231,
            "transaction-231",
            7,
            "delegation-reference",
            "B1",
            23100,
            20790,
            "approved",
            1.25,
            timestamp,
        )
        all_rows.append(inserted_later)
        with patch("main.get_connection", side_effect=lambda: HistoryConnection(all_rows)):
            second = list_transaction_history_endpoint(
                page=2,
                page_size=100,
                snapshot_id=first["snapshot_id"],
            )
            third = list_transaction_history_endpoint(
                page=3,
                page_size=100,
                snapshot_id=first["snapshot_id"],
            )

        self.assertEqual(second["total"], 230)
        self.assertEqual([row["id"] for row in second["items"]], list(range(130, 30, -1)))
        self.assertEqual([row["id"] for row in third["items"]], list(range(30, 0, -1)))
        combined_ids = [
            row["id"]
            for result in (first, second, third)
            for row in result["items"]
        ]
        self.assertEqual(combined_ids, list(range(230, 0, -1)))
        self.assertEqual(len(combined_ids), len(set(combined_ids)))
        self.assertEqual(first["items"][0]["delegation_ref"], "delegation-reference")
        self.assertEqual(first["items"][0]["outcome"], "approved")
        self.assertEqual(first["items"][0]["latency_ms"], 1.25)
        self.assertEqual(first["items"][0]["created_at"], timestamp.isoformat())

        with patch("main.get_connection", side_effect=lambda: HistoryConnection(all_rows)):
            twenty_five = list_transaction_history_endpoint(
                page=2,
                page_size=25,
                snapshot_id=230,
            )
        self.assertEqual(len(twenty_five["items"]), 25)
        self.assertEqual([row["id"] for row in twenty_five["items"]], list(range(205, 180, -1)))

    def test_unsupported_page_size_is_rejected(self):
        client = TestClient(app, client=("127.0.0.1", 50000))
        response = client.get("/transactions/history?page_size=75")
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
