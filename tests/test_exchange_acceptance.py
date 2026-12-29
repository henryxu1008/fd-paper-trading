"""Manual evidence is scoped, redacted and independent of trading authorization."""
import json
from bisect import bisect_right
from pathlib import Path

import pytest

from fd_paper_trading.paper_exchange import acceptance, access, release_check
from fd_paper_trading.paper_exchange.health_codes import ALERTS
from fd_paper_trading.paper_exchange import site_capacity, site_plan, site_review
from test_exchange_recovery_probe import attach_proofs
from test_exchange_venue_execution import PATH, account, configure, desk, venue

NOW = 1800000000


def observation(duration, at, *, interval=5, workers=1):
    """Independent fixture for on-time hourly samples, including both endpoints."""
    windows = []
    readings = [*range(0, duration, interval), duration]
    offset = 0
    for start in range(0, duration, 3600):
        end = min(start + 3600, duration)
        boundary = bisect_right(readings, end, offset)
        times = readings[offset:boundary]
        offset = boundary
        count = len(times)
        windows.append(dict(start_seconds=start, end_seconds=end, scheduled=count,
                            first_ms=times[0] * 1000, last_ms=times[-1] * 1000, max_lag_ms=0,
                            samples=count, max_gap_seconds=interval, errors=0, peak_depth=1,
                            oldest_seconds=1, processed_checks=50, failed_checks=0, leader_changes=0,
                            verified_samples=count, min_workers=workers, max_workers=workers,
                            identity_changes=0, peak_due=2, peak_unqueued=1, max_overdue_seconds=1))
    summary = dict(duration_seconds=duration, samples=len(readings), max_gap_seconds=interval,
                   errors=0, peak_depth=1, oldest_seconds=1, processed_checks=50 * len(windows),
                   failed_checks=0, leader_changes=0, verified_samples=len(readings),
                   min_workers=workers, max_workers=workers, identity_changes=0, peak_due=2,
                   peak_unqueued=1, max_overdue_seconds=1)
    return dict(started_at=at - duration, at=at, ended="duration", interval_seconds=interval,
                requested_seconds=duration, summary=summary, windows=windows,
                alert_samples=dict.fromkeys(ALERTS, 0), transitions=[], omitted=0)


@pytest.fixture
def frozen_clock(monkeypatch):
    monkeypatch.setattr(access, "now", lambda: NOW)
    monkeypatch.setattr(acceptance, "time", lambda: NOW)


@pytest.fixture
def evidence(monkeypatch, tmp_path, frozen_clock):
    template = Path(__file__).parents[1] / "docs/paper-exchange/acceptance.example.json"
    data = json.loads(template.read_text(encoding="utf-8"))
    target, release = "private-target", "d" * 40
    workspace_id = "1276d573-a765-48e4-a7a4-90a333850746"
    monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", workspace_id)
    monkeypatch.setenv("FD_EXCHANGE_TARGET", target)
    monkeypatch.setenv("FD_EXCHANGE_RELEASE", release)
    assert not acceptance.matrix(data, "public")["complete"]
    records = data["acceptance"]
    records.update(target=target, release=release, source="public", workspace_id=workspace_id)
    records["review"].update(at=NOW, reference="private-review", disposition="approved")
    checks = records["checks"]
    counts = [0] * (len(site_capacity.BOUNDS) + 1)
    counts[site_capacity.BOUNDS.index(150)] = 1536
    checks["peak"].update(required_concurrency=32, required_rps=50, duration_ms=30000, p95_ms=150,
                          requests=1536, concurrency=32, observation=dict(
                              version="7.5", scope="local_order_window", deployment=site_capacity.binding(records),
                              started_at=NOW - 32, at=NOW - 2, seconds=30, duration_ms=30000, concurrency=32,
                              counts=counts, bounds_ms=list(site_capacity.BOUNDS), errors=0, replays=0,
                              clock_gap=False))
    attach_proofs(records, NOW - 2)
    checks["restore"].update(rto_ms=180)
    checks["failover"].update(inflight_rejected=1, fresh_effects=1)
    checks["device"].update(reconnects=1, repeat_taps=3, notification_tests=2, delivered=1, suppressed=1,
                            background_cycles=1, talkback_runs=1, weak_network_runs=1, checked_orders=1,
                            model="private-model", android="private-os", webview="private-engine")
    checks["soak"]["observation"] = dict(
        target=target, source="public", release=release, scope="observation", version="7.5", workspace_id=workspace_id,
        **observation(86400, NOW - 2),
    )
    for key, item in records["checks"].items():
        item.update(passed=True, at=NOW - 1, reference="private-file-" + key, extra="private-entry")
        if key in site_review.MANUAL:
            item.update(batch_id="private-batch-" + key, started_at=NOW - 5, finished_at=NOW - 2)
        if item.get("duration_ms") == 0:
            item["duration_ms"] = 100
        for metric in ("limit_ms", "rto_limit_ms"):
            if metric in item:
                item[metric] = 200
    records["plan"].update(approved_at=NOW - 86405, reference="private-plan", previous_release="8" * 40,
                           peak_seconds=30)
    monkeypatch.setenv("FD_EXCHANGE_PLAN_DIGEST", site_plan.plan_digest(records))
    checks["soak"]["observation"]["plan_digest"] = site_plan.pin()
    checks["peak"]["observation"]["deployment"] = site_capacity.binding(records)
    records["review"]["evidence_digest"] = site_plan.review_digest(records)
    path = tmp_path / "evidence.json"
    monkeypatch.setenv("FD_VENUE_EVIDENCE_FILE", str(path))
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


async def test_target_matrix_never_grants_permission_or_exports_references(frozen_clock, account, evidence):
    v = account
    report = await v.client.get(PATH + "/release-report", headers=v.auth)
    assert report.status_code == 200, report.text
    assert report.json()["acceptance"]["complete"]
    assert report.json()["version"] == "7.5"
    assert "private-" not in report.text and "d" * 40 not in report.text
    row = await desk(v)
    assert not row["writable"] and not row["armed"]
    v.client_stub.identity.assert_not_awaited()
    v.client_stub.place.assert_not_awaited()


@pytest.mark.parametrize(("key", "value"), [
    ("scope", "offline"), ("target", "another"), ("release", "e" * 40),
    ("source", "local_synthetic"), ("version", 5.5), ("checks", []),
    ("workspace_id", ""), ("version", "6.5"), ("version", "5.5"), ("scope", "observation"),
])
def test_other_deployments_and_ci_cannot_count_as_field_acceptance(evidence, key, value):
    evidence["acceptance"][key] = value
    result = acceptance.matrix(evidence, "public")
    assert not result["complete"] and result["scope"] == "mismatch"
    assert all(c["status"] == "missing" for c in result["checks"])


@pytest.mark.parametrize(("key", "field", "value", "status"), [
    ("peak", "p95_ms", 201, "failed"), ("peak", "concurrency", 1, "failed"),
    ("failover", "inflight_rejected", 0, "failed"), ("failover", "fresh_effects", 0, "failed"),
    ("failover", "fresh_effects", 2, "failed"), ("failover", "unexpected_writes", 1, "failed"),
    ("failover", "duplicates", 1, "failed"), ("restore", "gap_seconds", 1, "failed"),
    ("restore", "rto_ms", 201, "failed"), ("restore", "unresolved", 1, "failed"),
    ("orders", "unverified", 2, "failed"), ("funds", "differences", False, "invalid"),
    ("shutdown", "unexpected_writes", 1, "failed"), ("rollback", "errors", -1, "invalid"),
    ("device", "at", NOW - acceptance.TTL, "expired"), ("device", "at", NOW + 1, "invalid"),
    ("device", "reference", " ", "invalid"), ("restore", "disposition", "private", "failed"),
    ("device", "platform", "emulator", "invalid"), ("device", "repeat_taps", 0, "failed"),
    ("device", "delivered", 2, "failed"), ("device", "missed", 1, "failed"),
    ("device", "failures", 1, "failed"), ("device", "checked_orders", 0, "failed"),
    ("device", "webview", " ", "invalid"), ("device", "background_cycles", 0, "failed"),
    ("device", "talkback_runs", 0, "failed"), ("device", "weak_network_runs", 0, "failed"),
    ("device", "duplicates", 1, "failed"), ("device", "notification_tests", 0, "failed"),
    ("restore", "missing_entries", 1, "failed"), ("restore", "rto_ms", 0, "failed"),
    ("peak", "duration_ms", 0, "failed"), ("peak", "required_rps", 52, "failed"),
    ("peak", "required_concurrency", 33, "failed"), ("peak", "errors", 1, "failed"),
    ("peak", "observation", None, "invalid"), ("restore", "observation", {}, "invalid"),
    ("rollback", "observation", None, "invalid"), ("soak", "observation", None, "invalid"),
])
def test_a_pass_flag_cannot_override_a_missing_measurement_or_failure(evidence, key, field, value, status):
    evidence["acceptance"]["checks"][key][field] = value
    result = acceptance.matrix(evidence, "public")
    assert not result["complete"] and "private" not in json.dumps(result)
    assert [c["status"] for c in result["checks"] if c["id"] == key] == [status]


def test_unreadable_evidence_is_not_an_error(tmp_path, monkeypatch):
    file = tmp_path / "evidence"
    monkeypatch.setenv("FD_VENUE_EVIDENCE_FILE", str(file))
    for value in (b"[]", b"\x00", b'{"a":1,"a":2}', b" " * acceptance.MAX_BYTES + b'{"backup":true}'):
        file.write_bytes(value)
        assert acceptance.read() == {}


@pytest.mark.parametrize(("key", "value"), [
    ("target", "unrelated"), ("source", "local_synthetic"), ("release", "a" * 40), ("scope", "offline"),
    ("ended", "interrupted"), ("ended", "running"), ("workspace_id", "another"), ("alert_samples", {}), ("at", NOW), ("started_at", NOW - 7200),
    ("samples", 20), ("max_gap_seconds", 16), ("interval_seconds", 60), ("failed_checks", 1),
    ("errors", 1), ("duration_seconds", 300), ("requested_seconds", 300), ("samples", 10**10),
    ("oldest_seconds", 61), ("leader_changes", 17281),
])
def test_soak_requires_a_complete_matching_observation(evidence, key, value):
    observed = evidence["acceptance"]["checks"]["soak"]["observation"]
    (observed if key in observed else observed["summary"])[key] = value
    result = acceptance.matrix(evidence, "public")
    assert not result["complete"] and "soak" in result["blockers"]


def test_emulator_and_legacy_flags_cannot_pass_physical_or_earn_operator_approval(evidence):
    site = evidence["acceptance"]
    site["emulator"] = dict(site["checks"].pop("device"), platform="emulator")
    evidence["device"] = site["emulator"]
    result = acceptance.matrix(evidence, "public")
    assert result["blockers"] == ["device", "review"] and result["emulator"]["status"] == "passed"
    site["checks"]["device"] = dict(site["emulator"], platform="physical")
    for record in ({}, None, dict(site["review"], disposition="hold"), dict(site["review"], at=NOW - 3)):
        site["review"] = record
        assert not acceptance.matrix(evidence, "public")["complete"]


def test_incident_requires_disposition_retest_then_review(evidence):
    site = evidence["acceptance"]
    incident = dict(check="restore", at=NOW - 50, disposition="open", reference="private-case")
    site["incidents"] = [incident]
    assert "open_incident" in acceptance.matrix(evidence, "public")["blockers"]
    incident.update(disposition="reconciled", resolved_at=NOW - 1)
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    site["checks"]["restore"].update(at=NOW, missing_entries=5, recovered_entries=5)
    result = acceptance.matrix(evidence, "public")
    assert not result["complete"] and "restore" in result["blockers"]
    # Re-dating a form cannot turn the earlier measurement into a retest.
    site["checks"]["restore"].update(missing_entries=0, recovered_entries=0)
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    incident.update(resolved_at=NOW - 10)
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    result = acceptance.matrix(evidence, "public")
    assert result["complete"] and result["incidents"][0]["disposition"] == "reconciled"
    assert "private" not in json.dumps(result)
    incident.update(check="soak", resolved_at=NOW - 20)
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    incident.update(check="private-unknown")
    result = acceptance.matrix(evidence, "public")
    assert "incident_log" in result["blockers"] and "private" not in json.dumps(result)


def test_release_check_is_redacted_fails_closed_and_never_overwrites(evidence, capsys, tmp_path):
    report = tmp_path / "report.json"
    argv = ["--source", "public", "--report", str(report)]
    assert release_check.main(argv) == 0
    saved = report.read_text()
    assert json.loads(saved)["complete"] and "private-" not in saved
    with pytest.raises(SystemExit):
        release_check.main(argv)
    assert report.read_text() == saved
    assert release_check.main(["--source", "local_synthetic"]) == 2
    assert "private-" not in capsys.readouterr().out


def _plan_file(evidence, tmp_path):
    template = Path(__file__).parents[1] / "docs/paper-exchange/acceptance.example.json"
    blank = json.loads(template.read_bytes())
    site = evidence["acceptance"]
    for key in ("workspace_id", "target", "source", "release", "plan"):
        blank["acceptance"][key] = site[key]
    for key, fields in site_plan.BUDGETS.items():
        for field in fields:
            blank["acceptance"]["checks"][key][field] = site["checks"][key][field]
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(blank), encoding="utf-8")
    return path


def test_private_plan_and_review_fingerprints_are_read_only(evidence, tmp_path, capsys, monkeypatch):
    args = ["--source", "public", "--fingerprint"]
    site = evidence["acceptance"]
    template = _plan_file(evidence, tmp_path)
    original = template.read_bytes()
    with monkeypatch.context() as env:
        env.setenv("FD_VENUE_EVIDENCE_FILE", str(template))
        env.delenv("FD_EXCHANGE_PLAN_DIGEST")
        assert release_check.main([*args, "plan"]) == 0
        assert capsys.readouterr().out.strip() == site_plan.plan_digest(site)
        assert release_check.main([*args, "review"]) == 2
        assert "private-" not in capsys.readouterr().out and template.read_bytes() == original
    assert release_check.main([*args, "plan"]) == 2
    assert "private-" not in capsys.readouterr().out
    digest = site["review"].pop("evidence_digest")
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    assert not acceptance.matrix(evidence, "public")["complete"]
    assert release_check.main([*args, "review"]) == 0
    assert capsys.readouterr().out.strip() == digest
    assert json.loads(path.read_bytes()) == evidence


@pytest.mark.parametrize(("key", "field", "value"), [
    ("peak", "required_rps", 51), ("peak", "required_concurrency", 30), ("peak", "limit_ms", 500),
    ("restore", "rto_limit_ms", 300), ("restore", "gap_limit_seconds", 5), ("rollback", "limit_ms", 300),
    ("shutdown", "limit_ms", 301), ("failover", "limit_ms", 302),
])
def test_budget_edit_invalidates_the_existing_review_and_requires_new_sample(
    evidence, key, field, value, monkeypatch,
):
    site = evidence["acceptance"]
    site["checks"][key][field] = value
    result = acceptance.matrix(evidence, "public")
    assert set(result["blockers"]) == {"plan", "review"} and result["decision"] == "pending"
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    assert acceptance.matrix(evidence, "public")["blockers"] == ["plan"]
    monkeypatch.setenv("FD_EXCHANGE_PLAN_DIGEST", site_plan.plan_digest(site))
    assert {"peak", "soak"} <= set(acceptance.matrix(evidence, "public")["blockers"])


@pytest.mark.parametrize(("field", "value"), [
    ("approved_at", NOW - 15), ("previous_release", "b" * 40), ("peak_seconds", 31),
])
def test_even_a_matching_plan_pin_requires_prior_approval_duration_and_old_build(
    evidence, field, value, monkeypatch,
):
    site = evidence["acceptance"]
    site["plan"][field] = value
    monkeypatch.setenv("FD_EXCHANGE_PLAN_DIGEST", site_plan.plan_digest(site))
    site["checks"]["peak"]["observation"]["deployment"] = site_capacity.binding(site)
    site["checks"]["soak"]["observation"]["plan_digest"] = site_plan.pin()
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    assert acceptance.matrix(evidence, "public")["blockers"] == ["plan"]


def test_same_time_and_percentile_cannot_preserve_an_approval_for_other_evidence(evidence, monkeypatch):
    site = evidence["acceptance"]
    counts = site["checks"]["peak"]["observation"]["counts"]
    counts[site_capacity.BOUNDS.index(150)] -= 1
    counts[0] += 1
    report = acceptance.matrix(evidence, "public")
    assert report["blockers"] == ["review"] and report["decision"] == "pending"
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    assert acceptance.matrix(evidence, "public")["complete"]
    monkeypatch.delenv("FD_EXCHANGE_PLAN_DIGEST")
    assert "plan" in acceptance.matrix(evidence, "public")["blockers"]


def test_display_actual_run_end_and_require_review_after_the_form_was_recorded(evidence):
    site = evidence["acceptance"]
    result = acceptance.matrix(evidence, "public")
    assert all(row["measured_at"] == NOW - 2 and row["recorded_at"] == NOW - 1 for row in result["checks"])
    site["review"]["at"] = NOW - 2
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    assert acceptance.matrix(evidence, "public")["blockers"] == ["review"]


@pytest.mark.parametrize("key", sorted(site_review.MANUAL))
def test_manual_retest_needs_a_new_run_after_resolution_and_a_link(evidence, key):
    site = evidence["acceptance"]
    row = site["checks"][key]
    case = dict(check=key, reference="private-case", at=NOW - 30, disposition="recovered", resolved_at=NOW - 15,
                failed_batch_id=row["batch_id"], failed_reference=row["reference"])
    site["incidents"] = [case]
    row.update(started_at=NOW - 60, finished_at=NOW - 31, at=NOW)
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    row.update(retest_of=[case["reference"]], started_at=NOW - 10, finished_at=NOW - 2)
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    row["batch_id"] = "private-new"
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    row.update(reference="private-new-reference", started_at=case["resolved_at"])
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    row.update(started_at=NOW - 10, retest_of=[])
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    row["retest_of"] = [case["reference"]]
    assert acceptance.matrix(evidence, "public")["blockers"] == ["review"]
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    result = acceptance.matrix(evidence, "public")
    assert result["complete"] and "private" not in json.dumps(result)


@pytest.mark.parametrize("field", ["reference", "batch_id"])
def test_physical_and_emulator_cannot_share_a_batch_or_original(evidence, field):
    site = evidence["acceptance"]
    device = site["checks"]["device"]
    emulator = site["emulator"] = dict(device, platform="emulator", batch_id="other", reference="other-ref")
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    assert acceptance.matrix(evidence, "public")["complete"]
    emulator[field] = " " + device[field].upper()
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    assert acceptance.matrix(evidence, "public")["blockers"] == ["batch"]


@pytest.mark.parametrize(("field", "value"), [
    ("batch_id", ""), ("finished_at", None), ("started_at", NOW - 2), ("finished_at", NOW),
    ("started_at", False), ("retest_of", [{}]),
])
def test_invalid_manual_batch_is_blocked(evidence, field, value):
    row = evidence["acceptance"]["checks"]["orders"]
    row[field] = value
    assert "orders" in acceptance.matrix(evidence, "public")["blockers"]


def test_assemble_recomputes_measurements_without_approving_a_release(evidence, monkeypatch, tmp_path, capsys):
    from fd_paper_trading.paper_exchange import site_bundle

    monkeypatch.setattr(site_bundle, "time", lambda: NOW)
    checks = evidence["acceptance"]["checks"]
    for key, name in site_bundle.FILES.items():
        (tmp_path / name).write_text(json.dumps(checks[key]["observation"]), encoding="utf-8")
    template = _plan_file(evidence, tmp_path)
    output = tmp_path / "draft.json"
    args = ["--source", "public", "--template", str(template), "--folder", str(tmp_path), "--draft", str(output)]
    assert site_bundle.main(args) == 0
    draft = json.loads(output.read_bytes())
    site = draft["acceptance"]
    assert site["review"]["disposition"] == "hold" and not any(row["passed"] for row in site["checks"].values())
    assert not acceptance.matrix(draft, "public", NOW)["complete"]
    assert site["checks"]["peak"]["p95_ms"] == 150 and site["checks"]["peak"]["requests"] == 1536
    assert site["checks"]["rollback"]["duration_ms"] == 100 and site["checks"]["restore"]["rto_ms"] == 180
    assert site_bundle.main(args) == 2 and json.loads(output.read_bytes()) == draft
    wrong = tmp_path / "wrong.json"
    monkeypatch.setenv("FD_EXCHANGE_RELEASE", "f" * 40)
    assert site_bundle.main([*args[:-1], str(wrong)]) == 2 and not wrong.exists()
    assert "private-" not in capsys.readouterr().out


def test_paper_soak_does_not_certify_another_venue_or_a_newer_device_review(evidence, monkeypatch):
    site = evidence["acceptance"]
    monkeypatch.delenv("FD_EXCHANGE_WORKSPACE_ID")
    assert acceptance.matrix(evidence, "public")["scope"] == "mismatch"
    monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", site["workspace_id"])
    proof = site["checks"]["peak"]["observation"]
    site["incidents"].append(dict(check="peak", at=NOW - 50, disposition="recovered", resolved_at=NOW - 20,
                                  reference="private"))
    assert "retest" in acceptance.matrix(evidence, "public")["blockers"]
    proof["deployment"] = "another"
    assert "peak" in acceptance.matrix(evidence, "public")["blockers"]


def test_observation_requires_continuous_planned_worker_count(evidence):
    site = evidence["acceptance"]
    check = site["checks"]["soak"]
    summary = check["observation"]["summary"]
    assert site_review.soak(check, site)[0]
    pin = site_plan.plan_digest(site)
    site["plan"]["workers"] = 2
    assert site_plan.plan_digest(site) != pin
    assert not site_review.soak(check, site)[0]
    summary.update(min_workers=2, max_workers=2)
    assert not site_review.soak(check, site)[0]
    for window in check["observation"]["windows"]:
        window.update(min_workers=2, max_workers=2)
    assert site_review.soak(check, site)[0]
    summary["min_workers"] = 1
    assert not site_review.soak(check, site)[0]
    del summary["min_workers"]
    assert site_review.soak(check, site) is None


def test_short_phase_observation_cannot_substitute_for_a_day(evidence):
    site = evidence["acceptance"]
    row = site["checks"]["soak"]
    row["observation"].update(observation(63, row["at"] - 1))
    assert site_review.observation_result(row, site, minimum_seconds=60)[0]
    assert not site_review.observation_result(row, site, minimum_seconds=64)[0]
    assert not site_review.soak(row, site)[0]


def test_even_a_nominally_healthy_day_must_account_for_every_scheduled_poll(evidence):
    site = evidence["acceptance"]
    row = site["checks"]["soak"]
    proof = row["observation"]
    # A 5s schedule sampled every 15s fits the old daily gap and count checks.
    for i, window in enumerate(proof["windows"]):
        n = 240 + int(i == 0)
        window.update(samples=n, verified_samples=n, scheduled=n, max_gap_seconds=15,
                      first_ms=i * 3600000 + (15000 if i else 0))
    proof["summary"].update(samples=5761, verified_samples=5761, max_gap_seconds=15)
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    assert "soak" in acceptance.matrix(evidence, "public")["blockers"]


@pytest.mark.parametrize(("field", "value"), [
    ("first_ms", 7200000), ("last_ms", 10799000), ("max_lag_ms", 5000),
    ("max_gap_seconds", 16), ("max_gap_seconds", 4), ("start_seconds", 1),
    ("end_seconds", 2), ("scheduled", 1), ("samples", 1), ("min_workers", 0),
    ("max_workers", 2), ("verified_samples", 12), ("processed_checks", 52),
    ("peak_depth", 100), ("leader_changes", 1), ("identity_changes", 1),
    ("errors", True), ("failed_checks", 1), ("peak_unqueued", 3),
])
def test_window_evidence_cannot_be_replaced_by_a_better_summary(evidence, field, value):
    site = evidence["acceptance"]
    site["checks"]["soak"]["observation"]["windows"][2][field] = value
    site["review"]["evidence_digest"] = site_plan.review_digest(site)
    assert "soak" in acceptance.matrix(evidence, "public")["blockers"]


def test_all_windows_in_order_and_original_plan_are_mandatory(evidence):
    site = evidence["acceptance"]
    row = site["checks"]["soak"]
    proof = row["observation"]
    windows = proof.pop("windows")
    assert not site_review.soak(row, site)[0]
    proof["windows"] = windows[::-1]
    assert not site_review.soak(row, site)[0]
    proof["windows"] = windows
    del proof["plan_digest"]
    assert not site_review.soak(row, site)[0]
