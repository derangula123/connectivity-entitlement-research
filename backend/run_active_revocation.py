"""Active-consumption revocation experiment controller.

Run only after explicit approval and successful dry-run validation.
"""

import argparse
import csv
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from uuid import uuid4

from dotenv import load_dotenv

from active_revocation_client import receive_transfer

RESULTS = Path(__file__).resolve().parent.parent / "experiments" / "results"
BASE_URL = "http://127.0.0.1:8001"
GB = 1_000_000_000
PAYLOAD = 100_000_000
MECHANISMS = {
    "M1": "centralized",
    "M2": "exclusive_partition",
    "M3": "voucher",
}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def setup(mechanism, trial_id):
    from quota_service import create_quota_account, create_delegation
    from partition_service import allocate_partition
    from voucher_service import issue_voucher

    owner = f"ACTIVE-REV-{mechanism}-OWNER-{trial_id}"
    delegatee = f"ACTIVE-REV-{mechanism}-USER-{trial_id}"

    create_quota_account(owner, 2 * GB)

    delegation = create_delegation(
        delegator_id=owner,
        delegatee_id=delegatee,
        quota_bytes=2 * GB,
        duration_hours=24,
    )

    ref = str(delegation["delegation_ref"])
    points = {}

    for point in ("B1", "B2"):
        ep = f"AR-{mechanism}-{point}-{trial_id}"
        voucher_ref = None

        if mechanism == "M2":
            allocate_partition(ref, ep, GB)

        elif mechanism == "M3":
            voucher = issue_voucher(ref, ep, GB)
            voucher_ref = str(voucher["voucher_ref"])

        points[point] = {
            "enforcement_point": ep,
            "voucher_ref": voucher_ref,
        }

    return ref, points


def synchronize(mechanism, ref, points):
    from partition_service import sync_partition_state
    from voucher_service import sync_voucher_state

    results = {}

    for point, config in points.items():
        if mechanism == "M2":
            results[point] = sync_partition_state(
                ref, config["enforcement_point"]
            )
        elif mechanism == "M3":
            results[point] = sync_voucher_state(
                ref, config["enforcement_point"]
            )

    return results


def run_trial(mechanism, repetition, run_id, delay_ms):
    from revocation_service import request_revocation, propagate_revocation

    trial_id = f"{run_id}-{mechanism}-{repetition}"
    ref, points = setup(mechanism, trial_id)

    active = {"B1": Event(), "B2": Event()}
    trial = {
        "trial_id": trial_id,
        "mechanism": mechanism,
        "repetition": repetition,
        "delegation_ref": ref,
        "points": points,
        "started_utc": utc_now(),
        "valid_overlap": False,
        "revocation": {},
        "clients": {},
        "synchronization": {},
        "error": None,
    }

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}

        for point, config in points.items():
            futures[point] = pool.submit(
                receive_transfer,
                base_url=BASE_URL,
                mechanism=MECHANISMS[mechanism],
                enforcement_point=config["enforcement_point"],
                payload_bytes=PAYLOAD,
                delegation_ref=ref,
                voucher_ref=config["voucher_ref"],
                delay_ms=delay_ms,
                active_event=active[point],
            )

        deadline = time.monotonic() + 45

        while time.monotonic() < deadline:
            if all(active[p].is_set() for p in ("B1", "B2")):
                break

            if any(f.done() for f in futures.values()):
                break

            time.sleep(0.01)

        overlap = (
            all(active[p].is_set() for p in ("B1", "B2"))
            and all(not f.done() for f in futures.values())
        )

        trial["valid_overlap"] = overlap

        if overlap:
            requested_start = utc_now()

            request_result = request_revocation(
                delegation_ref=ref,
                mechanism=MECHANISMS[mechanism],
                enforcement_points=[
                    points["B1"]["enforcement_point"],
                    points["B2"]["enforcement_point"],
                ],
            )

            trial["revocation"]["request_started_utc"] = requested_start
            trial["revocation"]["request_completed_utc"] = utc_now()
            trial["revocation"]["request_result"] = request_result

            if mechanism in ("M2", "M3"):
                for point in ("B1", "B2"):
                    if point == "B2":
                        time.sleep(10)

                    propagation_start = utc_now()

                    propagation_result = propagate_revocation(
                        delegation_ref=ref,
                        enforcement_point=points[point]["enforcement_point"],
                        mechanism=MECHANISMS[mechanism],
                    )

                    trial["revocation"][point] = {
                        "started_utc": propagation_start,
                        "completed_utc": utc_now(),
                        "result": propagation_result,
                    }

        else:
            trial["error"] = (
                "Both clients did not demonstrate concurrent active traffic."
            )

        for point, future in futures.items():
            trial["clients"][point] = future.result()

    if overlap:
        trial["synchronization"] = synchronize(mechanism, ref, points)

    trial["completed_utc"] = utc_now()
    return trial


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--delay-ms", type=float, default=10.0)
    args = parser.parse_args()

    if args.repetitions < 1:
        parser.error("Repetitions must be positive.")

    if not 0 <= args.delay_ms <= 100:
        parser.error("Delay must be between 0 and 100 ms.")

    load_dotenv(Path(__file__).resolve().parent / ".env")

    RESULTS.mkdir(parents=True, exist_ok=True)

    run_id = uuid4().hex[:12]
    mode = "DRY" if args.dry_run else "MEASURED"

    output = RESULTS / f"active_revocation_{mode}_{run_id}.jsonl"

    print("RUN ID:", run_id)
    print("MODE:", mode)
    print("OUTPUT:", output)

    repetitions = 1 if args.dry_run else args.repetitions

    with output.open("x", encoding="utf-8") as handle:
        for mechanism in MECHANISMS:
            for repetition in range(1, repetitions + 1):
                print(f"Running {mechanism}, repetition {repetition}")

                try:
                    trial = run_trial(
                        mechanism,
                        repetition,
                        run_id,
                        args.delay_ms,
                    )
                except Exception as exc:
                    trial = {
                        "mechanism": mechanism,
                        "repetition": repetition,
                        "error": f"{type(exc).__name__}: {exc}",
                        "completed_utc": utc_now(),
                    }

                handle.write(json.dumps(trial, default=str) + "\n")
                handle.flush()

                print(
                    "Overlap:",
                    trial.get("valid_overlap"),
                    "Error:",
                    trial.get("error"),
                )

                valid = (
                    trial.get("valid_overlap") is True
                    and trial.get("error") is None
                    and set(trial.get("clients", {})) == {"B1", "B2"}
                    and all(
                        client.get("error") is None
                        and client.get("client_received_bytes", 0) >= 65536
                        for client in trial["clients"].values()
                    )
                    and bool(trial.get("revocation", {}).get("request_result"))
                )

                if not valid:
                    print("STOP: Invalid or incomplete trial.")
                    print("Evidence preserved:", output)
                    raise SystemExit(1)

    print("CONTROLLER FINISHED")
    print("Evidence:", output)


if __name__ == "__main__":
    main()