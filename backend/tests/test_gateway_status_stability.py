"""
Tests for gateway_process_manager status stability and telemetry continuity.

These tests are intentionally written without any database or live process
dependencies so that they can be run via:

    python -m pytest backend/tests/test_gateway_status_stability.py -v

or via the venv pytest if installed.  They mock every external boundary
(ctypes, subprocess, filesystem) so they are fully self-contained.
"""

import copy
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch, PropertyMock
import unittest

# ---------------------------------------------------------------------------
# Bootstrap: make the backend package importable without a database.
# ---------------------------------------------------------------------------
_BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BACKEND_DIR))

# Stub out the db module so gateway_process_manager can be imported without
# a live PostgreSQL connection.
_db_stub = MagicMock()
sys.modules.setdefault("db", _db_stub)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_manager():
    """Return a fresh GatewayProcessManager with no internal state."""
    # Import lazily so the sys.modules stub is in place first.
    from gateway_process_manager import GatewayProcessManager
    return GatewayProcessManager()


def _write_metadata(tmp_dir: Path, pid: int, run_id: str, creation_time: int) -> Path:
    runs_dir = tmp_dir / "live_gateway_runs"
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    metadata = {
        "run_id": run_id,
        "pid": pid,
        "process_creation_time": creation_time,
        "host": "192.168.137.1",
        "port": 8888,
        "run_dir": str(run_dir),
        "configuration": {
            "host": "192.168.137.1",
            "port": 8888,
            "enforcement_point": "B1",
            "client_ip": "192.168.137.213",
            "delegation_ref": "3df6fc04-f8c5-4293-b386-3557fa841753",
            "mechanism": "M1",
        },
        "started_at": "2026-11-13T12:00:00+00:00",
    }
    state_file = runs_dir / "managed_gateway.json"
    state_file.write_text(json.dumps(metadata), encoding="utf-8")
    return runs_dir


def _write_heartbeat(run_dir: Path, run_id: str, child_pid: int, state: str = "running"):
    from datetime import datetime, timezone
    status = {
        "run_id": run_id,
        "process_id": child_pid,
        "state": state,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "active_sessions": [],
    }
    (run_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")


# ---------------------------------------------------------------------------
# Test: status() fallback when lock is contested
# ---------------------------------------------------------------------------

class TestStatusLockContention(unittest.TestCase):
    """
    When the manager lock is held by another thread, status() must return the
    last known good snapshot rather than "starting" or raising an error.
    """

    def test_busy_lock_returns_last_good_status(self):
        import gateway_process_manager as gpm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_id = "4c0bdc24-ae2c-4209-a002-c00dad18d96c"
            launcher_pid = 28288
            child_pid = 16368
            creation_time = 999_000_000

            runs_dir = _write_metadata(tmp_path, launcher_pid, run_id, creation_time)
            run_dir = runs_dir / run_id
            _write_heartbeat(run_dir, run_id, child_pid, state="running")

            manager = _make_manager()

            # Inject a "last good" running status.
            last_good = {
                "running": True,
                "state": "running",
                "run_id": run_id,
                "process_id": child_pid,
                "configuration": {},
                "started_at": "2026-11-13T12:00:00+00:00",
                "active_sessions": [],
                "active_traffic": {"uploaded_bytes": 1024, "downloaded_bytes": 2048,
                                   "authorized_bytes": 3072, "forwarded_bytes": 3072},
                "cumulative_traffic": {"uploaded_bytes": 5_000_000, "downloaded_bytes": 5_000_000,
                                       "authorized_bytes": 10_000_000, "forwarded_bytes": 10_000_000},
                "completed_session_count": 10,
                "recent_sessions": [],
                "recent_logs": [],
                "last_activity": None,
            }
            manager._last_status = copy.deepcopy(last_good)

            mock_lock = MagicMock()
            mock_lock.acquire.return_value = False

            # Patch paths and mock lock acquisition to return False (busy).
            with patch.object(gpm, "MANAGED_STATE_FILE", runs_dir / "managed_gateway.json"), \
                 patch.object(gpm, "RUNS_DIR", runs_dir), \
                 patch.object(manager, "_lock", mock_lock):
                result = manager.status()

            # The result must be the last good snapshot — not "starting".
            self.assertEqual(result["state"], "running")
            self.assertEqual(result["process_id"], child_pid)
            self.assertGreater(result.get("active_traffic", {}).get("uploaded_bytes", -1), 0)

    def test_busy_lock_with_no_prior_status_raises_503(self):
        import gateway_process_manager as gpm
        from gateway_process_manager import GatewayManagerError

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_id = "4c0bdc24-ae2c-4209-a002-c00dad18d96c"
            launcher_pid = 28288
            creation_time = 999_000_000

            runs_dir = _write_metadata(tmp_path, launcher_pid, run_id, creation_time)
            manager = _make_manager()
            manager._last_status = None  # No prior status.

            mock_lock = MagicMock()
            mock_lock.acquire.return_value = False

            with patch.object(gpm, "MANAGED_STATE_FILE", runs_dir / "managed_gateway.json"), \
                 patch.object(gpm, "RUNS_DIR", runs_dir), \
                 patch.object(manager, "_lock", mock_lock):
                with self.assertRaises(GatewayManagerError) as ctx:
                    manager.status()
                self.assertEqual(ctx.exception.status_code, 503)
                self.assertIn("busy", str(ctx.exception))


# ---------------------------------------------------------------------------
# Test: _is_operational cache prevents redundant PowerShell calls
# ---------------------------------------------------------------------------

class TestVerifiedGatewayCache(unittest.TestCase):
    """
    Once _is_operational populates _verified_gateway_cache, subsequent calls
    must skip the expensive CIM child-identity query and use the creation-time
    shortcut instead.
    """

    def _make_metadata(self, run_id: str, launcher_pid: int, creation_time: int, run_dir: str) -> dict:
        return {
            "run_id": run_id,
            "pid": launcher_pid,
            "process_creation_time": creation_time,
            "host": "192.168.137.1",
            "port": 8888,
            "run_dir": run_dir,
            "configuration": {},
            "started_at": "2026-11-13T12:00:00+00:00",
        }

    def test_cache_hit_skips_cim_query(self):
        import gateway_process_manager as gpm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_id = "4c0bdc24-ae2c-4209-a002-c00dad18d96c"
            launcher_pid = 28288
            child_pid = 16368
            creation_time = 999_000_000
            child_creation_time = 888_000_000

            runs_dir = tmp_path / "live_gateway_runs"
            run_dir = runs_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            _write_heartbeat(run_dir, run_id, child_pid, state="running")

            metadata = self._make_metadata(run_id, launcher_pid, creation_time, str(run_dir))
            manager = _make_manager()

            # Pre-populate a valid verified cache entry.
            manager._verified_gateway_cache = {
                "run_id": run_id,
                "pid": child_pid,
                "child_creation_time": child_creation_time,
                "expires": time.monotonic() + 290,
            }

            cim_called = [False]

            def fake_creation_time(pid):
                if pid == launcher_pid:
                    return creation_time
                if pid == child_pid:
                    return child_creation_time
                return None

            def guarded_wpi(cls, pid, **kw):
                cim_called[0] = True
                raise AssertionError("_windows_process_info (CIM) must not fire on cache hit")

            with patch.object(gpm, "RUNS_DIR", runs_dir), \
                 patch.object(gpm.GatewayProcessManager, "_process_creation_time",
                              staticmethod(fake_creation_time)), \
                 patch.object(gpm.GatewayProcessManager, "_owned_process_is_alive",
                              lambda self, md: True), \
                 patch.object(gpm.GatewayProcessManager, "_windows_process_info",
                              classmethod(guarded_wpi)):
                active, child_status = manager._is_operational(metadata, use_cache=True)

            self.assertTrue(active, "Should report running from verified cache")
            self.assertFalse(cim_called[0], "_windows_process_info was unexpectedly called")


# ---------------------------------------------------------------------------
# Test: status semantics — correct state transitions
# ---------------------------------------------------------------------------

class TestStatusSemantics(unittest.TestCase):
    """status() must report the right state for each condition."""

    def _run_status_locked(self, manager, metadata_path, runs_dir, **patches):
        import gateway_process_manager as gpm
        base_patches = {
            "MANAGED_STATE_FILE": metadata_path,
            "RUNS_DIR": runs_dir,
        }
        base_patches.update(patches)
        ctx = {k: patch.object(gpm, k, v) for k, v in base_patches.items()}
        with patch.multiple(gpm, **{k: v for k, v in base_patches.items()}):
            return manager._status_locked(include_details=False)

    def test_stopped_when_no_metadata(self):
        import gateway_process_manager as gpm
        manager = _make_manager()
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            runs_dir.mkdir()
            metadata_path = runs_dir / "managed_gateway.json"
            # File does not exist → stopped.
            with patch.object(gpm, "MANAGED_STATE_FILE", metadata_path), \
                 patch.object(gpm, "RUNS_DIR", runs_dir):
                result = manager._status_locked(include_details=False)
        self.assertEqual(result["state"], "stopped")
        self.assertFalse(result["running"])

    def test_running_when_heartbeat_valid_and_process_alive(self):
        import gateway_process_manager as gpm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_id = "4c0bdc24-ae2c-4209-a002-c00dad18d96c"
            launcher_pid = 28288
            child_pid = 16368
            creation_time = 999_000_000
            child_creation_time = 888_000_000

            runs_dir = tmp_path / "live_gateway_runs"
            run_dir = runs_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            _write_heartbeat(run_dir, run_id, child_pid, state="running")

            metadata = {
                "run_id": run_id,
                "pid": launcher_pid,
                "process_creation_time": creation_time,
                "host": "192.168.137.1",
                "port": 8888,
                "run_dir": str(run_dir),
                "configuration": {},
                "started_at": "2026-11-13T12:00:00+00:00",
            }
            state_file = runs_dir / "managed_gateway.json"
            state_file.write_text(json.dumps(metadata), encoding="utf-8")

            manager = _make_manager()
            # Pre-populate verified cache so no CIM calls needed.
            manager._verified_gateway_cache = {
                "run_id": run_id,
                "pid": child_pid,
                "child_creation_time": child_creation_time,
                "expires": time.monotonic() + 290,
            }

            def fake_creation_time(pid):
                if pid == launcher_pid:
                    return creation_time
                if pid == child_pid:
                    return child_creation_time
                return None

            with patch.object(gpm, "MANAGED_STATE_FILE", state_file), \
                 patch.object(gpm, "RUNS_DIR", runs_dir), \
                 patch.object(gpm.GatewayProcessManager, "_process_creation_time",
                               staticmethod(fake_creation_time)), \
                 patch.object(gpm.GatewayProcessManager, "_owned_process_is_alive",
                               lambda self, md: True), \
                 patch.object(gpm.GatewayProcessManager, "_gateway_listener_is_owned",
                               lambda self, md, pid, **kw: True), \
                 patch.object(gpm.GatewayProcessManager, "_windows_process_info",
                               classmethod(lambda cls, pid, **kw: {
                                   "ProcessId": pid,
                                   "ParentProcessId": launcher_pid,
                                   "Name": "python.exe",
                                   "CommandLine": f"python internet_gateway.py --management-run-id {run_id}",
                               })):
                result = manager._status_locked(include_details=False)

        self.assertTrue(result["running"])
        self.assertEqual(result["state"], "running")
        self.assertEqual(result["process_id"], child_pid)


# ---------------------------------------------------------------------------
# Test: stale heartbeat triggers unresponsive, not running
# ---------------------------------------------------------------------------

class TestStaleHeartbeat(unittest.TestCase):
    def test_stale_heartbeat_reports_unresponsive_or_stopped(self):
        import gateway_process_manager as gpm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_id = "4c0bdc24-ae2c-4209-a002-c00dad18d96c"
            launcher_pid = 28288
            child_pid = 16368
            creation_time = 999_000_000

            runs_dir = tmp_path / "live_gateway_runs"
            run_dir = runs_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)

            # Write an intentionally stale heartbeat (10 minutes old).
            from datetime import datetime, timezone, timedelta
            stale_time = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            status = {
                "run_id": run_id,
                "process_id": child_pid,
                "state": "running",
                "updated_at": stale_time,
                "active_sessions": [],
            }
            (run_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")

            metadata = {
                "run_id": run_id,
                "pid": launcher_pid,
                "process_creation_time": creation_time,
                "host": "192.168.137.1",
                "port": 8888,
                "run_dir": str(run_dir),
                "configuration": {},
                "started_at": "2026-11-13T12:00:00+00:00",
            }
            state_file = runs_dir / "managed_gateway.json"
            state_file.write_text(json.dumps(metadata), encoding="utf-8")

            manager = _make_manager()

            with patch.object(gpm, "MANAGED_STATE_FILE", state_file), \
                 patch.object(gpm, "RUNS_DIR", runs_dir), \
                 patch.object(gpm.GatewayProcessManager, "_process_creation_time",
                               staticmethod(lambda pid: creation_time)), \
                 patch.object(gpm.GatewayProcessManager, "_owned_process_is_alive",
                               lambda self, md: True), \
                 patch.object(gpm.GatewayProcessManager, "_verified_windows_launcher",
                               lambda self, md, **kw: True), \
                 patch.object(gpm.GatewayProcessManager, "_windows_gateway_child_pid",
                               classmethod(lambda cls, md, cs=None, **kw: None)), \
                 patch.object(gpm.GatewayProcessManager, "_gateway_listener_is_owned",
                               lambda self, md, pid, **kw: False), \
                 patch.object(gpm.GatewayProcessManager, "_windows_process_info",
                               classmethod(lambda cls, pid, **kw: None)):
                result = manager._status_locked(include_details=False)

        # Stale heartbeat means _read_child_status returns None.
        # With a live launcher, state is "starting" (child not yet confirmed).
        self.assertFalse(result["running"])
        self.assertNotEqual(result["state"], "running")


# ---------------------------------------------------------------------------
# Test: launcher/child PID mismatch must not report running
# ---------------------------------------------------------------------------

class TestPidMismatch(unittest.TestCase):
    def test_wrong_creation_time_stops_running(self):
        import gateway_process_manager as gpm

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_id = "4c0bdc24-ae2c-4209-a002-c00dad18d96c"
            launcher_pid = 28288
            creation_time = 999_000_000  # expected
            wrong_creation_time = 111_000_000  # actual (different PID reuse)

            runs_dir = tmp_path / "live_gateway_runs"
            run_dir = runs_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            _write_heartbeat(run_dir, run_id, launcher_pid, state="running")

            metadata = {
                "run_id": run_id,
                "pid": launcher_pid,
                "process_creation_time": creation_time,
                "host": "192.168.137.1",
                "port": 8888,
                "run_dir": str(run_dir),
                "configuration": {},
                "started_at": "2026-11-13T12:00:00+00:00",
            }
            state_file = runs_dir / "managed_gateway.json"
            state_file.write_text(json.dumps(metadata), encoding="utf-8")

            manager = _make_manager()

            with patch.object(gpm, "MANAGED_STATE_FILE", state_file), \
                 patch.object(gpm, "RUNS_DIR", runs_dir), \
                 patch.object(gpm.GatewayProcessManager, "_process_creation_time",
                               staticmethod(lambda pid: wrong_creation_time)):
                result = manager._status_locked(include_details=False)

        # Creation-time mismatch → launcher not ours → stopped/unavailable.
        self.assertFalse(result["running"])
        self.assertNotEqual(result["state"], "running")


# ---------------------------------------------------------------------------
# Test: telemetry continuity — transient error preserves previous data
# ---------------------------------------------------------------------------

class TestTelemetryContinuity(unittest.TestCase):
    def test_error_does_not_wipe_good_telemetry(self):
        import gateway_process_manager as gpm
        from gateway_process_manager import GatewayManagerError

        manager = _make_manager()
        run_id = "4c0bdc24-ae2c-4209-a002-c00dad18d96c"

        # Inject a "last good" running status with real traffic counters.
        last_good = {
            "running": True,
            "state": "running",
            "run_id": run_id,
            "process_id": 16368,
            "configuration": {},
            "started_at": "2026-11-13T12:00:00+00:00",
            "active_sessions": [{"session_id": "s1", "upload_forwarded_bytes": 5120,
                                  "download_forwarded_bytes": 6144,
                                  "upload_authorized_bytes": 5120,
                                  "download_authorized_bytes": 6144}],
            "active_traffic": {"uploaded_bytes": 5120, "downloaded_bytes": 6144,
                               "authorized_bytes": 11264, "forwarded_bytes": 11264},
            "cumulative_traffic": {"uploaded_bytes": 5_000_000, "downloaded_bytes": 5_000_000,
                                   "authorized_bytes": 10_000_000, "forwarded_bytes": 10_000_000},
            "completed_session_count": 10,
            "recent_sessions": [],
            "recent_logs": [],
            "last_activity": None,
        }
        manager._last_status = copy.deepcopy(last_good)

        # Simulate a PowerShell timeout that fires _status_locked → exception.
        def failing_status_locked(_include_details=True):
            raise GatewayManagerError(
                "Timed out while querying managed gateway process state; status is unavailable.",
                504,
            )

        # Also simulate a valid verified cache (creation-time checks pass).
        manager._verified_gateway_cache = {
            "run_id": run_id,
            "pid": 16368,
            "child_creation_time": 888_000_000,
            "expires": time.monotonic() + 290,
        }

        with patch.object(manager, "_status_locked", failing_status_locked), \
             patch.object(manager, "_read_metadata", return_value={
                 "run_id": run_id, "pid": 28288, "process_creation_time": 999_000_000,
                 "host": "192.168.137.1", "port": 8888, "run_dir": "/fake",
                 "configuration": {}, "started_at": "2026-11-13T12:00:00+00:00",
             }), \
             patch.object(gpm.GatewayProcessManager, "_read_child_status",
                          lambda self, md: {
                              "run_id": run_id, "process_id": 16368,
                              "state": "running",
                              "updated_at": "2026-11-13T12:30:00+00:00",
                              "active_sessions": [],
                          }), \
             patch.object(gpm.GatewayProcessManager, "_owned_process_is_alive",
                          lambda self, md: True), \
             patch.object(gpm.GatewayProcessManager, "_process_creation_time",
                          staticmethod(lambda pid: 888_000_000 if pid == 16368 else 999_000_000)):
            result = manager.status()

        # Must preserve the last good telemetry including real traffic counters.
        self.assertTrue(result["running"])
        self.assertEqual(result["state"], "running")
        self.assertEqual(result["process_id"], 16368)
        self.assertGreater(result["active_traffic"]["uploaded_bytes"], 0)
        self.assertGreater(result["cumulative_traffic"]["forwarded_bytes"], 0)


# ---------------------------------------------------------------------------
# Test: Windows query cache prevents double-firing of PowerShell
# ---------------------------------------------------------------------------

class TestWindowsQueryCache(unittest.TestCase):
    def test_cached_result_not_requeried_within_ttl(self):
        """
        _powershell_json with cache_ttl_seconds > 0 must return the cached
        value and NOT spawn a new subprocess within the TTL window.
        """
        import gateway_process_manager as gpm

        gpm._WINDOWS_QUERY_CACHE.clear()

        cmd = "Get-CimInstance Win32_Process -Filter 'ProcessId = 16368'"
        cached_value = {"ProcessId": 16368, "Name": "python.exe"}

        # Pre-populate the cache.
        gpm._cache_windows_query(cmd, ttl=10, value=cached_value)

        call_count = [0]

        def fake_run(*args, **kwargs):
            call_count[0] += 1
            return MagicMock(returncode=0, stdout=json.dumps(cached_value), stderr="")

        with patch("subprocess.run", fake_run):
            result = gpm.GatewayProcessManager._powershell_json(
                cmd, cache_ttl_seconds=10
            )

        self.assertEqual(call_count[0], 0, "subprocess.run must not be called on a cache hit")
        self.assertEqual(result, cached_value)


if __name__ == "__main__":
    unittest.main()
