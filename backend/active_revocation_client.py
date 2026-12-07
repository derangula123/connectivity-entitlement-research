"""Independent HTTP client for active-consumption revocation experiments."""

import time
from datetime import datetime, timezone
from threading import Event

import httpx


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def receive_transfer(
    *,
    base_url,
    mechanism,
    enforcement_point,
    payload_bytes,
    delegation_ref=None,
    voucher_ref=None,
    delay_ms=10.0,
    active_event=None,
    minimum_active_bytes=65536,
    on_chunk=None,
):
    """Receive HTTP payload and independently measure delivered bytes.

    active_event is signaled only after the specified number of
    application-payload bytes has actually been received by this client.
    """

    if minimum_active_bytes <= 0:
        raise ValueError("minimum_active_bytes must be positive.")

    if payload_bytes < minimum_active_bytes:
        raise ValueError(
            "payload_bytes must be >= minimum_active_bytes."
        )

    if active_event is not None and not isinstance(active_event, type(Event())):
        raise TypeError("active_event must be a threading.Event.")

    params = {
        "mechanism": mechanism,
        "enforcement_point": enforcement_point,
        "payload_bytes": payload_bytes,
        "delay_ms": delay_ms,
    }

    if delegation_ref is not None:
        params["delegation_ref"] = delegation_ref

    if voucher_ref is not None:
        params["voucher_ref"] = voucher_ref

    result = {
        "mechanism": mechanism,
        "enforcement_point": enforcement_point,
        "requested_bytes": payload_bytes,
        "client_received_bytes": 0,
        "client_read_events": 0,
        "first_payload_utc": None,
        "active_threshold_utc": None,
        "last_payload_utc": None,
        "transfer_id": None,
        "http_status": None,
        "started_utc": utc_now(),
        "completed_utc": None,
        "duration_ms": None,
        "error": None,
        "read_events": [],
    }

    started_ns = time.perf_counter_ns()

    try:
        with httpx.Client(
            timeout=httpx.Timeout(120.0),
            trust_env=False,
        ) as client:
            with client.stream(
                "GET",
                base_url.rstrip("/") + "/transfer",
                params=params,
            ) as response:
                result["http_status"] = response.status_code
                result["transfer_id"] = response.headers.get(
                    "X-Transfer-ID"
                )

                response.raise_for_status()

                for chunk in response.iter_raw():
                    if not chunk:
                        continue

                    received_ns = time.perf_counter_ns()
                    received_utc = utc_now()
                    received_bytes = len(chunk)

                    result["client_received_bytes"] += received_bytes
                    result["client_read_events"] += 1

                    if result["first_payload_utc"] is None:
                        result["first_payload_utc"] = received_utc

                    result["last_payload_utc"] = received_utc

                    event = {
                        "read_index": result["client_read_events"],
                        "received_bytes": received_bytes,
                        "cumulative_received_bytes": result[
                            "client_received_bytes"
                        ],
                        "timestamp_utc": received_utc,
                        "elapsed_ms": round(
                            (received_ns - started_ns) / 1_000_000,
                            6,
                        ),
                    }

                    result["read_events"].append(event)

                    if on_chunk is not None:
                        on_chunk(event)

                    if (
                        result["active_threshold_utc"] is None
                        and result["client_received_bytes"]
                        >= minimum_active_bytes
                    ):
                        result["active_threshold_utc"] = received_utc

                        if active_event is not None:
                            active_event.set()

    except Exception as exc:
        result["error"] = (
            f"{type(exc).__name__}: {exc}"
        )

    finally:
        completed_ns = time.perf_counter_ns()
        result["completed_utc"] = utc_now()
        result["duration_ms"] = round(
            (completed_ns - started_ns) / 1_000_000,
            6,
        )

    return result