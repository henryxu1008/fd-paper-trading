"""Manual evidence is scoped, redacted and independent of trading authorization."""
import json
from pathlib import Path

import pytest

from fd_paper_trading.paper_exchange import acceptance, access, release_check
from fd_paper_trading.paper_exchange.health_codes import ALERTS
from test_exchange_venue_execution import PATH, account, configure, desk, venue

NOW = 1800000000


@pytest.fixture
def evidence(monkeypatch, tmp_path):
    template = Path(__file__).parents[1] / "docs/paper-exchange/acceptance.example.json"
    data = json.loads(template.read_text(encoding="utf-8"))
    target, release = "private-target", "d" * 40
    monkeypatch.setenv("FD_EXCHANGE_TARGET", target)
    monkeypatch.setenv("FD_EXCHANGE_RELEASE", release)
    monkeypatch.setattr(access, "now", lambda: NOW)
    monkeypatch.setattr(acceptance, "time", lambda: NOW)
    assert not acceptance.matrix(data, "public")["complete"]
    records = data["acceptance"]
    records.update(target=target, release=release, source="public")
    records["review"].update(at=NOW, reference="private-review", disposition="approved")
    checks = records["checks"]
    checks["peak"].update(required_concurrency=32, required_rps=50, duration_ms=10000, p95_ms=150)
    checks["restore"].update(rto_ms=180)
    checks["device"].update(reconnects=1, repeat_taps=3, notification_tests=2)
    checks["soak"]["observation"] = dict(
        target=target, source="public", release=release, scope="observation", version="6.5",
        started_at=NOW - 86402, at=NOW - 2, ended="duration", interval_seconds=5, requested_seconds=86400,
        summary=dict(duration_seconds=86400, samples=17281, max_gap_seconds=6, errors=0, peak_depth=1,
                     oldest_seconds=1, processed_checks=2000, failed_checks=0, leader_changes=0,
                     verified_samples=17281, identity_changes=0, peak_due=2, peak_unqueued=1, max_overdue_seconds=1),
        alert_samples=dict.fromkeys(ALERTS, 0), transitions=[], omitted=0,
    )
    for item in records["checks"].values():
        item.update(passed=True, at=NOW - 1, reference="private-file", extra="private-entry")
        if item.get("duration_ms") == 0:
            item["duration_ms"] = 100
        for metric in ("limit_ms", "rto_limit_ms"):
            if metric in item:
                item[metric] = 200
    path = tmp_path / "evidence.json"
    monkeypatch.setenv("FD_VENUE_EVIDENCE_FILE", str(path))
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


async def test_target_matrix_never_grants_permission_or_exports_references(evidence, account):
    v = account
    report = await v.client.get(PATH + "/release-report", headers=v.auth)
    assert report.json()["acceptance"]["complete"]
    assert report.json()["version"] == "6.5"
    assert "private-" not in report.text and "d" * 40 not in report.text
    row = await desk(v)
    assert not row["writable"] and not row["armed"]
    v.client_stub.identity.assert_not_awaited()
    v.client_stub.place.assert_not_awaited()


@pytest.mark.parametrize(("key", "value"), [
    ("scope", "offline"), ("target", "another"), ("release", "e" * 40),
    ("source", "local_synthetic"), ("version", 5.5), ("checks", []),
    ("version", "5.5"), ("scope", "observation"),
])
def test_other_deployments_and_ci_cannot_count_as_field_acceptance(evidence, key, value):
    evidence["acceptance"][key] = value
    result = acceptance.matrix(evidence, "public")
    assert not result["complete"] and result["scope"] == "mismatch"
    assert all(c["status"] == "missing" for c in result["checks"])


@pytest.mark.parametrize(("key", "field", "value", "status"), [
    ("peak", "p95_ms", 201, "failed"), ("peak", "concurrency", 1, "failed"),
    ("failover", "duplicates", 1, "failed"), ("restore", "gap_seconds", 1, "failed"),
    ("restore", "rto_ms", 201, "failed"), ("restore", "unresolved", 1, "failed"),
    ("orders", "unverified", 2, "failed"), ("funds", "differences", False, "invalid"),
    ("shutdown", "unexpected_writes", 1, "failed"), ("rollback", "errors", -1, "invalid"),
    ("device", "at", NOW - acceptance.TTL, "expired"), ("device", "at", NOW + 1, "invalid"),
    ("device", "reference", " ", "invalid"), ("restore", "disposition", "private", "failed"),
    ("device", "platform", "emulator", "invalid"), ("device", "repeat_taps", 0, "failed"),
    ("device", "duplicates", 1, "failed"), ("device", "notification_tests", 0, "failed"),
    ("restore", "missing_entries", 1, "failed"), ("restore", "rto_ms", 0, "failed"),
    ("peak", "duration_ms", 0, "failed"), ("peak", "required_rps", 52, "failed"),
    ("peak", "required_concurrency", 33, "failed"), ("peak", "errors", 1, "failed"),
    ("soak", "observation", None, "invalid"),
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
    ("ended", "interrupted"), ("alert_samples", {}), ("at", NOW), ("started_at", NOW - 7200),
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
    assert result["blockers"] == ["device"] and result["emulator"]["status"] == "passed"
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
