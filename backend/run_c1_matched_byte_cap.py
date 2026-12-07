"""Compare the byte-cap decision using matched C1 authorization paths.

The control elides only the Python min(requested_bytes, remaining_bytes)
decision, or its voucher equivalent. Status checks, SQL guards, storage and
logging remain in place. Both arms use fresh, ample, test-only allowances.
"""
import argparse
import ast
import csv
import hashlib
import importlib
from pathlib import Path
import random
from statistics import median
import sys
from time import perf_counter_ns
from uuid import uuid4

MECHANISMS = ("M1", "M2", "M3")
ARMS = ("normal", "matched_control")
WARMUP = 10
PAIRS = 100
BLOCKS = 5
SEED = 81467
REQUEST_BYTES = 1_000_000
ALLOWANCE_BYTES = 2_000_000_000

SOURCES = {
    "run_c1_comparative_latency": "85b805c8b9c02c1c6590bba79607cb91769110b430de72088a3171162e7720c7",
    "quota_service": "70f12febb1052e4ec6ec2268778b408e40bbaac83e1bfeb7c0ae9166cc17e88e",
    "partition_service": "36e2fb5c0321b011a610a36bfcf9d8fe43eb9a0643b175637b3e8cf414127d2a",
    "local_partition_store": "e31c7634efe62ddbe2a665ccee064d3ab3f76f84f27b7fdff8920bc9fed42ec1",
    "voucher_service": "df835abefc5642dcf8e42d859fadf1e73926c50c3536af23d79d89e7fe01d282",
}

TARGETS = {
    "quota_service": "authorize_consumption",
    "partition_service": "authorize_partition_consumption",
    "local_partition_store": "authorize_local_consumption",
    "voucher_service": "redeem_voucher",
}
REMAINING_KEYS = {
    "M1": "remaining_bytes",
    "M2": "remaining_bytes",
    "M3": "voucher_remaining_bytes",
}


def prepare_controls(backend):
    controls = {}
    for module_name, digest in SOURCES.items():
        path = backend / f"{module_name}.py"
        source = path.read_bytes()
        if hashlib.sha256(source).hexdigest() != digest:
            raise RuntimeError(f"Source differs from the verified revision: {path}")
        if module_name not in TARGETS:
            continue

        function_name = TARGETS[module_name]
        tree = ast.parse(source, filename=str(path))
        function, = (node for node in tree.body
                     if isinstance(node, ast.FunctionDef) and node.name == function_name)
        if module_name != "partition_service":
            matches = [node for node in ast.walk(function)
                       if isinstance(node, ast.Assign)
                       and len(node.targets) == 1
                       and isinstance(node.targets[0], ast.Name)
                       and node.targets[0].id == "authorized_bytes"
                       and isinstance(node.value, ast.Call)
                       and isinstance(node.value.func, ast.Name)
                       and node.value.func.id == "min"
                       and len(node.value.args) == 2
                       and isinstance(node.value.args[0], ast.Name)
                       and node.value.args[0].id == "requested_bytes"
                       and isinstance(node.value.args[1], ast.Name)
                       and node.value.args[1].id == "remaining_bytes"
                       and not node.value.keywords]
            if len(matches) != 1:
                raise RuntimeError(f"Expected one byte-cap decision in {function_name}")
            matches[0].value = matches[0].value.args[0]
        unit = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
        controls[module_name] = compile(unit, str(path), "exec")
    return controls


def make_control(module_name, code, overrides=None):
    module = importlib.import_module(module_name)
    namespace = vars(module).copy()
    namespace.update(overrides or {})
    exec(code, namespace)
    return namespace[TARGETS[module_name]]


def run(backend, controls):
    sys.path.insert(0, str(backend))
    c1 = importlib.import_module("run_c1_comparative_latency")
    if c1.MB != REQUEST_BYTES or (WARMUP + PAIRS) * REQUEST_BYTES >= ALLOWANCE_BYTES:
        raise RuntimeError("The matched workload must remain below its test allowance.")

    local_control = make_control("local_partition_store", controls["local_partition_store"])
    control = {
        "M1": make_control("quota_service", controls["quota_service"]),
        "M2": make_control("partition_service", controls["partition_service"],
                           {"authorize_local_consumption": local_control}),
        "M3": make_control("voucher_service", controls["voucher_service"]),
    }
    normal = {
        "M1": c1.authorize_consumption,
        "M2": c1.authorize_partition_consumption,
        "M3": c1.redeem_voucher,
    }
    rng = random.Random(SEED)
    run_id = uuid4().hex[:12]
    destination = backend.parent / "experiments" / "results" / f"C1_matched_byte_cap_{run_id}.csv"
    all_deltas = {mechanism: [] for mechanism in MECHANISMS}
    print(f"Writing {destination}", flush=True)

    with destination.open("x", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(("run_id", "block", "mechanism", "pair", "phase", "arm",
                         "position", "elapsed_ns", "authorized_bytes", "remaining_bytes"))
        for block in range(1, BLOCKS + 1):
            configs = {}
            for mechanism in MECHANISMS:
                for arm in ARMS:
                    c1.RUN_ID = f"matched-{run_id}-{block}-{arm}"
                    ref, point, voucher = c1.setup(mechanism)
                    id_key = "voucher_ref" if mechanism == "M3" else "delegation_ref"
                    configs[mechanism, arm] = {
                        id_key: voucher if mechanism == "M3" else ref,
                        "enforcement_point": point,
                        "requested_bytes": REQUEST_BYTES,
                    }
            for pair in range(1, WARMUP + PAIRS + 1):
                mechanism_order = list(MECHANISMS)
                rng.shuffle(mechanism_order)
                phase = "warmup" if pair <= WARMUP else "measured"
                expected_remaining = ALLOWANCE_BYTES - pair * REQUEST_BYTES
                for mechanism in mechanism_order:
                    arm_order = list(ARMS)
                    rng.shuffle(arm_order)
                    measured = {}
                    for position, arm in enumerate(arm_order, start=1):
                        function = normal[mechanism] if arm == "normal" else control[mechanism]
                        kwargs = configs[mechanism, arm]
                        started = perf_counter_ns()
                        result = function(**kwargs)
                        elapsed = perf_counter_ns() - started
                        authorized = result["authorized_bytes"]
                        remaining = result[REMAINING_KEYS[mechanism]]
                        if (result["outcome"], authorized, remaining) != (
                            "approved", REQUEST_BYTES, expected_remaining
                        ):
                            raise RuntimeError(f"Unexpected outcome for {mechanism}/{arm}: {result}")
                        measured[arm] = elapsed
                        writer.writerow((run_id, block, mechanism, pair, phase, arm,
                                         position, elapsed, authorized, remaining))
                    if phase == "measured":
                        all_deltas[mechanism].append(measured["normal"] - measured["matched_control"])
            handle.flush()
            print(f"Completed block {block}/{BLOCKS}", flush=True)

    for mechanism, deltas in all_deltas.items():
        print(f"{mechanism}: {len(deltas)} measured pairs, "
              f"median paired difference {median(deltas) / 1_000:.3f} us")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args()
    backend = args.repo.resolve() / "backend"
    controls = prepare_controls(backend)
    if args.check:
        print("PASS: all five source hashes matched and matched controls compiled.")
        return
    run(backend, controls)


if __name__ == "__main__":
    main()
