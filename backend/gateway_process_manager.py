import ctypes
import copy
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator
from uuid import UUID, uuid4

from db import get_connection
from local_partition_store import get_local_partition
from voucher_service import VoucherError, validate_voucher_for_gateway

BACKEND_DIR = Path(__file__).resolve().parent
RUNS_DIR = BACKEND_DIR / "live_gateway_runs"
MANAGED_STATE_FILE = RUNS_DIR / "managed_gateway.json"
GATEWAY_SCRIPT = BACKEND_DIR / "internet_gateway.py"
HEARTBEAT_MAX_AGE_SECONDS = 8.0
VERIFIED_GATEWAY_CACHE_SECONDS = 300.0
# Increase Windows query cache TTL so that back-to-back polls (every 2 s)
# almost always hit the cache rather than spawning a new PowerShell process.
WINDOWS_STATUS_QUERY_CACHE_SECONDS = 2.5
# Bound lock-wait budget so that polls fail fast without stalling the event loop,
# but long enough for sub-millisecond cached queries to complete.
STATUS_LOCK_WAIT_SECONDS = 0.25
CONTROL_LOCK_WAIT_SECONDS = 0.25
_WINDOWS_QUERY_CACHE: dict[
    str,
    tuple[float, Any, str | None, int],
] = {}
_WINDOWS_QUERY_CACHE_LOCK = threading.Lock()
_OPERATION_CONTEXT = threading.local()


def _bounded_timeout(default: float) -> float:
    deadline = getattr(_OPERATION_CONTEXT, "deadline", None)
    if deadline is None:
        return default
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise GatewayManagerError(
            "Gateway operation exceeded its execution deadline.",
            504,
        )
    return min(default, remaining)


def _cache_windows_query(
    command: str,
    *,
    ttl: float,
    value: Any = None,
    error: str | None = None,
    error_status_code: int = 504,
) -> None:
    expires_at = time.monotonic() + ttl
    with _WINDOWS_QUERY_CACHE_LOCK:
        expired = [
            key
            for key, entry in _WINDOWS_QUERY_CACHE.items()
            if entry[0] <= time.monotonic()
        ]
        for key in expired:
            del _WINDOWS_QUERY_CACHE[key]
        if len(_WINDOWS_QUERY_CACHE) >= 128:
            _WINDOWS_QUERY_CACHE.pop(next(iter(_WINDOWS_QUERY_CACHE)))
        _WINDOWS_QUERY_CACHE[command] = (
            expires_at,
            value,
            error,
            error_status_code,
        )


class GatewayManagerError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as temporary:
        json.dump(payload, temporary)
        temporary.flush()
        os.fsync(temporary.fileno())
        temporary_path = Path(temporary.name)

    os.replace(temporary_path, path)


def detect_network_interfaces() -> list[dict[str, str]]:
    if os.name != "nt":
        raise GatewayManagerError(
            "Automatic interface discovery is currently supported on Windows.",
            501,
        )

    powershell = "powershell.exe"
    command = (
        "$ErrorActionPreference='Stop'; "
        "Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred "
        "| Where-Object { $_.IPAddress -notlike '169.254.*' } "
        "| Select-Object InterfaceAlias,IPAddress "
        "| ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            check=False,
            text=True,
            timeout=8,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GatewayManagerError(
            f"Could not enumerate Windows network interfaces: {exc}",
            503,
        ) from exc

    if result.returncode != 0:
        detail = result.stderr.strip() or "Windows interface query failed."
        raise GatewayManagerError(detail, 503)

    try:
        rows = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise GatewayManagerError(
            "Windows returned invalid interface data.",
            503,
        ) from exc

    if isinstance(rows, dict):
        rows = [rows]

    interfaces: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        address = row.get("IPAddress")
        alias = row.get("InterfaceAlias")
        if not isinstance(address, str) or not isinstance(alias, str):
            continue
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue
        if parsed.version != 4 or parsed.is_loopback or parsed.is_link_local:
            continue
        key = (alias, str(parsed))
        if key not in seen:
            interfaces.append({"name": alias, "ip_address": str(parsed)})
            seen.add(key)

    return interfaces


class GatewayProcessManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._process: subprocess.Popen[bytes] | None = None
        self._verified_gateway_cache: dict[str, Any] | None = None
        self._last_status: dict[str, Any] | None = None

    @contextmanager
    def _operation_lock(
        self,
        *,
        lock_timeout: float,
        operation_timeout: float,
    ) -> Generator[None, None, None]:
        if not self._lock.acquire(timeout=lock_timeout):
            raise GatewayManagerError(
                "Gateway manager is busy; status is unavailable. Retry shortly.",
                503,
            )

        previous_deadline = getattr(_OPERATION_CONTEXT, "deadline", None)
        deadline = time.monotonic() + operation_timeout
        if previous_deadline is not None:
            deadline = min(deadline, previous_deadline)
        _OPERATION_CONTEXT.deadline = deadline
        try:
            yield
        finally:
            if previous_deadline is None:
                del _OPERATION_CONTEXT.deadline
            else:
                _OPERATION_CONTEXT.deadline = previous_deadline
            self._lock.release()

    def _read_metadata(self) -> dict[str, Any] | None:
        try:
            with MANAGED_STATE_FILE.open("r", encoding="utf-8") as state_file:
                metadata = json.load(state_file)
        except FileNotFoundError:
            return None
        except json.JSONDecodeError as exc:
            raise GatewayManagerError(
                "Managed gateway state is incomplete or corrupted; refusing to start or signal a process.",
                409,
            ) from exc
        except OSError as exc:
            raise GatewayManagerError(
                f"Managed gateway state cannot be read: {exc}",
                500,
            ) from exc

        if not isinstance(metadata, dict):
            raise GatewayManagerError(
                "Managed gateway state is incomplete; refusing to start or signal a process.",
                409,
            )

        try:
            metadata["run_id"] = str(UUID(metadata["run_id"]))
            metadata["pid"] = int(metadata["pid"])
            metadata["port"] = int(metadata["port"])
            metadata["host"] = str(metadata["host"])
            if metadata["pid"] <= 0 or not 1 <= metadata["port"] <= 65535:
                raise ValueError("invalid process ID or port")
            run_dir = (RUNS_DIR.resolve() / metadata["run_id"]).resolve()
            if run_dir.parent != RUNS_DIR.resolve():
                raise ValueError("run directory is outside the managed runs directory")
            stored_run_dir = metadata.get("run_dir")
            if stored_run_dir is not None and Path(stored_run_dir).resolve() != run_dir:
                raise ValueError("stored run directory does not match the run ID")
            metadata["run_dir"] = str(run_dir)
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise GatewayManagerError(
                "Managed gateway state is incomplete or inconsistent; refusing to start or signal a process.",
                409,
            ) from exc

        return metadata

    def _read_child_status(
        self,
        metadata: dict[str, Any],
    ) -> dict[str, Any] | None:
        run_dir = metadata.get("run_dir")
        run_id = metadata.get("run_id")
        if not isinstance(run_dir, str) or not isinstance(run_id, str):
            return None
        try:
            expected_run_dir = (RUNS_DIR.resolve() / str(UUID(run_id))).resolve()
            if Path(run_dir).resolve() != expected_run_dir:
                return None
        except (OSError, TypeError, ValueError):
            return None

        status_path = expected_run_dir / "status.json"
        try:
            with status_path.open("r", encoding="utf-8") as status_file:
                status = json.load(status_file)
            updated_at = datetime.fromisoformat(status["updated_at"])
            process_id = int(status["process_id"])
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None

        if updated_at.tzinfo is None or not isinstance(status, dict):
            return None
        age_seconds = (_utc_now() - updated_at.astimezone(timezone.utc)).total_seconds()
        if (
            status.get("run_id") != metadata["run_id"]
            or process_id <= 0
            or age_seconds < -1
            or age_seconds > HEARTBEAT_MAX_AGE_SECONDS
        ):
            return None

        status["process_id"] = process_id
        return status

    @staticmethod
    def _process_creation_time(pid: int) -> int | None:
        if os.name == "nt":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [
                wintypes.DWORD,
                wintypes.BOOL,
                wintypes.DWORD,
            ]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.GetProcessTimes.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(ctypes.c_ulonglong),
                ctypes.POINTER(ctypes.c_ulonglong),
                ctypes.POINTER(ctypes.c_ulonglong),
                ctypes.POINTER(ctypes.c_ulonglong),
            ]
            kernel32.GetProcessTimes.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            process_handle = kernel32.OpenProcess(0x1000, False, pid)
            if not process_handle:
                error = ctypes.get_last_error()
                if error == 87:
                    return None
                raise GatewayManagerError(
                    f"Could not verify managed process {pid} (Windows error {error}).",
                    503,
                )
            creation_time = ctypes.c_ulonglong()
            exit_time = ctypes.c_ulonglong()
            kernel_time = ctypes.c_ulonglong()
            user_time = ctypes.c_ulonglong()
            try:
                if not kernel32.GetProcessTimes(
                    process_handle,
                    ctypes.byref(creation_time),
                    ctypes.byref(exit_time),
                    ctypes.byref(kernel_time),
                    ctypes.byref(user_time),
                ):
                    error = ctypes.get_last_error()
                    if error in (6, 87):
                        return None
                    raise GatewayManagerError(
                        f"Could not verify managed process {pid} (Windows error {error}).",
                        503,
                    )
                return creation_time.value
            finally:
                kernel32.CloseHandle(process_handle)

        try:
            os.kill(pid, 0)
        except OSError:
            return None
        return 0

    def _managed_launcher_creation_time(self, metadata: dict[str, Any]) -> int | None:
        """Verify the launcher PID without mistaking an unrelated protected PID for ours.

        Access-denied is not evidence of process exit. Only a successful CIM
        identity query proving that the PID is a non-Python process permits a
        stopped result; otherwise fail closed with status unavailable.
        """
        pid = metadata["pid"]
        try:
            return self._process_creation_time(pid)
        except GatewayManagerError as exc:
            if not self._is_windows() or "(Windows error 5)" not in str(exc):
                raise
            process_info = self._windows_process_info(pid)
            if process_info is None:
                # A successful CIM query found no process at this PID.
                return None
            try:
                actual_pid = int(process_info["ProcessId"])
            except (KeyError, TypeError, ValueError):
                raise exc
            if actual_pid != pid:
                raise exc
            name = process_info.get("Name")
            if isinstance(name, str) and name.casefold() not in {
                "python.exe", "pythonw.exe"
            }:
                # A launcher spawned by this manager is always Python.
                # Never signal or terminate this unrelated process.
                return None
            # A Python process (or missing name) might be our gateway;
            # without its creation time we cannot prove ownership.
            raise exc

    def _owned_process_is_alive(self, metadata: dict[str, Any]) -> bool:
        creation_time = self._managed_launcher_creation_time(metadata)
        if creation_time is None:
            return False
        expected = metadata.get("process_creation_time")
        return expected is not None and creation_time == expected

    @staticmethod
    def _is_windows() -> bool:
        return os.name == "nt"

    @staticmethod
    def _powershell_json(
        command: str,
        *,
        cache_ttl_seconds: float = 0,
        cache_key: str | None = None,
    ) -> Any:
        cache_key = cache_key or command
        if cache_ttl_seconds > 0:
            with _WINDOWS_QUERY_CACHE_LOCK:
                cached = _WINDOWS_QUERY_CACHE.get(cache_key)
                if cached and cached[0] > time.monotonic():
                    if cached[2] is not None:
                        raise GatewayManagerError(cached[2], cached[3])
                    return copy.deepcopy(cached[1])

        try:
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    command,
                ],
                capture_output=True,
                check=False,
                text=True,
                timeout=_bounded_timeout(5),
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            error = GatewayManagerError(
                "Timed out while querying managed gateway process state; status is unavailable.",
                504,
            )
            if cache_ttl_seconds > 0:
                _cache_windows_query(
                    cache_key,
                    ttl=cache_ttl_seconds,
                    error=str(error),
                )
            raise error from exc
        except OSError as exc:
            if cache_ttl_seconds > 0:
                _cache_windows_query(
                    cache_key,
                    ttl=cache_ttl_seconds,
                    error=f"Could not query managed gateway process state: {exc}",
                    error_status_code=503,
                )
            raise GatewayManagerError(
                f"Could not query managed gateway process state: {exc}",
                503,
            ) from exc
        if result.returncode != 0:
            detail = result.stderr.strip() or "Windows process query failed."
            if cache_ttl_seconds > 0:
                _cache_windows_query(
                    cache_key,
                    ttl=cache_ttl_seconds,
                    error=f"Could not query managed gateway process state: {detail}",
                    error_status_code=503,
                )
            raise GatewayManagerError(
                f"Could not query managed gateway process state: {detail}",
                503,
            )
        try:
            result_data = json.loads(result.stdout or "null")
        except json.JSONDecodeError as exc:
            if cache_ttl_seconds > 0:
                _cache_windows_query(
                    cache_key,
                    ttl=cache_ttl_seconds,
                    error="Windows returned invalid managed gateway process data.",
                    error_status_code=503,
                )
            raise GatewayManagerError(
                "Windows returned invalid managed gateway process data.",
                503,
            ) from exc
        if cache_ttl_seconds > 0:
            _cache_windows_query(
                cache_key,
                ttl=cache_ttl_seconds,
                value=result_data,
            )
        return result_data

    @classmethod
    def _windows_process_info(
        cls,
        pid: int,
        *,
        use_cache: bool = False,
        run_id: str | None = None,
    ) -> dict[str, Any] | None:
        result = cls._powershell_json(
            "$ErrorActionPreference='Stop'; "
            f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}'; "
            "if ($null -eq $p) { 'null' } else { "
            "$p | Select-Object ProcessId,ParentProcessId,Name,CommandLine "
            "| ConvertTo-Json -Compress }",
            cache_ttl_seconds=(
                WINDOWS_STATUS_QUERY_CACHE_SECONDS if use_cache else 0
            ),
            cache_key=f"process-info:{pid}:{run_id}" if use_cache else None,
        )
        return result if isinstance(result, dict) else None

    @classmethod
    def _windows_process_children(
        cls,
        pid: int,
        *,
        use_cache: bool = False,
        run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        result = cls._powershell_json(
            "$ErrorActionPreference='Stop'; "
            f"$p=Get-CimInstance Win32_Process -Filter 'ParentProcessId = {int(pid)}'; "
            "if ($null -eq $p) { '[]' } else { "
            "$p | Select-Object ProcessId,ParentProcessId,Name,CommandLine "
            "| ConvertTo-Json -Compress }",
            cache_ttl_seconds=(
                WINDOWS_STATUS_QUERY_CACHE_SECONDS if use_cache else 0
            ),
            cache_key=f"process-children:{pid}:{run_id}" if use_cache else None,
        )
        if isinstance(result, dict):
            return [result]
        if isinstance(result, list):
            return [row for row in result if isinstance(row, dict)]
        return []

    @staticmethod
    def _process_command_matches_run(
        process_info: dict[str, Any] | None,
        run_id: str,
    ) -> bool:
        if not process_info:
            return False
        command_line = process_info.get("CommandLine")
        if not isinstance(command_line, str):
            return False
        command_line = command_line.casefold()
        gateway_script = str(GATEWAY_SCRIPT.resolve()).casefold()
        expected_run_argument = f"--management-run-id {run_id}".casefold()
        return gateway_script in command_line and expected_run_argument in command_line

    @classmethod
    def _windows_gateway_child_pid(
        cls,
        metadata: dict[str, Any],
        child_status: dict[str, Any] | None = None,
        *,
        use_cache: bool = False,
    ) -> int | None:
        run_id = metadata["run_id"]
        launcher_pid = metadata["pid"]
        # The Windows venv launcher may spawn a second Python interpreter.
        # Prefer the heartbeat PID, but verify its parent and exact run command.
        if child_status is not None:
            heartbeat_pid = child_status.get("process_id")
            if isinstance(heartbeat_pid, int) and heartbeat_pid > 0:
                info = cls._windows_process_info(
                    heartbeat_pid, use_cache=use_cache, run_id=run_id,
                )
                if (info and int(info.get("ProcessId", -1)) == heartbeat_pid
                        and cls._process_command_matches_run(info, run_id)
                        and (heartbeat_pid == launcher_pid
                             or int(info.get("ParentProcessId", -1)) == launcher_pid)):
                    return heartbeat_pid
                return None

        launcher_info = cls._windows_process_info(
            launcher_pid, use_cache=use_cache, run_id=run_id,
        )
        # Check actual children first: the launcher also has a matching command.
        candidates: list[int] = []
        for process_info in cls._windows_process_children(
            launcher_pid,
            use_cache=use_cache,
            run_id=run_id,
        ):
            if not cls._process_command_matches_run(process_info, run_id):
                continue
            try:
                child_pid = int(process_info["ProcessId"])
                parent_pid = int(process_info["ParentProcessId"])
            except (KeyError, TypeError, ValueError):
                continue
            if parent_pid != launcher_pid or child_pid <= 0:
                continue
            if child_status is not None and child_pid != child_status.get("process_id"):
                continue
            candidates.append(child_pid)

        if len(candidates) == 1:
            return candidates[0]
        if candidates:
            return None
        if cls._process_command_matches_run(launcher_info, run_id):
            return launcher_pid
        return None

    @classmethod
    def _windows_listener_owners(
        cls,
        host: str,
        port: int,
        *,
        use_cache: bool = False,
        run_id: str | None = None,
    ) -> set[int]:
        rows = cls._powershell_json(
            "$ErrorActionPreference='Stop'; "
            f"$c=Get-NetTCPConnection -State Listen -LocalPort {int(port)} "
            "-ErrorAction SilentlyContinue; "
            "if ($null -eq $c) { '[]' } else { "
            "$c | Select-Object LocalAddress,LocalPort,OwningProcess "
            "| ConvertTo-Json -Compress }",
            cache_ttl_seconds=(
                WINDOWS_STATUS_QUERY_CACHE_SECONDS if use_cache else 0
            ),
            cache_key=(
                f"listener-owners:{host}:{port}:{run_id}"
                if use_cache
                else None
            ),
        )
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            return set()

        try:
            expected_host = ipaddress.ip_address(host)
        except ValueError:
            return set()
        allowed_addresses = {str(expected_host)}
        if expected_host.version == 4:
            allowed_addresses.add("0.0.0.0")
        else:
            allowed_addresses.add("::")

        owners: set[int] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                row_port = int(row["LocalPort"])
                owner_pid = int(row["OwningProcess"])
            except (KeyError, TypeError, ValueError):
                continue
            if row_port == port and row.get("LocalAddress") in allowed_addresses:
                owners.add(owner_pid)
        return owners

    @classmethod
    def _windows_listener_is_owned(
        cls,
        host: str,
        port: int,
        process_id: int,
        *,
        use_cache: bool = False,
        run_id: str | None = None,
    ) -> bool:
        return process_id in cls._windows_listener_owners(
            host,
            port,
            use_cache=use_cache,
            run_id=run_id,
        )

    def _verified_gateway_process_pid(
        self,
        metadata: dict[str, Any],
        child_status: dict[str, Any] | None,
        *,
        use_cache: bool = False,
    ) -> int | None:
        if self._is_windows():
            if not self._owned_process_is_alive(metadata):
                return None
            return self._windows_gateway_child_pid(
                metadata,
                child_status,
                use_cache=use_cache,
            )
        if not self._owned_process_is_alive(metadata):
            return None
        process_id = (
            child_status.get("process_id")
            if child_status is not None
            else metadata["pid"]
        )
        if process_id != metadata["pid"]:
            return None
        return process_id

    def _verified_gateway_pid(
        self,
        metadata: dict[str, Any],
        child_status: dict[str, Any] | None,
        *,
        use_cache: bool = False,
    ) -> int | None:
        if use_cache:
            process_id = self._verified_gateway_process_pid(
                metadata,
                child_status,
                use_cache=True,
            )
        else:
            process_id = self._verified_gateway_process_pid(metadata, child_status)
        if process_id is None:
            return None
        return (
            process_id
            if self._gateway_listener_is_owned(
                metadata,
                process_id,
                use_cache=use_cache,
            )
            else None
        )

    def _gateway_listener_is_owned(
        self,
        metadata: dict[str, Any],
        process_id: int,
        *,
        use_cache: bool = False,
    ) -> bool:
        if self._is_windows():
            return self._windows_listener_is_owned(
                metadata["host"],
                metadata["port"],
                process_id,
                use_cache=use_cache,
                run_id=metadata["run_id"],
            )
        try:
            with socket.create_connection(
                (metadata["host"], metadata["port"]),
                timeout=0.25,
            ):
                return True
        except OSError:
            return False

    def _verified_windows_launcher(
        self,
        metadata: dict[str, Any],
        *,
        use_cache: bool = False,
    ) -> bool:
        if not self._owned_process_is_alive(metadata):
            return False
        process_info = self._windows_process_info(
            metadata["pid"],
            use_cache=use_cache,
            run_id=metadata["run_id"],
        )
        try:
            process_info_pid = int(process_info["ProcessId"]) if process_info else None
        except (KeyError, TypeError, ValueError):
            process_info_pid = None
        return self._process_command_matches_run(
            process_info if process_info_pid == metadata["pid"] else None,
            metadata["run_id"],
        )

    def _terminate_managed_process_tree(self, metadata: dict[str, Any]) -> None:
        if self._is_windows():
            if not self._verified_windows_launcher(metadata):
                raise GatewayManagerError(
                    "Cannot stop the gateway because its launcher identity could not be verified.",
                    409,
                )
            gateway_pid = self._windows_gateway_child_pid(metadata)
            if gateway_pid is None:
                raise GatewayManagerError(
                    "Cannot stop the gateway because its run-specific process identity could not be verified.",
                    409,
                )
            listener_owners = self._windows_listener_owners(
                metadata["host"],
                metadata["port"],
            )
            if listener_owners and listener_owners != {gateway_pid}:
                raise GatewayManagerError(
                    "Cannot stop the gateway because its configured listener is owned by another process.",
                    409,
                )
            try:
                result = subprocess.run(
                    [
                        "taskkill.exe",
                        "/PID",
                        str(metadata["pid"]),
                        "/T",
                        "/F",
                    ],
                    capture_output=True,
                    check=False,
                    text=True,
                    timeout=_bounded_timeout(8),
                    shell=False,
                )
            except subprocess.TimeoutExpired as exc:
                if (
                    not self._verified_windows_launcher(metadata)
                    and self._windows_gateway_child_pid(metadata) is None
                ):
                    return
                raise GatewayManagerError(
                    "Timed out stopping the verified gateway process tree; it is still running.",
                    504,
                ) from exc
            if result.returncode != 0 and self._owned_process_is_alive(metadata):
                detail = result.stderr.strip() or result.stdout.strip()
                raise GatewayManagerError(
                    f"Could not stop the verified gateway process tree: {detail}",
                    500,
                )
            return

        if not self._owned_process_is_alive(metadata):
            raise GatewayManagerError(
                "Cannot stop the gateway because its process identity could not be verified.",
                409,
            )
        if self._process and self._process.pid == metadata["pid"]:
            self._terminate_spawned_process(self._process)
            return
        os.kill(metadata["pid"], 15)

    @staticmethod
    def _terminate_spawned_process(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)

    def _is_operational(
        self,
        metadata: dict[str, Any],
        *,
        use_cache: bool = False,
    ) -> tuple[bool, dict[str, Any] | None]:
        child_status = self._read_child_status(metadata)
        if child_status is None or child_status.get("state") != "running":
            return False, child_status

        # Cache only *verified* identity and listener ownership. Every fast
        # poll still checks the original launcher and child creation times,
        # so reused Windows PIDs cannot inherit a previous verification.
        pid = child_status["process_id"]
        cached = self._verified_gateway_cache
        if (cached and cached["run_id"] == metadata["run_id"]
                and cached["pid"] == pid
                and cached["expires"] > time.monotonic()
                and self._owned_process_is_alive(metadata)
                and self._process_creation_time(pid) == cached["child_creation_time"]):
            return True, child_status

        self._verified_gateway_cache = None
        verified_pid = self._verified_gateway_process_pid(
            metadata, child_status, use_cache=use_cache,
        )
        if verified_pid != pid:
            return False, child_status
        if not self._gateway_listener_is_owned(
            metadata, pid, use_cache=use_cache,
        ):
            return False, child_status
        creation = self._process_creation_time(pid)
        if creation is None:
            return False, child_status
        self._verified_gateway_cache = {
            "run_id": metadata["run_id"],
            "pid": pid,
            "child_creation_time": creation,
            "expires": time.monotonic() + VERIFIED_GATEWAY_CACHE_SECONDS,
        }
        return True, child_status

    @staticmethod
    def _read_tail(path: Path, max_bytes: int = 64_000) -> list[str]:
        try:
            with path.open("rb") as log_file:
                log_file.seek(0, os.SEEK_END)
                end = log_file.tell()
                log_file.seek(max(0, end - max_bytes), os.SEEK_SET)
                content = log_file.read().decode("utf-8", errors="replace")
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise GatewayManagerError(f"Could not read gateway log: {exc}", 500) from exc
        return content.splitlines()[-100:]

    @staticmethod
    def _read_recent_sessions(path: Path, limit: int = 20) -> list[dict[str, Any]]:
        try:
            with path.open("rb") as sessions_file:
                sessions_file.seek(0, os.SEEK_END)
                end = sessions_file.tell()
                sessions_file.seek(max(0, end - 1_000_000), os.SEEK_SET)
                content = sessions_file.read().decode("utf-8", errors="replace")
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise GatewayManagerError(
                f"Could not read live gateway sessions: {exc}",
                500,
            ) from exc

        sessions: list[dict[str, Any]] = []
        for line in content.splitlines()[-limit:]:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                sessions.append(record)
        return sessions[::-1]

    @staticmethod
    def _read_session_telemetry(
        path: Path,
        limit: int = 20,
        active_session_ids: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, int], set[str]]:
        totals = {
            "completed_session_count": 0,
            "uploaded_bytes": 0,
            "downloaded_bytes": 0,
            "authorized_bytes": 0,
        }
        recent_sessions: list[dict[str, Any]] = []
        completed_active_session_ids: set[str] = set()
        try:
            with path.open("r", encoding="utf-8") as sessions_file:
                for line in sessions_file:
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(record, dict):
                        continue

                    session_id = record.get("session_id")
                    if isinstance(session_id, str) and active_session_ids:
                        if session_id in active_session_ids:
                            completed_active_session_ids.add(session_id)
                    totals["completed_session_count"] += 1
                    totals["uploaded_bytes"] += int(
                        record.get("upload_forwarded_bytes", 0) or 0
                    )
                    totals["downloaded_bytes"] += int(
                        record.get("download_forwarded_bytes", 0) or 0
                    )
                    totals["authorized_bytes"] += int(
                        record.get("upload_authorized_bytes", 0) or 0
                    ) + int(record.get("download_authorized_bytes", 0) or 0)
                    recent_sessions.append(record)
                    if len(recent_sessions) > limit:
                        del recent_sessions[0]
        except FileNotFoundError:
            return [], totals, completed_active_session_ids
        except (OSError, UnicodeError, ValueError) as exc:
            raise GatewayManagerError(
                f"Could not recover live gateway session telemetry: {exc}",
                500,
            ) from exc

        return recent_sessions[::-1], totals, completed_active_session_ids

    def status(self, include_details: bool = True) -> dict[str, Any]:
        try:
            response = self._status_locked(include_details)
            self._last_status = copy.deepcopy(response)
            return response
        except GatewayManagerError as exc:
            # A transient CIM/PowerShell timeout or a competing poll must not
            # erase a *previously verified* live gateway state. Revalidate the
            # launcher and child PID creation times and the fresh heartbeat
            # before serving the last good snapshot. Never use this fallback
            # for start/stop decisions or for a different run ID.
            if self._last_status is not None and self._last_status.get("running"):
                try:
                    metadata = self._read_metadata()
                    heartbeat = self._read_child_status(metadata) if metadata else None
                    verified = self._verified_gateway_cache
                    if (metadata and heartbeat and verified
                            and metadata["run_id"] == self._last_status.get("run_id")
                            and verified.get("run_id") == metadata["run_id"]
                            and verified.get("pid") == heartbeat.get("process_id")
                            and self._owned_process_is_alive(metadata)
                            and self._process_creation_time(verified["pid"])
                                == verified.get("child_creation_time")):
                        return copy.deepcopy(self._last_status)
                except (GatewayManagerError, OSError, ValueError):
                    pass

            # For lock-contention errors, return the last known status rather
            # than fabricating misleading state. Never return "starting" merely
            # because a lock could not be acquired.
            is_busy_error = str(exc) == "Gateway manager is busy; status is unavailable. Retry shortly."
            if self._last_status is not None:
                try:
                    metadata = self._read_metadata()
                    if metadata is not None and self._last_status.get("run_id") == metadata["run_id"]:
                        # Return the last known good status so the UI does not
                        # briefly flip to an incorrect state.
                        return copy.deepcopy(self._last_status)
                except (GatewayManagerError, OSError, ValueError):
                    pass
                if is_busy_error:
                    return copy.deepcopy(self._last_status)

            # If there is no valid prior status or lock could not be acquired without prior context,
            # propagate the error so status is genuinely reported as unavailable.
            raise exc

    def _status_locked(self, include_details: bool = True) -> dict[str, Any]:
        with self._operation_lock(
            lock_timeout=STATUS_LOCK_WAIT_SECONDS,
            operation_timeout=8,
        ):
            metadata = self._read_metadata()
            if metadata is None:
                return {"running": False, "state": "stopped"}

            launcher_is_owned = None
            if self._is_windows():
                process_creation_time = self._managed_launcher_creation_time(metadata)
                expected_creation_time = metadata.get("process_creation_time")
                if process_creation_time is None or (
                    expected_creation_time is not None
                    and process_creation_time != expected_creation_time
                ):
                    launcher_is_owned = False
                elif expected_creation_time is None:
                    raise GatewayManagerError(
                        "Managed gateway metadata has no process creation time; status is unavailable until identity can be verified.",
                        503,
                    )
                else:
                    launcher_is_owned = True

            # Always initialise these so the response-assembly block below
            # can reference them regardless of which branch was taken.
            gateway_pid: int | None = None
            launcher_alive: bool = False

            if self._is_windows() and not launcher_is_owned:
                active, child_status = False, None
            else:
                active, child_status = self._is_operational(
                    metadata,
                    use_cache=True,
                )

            state = "running" if active else "stopped"
            if not active:
                if launcher_is_owned is not False:
                    # Use the heartbeat PID (from child_status) as the first
                    # candidate so we do not throw away a known good PID just
                    # because the heartbeat state isn't "running" yet.
                    gateway_pid = self._verified_gateway_process_pid(
                        metadata,
                        child_status,
                        use_cache=True,
                    )
                    launcher_alive = (
                        self._verified_windows_launcher(
                            metadata,
                            use_cache=True,
                        )
                        if self._is_windows()
                        else self._owned_process_is_alive(metadata)
                    )
                if (
                    child_status
                    and child_status.get("state") == "stopping"
                    and (gateway_pid is not None or launcher_alive)
                ):
                    state = "stopping"
                elif gateway_pid is not None:
                    state = "unresponsive"
                elif launcher_alive:
                    state = "starting"

            response: dict[str, Any] = {
                "running": active,
                "state": state,
                "process_id": (
                    child_status.get("process_id")
                    if child_status and (active or state == "stopping")
                    else (
                        gateway_pid
                        if state == "unresponsive"
                        else metadata["pid"] if state == "starting" else None
                    )
                ),
                "configuration": metadata["configuration"],
                "run_id": metadata["run_id"],
                "started_at": metadata.get("started_at"),
            }
            if not include_details:
                return response

            run_dir = Path(metadata["run_dir"])
            snapshot_active_sessions = (
                child_status.get("active_sessions", [])
                if active and child_status
                else []
            )
            snapshot_active_session_ids = {
                session["session_id"]
                for session in snapshot_active_sessions
                if isinstance(session, dict)
                and isinstance(session.get("session_id"), str)
            }
            recent_sessions, completed_traffic, completed_active_session_ids = self._read_session_telemetry(
                run_dir / "sessions.jsonl",
                active_session_ids=snapshot_active_session_ids,
            )
            active_sessions = (
                [
                    session
                    for session in snapshot_active_sessions
                    if session.get("session_id") not in completed_active_session_ids
                ]
                if active
                else []
            )
            active_traffic = {
                "uploaded_bytes": sum(
                    int(session.get("upload_forwarded_bytes", 0) or 0)
                    for session in active_sessions
                ),
                "downloaded_bytes": sum(
                    int(session.get("download_forwarded_bytes", 0) or 0)
                    for session in active_sessions
                ),
                "authorized_bytes": sum(
                    int(session.get("upload_authorized_bytes", 0) or 0)
                    + int(session.get("download_authorized_bytes", 0) or 0)
                    for session in active_sessions
                ),
            }
            active_traffic["forwarded_bytes"] = (
                active_traffic["uploaded_bytes"]
                + active_traffic["downloaded_bytes"]
            )
            completed_traffic["forwarded_bytes"] = (
                completed_traffic["uploaded_bytes"]
                + completed_traffic["downloaded_bytes"]
            )
            cumulative_traffic = {
                key: completed_traffic[key] + active_traffic[key]
                for key in ("uploaded_bytes", "downloaded_bytes", "authorized_bytes")
            }
            cumulative_traffic["forwarded_bytes"] = (
                cumulative_traffic["uploaded_bytes"]
                + cumulative_traffic["downloaded_bytes"]
            )
            response.update(
                {
                    "active_sessions": active_sessions,
                    "active_traffic": active_traffic,
                    "completed_traffic": completed_traffic,
                    "cumulative_traffic": cumulative_traffic,
                    "completed_session_count": completed_traffic[
                        "completed_session_count"
                    ],
                    "recent_sessions": recent_sessions,
                    "recent_logs": self._read_tail(run_dir / "gateway.log"),
                    "last_activity": recent_sessions[0].get("closed_at")
                    if recent_sessions
                    else None,
                }
            )
            return response

    def start(
        self,
        *,
        host: str,
        port: int,
        enforcement_point: str,
        client_ip: str,
        delegation_ref: str,
        mechanism: str = "centralized",
        voucher_ref: str | None = None,
    ) -> dict[str, Any]:
        mechanism_labels = {
            "centralized": "M1",
            "exclusive_partition": "M2",
            "voucher": "M3",
        }
        if mechanism not in mechanism_labels:
            raise GatewayManagerError(
                f"Unsupported gateway mechanism: {mechanism}",
                400,
            )

        voucher_ref = (voucher_ref or "").strip()
        if mechanism == "voucher" and not voucher_ref:
            raise GatewayManagerError("Select a voucher for M3.", 400)
        try:
            parsed_host = ipaddress.ip_address(host)
        except ValueError as exc:
            raise GatewayManagerError("Gateway host must be an IP address.") from exc
        try:
            parsed_client = ipaddress.ip_address(client_ip)
        except ValueError as exc:
            raise GatewayManagerError("Allowed client must be an IP address.") from exc
        if parsed_client.is_unspecified or parsed_client.is_multicast:
            raise GatewayManagerError("Allowed client must be a specific unicast IP.")
        if not 1 <= port <= 65535:
            raise GatewayManagerError("Gateway port must be between 1 and 65535.")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", enforcement_point):
            raise GatewayManagerError(
                "Enforcement point may contain only letters, numbers, '.', '_' or '-'."
            )
        try:
            delegation_ref = str(UUID(delegation_ref))
        except ValueError as exc:
            raise GatewayManagerError("Delegation reference must be a valid UUID.") from exc

        host = str(parsed_host)
        client_ip = str(parsed_client)
        configuration = {
            "host": host,
            "port": port,
            "enforcement_point": enforcement_point,
            "client_ip": client_ip,
            "delegation_ref": delegation_ref,
            "mechanism": mechanism_labels[mechanism],
        }

        with self._operation_lock(
            lock_timeout=CONTROL_LOCK_WAIT_SECONDS,
            operation_timeout=25,
        ):
            metadata = self._read_metadata()
            if metadata is not None:
                # Stale/reused launcher PIDs must not trigger expensive child
                # queries, or be mistaken for a running managed gateway.
                launcher_owned = self._owned_process_is_alive(metadata)
                operational, _ = (
                    self._is_operational(metadata)
                    if launcher_owned
                    else (False, None)
                )
                if operational:
                    raise GatewayManagerError(
                        "A managed gateway is already running. Stop it before starting another.",
                        409,
                    )
                if (
                    self._is_windows()
                    and launcher_owned
                    and self._windows_gateway_child_pid(metadata) is not None
                ):
                    raise GatewayManagerError(
                        "A managed gateway child process still exists. Stop it before starting another.",
                        409,
                    )
                if self._owned_process_is_alive(metadata):
                    raise GatewayManagerError(
                        "A managed gateway process is still alive but has not confirmed readiness. "
                        "Wait for its status or stop it before starting another.",
                        409,
                    )

            with get_connection(timeout_seconds=5) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT status, expires_at,
                               allocated_quota_bytes - consumed_quota_bytes
                        FROM delegations
                        WHERE delegation_ref = %s
                        """,
                        (delegation_ref,),
                    )
                    delegation = cursor.fetchone()
            if delegation is None:
                raise GatewayManagerError("Delegation was not found.", 404)
            status, expires_at, remaining_bytes = delegation
            if status != "active":
                raise GatewayManagerError(
                    f"Delegation is not active: {status}.",
                    409,
                )
            if expires_at <= _utc_now():
                raise GatewayManagerError("Delegation has expired.", 409)
            if mechanism == "exclusive_partition":
                partition = get_local_partition(
                    delegation_ref,
                    enforcement_point,
                )

                if partition is None:
                    raise GatewayManagerError(
                        "No local M2 partition found for this delegation and enforcement point.",
                        404,
                    )

                if partition["status"] != "active":
                    raise GatewayManagerError(
                        f"Local M2 partition is not active: {partition['status']}.",
                        409,
                    )

                partition_expires_at = datetime.fromisoformat(
                    partition["expires_at"].replace("Z", "+00:00")
                )

                if partition_expires_at.tzinfo is None:
                    raise GatewayManagerError(
                        "Local M2 partition expiry has no timezone.",
                        409,
                    )

                if partition_expires_at <= _utc_now():
                    raise GatewayManagerError(
                        "Local M2 partition has expired.",
                        409,
                    )

                local_remaining_bytes = (
                    partition["allocated_quota_bytes"]
                    - partition["consumed_quota_bytes"]
                )

                if local_remaining_bytes <= 0:
                    raise GatewayManagerError(
                        "Local M2 partition has no remaining quota.",
                        409,
                    )
            elif mechanism == "voucher":
                try:
                    validate_voucher_for_gateway(
                        voucher_ref,
                        delegation_ref,
                        enforcement_point,
                    )
                except VoucherError as exc:
                    raise GatewayManagerError(str(exc), 409) from exc

            elif remaining_bytes <= 0:
                raise GatewayManagerError(
                    "Delegation has no remaining quota.",
                    409,
                )
            family = socket.AF_INET6 if parsed_host.version == 6 else socket.AF_INET
            try:
                with socket.socket(family, socket.SOCK_STREAM) as listener_probe:
                    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                        listener_probe.setsockopt(
                            socket.SOL_SOCKET,
                            socket.SO_EXCLUSIVEADDRUSE,
                            1,
                        )
                    listener_probe.bind((host, port))
            except OSError as exc:
                raise GatewayManagerError(
                    f"Gateway port {port} is not available on {host}: {exc}",
                    409,
                ) from exc

            RUNS_DIR.mkdir(parents=True, exist_ok=True)
            run_id = str(uuid4())
            run_dir = RUNS_DIR / run_id
            run_dir.mkdir(parents=False, exist_ok=False)
            status_file = run_dir / "status.json"
            stop_file = run_dir / "stop.json"
            results_file = run_dir / "sessions.jsonl"
            log_file = run_dir / "gateway.log"
            command = [
                sys.executable,
                str(GATEWAY_SCRIPT),
                "--host",
                host,
                "--port",
                str(port),
                "--delegation-ref",
                delegation_ref,
                "--enforcement-point",
                enforcement_point,
                "--mechanism",
                mechanism,
                "--allow-client",
                client_ip,
                "--results-file",
                str(results_file),
                "--status-file",
                str(status_file),
                "--stop-file",
                str(stop_file),
                "--management-run-id",
                run_id,
            ]
            child_env = os.environ.copy()
            child_env.pop("GATEWAY_VOUCHER_REF", None)
            if mechanism == "voucher":
                child_env["GATEWAY_VOUCHER_REF"] = voucher_ref
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            try:
                with log_file.open("ab") as output:
                    process = subprocess.Popen(
                        command,
                        cwd=BACKEND_DIR,
                        env=child_env,
                        stdin=subprocess.DEVNULL,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        shell=False,
                        close_fds=True,
                        creationflags=creationflags,
                    )
            except OSError as exc:
                raise GatewayManagerError(
                    f"Could not launch the gateway process: {exc}",
                    500,
                ) from exc

            metadata = {
                "run_id": run_id,
                "pid": process.pid,
                "process_creation_time": self._process_creation_time(process.pid),
                "host": host,
                "port": port,
                "run_dir": str(run_dir.resolve()),
                "configuration": configuration,
                "started_at": _utc_now().isoformat(),
            }
            if metadata["process_creation_time"] is None:
                self._terminate_spawned_process(process)
                raise GatewayManagerError(
                    "Could not safely verify the managed gateway process identity.",
                    500,
                )
            try:
                _write_json_atomic(MANAGED_STATE_FILE, metadata)
            except OSError as exc:
                self._terminate_spawned_process(process)
                raise GatewayManagerError(
                    f"Could not persist managed gateway state: {exc}",
                    500,
                ) from exc
            self._process = process
            self._verified_gateway_cache = None
            self._last_status = None

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                return_code = process.poll()
                if return_code is not None:
                    logs = self._read_tail(log_file)
                    raise GatewayManagerError(
                        "Gateway exited during startup"
                        + (f" (exit code {return_code}). " if return_code else ". ")
                        + ("\n".join(logs[-15:]) or "No gateway startup logs were produced."),
                        502,
                    )
                # Wait for a fresh heartbeat before invoking slow Windows CIM
                # process/listener checks. Those checks can take seconds each.
                heartbeat = self._read_child_status(metadata)
                if heartbeat is not None and heartbeat.get("state") == "running":
                    operational, _child_status = self._is_operational(metadata)
                    if operational:
                        # Avoid recursively rebuilding full telemetry while
                        # holding the startup lock; normal polling will do it.
                        return {
                            "running": True,
                            "state": "running",
                            "process_id": heartbeat["process_id"],
                            "run_id": run_id,
                            "configuration": configuration,
                            "started_at": metadata["started_at"],
                        }
                time.sleep(0.2)

            try:
                stop_file.write_text(
                    json.dumps({"run_id": run_id}),
                    encoding="utf-8",
                )
            except OSError as exc:
                self._terminate_managed_process_tree(metadata)
                raise GatewayManagerError(
                    f"Could not signal the gateway to stop; its managed process was terminated: {exc}",
                    500,
                ) from exc
            self._terminate_managed_process_tree(metadata)
            raise GatewayManagerError(
                "Gateway did not become operational before the startup timeout.",
                502,
            )

    def stop(self) -> dict[str, Any]:
        with self._operation_lock(
            lock_timeout=CONTROL_LOCK_WAIT_SECONDS,
            operation_timeout=30,
        ):
            metadata = self._read_metadata()
            if metadata is None:
                return {"running": False, "state": "stopped"}

            launcher_is_owned = (
                self._verified_windows_launcher(metadata)
                if self._is_windows()
                else self._owned_process_is_alive(metadata)
            )
            gateway_pid = self._verified_gateway_process_pid(
                metadata,
                self._read_child_status(metadata),
            )
            if not launcher_is_owned and gateway_pid is None:
                return {
                    "running": False,
                    "state": "stopped",
                    "process_id": None,
                    "run_id": metadata["run_id"],
                }

            run_dir = Path(metadata["run_dir"])
            stop_file = run_dir / "stop.json"
            _write_json_atomic(stop_file, {"run_id": metadata["run_id"]})
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                child_status = self._read_child_status(metadata)
                if self._gateway_process_has_exited(metadata, child_status):
                    break
                time.sleep(0.1)

            launcher_is_owned = (
                self._verified_windows_launcher(metadata)
                if self._is_windows()
                else self._owned_process_is_alive(metadata)
            )
            gateway_process_is_alive = (
                self._verified_gateway_process_pid(metadata, None) is not None
            )
            if launcher_is_owned or gateway_process_is_alive:
                self._terminate_managed_process_tree(metadata)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                launcher_alive = (
                    self._verified_windows_launcher(metadata)
                    if self._is_windows()
                    else self._owned_process_is_alive(metadata)
                )
                gateway_process_still_alive = (
                    self._verified_gateway_process_pid(metadata, None) is not None
                )
                if not launcher_alive and not gateway_process_still_alive:
                    if self._process and self._process.pid == metadata["pid"]:
                        self._process.wait(timeout=2)
                    return {
                        "running": False,
                        "state": "stopped",
                        "process_id": None,
                        "run_id": metadata["run_id"],
                    }
                time.sleep(0.1)

            raise GatewayManagerError(
                "The verified gateway process tree did not exit after the stop request.",
                504,
            )

    def _gateway_process_has_exited(
        self,
        metadata: dict[str, Any],
        child_status: dict[str, Any] | None,
    ) -> bool:
        if self._is_windows():
            if child_status and child_status.get("state") == "stopped":
                return True
            return self._windows_gateway_child_pid(metadata) is None

        return not self._owned_process_is_alive(metadata)


gateway_process_manager = GatewayProcessManager()
