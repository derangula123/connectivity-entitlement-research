import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

import gateway_process_manager as manager_module
from gateway_admin_sessions import gateway_admin_sessions
from gateway_process_manager import GatewayManagerError, GatewayProcessManager
from main import app, gateway_process_manager


ADMIN_TOKEN = "test-administrator-token-" + ("x" * 32)
LOCAL_ORIGIN = "http://localhost:5173"


class GatewayAdminSessionTests(unittest.TestCase):
    def setUp(self):
        with gateway_admin_sessions._lock:
            gateway_admin_sessions._sessions.clear()

    def _login(self, client, token=ADMIN_TOKEN):
        return client.post(
            "/gateway/admin/login",
            json={"token": token},
            headers={"Origin": LOCAL_ORIGIN},
        )

    def test_login_refresh_and_logout_preserve_cookie_auth_without_stopping_gateway(self):
        client = TestClient(app, client=("127.0.0.1", 50000))
        with patch.dict(
            os.environ,
            {
                "GATEWAY_ADMIN_TOKEN": ADMIN_TOKEN,
                "GATEWAY_ADMIN_SESSION_TTL_SECONDS": "3600",
                "GATEWAY_ADMIN_COOKIE_SECURE": "false",
            },
        ):
            login = self._login(client)
            self.assertEqual(login.status_code, 200)
            cookie = login.headers["set-cookie"].lower()
            self.assertIn("httponly", cookie)
            self.assertIn("samesite=strict", cookie)
            self.assertIn("path=/", cookie)
            self.assertNotIn(ADMIN_TOKEN, login.text)
            session_id = client.cookies.get("gateway_admin_session")
            self.assertTrue(session_id)
            self.assertNotEqual(session_id, ADMIN_TOKEN)

            refreshed_session = client.get("/gateway/admin/session")
            self.assertEqual(refreshed_session.status_code, 200)
            csrf_token = login.json()["csrf_token"]
            self.assertEqual(refreshed_session.json()["csrf_token"], csrf_token)

            status_payload = {
                "running": True,
                "state": "running",
                "process_id": 321,
                "active_sessions": [],
                "recent_sessions": [],
                "recent_logs": [],
            }
            with patch.object(
                gateway_process_manager,
                "status",
                return_value=status_payload,
            ):
                recovered_status = client.get("/gateway/control/status")
            self.assertEqual(recovered_status.status_code, 200)
            self.assertEqual(recovered_status.json()["state"], "running")

            with patch.object(gateway_process_manager, "stop") as stop_gateway:
                logout = client.post(
                    "/gateway/admin/logout",
                    headers={
                        "Origin": LOCAL_ORIGIN,
                        "X-Gateway-CSRF": csrf_token,
                    },
                    json={},
                )
                self.assertEqual(logout.status_code, 200)
                self.assertFalse(logout.json()["authenticated"])
                self.assertIn("max-age=0", logout.headers["set-cookie"].lower())
                stop_gateway.assert_not_called()

            self.assertEqual(
                client.get("/gateway/admin/session").status_code,
                401,
            )
            self.assertEqual(
                client.get("/gateway/control/status").status_code,
                401,
            )

    def test_invalid_login_unauthorized_management_and_csrf_are_rejected(self):
        client = TestClient(app, client=("127.0.0.1", 50000))
        with patch.dict(os.environ, {"GATEWAY_ADMIN_TOKEN": ADMIN_TOKEN}):
            unauthorized = client.get("/gateway/control/status")
            self.assertEqual(unauthorized.status_code, 401)
            self.assertEqual(client.get("/gateway/status").status_code, 401)

            invalid_login = self._login(client, "wrong-token")
            self.assertEqual(invalid_login.status_code, 401)
            self.assertNotIn(ADMIN_TOKEN, invalid_login.text)

            login = self._login(client)
            self.assertEqual(login.status_code, 200)

            with patch.object(gateway_process_manager, "stop") as stop_gateway:
                missing_csrf = client.post(
                    "/gateway/stop",
                    headers={"Origin": LOCAL_ORIGIN},
                    json={},
                )
                self.assertEqual(missing_csrf.status_code, 403)
                stop_gateway.assert_not_called()

                bad_origin = client.post(
                    "/gateway/stop",
                    headers={
                        "Origin": "https://example.invalid",
                        "X-Gateway-CSRF": login.json()["csrf_token"],
                    },
                    json={},
                )
                self.assertEqual(bad_origin.status_code, 403)
                stop_gateway.assert_not_called()

    def test_remote_client_and_remote_origin_cannot_login(self):
        remote_client = TestClient(app, client=("192.0.2.10", 50000))
        with patch.dict(os.environ, {"GATEWAY_ADMIN_TOKEN": ADMIN_TOKEN}):
            response = self._login(remote_client)
            self.assertEqual(response.status_code, 403)

            local_client = TestClient(app, client=("127.0.0.1", 50000))
            response = local_client.post(
                "/gateway/admin/login",
                json={"token": ADMIN_TOKEN},
                headers={"Origin": "https://example.invalid"},
            )
            self.assertEqual(response.status_code, 403)

    def test_expired_session_is_rejected_by_backend(self):
        client = TestClient(app, client=("127.0.0.1", 50000))
        with patch.dict(
            os.environ,
            {
                "GATEWAY_ADMIN_TOKEN": ADMIN_TOKEN,
                "GATEWAY_ADMIN_SESSION_TTL_SECONDS": "1",
                "GATEWAY_ADMIN_COOKIE_SECURE": "false",
            },
        ):
            self.assertEqual(self._login(client).status_code, 200)
            session_id = client.cookies.get("gateway_admin_session")
            self.assertEqual(client.get("/gateway/admin/session").status_code, 200)
            time.sleep(1.05)
            self.assertIsNone(gateway_admin_sessions.get(session_id))
            self.assertEqual(client.get("/gateway/admin/session").status_code, 401)
            self.assertEqual(client.get("/gateway/control/status").status_code, 401)

    def test_backend_restart_invalidates_session_but_does_not_change_gateway(self):
        client = TestClient(app, client=("127.0.0.1", 50000))
        with patch.dict(
            os.environ,
            {
                "GATEWAY_ADMIN_TOKEN": ADMIN_TOKEN,
                "GATEWAY_ADMIN_COOKIE_SECURE": "false",
            },
        ):
            self.assertEqual(self._login(client).status_code, 200)
            previous_cookie = client.cookies.get("gateway_admin_session")
            self.assertEqual(client.get("/gateway/admin/session").status_code, 200)

            with gateway_admin_sessions._lock:
                gateway_admin_sessions._sessions.clear()

            self.assertEqual(client.cookies.get("gateway_admin_session"), previous_cookie)
            self.assertEqual(client.get("/gateway/admin/session").status_code, 401)
            with (
                patch.object(gateway_process_manager, "start") as start_gateway,
                patch.object(gateway_process_manager, "stop") as stop_gateway,
            ):
                self.assertEqual(client.get("/gateway/control/status").status_code, 401)
                start_gateway.assert_not_called()
                stop_gateway.assert_not_called()

    def test_status_errors_are_reported_with_diagnostic_not_as_stopped(self):
        client = TestClient(app, client=("127.0.0.1", 50000))
        with patch.dict(
            os.environ,
            {
                "GATEWAY_ADMIN_TOKEN": ADMIN_TOKEN,
                "GATEWAY_ADMIN_COOKIE_SECURE": "false",
            },
        ):
            login = self._login(client)
            self.assertEqual(login.status_code, 200)
            with patch.object(
                gateway_process_manager,
                "status",
                side_effect=GatewayManagerError("signal timed out", 504),
            ):
                response = client.get("/gateway/control/status")

        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json()["detail"], "signal timed out")
        self.assertNotIn("stopped", response.json()["detail"].lower())


class GatewayTelemetryRecoveryTests(unittest.TestCase):
    def test_windows_process_query_timeout_remains_actionable(self):
        with patch(
            "gateway_process_manager.subprocess.run",
            side_effect=manager_module.subprocess.TimeoutExpired("powershell.exe", 5),
        ):
            with self.assertRaises(GatewayManagerError) as error:
                GatewayProcessManager._powershell_json("Get-CimInstance")

        self.assertEqual(error.exception.status_code, 504)
        self.assertIn("Timed out", str(error.exception))
        self.assertIn("status is unavailable", str(error.exception))

    def test_run_telemetry_recovers_completed_active_and_cumulative_bytes(self):
        run_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary:
            runs_dir = Path(temporary)
            run_dir = runs_dir / run_id
            run_dir.mkdir()
            state_path = runs_dir / "managed_gateway.json"
            state_path.write_text(
                json.dumps(
                    {
                        "run_id": run_id,
                        "pid": 43210,
                        "process_creation_time": 101,
                        "host": "127.0.0.1",
                        "port": 8888,
                        "configuration": {
                            "host": "127.0.0.1",
                            "port": 8888,
                            "delegation_ref": str(uuid4()),
                            "enforcement_point": "B1",
                            "client_ip": "192.0.2.10",
                            "mechanism": "M1",
                        },
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            completed = {
                "session_id": "completed-1",
                "client_ip": "192.0.2.10",
                "destination_host": "example.invalid",
                "closed_at": "2026-01-01T00:00:00+00:00",
                "upload_forwarded_bytes": 100,
                "download_forwarded_bytes": 200,
                "upload_authorized_bytes": 120,
                "download_authorized_bytes": 230,
                "authorization_calls": 2,
                "transaction_refs": ["tx-1", "tx-2"],
                "termination_reason": "connection_closed",
            }
            (run_dir / "sessions.jsonl").write_text(
                json.dumps(completed) + "\n",
                encoding="utf-8",
            )
            (run_dir / "gateway.log").write_text(
                "gateway started\nsession completed\n",
                encoding="utf-8",
            )
            fresh_active_session = {
                "session_id": "active-1",
                "client_ip": "192.0.2.11",
                "destination_host": "example.net",
                "started_at": "2026-01-01T00:01:00+00:00",
                "upload_forwarded_bytes": 10,
                "download_forwarded_bytes": 20,
                "upload_authorized_bytes": 15,
                "download_authorized_bytes": 25,
                "authorization_calls": 1,
                "termination_reason": "connection_closed",
            }
            active_sessions = [
                {**completed, "started_at": "2026-01-01T00:00:00+00:00"},
                fresh_active_session,
            ]
            manager = GatewayProcessManager()
            child_status = {
                "process_id": 43210,
                "run_id": run_id,
                "state": "running",
                "active_sessions": active_sessions,
            }
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_process_creation_time", return_value=101),
                patch.object(manager, "_is_operational", return_value=(True, child_status)),
            ):
                status = manager.status()

            self.assertEqual(status["state"], "running")
            self.assertEqual(status["active_sessions"], [fresh_active_session])
            self.assertEqual(status["completed_session_count"], 1)
            self.assertEqual(status["completed_traffic"]["forwarded_bytes"], 300)
            self.assertEqual(status["active_traffic"]["forwarded_bytes"], 30)
            self.assertEqual(status["cumulative_traffic"]["forwarded_bytes"], 330)
            self.assertEqual(status["cumulative_traffic"]["authorized_bytes"], 390)
            self.assertEqual(status["recent_sessions"][0]["transaction_refs"], ["tx-1", "tx-2"])
            self.assertEqual(status["recent_logs"], ["gateway started", "session completed"])

            restarted_manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(restarted_manager, "_is_operational", return_value=(False, None)),
                patch.object(restarted_manager, "_verified_gateway_process_pid", return_value=None),
                patch.object(restarted_manager, "_is_windows", return_value=False),
                patch.object(restarted_manager, "_owned_process_is_alive", return_value=False),
            ):
                restarted_status = restarted_manager.status()

            self.assertEqual(restarted_status["state"], "stopped")
            self.assertEqual(restarted_status["active_sessions"], [])
            self.assertEqual(restarted_status["completed_session_count"], 1)
            self.assertEqual(restarted_status["cumulative_traffic"]["forwarded_bytes"], 300)
            self.assertEqual(restarted_status["recent_logs"], ["gateway started", "session completed"])


if __name__ == "__main__":
    unittest.main()
