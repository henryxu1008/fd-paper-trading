"""Reconcile one short, offline CI run. Never read a deployment file or grant approval."""
import argparse
import json
from dataclasses import asdict
from math import isfinite
from pathlib import Path
from time import time

from exchange_batch import batch_id, same
from exchange_capacity import PROFILES, acceptance, validate, verify_ladder
from exchange_release import Drill, GateError, evaluate, require
from exchange_resilience import VENUE, checkout_revision
from fd_paper_trading.paper_exchange.acceptance import read

PROBES = {"capacity": "smoke", "mixed": "mixed", "cluster": "cluster", "arrival": "arrival"}
KERNELS = ("matching_100", "book_projection_100", "risk_portfolio_100", "risk_stress_100",
           "reference_windows_16x96", "copy_contract_marks_8")
# Recorded under Ubuntu, 4 visible CPUs, PostgreSQL 17.2. Descriptive, not a hardware-independent SLO.
REFERENCE = {
    "revision": "2262ff032f98b034b7bc2aa9c719b44bc90da73c", "run": 52520270732,
    "arrival_p95_ms": dict(place=8.85, replay=9.50, lookup=7.36, cancel=5.88, portfolio=5.01),
    "recovery_ms": dict(lease_failover=325, process_restart=2269, restore=2004),
}


def _release(raw, report, revision, batch, now):
    drill = Drill.model_validate(raw)
    require(drill.batch == batch and report["release"] == revision and report["passed"] is True
            and type(report["at"]) is int and report["version"] == drill.version
            and drill.at <= report["at"] <= now, "release_identity")
    computed = evaluate(drill, report["trials"], revision, now)
    require(not computed["failures"] and all(same(report[k], v) for k, v in computed.items()), "release_mismatch")
    return {name: row["measured_ms"] for name, row in computed["metrics"].items()}


def _probe(data, name):
    profile = PROFILES[name]
    require(data["profile"] == name and data["status"] == "passed"
            and same(data["target"], asdict(profile)), "wrong_profile")
    validate(profile, data)
    decision = acceptance(name, data)
    require(decision["passed"] and same(decision, data["acceptance"]), "inconsistent_decision")
    http = data["http"]
    return dict(place_p50_ms=http["latency"]["place"]["p50_ms"],
                place_p99_ms=http["latency"]["place"]["p99_ms"],
                p95_ms={key: row["p95_ms"] for key, row in http["latency"].items()},
                overlap=http["peak_server_order_requests"], command_effects=data["ledger"]["command_effects"],
                wallet_checks=data["ledger"]["wallets"])


def _kernels(data):
    require(type(data["samples"]) is int and data["samples"] >= 20, "kernel_samples")
    result = {}
    for name in KERNELS:
        low, high = (data["workloads"][name][p] for p in ("p50_ms", "p95_ms"))
        require(all(type(x) in (int, float) and isfinite(x) for x in (low, high))
                and 0 < low <= high, "kernel_percentiles")
        result[name] = high
    return result


def _sizing(stage):
    pressure = stage["resources"]
    latency = stage["arrivals"]["scheduled_to_complete"]
    target = stage["target"]
    return dict(rate=target["active"] // target["period_seconds"],
                delivered=stage["arrivals"]["completed"],
                workflow_p95_ms=latency["p95_ms"], workflow_p99_ms=latency["p99_ms"],
                observed_pg_clients=pressure["pg_clients"], max_connections=pressure["max_connections"],
                lock_waiters=pressure["lock_waiters"], queued_checks=pressure["queued_checks"],
                unverified_at_stop=target["enrolled"] - stage["mixed"]["verified_at_stop"],
                reconciliation_ms=stage["mixed"]["drain_ms"],
                private_pending=stage["market"]["private_pending_at_end"],
                private_drain_ms=stage["market"]["private_drain_ms"])


def qualify(folder, revision, batch, now):
    require(batch and revision, "missing_batch")
    records = {}
    for name in ("drill", "release", "kernels", *PROBES, "ladder"):
        data = read(folder / f"exchange-{name}.json")
        require(data.get("source") == VENUE and data.get("scope") == "offline", "wrong_scope")
        if name not in ("release", "drill"):
            require(data.get("batch") == batch and data.get("revision") == revision, "mixed_batch")
        records[name] = data
    metrics = _release(records["drill"], records["release"], revision, batch, now)
    kernels = _kernels(records["kernels"])
    scenarios = {profile: _probe(records[key], profile) for key, profile in PROBES.items()}
    ladder = verify_ladder(records["ladder"], revision, batch)
    environment = records["arrival"]["environment"]
    # Placement slots and private-stream encoding differ between the short profiles.
    # The runner, Python, loop and database image must be the same for comparisons.
    for key in PROBES:
        require(all(same(records[key]["environment"][field], environment[field])
                    for field in ("system", "python", "cpu", "event_loop", "postgres")), "mixed_runners")
    require(records["kernels"]["platform"] == environment["system"]
            and records["kernels"]["python"] == environment["python"]
            and same(environment, records["ladder"]["stages"][0]["environment"]), "mixed_runners")
    curve = [_sizing(stage) for stage in records["ladder"]["stages"]]
    compare = dict(arrival_p95_ms=scenarios["arrival"]["p95_ms"], recovery_ms=metrics)
    delta = {key: {name: round(compare[key][name] - ms, 2) for name, ms in REFERENCE[key].items()}
             for key in compare}
    return dict(version="8.5", scope="offline", source=VENUE, revision=revision, batch=batch, at=now,
                status="passed", site="pending", scaled_load="separate", scenarios=scenarios, ladder=ladder,
                sizing=curve, kernel_p95_ms=kernels, release_ms=metrics, reference=REFERENCE, delta_ms=delta)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        revision = checkout_revision()
        result = qualify(args.folder.resolve(), revision, batch_id(), int(time()))
        require(revision == checkout_revision(), "checkout_changed")
        encoded = json.dumps(result, indent=2, allow_nan=False)
        with args.report.open("x", encoding="utf-8") as stream:
            stream.write(encoded + "\n")
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError, OSError,
            RuntimeError, GateError):
        print("Offline checks held. Verify checkout, batch, raw measurements, budgets and unused output path.")
        return 2
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
