import concurrent.futures
import urllib.request
import urllib.error
import json
import time
import threading

URL = "http://127.0.0.1:8000/delegations"
OWNER = "m1-e5-concurrent-owner-20261109"

requests = [
    {
        "delegator_id": OWNER,
        "delegatee_id": "m1-e5-concurrent-a-20261109",
        "quota_gb": 0.6,
        "duration_hours": 2
    },
    {
        "delegator_id": OWNER,
        "delegatee_id": "m1-e5-concurrent-b-20261109",
        "quota_gb": 0.6,
        "duration_hours": 2
    }
]

barrier = threading.Barrier(2)

def send_request(body):
    barrier.wait()
    start = time.perf_counter()

    req = urllib.request.Request(
        URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            result = response.read().decode("utf-8")
            return response.status, result, (time.perf_counter() - start) * 1000
    except urllib.error.HTTPError as error:
        result = error.read().decode("utf-8")
        return error.code, result, (time.perf_counter() - start) * 1000
    except Exception as error:
        return "EXCEPTION", repr(error), (time.perf_counter() - start) * 1000

overall_start = time.perf_counter()

with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
    futures = [executor.submit(send_request, body) for body in requests]
    results = [future.result() for future in futures]

print("M1-E5 CONCURRENT DELEGATION TEST")
for index, result in enumerate(results):
    print(f"\nREQUEST {index + 1}")
    print("Delegatee:", requests[index]["delegatee_id"])
    print("HTTP status:", result[0])
    print("Response:", result[1])
    print(f"Latency: {result[2]:.3f} ms")

print(f"\nOverall elapsed time: {(time.perf_counter() - overall_start) * 1000:.3f} ms")
