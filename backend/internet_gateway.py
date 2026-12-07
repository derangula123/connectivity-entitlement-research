import argparse
import asyncio
import ipaddress
import json
import logging
import os
import socket
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from local_partition_store import LocalPartitionError
from quota_service import QuotaError, authorize_consumption
from partition_service import authorize_partition_consumption
from voucher_service import (
    VoucherError,
    redeem_voucher,
    validate_voucher_for_gateway,
)
# ---------------------------------------------------------------------------
# Logging setup – each log line is prefixed with the UTC timestamp and level
# so that DB errors, delegation problems, quota states, and network failures
# are clearly distinguishable in the console output.
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s UTC [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("internet_gateway")

CHUNK_SIZE = 64 * 1024
RESULTS_FILE = (
    Path(__file__).resolve().parent.parent
    / "experiments" / "results" / "internet_gateway_results.jsonl"
)
ACTIVE_SESSIONS = {}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def destination_is_public(host: str) -> bool:
    """Reject obvious local/private destinations and DNS names resolving privately."""
    if host.lower() in {"localhost", "localhost.localdomain"}:
        return False
    try:
        addresses = {ipaddress.ip_address(host.split("%")[0])}
    except ValueError:
        try:
            addresses = {
                ipaddress.ip_address(item[4][0].split("%")[0])
                for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            }
        except socket.gaierror:
            return False
    return bool(addresses) and all(
        address.is_global for address in addresses
    )


class GatewaySession:
    def __init__(self, args, client_ip, destination, session_id=None):
        self.session_id = session_id or str(uuid4())
        self.args = args
        self.client_ip = client_ip
        self.destination = destination
        self.started = time.perf_counter()
        self.started_at_utc = utc_now()
        self.upload_forwarded = 0
        self.download_forwarded = 0
        self.upload_authorized = 0
        self.download_authorized = 0
        self.authorization_calls = 0
        self.authorization_latency_ms = []
        self.transaction_refs = []
        self.reason = "connection_closed"
        self._finished = False
        self._finish_lock = asyncio.Lock()
        self._pending_auth_futures = set()
        ACTIVE_SESSIONS[self.session_id] = self

    async def authorize(self, count, auth_phase="payload"):
        """Request authorization for *count* bytes.

        Returns the number of bytes actually authorized (0 … count).
        Sets self.reason on any non-happy-path outcome so the JSONL record
        captures the precise failure mode.
        """
        if count <= 0:
            return 0
        loop = asyncio.get_running_loop()
        if self.args.mechanism == "exclusive_partition":
            fut = loop.run_in_executor(
                None,
                authorize_partition_consumption,
                self.args.delegation_ref,
                self.args.enforcement_point,
                count,
            )

        elif self.args.mechanism == "voucher":
            fut = loop.run_in_executor(
                None,
                redeem_voucher,
                self.args.voucher_ref,
                self.args.enforcement_point,
                count,
            )

        else:
            fut = loop.run_in_executor(
                None,
                authorize_consumption,
                self.args.delegation_ref,
                count,
                self.args.enforcement_point,
                self.session_id,
                auth_phase,
            )
        self._pending_auth_futures.add(fut)
        was_cancelled = False
        try:
            try:
                result = await asyncio.shield(fut)
            except asyncio.CancelledError:
                was_cancelled = True
                # The coroutine was cancelled, but the worker thread in PostgreSQL
                # is still completing. Await the underlying future so the transaction
                # is not orphaned.
                result = await fut
        except (QuotaError, LocalPartitionError, VoucherError) as exc:
            # QuotaError signals a *known* business-logic rejection:
            # delegation not found, status != active, or already expired.
            # These are different from DB connectivity problems.
            msg = str(exc)
            if "not found" in msg.lower():
                self.reason = "authorization_error:delegation_not_found"
                log.error(
                    "DELEGATION NOT FOUND delegation_ref=%s: %s",
                    self.args.delegation_ref, msg,
                )
            elif "not active" in msg.lower() or "revoked" in msg.lower():
                self.reason = "authorization_error:delegation_revoked_or_inactive"
                log.warning(
                    "DELEGATION INACTIVE/REVOKED delegation_ref=%s: %s",
                    self.args.delegation_ref, msg,
                )
            elif "expired" in msg.lower():
                self.reason = "authorization_error:delegation_expired"
                log.warning(
                    "DELEGATION EXPIRED delegation_ref=%s: %s",
                    self.args.delegation_ref, msg,
                )
            else:
                self.reason = f"authorization_error:quota_error:{msg[:80]}"
                log.error(
                    "QUOTA ERROR delegation_ref=%s: %s",
                    self.args.delegation_ref, msg,
                )
            return 0
        except Exception as exc:
            # Unexpected error – DB connection failure, serialization error, etc.
            self.reason = f"authorization_error:unexpected:{type(exc).__name__}"
            log.error(
                "UNEXPECTED AUTHORIZATION ERROR delegation_ref=%s type=%s: %s\n%s",
                self.args.delegation_ref,
                type(exc).__name__,
                exc,
                traceback.format_exc(),
            )
            return 0
        finally:
            self._pending_auth_futures.discard(fut)

        self.authorization_calls += 1
        tx_ref = result.get("transaction_ref")
        if tx_ref:
            self.transaction_refs.append(str(tx_ref))
        latency = float(result.get("latency_ms", 0.0))
        self.authorization_latency_ms.append(latency)
        authorized = max(0, min(count, int(result.get("authorized_bytes", 0))))
        outcome = result.get("outcome", "unknown")
        remaining = result.get("remaining_bytes", "?")

        # Track authorized quota bytes even if caller task was cancelled
        if auth_phase == "upload":
            self.upload_authorized += authorized
        elif auth_phase == "download":
            self.download_authorized += authorized

        if was_cancelled:
            # Re-raise CancelledError to preserve standard cancellation semantics
            raise asyncio.CancelledError()

        if (
            self.args.mechanism == "voucher"
            and authorized == 0
            and result.get("status") == "revoked"
        ):
            self.reason = "authorization_error:voucher_revoked"
            log.warning(
                "VOUCHER REVOKED delegation_ref=%s enforcement_point=%s authorized=0 remaining=%s",
                self.args.delegation_ref,
                self.args.enforcement_point,
                result.get("voucher_remaining_bytes", "?"),
            )
            return 0
        if (
            self.args.mechanism == "exclusive_partition"
            and authorized == 0
            and result.get("status") == "revoked"
        ):
            self.reason = "authorization_error:partition_revoked"
            log.warning(
                "PARTITION REVOKED delegation_ref=%s enforcement_point=%s authorized=0 remaining=%s",
                self.args.delegation_ref,
                self.args.enforcement_point,
                remaining,
            )
            return 0



        if authorized < count:
            if authorized == 0:
                log.warning(
                    "QUOTA EXHAUSTED delegation_ref=%s requested=%d authorized=%d "
                    "remaining=%s outcome=%s latency_ms=%.1f",
                    self.args.delegation_ref, count, authorized,
                    remaining, outcome, latency,
                )
            else:
                log.info(
                    "PARTIAL AUTHORIZATION delegation_ref=%s requested=%d "
                    "authorized=%d remaining=%s outcome=%s latency_ms=%.1f",
                    self.args.delegation_ref, count, authorized,
                    remaining, outcome, latency,
                )
        else:
            log.debug(
                "authorized delegation_ref=%s bytes=%d remaining=%s latency_ms=%.1f",
                self.args.delegation_ref, authorized, remaining, latency,
            )

        return authorized

    async def pump(self, reader, writer, direction):
        try:
            while True:
                data = await asyncio.wait_for(
                    reader.read(CHUNK_SIZE), timeout=90
                )
                if not data:
                    return
                allowed = await self.authorize(len(data), auth_phase=direction)
                if allowed <= 0:
                    if not self.reason.startswith("authorization_error:"):
                        self.reason = "quota_exhausted_or_revoked"
                    return
                # Never forward more bytes than the quota service authorized.
                writer.write(data[:allowed])
                await writer.drain()
                if direction == "upload":
                    self.upload_forwarded += allowed
                else:
                    self.download_forwarded += allowed
                if allowed < len(data):
                    self.reason = "quota_exhausted_partial_chunk"
                    return
        except (asyncio.TimeoutError, ConnectionError, OSError):
            self.reason = "connection_timeout_or_closed"
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def finish(self):
        async with self._finish_lock:
            if self._finished:
                return
            # Wait for any in-flight authorization worker threads to complete
            # so their transaction references are captured before writing the record.
            if self._pending_auth_futures:
                await asyncio.gather(*list(self._pending_auth_futures), return_exceptions=True)
            duration = time.perf_counter() - self.started
            results_file = Path(getattr(self.args, "results_file", RESULTS_FILE))
            results_file.parent.mkdir(parents=True, exist_ok=True)
            closed_at = utc_now()
            record = {
                "session_id": self.session_id,
                "started_at": self.started_at_utc,
                "closed_at": closed_at,
                "mechanism": self.args.mechanism,
                "delegation_ref": self.args.delegation_ref,
                "enforcement_point": self.args.enforcement_point,
                "client_ip": self.client_ip,
                "destination_host": self.destination,
                "upload_forwarded_bytes": self.upload_forwarded,
                "download_forwarded_bytes": self.download_forwarded,
                "total_forwarded_bytes": self.upload_forwarded + self.download_forwarded,
                "upload_authorized_bytes": self.upload_authorized,
                "download_authorized_bytes": self.download_authorized,
                "authorization_calls": self.authorization_calls,
                "transaction_refs": self.transaction_refs,
                "authorization_latency_total_ms": round(sum(self.authorization_latency_ms), 3),
                "authorization_latency_mean_ms": round(
                    sum(self.authorization_latency_ms) / len(self.authorization_latency_ms), 3
                ) if self.authorization_latency_ms else 0,
                "duration_seconds": round(duration, 3),
                "termination_reason": self.reason,
            }
            with results_file.open("a", encoding="utf-8") as file:
                file.write(json.dumps(record) + "\n")
            self._finished = True
            ACTIVE_SESSIONS.pop(self.session_id, None)


async def wait_for_traffic_tasks(tasks):
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

async def send_error(writer, status, message):
    body = (message + "\n").encode()
    writer.write(
        f"HTTP/1.1 {status}\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n".encode() + body
    )
    await writer.drain()


async def tunnel(reader, writer, args, client_ip, host, port):
    """Handle an HTTP CONNECT tunnel (used for HTTPS).

    Pre-flight: authorize a minimal probe before sending 200 so the client
    never receives a tunnel that immediately closes due to quota exhaustion.
    """
    if port not in (80, 443) or not await asyncio.to_thread(destination_is_public, host):
        log.warning(
            "BLOCKED destination=%s:%d client=%s reason=not_permitted",
            host, port, client_ip,
        )
        await send_error(writer, "403 Forbidden", "Destination not permitted")
        writer.close()
        return

    session = GatewaySession(args, client_ip, f"{host}:{port}")

    # ------------------------------------------------------------------
    # Pre-flight quota check: authorize 1 byte to verify the delegation
    # is active and has remaining quota *before* we open a connection and
    # send 200 Connection Established. Pass the session's session_id so
    # the 1-byte pre-flight transaction is directly linked to this session.
    # ------------------------------------------------------------------
    try:
        preflight_allowed = await session.authorize(1, auth_phase="preflight")
        if preflight_allowed <= 0:
            log.warning(
                "HTTPS CONNECT pre-flight REJECTED destination=%s:%d client=%s "
                "delegation_ref=%s reason=%s",
                host, port, client_ip,
                args.delegation_ref, session.reason,
            )
            await send_error(
                writer,
                "509 Bandwidth Limit Exceeded",
                f"Quota exhausted or delegation invalid ({session.reason})",
            )
            writer.close()
            return

        try:
            upstream_reader, upstream_writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=15
            )
        except Exception as exc:
            log.error(
                "UPSTREAM CONNECT FAILED destination=%s:%d client=%s: %s",
                host, port, client_ip, exc,
            )
            session.reason = f"upstream_connect_failed:{type(exc).__name__}"
            await send_error(writer, "502 Bad Gateway", "Could not connect to destination")
            writer.close()
            return

        try:
            log.info(
                "TUNNEL OPEN destination=%s:%d client=%s delegation_ref=%s session_id=%s",
                host, port, client_ip, args.delegation_ref, session.session_id,
            )
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()

            tasks = [
                asyncio.create_task(session.pump(reader, upstream_writer, "upload")),
                asyncio.create_task(session.pump(upstream_reader, writer, "download")),
            ]
            await wait_for_traffic_tasks(tasks)
            log.info(
                "TUNNEL CLOSED destination=%s:%d client=%s upload=%d download=%d "
                "reason=%s",
                host, port, client_ip,
                session.upload_forwarded, session.download_forwarded, session.reason,
            )
        finally:
            try:
                upstream_writer.close()
            except Exception:
                pass
            try:
                writer.close()
            except Exception:
                pass
    finally:
        await session.finish()


async def handle_client(reader, writer, args):
    peer = writer.get_extra_info("peername")
    client_ip = peer[0] if peer else "unknown"

    if client_ip not in args.allow_client:
        log.warning("BLOCKED client=%s reason=ip_not_allowed", client_ip)
        await send_error(writer, "403 Forbidden", "Client IP not allowed")
        writer.close()
        return

    try:
        raw_header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
        if len(raw_header) > 32768:
            await send_error(writer, "431 Request Header Fields Too Large", "Headers too large")
            writer.close()
            return
        lines = raw_header.decode("iso-8859-1").split("\r\n")
        if not lines or not lines[0]:
            raise ValueError("Empty request")
        parts = lines[0].split(" ")
        if len(parts) != 3:
            raise ValueError("Malformed request line")
        method, target, version = parts

        if method.upper() == "CONNECT":
            host, sep, port_text = target.rpartition(":")
            if not sep:
                raise ValueError("CONNECT must specify a port")
            await tunnel(reader, writer, args, client_ip, host.strip("[]"), int(port_text))
            return

        parsed = urlsplit(target)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            await send_error(writer, "400 Bad Request", "Use an absolute HTTP proxy URL")
            writer.close()
            return
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if parsed.scheme == "https":
            await send_error(writer, "400 Bad Request", "Use CONNECT for HTTPS")
            writer.close()
            return
        host = parsed.hostname
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        # Convert proxy absolute-form to origin-form and remove proxy-only headers.
        forwarded_lines = [f"{method} {path} {version}"]
        for line in lines[1:]:
            if not line:
                continue
            if line.lower().startswith("proxy-connection:"):
                continue
            forwarded_lines.append(line)
        forwarded_header = ("\r\n".join(forwarded_lines) + "\r\n\r\n").encode("iso-8859-1")

        if port != 80 or not await asyncio.to_thread(destination_is_public, host):
            log.warning(
                "BLOCKED HTTP destination=%s:%d client=%s reason=not_permitted",
                host, port, client_ip,
            )
            await send_error(writer, "403 Forbidden", "Destination not permitted")
            writer.close()
            return

        session = GatewaySession(args, client_ip, f"{host}:{port}")
        try:
            # Authorize the header bytes before opening any upstream connection
            # so we don't waste a TCP connection when quota is already exhausted.
            allowed = await session.authorize(len(forwarded_header), auth_phase="header")
            if allowed != len(forwarded_header):
                log.warning(
                    "HTTP HEADER QUOTA REJECTED destination=%s:%d client=%s "
                    "delegation_ref=%s header_bytes=%d authorized=%d reason=%s",
                    host, port, client_ip, args.delegation_ref,
                    len(forwarded_header), allowed, session.reason,
                )
                if session.reason == "authorization_error:voucher_revoked":
                    await send_error(writer, "403 Forbidden", "Voucher revoked")
                elif session.reason == "authorization_error:partition_revoked":
                    await send_error(writer, "403 Forbidden", "Partition revoked")
                else:
                    session.reason = "quota_insufficient_for_http_headers"
                    await send_error(writer, "509 Bandwidth Limit Exceeded", "Quota exhausted")
                writer.close()
                return

            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port), timeout=15
                )
            except Exception as exc:
                log.error(
                    "UPSTREAM CONNECT FAILED destination=%s:%d client=%s: %s",
                    host, port, client_ip, exc,
                )
                session.reason = f"upstream_connect_failed:{type(exc).__name__}"
                await send_error(writer, "502 Bad Gateway", "Could not connect to destination")
                writer.close()
                return

            try:
                upstream_writer.write(forwarded_header)
                await upstream_writer.drain()
                session.upload_forwarded += len(forwarded_header)

                tasks = [
                    asyncio.create_task(session.pump(reader, upstream_writer, "upload")),
                    asyncio.create_task(session.pump(upstream_reader, writer, "download")),
                ]
                _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                log.info(
                    "HTTP DONE destination=%s:%d client=%s upload=%d download=%d reason=%s",
                    host, port, client_ip,
                    session.upload_forwarded, session.download_forwarded, session.reason,
                )
            finally:
                try:
                    upstream_writer.close()
                except Exception:
                    pass
                try:
                    writer.close()
                except Exception:
                    pass
        finally:
            await session.finish()

    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError, asyncio.TimeoutError) as exc:
        log.warning("MALFORMED REQUEST client=%s: %s", client_ip, exc)
        try:
            await send_error(writer, "400 Bad Request", "Invalid or incomplete proxy request")
        except Exception:
            pass
        writer.close()
    except Exception as exc:
        log.error(
            "UNEXPECTED HANDLER ERROR client=%s: %s\n%s",
            client_ip, exc, traceback.format_exc(),
        )
        writer.close()


async def main():
    parser = argparse.ArgumentParser(description="Quota-enforced Internet HTTP/HTTPS proxy")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8888)
    parser.add_argument("--delegation-ref", required=True)
    parser.add_argument("--enforcement-point", default="B1")
    parser.add_argument(
        "--mechanism",
        choices=["centralized", "exclusive_partition", "voucher"],
        default="centralized",
        help="Quota authorization mechanism (M1, M2, or M3)",
    )
    parser.add_argument("--allow-client", action="append", required=True,
                        help="Exact phone IP; may be repeated for explicitly allowed clients")
    parser.add_argument(
        "--results-file",
        default=str(RESULTS_FILE),
        help="JSONL session output path (defaults to the historical manual-run path)",
    )
    parser.add_argument("--status-file")
    parser.add_argument("--stop-file")
    parser.add_argument("--management-run-id")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Console log verbosity (default: INFO)",
    )
    args = parser.parse_args()
    if args.mechanism == "voucher":
        args.voucher_ref = os.environ.get("GATEWAY_VOUCHER_REF", "").strip()
        if not args.voucher_ref:
            parser.error("Voucher mode requires GATEWAY_VOUCHER_REF.")

        try:
            validate_voucher_for_gateway(
                args.voucher_ref,
                args.delegation_ref,
                args.enforcement_point,
            )
        except VoucherError as exc:
            parser.error(str(exc))

    logging.getLogger().setLevel(getattr(logging, args.log_level))

    # ------------------------------------------------------------------
    # Startup diagnostics: probe the delegation before accepting traffic
    # so misconfiguration is caught immediately at launch.
    # ------------------------------------------------------------------
    log.info("Central quota proxy starting on %s:%d", args.host, args.port)
    log.info("Delegation ref : %s", args.delegation_ref)
    log.info("Enforcement pt : %s", args.enforcement_point)
    log.info("Allowed clients: %s", ", ".join(args.allow_client))
    log.info("Only public destinations on ports 80 and 443 are permitted.")

    try:
        from quota_service import authorize_consumption as _probe_fn
        import psycopg as _psycopg
        from db import get_connection as _get_conn
        with _get_conn() as _conn:
            with _conn.cursor() as _cur:
                _cur.execute(
                    """
                    SELECT status, allocated_quota_bytes, consumed_quota_bytes,
                           allocated_quota_bytes - consumed_quota_bytes AS remaining,
                           expires_at, expires_at > NOW() AS not_expired
                    FROM delegations
                    WHERE delegation_ref = %s
                    """,
                    (args.delegation_ref,),
                )
                _row = _cur.fetchone()
        if _row is None:
            log.error(
                "STARTUP CHECK FAILED: delegation_ref=%s NOT FOUND in database.",
                args.delegation_ref,
            )
        else:
            _status, _alloc, _consumed, _remaining, _expires, _not_expired = _row
            log.info(
                "DELEGATION STATUS: status=%s allocated=%d consumed=%d "
                "remaining=%d expires=%s valid=%s",
                _status, _alloc, _consumed, _remaining, _expires, _not_expired,
            )
            if _status != "active":
                log.error(
                    "STARTUP WARNING: delegation is %s – traffic will be REJECTED.",
                    _status,
                )
            elif not _not_expired:
                log.error(
                    "STARTUP WARNING: delegation EXPIRED at %s – "
                    "traffic will be REJECTED.", _expires,
                )
            elif _remaining <= 0:
                log.error(
                    "STARTUP WARNING: delegation has ZERO remaining quota – "
                    "traffic will be REJECTED immediately. "
                    "Create a new delegation with more quota.",
                )
            else:
                log.info(
                    "DELEGATION OK – %.2f MB remaining, proxy ready.",
                    _remaining / 1_000_000,
                )
    except Exception as _exc:
        log.error(
            "STARTUP CHECK: could not probe delegation: %s", _exc,
        )

    client_tasks = set()

    def accept_client(reader, writer):
        task = asyncio.create_task(handle_client(reader, writer, args))
        client_tasks.add(task)
        task.add_done_callback(client_tasks.discard)

    server = await asyncio.start_server(
        accept_client, args.host, args.port
    )
    status_task = None
    serve_task = None
    try:
        if args.status_file:
            status_task = asyncio.create_task(
                publish_status(args, "running")
            )
        serve_task = asyncio.create_task(server.serve_forever())

        while not serve_task.done():
            # A failed heartbeat must never go unnoticed while the listener
            # remains open: surface it in logs and restart the publisher.
            if status_task is not None and status_task.done():
                try:
                    status_task.result()
                except asyncio.CancelledError:
                    log.error("Gateway heartbeat task was unexpectedly cancelled")
                except Exception:
                    log.exception("Gateway heartbeat task crashed; restarting")
                status_task = asyncio.create_task(publish_status(args, "running"))
            if _stop_requested(args):
                if args.status_file:
                    write_status_snapshot(args, "stopping")
                break
            await asyncio.sleep(0.2)
        if serve_task.done():
            await serve_task
    finally:
        server.close()

        if serve_task and not serve_task.done():
            serve_task.cancel()
            await asyncio.gather(serve_task, return_exceptions=True)

        remaining_clients = tuple(client_tasks)
        for task in remaining_clients:
            if not task.done() and not task.cancelling():
                task.cancel()
        if remaining_clients:
            await asyncio.gather(*remaining_clients, return_exceptions=True)

        await server.wait_closed()

        if status_task:
            status_task.cancel()
            await asyncio.gather(status_task, return_exceptions=True)

        if args.status_file:
            write_status_snapshot(args, "stopped")

def _session_status(session):
    return {
        "session_id": session.session_id,
        "client_ip": session.client_ip,
        "destination_host": session.destination,
        "started_at": session.started_at_utc,
        "upload_forwarded_bytes": session.upload_forwarded,
        "download_forwarded_bytes": session.download_forwarded,
        "upload_authorized_bytes": session.upload_authorized,
        "download_authorized_bytes": session.download_authorized,
        "authorization_calls": session.authorization_calls,
        "termination_reason": session.reason,
    }


def write_status_snapshot(args, state):
    if not args.status_file:
        return

    status_path = Path(args.status_file)
    status_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "state": state,
        "process_id": os.getpid(),
        "run_id": args.management_run_id,
        "updated_at": utc_now(),
        "configuration": {
            "host": args.host,
            "port": args.port,
            "delegation_ref": args.delegation_ref,
            "enforcement_point": args.enforcement_point,
            "client_ip": args.allow_client[0],
            "mechanism": {
                "centralized": "M1",
                "exclusive_partition": "M2",
                "voucher": "M3",
            }[args.mechanism],
        },
        "active_sessions": [
            _session_status(session)
            for session in ACTIVE_SESSIONS.values()
        ],
    }
    # On Windows, antivirus, indexing, or a concurrent status reader can
    # temporarily prevent os.replace(). Retry rather than killing the
    # heartbeat task on the first transient sharing violation.
    temporary_path = status_path.with_suffix(".tmp")
    serialized = json.dumps(payload)
    for attempt in range(5):
        try:
            temporary_path.write_text(serialized, encoding="utf-8")
            temporary_path.replace(status_path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))


async def publish_status(args, initial_state):
    state = initial_state
    consecutive_errors = 0
    while True:
        try:
            write_status_snapshot(args, state)
            if consecutive_errors:
                log.info("Gateway status heartbeat recovered after %d write errors", consecutive_errors)
            consecutive_errors = 0
            state = "running"
        except OSError:
            consecutive_errors += 1
            log.exception("Gateway status heartbeat write failed (attempt %d); will retry", consecutive_errors)
        await asyncio.sleep(0.5)


def _stop_requested(args):
    if not args.stop_file or not args.management_run_id:
        return False
    try:
        with Path(args.stop_file).open("r", encoding="utf-8") as stop_file:
            request = json.load(stop_file)
    except (OSError, json.JSONDecodeError):
        return False
    return request.get("run_id") == args.management_run_id


if __name__ == "__main__":
    asyncio.run(main())
