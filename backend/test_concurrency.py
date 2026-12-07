import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests


BASE_URL = "http://127.0.0.1:8000"


def post_json(path, payload):
    response = requests.post(
        f"{BASE_URL}{path}",
        json=payload,
        timeout=30,
    )
    if not response.ok:
        raise RuntimeError(
            f"POST {path} failed with HTTP {response.status_code}: "
            f"{response.text}"
        )
    return response.json()


def run_concurrency_test():
    unique_id = uuid.uuid4().hex[:12]
    owner_id = f"concurrency_owner_{unique_id}"
    delegatee_id = f"concurrency_user_{unique_id}"

    print("1. Creating a fresh quota account...")
    account = post_json(
        "/accounts",
        {
            "owner_id": owner_id,
            "initial_quota_gb": 1.0,
        },
    )
    print("Account created:", account)

    print("2. Creating a fresh 1 GB delegation...")
    delegation = post_json(
        "/delegations",
        {
            "delegator_id": owner_id,
            "delegatee_id": delegatee_id,
            "quota_gb": 1.0,
            "duration_hours": 24,
        },
    )
    delegation_ref = delegation["delegation_ref"]
    print("Delegation reference:", delegation_ref)

    barrier = threading.Barrier(2)

    def consume(enforcement_point):
        barrier.wait(timeout=10)
        response = requests.post(
            f"{BASE_URL}/consumption",
            json={
                "delegation_ref": delegation_ref,
                "requested_gb": 0.8,
                "enforcement_point": enforcement_point,
            },
            timeout=30,
        )
        return {
            "enforcement_point": enforcement_point,
            "http_status": response.status_code,
            "response": response.json(),
        }

    print("3. Sending two simultaneous 0.8 GB requests...")
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(consume, "B1"),
            executor.submit(consume, "B2"),
        ]
        results = [future.result() for future in futures]

    for result in results:
        print(result)

    if any(result["http_status"] != 200 for result in results):
        raise AssertionError("At least one consumption request failed.")

    total_authorized = sum(
        result["response"]["authorized_bytes"]
        for result in results
    )
    quota_bytes = 1_000_000_000

    print(f"Total authorized: {total_authorized:,} bytes")
    print(f"Delegated quota:  {quota_bytes:,} bytes")

    assert total_authorized <= quota_bytes, (
        "Quota overshoot detected: more bytes were authorized "
        "than the delegated quota."
    )

    assert total_authorized == quota_bytes, (
        "Expected the two requests together to consume the full 1 GB quota."
    )

    print("PASS: Concurrent requests did not exceed the delegated quota.")
    print("PASS: Total authorization equals exactly 1 GB.")


if __name__ == "__main__":
    try:
        requests.get(f"{BASE_URL}/health", timeout=5).raise_for_status()
    except requests.RequestException as exc:
        raise SystemExit(
            "Backend is not reachable. Start it with "
            "'python -m uvicorn main:app --reload' first."
        ) from exc

    run_concurrency_test()
