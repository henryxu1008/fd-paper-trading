"""Compare adjacent releases with the same offline burst driver on one runner."""
import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict
from math import isfinite
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from uuid import uuid4

WORKER = __name__ == "__main__" and sys.flags.isolated and sys.argv[1:2] == ["--worker"]
if WORKER:
    # Use the archived application and the candidate's identical load driver.
    sys.path[:0] = [str(Path.cwd() / "src"), str(Path(__file__).resolve().parent)]

import exchange_capacity as capacity
from capacity_ladder import validate_pool
from capacity_workload import require
from exchange_batch import batch_id, same
from exchange_resilience import (
    VENUE, _previous_revision, archived_revision, checkout_revision, drill_env, unpack_candidate, unpack_previous,
)

ORDER = "ABBAAB"
BURST = capacity.PROFILES["burst"]


def worker(path):
    from fd_paper_trading.paper_exchange import migrate

    revision = archived_revision(Path.cwd())
    require(Path(migrate.__file__).resolve().is_relative_to(Path.cwd() / "src"), "wrong application import")
    capacity.configure(BURST)
    result = capacity._trial(BURST, None)
    capacity.publish("burst", revision, result, path)


def measure(directory, path):
    env = drill_env()
    for name in ("GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "FD_EXCHANGE_BATCH"):
        if name in os.environ:
            env[name] = os.environ[name]
    subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker", str(path)],
                   cwd=directory, env=env, check=True, timeout=240, stdout=subprocess.DEVNULL)
    return json.loads(path.read_text(encoding="utf-8"))


def check(report, revision, batch):
    require(report["revision"] == revision and report["batch"] == batch and report["source"] == VENUE
            and report["scope"] == "offline" and report["profile"] == "burst"
            and same(report["target"], asdict(BURST)), "wrong revision, batch or workload")
    capacity.validate(BURST, report)
    validate_pool(report)
    http = report["http"]
    goal = capacity.latency_review(http)
    require(same(report["first_order_goal"], goal), "incorrect first order decision")
    gate = capacity.acceptance("burst", report)
    require(same(gate, report["acceptance"]) and report["status"] == ("passed" if gate["passed"] else "held"),
            "incorrect burst decision")
    require(gate["achieved_rounds"] == BURST.rounds and report["late_rounds"] == 0,
            "incomplete server concurrency or missed cadence")
    metrics = {f"{op}.{key}": sample[key] for op, sample in http["latency"].items() for key in capacity.LATENCY_GOALS}
    metrics.update({f"{phase}.p95_ms": sample["p95_ms"] for phase, sample in http["phases"].items()})
    for name in ("immediate", "rest_cancel"):
        flow = http.get("flows", {}).get(name)
        require(capacity._has_count(flow, BURST.active * BURST.rounds // 2), "incomplete order lifecycle")
        for key, value in capacity._percentiles(flow, "order lifecycle").items():
            metrics[f"{name}.{key}"] = value
    halves = report["process"]["half_bursts"]
    require(len(halves) == BURST.rounds, "missing half-burst timings")
    for i, half in enumerate(halves, 1):
        for key in ("wall_ms", "cpu_ms"):
            metrics[f"round{i}.half.{key}"] = half[key]
    sql = report["sql"]
    require(type(sql["new_connections"]) is int and sql["new_connections"] >= 0, "invalid new connection count")
    metrics.update(sql=sql["statements"], place_sql=sql["per_request"]["place"]["total"],
                   peak_connections=sql["peak_connections"], new_connections=sql["new_connections"],
                   cpu_seconds=report["process_cpu_seconds"], gc_ms=report["process"]["gc_ms"])
    if report["environment"]["system"] == "Linux":
        rss = report["process"]["process_peak_rss_kib"]
        require(type(rss) is int and rss > 0, "invalid Linux peak RSS")
        metrics["process_peak_rss_kib"] = rss
    require(all(type(v) in (float, int) and isfinite(v) and v >= 0 for v in metrics.values()),
            "invalid comparison metric")
    return dict(metrics=metrics, peaks=http["round_peaks"], requests=http["requests"], errors=http["errors"],
                ledger=report["ledger"],
                missed=[key for key, ok in goal["met"].items() if not ok])


def compare(reports, revisions, batch):
    require(batch and revisions["A"] != revisions["B"] and len(reports) == len(ORDER), "incomplete comparison")
    environment = reports[0]["environment"]
    runs = []
    for label, report in zip(ORDER, reports, strict=True):
        require(same(environment, report["environment"]), "different host or configuration")
        runs.append(dict(label=label, **check(report, revisions[label], batch)))
    # The medians describe trends only. Even one missed candidate target stays visible.
    medians = {}
    for key in runs[0]["metrics"]:
        a, b = (median(run["metrics"][key] for run in runs if run["label"] == label) for label in "AB")
        medians[key] = dict(A=a, B=b, delta=round(b - a, 3))
    held = any(run["missed"] for run in runs if run["label"] == "B")
    increases = {op: medians[f"{op}.p95_ms"]["delta"] for op in ("lookup", "replay")
                 if medians[f"{op}.p95_ms"]["delta"] > 0}
    return dict(status="held" if held else "passed", batch=batch, scope="offline", source=VENUE,
                revisions=revisions, environment=environment, target=asdict(BURST),
                goals=capacity.LATENCY_GOALS, runs=runs, medians=medians, read_p95_increases_ms=increases)


def read_warning(result):
    changes = result.get("read_p95_increases_ms")
    if changes:
        return "Higher median P95 (B - A): " + ", ".join(f"{op} {v:+.2f} ms" for op, v in changes.items())


def summary(result):
    lines = [f"## Offline burst comparison · {result['status']}"]
    if result["status"] == "failed":
        lines.append(f"**Invalid measurement** ({result['error']}). See job log and individual reports.")
    else:
        env = result["environment"]
        lines += [f"A {result['revisions']['A']} → B {result['revisions']['B']}", "",
                  f"{env['system']}, Python {env['python']}, {env['cpu']['logical']} logical CPUs, "
                  f"DB pool {env['pool_size']} + {env['max_overflow']}, {env['placement_slots']} placement slots.",
                  "Every run requires 2 × 100 concurrent placements, 900 requests, 300 effects, "
                  "1,000 wallets and zero errors, duplicates or ledger differences.",
                  "First placement targets (ms): " + ", ".join(f"{k} ≤ {v}" for k, v in result["goals"].items()),
                  "", "| Run | Peaks | Place P50 / P95 / P99 (ms) | Missed targets |", "|---|---|---|---|"]
        for i, run in enumerate(result["runs"], 1):
            values = " / ".join(str(run["metrics"][f"place.{k}"]) for k in result["goals"])
            misses = ", ".join(run["missed"]) or "—"
            lines.append(f"| {i}{run['label']} | {run['peaks']} | {values} | {misses} |")
        if warning := read_warning(result):
            lines += ["", f"**{warning}**. Review separately from first placement targets."]
        lines += ["", "All three B runs must meet every target. Positive deltas mean higher values.",
                  "", "| Median across runs | A | B | B − A |", "|---|---:|---:|---:|"]
        for key, row in result["medians"].items():
            lines.append(f"| {key} | {row['A']} | {row['B']} | {row['delta']:+} |")
    return "\n".join(lines) + "\n"


def log_results(result):
    if result["status"] == "failed":
        print(summary(result))
        return
    print(f"Burst {result['status']}, batch={result['batch']}. Latency in ms, P50/P95 (place also P99).")
    for index, run in enumerate(result["runs"], 1):
        values = run["metrics"]
        print(f"{index}{run['label']} peaks={run['peaks']} place={values['place.p50_ms']}/"
              f"{values['place.p95_ms']}/{values['place.p99_ms']} missed={','.join(run['missed']) or '-'}")
    for key in ("A", "B", "delta"):
        values = {name: row[key] for name, row in result["medians"].items()}
        timings = []
        for op in ("place", "replay", "lookup", "cancel", "portfolio", "immediate", "rest_cancel"):
            points = (50, 95, 99) if op == "place" else (50, 95)
            timings.append(op + "=" + "/".join(str(values[f"{op}.p{p}_ms"]) for p in points))
        print(f"Median {key} " + " ".join(timings))
        print(f"Resources {key} " + " ".join(f"{name}={values[name]}" for name in (
            "sql", "place_sql", "peak_connections", "new_connections", "cpu_seconds", "gc_ms",
            "process_peak_rss_kib", "order.admission.p95_ms", "order.prepare.p95_ms", "order.commit.p95_ms"
        ) if name in values))
    first = result["runs"][0]
    print(f"Verified per run: requests={first['requests']} errors={first['errors']} ledger={first['ledger']}")
    prefix = "::warning::" if os.getenv("GITHUB_STEP_SUMMARY") else "Warning: "
    if warning := read_warning(result):
        print(prefix + warning)
    if result["status"] == "held":
        print(prefix + "First placement targets not met in all candidate runs.")


def run(path):
    paths = [path.with_name(f"{path.stem}-{i:02d}-{label}.json") for i, label in enumerate(ORDER, 1)]
    for output in [path, *paths]:
        output.write_text('{"status":"incomplete"}\n', encoding="utf-8")
    if os.getenv("GITHUB_ACTIONS") != "true":
        os.environ["FD_EXCHANGE_BATCH"] = "local-" + uuid4().hex
    batch = batch_id()
    require(batch, "missing comparison batch")
    revisions = dict(A=_previous_revision(), B=checkout_revision())
    with TemporaryDirectory() as folder:
        root = Path(folder)
        unpack_previous(root / "A", revisions["A"])
        unpack_candidate(root / "B", revisions["B"])
        reports = []
        for label, output in zip(ORDER, paths, strict=True):
            print(f"Measuring {output.name} ({revisions[label]})", flush=True)
            reports.append(measure(root / label, output))
        require(checkout_revision() == revisions["B"], "checkout changed during comparison")
    return compare(reports, revisions, batch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    path = parser.parse_args().report.resolve()
    result = dict(status="failed", error="interrupted")
    try:
        result = run(path)
    except Exception as exc:
        result["error"] = type(exc).__name__
        raise
    finally:
        path.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        log_results(result)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
                stream.write(summary(result))


if __name__ == "__main__":
    if WORKER:
        worker(Path(sys.argv[2]))
    else:
        main()
