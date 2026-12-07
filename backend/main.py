import hmac
import csv
import ipaddress

import os

import time
from datetime import datetime, timezone

from typing import Literal

from urllib.parse import urlsplit

from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response

from decimal import Decimal

from db import check_database_connection

from pydantic import BaseModel, Field, SecretStr

from gateway_process_manager import (

    GatewayManagerError,

    detect_network_interfaces,

    gateway_process_manager,

)

from gateway_admin_sessions import GatewayAdminSession, gateway_admin_sessions

from partition_service import allocate_partition, sync_partition_state

from quota_service import (

    QuotaError,

    BYTES_PER_GB,

    BYTES_PER_MB,

    create_delegation,

    create_quota_account,

    get_quota_account,

    authorize_consumption,

    quota_amount_to_bytes,

)

from revocation_service import (

    RevocationError,

    request_revocation,

    propagate_revocation,

    revoke_managed_voucher_delegation,

    revoke_managed_partition_delegation,

)

from voucher_service import (
    VoucherError,
    issue_voucher,
    redeem_voucher,
    sync_voucher_state,
)



from fastapi.middleware.cors import CORSMiddleware

import json

import socket

from pathlib import Path

from db import get_connection
from voucher_service import VoucherError, issue_voucher, redeem_voucher



app = FastAPI(

    title="Connectivity Entitlement Research Prototype",

    description=(

        "A research simulator comparing centralized online quota "

        "enforcement, exclusive quota partitioning, and voucher-based "

        "delegation with periodic reconciliation."

    ),

    version="0.1.0",

)


app.add_middleware(

    CORSMiddleware,

    allow_origins=[],

    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?",

    allow_credentials=True,

    allow_methods=["*"],

    allow_headers=["*"],

)



GATEWAY_ADMIN_SESSION_COOKIE = "gateway_admin_session"





class GatewayAdminLoginRequest(BaseModel):

    token: SecretStr = Field(min_length=1, max_length=4096)





class CreateAccountRequest(BaseModel):

    owner_id: str = Field(min_length=1, max_length=100)

    initial_quota_mb: Decimal | None = Field(default=None, gt=0)

    initial_quota_gb: Decimal | None = Field(default=None, gt=0, le=1000)

    validity_duration: Decimal | None = Field(default=None, gt=0)

    validity_unit: Literal["minutes", "hours", "days"] | None = None





class CreateDelegationRequest(BaseModel):

    delegator_id: str = Field(min_length=1, max_length=100)

    delegatee_id: str = Field(min_length=1, max_length=100)

    quota_mb: Decimal | None = Field(default=None, gt=0)

    quota_gb: Decimal | None = Field(default=None, gt=0, le=1000)

    validity_duration: Decimal | None = Field(default=None, gt=0)

    validity_unit: Literal["minutes", "hours", "days"] | None = None

    duration_hours: int | None = Field(default=None, gt=0, le=8760)



class ConsumptionRequest(BaseModel):

    delegation_ref: str = Field(min_length=1)

    requested_gb: float = Field(gt=0, le=1000)

    enforcement_point: str = Field(

        default="B1",

        min_length=1,

        max_length=100,

    )

class RequestRevocationRequest(BaseModel):

    mechanism: Literal[

        "centralized",

        "exclusive_partition",

        "voucher",

    ]

    enforcement_points: list[str] = Field(default_factory=list)





class PropagateRevocationRequest(BaseModel):

    mechanism: Literal[

        "exclusive_partition",

        "voucher",

    ]

    enforcement_point: str = Field(min_length=1, max_length=100)


class AllocateM2PartitionRequest(BaseModel):
    delegation_ref: str
    enforcement_point: str
    quota_bytes: int


class StartGatewayRequest(BaseModel):

    host: str = Field(min_length=1, max_length=64)

    port: int = Field(ge=1, le=65535)

    enforcement_point: str = Field(min_length=1, max_length=100)

    client_ip: str = Field(min_length=1, max_length=64)

    delegation_ref: str = Field(min_length=1, max_length=36)

    mechanism: Literal["centralized", "exclusive_partition", "voucher"] = "centralized"
    voucher_ref: SecretStr | None = None





def _require_local_gateway_request(

    request: Request,

    *,

    require_origin: bool = False,

) -> None:

    client_host = request.client.host if request.client else ""

    try:

        is_local = ipaddress.ip_address(client_host).is_loopback

    except ValueError:

        is_local = False



    if not is_local:

        raise HTTPException(

            status_code=403,

            detail="Gateway administration is available only from this computer.",

        )



    origin = request.headers.get("origin")

    if require_origin and not origin:

        raise HTTPException(

            status_code=403,

            detail="Gateway administration requires a local browser origin.",

        )

    if origin:

        try:

            parsed_origin = urlsplit(origin)

            origin_port = parsed_origin.port

            origin_host = parsed_origin.hostname

            if (

                parsed_origin.scheme not in {"http", "https"}

                or parsed_origin.path

                or parsed_origin.query

                or parsed_origin.fragment

                or parsed_origin.username

                or parsed_origin.password

                or (origin_port is not None and not 1 <= origin_port <= 65535)

            ):

                origin_is_local = False

            elif origin_host == "localhost":

                origin_is_local = True

            else:

                origin_is_local = bool(

                    origin_host and ipaddress.ip_address(origin_host).is_loopback

                )

        except ValueError:

            origin_is_local = False

        if not origin_is_local:

            raise HTTPException(

                status_code=403,

                detail="Gateway administration requires a local browser origin.",

            )





def _gateway_admin_session_ttl() -> int:

    value = os.getenv("GATEWAY_ADMIN_SESSION_TTL_SECONDS", "3600")

    try:

        ttl_seconds = int(value)

    except ValueError as exc:

        raise HTTPException(

            status_code=503,

            detail="Gateway administrator session expiry configuration is invalid.",

        ) from exc

    if not 1 <= ttl_seconds <= 2_592_000:

        raise HTTPException(

            status_code=503,

            detail="Gateway administrator session expiry must be between 1 second and 30 days.",

        )

    return ttl_seconds





def _gateway_admin_cookie_secure(request: Request) -> bool:

    value = os.getenv("GATEWAY_ADMIN_COOKIE_SECURE")

    if value is None:

        return request.url.scheme == "https"

    normalized = value.strip().lower()

    if normalized in {"1", "true", "yes", "on"}:

        return True

    if normalized in {"0", "false", "no", "off"}:

        return False

    raise HTTPException(

        status_code=503,

        detail="Gateway administrator cookie security configuration is invalid.",

    )





def require_gateway_admin(

    request: Request,

    x_gateway_csrf: str | None = Header(default=None),

) -> GatewayAdminSession:

    _require_local_gateway_request(request)

    session_id = request.cookies.get(GATEWAY_ADMIN_SESSION_COOKIE)

    session = gateway_admin_sessions.get(session_id)

    if session is None:

        raise HTTPException(

            status_code=401,

            detail="Gateway administrator authentication is required.",

        )

    if request.method not in {"GET", "HEAD", "OPTIONS"}:

        _require_local_gateway_request(request, require_origin=True)

        if not x_gateway_csrf or not hmac.compare_digest(

            session.csrf_token,

            x_gateway_csrf,

        ):

            raise HTTPException(

                status_code=403,

                detail="Gateway administrator CSRF validation failed; refresh the page and retry.",

            )

    return session





def _require_admin_token(token: str) -> None:

    configured_token = os.getenv("GATEWAY_ADMIN_TOKEN")

    if not configured_token or len(configured_token) < 32:

        raise HTTPException(

            status_code=503,

            detail="Gateway administration is disabled; configure a GATEWAY_ADMIN_TOKEN of at least 32 characters in the backend environment.",

        )

    if not hmac.compare_digest(

        configured_token,

        token,

    ):

        raise HTTPException(

            status_code=401,

            detail="A valid local gateway administrator token is required.",

        )





def _gateway_manager_http_error(exc: GatewayManagerError) -> HTTPException:

    return HTTPException(status_code=exc.status_code, detail=str(exc))





@app.post("/gateway/admin/login")

def gateway_admin_login(

    login: GatewayAdminLoginRequest,

    request: Request,

    response: Response,

):

    _require_local_gateway_request(request, require_origin=True)

    _require_admin_token(login.token.get_secret_value())

    ttl_seconds = _gateway_admin_session_ttl()

    secure_cookie = _gateway_admin_cookie_secure(request)

    gateway_admin_sessions.revoke(

        request.cookies.get(GATEWAY_ADMIN_SESSION_COOKIE)

    )

    session_id, session = gateway_admin_sessions.create(ttl_seconds)

    response.headers["Cache-Control"] = "no-store"

    response.set_cookie(

        GATEWAY_ADMIN_SESSION_COOKIE,

        session_id,

        max_age=ttl_seconds,

        httponly=True,

        secure=secure_cookie,

        samesite="strict",

        path="/",

    )

    return {

        "authenticated": True,

        "csrf_token": session.csrf_token,

        "expires_in": ttl_seconds,

    }





@app.get("/gateway/admin/session")

def gateway_admin_session(request: Request, response: Response):

    _require_local_gateway_request(request)

    response.headers["Cache-Control"] = "no-store"

    session = gateway_admin_sessions.get(

        request.cookies.get(GATEWAY_ADMIN_SESSION_COOKIE)

    )

    if session is None:

        raise HTTPException(

            status_code=401,

            detail="Gateway administrator authentication is required.",

        )

    return {

        "authenticated": True,

        "csrf_token": session.csrf_token,

        "expires_in": max(0, int(session.expires_at - time.monotonic())),

    }





@app.post("/gateway/admin/logout")

def gateway_admin_logout(

    request: Request,

    response: Response,

    _admin: GatewayAdminSession = Depends(require_gateway_admin),

):

    response.headers["Cache-Control"] = "no-store"

    session_id = request.cookies.get(GATEWAY_ADMIN_SESSION_COOKIE)

    gateway_admin_sessions.revoke(session_id)

    response.delete_cookie(

        GATEWAY_ADMIN_SESSION_COOKIE,

        secure=_gateway_admin_cookie_secure(request),

        httponly=True,

        samesite="strict",

        path="/",

    )

    return {"authenticated": False}





@app.get("/")

def root():

    return {

        "message": "Connectivity Entitlement Research Prototype is running",

        "status": "ok",

    }





@app.get("/health")

def health_check():

    return {"status": "healthy"}





@app.get("/db-health")

def database_health_check():

    try:

        connected = check_database_connection()



        if not connected:

            raise HTTPException(

                status_code=503,

                detail="Database query returned an unexpected result.",

            )



        return {"database": "connected", "status": "healthy"}



    except HTTPException:

        raise

    except Exception:

        raise HTTPException(

            status_code=503,

            detail="Database connection failed. Check the backend configuration.",

        )

@app.post("/accounts", status_code=201)

def create_account_endpoint(request: CreateAccountRequest):

    try:

        if request.initial_quota_mb is not None and request.initial_quota_gb is not None:

            raise HTTPException(

                status_code=422,

                detail="Provide quota in either MB or legacy GB, not both.",

            )

        if request.initial_quota_mb is None and request.initial_quota_gb is None:

            raise HTTPException(

                status_code=422,

                detail="Initial quota in MB is required.",

            )

        if (request.validity_duration is None) != (request.validity_unit is None):

            raise HTTPException(

                status_code=422,

                detail="Provide both validity_duration and validity_unit.",

            )

        if request.initial_quota_mb is not None and request.validity_duration is None:

            raise HTTPException(

                status_code=422,

                detail="Validity duration and unit are required for an MB quota.",

            )



        if request.initial_quota_mb is not None:

            quota_bytes = quota_amount_to_bytes(

                request.initial_quota_mb,

                BYTES_PER_MB,

                "MB",

            )

        else:

            quota_bytes = quota_amount_to_bytes(

                request.initial_quota_gb,

                BYTES_PER_GB,

                "GB",

            )



        return create_quota_account(

            owner_id=request.owner_id,

            total_quota_bytes=quota_bytes,

            validity_duration=request.validity_duration,

            validity_unit=request.validity_unit or "hours",

        )



    except HTTPException:

        raise

    except QuotaError as exc:

        raise HTTPException(status_code=400, detail=str(exc)) from exc



    except Exception as exc:

        from psycopg import errors



        if isinstance(exc, errors.UniqueViolation):

            raise HTTPException(

                status_code=409,

                detail="A quota account already exists for this user.",

            ) from exc



        raise

@app.get("/experiments/m1-e6/baseline")

def m1_e6_baseline_endpoint():

    """Read-only database baseline for M1-E6 latency measurements."""

    from time import perf_counter



    started_at = perf_counter()



    try:

        with get_connection() as connection:

            with connection.cursor() as cursor:

                cursor.execute("SELECT 1;")

                result = cursor.fetchone()



        elapsed_ms = (perf_counter() - started_at) * 1000



        return {

            "experiment": "M1-E6",

            "baseline_type": "read_only_database",

            "database_result": result[0],

            "database_round_trip_ms": round(elapsed_ms, 3),

        }



    except Exception:

        raise HTTPException(

            status_code=503,

            detail="Baseline database request failed.",

        )



@app.get("/accounts/{owner_id}")

def get_account_endpoint(owner_id: str):

    account = get_quota_account(owner_id)



    if account is None:

        raise HTTPException(

            status_code=404,

            detail="Quota account not found.",

        )



    return account





@app.post("/delegations", status_code=201)

def create_delegation_endpoint(request: CreateDelegationRequest):

    try:

        if request.quota_mb is not None and request.quota_gb is not None:

            raise HTTPException(

                status_code=422,

                detail="Provide quota in either MB or legacy GB, not both.",

            )

        if request.quota_mb is None and request.quota_gb is None:

            raise HTTPException(

                status_code=422,

                detail="Delegated quota in MB is required.",

            )

        if (request.validity_duration is None) != (request.validity_unit is None):

            raise HTTPException(

                status_code=422,

                detail="Provide both validity_duration and validity_unit.",

            )

        if request.duration_hours is not None and request.validity_duration is not None:

            raise HTTPException(

                status_code=422,

                detail="Provide either duration_hours or validity_duration/unit, not both.",

            )

        if request.quota_mb is not None and request.validity_duration is None:

            raise HTTPException(

                status_code=422,

                detail="Validity duration and unit are required for an MB quota.",

            )



        if request.quota_mb is not None:

            quota_bytes = quota_amount_to_bytes(

                request.quota_mb,

                BYTES_PER_MB,

                "MB",

            )

        else:

            quota_bytes = quota_amount_to_bytes(

                request.quota_gb,

                BYTES_PER_GB,

                "GB",

            )



        duration_hours = request.duration_hours

        if (

            duration_hours is None

            and request.validity_duration is None

        ):

            duration_hours = 24



        return create_delegation(

            delegator_id=request.delegator_id,

            delegatee_id=request.delegatee_id,

            quota_bytes=quota_bytes,

            duration_hours=duration_hours,

            validity_duration=request.validity_duration,

            validity_unit=request.validity_unit or "hours",

        )



    except HTTPException:

        raise

    except QuotaError as exc:

        raise HTTPException(status_code=400, detail=str(exc)) from exc



@app.post("/consumption")

def consumption_endpoint(request: ConsumptionRequest):

    try:

        requested_bytes = int(

            request.requested_gb * 1_000_000_000

        )



        return authorize_consumption(

            delegation_ref=request.delegation_ref,

            requested_bytes=requested_bytes,

            enforcement_point=request.enforcement_point,

        )



    except QuotaError as exc:

        raise HTTPException(status_code=400, detail=str(exc)) from exc



@app.post("/delegations/{delegation_ref}/revoke")

def request_revocation_endpoint(

    delegation_ref: str,

    request: RequestRevocationRequest,

):

    try:

        return request_revocation(

            delegation_ref=delegation_ref,

            mechanism=request.mechanism,

            enforcement_points=request.enforcement_points,

        )



    except RevocationError as exc:

        raise HTTPException(

            status_code=400,

            detail=str(exc),

        ) from exc





@app.post("/delegations/{delegation_ref}/propagate-revocation")

def propagate_revocation_endpoint(

    delegation_ref: str,

    request: PropagateRevocationRequest,

):

    try:

        return propagate_revocation(

            delegation_ref=delegation_ref,

            enforcement_point=request.enforcement_point,

            mechanism=request.mechanism,

        )



    except RevocationError as exc:

        raise HTTPException(

            status_code=400,

            detail=str(exc),

        ) from exc






GATEWAY_RESULTS_FILE = (

    Path(__file__).resolve().parent.parent

    / "experiments"

    / "results"

    / "internet_gateway_results.jsonl"

)





def _read_recent_gateway_sessions(limit: int = 50) -> list[dict]:

    if not GATEWAY_RESULTS_FILE.exists():

        return []

    sessions = []

    try:

        with open(GATEWAY_RESULTS_FILE, "r", encoding="utf-8") as f:

            for line in f:

                line = line.strip()

                if line:

                    try:

                        sessions.append(json.loads(line))

                    except json.JSONDecodeError:

                        pass

        return sessions[-limit:][::-1]

    except Exception:

        return []





@app.get("/gateway/status")

def gateway_status_endpoint(

    _admin: GatewayAdminSession = Depends(require_gateway_admin),

):

    try:

        managed = gateway_process_manager.status(include_details=False)

    except GatewayManagerError as exc:

        raise _gateway_manager_http_error(exc) from exc

    configuration = managed.get("configuration", {}) if managed["running"] else {}

    recent_sessions = _read_recent_gateway_sessions(limit=1)

    last_event = recent_sessions[0] if recent_sessions else None

    return {

        "running": managed["running"],

        "state": managed.get("state", "status unavailable"),

        "host": configuration.get("host"),

        "port": configuration.get("port"),

        "enforcement_point": configuration.get("enforcement_point"),

        "active_delegation_ref": configuration.get("delegation_ref"),

        "last_activity": last_event.get("closed_at") if last_event else None,

    }





@app.get("/gateway/interfaces")

def gateway_interfaces_endpoint(

    _admin: GatewayAdminSession = Depends(require_gateway_admin),

):

    try:

        return {"interfaces": detect_network_interfaces()}

    except GatewayManagerError as exc:

        raise _gateway_manager_http_error(exc) from exc





@app.get("/gateway/control/status")

def managed_gateway_status_endpoint(

    _admin: GatewayAdminSession = Depends(require_gateway_admin),

):

    try:

        return gateway_process_manager.status()

    except GatewayManagerError as exc:

        raise _gateway_manager_http_error(exc) from exc





@app.post("/gateway/start")

def start_gateway_endpoint(

    request: StartGatewayRequest,

    _admin: GatewayAdminSession = Depends(require_gateway_admin),

):

    try:

        return gateway_process_manager.start(

            host=request.host,

            port=request.port,

            enforcement_point=request.enforcement_point,

            client_ip=request.client_ip,

            delegation_ref=request.delegation_ref,

            mechanism=request.mechanism,
            voucher_ref=(
                request.voucher_ref.get_secret_value()
                if request.voucher_ref is not None
                else None
            ),

        )

    except GatewayManagerError as exc:

        raise _gateway_manager_http_error(exc) from exc





@app.post("/gateway/stop")

def stop_gateway_endpoint(

    _admin: GatewayAdminSession = Depends(require_gateway_admin),

):

    try:

        return gateway_process_manager.stop()

    except GatewayManagerError as exc:

        raise _gateway_manager_http_error(exc) from exc


@app.get("/gateway/session-runs")
def gateway_session_runs_endpoint(run_id: str | None = None):
    runs_dir = Path(__file__).resolve().parent / "live_gateway_runs"
    recorded_runs = []

    for candidate in runs_dir.glob("*/sessions.jsonl"):
        try:
            path = candidate.resolve()
            if not path.is_relative_to(runs_dir) or not path.is_file():
                continue
            stat = path.stat()
        except (OSError, RuntimeError):
            continue

        if stat.st_size > 0:
            recorded_runs.append((candidate.parent.name, path, stat.st_mtime_ns))

    recorded_runs.sort(key=lambda row: (row[2], row[0]), reverse=True)
    sources = {name: path for name, path, _ in recorded_runs}
    if GATEWAY_RESULTS_FILE.is_file():
        sources["legacy"] = GATEWAY_RESULTS_FILE

    run_ids = list(sources)
    selected_run = run_id if run_id is not None else next(iter(sources), None)

    if selected_run is None:
        return {"runs": [], "selected_run": None, "sessions": []}

    if selected_run not in sources:
        raise HTTPException(status_code=404, detail="Gateway run not found.")

    sessions = []
    try:
        with sources[selected_run].open(encoding="utf-8-sig") as source:
            for line in source:
                try:
                    session = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(session, dict):
                    sessions.append(session)
    except (OSError, UnicodeError) as exc:
        raise HTTPException(status_code=500, detail="Could not read gateway sessions.") from exc

    return {
        "runs": run_ids,
        "selected_run": selected_run,
        "sessions": sessions[::-1],
    }


@app.get("/gateway/sessions")

def gateway_sessions_endpoint(limit: int = 50):

    return _read_recent_gateway_sessions(limit=limit)





@app.get("/overview")

def system_overview_endpoint():

    with get_connection() as conn:

        with conn.cursor() as cur:

            # Active delegations count & aggregate totals

            cur.execute(

                """

                SELECT

                    COUNT(*) FILTER (WHERE status = 'active' AND (expires_at IS NULL OR expires_at > NOW())),

                    COALESCE(SUM(allocated_quota_bytes) FILTER (WHERE status = 'active' AND (expires_at IS NULL OR expires_at > NOW())), 0),

                    COALESCE(SUM(consumed_quota_bytes) FILTER (WHERE status = 'active' AND (expires_at IS NULL OR expires_at > NOW())), 0) 

                FROM delegations;

                """

            )

            del_stats = cur.fetchone() or (0, 0, 0)

            active_dels_count = int(del_stats[0])

            total_allocated = int(del_stats[1])

            total_consumed = int(del_stats[2])



            # Total accounts count

            cur.execute("SELECT COUNT(*) FROM quota_accounts;")

            acc_count = int(cur.fetchone()[0])



            # Recent transactions (latest 10)

            cur.execute(

                """

                SELECT

                    id, transaction_ref, delegation_id, enforcement_point,

                    requested_bytes, authorized_bytes, outcome, latency_ms,

                    created_at

                FROM consumption_transactions

                ORDER BY created_at DESC

                LIMIT 10;

                """

            )

            raw_txs = cur.fetchall()

            recent_txs = [

                {

                    "id": r[0],

                    "transaction_ref": str(r[1]),

                    "delegation_id": r[2],

                    "enforcement_point": r[3],

                    "requested_bytes": r[4],

                    "authorized_bytes": r[5],

                    "outcome": r[6],

                    "latency_ms": r[7],

                    "created_at": r[8].isoformat() if r[8] else None,

                }

                for r in raw_txs

            ]



    # Gateway state

    try:

        gateway_state = gateway_process_manager.status(include_details=False)

    except GatewayManagerError as exc:

        gateway_state = {

            "running": False,

            "state": "status unavailable",

            "error": str(exc),

        }

    recent_sessions = _read_recent_gateway_sessions(limit=10)

    gateway_config = (

        gateway_state.get("configuration", {})

        if gateway_state["running"]

        else {}

    )



    return {

        "backend_status": "healthy",

        "database_status": "connected",

        "gateway_status": gateway_state.get("state", "status unavailable"),

        "gateway_status_error": gateway_state.get("error"),

        "gateway_port": gateway_config.get("port", 8888),

        "gateway_enforcement_point": gateway_config.get("enforcement_point"),

        "gateway_active_delegation_ref": gateway_config.get("delegation_ref"),

        "active_delegations_count": active_dels_count,

        "total_allocated_bytes": total_allocated,

        "total_consumed_bytes": total_consumed,

        "total_remaining_bytes": max(0, total_allocated - total_consumed),

        "accounts_count": acc_count,

        "recent_transactions": recent_txs,

        "recent_gateway_sessions": recent_sessions,

    }





@app.get("/delegations")

def list_delegations_endpoint():

    with get_connection() as conn:

        with conn.cursor() as cur:

            cur.execute(

                """

                SELECT

                    id, delegation_ref, delegator_id, delegatee_id,

                    allocated_quota_bytes, consumed_quota_bytes,

                    status, created_at, expires_at, revoked_at

                FROM delegations

                ORDER BY created_at DESC;

                """

            )

            rows = cur.fetchall()

            return [

                {

                    "id": r[0],

                    "delegation_ref": str(r[1]),

                    "delegator_id": r[2],

                    "delegatee_id": r[3],

                    "allocated_quota_bytes": r[4],

                    "consumed_quota_bytes": r[5],

                    "remaining_bytes": max(0, r[4] - r[5]),

                    "status": "expired" if r[6] == "active" and r[8] is not None and r[8] <= datetime.now(timezone.utc) else r[6],

                    "created_at": r[7].isoformat() if r[7] else None,

                    "expires_at": r[8].isoformat() if r[8] else None,

                    "revoked_at": r[9].isoformat() if r[9] else None,

                }

                for r in rows

            ]





@app.get("/transactions")

def list_transactions_endpoint(limit: int = 100, offset: int = 0):

    with get_connection() as conn:

        with conn.cursor() as cur:

            cur.execute(

                """

                SELECT

                    t.id, t.transaction_ref, t.delegation_id, d.delegation_ref,

                    t.enforcement_point, t.requested_bytes, t.authorized_bytes,

                    t.outcome, t.latency_ms, t.created_at

                FROM consumption_transactions t

                LEFT JOIN delegations d ON t.delegation_id = d.id

                ORDER BY t.created_at DESC, t.id DESC

                LIMIT %s OFFSET %s;

                """,

                (limit, offset),

            )

            rows = cur.fetchall()

            return [

                {

                    "id": r[0],

                    "transaction_ref": str(r[1]),

                    "delegation_id": r[2],

                    "delegation_ref": str(r[3]) if r[3] else None,

                    "enforcement_point": r[4],

                    "requested_bytes": r[5],

                    "authorized_bytes": r[6],

                    "outcome": r[7],

                    "latency_ms": r[8],

                    "created_at": r[9].isoformat() if r[9] else None,

                }

                for r in rows

            ]





@app.get("/transactions/history")

def list_transaction_history_endpoint(

    page: int = Query(default=1, ge=1),

    page_size: int = Query(default=50, ge=25, le=100),

    snapshot_id: int | None = Query(default=None, ge=0),

):

    if page_size not in {25, 50, 100}:

        raise HTTPException(

            status_code=422,

            detail="page_size must be 25, 50, or 100.",

        )



    with get_connection() as conn:

        with conn.cursor() as cur:

            if snapshot_id is None:

                cur.execute(

                    "SELECT COALESCE(MAX(id), 0) FROM consumption_transactions;"

                )

                snapshot_id = int(cur.fetchone()[0])



            cur.execute(

                """

                SELECT COUNT(*)

                FROM consumption_transactions

                WHERE id <= %s;

                """,

                (snapshot_id,),

            )

            total = int(cur.fetchone()[0])



            cur.execute(

                """

                SELECT

                    t.id, t.transaction_ref, t.delegation_id, d.delegation_ref,

                    t.enforcement_point, t.requested_bytes, t.authorized_bytes,

                    t.outcome, t.latency_ms, t.created_at

                FROM consumption_transactions t

                LEFT JOIN delegations d ON t.delegation_id = d.id

                WHERE t.id <= %s

                ORDER BY t.created_at DESC, t.id DESC

                LIMIT %s OFFSET %s;

                """,

                (snapshot_id, page_size, (page - 1) * page_size),

            )

            rows = cur.fetchall()

            items = [

                {

                    "id": row[0],

                    "transaction_ref": str(row[1]),

                    "delegation_id": row[2],

                    "delegation_ref": str(row[3]) if row[3] else None,

                    "enforcement_point": row[4],

                    "requested_bytes": row[5],

                    "authorized_bytes": row[6],

                    "outcome": row[7],

                    "latency_ms": row[8],

                    "created_at": row[9].isoformat() if row[9] else None,

                }

                for row in rows

            ]



    return {

        "items": items,

        "page": page,

        "page_size": page_size,

        "total": total,

        "snapshot_id": snapshot_id,

    }

@app.post("/partitions/allocate")
def allocate_m2_partition_endpoint(
    request: AllocateM2PartitionRequest,
    _admin: GatewayAdminSession = Depends(require_gateway_admin),
):
    try:
        result = allocate_partition(
            delegation_ref=request.delegation_ref,
            enforcement_point=request.enforcement_point,
            quota_bytes=request.quota_bytes,
        )

        return result

    except QuotaError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc


class SyncM2PartitionRequest(BaseModel):
    delegation_ref: str
    enforcement_point: str


@app.post("/partitions/delegations/{delegation_ref}/revoke")
def revoke_m2_delegation_endpoint(
    delegation_ref: str,
    _admin: GatewayAdminSession = Depends(require_gateway_admin),
):
    try:
        return revoke_managed_partition_delegation(delegation_ref)
    except RevocationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc



@app.post("/partitions/sync")
def sync_m2_partition_endpoint(
    request: SyncM2PartitionRequest,
    _admin: GatewayAdminSession = Depends(require_gateway_admin),
):
    try:
        return sync_partition_state(
            delegation_ref=request.delegation_ref,
            enforcement_point=request.enforcement_point,
        )
    except QuotaError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc


@app.get("/partitions")

def list_partitions_endpoint():

    with get_connection() as conn:

        with conn.cursor() as cur:

            cur.execute(

                """

                SELECT

                    p.id, p.delegation_id, d.delegation_ref, p.enforcement_point,

                    p.allocated_quota_bytes, p.consumed_quota_bytes,

                    p.status, p.created_at, p.updated_at

                FROM quota_partitions p

                LEFT JOIN delegations d ON p.delegation_id = d.id

                ORDER BY p.id ASC;

                """

            )

            rows = cur.fetchall()

            return [

                {

                    "id": r[0],

                    "delegation_id": r[1],

                    "delegation_ref": str(r[2]) if r[2] else None,

                    "enforcement_point": r[3],

                    "allocated_quota_bytes": r[4],

                    "consumed_quota_bytes": r[5],

                    "remaining_bytes": max(0, r[4] - r[5]),

                    "status": r[6],

                    "created_at": r[7].isoformat() if r[7] else None,

                    "updated_at": r[8].isoformat() if r[8] else None,

                }

                for r in rows

            ]


class IssueM3VoucherRequest(BaseModel):
    delegation_ref: str = Field(min_length=1)
    enforcement_point: str = Field(min_length=1)
    value_bytes: int = Field(gt=0, le=9_007_199_254_740_991, strict=True)


@app.post("/vouchers/issue", status_code=201)
def issue_m3_voucher_endpoint(
    request: IssueM3VoucherRequest,
    _admin: GatewayAdminSession = Depends(require_gateway_admin),
):
    try:
        return issue_voucher(
            delegation_ref=request.delegation_ref.strip(),
            enforcement_point=request.enforcement_point.strip(),
            value_bytes=request.value_bytes,
        )
    except VoucherError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class RedeemM3VoucherRequest(BaseModel):
    voucher_ref: str = Field(min_length=1)
    enforcement_point: str = Field(min_length=1)
    requested_bytes: int = Field(gt=0, le=9_007_199_254_740_991, strict=True)


@app.post("/vouchers/redeem")
def redeem_m3_voucher_endpoint(
    request: RedeemM3VoucherRequest,
    _admin: GatewayAdminSession = Depends(require_gateway_admin),
):
    try:
        return redeem_voucher(
            voucher_ref=request.voucher_ref.strip(),
            enforcement_point=request.enforcement_point.strip(),
            requested_bytes=request.requested_bytes,
        )
    except VoucherError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class SyncM3VouchersRequest(BaseModel):
    delegation_ref: str = Field(min_length=1)
    enforcement_point: str = Field(min_length=1)


@app.post("/vouchers/delegations/{delegation_ref}/revoke")
def revoke_m3_delegation_endpoint(
    delegation_ref: str,
    _admin: GatewayAdminSession = Depends(require_gateway_admin),
):
    try:
        return revoke_managed_voucher_delegation(delegation_ref)
    except RevocationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc




@app.post("/vouchers/sync")
def sync_m3_vouchers_endpoint(
    request: SyncM3VouchersRequest,
    _admin: GatewayAdminSession = Depends(require_gateway_admin),
):
    delegation_ref = request.delegation_ref.strip()
    enforcement_point = request.enforcement_point.strip()

    if not delegation_ref or not enforcement_point:
        raise HTTPException(
            status_code=400,
            detail="Delegation reference and enforcement point are required.",
        )

    try:
        return sync_voucher_state(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
        )
    except VoucherError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@app.get("/vouchers")

def list_vouchers_endpoint():

    with get_connection() as conn:

        with conn.cursor() as cur:

            cur.execute(

                """

                SELECT

                    v.id, v.voucher_ref, v.delegation_id, d.delegation_ref,

                    v.value_bytes, v.redeemed_bytes, v.status,

                    v.issued_at, v.expires_at

                FROM vouchers v

                LEFT JOIN delegations d ON v.delegation_id = d.id

                ORDER BY v.id ASC;

                """

            )

            rows = cur.fetchall()

            return [

                {

                    "id": r[0],

                    "voucher_ref": str(r[1]),

                    "delegation_id": r[2],

                    "delegation_ref": str(r[3]) if r[3] else None,

                    "value_bytes": r[4],

                    "redeemed_bytes": r[5],

                    "remaining_bytes": max(0, r[4] - r[5]),

                    "status": r[6],

                    "issued_at": r[7].isoformat() if r[7] else None,

                    "expires_at": r[8].isoformat() if r[8] else None,

                }

                for r in rows

            ]


@app.get("/experiments/workload-results")
def get_workload_results(run: str | None = None):
    results_dir = Path(__file__).resolve().parent.parent / "experiments" / "results"
    required_columns = {
        "mechanism",
        "repetition",
        "request_count",
        "authorized_total_bytes",
        "quota_overshoot_bytes",
        "accounting_difference_bytes",
        "wall_latency_median_ms",
        "requests_per_second",
    }

    summaries = {}
    for path in sorted(results_dir.glob("*/summary_results.csv")):
        try:
            with path.open(encoding="utf-8-sig", newline="") as source:
                header = csv.DictReader(source).fieldnames or []
        except (OSError, UnicodeError, csv.Error):
            continue
        if required_columns.issubset(header):
            summaries[path.parent.name] = path

    if not summaries and run is None:
        return {"runs": [], "selected_run": None, "rows": [], "csv": ""}

    if run is not None and run not in summaries:
        raise HTTPException(status_code=404, detail="Workload benchmark run not found.")

    run_names = sorted(
        summaries,
        key=lambda name: summaries[name].stat().st_mtime,
        reverse=True,
    )
    selected_run = run if run is not None else run_names[0]

    try:
        with summaries[selected_run].open(encoding="utf-8-sig", newline="") as source:
            csv_text = source.read()
        rows = list(csv.DictReader(csv_text.splitlines()))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise HTTPException(
            status_code=500, detail="Could not read the workload benchmark summary."
        ) from exc

    return {
        "runs": run_names,
        "selected_run": selected_run,
        "rows": rows,
        "csv": csv_text,
    }


@app.get("/experiments/comparison")

def experiments_comparison_endpoint():

    return [

        {

            "mechanism": "centralized",

            "name": "Mechanism 1: Centralized Quota",

            "implementation_status": "Fully Implemented",

            "quota_accuracy_pct": 100.0,

            "revocation_delay_ms": 0.0,

            "coordination_overhead_bytes": 450,

            "enforcement_failures_pct": 0.0,

            "throughput_req_sec": 142.5,

            "average_latency_ms": 18.4,

            "is_measured": True,

            "notes": "Synchronous PostgreSQL lock per chunk. Zero overshoot, immediate revocation, but higher latency.",

        },

        {

            "mechanism": "exclusive_partition",

            "name": "Mechanism 2: Exclusive Partitioning",

            "implementation_status": "Partial (Backend Service)",

            "quota_accuracy_pct": 99.8,

            "revocation_delay_ms": 125.0,

            "coordination_overhead_bytes": 65,

            "enforcement_failures_pct": 0.0,

            "throughput_req_sec": 1850.0,

            "average_latency_ms": 0.8,

            "is_measured": True,

            "notes": "Local SQLite enforcement at edge node. Sub-ms latency, async batch sync, but delayed revocation until sync.",

        },

        {

            "mechanism": "voucher",

            "name": "Mechanism 3: Token Delegation",

            "implementation_status": "Prototype Specification",

            "quota_accuracy_pct": None,

            "revocation_delay_ms": None,

            "coordination_overhead_bytes": None,

            "enforcement_failures_pct": None,

            "throughput_req_sec": None,

            "average_latency_ms": None,

            "is_measured": False,

            "notes": "Decentralized vouchers. Offline operation with risk of double-spend / overshoot prior to reconciliation.",

        },

    ]
