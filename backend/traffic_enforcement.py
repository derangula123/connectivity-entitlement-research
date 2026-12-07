import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse

from quota_service import QuotaError, authorize_consumption
from partition_service import authorize_partition_consumption
from voucher_service import VoucherError, redeem_voucher


app = FastAPI(
    title="Connectivity Entitlement Traffic Enforcement",
    description="HTTP data transfers with byte-based quota enforcement.",
    version="0.2.0",
)

CHUNK_SIZE = 64 * 1024
MAX_TRANSFER_BYTES = 100_000_000

RESULTS_DIR = (
    Path(__file__).resolve().parent.parent
    / "experiments"
    / "results"
)
RESULTS_FILE = Path(
    os.environ.get("TRAFFIC_RESULTS_FILE")
    or RESULTS_DIR / "traffic_transfer_results.jsonl"
)
LOG_LOCK = Lock()


def record_result(result: dict) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_LOCK:
        with RESULTS_FILE.open("a", encoding="utf-8") as file:
            file.write(json.dumps(result) + "\n")


def authorize_chunk(
    mechanism: str,
    enforcement_point: str,
    requested_bytes: int,
    delegation_ref: str | None,
    voucher_ref: str | None,
) -> dict:
    if mechanism == "centralized":
        if not delegation_ref:
            raise ValueError(
                "delegation_ref is required for centralized enforcement."
            )
        return authorize_consumption(
            delegation_ref=delegation_ref,
            requested_bytes=requested_bytes,
            enforcement_point=enforcement_point,
        )

    if mechanism == "exclusive_partition":
        if not delegation_ref:
            raise ValueError(
                "delegation_ref is required for exclusive_partition."
            )
        return authorize_partition_consumption(
            delegation_ref=delegation_ref,
            enforcement_point=enforcement_point,
            requested_bytes=requested_bytes,
        )

    if mechanism == "voucher":
        if not voucher_ref:
            raise ValueError(
                "voucher_ref is required for voucher enforcement."
            )
        return redeem_voucher(
            voucher_ref=voucher_ref,
            enforcement_point=enforcement_point,
            requested_bytes=requested_bytes,
        )

    raise ValueError(f"Unsupported mechanism: {mechanism}")


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "service": "traffic-enforcement",
        "mechanisms": [
            "centralized",
            "exclusive_partition",
            "voucher",
        ],
    }


@app.get("/transfer")
def transfer(
    mechanism: str = Query(
        default="centralized",
        pattern="^(centralized|exclusive_partition|voucher)$",
    ),
    delegation_ref: str | None = Query(default=None, min_length=1),
    voucher_ref: str | None = Query(default=None, min_length=1),
    enforcement_point: str = Query(default="B1", min_length=1, max_length=100),
    payload_bytes: int = Query(gt=0, le=MAX_TRANSFER_BYTES),
):
    if mechanism in {"centralized", "exclusive_partition"} and not delegation_ref:
        raise HTTPException(
            status_code=422,
            detail="delegation_ref is required for this mechanism.",
        )

    if mechanism == "voucher" and not voucher_ref:
        raise HTTPException(
            status_code=422,
            detail="voucher_ref is required for voucher enforcement.",
        )

    transfer_id = str(uuid4())
    started = time.perf_counter()

    state = {
        "authorized_bytes": 0,
        "server_stream_bytes": 0,
        "authorization_calls": 0,
        "outcome": "in_progress",
        "error": None,
    }

    def stream():
        try:
            remaining = payload_bytes

            while remaining > 0:
                requested_chunk = min(remaining, CHUNK_SIZE)
                state["authorization_calls"] += 1

                try:
                    authorization = authorize_chunk(
                        mechanism=mechanism,
                        enforcement_point=enforcement_point,
                        requested_bytes=requested_chunk,
                        delegation_ref=delegation_ref,
                        voucher_ref=voucher_ref,
                    )
                except (QuotaError, VoucherError, ValueError) as exc:
                    state["outcome"] = "authorization_error"
                    state["error"] = str(exc)
                    break

                authorized = int(authorization["authorized_bytes"])
                state["authorized_bytes"] += authorized

                if authorized <= 0:
                    state["outcome"] = "quota_exhausted"
                    break

                remaining -= authorized

                # Generate exactly the authorized number of payload bytes.
                left_to_send = authorized
                chunk = b"X" * CHUNK_SIZE

                while left_to_send > 0:
                    data = chunk[:min(left_to_send, CHUNK_SIZE)]
                    state["server_stream_bytes"] += len(data)
                    left_to_send -= len(data)
                    yield data

                if authorized < requested_chunk:
                    state["outcome"] = "partially_authorized"
                    break

            if state["outcome"] == "in_progress":
                state["outcome"] = (
                    "completed"
                    if state["server_stream_bytes"] == payload_bytes
                    else "quota_exhausted"
                )

        except GeneratorExit:
            state["outcome"] = "client_disconnected"
            raise
        except Exception as exc:
            state["outcome"] = "error"
            state["error"] = str(exc)
        finally:
            duration_ms = (time.perf_counter() - started) * 1000

            try:
                record_result({
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "transfer_id": transfer_id,
                    "mechanism": mechanism,
                    "delegation_ref": delegation_ref,
                    "voucher_ref": voucher_ref,
                    "enforcement_point": enforcement_point,
                    "requested_bytes": payload_bytes,
                    "authorized_bytes": state["authorized_bytes"],
                    "server_stream_bytes": state["server_stream_bytes"],
                    "authorization_calls": state["authorization_calls"],
                    "duration_ms": round(duration_ms, 3),
                    "outcome": state["outcome"],
                    "error": state["error"],
                })
            except OSError:
                pass

    return StreamingResponse(
        stream(),
        media_type="application/octet-stream",
        headers={
            "X-Transfer-ID": transfer_id,
            "X-Requested-Bytes": str(payload_bytes),
            "X-Quota-Mechanism": mechanism,
            "Cache-Control": "no-store",
        },
    )