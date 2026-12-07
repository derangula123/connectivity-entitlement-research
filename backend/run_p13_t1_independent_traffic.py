"""P13-T1: independent client-received traffic accounting.

Run only after reviewing the protocol and starting the isolated
traffic-enforcement service with TRAFFIC_RESULTS_FILE configured.
"""

import csv
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

BACKEND = Path(__file__).resolve().parent
ROOT = BACKEND.parent
RESULTS = ROOT / "experiments" / "results"

load_dotenv(BACKEND / ".env")

from db import get_connection
from quota_service import create_quota_account, create_delegation
from partition_service import allocate_partition, sync_partition_state
from voucher_service import issue_voucher, sync_voucher_state
from p13_traffic_client import measure_transfer

GB = 1_000_000_000
MB = 1_000_000
QUOTA = 2 * GB
PER_POINT_QUOTA = GB
REPETITIONS = 5
POINTS = ("B1", "B2")
MECHANISMS = ("M1", "M2", "M3")
BASE_URL = "http://127.0.0.1:8000"

HISTORICAL = RESULTS / "traffic_transfer_results.jsonl"
HISTORICAL_SHA256 = (
    "84290fe4fe79186b7ca95a31f4e556ed9180bb42023312bcda7c39a090581f97"
)


def sha256_file(path):
    from hashlib import sha256
    return sha256(path.read_bytes()).hexdigest()


def read_consumption(ref):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT allocated_quota_bytes, consumed_quota_bytes, status
                FROM delegations
                WHERE delegation_ref = %s
                """,
                (ref,),
            )
            delegation = cursor.fetchone()

            cursor.execute(
                """
                SELECT COALESCE(SUM(ct.authorized_bytes), 0),
                       COUNT(*)
                FROM consumption_transactions AS ct
                JOIN delegations AS d ON d.id = ct.delegation_id
                WHERE d.delegation_ref = %s
                """,
                (ref,),
            )
            transactions = cursor.fetchone()

    if delegation is None:
        raise RuntimeError(f"Missing delegation: {ref}")

    return {
        "allocated_bytes": int(delegation[0]),
        "central_consumed_bytes": int(delegation[1]),
        "delegation_status": delegation[2],
        "transaction_bytes": int(transactions[0]),
        "transaction_count": int(transactions[1]),
    }


def setup_mechanism(mechanism, run_id):
    owner = f"P13T1-{mechanism}-owner-{run_id}"
    delegatee = f"P13T1-{mechanism}-user-{run_id}"

    create_quota_account(owner, QUOTA)
    delegation = create_delegation(
        owner, delegatee, QUOTA, duration_hours=24
    )
    ref = delegation["delegation_ref"]

    points = {}

    for point in POINTS:
        enforcement_point = f"P13T1-{mechanism}-{point}-{run_id}"
        voucher_ref = None

        if mechanism == "M2":
            allocate_partition(
                ref, enforcement_point, PER_POINT_QUOTA
            )
        elif mechanism == "M3":
            issued = issue_voucher(
                ref, enforcement_point, PER_POINT_QUOTA
            )
            voucher_ref = issued["voucher_ref"]

        points[point] = {
            "enforcement_point": enforcement_point,
            "voucher_ref": voucher_ref,
        }

    return ref, points


def synchronize(mechanism, ref, points):
    results = {}

    for point, config in points.items():
        enforcement_point = config["enforcement_point"]

        if mechanism == "M2":
            results[point] = sync_partition_state(
                ref, enforcement_point
            )
        elif mechanism == "M3":
            results[point] = sync_voucher_state(
                ref, enforcement_point
            )

    return results


def load_server_records(path):
    records = {}

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue

        item = json.loads(line)
        transfer_id = item["transfer_id"]

        if transfer_id in records:
            raise RuntimeError(
                f"Duplicate server transfer ID: {transfer_id}"
            )

        records[transfer_id] = item

    return records


def main():
    run_id = os.environ.get("P13_T1_RUN_ID", "")

    if not re.fullmatch(r"[0-9a-f]{12}", run_id):
        raise RuntimeError(
            "P13_T1_RUN_ID must be exactly 12 lowercase hex characters."
        )

    RESULTS.mkdir(parents=True, exist_ok=True)

    csv_path = RESULTS / f"P13_T1_client_traffic_{run_id}.csv"
    verification_path = (
        RESULTS / f"P13_T1_accounting_verification_{run_id}.txt"
    )
    execution_path = (
        RESULTS / f"P13_T1_execution_log_{run_id}.txt"
    )
    journal_path = (
        RESULTS / f"P13_T1_client_journal_{run_id}.jsonl"
    )
    server_path = (
        RESULTS / f"P13_T1_server_traffic_{run_id}.jsonl"
    )

    expected_server = os.environ.get("TRAFFIC_RESULTS_FILE")

    if not expected_server:
        raise RuntimeError(
            "TRAFFIC_RESULTS_FILE must be configured before execution."
        )

    if Path(expected_server).resolve() != server_path.resolve():
        raise RuntimeError(
            "Server log must match this run's unique filename. "
            f"Expected: {server_path}"
        )

    if any(
        path.exists()
        for path in (
            csv_path,
            verification_path,
            execution_path,
            journal_path,
            server_path,
        )
    ):
        raise RuntimeError("An evidence file already exists.")

    if sha256_file(HISTORICAL) != HISTORICAL_SHA256:
        raise RuntimeError("Historical evidence checksum mismatch.")

    log = [
        f"P13-T1 run: {run_id}",
        f"Started UTC: {datetime.now(timezone.utc).isoformat()}",
        f"Server: {BASE_URL}",
        f"Server log: {server_path}",
    ]

    rows = []
    verification = {}

    # Reserve the isolated journal before creating entitlements.
    with journal_path.open("x", encoding="utf-8"):
        pass

    for mechanism in MECHANISMS:
        ref, points = setup_mechanism(mechanism, run_id)
        log.append(f"{mechanism}: delegation={ref}")

        for point in POINTS:
            config = points[point]

            for repetition in range(1, REPETITIONS + 1):
                measurement = measure_transfer(
                    base_url=BASE_URL,
                    mechanism=mechanism,
                    enforcement_point=config["enforcement_point"],
                    payload_bytes=MB,
                    delegation_ref=ref,
                    voucher_ref=config["voucher_ref"],
                )

                measurement["repetition"] = repetition
                measurement["run_id"] = run_id
                measurement["point"] = point

                rows.append(measurement)

                with journal_path.open("a", encoding="utf-8") as journal:
                    journal.write(
                        json.dumps(measurement, default=str) + "\n"
                    )
                    journal.flush()

                if (
                    measurement["http_status"] != 200
                    or measurement["client_received_bytes"] != MB
                    or measurement["client_error"]
                ):
                    raise RuntimeError(
                        f"Transfer failed: {measurement}"
                    )

        sync_result = synchronize(mechanism, ref, points)
        persisted = read_consumption(ref)

        client_total = sum(
            row["client_received_bytes"]
            for row in rows
            if row["mechanism"] == mechanism
        )

        verification[mechanism] = {
            "delegation_ref": ref,
            "client_received_bytes": client_total,
            "persisted": persisted,
            "synchronization": sync_result,
        }

        log.append(
            f"{mechanism}: client_bytes={client_total}, "
            f"central_bytes={persisted['central_consumed_bytes']}"
        )

    if not server_path.is_file():
        raise RuntimeError("Isolated server evidence file is missing.")

    server_records = load_server_records(server_path)

    for row in rows:
        transfer_id = row["transfer_id"]

        if not transfer_id or transfer_id not in server_records:
            raise RuntimeError(
                f"Missing server record: {transfer_id}"
            )

        server = server_records[transfer_id]

        row["server_authorized_bytes"] = int(
            server["authorized_bytes"]
        )
        row["server_stream_bytes"] = int(
            server["server_stream_bytes"]
        )
        row["server_outcome"] = server["outcome"]

    for mechanism in MECHANISMS:
        matched = [
            row for row in rows
            if row["mechanism"] == mechanism
        ]

        client_bytes = sum(
            row["client_received_bytes"] for row in matched
        )
        server_bytes = sum(
            row["server_stream_bytes"] for row in matched
        )
        authorized_bytes = sum(
            row["server_authorized_bytes"] for row in matched
        )

        persisted = verification[mechanism]["persisted"]

        verification[mechanism].update({
            "server_stream_bytes": server_bytes,
            "server_authorized_bytes": authorized_bytes,
            "client_minus_server_bytes": client_bytes - server_bytes,
            "client_minus_authorized_bytes": (
                client_bytes - authorized_bytes
            ),
            "client_minus_central_bytes": (
                client_bytes - persisted["central_consumed_bytes"]
            ),
            "client_minus_transaction_bytes": (
                client_bytes - persisted["transaction_bytes"]
            ),
            "overshoot_bytes": max(0, client_bytes - QUOTA),
        })

    if len(rows) != 30:
        raise RuntimeError(f"Expected 30 transfers, got {len(rows)}")

    with csv_path.open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=list(rows[0].keys()),
        )
        writer.writeheader()
        writer.writerows(rows)

    verification_path.write_text(
        json.dumps(verification, indent=2, default=str),
        encoding="utf-8",
    )

    log.append(
        f"Completed UTC: {datetime.now(timezone.utc).isoformat()}"
    )
    log.append(f"Transfers: {len(rows)}")
    log.append("Historical evidence unchanged: " + str(
        sha256_file(HISTORICAL) == HISTORICAL_SHA256
    ))

    execution_path.write_text(
        "\n".join(log) + "\n",
        encoding="utf-8",
    )

    print("P13-T1 completed:", run_id)
    print("Transfers:", len(rows))
    print("Client evidence:", csv_path)
    print("Server evidence:", server_path)
    print("Accounting verification:", verification_path)
    print("Execution log:", execution_path)


if __name__ == "__main__":
    main()
