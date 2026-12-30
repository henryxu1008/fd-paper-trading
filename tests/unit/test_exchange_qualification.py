"""Exercise the production readers on a complete set and mismatched offline runs."""
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from test_exchange_capacity import capacity, measurements, rate_stage
from test_exchange_release import NOW, SHA, drill, gate, trials

BATCH = "ci-15-1"


@pytest.fixture
def package(tmp_path, capacity, rate_stage, gate, drill, trials, monkeypatch):
    import exchange_qualification as q

    monkeypatch.setattr(q, "checkout_revision", lambda: SHA)
    monkeypatch.setattr(q, "time", lambda: NOW)
    monkeypatch.setattr(q, "batch_id", lambda: BATCH)

    def save(key, obj):
        (tmp_path / f"exchange-{key}.json").write_text(json.dumps(obj), encoding="utf8")

    drill["batch"] = BATCH
    save("drill", drill)
    evaluated = gate.evaluate(q.Drill.model_validate(drill), trials, SHA, NOW)
    save("release", dict(scope="offline", source=q.VENUE, version="6.0", at=NOW, release=SHA,
                         passed=True, **evaluated))
    binding = dict(scope="offline", source=q.VENUE, revision=SHA, batch=BATCH)
    save("kernels", dict(binding, samples=60, platform="test", python="3.12",
                         workloads=dict.fromkeys(q.KERNELS, dict(p50_ms=1, p95_ms=2))))
    for key, name in q.PROBES.items():
        profile = q.PROFILES[name]
        stage = rate_stage(profile, SHA)
        if not profile.paced:
            stage["http"].update(round_peaks=[profile.active] * profile.rounds,
                                 peak_clients=profile.active, peak_server_order_requests=profile.active)
            stage["sql"].update(inbox_queries=0)
            stage["mixed"]["private_streams"] += profile.extra_tabs
            stage["mixed"]["deltas"] += profile.extra_tabs
        save(key, dict(binding, profile=name, target=asdict(profile), status="passed",
                       acceptance=q.acceptance(name, stage), **stage))
    capacity.run_ladder(SHA, tmp_path / "exchange-ladder.json")
    return q


def test_reports_bind_the_attempt_and_never_promote_to_site(package, tmp_path):
    destination = tmp_path / "summary.json"
    argv = ["--folder", str(tmp_path), "--report", str(destination)]
    assert package.main(argv) == 0
    data = json.loads(destination.read_bytes())
    assert data["site"] == "pending" and data["scaled_load"] == "separate"
    assert data["ladder"]["scheduled"] == 336
    assert [point["delivered"] for point in data["sizing"]] == [48, 96, 192]
    assert not any(point["unverified_at_stop"] for point in data["sizing"])
    assert data["scenarios"]["cluster"]["command_effects"] == 24
    assert data["delta_ms"]["recovery_ms"]["lease_failover"] == 182 - 325
    assert package.main(argv) == 2
    assert json.loads(destination.read_bytes()) == data


@pytest.mark.parametrize("name,key,value", [
    ("release", "metrics.restore.measured_ms", 1), ("release", "at", NOW + 1),
    ("release", "drill.batch", "ci-15-2"), ("drill", "batch", None),
    ("arrival", "http.requests", 0), ("arrival", "ledger.duplicates", False),
    ("arrival", "revision", "a" * 40), ("arrival", "ledger.duplicates", 1),
    ("arrival", "arrivals.dropped", 1), ("mixed", "scope", "target"),
    ("mixed", "mixed.failures", 1), ("capacity", "status", "held"),
    ("capacity", "acceptance.passed", 1), ("capacity", "profile", "mixed"),
    ("kernels", "platform", "other"), ("mixed", "environment.cpu.logical", 2),
    ("kernels", "workloads.reference_windows_16x96.p95_ms", 0),
    ("kernels", "workloads.copy_contract_marks_8.p50_ms", -1),
    ("kernels", "samples", True), ("kernels", "workloads.matching_100.p95_ms", 0),
    ("cluster", "cluster.receipt_reads", 0), ("ladder", "batch", "ci-15-2"),
    ("ladder", "stages", []),
])
def test_short_offline_summary_is_recomputed(package, tmp_path, name, key, value):
    path = tmp_path / f"exchange-{name}.json"
    row = data = json.loads(path.read_bytes())
    *parents, field = key.split(".")
    for k in parents:
        row = row[k]
    row[field] = value
    path.write_text(json.dumps(data), encoding="utf8")
    report = tmp_path / "summary.json"
    assert package.main(["--folder", str(tmp_path), "--report", str(report)]) == 2
    assert not report.exists()


def test_ambiguous_report_is_not_loaded_or_echoed(package, tmp_path, capsys):
    (tmp_path / "exchange-release.json").write_text('{"x":"private-record","x":0}', encoding="utf8")
    report = tmp_path / "result.json"
    assert package.main(["--folder", str(tmp_path), "--report", str(report)]) == 2
    assert "private-record" not in capsys.readouterr().out and not report.exists()


def test_batch_names_are_isolated_and_do_not_export_unvalidated_variables(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from exchange_batch import batch_id

    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("FD_EXCHANGE_BATCH", "private-record")
    assert batch_id() is None
    monkeypatch.setenv("FD_EXCHANGE_BATCH", "local-" + "1" * 32)
    assert batch_id() == "local-" + "1" * 32
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "15")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    assert batch_id() == BATCH
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert batch_id() == "ci-15-2"
    monkeypatch.delenv("GITHUB_RUN_ID")
    assert batch_id() is None
