"""Independent HTTP payload-byte measurement for P13-T1."""

import time

import httpx


MECHANISM_NAMES = {
    "M1": "centralized",
    "M2": "exclusive_partition",
    "M3": "voucher",
}


def measure_transfer(
    *,
    base_url: str,
    mechanism: str,
    enforcement_point: str,
    payload_bytes: int,
    delegation_ref: str,
    voucher_ref: str | None = None,
) -> dict:
    """Count bytes received by the HTTP client, not server counters."""

    if mechanism not in MECHANISM_NAMES:
        raise ValueError(f"Unsupported mechanism: {mechanism}")

    if payload_bytes <= 0:
        raise ValueError("payload_bytes must be positive")

    params = {
        "mechanism": MECHANISM_NAMES[mechanism],
        "enforcement_point": enforcement_point,
        "payload_bytes": payload_bytes,
    }

    if mechanism == "M3":
        if not voucher_ref:
            raise ValueError("M3 requires voucher_ref")
        params["voucher_ref"] = voucher_ref
    else:
        if not delegation_ref:
            raise ValueError("M1/M2 require delegation_ref")
        params["delegation_ref"] = delegation_ref

    received_bytes = 0
    received_chunks = 0
    transfer_id = ""
    http_status = None
    error = ""

    started = time.perf_counter()

    try:
        with httpx.Client(
            timeout=httpx.Timeout(120.0),
            trust_env=False,
        ) as client:
            with client.stream(
                "GET",
                base_url.rstrip("/") + "/transfer",
                params=params,
                headers={"Accept-Encoding": "identity"},
            ) as response:

                http_status = response.status_code
                transfer_id = response.headers.get(
                    "X-Transfer-ID", ""
                )

                response.raise_for_status()

                for chunk in response.iter_raw():
                    received_bytes += len(chunk)
                    received_chunks += 1

    except httpx.HTTPError as exc:
        error = f"{type(exc).__name__}: {exc}"

    elapsed_ms = (
        time.perf_counter() - started
    ) * 1000

    return {
        "mechanism": mechanism,
        "enforcement_point": enforcement_point,
        "delegation_ref": delegation_ref,
        "voucher_ref": voucher_ref or "",
        "transfer_id": transfer_id,
        "requested_bytes": payload_bytes,
        "client_received_bytes": received_bytes,
        "client_received_chunks": received_chunks,
        "http_status": http_status,
        "client_duration_ms": round(elapsed_ms, 3),
        "client_error": error,
    }
