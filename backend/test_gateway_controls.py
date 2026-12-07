import asyncio
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

import gateway_process_manager as manager_module
from gateway_process_manager import (
    GatewayManagerError,
    GatewayProcessManager,
    detect_network_interfaces,
)
from internet_gateway import GatewaySession, write_status_snapshot
from main import (
    StartGatewayRequest,
    app,
    gateway_process_manager,
    start_gateway_endpoint,
)


class FakeCursor:
    def __init__(self, row):
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, *_args):
        return None

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, row):
        self.fake_cursor = FakeCursor(row)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.fake_cursor


class GatewayControlTests(unittest.TestCase):
    def test_gateway_admin_login_requires_token_and_local_origin(self):
        client = TestClient(app, client=("127.0.0.1", 50000))
        with patch.dict(os.environ, {"GATEWAY_ADMIN_TOKEN": "x" * 40}):
            valid = client.post(
                "/gateway/admin/login",
                json={"token": "x" * 40},
                headers={"Origin": "http://localhost:5173"},
            )
            self.assertEqual(valid.status_code, 200)
            self.assertIn("httponly", valid.headers["set-cookie"].lower())
            self.assertIn("samesite=strict", valid.headers["set-cookie"].lower())
            self.assertNotIn("x" * 40, valid.text)

            bad_token = client.post(
                "/gateway/admin/login",
                json={"token": "wrong"},
                headers={"Origin": "http://localhost:5173"},
            )
            self.assertEqual(bad_token.status_code, 401)

            remote_origin = client.post(
                "/gateway/admin/login",
                json={"token": "x" * 40},
                headers={"Origin": "https://example.invalid"},
            )
            self.assertEqual(remote_origin.status_code, 403)

        with patch.dict(os.environ, {"GATEWAY_ADMIN_TOKEN": "short"}):
            missing_configuration = client.post(
                "/gateway/admin/login",
                json={"token": "short"},
                headers={"Origin": "http://localhost:5173"},
            )
            self.assertEqual(missing_configuration.status_code, 503)

    def test_start_rejects_bad_addresses_without_database_or_process(self):
        manager = GatewayProcessManager()
        with tempfile.TemporaryDirectory() as temporary:
            local_runs_dir = Path(temporary) / "runs"
            with (
                patch.object(manager_module, "RUNS_DIR", local_runs_dir),
                patch.object(
                    manager_module,
                    "MANAGED_STATE_FILE",
                    local_runs_dir / "managed_gateway.json",
                ),
                patch("gateway_process_manager.get_connection") as get_connection,
            ):
                with self.assertRaisesRegex(GatewayManagerError, "host must be an IP"):
                    manager.start(
                        host="invalid;host",
                        port=8888,
                        enforcement_point="B1",
                        client_ip="192.0.2.10",
                        delegation_ref=str(uuid4()),
                    )
                with self.assertRaisesRegex(GatewayManagerError, "specific unicast"):
                    manager.start(
                        host="0.0.0.0",
                        port=8888,
                        enforcement_point="B1",
                        client_ip="0.0.0.0",
                        delegation_ref=str(uuid4()),
                    )
        get_connection.assert_not_called()

    def test_start_rejects_inactive_expired_and_exhausted_delegations(self):
        cases = [
            ("revoked", datetime.now(timezone.utc) + timedelta(hours=1), 100, "not active"),
            ("active", datetime.now(timezone.utc) - timedelta(seconds=1), 100, "expired"),
            ("active", datetime.now(timezone.utc) + timedelta(hours=1), 0, "no remaining quota"),
        ]
        for status, expires_at, remaining_bytes, expected_message in cases:
            with self.subTest(expected_message=expected_message):
                manager = GatewayProcessManager()
                with tempfile.TemporaryDirectory() as temporary:
                    local_runs_dir = Path(temporary) / "runs"
                    with (
                        patch.object(manager_module, "RUNS_DIR", local_runs_dir),
                        patch.object(
                            manager_module,
                            "MANAGED_STATE_FILE",
                            local_runs_dir / "managed_gateway.json",
                        ),
                        patch(
                            "gateway_process_manager.get_connection",
                            return_value=FakeConnection((status, expires_at, remaining_bytes)),
                        ),
                        patch("gateway_process_manager.subprocess.Popen") as popen,
                    ):
                        with self.assertRaisesRegex(GatewayManagerError, expected_message):
                            manager.start(
                                host="127.0.0.1",
                                port=8888,
                                enforcement_point="B1",
                                client_ip="192.0.2.10",
                                delegation_ref=str(uuid4()),
                            )
                popen.assert_not_called()

    def test_start_reports_an_unavailable_port_before_launch(self):
        manager = GatewayProcessManager()
        future_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
        with tempfile.TemporaryDirectory() as temporary:
            local_runs_dir = Path(temporary) / "runs"
            with (
                patch.object(manager_module, "RUNS_DIR", local_runs_dir),
                patch.object(
                    manager_module,
                    "MANAGED_STATE_FILE",
                    local_runs_dir / "managed_gateway.json",
                ),
                patch(
                    "gateway_process_manager.get_connection",
                    return_value=FakeConnection(("active", future_expiry, 100)),
                ),
                patch.object(manager_module.socket, "socket", side_effect=OSError("in use")),
                patch("gateway_process_manager.subprocess.Popen") as popen,
            ):
                with self.assertRaisesRegex(GatewayManagerError, "not available"):
                    manager.start(
                        host="127.0.0.1",
                        port=8888,
                        enforcement_point="B1",
                        client_ip="192.0.2.10",
                        delegation_ref=str(uuid4()),
                    )
        popen.assert_not_called()

    def test_start_initializes_run_dir_before_checking_gateway_readiness(self):
        manager = GatewayProcessManager()
        process = SimpleNamespace(pid=43210, poll=lambda: None)
        gateway_pid = 31692
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runs_dir = root / "runs"
            state_file = runs_dir / "managed_gateway.json"
            script = root / "internet_gateway.py"
            script.write_text("# isolated test placeholder", encoding="utf-8")
            available_socket = socket.socket()
            available_socket.bind(("127.0.0.1", 0))
            port = available_socket.getsockname()[1]
            available_socket.close()
            future_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_file),
                patch.object(manager_module, "GATEWAY_SCRIPT", script),
                patch(
                    "gateway_process_manager.get_connection",
                    return_value=FakeConnection(("active", future_expiry, 5_000_000)),
                ),
                patch(
                    "gateway_process_manager.subprocess.Popen",
                    side_effect=lambda command, **_kwargs: self._write_startup_status(
                        command, gateway_pid
                    ),
                ) as popen,
                patch.object(manager, "_process_creation_time", return_value=101),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_windows_gateway_child_pid", return_value=gateway_pid),
                patch.object(manager, "_windows_listener_is_owned", return_value=True),
            ):
                result = manager.start(
                    host="127.0.0.1",
                    port=port,
                    enforcement_point="B1",
                    client_ip="192.0.2.10",
                    delegation_ref=str(uuid4()),
                )

                self.assertTrue(result["running"])
                self.assertEqual(result["process_id"], gateway_pid)
                command = popen.call_args.args[0]
                self.assertIsInstance(command, list)
                self.assertEqual(command[0], manager_module.sys.executable)
                self.assertIn("--delegation-ref", command)
                status_path = Path(command[command.index("--status-file") + 1])
                self.assertEqual(status_path.parent.parent, runs_dir)
                self.assertTrue(status_path.is_file())
                results_path = Path(command[command.index("--results-file") + 1])
                self.assertEqual(results_path.parent.parent, runs_dir)
                self.assertEqual(results_path.name, "sessions.jsonl")
                self.assertFalse(popen.call_args.kwargs["shell"])
                self.assertEqual(len(list(runs_dir.iterdir())), 2)

                with self.assertRaisesRegex(GatewayManagerError, "already running"):
                    manager.start(
                        host="127.0.0.1",
                        port=port,
                        enforcement_point="B1",
                        client_ip="192.0.2.10",
                        delegation_ref=str(uuid4()),
                    )
                self.assertEqual(popen.call_count, 1)

    @staticmethod
    def _write_startup_status(command, process_id):
        status_path = Path(command[command.index("--status-file") + 1])
        run_id = command[command.index("--management-run-id") + 1]
        status_path.parent.mkdir(parents=True, exist_ok=True)
        status_path.write_text(
            json.dumps(
                {
                    "state": "running",
                    "process_id": process_id,
                    "run_id": run_id,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "active_sessions": [],
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(pid=process_id, poll=lambda: None)

    @staticmethod
    def _write_managed_state(runs_dir):
        run_id = str(uuid4())
        run_dir = runs_dir / run_id
        run_dir.mkdir(parents=True)
        state_path = runs_dir / "managed_gateway.json"
        state_path.write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "pid": 32516,
                    "process_creation_time": 101,
                    "host": "192.168.137.1",
                    "port": 8888,
                    "configuration": {"mechanism": "M1"},
                }
            ),
            encoding="utf-8",
        )
        return run_id, state_path

    def test_status_returns_stopped_for_missing_process_without_powershell(self):
        with tempfile.TemporaryDirectory() as temporary:
            runs_dir = Path(temporary)
            run_id, state_path = self._write_managed_state(runs_dir)
            metadata = json.loads(state_path.read_text(encoding="utf-8"))
            metadata.pop("process_creation_time")
            state_path.write_text(json.dumps(metadata), encoding="utf-8")
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_process_creation_time", return_value=None),
                patch.object(manager, "_powershell_json") as powershell,
            ):
                status = manager.status(include_details=False)

        self.assertEqual(status["state"], "stopped")
        self.assertFalse(status["running"])
        self.assertEqual(status["run_id"], run_id)
        powershell.assert_not_called()

    def test_status_does_not_claim_stopped_when_legacy_pid_is_alive_without_creation_time(self):
        with tempfile.TemporaryDirectory() as temporary:
            runs_dir = Path(temporary)
            _run_id, state_path = self._write_managed_state(runs_dir)
            metadata = json.loads(state_path.read_text(encoding="utf-8"))
            metadata.pop("process_creation_time")
            state_path.write_text(json.dumps(metadata), encoding="utf-8")
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_process_creation_time", return_value=202),
                patch.object(manager, "_powershell_json") as powershell,
            ):
                with self.assertRaisesRegex(
                    GatewayManagerError,
                    "no process creation time",
                ) as caught:
                    manager.status(include_details=False)

        self.assertEqual(caught.exception.status_code, 503)
        powershell.assert_not_called()

    def test_status_returns_stopped_for_pid_creation_time_mismatch_without_powershell(self):
        with tempfile.TemporaryDirectory() as temporary:
            runs_dir = Path(temporary)
            _run_id, state_path = self._write_managed_state(runs_dir)
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_process_creation_time", return_value=202),
                patch.object(manager, "_powershell_json") as powershell,
            ):
                status = manager.status(include_details=False)

        self.assertEqual(status["state"], "stopped")
        self.assertFalse(status["running"])
        powershell.assert_not_called()

    def test_slow_windows_status_query_is_bounded_and_timeout_is_cached(self):
        with tempfile.TemporaryDirectory() as temporary:
            runs_dir = Path(temporary)
            _run_id, state_path = self._write_managed_state(runs_dir)
            manager = GatewayProcessManager()
            running_heartbeat = {
                "state": "running",
                "process_id": 32516,
                "run_id": json.loads(state_path.read_text(encoding="utf-8"))["run_id"],
            }
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_process_creation_time", return_value=101),
                patch.object(manager, "_read_child_status", return_value=running_heartbeat),
                patch(
                    "gateway_process_manager.subprocess.run",
                    side_effect=subprocess.TimeoutExpired("powershell.exe", 5),
                ) as powershell,
            ):
                for _ in range(2):
                    with self.assertRaisesRegex(
                        GatewayManagerError,
                        "status is unavailable",
                    ) as caught:
                        manager.status(include_details=False)
                    self.assertEqual(caught.exception.status_code, 504)

        self.assertEqual(powershell.call_count, 1)

    def test_concurrent_status_polls_do_not_wait_indefinitely_for_manager_lock(self):
        manager = GatewayProcessManager()
        errors = []
        started = threading.Event()

        def poll_status():
            started.set()
            try:
                manager.status(include_details=False)
            except GatewayManagerError as exc:
                errors.append(exc)

        manager._lock.acquire()
        try:
            workers = [
                threading.Thread(target=poll_status)
                for _ in range(12)
            ]
            start = time.monotonic()
            for worker in workers:
                worker.start()
            self.assertTrue(started.wait(timeout=1))
            for worker in workers:
                worker.join(timeout=1)
            elapsed = time.monotonic() - start
        finally:
            manager._lock.release()

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(len(errors), len(workers))
        self.assertTrue(all(error.status_code == 503 for error in errors))
        self.assertLess(elapsed, 1)

    def test_gateway_status_lock_contention_does_not_block_health(self):
        client = TestClient(app, client=("127.0.0.1", 50000))
        token = "local-gateway-test-token-" + ("z" * 24)
        with patch.dict(
            os.environ,
            {
                "GATEWAY_ADMIN_TOKEN": token,
                "GATEWAY_ADMIN_COOKIE_SECURE": "false",
            },
        ):
            login = client.post(
                "/gateway/admin/login",
                json={"token": token},
                headers={"Origin": "http://localhost:5173"},
            )
            self.assertEqual(login.status_code, 200)

            gateway_process_manager._lock.acquire()
            try:
                status_response = client.get("/gateway/control/status")
                health_response = client.get("/health")
            finally:
                gateway_process_manager._lock.release()

        self.assertEqual(status_response.status_code, 503)
        self.assertIn("Retry shortly", status_response.json()["detail"])
        self.assertEqual(health_response.status_code, 200)
        self.assertEqual(health_response.json(), {"status": "healthy"})

    def test_legacy_metadata_without_run_dir_is_safely_normalized(self):
        run_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary:
            runs_dir = Path(temporary) / "runs"
            state_file = runs_dir / "managed_gateway.json"
            runs_dir.mkdir()
            state_file.write_text(
                json.dumps(
                    {
                        "run_id": run_id,
                        "pid": 43210,
                        "process_creation_time": 101,
                        "host": "127.0.0.1",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_file),
            ):
                metadata = manager._read_metadata()

            self.assertEqual(metadata["run_dir"], str((runs_dir / run_id).resolve()))
            self.assertFalse((runs_dir / run_id).exists())
            self.assertNotIn("run_dir", json.loads(state_file.read_text(encoding="utf-8")))

    def test_windows_child_pid_is_verified_against_parent_command_and_run_id(self):
        manager = GatewayProcessManager()
        run_id = str(uuid4())
        metadata = {"run_id": run_id, "pid": 32516}
        child_info = {
            "ProcessId": 31692,
            "ParentProcessId": 32516,
            "CommandLine": (
                f'"{manager_module.sys.executable}" "{manager_module.GATEWAY_SCRIPT}" '
                f"--management-run-id {run_id}"
            ),
        }

        with patch.object(
            manager_module.GatewayProcessManager,
            "_windows_process_children",
            return_value=[child_info],
        ), patch.object(
            manager_module.GatewayProcessManager,
            "_windows_process_info",
            return_value=None,
        ):
            self.assertEqual(manager._windows_gateway_child_pid(metadata), 31692)
            self.assertIsNone(
                manager._windows_gateway_child_pid(
                    metadata,
                    {"process_id": 99999},
                )
            )

        wrong_parent = dict(child_info, ParentProcessId=123)
        with patch.object(
            manager_module.GatewayProcessManager,
            "_windows_process_children",
            return_value=[wrong_parent],
        ), patch.object(
            manager_module.GatewayProcessManager,
            "_windows_process_info",
            return_value=None,
        ):
            self.assertIsNone(manager._windows_gateway_child_pid(metadata))

    def test_windows_readiness_requires_child_listener_owner_and_fresh_heartbeat(self):
        manager = GatewayProcessManager()
        metadata = {
            "run_id": str(uuid4()),
            "pid": 32516,
            "host": "192.168.137.1",
            "port": 8888,
        }
        child_status = {
            "run_id": metadata["run_id"],
            "process_id": 31692,
            "state": "running",
        }
        with (
            patch.object(manager, "_is_windows", return_value=True),
            patch.object(manager, "_read_child_status", return_value=child_status),
            patch.object(manager, "_verified_gateway_process_pid", return_value=31692) as process,
            patch.object(manager, "_gateway_listener_is_owned", return_value=True) as listener,
        ):
            operational, observed = manager._is_operational(metadata)

        self.assertTrue(operational)
        self.assertIs(observed, child_status)
        process.assert_called_once_with(metadata, child_status)
        listener.assert_called_once_with(metadata, 31692)

        with (
            patch.object(manager, "_is_windows", return_value=True),
            patch.object(manager, "_read_child_status", return_value=None),
            patch.object(manager, "_verified_gateway_process_pid") as process,
        ):
            operational, observed = manager._is_operational(metadata)

        self.assertFalse(operational)
        self.assertIsNone(observed)
        process.assert_not_called()

    def test_child_heartbeat_accepts_child_pid_and_rejects_stale_timestamp(self):
        run_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary:
            runs_dir = Path(temporary)
            run_dir = runs_dir / run_id
            run_dir.mkdir()
            status_path = run_dir / "status.json"
            metadata = {
                "run_id": run_id,
                "pid": 32516,
                "run_dir": str(run_dir.resolve()),
            }
            status = {
                "state": "running",
                "process_id": 31692,
                "run_id": run_id,
                "updated_at": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(),
            }
            status_path.write_text(json.dumps(status), encoding="utf-8")
            manager = GatewayProcessManager()
            with patch.object(manager_module, "RUNS_DIR", runs_dir):
                self.assertIsNone(manager._read_child_status(metadata))

                status["updated_at"] = datetime.now(timezone.utc).isoformat()
                status_path.write_text(json.dumps(status), encoding="utf-8")
                fresh = manager._read_child_status(metadata)

        self.assertEqual(fresh["process_id"], 31692)

    def test_windows_listener_readiness_requires_expected_pid_and_port(self):
        manager = GatewayProcessManager()
        listener = {
            "LocalAddress": "192.168.137.1",
            "LocalPort": 8888,
            "OwningProcess": 31692,
        }
        with patch.object(
            GatewayProcessManager,
            "_powershell_json",
            return_value=listener,
        ):
            self.assertTrue(
                manager._windows_listener_is_owned(
                    "192.168.137.1",
                    8888,
                    31692,
                )
            )
            self.assertFalse(
                manager._windows_listener_is_owned(
                    "192.168.137.1",
                    8888,
                    32516,
                )
            )

    def test_windows_stop_uses_taskkill_only_after_launcher_and_child_verification(self):
        manager = GatewayProcessManager()
        metadata = {
            "pid": 32516,
            "run_id": str(uuid4()),
            "host": "192.168.137.1",
            "port": 8888,
        }
        with (
            patch.object(manager, "_is_windows", return_value=True),
            patch.object(manager, "_verified_windows_launcher", return_value=True),
            patch.object(manager, "_windows_gateway_child_pid", return_value=31692),
            patch.object(manager, "_windows_listener_owners", return_value=set()),
            patch(
                "gateway_process_manager.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stderr="", stdout=""),
            ) as run,
        ):
            manager._terminate_managed_process_tree(metadata)

        command = run.call_args.args[0]
        self.assertEqual(command[:4], ["taskkill.exe", "/PID", "32516", "/T"])
        self.assertEqual(command[4], "/F")
        self.assertFalse(run.call_args.kwargs["shell"])

        with (
            patch.object(manager, "_is_windows", return_value=True),
            patch.object(manager, "_verified_windows_launcher", return_value=False),
            patch("gateway_process_manager.subprocess.run") as unsafe_run,
        ):
            with self.assertRaisesRegex(GatewayManagerError, "launcher identity"):
                manager._terminate_managed_process_tree(metadata)
        unsafe_run.assert_not_called()

    def test_windows_stop_refuses_to_signal_when_listener_belongs_to_another_pid(self):
        manager = GatewayProcessManager()
        metadata = {
            "pid": 32516,
            "run_id": str(uuid4()),
            "host": "192.168.137.1",
            "port": 8888,
        }
        with (
            patch.object(manager, "_is_windows", return_value=True),
            patch.object(manager, "_verified_windows_launcher", return_value=True),
            patch.object(manager, "_windows_gateway_child_pid", return_value=31692),
            patch.object(manager, "_windows_listener_owners", return_value={99999}),
            patch("gateway_process_manager.subprocess.run") as taskkill,
        ):
            with self.assertRaisesRegex(GatewayManagerError, "owned by another process"):
                manager._terminate_managed_process_tree(metadata)

        taskkill.assert_not_called()

    def test_incomplete_metadata_is_rejected_without_starting_an_unowned_process(self):
        with tempfile.TemporaryDirectory() as temporary:
            runs_dir = Path(temporary) / "runs"
            state_file = runs_dir / "managed_gateway.json"
            runs_dir.mkdir()
            state_file.write_text(json.dumps({"run_id": str(uuid4())}), encoding="utf-8")
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_file),
                patch("gateway_process_manager.subprocess.Popen") as popen,
            ):
                with self.assertRaises(GatewayManagerError) as error:
                    manager.start(
                        host="127.0.0.1",
                        port=8888,
                        enforcement_point="B1",
                        client_ip="192.0.2.10",
                        delegation_ref=str(uuid4()),
                    )

            self.assertEqual(error.exception.status_code, 409)
            self.assertIn("incomplete or inconsistent", str(error.exception))
            popen.assert_not_called()

    def test_start_endpoint_translates_manager_error_to_meaningful_http_error(self):
        request = StartGatewayRequest(
            host="127.0.0.1",
            port=8888,
            enforcement_point="B1",
            client_ip="192.0.2.10",
            delegation_ref=str(uuid4()),
        )
        with patch(
            "main.gateway_process_manager.start",
            side_effect=GatewayManagerError("Managed gateway state is incomplete.", 409),
        ):
            with self.assertRaises(HTTPException) as error:
                start_gateway_endpoint(request, _admin=None)

        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(error.exception.detail, "Managed gateway state is incomplete.")

    def test_start_endpoint_returns_confirmed_manager_status_on_success(self):
        request = StartGatewayRequest(
            host="127.0.0.1",
            port=8888,
            enforcement_point="B1",
            client_ip="192.0.2.10",
            delegation_ref=str(uuid4()),
        )
        status = {
            "running": True,
            "state": "running",
            "process_id": 43210,
        }
        with patch("main.gateway_process_manager.start", return_value=status):
            response = start_gateway_endpoint(request, _admin=None)

        self.assertIs(response, status)
        self.assertEqual(response["state"], "running")

    def test_start_reports_process_launch_failure(self):
        manager = GatewayProcessManager()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runs_dir = root / "runs"
            script = root / "internet_gateway.py"
            script.write_text("# isolated test placeholder", encoding="utf-8")
            available_socket = socket.socket()
            available_socket.bind(("127.0.0.1", 0))
            port = available_socket.getsockname()[1]
            available_socket.close()
            future_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", runs_dir / "managed.json"),
                patch.object(manager_module, "GATEWAY_SCRIPT", script),
                patch(
                    "gateway_process_manager.get_connection",
                    return_value=FakeConnection(("active", future_expiry, 100)),
                ),
                patch(
                    "gateway_process_manager.subprocess.Popen",
                    side_effect=OSError("permission denied"),
                ),
            ):
                with self.assertRaisesRegex(GatewayManagerError, "Could not launch"):
                    manager.start(
                        host="127.0.0.1",
                        port=port,
                        enforcement_point="B1",
                        client_ip="192.0.2.10",
                        delegation_ref=str(uuid4()),
                    )

            self.assertFalse((runs_dir / "managed.json").exists())

    def test_start_terminates_its_process_if_state_cannot_be_persisted(self):
        manager = GatewayProcessManager()
        process = SimpleNamespace(
            pid=43210,
            poll=lambda: None,
            terminate=Mock(),
            wait=Mock(return_value=0),
            kill=Mock(),
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runs_dir = root / "runs"
            script = root / "internet_gateway.py"
            script.write_text("# isolated test placeholder", encoding="utf-8")
            available_socket = socket.socket()
            available_socket.bind(("127.0.0.1", 0))
            port = available_socket.getsockname()[1]
            available_socket.close()
            future_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", runs_dir / "managed.json"),
                patch.object(manager_module, "GATEWAY_SCRIPT", script),
                patch(
                    "gateway_process_manager.get_connection",
                    return_value=FakeConnection(("active", future_expiry, 100)),
                ),
                patch("gateway_process_manager.subprocess.Popen", return_value=process),
                patch.object(manager, "_process_creation_time", return_value=101),
                patch(
                    "gateway_process_manager._write_json_atomic",
                    side_effect=OSError("disk unavailable"),
                ),
            ):
                with self.assertRaisesRegex(GatewayManagerError, "persist managed gateway state"):
                    manager.start(
                        host="127.0.0.1",
                        port=port,
                        enforcement_point="B1",
                        client_ip="192.0.2.10",
                        delegation_ref=str(uuid4()),
                    )

        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=3)
        process.kill.assert_not_called()
        self.assertIsNone(manager._process)

    def test_spawned_process_cleanup_escalates_after_timeout(self):
        process = SimpleNamespace(
            poll=lambda: None,
            terminate=Mock(),
            wait=Mock(
                side_effect=[
                    manager_module.subprocess.TimeoutExpired("gateway", 3),
                    0,
                ]
            ),
            kill=Mock(),
        )

        GatewayProcessManager._terminate_spawned_process(process)

        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)

    def test_stop_after_backend_restart_signals_only_the_managed_run(self):
        run_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / run_id
            run_dir.mkdir()
            state_path = Path(temporary) / "managed_gateway.json"
            metadata = {
                "run_id": run_id,
                "pid": 43210,
                "process_creation_time": 101,
                "host": "0.0.0.0",
                "port": 8888,
                "configuration": {"mechanism": "M1"},
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
            state_path.write_text(json.dumps(metadata), encoding="utf-8")

            manager = GatewayProcessManager()
            manager._process = None
            with (
                patch.object(manager_module, "RUNS_DIR", Path(temporary)),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_operational", return_value=(True, {"state": "running"})),
                patch.object(
                    manager,
                    "_owned_process_is_alive",
                    side_effect=[True, False, False],
                ),
                patch.object(manager, "_read_child_status", return_value={"state": "stopped"}),
                patch.object(manager, "_is_windows", return_value=False),
                patch.object(
                    manager,
                    "_verified_gateway_process_pid",
                    side_effect=[43210, None, None],
                ),
                patch.object(manager, "_gateway_process_has_exited", return_value=True),
                patch.object(manager, "_terminate_managed_process_tree"),
            ):
                result = manager.stop()

            self.assertEqual(result["state"], "stopped")
            self.assertEqual(
                json.loads((run_dir / "stop.json").read_text(encoding="utf-8")),
                {"run_id": run_id},
            )
            self.assertIsNone(manager._process)

    def test_windows_stop_waits_for_child_shutdown_and_kills_only_verified_tree(self):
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
                        "pid": 32516,
                        "process_creation_time": 101,
                        "host": "192.168.137.1",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_verified_windows_launcher", side_effect=[True, True, False]),
                patch.object(manager, "_read_child_status", side_effect=[None, {"state": "stopped"}]),
                patch.object(manager, "_verified_gateway_process_pid", side_effect=[31692, 31692, None]),
                patch.object(manager, "_windows_gateway_child_pid", return_value=31692),
                patch.object(manager, "_gateway_process_has_exited", return_value=True),
                patch.object(manager, "_terminate_managed_process_tree") as terminate_tree,
            ):
                response = manager.stop()

            self.assertEqual(response["state"], "stopped")
            terminate_tree.assert_called_once()
            self.assertEqual(
                json.loads((run_dir / "stop.json").read_text(encoding="utf-8")),
                {"run_id": run_id},
            )

    def test_windows_stop_confirms_exit_when_taskkill_times_out_after_processes_exit(self):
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
                        "pid": 32516,
                        "process_creation_time": 101,
                        "host": "192.168.137.1",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(
                    manager,
                    "_verified_windows_launcher",
                    side_effect=[True, True, True, False, False],
                ),
                patch.object(manager, "_read_child_status", return_value=None),
                patch.object(
                    manager,
                    "_verified_gateway_process_pid",
                    side_effect=[31692, 31692, None],
                ),
                patch.object(
                    manager,
                    "_windows_gateway_child_pid",
                    side_effect=[31692, None],
                ),
                patch.object(manager, "_windows_listener_owners", return_value=set()),
                patch.object(manager, "_gateway_process_has_exited", return_value=True),
                patch(
                    "gateway_process_manager.subprocess.run",
                    side_effect=subprocess.TimeoutExpired("taskkill.exe", 8),
                ) as taskkill,
            ):
                response = manager.stop()

            self.assertEqual(response["state"], "stopped")
            self.assertEqual(response["run_id"], run_id)
            self.assertEqual(taskkill.call_count, 1)
            self.assertEqual(
                json.loads((run_dir / "stop.json").read_text(encoding="utf-8")),
                {"run_id": run_id},
            )

    def test_windows_stop_already_exited_returns_stopped_without_signaling(self):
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
                        "pid": 32516,
                        "process_creation_time": 101,
                        "host": "192.168.137.1",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_verified_windows_launcher", return_value=False),
                patch.object(manager, "_read_child_status", return_value=None),
                patch.object(manager, "_verified_gateway_process_pid", return_value=None),
                patch("gateway_process_manager.subprocess.run") as taskkill,
            ):
                response = manager.stop()

            self.assertEqual(response["state"], "stopped")
            self.assertEqual(response["run_id"], run_id)
            self.assertFalse((run_dir / "stop.json").exists())
            taskkill.assert_not_called()

    def test_status_reconciles_fresh_stopping_heartbeat_after_process_exit(self):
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
                        "pid": 32516,
                        "process_creation_time": 101,
                        "host": "192.168.137.1",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            (run_dir / "status.json").write_text(
                json.dumps(
                    {
                        "state": "stopping",
                        "process_id": 31692,
                        "run_id": run_id,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_windows_gateway_child_pid", return_value=None),
                patch.object(manager, "_verified_windows_launcher", return_value=False),
            ):
                response = manager.status(include_details=False)

            self.assertFalse(response["running"])
            self.assertEqual(response["state"], "stopped")

    def test_stop_does_not_signal_pid_that_is_not_the_managed_process(self):
        run_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / run_id
            run_dir.mkdir()
            state_path = Path(temporary) / "managed_gateway.json"
            state_path.write_text(
                json.dumps(
                    {
                        "run_id": run_id,
                        "pid": 43210,
                        "process_creation_time": 100,
                        "host": "0.0.0.0",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", Path(temporary)),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_operational", return_value=(False, None)),
                patch.object(manager, "_owned_process_is_alive", return_value=False),
                patch.object(manager, "_is_windows", return_value=False),
                patch.object(manager, "_verified_gateway_process_pid", return_value=None),
            ):
                result = manager.stop()

            self.assertEqual(result["state"], "stopped")
            self.assertFalse((run_dir / "stop.json").exists())

    def test_live_process_without_fresh_heartbeat_cannot_be_duplicated(self):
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
                        "host": "0.0.0.0",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_operational", return_value=(False, None)),
                patch.object(manager, "_owned_process_is_alive", return_value=True),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_process_creation_time", return_value=101),
                patch.object(manager, "_windows_gateway_child_pid", return_value=None),
                patch.object(manager, "_verified_windows_launcher", return_value=True),
                patch("gateway_process_manager.get_connection") as get_connection,
                patch("gateway_process_manager.subprocess.Popen") as popen,
            ):
                status = manager.status()
                self.assertEqual(status["state"], "starting")
                self.assertEqual(status["process_id"], 43210)
                with self.assertRaisesRegex(GatewayManagerError, "still alive"):
                    manager.start(
                        host="127.0.0.1",
                        port=8889,
                        enforcement_point="B1",
                        client_ip="192.0.2.10",
                        delegation_ref=str(uuid4()),
                    )

            get_connection.assert_not_called()
            popen.assert_not_called()

    def test_windows_orphaned_managed_child_blocks_duplicate_start(self):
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
                        "host": "0.0.0.0",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_operational", return_value=(False, None)),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_windows_gateway_child_pid", return_value=31692),
                patch.object(manager, "_owned_process_is_alive", return_value=False),
                patch("gateway_process_manager.get_connection") as get_connection,
                patch("gateway_process_manager.subprocess.Popen") as popen,
            ):
                with self.assertRaisesRegex(GatewayManagerError, "child process still exists"):
                    manager.start(
                        host="127.0.0.1",
                        port=8889,
                        enforcement_point="B1",
                        client_ip="192.0.2.10",
                        delegation_ref=str(uuid4()),
                    )

            get_connection.assert_not_called()
            popen.assert_not_called()

    def test_stale_heartbeat_with_verified_windows_listener_is_unresponsive_not_running(self):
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
                        "pid": 32516,
                        "process_creation_time": 101,
                        "host": "192.168.137.1",
                        "port": 8888,
                        "configuration": {"mechanism": "M1"},
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            manager = GatewayProcessManager()
            with (
                patch.object(manager_module, "RUNS_DIR", runs_dir),
                patch.object(manager_module, "MANAGED_STATE_FILE", state_path),
                patch.object(manager, "_is_windows", return_value=True),
                patch.object(manager, "_process_creation_time", return_value=101),
                patch.object(manager, "_read_child_status", return_value=None),
                patch.object(manager, "_verified_gateway_process_pid", return_value=31692),
                patch.object(manager, "_verified_windows_launcher", return_value=True),
            ):
                status = manager.status(include_details=False)

        self.assertFalse(status["running"])
        self.assertEqual(status["state"], "unresponsive")
        self.assertEqual(status["process_id"], 31692)

    def test_session_snapshot_and_output_use_only_the_run_specific_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            args = SimpleNamespace(
                results_file=run_dir / "sessions.jsonl",
                status_file=run_dir / "status.json",
                stop_file=run_dir / "stop.json",
                management_run_id=str(uuid4()),
                host="0.0.0.0",
                port=8888,
                delegation_ref=str(uuid4()),
                enforcement_point="B1",
                allow_client=["192.0.2.10"],
            )
            session = GatewaySession(args, "192.0.2.10", "example.invalid:443")
            session.upload_forwarded = 100
            session.download_forwarded = 250
            session.upload_authorized = 120
            session.download_authorized = 300

            write_status_snapshot(args, "running")
            snapshot = json.loads(args.status_file.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["active_sessions"][0]["client_ip"], "192.0.2.10")
            self.assertEqual(snapshot["active_sessions"][0]["download_forwarded_bytes"], 250)

            asyncio.run(session.finish())
            session_record = json.loads(args.results_file.read_text(encoding="utf-8"))
            self.assertEqual(session_record["total_forwarded_bytes"], 350)
            self.assertTrue(session_record["closed_at"])
            self.assertEqual(len(list(run_dir.iterdir())), 2)

    def test_interface_detection_parses_dynamic_windows_results(self):
        output = json.dumps(
            [
                {"InterfaceAlias": "Mobile Hotspot", "IPAddress": "192.168.137.1"},
                {"InterfaceAlias": "Ethernet", "IPAddress": "169.254.1.5"},
                {"InterfaceAlias": "Loopback", "IPAddress": "127.0.0.1"},
            ]
        )
        completed = SimpleNamespace(returncode=0, stdout=output, stderr="")
        with patch.object(manager_module.os, "name", "nt"), patch(
            "gateway_process_manager.subprocess.run",
            return_value=completed,
        ) as run:
            interfaces = detect_network_interfaces()

        self.assertEqual(
            interfaces,
            [{"name": "Mobile Hotspot", "ip_address": "192.168.137.1"}],
        )
        self.assertFalse(run.call_args.kwargs["shell"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
