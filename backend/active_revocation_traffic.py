"""Isolated HTTP traffic service for active-consumption revocation experiments.

This module reuses the existing authorization functions without modifying them.
It records experimental chunk events separately from historical traffic results.
"""

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse

from traffic_enforcement import authorize_chunk
from quota_service import QuotaError
from voucher_service import VoucherError


app = FastAPI(
    title="Active Consumption Revocation Experiment",
    version="1.0.0",
)

CHUNK_SIZE = 64 * 1024
MAX_TRANSFER_BYTES = 100_000_000
DEFAULT_DELAY_MS = 10.0

RESULTS_DIR = (
    Path(__file__).resolve().parent.parent
    / "experiments"
    / "results"
)

LOG_LOCK = Lock()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def record_event(event):
    """Write only to the explicitly configured isolated experiment log."""
    filename = os.environ.get("ACTIVE_REVOCATION_RESULTS_FILE")

    if not filename:
        raise RuntimeError(
            "ACTIVE_REVOCATION_RESULTS_FILE must be configured."
        )

    path = Path(filename).resolve()

    if path.parent != RESULTS_DIR.resolve():
        raise RuntimeError(
            "Experiment evidence must be stored in experiments/results."
        )

    with LOG_LOCK:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event) + "\n")
            handle.flush()


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "service": "active-revocation-experiment",
        "chunk_size": CHUNK_SIZE,
    }


@app.get("/transfer")
def transfer(
    mechanism: str = Query(
        pattern="^(centralized|exclusive_partition|voucher)$"
    ),
    enforcement_point: str = Query(min_length=1, max_length=100),
    payload_bytes: int = Query(gt=0, le=MAX_TRANSFER_BYTES),
    delegation_ref: str | None = None,
    voucher_ref: str | None = None,
    delay_ms: float = Query(
        default=DEFAULT_DELAY_MS,
        ge=0,
        le=100,
    ),
):
    if mechanism in {"centralized", "exclusive_partition"}:
        if not delegation_ref:
            raise HTTPException(
                status_code=422,
                detail="delegation_ref required",
            )

    if mechanism == "voucher" and not voucher_ref:
        raise HTTPException(
            status_code=422,
            detail="voucher_ref required",
        )

    if not os.environ.get("ACTIVE_REVOCATION_RESULTS_FILE"):
        raise HTTPException(
            status_code=503,
            detail="Isolated evidence log is not configured.",
        )

    transfer_id = str(uuid4())

    def stream():
        remaining = payload_bytes
        authorized_total = 0
        streamed_total = 0
        chunk_index = 0
        outcome = "in_progress"
        error = None

        try:
            while remaining > 0:
                requested = min(remaining, CHUNK_SIZE)

                authorization_started_ns = time.perf_counter_ns()
                authorization_started_utc = utc_now()

                authorization_result = None
                authorization_exception = None

                try:
                    result = authorize_chunk(
                        mechanism=mechanism,
                        enforcement_point=enforcement_point,
                        requested_bytes=requested,
                        delegation_ref=delegation_ref,
                        voucher_ref=voucher_ref,
                    )

                    authorized = int(result["authorized_bytes"])
                    authorization_result = {
                        "outcome": result.get("outcome"),
                        "status": result.get("status"),
                    }

                except (QuotaError, VoucherError, ValueError) as exc:
                    authorized = 0
                    authorization_exception = {
                        "type": type(exc).__name__,
                        "message": str(exc),
                    }
                    outcome = "authorization_error"
                    error = str(exc)

                authorization_completed_ns = time.perf_counter_ns()
                authorization_completed_utc = utc_now()

                chunk_index += 1
                authorized_total += authorized

                record_event({
                    "event": "authorization",
                    "transfer_id": transfer_id,
                    "chunk_index": chunk_index,
                    "mechanism": mechanism,
                    "enforcement_point": enforcement_point,
                    "delegation_ref": delegation_ref,
                    "voucher_ref": voucher_ref,
                    "requested_bytes": requested,
                    "authorized_bytes": authorized,
                    "started_utc": authorization_started_utc,
                    "completed_utc": authorization_completed_utc,
                    "duration_ms": round(
                        (
                            authorization_completed_ns
                            - authorization_started_ns
                        ) / 1_000_000,
                        6,
                    ),
                    "outcome": (
                        "authorized" if authorized > 0
                        else "authorization_error"
                        if authorization_exception is not None
                        else "rejected"
                    ),
                    "authorization_result": authorization_result,
                    "authorization_exception": authorization_exception,
                })

                if authorized <= 0:
                    if outcome == "in_progress":
                        outcome = "authorization_rejected"
                    break

                remaining -= authorized

                if delay_ms:
                    time.sleep(delay_ms / 1000)

                data = b"X" * authorized

                record_event({
                    "event": "stream_yield",
                    "transfer_id": transfer_id,
                    "chunk_index": chunk_index,
                    "mechanism": mechanism,
                    "enforcement_point": enforcement_point,
                    "bytes": len(data),
                    "timestamp_utc": utc_now(),
                })

                streamed_total += len(data)
                yield data

                if authorized < requested:
                    outcome = "partially_authorized"
                    break

            if outcome == "in_progress":
                outcome = (
                    "completed"
                    if streamed_total == payload_bytes
                    else "quota_exhausted"
                )

        except GeneratorExit:
            outcome = "client_disconnected"
            raise

        except Exception as exc:
            outcome = "error"
            error = str(exc)
            raise

        finally:
            record_event({
                "event": "transfer_complete",
                "transfer_id": transfer_id,
                "mechanism": mechanism,
                "enforcement_point": enforcement_point,
                "requested_bytes": payload_bytes,
                "authorized_bytes": authorized_total,
                "server_stream_bytes": streamed_total,
                "authorization_calls": chunk_index,
                "outcome": outcome,
                "error": error,
                "timestamp_utc": utc_now(),
            })

    return StreamingResponse(
        stream(),
        media_type="application/octet-stream",
        headers={
            "X-Transfer-ID": transfer_id,
            "Cache-Control": "no-store",
        },
    )